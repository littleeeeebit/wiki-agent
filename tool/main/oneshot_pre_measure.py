"""Explicit, lane-owned evaluations on the built commit, independent of product episodes."""

import hashlib
import json
import math
import os
import re
import stat
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import disk_guard
import gate_resources
import gpu_queue
import gpu_profile
import owner_data
from common import errorlog, masked

from . import oneshot_convergence_pause as pause
from . import (oneshot, oneshot_budget_view, oneshot_build, oneshot_needs, oneshot_owner_data, oneshot_review,
               oneshot_runtime, oneshot_slice, oneshot_spec, release, specs)
from .oneshot_kept import cleaned, plain, removed, spelled, strict, written
from .oneshot_measure import Halted, changes, checked_queue_stop, continue_review, in_lane, measuring, reads, require_checked_queue
from .oneshot_measure_plan import RUNTIME_ENV
from . import oneshot_exclusions as exclusions
from .oneshot_measurement_evidence import preserved_file

router = APIRouter(prefix="/api/oneshot/spec/{repo}/pre-measure")
HALTS: dict[str, Halted] = {}
RUNNING: dict[str, dict] = {}
LOG = "pre-measure.log"


class Start(BaseModel):
    head: str
    id: str


class Stop(BaseModel):
    head: str
    n: int


def environment(spec, plan, entry):
    if spec["oneshot"].get("source_exclusions"):
        if why := exclusions.refusal(Path(spec["worktree"]), spec):
            raise HTTPException(409, why)
    try:
        exclusions.check(spec["oneshot"], entry, "사전 실측")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    secrets = {}
    missing = []
    for key in entry["env"]:
        try:
            value = release.secret_read(oneshot_needs.name(spec["repo"], key))
        except (OSError, ValueError):
            value = None
        if value:
            secrets[key] = value
        else:
            missing.append(key)
    if missing:
        raise HTTPException(409, "자격 증명 관리자에 필요한 값이 없습니다 — " + ", ".join(missing))
    allowed = RUNTIME_ENV - reads(spec, plan)
    env = {k: v for k, v in os.environ.items() if k in allowed}
    return env | secrets, spelled(oneshot_needs.hidden(spec, {}, secrets))


@router.post("/start")
@in_lane
def start(repo: str, body: Start) -> dict:
    verification = checked_queue_stop(repo, pre_measure=True)
    with oneshot._lock:
        spec, plan, _ = measuring(repo)
        o = spec["oneshot"]
        require_checked_queue(o, pre_measure=True, **verification)
        if not body.head or body.head != o.get("built_head") or o.get("fix"):
            raise HTTPException(409, "현재 빌드를 확인한 뒤 다시 시작하세요.")
        entry = next((e for e in plan.get("pre_measure", []) if e["id"] == body.id), None)
        if not entry:
            raise HTTPException(404, "계획에 없는 사전 측정 평가입니다.")
        if why := oneshot_budget_view.problem(spec, plan, category_id=f"pre_measure:{entry['id']}"):
            raise HTTPException(409, why)
        env, hide = environment(spec, plan, entry)
        store = oneshot_spec.store(repo)
        runs = o.get("pre_measures") or []
        n = runs[-1]["n"] + 1 if runs else 1
        while os.path.lexists(store.folder / "pre-measure" / str(n)):
            n += 1
        record = dict(n=n, id=body.id, head=body.head, ts=time.time(), status="running", env_names=entry["env"],
                      calls=entry["calls"], requirements=entry["requirements"], artifacts=[])
        halt = Halted()
        since = changes(repo, entry["env"])
        halt.superseded = lambda: changes(repo, entry["env"]) != since
        previous = o.get("stopped")
        args = (repo, store, halt, entry, record, env, hide, None if (previous or {}).get("pre_measure") else previous)
        oneshot.start_worker(store, "pre_measure", evaluate, args, {"pre_measures": [*runs, record]})
        if store.get().get("working") == "pre_measure":
            HALTS[store.key] = halt
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/stop")
@in_lane
def stop(repo: str, body: Stop) -> dict:
    with oneshot._lock:
        store = oneshot_spec.store(repo)
        o = store.get()
        last = (o.get("pre_measures") or [{}])[-1]
        halt = HALTS.get(store.key)
        if not halt or o.get("working") != "pre_measure" or (last.get("head"), last.get("n")) != (body.head, body.n):
            raise HTTPException(409, "실행 중인 사전 측정 평가가 바뀌었습니다.")
        halt.flag()
    halt.settled()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.get("/{n}/artifacts/{artifact_id}")
@in_lane
def artifact(repo: str, n: int, artifact_id: str) -> FileResponse:
    spec = oneshot_spec.spec_of(repo)
    runs = spec["oneshot"].get("pre_measures") or []
    run = next((r for r in runs if r["n"] == n), {})
    item = next((a for a in run.get("artifacts", []) if a["id"] == artifact_id), None)
    root = oneshot_spec.existing_folder(spec) / "pre-measure"
    if not item or not (file := preserved_file(root, n, item)):
        raise HTTPException(404, "보관된 평가 파일을 찾을 수 없습니다.")
    return FileResponse(file, filename=file.name, media_type="application/octet-stream")


def _pre_measure_request(resources: dict, repo: str, entry_id: str, fingerprint: str, raw: Path) -> gpu_queue.Request:
    keys = gpu_queue.conflicts(roots=[raw])
    return gpu_profile.request(resources, repo, f"pre_measure.{entry_id}", fingerprint, keys=keys)


def _record_pre_state(key: str, state: dict, attempt: int = 0) -> None:
    if not key:
        return
    RUNNING[key] = state
    gate_resources.record_live(gate_resources.PRE_LIVE, key, attempt, state)


def _canceled_while_queued(halt) -> bool:
    return bool(halt.is_set() or (callable(getattr(halt, "superseded", None)) and halt.superseded()))


def execute(tree, o, raw, entry, halt, env, hide, guards, repo="", profiles=None, state_key=""):
    def tripped(kind, why):
        guards["disk"] = why
        halt.flag()

    env = {**env, **oneshot_runtime.shared_env(repo)}
    command = oneshot_build.run_as(entry["command"].replace("{out}", oneshot_build.literal(raw.as_posix())), o, tree)
    disk = oneshot_runtime.disk_watch(repo, tree, [raw], on_trip=tripped)
    watch = oneshot_owner_data.measured(tree)
    resources = entry.get("resources", {})
    profiles = profiles if profiles is not None else []
    fingerprint = gpu_profile.fingerprint(command=entry["command"], head=o.get("built_head") or "", cwd=str(tree),
                                          tree=str(tree), env=env, tools=gpu_profile.tools(o))
    req = _pre_measure_request(resources, repo, entry["id"], fingerprint, raw)
    closed = False
    attempt = int(raw.parent.name) if raw.parent.name.isdigit() else 0
    _record_pre_state(state_key, {"phase": "preparing", "at": time.time()}, attempt)

    def close_guards() -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        try:
            if why := owner_data.reason(watch.close()):
                guards["owner"] = why
        finally:
            if why := disk_guard.reason(disk.close()):
                guards["disk"] = why

    try:
        disk.start()
        with pause.launched(repo, "pre-measure", halt, request=req,
                                on_state=lambda st: _record_pre_state(state_key, st, attempt)) as holder, \
                gpu_queue.grant_scope(holder), \
                gpu_profile.watch(repo, f"pre_measure.{entry['id']}", fingerprint, holder=holder,
                                  resources=resources) as prof:
            if _canceled_while_queued(halt):
                prof.bounded = False
                return ("비밀 값이 바뀌었습니다." if halt.superseded() else "평가를 중단했습니다."), 0
            prof.deferred = True   # promoted only when the caller confirms the report and the guards
            profiles.append(prof)
            code, _, cut = specs.gate(command, tree, halt, env=env, timeout=math.inf,
                                      idle=entry["minutes"] * 60, hide=hide, log=raw / LOG)
            prof.bounded = not cut and not code and not halt.is_set()
            close_guards()
            if guards:
                prof.bounded = False   # a guard tripped: this run is no measurement of the workload
    finally:
        RUNNING.pop(state_key, None)
        gate_resources.PRE_LIVE.pop(state_key, None)
        close_guards()
    if guards:
        return "", 0  # The command's cancellation is a consequence of the protection failure.
    if cut or code is None:
        return cut or "명령 종료 코드를 확인할 수 없습니다.", 0
    return "", code


def read(raw, name, errors="strict"):
    file = raw / name
    for parent in file.parents:
        if not plain(parent, stat.S_IFDIR):
            raise ValueError
        if parent == raw:
            break
    if not plain(file):
        raise ValueError
    return file.read_text(encoding="utf-8", errors=errors)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def keep_artifact(raw, out, item, hide):
    text = read(raw, item["path"])
    if item["kind"] == "json":
        text = encoded(cleaned(strict(text), hide))
    elif item["kind"] == "jsonl":
        rows = text.splitlines()
        if not rows:
            raise ValueError
        text = "".join(encoded(cleaned(strict(line), hide)) + "\n" for line in rows)
    else:
        text = masked(text, hide)
    data = text.encode("utf-8")
    file = out / "files" / item["path"]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    return {**item, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def shared(value):
    """Keep local paths in report fields out of the screen and review comment."""
    if isinstance(value, dict):
        return {shared(k): shared(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shared(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"(?<![\w:/])(?:[A-Za-z]:[\\/]|\\\\|/)\S+", "[경로]", value)
    return value


def keep_report(raw, out, hide, record):
    try:
        source = strict(read(raw, "report.json"))
        if not isinstance(source, dict):
            raise ValueError
        report = shared(cleaned(source, hide))
    except (ValueError, OSError, RecursionError):
        source = report = {"ok": False, "error": "report.json을 읽을 수 없습니다."}
    record.update(summary=report.get("summary", ""), dataset_version=report.get("dataset_version", ""),
                  metrics=report.get("metrics", {}))
    text = encoded(report)
    written(out / "report.json", text)
    record["report_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if "error" in source or "input_error" in source:
        return str(report.get("error") or report.get("input_error") or "평가 오류")
    return "" if source.get("ok") is True else "report.json의 ok가 true가 아닙니다."


def preserve(raw, out, entry, record, hide):
    errors = []
    unverified = []
    try:
        for name in (LOG, LOG + ".times"):
            try:
                text = read(raw, name, "replace")
            except (ValueError, OSError):
                text = ""
            try:
                written(out / name, masked(text, hide))
            except OSError:
                errors.append(f"{name} 보관 실패")
        try:
            errors.append(keep_report(raw, out, hide, record))
        except OSError:
            errors.append("report.json 보관 실패")
        for item in entry["artifacts"]:
            try:
                record["artifacts"].append(keep_artifact(raw, out, item, hide))
            except (OSError, ValueError, RecursionError):
                if item["required"]:
                    unverified.append(masked(item["id"], hide))
    finally:
        errors.append(removed(raw))
    return " · ".join(filter(None, errors)), unverified


def settle(record: dict, guards: dict, errors: list, exit_code, unverified: list, hide) -> None:
    """The evaluation's status from its guards, errors, exit code and unverified artifacts."""

    if guards or any(errors) or exit_code or unverified:
        why = " · ".join(filter(None, [*guards.values(), *errors]))
        if exit_code:
            record["exit_code"] = exit_code
            why = why or f"명령 종료 코드 {exit_code}"
        if unverified:
            record["unverified_artifacts"] = unverified
            why = why or "필수 파일을 확인할 수 없습니다."
        record.update(status="failed", error=shared(masked(why, hide)))
    else:
        record.update(status="passed")


def _settle_running_pre(runs: list[dict], reason: str) -> tuple[list[dict], bool]:
    changed = False
    out = []
    for item in runs:
        if item.get("status") == "running":
            out.append({**item, "status": "stopped", "ended_at": time.time(), "error": reason})
            changed = True
        else:
            out.append(item)
    return out, changed


def _recover_pre_entry(store, o: dict) -> None:
    settled, changed = _settle_running_pre(o.get("pre_measures") or [], "서버 재시작으로 중단됨")
    if changed:
        store.put(pre_measures=settled)


def recover_pre_measures(repo: str, o: dict) -> None:
    """Transition any interrupted `pre_measures` entry out of `status='running'` on server restart."""

    store = oneshot_spec.store(repo)
    _recover_pre_entry(store, o)
    for lane in oneshot_slice.lanes(o):
        with oneshot_slice.at(lane["id"]):
            _recover_pre_entry(store, lane)


oneshot_spec.RECOVERS.append(recover_pre_measures)


def _mark_aborted_record(store, record: dict) -> None:
    if record.get("status") != "running":
        return
    with oneshot._lock:
        o = store.get()
        record.update(status="stopped", ended_at=time.time(), error="예기치 않은 오류로 중단됨")
        runs = [record if r["n"] == record["n"] else r for r in o.get("pre_measures") or []]
        store.put(pre_measures=runs)


def evaluate(repo, store, halt, entry, record, env, hide, previous):
    out = store.folder / "pre-measure" / str(record["n"])
    raw = out / ".raw"
    errors = []
    guards = {}
    exit_code = 0
    profiles = []
    queue_error = None

    def run(_, spec, tree):
        nonlocal exit_code
        cut, exit_code = execute(tree, spec["oneshot"], raw, entry, halt, env, hide, guards, repo, profiles,
                                 state_key=store.key)
        errors.append(cut)
        return lambda: None

    def moved(*_):
        errors.append("빌드를 통과한 작업트리가 바뀌었습니다.")

    try:
        raw.mkdir(parents=True)
        try:
            for path in (raw, store.folder, Path(oneshot_spec.spec_of(repo)["worktree"])):
                hide.update({str(path): "[경로]", path.as_posix(): "[경로]"})
            oneshot_review.holding(repo, "사전 측정 평가", run, again=moved)
            if not errors:
                errors.append("작업트리를 사용할 수 없습니다.")
        except gpu_queue.QueueError as exc:
            queue_error = shared(masked(str(exc), hide))
        except Exception as exc:
            errors.append(f"평가 실행 오류 ({type(exc).__name__})")
        finally:
            evidence_error, unverified = preserve(raw, out, entry, record, hide)
            errors.append(evidence_error)
        with oneshot._lock:
            o = store.get()
            stopped = o.get("stopped") or previous
            if halt.superseded():
                record.update(status="stale", error="비밀 값이 바뀌었습니다.")
            elif halt.is_set() and not guards:
                record.update(status="stopped", error="평가를 중단했습니다.")
            elif queue_error is not None and not guards:
                record.update(status="stopped", error=queue_error, source="gpu_queue")
                if not stopped:
                    stopped = dict(reason="measure", state=o["stage"], source="gpu_queue", detail=queue_error,
                                   pre_measure=True)
            else:
                errors.append(queue_error)
                settle(record, guards, errors, exit_code, unverified, hide)
            try:
                written(out / "manifest.json", encoded(record))
            except OSError:
                record.update(status="failed", error="manifest.json 보관 실패")
            runs = [record if r["n"] == record["n"] else r for r in o["pre_measures"]]
            store.put(pre_measures=runs, working=None, stopped=stopped)
    finally:
        RUNNING.pop(store.key, None)
        gate_resources.PRE_LIVE.pop(store.key, None)
        _mark_aborted_record(store, record)
        with oneshot._lock:
            if HALTS.get(store.key) is halt:
                del HALTS[store.key]
    _finish_profiles(profiles, record, repo, hide)
    if record["status"] == "passed":
        continue_review(repo)


def _finish_profiles(profiles, record, repo, hide):
    for prof in profiles:   # only a passed evaluation measured the workload it declares
        if record["status"] == "passed":
            try:
                prof.confirm()
            except gpu_queue.QueueError as exc:
                # The evidence already passed. A missing cached profile leaves the next request exclusive.
                errorlog.record("pre-measure-profile", gpu_queue.QueueError(masked(str(exc), hide)), repo=repo)
        else:
            prof.drop()
