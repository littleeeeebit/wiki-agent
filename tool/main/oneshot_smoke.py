"""oneshot step 22: the stage smoke between the build's gate and the measurement.

`.wiki/measure.json`'s `smoke` (`declared`) names a fixed short input and the program's stages in order. The build
check runs them on the built HEAD (`smoked`), the program's own code and watch, never a test double. A stage's key
is the key before it and the Git blob ids of the files it owns (`keys`), so a smoke run again reruns only from the
first stage whose code, or whose input, changed. `docs/plans/oneshot/22-stage-smoke-before-measurement.md`.
"""

from __future__ import annotations

import math
import re
import shutil
import stat
import time
from pathlib import Path, PurePosixPath

from common import errorlog, masked
from . import oneshot_convergence_pause as pause
from .oneshot_cache_keys import SKIPPED, digest, revision as cache_revision

from . import oneshot, oneshot_build, oneshot_gate_failure, oneshot_measure_app as product, oneshot_measure_scope, oneshot_runtime, oneshot_slice, oneshot_spec, specs
from .oneshot_eval_view import SMOKE_DONE as DONE, SMOKE_KEYS as LAST_KEYS

import gpu_queue
import gpu_profile

SID = re.compile(r"[a-z][a-z0-9_]{0,40}")
MAX_MINUTES = 60


def _owns(scope: dict, where: str) -> list[str]:
    owns = scope.get("owns")
    if not isinstance(owns, list) or not owns or not all(isinstance(p, str) and p.strip() for p in owns):
        raise ValueError(f"{where}: `owns` 는 이 단계만의 소스 파일 경로 패턴 목록이다 (worker/runners/dbs/**)")
    return [p.strip() for p in owns]


def declared(value, metrics=()) -> dict:
    """`smoke` as the server runs it; `ValueError` says what is wrong, in the owner's words."""

    if not isinstance(value, dict):
        raise ValueError("`smoke` 는 input 과 stages 를 담은 객체다 — 실측 전에 짧은 입력으로 프로그램의 단계를 "
                         "실제로 돌려 보는 검사다")
    given = value.get("input")
    if not isinstance(given, dict) or not isinstance(given.get("command"), str) or given["command"].count("{out}") != 1:
        raise ValueError("`smoke.input.command` 는 스모크 입력을 결과 폴더 자리 `{out}` 에 한 번 만드는 명령이다 — "
                         "실측 입력의 앞부분을 짧게 자른다")
    stages = value.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("`smoke.stages` 는 프로그램의 단계를 순서대로 적은 목록이다 — 단계마다 id, owns, command, minutes")
    out = []
    for n, s in enumerate(stages):
        where = f"smoke.stages[{n}]"
        if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not SID.fullmatch(s["id"]):
            raise ValueError(f"{where}: `id` 전체가 `{SID.pattern}` 형식이어야 합니다 (예: separate).")
        owns = _owns(s, f"{where} {s['id']}")
        command = s.get("command")
        if not isinstance(command, str) or any(command.count(k) != 1 for k in ("{in}", "{out}", "{data}")):
            raise ValueError(f"{where} {s['id']}: `command` 는 `{{in}}`(앞 단계의 결과), `{{out}}`(이 단계의 결과), "
                             "`{data}`(프로그램의 준비된 데이터 폴더)를 한 번씩 담은 명령이다")
        minutes = s.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_MINUTES:
            raise ValueError(f"{where} {s['id']}: `minutes` 는 그 단계가 아무것도 출력하지 않고 이만큼 지나면 멈췄다고 "
                             f"보는 분, 1–{MAX_MINUTES} 다")
        out.append({"id": s["id"], "owns": owns, "command": command.strip(), "minutes": minutes})
        if "evidence_metrics" in s:
            ids = s["evidence_metrics"]
            allowed = {m["id"] for m in metrics if not m.get("person") and not isinstance(m["pass"]["value"], bool)}
            if (not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k in allowed for k in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError(f"{where}: `evidence_metrics` 에 자동 측정 숫자 지표 ID를 중복 없이 하나 이상 적으세요.")
            out[-1]["evidence_metrics"] = ids
    if len({s["id"] for s in out}) != len(out):
        raise ValueError("`smoke.stages` 의 id 가 겹친다")
    source = {"command": given["command"].strip()}
    if "owns" in given:
        source["owns"] = _owns(given, "smoke.input")
    return {"input": source, "stages": out}


def keys(files: dict[str, str], smoke: dict, contract: list[str] | set[str]) -> tuple[str, list[str]]:
    """Key the short input and its consumers from the same Git blobs at the built HEAD."""

    given = smoke["input"]
    scopes = [{"id": "smoke.input", "owns": given.get("owns", [])}, *smoke["stages"]]
    owner: dict[str, str] = {}
    for f in files:
        mine = [s["id"] for s in scopes if any(PurePosixPath(f).full_match(p) for p in s["owns"])]
        if len(mine) > 1:
            raise ValueError(f"`{f}` 를 스모크 단계 {', '.join(mine)} 가 함께 가진다 — 한 단계의 `owns` 에만 둔다")
        if mine:
            owner[f] = mine[0]
    shared = sorted((f, b) for f, b in files.items()
                    if f not in owner and f not in contract and not f.startswith(SKIPPED))
    # Preserve command-only caches for plans without tracked input dependencies.
    seed = given["command"]
    if given.get("owns"):
        seed = (seed, sorted((f, b) for f, b in files.items() if owner.get(f) == "smoke.input"))
    key, out = digest("base", seed, shared), []
    for s in smoke["stages"]:
        key = digest(key, s["id"], s["command"], sorted((f, b) for f, b in files.items() if owner.get(f) == s["id"]))
        out.append(key)
    return digest(seed), out


class _OutstandingInput(str):
    """Carry the failure through build_check until it has discarded superseded attempts."""


def smoked(path: Path, run, spec: dict) -> str:
    """At the build's check, after the program started and answered: every stage of the plan's `smoke`, each
    reused while its key holds, run from the first that changed; empty when all pass, or why not."""

    from . import oneshot_measure

    o = spec["oneshot"]
    if run is not None:
        run.smoke_observation = None
    if (o["stage"] == "measure" and o.get("fix") == "measure") or (
            oneshot_slice.verifying(spec) and oneshot_measure_scope.is_measurement_fix(spec)):
        specs.note(run, "실측 수리 후에는 스모크를 건너뛰고 실제 에피소드를 다시 실행합니다.")
        return ""
    why = oneshot_measure.build_check(path, run, spec, stages)
    if why and oneshot_gate_failure.QUOTA_RE.search(why):
        raise oneshot_build.OwnerAction(
            f"외부 API 잔액이나 결제 한도를 확인한 뒤 [재개]를 눌러 주세요.\n\n{why}")
    if isinstance(why, _OutstandingInput) and not run.halt.is_set() and not oneshot.runtime.stopping.is_set():
        raise oneshot_build.OwnerAction(str(why))
    return why


def ram_floor(smoke: dict, folder: Path, input_key: str, stage_keys: list) -> float | None:
    """The largest minimum free RAM of the steps this run executes: the smoke's own, its input's, and each stage's
    that will run now. None when none of them declares one — the queue default applies."""

    needed = [smoke.get("resources", {}).get("ram_gb", 0)]
    if not (folder / "input" / input_key[:16] / DONE).is_file():
        needed.append(smoke["input"].get("resources", {}).get("ram_gb", 0))
    for s, key in zip(smoke["stages"], stage_keys):
        if not (folder / s["id"] / key[:16] / DONE).is_file():
            needed.append(s.get("resources", {}).get("ram_gb", 0))
    return max(needed, default=0) or None


def cache_folder(spec, local, *, read_only=False):
    if not oneshot_slice.current(spec):
        return local
    return oneshot.folder(f"spec-{spec['repo']}", read_only=read_only) / "smoke"


def cached_stages(spec, local, head):
    """Only use the shared directory with the exact keys recorded for this lane and build."""
    at, revision, keys = LAST_KEYS.get(local, (None, None, {}))
    if not keys or at != head or revision != cache_revision(spec["oneshot"]):
        return local, {}
    shared = cache_folder(spec, local, read_only=True)
    return (shared if shared.is_dir() else local), keys


def _comparison(o, plan, files, contracts, input_key, env):
    public = {}
    for x in plan.get("inputs", []):
        if not env.get(x["env"]):
            return ""
        if x["kind"] == "text":
            public[x["env"]] = env[x["env"]]
        elif not (o.get("smoke_revision") or {}).get("ts"):
            return ""  # Credentials have no content fingerprint.
    return digest(o.get("active_slice"), o.get("design_head"), o.get("tests_head"),
                  sorted((f, files.get(f)) for f in contracts), plan["smoke"], plan.get("metrics"),
                  plan.get("episodes"), plan.get("inputs"), input_key, public)


def _revision(o):
    return digest(o.get("run"), o.get("active_slice"), o.get("design_head"), o.get("tests_head"), cache_revision(o))


def latest_failure(o):
    for trial in reversed((o.get("rrsi") or {}).get("history") or []):
        if (trial.get("smoke_replay") or trial.get("verdict") == "pending"
                or trial.get("verdict") == "blocked" and trial.get("report_only")):
            continue
        failure = trial.get("smoke_failure") or {}
        if (trial.get("verdict") == "rejected" and failure.get("scope") and failure.get("stage")
                and failure.get("cause") and failure.get("key")):
            return trial
        break
    return {}


def observation(o):
    trial = latest_failure(o)
    failure = trial.get("smoke_failure") or {}
    if not trial.get("ts") or failure.get("revision") != _revision(o):
        return {}
    trial_id = digest(trial["ts"], failure["scope"], failure["key"])[:16]
    return {"reference": f"smoke-fault:{trial_id}:{failure['stage']}", "stage": failure["stage"],
            "cause": failure["cause"]}


def _cause(said, hide, stage):
    """None excludes infrastructure failures. An empty diagnosis still records a failed stage."""
    clean = errorlog.redact(masked(said, hide))
    if (oneshot_gate_failure._category_of(clean) != "code_defect"
            or oneshot_gate_failure.TRANSIENT_NET_RE.search(clean)
            or re.search(r"(?i)\b(?:\w*Timeout(?:Error)?|Connection\w*Error|ECONNRESET|ECONNREFUSED|ETIMEDOUT|"
                         r"KeyboardInterrupt|cancelled|canceled|CancelledError|unauthorized|forbidden|"
                         r"(?:401|402|403|429|50[0234])(?!\s*(?:ms|s)\b))\b", clean)):
        return None
    clean = "\n".join(line for line in clean.splitlines()
                      if not re.search(r"(?i)\b\w*warn(?:ing)?\b|\bexit(?:ed)? (?:with )?(?:code|status)\b", line))
    for line in reversed(clean.splitlines()):
        if (line.strip().startswith(stage + ":")
                and re.search(r"(?i)\b(?:exceeded|violated|over budget|mismatch|invalid|rejected)\b|초과", line)):
            return line.strip()[:220]
    targets = oneshot_gate_failure._failed_tests([], clean, "")
    errors = re.findall(r"\b\w*(?:Error|Exception|Panic)\b.*|panicked at.*", clean)
    if not errors:
        errors = re.findall(r"(?im)^.*(?:error:|failed|failure|missing|실패|오류).*", clean)
    return " ".join([*targets, *errors[-1:]]).strip()[:220]


def _subconditions(out, binding, ids, plan, hide):
    """Only the host's bound comparison leaves the stage, never notes or other report fields."""
    from .oneshot_measure_plan import label_of, plain, report_of

    if binding:
        try:
            if not plain(out, stat.S_IFDIR) or not plain(out / DONE):
                return {}
            with (out / DONE).open("rb") as marker:
                if marker.read(len(binding) + 1) != binding.encode():
                    return {}
        except OSError:
            return {}
    metrics = [m for m in plan["metrics"] if m["id"] in ids]
    report = report_of(out, {"metrics": metrics, "inputs": []}, hide)
    return {m["id"]: {"actual": m["value"], "op": m["pass"]["op"], "limit": m["pass"]["value"],
                      "unit": masked(m.get("unit", ""), hide)[:32], "value": int(m["ok"])}
            for m in report.get("metrics", ()) if m["value"] is not None and label_of(m["pass"]["value"], hide) is None}


def stages(path, run, spec, plan, env, hide, halt) -> str:
    o = spec["oneshot"]
    if run is not None:  # A credential change can restart this check within the same turn.
        run.smoke_failure, run.smoke_replay, run.smoke_observation = None, False, None
        run.smoke_failed_stage = ""
    try:
        smoke, local = plan["smoke"], oneshot_spec.store(spec["repo"]).folder / "smoke"
        folder = cache_folder(spec, local)
        head = oneshot_build.head(path)
        # A previous slice's tests remain tracked after merge. Runner configuration still affects shared code.
        contracts = o.get("contract") or []
        if folder != local:
            parts = [o, *oneshot_slice.merged_parts(spec)]
            contracts = set(oneshot_slice._union(parts, "contract")) - set(oneshot_slice._union(parts, "runner_config"))
        files = specs.tracked_blobs(path, head)
        input_key, stage_keys = keys(files, smoke, contracts)
        stamp = cache_revision(o)
        if stamp:
            input_key = digest(input_key, stamp)
            stage_keys = [digest(key, stamp) for key in stage_keys]
        if revision := o.get("smoke_revision"):
            if revision.get("env") in env and any(x["kind"] == "secret" and x["id"] == revision["id"]
                                                  and x["env"] == revision["env"] for x in plan["inputs"]):
                specs.note(run, f"서버 스모크 환경에 {revision['id']} ({revision['env']}) 적용 · 변경 시각 "
                                + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(revision["ts"])))
        ordered = tuple(s["id"] for s in smoke["stages"])
        LAST_KEYS[local] = (head, stamp, dict(zip(ordered, stage_keys)))
        data = product.folder(spec) / "data"
        data.mkdir(parents=True, exist_ok=True)
        # Cached input/stages acquire zero scheduler slots; uncached steps admit individually.
        given = folder / "input" / input_key[:16]
        if why := step(path, run, o, env, hide, halt, "input", smoke["input"]["command"], given, {}, 30,
                       (spec["repo"], "smoke.input", head, smoke["input"].get("resources", {}))):
            return why
        before = given
        comparison = _comparison(o, plan, files, contracts, input_key, env)
        observe = (run is not None and head and comparison and o.get("design_head") and o.get("tests_head")
                   and contracts and all(files.get(f) for f in contracts))
        passed, failed = [], ""
        evidence = {s["id"]: dict.fromkeys(s["evidence_metrics"]) for s in smoke["stages"] if s.get("evidence_metrics")}
        for s, key in zip(smoke["stages"], stage_keys):
            out = folder / s["id"] / key[:16]
            binding = digest(comparison, s["id"], key) if observe and s["id"] in evidence else ""
            if (out / DONE).is_file():
                specs.note(run, f"스모크 {s['id']}: 바뀐 것이 없어 앞선 결과를 다시 쓴다")
            else:
                why = step(path, run, o, env, hide, halt, s["id"], s["command"], out,
                           {"{in}": before, "{data}": data}, s["minutes"],
                           (spec["repo"], f"smoke.{s['id']}", head, s.get("resources", {})),
                           comparison=comparison, key=key, binding=binding)
                if why:
                    if run is not None and run.smoke_failed_stage == s["id"] and not halt.is_set():
                        keys_used = {k for row in plan.get("chapters", ()) if row.get("smoke_stage") == s["id"]
                                     for k in row.get("cache_key_inputs", ())}
                        missing = [x["id"] for x in plan.get("inputs", ()) if x["kind"] == "text" and not x.get("resolve")
                                   and x["env"] in keys_used and not env.get(x["env"])]
                        if missing:
                            return _OutstandingInput(
                                f"스모크 {s['id']} 단계에 아직 제공되지 않은 입력이 있습니다. "
                                f"실측 입력란에 {', '.join(missing)} 값을 넣고 [재개]를 눌러 주세요.\n\n{why}")
                    if not observe or run.smoke_replay or run.smoke_failed_stage != s["id"]:
                        return why
                    failed = s["id"]
            if binding:
                rows = evidence[s["id"]]
                rows.update(_subconditions(out, "" if failed else binding, rows, plan, hide))
            if failed:
                break
            passed.append(s["id"])
            before = out
    except ValueError as exc:
        return masked(str(exc), hide)
    if specs.dirty(path):
        return why or "스모크가 작업트리를 바꿨다 — 단계가 쓰는 파일은 `{out}` 이나 `{data}` 에 둔다"
    if observe and not halt.is_set():
        run.smoke_observation = (head, comparison, ordered, tuple(passed), failed)
        if evidence:
            run.smoke_observation += (evidence,)
    if why:
        return why
    specs.note(run, f"스모크 통과 · 단계 {len(smoke['stages'])}개")
    return ""


def step(path: Path, run, o: dict, env: dict, hide: dict, halt, name: str, command: str, out: Path,
         places: dict[str, Path], minutes: int, scope=("", "smoke", "", None), *, holder=None,
         comparison="", key="", binding="") -> str:
    """One run of `command` into `out`, kept only when it passes; the input is made once and kept likewise. The
    run is profiled under `scope`: (repo, phase, head, effective resources), under its own queue grant when
    `holder` is omitted."""

    if (out / DONE).is_file():
        return ""
    with pause.suspend(scope[0], "runtime_lock"), oneshot_runtime.installing(out, halt=halt):
        if (out / DONE).is_file():
            return ""
        prior = latest_failure(o).get("smoke_failure", {}) if run is not None and comparison else {}
        if prior.get("scope") != comparison or prior.get("stage") != name:
            prior = {}
        if prior and prior["key"] == key and not halt.is_set():
            run.smoke_replay = True
            return f"스모크 실패 — {name}: {prior['cause']} (이전 실패 재사용)"
        evidence = {"scope": comparison, "key": key, "stage": name, "revision": _revision(o),
                    "previous": prior.get("cause"), "handoff": bool(prior.get("previous"))}
        return _run_step(path, run, o, env, hide, halt, name, command, out, places, minutes, scope, holder,
                         evidence=evidence if key and run is not None else None, binding=binding)


def _run_step(path, run, o, env, hide, halt, name, command, out, places, minutes, scope, holder, *, evidence=None, binding=""):
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    repo, phase, head, resources = scope
    env = {**env, **oneshot_runtime.shared_env(repo)}
    resources = resources or {}
    fingerprint = gpu_profile.fingerprint(command=command, head=head, cwd=str(path), tree=str(path), env=env,
                                          tools=gpu_profile.tools(o))
    if repo:
        places = {"{runtime}": Path(env["ONESHOT_SHARED_RUNTIME"]), **places}
    for place, where in {"{out}": out, **places}.items():
        command = command.replace(place, oneshot_build.literal(where.as_posix()))
    specs.note(run, f"스모크 {name}: 실행한다")
    data_dir = places.get("{data}")
    keys_ = gpu_queue.conflicts(roots=[*([data_dir] if data_dir else []), out])
    req = gpu_profile.request(resources, repo, phase, fingerprint, keys=keys_)
    with pause.launched(repo, "smoke", halt, say=lambda line: specs.note(run, line), request=req) as owned, \
            gpu_queue.grant_scope(owned), \
            gpu_profile.watch(repo, phase, fingerprint, holder=holder or owned, resources=resources) as prof:
        code, said, cut = specs.gate(oneshot_build.run_as(command, o, path), path, halt, env=env, timeout=math.inf,
                                     idle=minutes * 60, hide=hide)
        prof.bounded = not (cut or code or halt.is_set())
    if cut or code or halt.is_set():
        if evidence and not cut and code and code > 0 and not halt.is_set():
            cause = _cause(said or "", hide, name)
            if cause is not None:
                run.smoke_failed_stage = name
            if cause:
                run.smoke_failure = {**evidence, "cause": cause}
                return f"스모크 실패 — {name}: {cause}"
        return (f"스모크 실패 — {name}: " + (cut or f"명령이 {code} 로 끝났다") +
                f"\n{errorlog.redact(masked(said or '', hide)).strip()[-1500:]}")
    (out / "smoke.log").write_text(said or "", encoding="utf-8")
    (out / DONE).write_text(binding, encoding="utf-8")
    return ""
