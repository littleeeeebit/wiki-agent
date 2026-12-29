"""Plan 18: a real measurement runs its plan's episodes in order and stops at the first that fails.

`docs/plans/oneshot/18-real-measurement-episodes.md` is the design. Each episode is one run of the measuring
command with `ONESHOT_EPISODE` naming it, against the whole real input, while the program keeps running; its
`minutes` only guard a hang. The next measurement by the server starts at the episode that failed, and a pass
that did not start at the first is followed by a whole pass (`oneshot_measure.result`).
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import gpu_profile
from common import errorlog, masked

from . import oneshot_build, oneshot_contract, oneshot_logs, oneshot_measure_app as product, oneshot_measure_scope, oneshot_spec, oneshot_state, specs
from . import oneshot_chapter_engine as chapters, oneshot_stage_cache as stages, oneshot_exclusions as exclusions
from .oneshot_kept import RUNNING, SCRIPT_LOG, kept_from, plain, strict, written


def first_episode(o: dict, plan: dict, how: str, episodes=None) -> int:
    """Where this measurement starts: the server's own at the episode the last one failed in, while the plan still
    has it; the owner's, and every other, at the first."""

    pool = plan["episodes"] if episodes is None else episodes
    ids = [e["id"] for e in pool]
    resume = exclusions.episode(o)
    return ids.index(resume) if how == "auto" and resume in ids else 0


def sequence(o, plan, how, *, spec: dict | None = None):
    episodes = oneshot_measure_scope.slice_episodes(spec or {}, plan)
    if not episodes:
        return []
    first = first_episode(o, plan, how, episodes)
    retry = episodes[first].get("evaluation", {}).get("retry", "current")
    if retry == "all" or episodes[first].get("tier") == "replay":
        return episodes
    related = [e for e in episodes[:first] if e.get("tier") == "replay" or isinstance(retry, list) and e["id"] in retry]
    return related + episodes[first:]


def _timings(record, merged, plan, episode, timings):
    prefix = f"{episode['id']}." if len(plan["episodes"]) > 1 else ""
    merged.setdefault("timings", {}).update({prefix + k: v for k, v in timings.items()})
    if limit := episode.get("max_step_seconds"):
        record.setdefault("timing_limits", {}).update({prefix + k: limit for k in timings})


def folded(raw: Path, merged: dict, episode: str) -> bool:
    """The episode's `report.json` of metrics folded into `merged` and removed, so the next episode writes its own;
    `False`, the file left as it is, when it is not such a report (an input error, or no JSON object)."""

    try:
        if not plain(raw / "report.json"):
            return False
        value = strict((raw / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(value, dict) or "input_error" in value or value.get("error") or not isinstance(value.get("metrics"), dict):
        return False
    merged["metrics"].update(value["metrics"])
    if notes := str(value.get("notes") or "").strip():
        merged["notes"].append(f"[{episode}] {notes}")
    (raw / "report.json").unlink()
    return True


def episode_contracts(record, o):
    return {} if record.get("chapter_id") else oneshot_contract.deferred(o)


def stage_environment(cache, output, launch, plan):
    declared = plan.get("dev_ui") or any(r.get("stage_command") for r in plan.get("chapters", []))
    stages.environment(cache, output, launch, declared)


def isolated_error(record, output, hide):
    if key := record.get("chapter_id"):
        verdict = chapters.results(output).get(key, {})
        if verdict.get("ok") is not True or verdict.get("error"):
            return masked(str(verdict.get("error") or "단독 테스트 통과 기록이 없습니다."), hide)
    return None


def save_stages(cache, output, episode, halt, report, cut, code):
    if not cache:
        return
    tasks = chapters.tasks(chapters.document(output, oneshot_state.STATE))
    if data := getattr(halt, "data", None):
        state, error = oneshot_state.read(data)
        if error:
            return
        tasks.extend(chapters.tasks(state))
    stages.save(cache, output, episode, halt, report, cut=cut, code=code, tasks=tasks)


def current_episode(raw, output, episode, plan):
    if output != raw and plan.get("dev_ui"):
        written(raw / "current-episode.json", json.dumps({"id": episode, "stage_out": str(output / "stages")}))


def save_checkpoints(pending, cache, output, episode, hide):
    if cache and cache.get("dev_ui"):
        try:
            stages.completed(pending or cache, output, episode, hide)
        except (OSError, ValueError, RecursionError):
            pass  # Capture still retains the masked evidence for the owner.


def checkpoint_error(cut, code, halt, found, output, plan, episode, record, hide):
    if not (cut or code or halt.is_set() or "input_error" in found or found.get("error")
            or any(m.get("ok") is False and not m.get("person") and not m.get("informational")
                   for m in found.get("metrics", []))):
        if why := chapters.checkpoints(output, plan, episode["id"], record.get("chapter_id"), hide):
            episode["error"] = why
            return why
    return cut


def judged_metrics(report, how):
    return [m for m in report.get("metrics") or []
            if not m.get("informational") and (how != "auto" or not m.get("person"))]


def marginal_latency(episode, report):
    """Only a complete report can attribute every failure to a measured overrun within 15%."""
    limit, issues = episode.get("max_step_seconds"), report.get("violations")
    if not limit or not issues or not report.get("metrics"):
        return None
    slow = {k: v for k, v in report.get("timings", {}).items() if v > limit}
    if not slow or any(seconds > limit * 115 / 100 for seconds in slow.values()):
        return None
    if any(not isinstance(v, dict) or v["kind"] != "latency" or v["scenario"] not in slow for v in issues):
        return None
    # Match a failed threshold to the measurement itself. A generic false flag is not timing evidence.
    for m in report["metrics"]:
        if m["ok"]:
            continue
        unit = m.get("unit", "").strip().lower()
        if unit not in ("", "s", "sec", "second", "seconds", "초", "ms", "milliseconds", "밀리초"):
            return None
        scale = 1000 if unit in ("ms", "milliseconds", "밀리초") else 1
        if (m["pass"]["op"] not in ("<", "<=") or m["pass"]["value"] != limit * scale
                or not any(m["value"] == t * scale for t in slow.values())):
            return None
    return {"max_step_seconds": limit, "timings": slow, "violations": issues}


_EXTERNAL = re.compile(r"\b(?:upstream|external|remote|network)\b|외부|업스트림|네트워크|https?://[\w-]+\.[\w.-]+", re.I)
_OUTAGE = re.compile(r"\b(?:timed? out|timeout|ETIMEDOUT|ECONNRESET|connection reset|network (?:is )?(?:unavailable|unreachable)|"
                     r"dns (?:resolution )?(?:failed|failure|unavailable|error)|could not resolve host|EAI AGAIN|"
                     r"(?:http(?:/\d(?:\.\d)?)?|status(?: code)?|upstream)\s*[:=]?\s*5\d\d)\b|타임아웃|시간 초과|연결 실패", re.I)
_HARD_FAILURE = re.compile(r"pollution|recall[_ -]?collapse|contract|assert|exception|traceback|\b\w+error\b|panic|crash|"
                           r"오염|계약|예외|단언", re.I)


def confirmation_for(o, tree, episode, report, code, said, output):
    """An episode gets at most one confirmation, even when its second failure has a different cause."""
    if episode.get("tier") == "replay" or not report.get("error") or _HARD_FAILURE.search(said or "") or _HARD_FAILURE.search(report.get("notes", "")):
        return None
    if code == 0 and (slow := marginal_latency(episode, report)):
        if not any(_HARD_FAILURE.search(v["detail"]) for v in slow["violations"]):
            return {"latency_retry": slow}
        return None
    last = exclusions.latest(o)
    if last and last.get("status") == "infra_degraded" and last.get("head") == o.get("built_head"):
        last = next((m for m in reversed(o["measures"]) if m.get("status") != "infra_degraded" and exclusions.current(o, m)), None)
    if not last or not o.get("built_head") or any(last.get(k) for k in ("partial", "manual", "violations", "error", "input_error", "code")):
        return None
    if last.get("n") is not None and last["n"] == o.get("measure_restart_after"):
        return None
    approved = (last.get("owner") or {}).get("approve")
    if approved is False or not (last.get("status") == "passed" or last.get("status") == "owner" and approved is True):
        return None
    if code == 0 and report.get("script_error"):
        reasons = [report["error"]]
    elif code == 0 and report.get("violations") and report.get("metrics") and all(m["ok"] for m in report["metrics"]):
        reasons = []
        for issue in report["violations"]:
            if isinstance(issue, str):
                reasons.append(issue)
            elif issue["kind"] == "upstream":
                reasons.append("upstream " + issue["detail"])
            else:
                return None
    elif code == 75 and not (output / "report.json").exists():  # EX_TEMPFAIL alone is insufficient.
        reasons = (said or "").strip().splitlines()
        if len(reasons) != 1 or len(reasons[0]) > 2000:
            return None
    else:
        return None
    for reason in reasons:
        message = reason.replace("_", " ")
        if (_HARD_FAILURE.search(reason) or re.search(r"localhost|127\.|::1", reason, re.I)
                or not _EXTERNAL.search(message) or not _OUTAGE.search(message)):
            return None
    try:
        parent = specs.sh(["git", "rev-parse", "--verify", o["built_head"] + "^1"], tree, 10)
    except (OSError, subprocess.SubprocessError):
        return None
    if parent.returncode or parent.stdout.strip() != last.get("head"):
        return None
    return {"upstream_retry": {"parent": last["head"], "reasons": reasons}}


def episode_key(plan: dict, o: dict, e: dict, tree: str = "", env=()) -> str:
    """What one episode's measurement depends on: the product's launch config, the script, the episode, the build,
    and the worktree's installed dependencies and resolved tools."""

    head, command = o.get("built_head") or "", plan.get("measure", {}).get("command") or ""
    tools = gpu_profile.tools(o)
    product = gpu_profile.product(plan, head, tree=tree, env=env, tools=tools)
    return gpu_profile.fingerprint(command=f"{e['id']}\n{command}", product_key=product, head=head,
                                   cwd=tree, tree=tree, env=env, tools=tools)


def episode_env(repo, plan, e, env, output, head, *, live=None):
    """Admission and execution must fingerprint the same launch names, including optional stage inputs."""
    launch = {**env, product.EPISODE: e["id"]}
    launch.pop("ONESHOT_FEEDBACK_TOKEN", None)
    chapters.focus_env(specs.SPECS, repo, e["id"], launch)
    stage_environment((RUNNING.get(repo, {}) if live is None else live).get("stage_cache"), output, launch, plan)
    if "listen" in e:
        launch.update(ONESHOT_LISTEN_RUN=output.name, ONESHOT_LISTEN_HEAD=head)
    return launch


def decide_profiles(profiles: list, ok: bool) -> None:
    """Only a complete episode measures the workload its profile names: an incomplete one leaves nothing behind."""

    for prof in profiles:
        if ok:
            prof.confirm()
        else:
            prof.drop()


def scripted(command: str, tree: Path, halt, env: dict, idle: float, hide: dict, log: Path, options: dict,
             key: dict, profiles: list | None = None) -> tuple:
    """The episode's measuring script, sampled by the host's workload profiler while its process tree runs. The
    profile stays pending in `profiles` until the caller confirms the episode was a complete measurement."""

    with gpu_profile.watch(key["repo"], key["phase"], key["fingerprint"], holder=key.get("holder"),
                           resources=key.get("resources"), owner=key.get("owner", False)) as prof:
        prof.deferred = True
        if profiles is not None:
            profiles.append(prof)
        code, said, cut = specs.gate(command, tree, halt, env=env, timeout=math.inf, idle=idle, hide=hide, log=log,
                                     **options)
        prof.bounded = not (cut or code or halt.is_set())
    return code, said, cut


def _initial_record(episodes: list[dict], scoped: list[dict]) -> dict:
    extra = {"partial": True} if len(episodes) != len(scoped) else {}
    return {"from": episodes[0]["id"] if episodes else "", "episodes": [], **extra}


def episodes_run(repo: str, plan: dict, o: dict, tree: Path, raw: Path, env: dict, halt, hide: dict[str, str],
                 how: str, record: dict, holder=None, *, spec: dict | None = None, live=None) -> tuple:
    """The plan's episodes in order from `first_episode`, the program kept running between them, each its own run of
    the measuring command with `ONESHOT_EPISODE` naming it and its own hang guard. It stops at the first episode that
    does not pass; `{out}/report.json` is then every metric measured so far (or that episode's input error, as
    written). Returns `(code, output, cut, episode ids run)` of the last episode run. `holder` is the queue grant
    kept over the measurement: its root is the product, part of each episode's profiled tree."""

    from . import oneshot_ear as ear, oneshot_episode_evaluation as evaluation, oneshot_watch as watch
    from .oneshot_measure_plan import report_of

    live = RUNNING[repo] if live is None else live
    scoped = oneshot_measure_scope.slice_episodes(spec, plan) if spec is not None else plan["episodes"]
    episodes = sequence(o, plan, how, spec=spec)
    record |= _initial_record(episodes, scoped)
    code, texts, cut, ran, merged = None, [], None, [], {"metrics": {}, "notes": []}
    # What the program does is watched in every round (`oneshot_state`); the whole-tree stop only in the server's
    # own, which waits for no person. ponytail: a backend run (no PC program) is watched by its script's output only.
    members = getattr(halt, "members", None)
    bindings = episode_contracts(record, o)
    if bindings:
        record["tests_head"] = o["tests_head"]
    confirmation = None
    while len(ran) < len(episodes):
        e = episodes[len(ran)]
        # An episode must never inherit another episode's video, even on a retry of the same HEAD.
        assets = evaluation.media(plan, e)
        metrics, missing = [], ""
        episodic = "listen" in e or "evaluation" in e or ("max_step_seconds" in e and not plan.get("clips"))
        output = Path(tempfile.mkdtemp(dir=raw.parent, prefix=f"{raw.stem}-{e['id']}-", suffix=".raw")) if episodic else raw
        command = oneshot_build.run_as(plan["measure"]["command"].replace(
            "{out}", oneshot_build.literal(output.as_posix())), o, tree)
        live.update(cut=time.time(), episode=e["id"], raw_dir=output, stage_out=output / "stages")   # when the episode began
        # No bound on how long it works (owner, 2026-12-01): only `minutes` with no output at all is a hang, and
        # a failed or stopped task, or nothing at all happening, is a stop (`oneshot_state.Watch`).
        launch_env = episode_env(repo, plan, e, env, output, o.get("built_head") or "", live=live)
        cache = live.get("stage_cache")
        current_episode(raw, output, e["id"], plan)
        episode = {"id": e["id"], "ok": False}
        if confirmation:
            episode.update(confirmation)
        record["episodes"].append(episode)
        ok, said, cut, code = False, "", None, None

        inspection, found, profiles, retry = None, {}, [], None
        profiled = {"repo": repo, "phase": f"measure.{e['id']}",
                    "fingerprint": episode_key(plan, o, e, tree=str(tree), env=launch_env),
                    "holder": holder, "resources": e.get("resources", {}), "owner": how == "owner"}

        def run_product():
            nonlocal code, said, cut, ok, inspection, found, retry
            def monitor():
                return oneshot_state.Watch(members, halt.data, tree=how == "auto") if members else None

            stalled = monitor()
            if e.get("evaluation", {}).get("inspection"):
                from .oneshot_inspection import Inspection
                inspection = Inspection(output, episode, record, oneshot_spec.store(repo), halt, hide)
                launch_env["ONESHOT_INSPECTION"] = json.dumps(inspection.context)

            def service():
                nonlocal stalled
                if inspection.poll():
                    stalled = monitor()   # the app was waiting for the evaluator, not idle
                    return True
                return False

            options = {"stalled": (lambda pid: stalled(pid)) if members else None,
                       **({"service": service} if inspection else {})}
            log = SCRIPT_LOG.format(e["id"] + (".retry" if confirmation else ""))
            code, said, cut = scripted(command, tree, halt, launch_env, e["minutes"] * 60, hide,
                                       raw / log, options, profiled, profiles)
            cut = cut or isolated_error(record, output, hide)
            found = report_of(output, {**plan, "episodes": [e],
                                       "metrics": [m for m in plan["metrics"] if m["id"] in e["metrics"]]}, hide, env)
            oneshot_measure_scope.annotate_metrics(spec, found, plan)
            if "latency_retry" in episode and not (cut or code or found.get("error") or "input_error" in found) \
                    and episode["latency_retry"]["timings"].keys() - found.get("timings", {}).keys():
                cut = episode["error"] = "응답 시간을 초과한 시나리오의 재측정 결과가 없습니다."
            if inspection and not halt.is_set() and (inspection.error or not (cut or code or "input_error" in found)):
                if why := inspection.finish(assets["watch"]):
                    cut = episode["error"] = why
            cut = checkpoint_error(cut, code, halt, found, output, plan, episode, record, hide)
            if not cut and not halt.is_set() and found.get("error"):
                reason = confirmation_for(o, tree, e, found, code, said, output)
                if reason and not confirmation:
                    retry = reason
                    if "upstream_retry" in retry:
                        merged["notes"].append(f"[{e['id']}] 외부 서비스 일시 장애로 한 번 재측정")
                    return False
                if reason and "upstream_retry" in reason and "upstream_retry" in episode:
                    episode["upstream_retry"]["confirmed"] = reason["upstream_retry"]["reasons"]
                    episode["upstream_retry"]["error"] = found["error"]
            if timings := found.get("timings"):
                _timings(record, merged, plan, e, timings)
            if issues := found.get("violations"):
                # A script error may leave its raw report unfolded. Keep server findings in either case.
                record["violations"] = merged["violations"] = issues
            judged = judged_metrics(found, how)
            metrics.extend(judged)
            live.setdefault("metrics", []).extend(judged)
            ok = not (cut or code or halt.is_set() or found.keys() - {"metrics", "notes", "timings"}) and all(m["ok"] for m in judged)
            episode["ok"] = ok
            if episodic and plain(output / "report.json"):
                written(raw / "report.json", (output / "report.json").read_text(encoding="utf-8"))
            return ok

        def run_checks():
            nonlocal ok, cut
            pins = [k for k, eid in bindings.items() if eid == e["id"]]
            if ok and pins:
                try:
                    evidence = {"ONESHOT_EVIDENCE_DIR": str(output.resolve()), "ONESHOT_EVIDENCE_HEAD": o["built_head"],
                                "ONESHOT_CONTRACT_PINS": json.dumps(pins, ensure_ascii=False),
                                product.EPISODE: e["id"]}
                    results = oneshot_build.junit(tree, SimpleNamespace(halt=halt), spec or oneshot_spec.spec_of(repo),
                                                  o["runner"], evidence)
                    episode["contract_results"] = [{"case": list(row[:3]), "outcome": row[3]} for row in results
                                                   if tuple(row[:3]) in pins]
                    why = oneshot_contract.green(pins, results)
                    if inspection and not why:
                        why = inspection.finish(assets["watch"])
                except (ValueError, OSError) as exc:
                    why = masked(str(exc), hide) or "실측 후 계약 검사 실패"
                if why:
                    ok, cut = False, why
                episode.update(ok=ok, contracts=[list(k) for k in pins], contracts_passed=ok,
                               **({"contract_error": why} if why else {}))
            # Both the listening service and the normal path discard raw clips after these checks.
            if ok and episodic:
                video_plan = plan if "evaluation" not in e or e["evaluation"]["target"] in ("video", "video_audio") else {}
                if why := watch.undeclared(output, video_plan, bool(record.get("partial"))):
                    ok, cut = False, why
                    episode.update(ok=False, error=cut)
            return ok

        with stages.pending(cache, episode, halt, episodic) as pending:
            try:
                if "listen" in e:
                    from .oneshot_episode_listen import listen_episode
                    why = listen_episode(repo, output, plan, {**e, **assets}, episode, launch_env, halt, hide, record, tree,
                                         run_product, run_checks)
                    if why:
                        ok, cut = False, masked(why, hide)
                        episode.update(ok=False, error=cut)
                else:
                    run_product()
                    run_checks()
            finally:
                if not retry:
                    chapters.collect(live, output, plan, e["id"], hide)
                    save_stages(pending, output, e["id"], halt, found, cut, code)
                    save_checkpoints(pending, cache, output, e["id"], hide)
                if episodic and output.exists():
                    kept = output.with_suffix("")
                    video = watch.watched(output, assets, hide)
                    audio = ear.listened(output, assets, hide)
                    missing = (video or {}).get("error") or (audio or {}).get("error")
                    if why := kept_from(output, kept, hide, listen=audio, watch=video):
                        raise OSError(why)
                    episode["folder"] = kept.name
                    if ok and inspection and (why := inspection.retained(kept, assets["watch"])):
                        ok, cut = False, why
                        episode.update(ok=False, contracts_passed=False, error=why)
            if ok and "evaluation" in e and not halt.is_set():
                episode["ok"] = False
                cut = missing or ("시나리오 출력이 없습니다" if "folder" not in episode else "")
                if not cut:
                    cut = evaluation.evaluate(repo, e, episode, record, output.with_suffix(""), assets,
                                              metrics, env, halt, hide)
                ok = episode["ok"] = not cut and not halt.is_set()
                if cut:
                    episode["error"] = cut
        texts.append(f"[{e['id']}]\n{(said or '').strip()}")
        if retry and not cut and not halt.is_set():
            # Re-enter just this episode. Its failed evidence must never be folded into the confirmation.
            decide_profiles(profiles, False)
            if not episodic:
                (raw / "report.json").unlink(missing_ok=True)
            record["episodes"].pop()
            confirmation = retry
            continue
        confirmation = None
        ran.append(e["id"])
        live["episodes"] = list(record["episodes"])
        # Leave malformed reports intact for the final read. Never fold away a validation error.
        complete = (not (found.get("error") and not found.get("violations"))
                    and folded(raw, merged, e["id"]) and ok and not halt.is_set())
        decide_profiles(profiles, complete)
        if not complete:
            break
    if not (raw / "report.json").exists():   # what was measured, as one report to keep
        written(raw / "report.json", json.dumps({**merged, "notes": "\n".join(merged["notes"])}, ensure_ascii=False))
    return code, "\n\n".join(texts), cut, ran
# -- A measurement that ends without a verdict (owner, 2026-12-02: a cause is never unknown) ---------------

TOLD = "주인이 결함을 보고해 실측을 끊고 빌드 에이전트의 수리로 넘겼다"


def set_aside(store, record: dict, out: Path, why: str, text: str, found: dict) -> None:
    """A measurement that ended without a verdict (the owner's stop or defect report, the server going down, an
    unforeseen error, a report that could not be read), kept in `cut_measures`: why it ended, when, the end of
    what its script printed, its report's notes, the program's logs, and its folder (the script's whole output,
    `SCRIPT_LOG`), renamed so a later run of the same number never replaces it. It is never one of `measures`:
    it judged nothing, and the next measurement keeps its number."""

    if record.get("manual"):
        store.put(stage_tests=[*(store.get().get("stage_tests") or []),
                               {**record, "status": "cut", "stage_passed": False, "error": why}])
        return
    folder = out.name
    if os.path.isdir(out):
        try:
            os.replace(out, moved := out.with_name(f"{out.name}-cut{len(store.get().get('cut_measures') or []) + 1}"))
            folder = moved.name
        except OSError as exc:   # kept where it is; the next run of this number moves it aside (`fresh`)
            errorlog.record("measure-set-aside", exc)
    kept = {k: record[k] for k in ("n", "head", "ts", "mode", "from", "episodes", "eye", "ear", "logs", "build") if k in record}
    entry = {**kept, "folder": folder, "ended": time.time(), "why": why, "tail": (text or "").strip()[-3000:],
             "notes": str(found.get("notes") or "")[-3000:], "error": str(found.get("error") or "")[-1000:]}
    store.put(cut_measures=[*(store.get().get("cut_measures") or []), entry])


def last_cut(o: dict) -> dict | None:
    """The newest measurement of the built HEAD that ended without a verdict, when none judged it since."""

    cut = (o.get("cut_measures") or [None])[-1]
    last = (o.get("measures") or [None])[-1]
    if not cut or cut.get("head") != o.get("built_head") or last and last.get("ts", 0) >= cut.get("ts", 0):
        return None
    return cut


def cut_text(spec: dict) -> str:
    """The build turn's account of the measurement of the built HEAD cut before its verdict (`last_cut`): why it
    ended, its report's error and notes, the end of what its script printed and the program's logs; or empty."""

    if not (cut := last_cut(o := spec["oneshot"])):
        return ""
    return (f"The real measurement #{cut['n']} of HEAD `{o['built_head']}` was cut before its verdict: {cut['why']}."
            + (" It ran the episodes " + ", ".join(f"`{e['id']}`" for e in cut["episodes"]) + "."
               if cut.get("episodes") else "")
            + (f"\n\nIts report's error:\n\n```\n{cut['error']}\n```" if cut.get("error") else "")
            + (f"\n\nIts report's notes:\n\n```\n{cut['notes']}\n```" if cut.get("notes") else "")
            + f"\n\nThe end of the measuring script's output:\n\n```\n{cut.get('tail', '')[-1500:]}\n```"
            + (f"\n\n{logs}" if (logs := oneshot_logs.note(cut.get("logs") or [])) else "") + "\n\n")


def failure(record: dict) -> str:
    from . import oneshot_ear as ear_
    from . import oneshot_watch as watch_
    if record.get("error"):
        return record["error"]
    bad = [f"{m['id']}={m['value']} (기준 {m['pass']['op']} {m['pass']['value']})" for m in failed_metrics(record)]
    return "; ".join(filter(None, [watch_.failing(record), ear_.failing(record), ", ".join(bad)])) or f"실측 명령이 {record.get('code')} 로 끝났다"


def failed_metrics(record: dict) -> list[dict]:
    """The metrics that failed the measurement: in the server's own, only those that need no person."""

    return [m for m in judged_metrics(record, record.get("mode")) if m.get("ok") is not True]
