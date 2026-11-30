"""Plan 15b: the build asks the server to measure (`measure-request`), and the server answers with a trial.

A build turn may close with a fenced `measure-request` block. It names nothing: a trial runs the contract's script
whole, in `auto` mode, as the automatic measurement does. `refused` says where the block is not taken; `accepted`
records the trial against the worktree's `HEAD` and returns what runs once the turn has let the tree go: the
worktree's cached CLI closed (which ends every background task the turn left), then `trial` on its own thread.

`trial` holds the worktree as the run's measurement does (`oneshot_review.holding`, on the recorded commit), runs the
run's gate, freezes its output into `measure-app\\trial\\app`, starts it with `measure-app\\trial\\data`, runs the
script under a GPU place and the lease, and sends the result back as the next build turn, at the same stage. A trial
is the build's diagnosis: it never passes or fails the run, and the run's measurement, `measure-app\\app` and
`measure-app\\data` are not touched. Its state is the run's `trials` list, apart from `measures`.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter

from common import masked

import gpu_queue
import owner_data

from . import oneshot, oneshot_build, oneshot_desktop, oneshot_measure as measured, oneshot_spec, runtime, specs, work
from . import oneshot_measure_app as product, oneshot_owner_data

router = APIRouter()
BLOCK = "measure-request"
REQUEST = re.compile(rf"^```{BLOCK}[ \t]*\r?\n(?:.*?\n)?```[ \t]*$", re.M | re.S)
RUNNING: dict[str, dict] = {}   # repo -> the running trial's card fields, `halt` included
ENDS = ("passed", "failed", "input", "superseded", "stopped", "interrupted", "gate")


class Quiet(SimpleNamespace):
    """The gate's turn stand-in: its notes kept, shown to no one."""

    def put(self, event: dict) -> None:
        self.notes.append(event.get("text", ""))


def requested(final: str) -> bool:
    """The turn's final answer closes with a `measure-request` block."""

    return bool(REQUEST.search(final or ""))


def refused(path: Path, spec: dict, stage: str) -> str:
    """Why this turn's request is not taken; `""` when it is."""

    if stage != "build":
        return f"`{BLOCK}` 는 빌드 턴에서만 받는다 — 이 턴은 `{stage}` 단계다"
    try:
        plan = measured.planned(path, spec, "HEAD")
    except ValueError as exc:
        return f"`{BLOCK}` 를 받지 않았다 — HEAD 에 실측 계획이 없다: {exc}"
    if "app" not in plan:
        return (f"`{BLOCK}` 를 받지 않았다 — `serve` 계획은 데이터 폴더를 두지 않아 시험 실측을 run 의 실측과 떼어 둘 수 "
                "없다. 계약이 데이터 폴더를 둘 때까지는 시험 실측이 없다")
    # As the gate reads the tree: the app's own records excluded, a failed status read as dirty.
    if dirty := [line for line in specs.status(path).stdout.splitlines() if line.strip()]:
        files = ", ".join(line[3:] for line in dirty[:10])
        return f"`{BLOCK}` 를 받지 않았다 — 커밋하지 않은 파일이 있다: {files}. 재고 싶은 것을 커밋하고 다시 요청한다"
    return ""


def folder(spec: dict) -> Path:
    """The trial's own copy and data, kept from one trial to the next, apart from the measurement's."""

    return product.folder(spec) / "trial"


def apart(spec: dict) -> str:
    """Why the trial's folders could reach the measurement's; `""` when they are plain, contained and disjoint. A
    link or junction anywhere on the trial's side could point its copy's refresh or its program's data at the
    measurement's `app` or `data`."""

    from common import is_junction

    base, own = product.folder(spec), folder(spec)
    for p in (own, own / "app", own / "data", own / "data" / "runtime"):
        if p.is_symlink() or is_junction(p):
            return f"시험 실측 폴더 `{p}` 가 링크다 — 실측 폴더에 닿을 수 있어 시험 실측을 하지 않았다"
    real = {name: (base / name).resolve() for name in ("app", "data")}
    for p in (own, own / "app", own / "data"):
        mine = p.resolve()
        if any(mine == r or mine.is_relative_to(r) or r.is_relative_to(mine) for r in real.values()):
            return f"시험 실측 폴더 `{p}` 가 실측 폴더와 겹친다 — 시험 실측을 하지 않았다"
    return ""


def seeded(spec: dict) -> bool:
    """The first trial's runtime, copied on this PC from the measurement's set-up `data\\runtime` (owner,
    2026-11-30): a trial never downloads the runtime the measurement already holds. Only the runtime: settings,
    sign-ins and sessions stay the measurement's. The original is only read. True when it copied."""

    source, into = product.folder(spec) / "data" / "runtime", folder(spec) / "data" / "runtime"
    if into.exists() or not (source / "setup.sqlite3").is_file():
        return False
    part = into.with_name("runtime.part")   # a copy cut short is never taken for a set-up runtime
    shutil.rmtree(part, ignore_errors=True)
    shutil.copytree(source, part, symlinks=True)
    part.rename(into)
    return True


def entry(o: dict, n: int) -> dict:
    return next((t for t in o.get("trials") or [] if t["n"] == n), {})


def saved(repo: str, n: int, **fields) -> dict:
    """Trial `n`'s record updated, under the lock every record change takes."""

    with oneshot._lock:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        trials = [{**t, **fields} if t["n"] == n else t for t in o.get("trials") or []]
        return oneshot_spec.saved(repo, oneshot={"trials": trials})["oneshot"]


def taken(path: Path, run, spec: dict, final: str, stage: str):
    """A build turn's request judged (`oneshot_build.judged_turn`): `""` when it asks for none, why it is refused,
    or, accepted, what runs once the turn has let the tree go. The build session's data watch is read first."""

    if not requested(final):
        return ""
    if why := refused(path, spec, stage) or oneshot_owner_data.joined(spec["repo"], run, ""):
        return why
    commit = specs.sh(["git", "rev-parse", "HEAD"], path).stdout.strip()
    specs.note(run, f"시험 실측 요청을 받았다 · {commit[:12]}")
    return accepted(spec["repo"], path, commit, getattr(run, "chat", None))


def accepted(repo: str, path: Path, commit: str, asking=None):
    """The request recorded against `commit`, the run `working` on it until it ends; what runs once the turn has
    let the tree go. `asking` is the requesting turn's CLI session: only that one is closed."""

    with oneshot._lock:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        trials = list(o.get("trials") or [])
        n = len(trials) + 1
        trials.append({"n": n, "head": commit, "ts": time.time(), "status": "queued"})
        oneshot_spec.saved(repo, oneshot={"trials": trials, "trial_head": commit, "working": "trial"})

    def dispatched() -> bool:
        # The turn's leftovers end with its CLI's job: its background shells and GPU runners go with it, a runner's
        # holder note left standing for the lease to wait on. The next turn resumes the conversation. A session a
        # newer turn put in its place meanwhile is that turn's, and is left alone.
        with work._lock:
            chat = work._sessions.get(str(path))
            if chat is not None and (asking is None or chat is asking):
                work._sessions.pop(str(path), None)
            else:
                chat = None
        if chat is not None:
            chat.close()
        threading.Thread(target=trial, args=(repo, n), daemon=True, name=f"oneshot-trial-{repo}").start()
        return True

    return dispatched


def trial(repo: str, n: int) -> None:
    """Trial `n`: built from its recorded commit by the run's gate, frozen into its own folder, measured."""

    from . import oneshot_review   # it imports the measurement

    halt = measured.Halted()

    def body(store, spec, tree):
        o, record = spec["oneshot"], entry(spec["oneshot"], n)
        RUNNING[repo] = {"n": n, "head": record["head"], "ts": time.time(), "halt": halt, "cut": None}
        saved(repo, n, status="running", started=time.time())
        return run(repo, store, spec, tree, o, record, halt)

    def superseded(_repo, store, why, _build="build"):
        return later(repo, n, {"status": "superseded", "error": why}, halt)

    try:
        oneshot_review.holding(repo, "시험 실측", body, passed="trial_head", again=superseded)
    except Exception as exc:  # noqa: BLE001 -- settled below with its reason, never left running
        unsettled(repo, n, f"시험 실측이 예상하지 못한 오류로 멈췄다 — {type(exc).__name__}: {exc}")
        raise
    finally:
        RUNNING.pop(repo, None)
        unsettled(repo, n, "시험 실측을 시작하지 못했다 — 작업트리를 다른 턴이 쓰고 있었거나 서버가 멈췄다")


def unsettled(repo: str, n: int, why: str) -> None:
    """Trial `n` still `queued` or `running` once its worker is gone: saved `failed` with `why`, the run stopped for
    `[재개]` and the next build turn told. A trial that ended is left as it ended."""

    with oneshot._lock:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        if entry(o, n).get("status") not in ("queued", "running"):
            return
        status = "interrupted" if runtime.stopping.is_set() else "failed"
        t = {**entry(o, n), "status": status, "error": why, "ended": time.time()}
        oneshot_spec.saved(repo, oneshot={"trials": [t if x["n"] == n else x for x in o["trials"]],
                                          "working": None, "trial_note": note(t)})
        if not o.get("stopped"):   # `holding` may have stopped the run itself, with its own reason
            oneshot_spec.store(repo).stop("restart" if status == "interrupted" else "block",
                                          f"{why} — `[재개]` 하면 다음 빌드 턴에 알린다")


def run(repo: str, store, spec: dict, tree: Path, o: dict, record: dict, halt):
    """The trial's build and measurement under the hold; returns the save `holding` calls once the tree checks."""

    n = record["n"]
    watch = oneshot_owner_data.measured(tree)   # the owner's real folders, over the gate, the launch and the script
    try:
        fields = measuring(repo, store, spec, tree, o, record, halt)
    finally:
        seen = owner_data.reason(watch.close())
    if seen:   # a change to the owner's data fails the trial, whatever it measured
        fields = {**fields, "status": "stopped" if fields["status"] == "stopped" else "failed", "watch": masked(seen),
                  "error": "; ".join(filter(None, [fields.get("error"), masked(seen)]))}
    return later(repo, n, fields, halt)


def measuring(repo: str, store, spec: dict, tree: Path, o: dict, record: dict, halt) -> dict:
    """The trial's gate, copy, launch and script; the fields its end saves."""

    try:
        plan = measured.planned(tree, spec, record["head"])
        gate = oneshot_build.run_as(o["gate"], o, tree)
    except ValueError as exc:
        return {"status": "failed", "error": str(exc)}
    if why := apart(spec):
        return {"status": "failed", "error": why}
    notes: list[str] = []
    began = time.time()
    verdict = oneshot_build.judged(tree, Quiet(halt=halt, notes=notes, chat=SimpleNamespace(id="", parent_id="")),
                                   spec, [gate], oneshot_build.toolchain(spec))
    if halt.is_set():
        return {"status": "stopped"}
    if not verdict["ok"]:
        return {"status": "gate", "error": verdict["reason"], "tail": (verdict.get("tail") or "")[-3000:]}
    if verdict["head"] != record["head"]:
        return {"status": "superseded", "error": "게이트 뒤 HEAD 가 바뀌었다"}
    run = plan["app"]["run"]
    if why := oneshot_desktop.built(tree, {"run": run, "installer": ""}):
        return {"status": "gate", "error": why}
    program = tree / (run.get("folder") or ".") / run["program"]   # the gate's output, as `built` reads it
    written = os.path.getmtime(program) if program.is_file() else None
    try:
        env, hide = measured.env_of(spec, plan)
    except ValueError as exc:
        return {"status": "failed", "error": str(exc)}
    env[product.MODE] = "auto"
    out = store.folder / "trial" / f"t{record['n']}-{record['head'][:12]}"
    raw = out.with_name(out.name + ".raw")
    if why := measured.fresh(out, raw):
        return {"status": "failed", "error": why}
    try:
        seeded(spec)
    except OSError as exc:
        return {"status": "failed", "error": f"시험 실측의 런타임을 복사하지 못했다 — {exc}"}
    code, text, cut, failed, build = None, "", None, None, None
    try:
        with gpu_queue.launched(f"trial {record['n']}", halt, floor=True,
                                ahead=lambda wait: RUNNING.get(repo, {}).update(gpu=wait)) as holder, \
                product.started(spec, plan, tree, env, halt, raw / "serve.log", hide, "auto", holder=holder,
                                root=folder(spec)) as build:
            limit = plan["measure"]["minutes"] * 60 + 300
            RUNNING.get(repo, {}).update(cut=time.time() + limit)
            code, text, cut = specs.gate(oneshot_build.run_as(plan["measure"]["command"].replace(
                "{out}", oneshot_build.literal(raw.as_posix())), o, tree), tree, halt, env=env, timeout=limit,
                idle=limit, hide=hide)
    except ValueError as exc:
        cut = masked(str(exc), hide)
    except Exception as exc:  # noqa: BLE001 -- a trial decides nothing: its failure goes back to the build
        failed = masked(f"{type(exc).__name__}: {exc}", hide)
    finally:
        found = measured.report_of(raw, plan, hide, env)
        left = measured.kept_from(raw, out, hide)
    result = {"gate_started": began, "program_written": written, "folder": out.name, "build": build,
              "tail": masked((text or "").strip()[-3000:], hide), "code": code, "clips": measured.clips_of(out, hide)}
    if halt.is_set():
        return {**result, "status": "stopped"}
    if failed or left or found.get("io") or cut:
        return {**result, "status": "failed", "error": "; ".join(filter(None, [failed, left, found.get("io"), cut]))}
    judged = [m for m in found.get("metrics") or [] if not m["person"]]
    status = "input" if "input_error" in found else \
        "failed" if found.get("error") or code or not all(m["ok"] for m in judged) else "passed"
    if status == "passed" and plan["clips"] and not result["clips"]:   # as the automatic measurement judges it
        return {**result, **found, "status": "failed", "error": "변환한 소리를 들어 볼 클립이 `{out}/clips` 에 없다"}
    return {**result, **found, "status": status}


def later(repo: str, n: int, fields: dict, halt=None):
    """The save `holding` calls: `fields` read now, while the names they come from still hold."""

    return lambda: ended(repo, n, fields, halt)


def ended(repo: str, n: int, fields: dict, halt=None):
    """Trial `n` saved with its end, then its result sent back as the next build turn (`note`). A stop pressed by
    the time the end is saved wins over any result, under the lock `stop` sets it under; a stopped or interrupted
    trial leaves the run stopped, its note kept for the build turn `[재개]` sends (`pending`)."""

    with oneshot._lock:
        if halt is not None and halt.is_set():
            fields = {**fields, "status": "stopped"}
        if fields["status"] == "stopped" and runtime.stopping.is_set():
            fields = {**fields, "status": "interrupted"}
        o = saved(repo, n, ended=time.time(), **fields)
        if fields["status"] in ("stopped", "interrupted"):
            oneshot_spec.saved(repo, oneshot={"working": None, "trial_note": note(entry(o, n))})
            oneshot_spec.store(repo).stop("restart" if fields["status"] == "interrupted" else "block",
                                          f"시험 실측 {n}이 멈췄다 — `[재개]` 하면 다음 빌드 턴에 알린다")
            return None
        oneshot_spec.saved(repo, oneshot={"working": None})

    def then() -> None:
        if halt is not None and halt.is_set():   # pressed after the save: the result stays, no turn starts
            oneshot_spec.saved(repo, oneshot={"trial_note": note(entry(oneshot_spec.spec_of(repo)["oneshot"], n))})
            oneshot_spec.store(repo).stop("block", f"시험 실측 {n} 뒤에 멈췄다 — `[재개]` 하면 다음 빌드 턴에 알린다")
            return
        oneshot_build.send(repo, "build", note(entry(o, n)))

    return then


def pending(repo: str, stage: str, text: str) -> str:
    """The build turn `[재개]` sends, with the note of a trial that was stopped or interrupted put first, once."""

    o = oneshot_spec.spec_of(repo)["oneshot"]
    if stage != "build" or not (told := o.get("trial_note")):
        return text
    oneshot_spec.saved(repo, oneshot={"trial_note": None})
    return f"{told}\n\n{text}"


def note(t: dict) -> str:
    """What the build turn after a trial is told: its result, its program's last-write time beside the gate's start,
    the failed metrics and the script's tail."""

    lines = [f"The server ran trial measurement {t['n']} of commit {t['head'][:12]}: {t['status']}."]
    if t.get("error"):
        lines.append(f"Why: {t['error']}")
    if t.get("input_error"):
        lines.append(f"The script called an input wrong (a trial asks the owner nothing): {t['input_error']}")
    if t.get("gate_started"):
        written = t.get("program_written")
        lines.append(f"The gate started at {time.strftime('%H:%M:%S', time.localtime(t['gate_started']))}; the "
                     "measured program was last written "
                     + (time.strftime('%H:%M:%S', time.localtime(written)) if written else "at an unknown time")
                     + (" — before the gate started, so the gate did not rebuild it" if written and written <
                        t["gate_started"] else "") + ".")
    if failed := [m for m in t.get("metrics") or [] if not m.get("person") and not m.get("ok")]:
        lines.append("Failed metrics: " + "; ".join(f"{m.get('id')}={m.get('value')}" for m in failed))
    if t.get("tail"):
        lines.append(f"The script's last output:\n{t['tail']}")
    lines.append(f"Fix what it shows and commit, then close the turn with a `{BLOCK}` block to measure again, or "
                 "with the `done-report` once the build is done.")
    return "\n\n".join(lines)


def interrupted(repo: str, o: dict) -> None:
    """At the server's start: a trial left `queued` or `running` by a server that stopped is `interrupted`; the run
    stops for `[재개]`, and the next build turn is told so."""

    for t in o.get("trials") or []:
        if t.get("status") in ("queued", "running"):
            o = saved(repo, t["n"], status="interrupted", error="서버가 시험 실측 도중 멈췄다", ended=time.time())
            oneshot_spec.saved(repo, oneshot={"working": None, "trial_note": note(entry(o, t["n"]))})
            oneshot_spec.store(repo).stop("restart", f"서버가 시험 실측 {t['n']} 도중 멈췄다 — `[재개]` 하면 다음 "
                                                     "빌드 턴에 알린다")


@router.post("/api/oneshot/spec/{repo}/trial/stop")
def stop(repo: str) -> dict:
    """`[중지]`: the running trial ends `stopped`, and the run stays stopped."""

    with oneshot._lock:   # seen by `ended`, which decides the end under it
        if (now := RUNNING.get(repo)) is not None:
            now["halt"].flag()
    if now is not None:
        now["halt"].settled()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def view(o: dict, repo: str) -> dict:
    """The card's `시험 실측` section: the running trial and the finished ones, at every build stage."""

    now = RUNNING.get(repo)
    return {"running": {k: v for k, v in now.items() if k != "halt"} if now else None,
            "trials": [{k: t.get(k) for k in ("n", "head", "ts", "started", "ended", "status", "error", "folder",
                                              "gate_started", "program_written")}
                       for t in reversed(o.get("trials") or [])]}


oneshot_spec.VIEWS.append(lambda spec: {"trial": view(spec["oneshot"], spec["repo"])})
oneshot_spec.RECOVERS.append(interrupted)
