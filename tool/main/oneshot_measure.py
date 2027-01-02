"""oneshot step 12: the backend runs against the real services, between its build and its review.

The build agent commits `.wiki/measure.json` with instructions to launch the backend or desktop app,
run the measurement script, gather the owner's inputs and check each metric against its threshold.
See `docs/plans/oneshot/12-review-converges-on-measurement.md` for the design.

The server checks the plan (`oneshot_measure_plan`) and opens pull request #1 as a draft (`published`). It starts
the backend in a job of its own, runs the script with the owner's inputs, and keeps the report and the clips. It
measures by itself first (`auto`). The owner can decide on a complete automated pass. Human checks and media
still require a live run (`owner`). Approval sends the run to the review, which reads the measurement. A failed
measurement, the owner's refusal, a plan that no longer holds and a moved tree are repaired by the build agent
while the run stays at the measurement (plan 13); an input the script calls wrong is the owner's to answer.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import time
from functools import partial
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from common import errorlog, masked

import colab_runner
import gate_resources
import gpu_profile
import gpu_queue
import owner_data
import disk_guard

from . import oneshot_convergence_progress as progress
from . import oneshot_criteria as criteria, oneshot_pins
from .oneshot_cache_keys import digest, revision as cache_revision
from . import oneshot_convergence_pause as pause
from . import oneshot_convergence as convergence, oneshot_omm_triage as triage
from . import oneshot_dev_session, oneshot_exclusions as exclusions, oneshot_rrsi as rrsi
from . import (oneshot, oneshot_budget_view, oneshot_build, oneshot_escalate, oneshot_measure_app as product,
               oneshot_measure_episodes, oneshot_measure_scope, oneshot_needs, oneshot_owner_data, oneshot_logs,
               oneshot_publish, oneshot_runtime, oneshot_slice, oneshot_spec, release, oneshot_tell, runtime, specs, work)
from . import oneshot_ear as ear_   # plan 23: the ear
from . import oneshot_watch as watch_
from . import oneshot_chapter_engine as chapters, oneshot_pipeline_map as pipeline_map, oneshot_stage_cache as stages
from . import oneshot_episode_evaluation as evaluation
from .oneshot_kept import (CLIPS, LAUNCHER, MAX_CLIPS, clips_of, committed, fresh,  # noqa: F401
                           GIVEN, RUNNING, input_report, keep_given, kept_from, label_of, launched, plain, shown,
                           next_step, screen_revision, spelled, strict, tail)
from .oneshot_measure_plan import (HEALTH, IID, MAX_MINUTES, MAX_SERVE_SECONDS, MID, OPS, PLAN,  # noqa: F401
                                   MAX_TEXT, checked, historical, planned, report_of, step_problem, valid_seconds)
from .oneshot_measure_episodes import TOLD, cut_text, last_cut, oneshot_state, set_aside, failure, failed_metrics  # noqa: F401
from .oneshot_measurement_evidence import measured, next_mode, owner_approval, pre_problem, ready_for_review
from .oneshot_publish import commented
from .oneshot_serve_check import serving, verify_auto
from .oneshot_measure_stop import HALTS, Halted, disk_failed, halted
from .query import _lock as work_lock, hold

router = APIRouter()
router.post("/api/oneshot/spec/{repo}/measure/episode/decide")(evaluation.decide)
router.get("/api/oneshot/spec/{repo}/measure/episode/{key}/{kind}")(evaluation.evidence)
CREDENTIAL = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|SESSION", re.I)

# -- What the owner gives the measurement ----------------------------------------------------------------

def kept(spec: dict) -> dict:
    return spec["oneshot"].get("measure_given") or {}


def has(spec: dict, x: dict) -> bool:
    if x.get("resolve"):
        from .oneshot_episode_listen import history
        try:
            return bool(history(spec))
        except (ValueError, OSError):
            return False
    if x["kind"] == "secret":
        return x["env"].upper() not in exclusions.dropped(spec) and oneshot_needs.has_secret(spec["repo"], x["env"])
    held = kept(spec).get(x["env"]) or {}
    return bool(held.get("value")) and held.get("what") == x["what"]


def measurement_base(spec, base):
    inherited = base is None
    if inherited:   # `oneshot_build.built_env`, its design secrets read strictly
        android = "android" in oneshot_build.kinds_of(spec["oneshot"])
        base = oneshot_needs.gate_env(spec, oneshot_build.oneshot_android.build_env() if android else None, True)
    env = {**(os.environ if base is None else base), **(colab_runner.env_vars() if inherited else {})}
    return {k: v for k, v in env.items() if k.upper() not in product.DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"}}


def env_of(spec: dict, plan: dict, base: dict | None = None, *, mask_text=False) -> tuple[dict, dict[str, str]]:
    """The measurement's environment: the gate's (or `base`), with design secrets, inputs, and host Colab runner."""
    exclusions.active_design(spec)
    exclusions.check(spec["oneshot"], plan, "실측 계획")
    env = measurement_base(spec, base)
    design = {n["env"].upper() for _, n in oneshot_needs.secret_needs(spec)}
    excluded, _ = oneshot_needs.slice_excluded_secrets(spec, plan)
    if drop := oneshot_needs.server_only(design, plan["inputs"]) | excluded | exclusions.dropped(spec, env):
        env = {k: v for k, v in env.items() if k.upper() not in drop}
    secrets, texts = {}, {}
    for x in plan["inputs"]:
        if x["kind"] == "secret":
            try:
                value = ({k.upper(): v for k, v in env.items()}.get(x["env"].upper()) if x["env"].upper() in design
                         else release.secret_read(oneshot_needs.name(spec["repo"], x["env"])))
            except (OSError, ValueError):
                raise ValueError(f"`{x['env']}` 의 비밀값을 지금 읽지 못했다 — 다시 시도한다") from None
            env.pop(x["env"], None)
            if value:
                env[x["env"]] = secrets[x["env"]] = value
        elif x.get("resolve"):
            from .oneshot_episode_listen import history
            value = history(spec)["url"]
            if (kept(spec).get(x["env"]) or {}).get("value") not in (None, "", value):
                raise ValueError("등록한 에피소드 입력이 기존 dub13 기록의 원본과 다릅니다")
            env[x["env"]] = texts[x["env"]] = value
        elif value := (kept(spec).get(x["env"]) or {}).get("value"):
            env[x["env"]] = texts[x["env"]] = value
    # A value the server holds under a credential's name is masked as well, though no input names it: a script
    # that prints its environment shows none of them on the card.
    # The owner's own text, put in place of what the name held, is ordinary words, whatever the name spells.
    named = {k: v for k, v in env.items() if CREDENTIAL.search(k) and len(v) >= 8 and k not in secrets.keys() | texts}
    if mask_text:
        named.update(texts)
    env.update(oneshot_runtime.shared_env(spec.get("repo")))
    return env, spelled(oneshot_needs.hidden(spec, env, {**named, **secrets}))   # every reader of the run's text masks the JSON-escaped spellings too


# -- Starting what is measured: `oneshot_measure_app` ------------------------------------------------

def build_check(path: Path, run, spec: dict, check) -> str:
    """Stop only the child with outdated credentials. The build turn and its stop stay live."""
    repo = spec["repo"]
    try:
        exclusions.verify(path, spec)
        plan = planned(path, spec, "HEAD")
        names = reads(spec, plan)
        while True:
            with oneshot._lock:
                current = oneshot_spec.spec_of(repo)
                env, hide = env_of(current, plan, mask_text=True)
                before = changes(repo, names)
            oneshot_owner_data.also(repo, hide)
            halt = Halted()
            halt.gate = getattr(run.halt, "gate", halt.gate)
            halt.superseded = lambda before=before: run.halt.is_set() or changes(repo, names) != before
            why = check(path, run, current, plan, env, hide, halt)
            if run.halt.is_set() or runtime.stopping.is_set() or changes(repo, names) == before:
                if getattr(halt, "startup_head", "") and not halt.is_set():
                    o = current["oneshot"]
                    texts = {x["env"]: env.get(x["env"]) for x in plan["inputs"] if x["kind"] == "text"}
                    if (all(texts.values()) and all(env.get(k) for k in names)
                            and (not names or (o.get("smoke_revision") or {}).get("ts"))):
                        run.startup = (halt.startup_head, digest(plan, cache_revision(o), texts, sorted(names), before), not why)
                return why
            specs.note(run, "비밀 값이 바뀌어 새 값으로 검사를 다시 시작합니다.")
    except ValueError as exc:
        return str(exc)


def boots_service(spec, plan):
    return ((plan.get("serve") or plan.get("app")) and not plan.get("display_only")
            and oneshot_measure_scope.slice_episodes(spec, plan) and all(has(spec, x) for x in plan.get("inputs") or []))


def check_startup(path, run, spec, plan, measure_first):
    if not measure_first or not boots_service(spec, plan):
        return serve_check(path, run, spec)
    if not plan.get("app"):
        return ""
    return build_check(path, run, spec, partial(serving, product=product, specs=specs, measure_boot=True))


def serve_check(path: Path, run, spec: dict) -> str:
    return build_check(path, run, spec, partial(serving, product=product, specs=specs))


def episode_desktop(root: Path, name: str):
    """Show the actual product for every episode, including automatic retries (PRs #448 and #472)."""
    import desktop_session

    return desktop_session.look(root, name, disposable=True, own=False)


def waiting(record: dict | None) -> bool:
    """Whether `record` is the owner's measurement, waiting for their verdict. A pre-plan-13 result (no `mode`) never
    is: the server measures again. An approval the owner gave before plan 13 stands, as the plan says."""

    return bool(record) and record["status"] == "owner" and record.get("mode") == "owner" and not record.get("owner")


# -- One measurement ---------------------------------------------------------------------------------------

def missing_verdict(asset, assess, verdict, record):
    return asset is not None and ("output" not in asset or assess and verdict not in record)


def legacy_review(o, record, listen, watched):
    """Retain and validate legacy outputs even when the owner disables the two model calls."""
    if o.get("ai_eval") == "off":
        if "output" in (listen or {}) or "output" in (watched or {}):
            record["ai_skipped"] = True
        return False
    return True


def _unexpected_reason(failed: Exception, cut: str, found: dict, hide: dict) -> str:
    if isinstance(failed, gpu_queue.QueueError):
        return masked(str(failed), hide)
    why = f"실측이 예상하지 못한 오류로 멈췄다 — {masked(f'{type(failed).__name__}: {failed}', hide)}"
    if cut:
        found["error"] = masked(cut, hide)
        why = f"{found['error']}; {why}"
    return why


def chapter_plan(spec, record, reader=None):
    plan = historical(spec, record, reader or planned)
    return pipeline_map.bound(specs.SPECS, spec, record["head"], plan)


def triage_context(spec, head=None):
    if not head:
        return specs.SPECS, oneshot_spec.store(spec["repo"]).folder
    plan = chapter_plan(spec, {"head": head})
    if oneshot_spec.PIPELINE:
        oneshot_spec.PIPELINE.ensure(spec, head, plan)
    return plan


triage.context_for = triage_context


def repair_target(spec, folder):
    o = spec["oneshot"]
    last = exclusions.latest(o) or {}
    if last.get("status") == "failed" and last.get("head") != o["built_head"]:
        base = chapters.run_folder(folder / "measure", last)
        board = chapters.load_workbench(specs.SPECS, spec["repo"])
        return chapters.diagnosis(spec, last, base, board, chapter_plan)["root_cause"]
    return None


def stage_checkpoints(cache, plan, folder, hide):
    return stages.with_checkpoints(cache, plan, folder, hide) if plan.get("dev_ui") else cache


def prepare_stages(spec, tree, store, env, plan, record, requested):
    head = record["head"]
    for name in stages.VARIABLES:
        env.pop(name, None)
    cache = None
    if record["mode"] == "auto" and any(r.get("stage_command") for r in plan.get("chapters", [])):
        try:
            keys = stages.keys(specs.tracked_blobs(tree, head), plan, spec["oneshot"], env)
            cache = stages.prepare(plan, store.folder, keys, requested or repair_target(spec, store.folder),
                                   manual=bool(requested))
        except (OSError, ValueError, KeyError, HTTPException):
            pass  # Missing optional cache evidence falls back to the normal measurement.
    plan = pipeline_map.bound(specs.SPECS, spec, head, plan)
    if cache and cache.get("target"):
        plan = stages.narrow(plan, record, cache, bool(requested))
    elif requested:
        record.update(manual=True, chapter_id=requested, status="failed",
                      error="앞단 단계의 캐시가 없거나 코드·입력이 바뀌었습니다. 앞단 단계를 먼저 단독 테스트하거나 전체 실측을 실행하세요.")
        save_stage(spec["repo"], store, record)
        return None
    return plan, cache


def measurement_folder(o, n, manual):
    prefix = f"stage{len(o.get('stage_tests') or []) + 1}" if manual else f"m{n}"
    return f"{prefix}-{o['built_head'][:12]}"


def copy_episode_clips(record, out, hide):
    for episode in record.get("episodes", []):
        if folder := episode.get("folder"):
            kept = out.parent / folder
            for name in clips_of(kept, hide):
                (out / "clips").mkdir(exist_ok=True)
                shutil.copyfile(kept / "clips" / name, out / "clips" / f"{episode['id']}-{name}")


def ram_floor(plan: dict, sequence: list) -> float:
    """The largest minimum free RAM the measurement's grant asks for: the product's own (`serve`, else `app`) and
    every episode that runs in the same grant."""

    served = ((plan.get("serve") or plan.get("app") or {}).get("resources") or {}).get("ram_gb", 0)
    return max([served or 0, *(e.get("resources", {}).get("ram_gb", 0) or 0 for e in sequence)], default=0)


def _scoped_episodes(spec: dict, plan: dict) -> list[dict]:
    return oneshot_measure_scope.slice_episodes(spec, plan) or plan["episodes"]


def _measurement_criteria(spec, plan, mode, env):
    """Fix obligations before a checkpoint, retry or early failure can narrow the report."""
    o = spec["oneshot"]
    episodes = oneshot_measure_scope.slice_episodes(spec, plan)
    selected = {mid for episode in episodes for mid in episode["metrics"]}
    metrics = [m for m in oneshot_measure_episodes.judged_metrics(plan, mode)
               if m["id"] in selected and oneshot_measure_scope.metric_in_slice_scope(spec, m, plan)]
    texts = {x["env"]: env.get(x["env"]) for x in plan["inputs"] if x["kind"] == "text"}
    contract = digest(o.get("run"), o.get("active_slice"), o.get("design_head"), o.get("tests_head"),
                      o.get("cases"), oneshot_pins.regression(spec), mode, o.get("ai_eval", "auto"),
                      cache_revision(o), plan["inputs"], texts, episodes, metrics)
    return {"criteria_contract": contract, "criteria_ids": [m["id"] for m in metrics]}


def _maybe_inherit_fix_approval(repo: str, store, o: dict, record: dict, runs: list[dict]):
    spec = oneshot_spec.spec_of(repo)
    plan = None
    tree_raw = oneshot_slice.current(spec).get("worktree") or spec.get("worktree") or ""
    if tree_raw and Path(tree_raw).is_dir() and record.get("head"):
        try:
            plan = historical(spec, record, planned)
        except (OSError, ValueError, KeyError):
            plan = None
    approval = oneshot_measure_scope.inherited_fix_approval(spec, plan, record)
    if not approval:
        return None
    runs[-1] = {**record, "owner": approval}
    return resume_review(repo, store, {**o, "measures": runs}, runs)


def _record_measure_state(repo: str, attempt: int, state: dict) -> None:
    row = RUNNING.get(repo)
    if row is None:
        return
    live_store = row.setdefault("_live", {})
    row["live"] = gate_resources.record_live(live_store, repo, attempt, state)


def _measure_request(plan: dict, sequence: list[dict], repo: str, head: str, tree: Path, env: dict, o: dict,
                     how: str, data_dir: Path | None, *, prod_fp=None, live=None) -> gpu_queue.Request:
    keys = gate_resources.plan_keys(plan, data_dir=data_dir, desktop=True)
    prod_res = (plan.get("serve") or plan.get("app") or {}).get("resources") or {}
    prod_fp = prod_fp or gpu_profile.product(plan, head, tree=str(tree), env=env, tools=gpu_profile.tools(o))
    owner = how == "owner"
    prod_req = gpu_profile.request(prod_res, repo, "serve", prod_fp, keys=keys, owner=owner)
    ep_reqs = []
    for ep in sequence:
        # Only names enter the key. The temporary episode output directory is allocated after admission.
        launch = oneshot_measure_episodes.episode_env(repo, plan, ep, env, tree, head, live=live)
        key = oneshot_measure_episodes.episode_key(plan, o, ep, tree=str(tree), env=launch)
        ep_reqs.append(gpu_profile.request(ep.get("resources") or {}, repo, f"measure.{ep['id']}", key, owner=owner))
    every = [prod_req, *ep_reqs]
    if all(r.compute == "none" for r in every):
        compute = "none"
    elif any(r.compute == "exclusive" for r in every):
        compute = "exclusive"
    else:
        compute = "unknown"
    probe = compute == "unknown" and all(r.cpu_probe or (r.compute == "none" and not r.vram_peak_gb) for r in every)
    ram_peak = round(prod_req.ram_peak_gb + max((r.ram_peak_gb for r in ep_reqs), default=0.0), 3)
    vram_peak = round(prod_req.vram_peak_gb + max((r.vram_peak_gb for r in ep_reqs), default=0.0), 3)
    ram_gb = 0 if owner else (ram_floor(plan, sequence) or 0)
    cpu = max([r.cpu for r in every] + [1])
    return gpu_queue.Request(compute=compute, ram_gb=ram_gb, ram_peak_gb=ram_peak, vram_peak_gb=vram_peak,
                             cpu=cpu, keys=keys, cpu_probe=probe)


def speculative_score(spec, plan, root, parent, *, criteria_plan=None):
    """Run a private automatic episode set. It carries no approval, publication or release authority."""
    repo, o, tree = spec["repo"], spec["oneshot"], Path(spec["worktree"])
    candidate = o["built_head"]
    env, hide = env_of(spec, plan)
    if any(x["env"] not in env for x in plan["inputs"]) or oneshot_budget_view.problem(spec, plan):
        raise ValueError("실측 입력 또는 예산을 확인해야 합니다.")
    oneshot_owner_data.also(repo, hide)
    env[product.MODE] = "auto"
    halt = Halted()
    halt.superseded = parent.is_set
    raw = root / "raw"
    raw.mkdir(parents=True)
    data = root / "data" if "app" in plan else None
    live = {}
    req = _measure_request(plan, plan["episodes"], repo, candidate, tree, env, o, "auto", data, live=live)
    record = {"head": candidate, "mode": "auto"}
    # Probes run fewer episodes but keep the full cohort. Legacy runs compare identical observed obligations.
    if not o.get("measures") or o["measures"][-1].get("criteria_contract"):
        record.update(_measurement_criteria(spec, criteria_plan or plan, "auto", env))
    disk = oneshot_runtime.disk_watch(repo, tree, [root], on_trip=lambda *_: halt.flag())
    disk.start()
    try:
        with pause.launched(repo, "RRSI", halt, floor=True, ram_gb=None, request=req) as holder, \
                product.started(spec, plan, tree, env, halt, raw / "serve.log", hide, "auto", holder=holder,
                                root=root, desktop=episode_desktop, data_dir=data):
            code, _, cut, ran = oneshot_measure_episodes.episodes_run(
                repo, plan, o, tree, raw, env, halt, hide, "auto", record, holder=holder, spec=spec, live=live)
    finally:
        disk_result = disk.close()
    if halt.is_set() or disk_guard.reason(disk_result) or code or cut or ran != [e["id"] for e in plan["episodes"]]:
        return None, "Affected measurement interrupted or incomplete"
    ids = {m for e in plan["episodes"] for m in e["metrics"]}
    found = report_of(raw, {**plan, "episodes": [], "metrics": [m for m in plan["metrics"] if m["id"] in ids]}, hide, env)
    if found.get("input_error") or found.get("error") and not found.get("violations"):
        return None, "Invalid measurement report"
    oneshot_measure_scope.annotate_metrics(spec, found, plan)
    record.update(found)
    failed = [m["id"] for m in failed_metrics(record)]
    record["status"] = "failed" if failed or record.get("violations") else "passed"
    return rrsi.measured_score(record), ("Failed metrics " + ", ".join(failed))[:160] if failed else ""


def _ensure_published(repo: str, spec: dict) -> None:
    s, o = oneshot_slice.current(spec), spec["oneshot"]
    pr = s.get("pr") if s else o.get("pr1")
    if (pr or {}).get("head") != o["built_head"] and not oneshot_publish._already_landed(spec):
        oneshot_publish.published(repo)


def measure(repo: str, mode: str | None = None, chapter_id: str | None = None) -> None:
    """One measurement of the built HEAD: `auto` by the server, `owner` on the owner's screen, the one the record
    calls for when the worker reads it (`next_mode`). Manual isolated tests always use automatic mode."""

    from . import oneshot_review   # it imports this module

    oneshot_dev_session.close(repo)   # Join the inspection thread outside the launch lock.
    halt = HALTS.setdefault(repo, Halted())   # `start` made a fresh one: a stop pressed since still holds

    def body(store, spec, tree):
        o = spec["oneshot"]
        try:
            exclusions.verify(tree, spec, committed=True)
            plan = planned(tree, spec, o["built_head"])   # the built HEAD's, as Start checked it: never the tree's
            if missing := [x["id"] for x in plan["inputs"] if not has(spec, x)]:
                raise ValueError(f"아직 넣지 않은 입력이 있다: {', '.join(missing)}")
            if not o.get("revision"):
                _ensure_published(repo, spec)
        except ValueError as exc:
            store.stop("measure", str(exc))
            return None
        with oneshot._lock:   # every stored-value change counts under this lock: the values and the count agree
            now = oneshot_spec.spec_of(repo)   # what the owner gave by now, a value taken back since included
            runs = now["oneshot"].get("measures") or []   # whose measurement, read with the values it measures
            n, how = len(runs) + 1, mode or next_mode(now["oneshot"])
            passed = runs[-1] if how == "owner" and runs else None
            if passed and "app" in plan and (why := product.changed(passed.get("build"))):
                retire(now, why)   # the pass no longer stands for what would open: the server measures again
                store.stop("measure", f"{why} — [자동 실측 시작]으로 다시 잰다")
                return None
            try:   # one read gives the presence, the child's environment and the mask
                env, hide = env_of(now, plan)
            except ValueError as exc:
                store.stop("measure", str(exc))
                return None
            if missing := [x["id"] for x in plan["inputs"]   # a secret by the read just made, never read again
                           if x["env"] not in env or x["kind"] != "secret" and not has(now, x)]:
                store.stop("measure", f"아직 넣지 않은 입력이 있다: {', '.join(missing)}")   # no failure counted
                return None
            since = (secrets := reads(now, plan)), changes(repo, secrets)
            o = now["oneshot"]
            env[product.MODE] = how   # the script and the program both know whose measurement it is
        folder = measurement_folder(o, n, chapter_id)
        record, failed = {"n": n, "head": o["built_head"], "ts": time.time(), "folder": folder, "mode": how}, None
        if not chapter_id:
            record.update(_measurement_criteria(now, plan, how, env))
        if not (prepared := prepare_stages(now, tree, store, env, plan, record, chapter_id)):
            return None
        plan, cache = prepared
        out = store.folder / "measure" / folder
        raw = out.with_name(out.name + ".raw")
        if why := fresh(out, raw, hide):
            store.stop("measure", why)
            return None
        ran: list[str] = []   # the episodes run: only their metrics are read and judged
        code, text, cut, found = None, "", "", {}   # what an end that raised before the run said
        watch = oneshot_owner_data.measured(tree)   # the owner's real folders, over the whole measurement
        def disk_trip(kind, why):
            halt.disk_trip = (kind, why)
            halt.flag()

        disk = oneshot_runtime.disk_watch(repo, tree, [store.folder / "measure-app", raw], on_trip=disk_trip,
                                          extra_roots=lambda: raw.parent.glob(f"{raw.stem}-*.raw"))
        try:
            disk.start()
        except BaseException:
            watch.close()
            raise
        # The card's while it runs, this worker's alone (`halt`, fresh per start): its cut-off once the script starts.
        cache = stage_checkpoints(cache, plan, store.folder, hide)
        RUNNING[repo] = {"n": n, "head": o["built_head"], "mode": how, "ts": record["ts"], "cut": None, "ended": False,
                         "halt": halt, "capture": chapters.Capture(), "stage_cache": cache,
                         "chapter_id": record.get("chapter_id"), "manual": record.get("manual", False),
                         "cached_chapters": record.get("cached_chapters", []),
                         "raw_dir": raw, "stage_out": raw / "stages", "out_dir": out}
        data = product.folder(now) / "data" if "app" in plan and how == "auto" else None   # the build's next note
        logs = oneshot_logs.at_start(data) if data else {}
        # One product launch holds the lease for the entire retry sequence.
        _record_measure_state(repo, n, {"phase": "preparing", "at": time.time()})
        sequence = oneshot_measure_episodes.sequence(o, plan, how, spec=now)
        prod_fp = gpu_profile.product(plan, o["built_head"], tree=str(tree), env=env, tools=gpu_profile.tools(o))
        prod_res = (plan.get("serve") or plan.get("app") or {}).get("resources") or {}
        req = _measure_request(plan, sequence, repo, o["built_head"], tree, env, o, how, data, prod_fp=prod_fp)
        floor = how != "owner" or gpu_profile.requires_floor(req, repo, "serve", *(f"measure.{e['id']}" for e in sequence))
        halt.superseded = lambda: changes(repo, secrets) != since[1]
        try:
            with pause.launched(repo, f"measure {n}", halt, floor=floor, ram_gb=None, request=req,
                                    ahead=lambda wait: RUNNING[repo].update(gpu=wait),
                                    on_state=lambda st: _record_measure_state(repo, n, st)) as holder, \
                    gpu_profile.watch(repo, "serve", prod_fp, holder=holder, resources=prod_res, owner=how == "owner") as prof, \
                    product.started(now, plan, tree, env, halt, raw / "serve.log", hide, how,
                                    (passed or {}).get("build"), holder=holder, desktop=episode_desktop) as build:
                _record_measure_state(repo, n, {"phase": "executing", "at": time.time()})
                if build:   # the frozen copy measured: the owner's measurement starts this one, never a new one
                    record["build"] = build
                try:
                    if "app" in plan and how == "auto":
                        verify_auto(plan, halt, product)
                    code, text, cut, ran = oneshot_measure_episodes.episodes_run(repo, plan, o, tree, raw, env, halt, hide, how, record, holder=holder, spec=now)
                    prof.bounded = bool(ran) and not (cut or code or halt.is_set()) and all(e["ok"] for e in record["episodes"])
                finally:   # returned or raised, before the teardown: what is left is closing and the report
                    RUNNING[repo].update(cut=None, ended=True)
                    _record_measure_state(repo, n, {"phase": "closing", "at": time.time()})
        except ValueError as exc:
            code, text, cut = None, "", masked(str(exc), hide)
        except Exception as exc:   # unforeseen: a masked owner stop once the folder is dealt with
            failed = exc
        finally:
            halt.superseded = None   # teardown and the verdict distinguish replacement from an owner's stop
            try:
                watched = owner_data.reason(watch.close())
            finally:
                disk_result = disk.close()
            seen = masked("; ".join(filter(None, [watched, disk_guard.reason(disk_result)])), hide)
            try:
                measured = {i for e in plan["episodes"] if e["id"] in ran for i in e["metrics"]}
                # Individual episodes already enforced their own latency bounds before folding.
                found = report_of(raw, {**plan, "episodes": [], "metrics": [m for m in plan["metrics"] if m["id"] in measured]}, hide,
                                  env)
                if record.get("violations"):
                    found.pop("input_error", None)
                    found["violations"] = record["violations"]
                    found.setdefault("error", "실측 시나리오 위반이 있습니다.")
                oneshot_measure_scope.annotate_metrics(now, found, plan)
            finally:
                listen = None if plan.get("listen", {}).get("episodes") else ear_.listened(raw, plan, hide)
                watched = None if plan.get("watch", {}).get("episodes") else watch_.watched(raw, plan, hide)
                missing_watch = watch_.undeclared(raw, plan, bool(record.get("partial")))
                left = kept_from(raw, out, hide,   # every exit, a stop or a failed read included, keeps no secret
                                 listen if listen and "output" in listen else None,
                                 **({"watch": watched} if watched and "output" in watched else {}))
                left = RUNNING[repo].pop("capture").finish(out, left)
                if data:
                    record["logs"] = oneshot_logs.measured(data, logs, hide, repo, record, out)
        halt.seen = seen   # this attempt's (`halt` is fresh per start): every later stop of it says it (`halted`)
        if seen:   # whatever ends this measurement (a stop, a hand-over, a moved tree), the next build turn is told,
            was = store.get().get("owner_note")   # after what an earlier retry's watch saw
            store.put(owner_note=was if was and seen in was else "; ".join(filter(None, [was, seen])))
        # Every end below that judges nothing still keeps what ran (owner, 2026-12-02: a cause is never unknown);
        # a stop says what the watch saw too.
        def unjudged(why: str, stop: bool = True, stop_kind: str = "measure") -> None:
            set_aside(store, record, out, why, text, found)
            if stop:
                source = {"source": "gpu_queue"} if isinstance(failed, gpu_queue.QueueError) else {}
                store.stop(stop_kind, why if not seen or seen in why else "; ".join(filter(None, [why, seen])), **source)

        if (getattr(halt, "disk_trip", None) or (None,))[0] == "disk_floor":
            return unjudged(seen, stop_kind="disk")
        if left:   # the copy failed, or the script's own folder is still there: the owner's reason, before any other
            return unjudged(left)
        told = halt.is_set() and getattr(halt, "told", False) and not runtime.stopping.is_set()
        if failed and told:   # the owner's defect stopped it: a teardown that failed never holds their repair back
            errorlog.record("measure-told-teardown", failed, repo=repo)
            unjudged(TOLD, stop=False)
            return lambda: decided(repo, store, record, since, hide)
        if isinstance(failed, (watch_.Blind, ear_.Deaf)) and not disk_failed(halt):
            return unjudged(str(failed))
        if failed and not disk_failed(halt):   # a disk cancellation is judged as a build failure below
            return unjudged(_unexpected_reason(failed, cut, found, hide))
        if found.get("io") and not disk_failed(halt):   # a disk cancellation may leave an incomplete report
            return unjudged(found["io"])
        # The ear hears what the script ended on with its report: a metric that failed still gets its notes.
        assess = (not cut and not code and not {"error", "input_error"} & found.keys()
                  and legacy_review(o, record, listen, watched))
        if assess and listen and "output" in listen and not halt.is_set():
            try:   # wiki-agent fetches the original itself, never the product (owner, 2026-12-03)
                record |= {"ear": e} if (e := ear_.hear(out / "listen", now, plan, env, store.folder / "listen-cache",
                                                         halt, hide, store=store)) else {}
            except ear_.Deaf as exc:
                if not getattr(halt, "told", False):
                    return unjudged(str(exc))
        if assess and watched and "output" in watched and not halt.is_set():
            try:
                record |= {"eye": eye} if (eye := watch_.see(out / "watch", now, plan, store, halt, hide)) else {}
            except watch_.Blind as exc:
                if not getattr(halt, "told", False):
                    return unjudged(str(exc))
        record["tail"] = (text or "").strip()[-3000:]
        if halt.is_set() and getattr(halt, "told", False) and not runtime.stopping.is_set():   # the ear's wait too
            unjudged(TOLD, stop=False)
            return lambda: decided(repo, store, record, since, hide)   # the owner spoke: the words are taken in
        if halt.is_set() and not disk_failed(halt):
            return unjudged(masked("사람이 실측을 멈췄다 — 다시 하려면 [실측 시작]을 누른다" if not runtime.stopping.is_set()
                                   else "서버가 꺼져 실측이 멈췄다 — 다시 켠 뒤 [실측 시작]을 누른다", hide))
        if cut:
            found = {**{k: found[k] for k in ("metrics", "notes", "timings", "violations") if k in found}, "error": cut}
        if seen:   # a change fails the measurement even over an input error, which is then never the owner's stop
            found = {k: v for k, v in found.items() if k != "input_error"} \
                | {"error": "; ".join(filter(None, [found.get("error"), seen])), "watch": seen}
        copy_episode_clips(record, out, hide)
        record |= found | {"clips": clips_of(out, hide), "code": code}
        if bad := [e["id"] for e in record.get("episodes") or [] if not e["ok"]]:
            record["episode"] = bad[0]
            rule = next(e.get("evaluation") for e in plan["episodes"] if e["id"] == bad[0])
            if rule:
                record["retry"] = rule.get("retry", "current")
        # A run from a later episode, the earlier ones passed before: the whole pass from the first still follows.
        partial = bool(record.get("partial")) or bool(ran) and record.get("from") != _scoped_episodes(now, plan)[0]["id"]
        targets = {e.get("evaluation", {}).get("target") for e in plan["episodes"]} - {"metrics"}
        static = bool(targets) and targets <= {"image", "ui", "text"}
        unheard = plan["clips"] and not static and not record["clips"] and not partial
        unpaired = not partial and missing_verdict(listen, assess, "ear", record)
        unwatched = not partial and missing_verdict(watched, assess, "eye", record)
        missing_watch = missing_watch or watch_.undeclared(out, plan, partial)
        # Both modes retain informational rows for inspection. Only the owner judges person-only metrics.
        judged = oneshot_measure_episodes.judged_metrics(found, how)
        if "input_error" in found:
            record["status"] = "input"
            keep_given(record, out)
        elif found.get("error") or code or not all(m["ok"] for m in judged) or unheard or unpaired \
                or ear_.failing(record) or watch_.failing(record) or unwatched or missing_watch or record.get("episode"):
            record["status"] = "failed"
            if not found.get("error") and not code and not record.get("episode"):
                if unwatched or missing_watch:
                    record["error"] = (watched or {}).get("error") or (watch_.NO_OUTPUT if unwatched else missing_watch)
                elif unheard:
                    record["error"] = "변환한 소리를 들어 볼 클립이 `{out}/clips` 에 없다"
                elif unpaired:
                    record["error"] = (listen or {}).get("error") or ear_.NO_OUTPUT
        elif ran != [e["id"] for e in oneshot_measure_episodes.sequence(o, plan, how, spec=now)]:
            record.update(status="failed", error="선택한 실측 에피소드를 모두 완료하지 못했습니다")
        else:
            record["status"] = "owner" if how == "owner" else "episodes" if partial else "passed"
        return lambda: decided(repo, store, record, since, hide)

    oneshot_review.holding(repo, "실측", body, again=moved_repair)


def moved_repair(repo: str, store, why: str, _build: str = "build"):   # `holding`'s `again`: never back a stage
    with oneshot._lock:   # a stop pressed while the tree was checked holds: no build turn starts after it
        if halted(repo, store):
            return None
        # A pass of a tree that moved stands for nothing: the repair, even on the same HEAD, is measured by the
        # machine first, and the owner's run waits for the owner's press.
        retire(oneshot_spec.spec_of(repo), f"실측하는 동안 작업트리가 바뀌었다 — {why}")
        return repair(repo, {"moved": why}, "moved")


def reads(spec: dict, plan: dict) -> set[str]:
    """The secrets a measurement reads: the design's and the plan's secret inputs, by name."""

    excluded, _ = oneshot_needs.slice_excluded_secrets(spec, plan)
    names = {n["env"].upper() for _, n in oneshot_needs.secret_needs(spec)} - excluded | {
        x["env"].upper() for x in plan["inputs"] if x["kind"] == "secret"}
    return names - exclusions.dropped(spec, dict.fromkeys(names))


def changes(repo: str, envs) -> int:   # how many changes the secrets named `envs` have seen (`oneshot_needs.CHANGES`)
    return sum(oneshot_needs.CHANGES.get(repo, {}).get(env, 0) for env in envs)


def decided(repo: str, store, record: dict, since: tuple, hide: dict[str, str] | None = None):
    """`result` of a measurement whose run started when the secrets it reads had `since` changes: compared and saved
    under the lock every stored-value change takes, so a change to one of them at any moment sets it aside."""

    with oneshot._lock:
        if (halt := HALTS.get(repo)) is not None and halt.is_set() and getattr(halt, "told", False) \
                and not runtime.stopping.is_set():   # the owner spoke: their words are taken in, then built
            return lambda: oneshot_tell.handoff(store)   # run once `holding` lets the tree go
        if halted(repo, store, hide):
            return None
        if changes(repo, since[0]) != since[1] and not getattr(halt, "disk_trip", None):
            # Rotating a key cannot clear a watch verdict or authorize another run over the owner's data.
            if not record.get("manual") and not record.get("watch") and all(oneshot_needs.has_secret(repo, name) for name in since[0]):
                record = {**record, "status": "stale", "error": masked("비밀 값이 바뀌어 새 값으로 실측을 다시 시작합니다.", hide)}
                store.put(measures=[*(store.get().get("measures") or []), record])
                return lambda: restart_changed(repo, store)
            record = {**record, "status": "stale", "error": masked("; ".join(filter(None, [   # a watch's verdict kept
                "실측하는 동안 비밀 값이 바뀌었다 — [실측 시작]으로 다시 잰다", record.get("watch")])), hide)}
        return result(repo, store, record, hide)


def restart_changed(repo: str, store) -> None:
    """After releasing the worktree, honour a stop that arrived during teardown."""
    with oneshot._lock:
        if halted(repo, store):
            return
        spec = oneshot_spec.spec_of(repo)
        try:
            _, plan = input_plan(spec)
            launch(repo, spec, plan)
        except (ValueError, HTTPException) as exc:
            store.stop("measure", str(exc))


def to_review(repo: str, runs: list[dict]) -> dict:
    with oneshot._lock:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        return oneshot_spec.saved(repo, oneshot={"measures": runs, "stage": "review", "attempts": 0,
                                                 "measure_fails": 0, "episode_from": None, "fix": None,
                                                 "stopped": None, "working": "review",
                                                 **convergence.advance_milestone(o, "measure_passed")})


def save_stage(repo, store, record):
    """A diagnostic does not consume the owner's previous stop or a regular measurement number."""
    o = store.get()
    record["stage_passed"] = record["status"] == "episodes"
    tests = [*(o.get("stage_tests") or []), record]
    stopped = getattr(HALTS.get(repo), "previous_stop", o.get("stopped"))
    oneshot_spec.saved(repo, oneshot={"stage_tests": tests, "working": None, "stopped": stopped})


def resume_review(repo, store, o, runs):
    if not measured({**o, "measures": runs}, o["built_head"]):
        oneshot_spec.saved(repo, oneshot={"measures": runs})
        store.stop("measure", "현재 빌드의 전체 실측 통과 기록이 필요하다")
    elif why := pre_problem(oneshot_spec.spec_of(repo), store.folder):
        oneshot_spec.saved(repo, oneshot={"measures": runs})
        store.stop("measure", why, pre_measure=True)
    else:
        to_review(repo, runs)
        return lambda: oneshot_build.review_module().begin(repo)


def continue_review(repo, *, idle_only=False):
    """Claim a ready handoff once. A status poll must never take another worker's turn."""
    with oneshot._lock, oneshot_spec.lane_of(oneshot_spec.raw(repo)):
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if o.get("stage") != "measure" or o.get("working") or o.get("stopped") or o.get("fix"):
            return
        if o.get("dev_ui_repair") or o.get("defects_pending") or o.get("tell_pending") or o.get("pause_for_rescue"):
            return
        if idle_only and (worker := oneshot._workers.get(oneshot_spec.store(repo).key)) and worker.is_alive():
            return
        try:
            spec, plan, _ = measuring(repo)
        except HTTPException:
            return
        if next_step(o, plan, spec=spec) != "review" or pre_problem(spec, oneshot_spec.existing_folder(spec), plan):
            return
        to_review(repo, o.get("measures") or [])
        oneshot_build.review_module().begin(repo)
        return True


oneshot_spec.CONTINUE.append(continue_review)   # a read or a start-up of a ready measurement starts the review


def _confirmed_outage(o, record, best):
    if (not best or record.get("status") != "failed" or record.get("watch") or record.get("input_error")
            or any(m.get("ok") is not True for m in oneshot_measure_episodes.judged_metrics(record, record.get("mode")))):
        return None
    prior = next((m for m in reversed(o.get("measures") or []) if m.get("head") == best["head"]
                  and m.get("n") == best["run_n"]), None)
    if not prior or prior.get("status") not in ("passed", "owner") or (prior.get("owner") or {}).get("approve") is False:
        return None
    for e in record.get("episodes") or []:
        retry = e.get("upstream_retry") or {}
        if (e.get("id") == record.get("episode") and not e.get("ok") and retry.get("confirmed")
                and record.get("error") == retry.get("error")):
            return f"{e['id']} · 외부 서비스 장애가 재확인되었습니다 — {retry['confirmed'][0]}"
    return None


def _jitter(before, after):
    """Only comparable upper-bound observations can explain a failed metric as jitter."""
    old, new = before.get("value"), after.get("value")
    if (not before.get("ok") or not valid_seconds(old) or not valid_seconds(new)
            or before.get("pass") != after.get("pass") or (after.get("pass") or {}).get("op") not in ("<", "<=")
            or before.get("unit") != after.get("unit")):
        return False
    unit = (after.get("unit") or "").lower().strip()
    if unit in ("tokens", "token", "토큰"):
        return new - old <= old * 0.15
    if unit in ("ms", "milliseconds", "밀리초"):
        old, new = old / 1000, new / 1000
    elif unit not in ("s", "sec", "second", "seconds", "초"):
        return False
    return new <= old + rrsi.latency_band(old)


def _timing_noise(prior, record, issue):
    if not isinstance(issue, dict) or issue.get("kind") != "latency":
        return False
    name = issue.get("scenario")
    times = record.get("timings") or {}
    if name not in times:
        name = f"{record.get('episode')}.{name}"
    old = (prior.get("timings") or {}).get(name)
    new = times.get(name)
    limit = (record.get("timing_limits") or {}).get(name)
    return (valid_seconds(old) and valid_seconds(new) and valid_seconds(limit)
            and old <= limit < new <= old + rrsi.latency_band(old))


def _verified_losses(prior, record, best):
    baseline = {m["id"]: m for m in oneshot_measure_episodes.judged_metrics(prior, prior.get("mode")) if m.get("id")}
    failures = failed_metrics(record)
    observed = {m["id"] for m in failures if m.get("id") and m.get("ok") is False and m.get("value") is not None}
    noisy = {m["id"] for m in failures if m.get("id") and _jitter(baseline.get(m["id"], {}), m)}
    lost = sorted((observed - noisy).intersection(best["passed_metrics"]))
    issues = record.get("violations") or []
    return lost, bool(noisy or issues) and len(noisy) == len(failures) and all(_timing_noise(prior, record, v) for v in issues)


def _measured_change(o, record, score, best):
    """Keep the failed report for repair. Only a verified loss may rewind the checkout."""
    if not best or record.get("status") != "failed":
        return []
    prior = next((m for m in reversed(o.get("measures") or []) if m.get("head") == best["head"]
                  and m.get("n") == best.get("run_n")), {})
    lost, noise = _verified_losses(prior, record, best)
    if score and noise:
        record["rrsi_noise"] = True
    return lost


def _restore_best(tree, candidate, best):
    """Called under holding(). Keep a recovery ref and refuse to overwrite an intervening edit."""
    def git(*args):
        done = specs.sh(["git", *args], tree)
        if done.returncode:
            raise ValueError(specs.said(done))
        return done.stdout.strip()
    if (git("branch", "--show-current") in ("", "main", "master") or git("rev-parse", "HEAD") != candidate
            or git("status", "--porcelain") or not oneshot_build.review_module()._is_ancestor(tree, best, candidate)):
        raise ValueError("현재 브랜치·작업 트리에서 안전하게 이전 실측 커밋을 복원할 수 없습니다.")
    files = oneshot_build.committed_changed(tree, best, candidate)
    git("update-ref", f"refs/oneshot/rejected/{candidate}", candidate)
    git("reset", "--keep", best)
    return files


def _measured_best(o, best, score):
    promote = criteria.promotes(score, best)
    improved = bool(best and promote)
    if promote:
        best = score
    changes = {"best_measured": best} if best and best != o.get("best_measured") else {}
    if improved and o.get("best_measured") and o.get("co_evolution_budget"):
        changes["co_evolution_budget"] = None
    return best, improved, changes


def _measurement_reference(o, record):
    contract = criteria.metric_contract(record)
    best = o.get("best_measured")
    if best and best.get("criteria_contract") == contract:
        return best
    best = None
    for prior in o.get("measures") or []:
        score = rrsi.measured_score(prior)
        if score and score["criteria_contract"] == contract and criteria.promotes(score, best):
            best = score
    return best


def _measure_failure(record):
    return {"kind": "measure", "episode": record.get("episode") or "",
            "failed_ids": [m["id"] for m in failed_metrics(record) if m.get("id")],
            "why": record.get("error") or str(record.get("code") or "")}


def _measure_progress(o, record, improved, shift):
    previous = (o.get("measures") or [{}])[-1]
    if previous.get("status") == "failed":
        o = progress.with_previous(o, _measure_failure(previous))
    return progress.record_outcome(o, **_measure_failure(record), binary_progress=bool(improved), shift=shift)


def result(repo: str, store, record: dict, hide: dict[str, str] | None = None):   # `hide`: the report's mask
    """A measurement saved. One the owner must judge waits; a failure goes to the build agent up to the round cap,
    the run kept at the measurement; a wrong input stops for the owner, whose input it is (`give`, `start`)."""

    from . import oneshot_review   # it imports this module

    o = store.get()
    if record.get("manual"):
        return save_stage(repo, store, record)
    runs = [*(o.get("measures") or []), record]
    best = _measurement_reference(o, record)
    # A confirmed outage can truncate the report before any comparable metric is available.
    prior = best or o.get("best_measured") or (rrsi.measured_score(runs[-2]) if len(runs) > 1 else None)
    if outage := _confirmed_outage(o, record, prior):
        record["status"] = "infra_degraded"
        store.put(measures=runs, best_measured=prior, working=None, fix=None, episode_from=None)
        store.stop("infra_degraded", masked(outage, hide))
        return None
    score = rrsi.measured_score(record)
    lost = _measured_change(o, record, score, best)
    shift = rrsi.shift_due(o) and not o.get("convergence_shift_used")
    best, improved, changes = _measured_best(o, best, score)
    repair_info = o.get("build_repair") or {}
    repairing = (repair_info.get("kind") in ("measure", "review") and record.get("head") == repair_info.get("head"))
    if repairing and record["status"] == "failed":
        changes.update(_measure_progress(o, record, improved, shift))
    if changes:
        store.put(**changes)
    if o.get("active_slice") and o.get("defects_pending"):
        oneshot_spec.saved(repo, oneshot={"measures": runs})
        if then := oneshot_build.pending_fix(repo):
            return then
    if record["status"] == "owner":
        oneshot_spec.saved(repo, oneshot={"measures": runs, "working": None})
        return None
    if record["status"] == "episodes":   # passed from the episode it failed in: the whole pass, at once, no build
        oneshot_spec.saved(repo, oneshot={"measures": runs, "working": None, "episode_from": None})
        return lambda: whole(repo)
    if record["status"] == "passed":
        if owner_approval(o):
            return resume_review(repo, store, o, runs)
        inherited = _maybe_inherit_fix_approval(repo, store, o, record, runs)
        if inherited or runs[-1].get("owner"):
            return inherited
        oneshot_spec.saved(repo, oneshot={"measures": runs, "working": None, "measure_fails": 0, "episode_from": None})
        work.notice("자동 실측 통과 · 주인 확인이 필요합니다", f"{repo} · 실측 결과와 다음 단계를 확인하세요.")
        return None
    if record["status"] == "stale":   # an input changed while it ran: no fault of the build, measured again
        oneshot_spec.saved(repo, oneshot={"measures": runs})
        store.stop("measure", masked(record["error"], hide))
        return None
    checkpoint = record.get("mode") == "auto" or "retry" in record
    at = {"episode_from": record["episode"]} if checkpoint and record.get("episode") else {}
    if record["status"] == "input":   # never counted: the program is not shown wrong until the owner keeps the value
        oneshot_spec.saved(repo, oneshot={"measures": runs, **at})
        store.stop("measure-input", masked(record["input_error"]["asked"], hide))
        return None
    if (lost and repair_info.get("kind") == "measure"
            and record.get("head") == repair_info.get("head") == o.get("built_head") != best["head"]):
        try:
            tree = Path(oneshot_spec.spec_of(repo)["worktree"])
            files = _restore_best(tree, record["head"], best["head"])
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            store.put(measures=runs)
            store.stop("measure", masked(str(exc), hide))
            return None
        record["rolled_back_to"] = best["head"]
        current = oneshot_spec.saved(repo, oneshot={"measures": runs})["oneshot"]
        memory = rrsi.regression_memory(current, record["head"], best, lost, files)
        store.put(built_head=best["head"], build_repair=None, episode_from=None, rrsi=memory)
        at = {"episode_from": None}
    elif o.get("active_slice") and (then := upstream_failure(repo, store, record, runs, hide)):
        return then
    why = masked(failure(record), hide)
    count = oneshot_escalate.counted({} if improved else o, "measure_fails", why)
    # Both autonomous tiers must see the full failed report before they take over.
    if convergence.exhausted(current := store.get()):
        store.put(measures=runs, **count, **at, fix="measure")
        convergence.handoff_or_stop(repo, store, store.get(), kind="measure", stage="build", why=why, stop="measure")
        return None
    # Verified repairs have their own bounded window. Keep the round cap for direct measurement retries.
    if not repairing and (fails := count["measure_fails"]) >= oneshot_review.cap() and not rrsi.parallel(
            {**current, "fix": "measure", "measures": runs}):
        oneshot_spec.saved(repo, oneshot={"measures": runs, **count, **at})
        why = masked(f"실측이 {fails}번 실패했다 — {failure(record)}", hide)   # masked whole, as shown
        return lambda: oneshot_escalate.stuck(repo, store, "measure", "build", why, "measure")
    return repair(repo, {"measures": runs, **count, **at})


def upstream_failure(repo, store, record, runs, hide):
    failed = failed_metrics(record)
    evidence = masked(json.dumps([record.get("error"), failed], ensure_ascii=False), hide)
    try:
        return oneshot_build.cross_slice(oneshot_spec.spec_of(repo), "measure", evidence, measures=runs,
                                         failed_metrics=failed)
    except (ValueError, OSError) as exc:
        store.put(measures=runs, working=None, stopped={"reason": "measure", "state": "measure", "detail": str(exc)})
        return lambda: False


def whole(repo: str) -> None:
    """The whole pass from the first episode after a run from a later one passed (plan 18): measured at once, under
    the lock `launch` asks for. A run that meanwhile moved on (a stop, the owner's words) is left as it is."""

    with oneshot._lock:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        if o.get("stage") != "measure" or o.get("working") or o.get("stopped"):
            return
        spec, plan, _ = measuring(repo)
        launch(repo, spec, plan)


def repair(repo: str, fields: dict, fix: str = "measure"):
    """The build turn repairing the measured program, `fields` saved with it, at the measurement (`turn_stage`)."""

    text = fixing(oneshot_spec.saved(repo, oneshot={**fields, "fix": fix, "attempts": 0, "working": "build", "stopped": None}))
    return lambda: oneshot_build.send(repo, "build", text)


def repair_files(folder, bad):
    log = chapters.safe_file(folder, "serve.log")
    given = chapters.safe_file(folder, GIVEN)
    typed = ""
    if given and (bad or {}).get("given") is True:
        try:
            typed = given.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass  # An unavailable quote must not block the repair.
    return typed, tail(log, {}) if log else ""


def fixing(spec: dict) -> str:
    """The build turn after the committed plan no longer held, the measurement of the built HEAD failed, or the
    owner refused it; empty when none of them stands. `[재개]` sends it again (`oneshot_review.build_turn`)."""

    o = spec["oneshot"]
    if o.get("fix") in ("plan", "moved"):
        return ((f"The committed `{PLAN}` no longer holds: {o.get('broken')}\n\nFix it and end this turn on a new "
                 "commit; the measurement runs before any review.\n\n" if o["fix"] == "plan" else
                 f"The worktree moved after HEAD `{o.get('built_head')}` passed the build check: {o.get('moved')}. Commit "
                 "what belongs to the build, or undo it, and finish the turn; the build check and a new measurement "
                 "follow.\n\n") + oneshot_build.build_text(spec))
    last = (o.get("measures") or [None])[-1]
    if (repair := interrupted_repair(spec, o, last)) is not None:
        return repair
    folder = chapters.run_folder(oneshot_spec.store(spec["repo"]).folder / "measure", last)
    if last.get("status") in ("failed", "input"):
        auto, bad = last.get("mode") == "auto", last.get("input_error")
        rows = last.get("metrics") or []
        report = last
        missing = []
        if auto:
            node = criteria.metric_observations(last)
            missing = node.get("unobserved", [])
            rows = [m for m in failed_metrics(last) if m.get("id") in node.get("failed", ())]
            report = {**last, "metrics": [m for m in rows if "value" in m and m.get("pass")]}
        # The text this measurement gave the script, masked when kept (`keep_given`): a sentence where a value was
        # asked is the owner saying what they mean.
        typed, log = repair_files(folder, bad)
        why = (f"The {'server' + chr(39) + 's own ' if auto else ''}real measurement of HEAD `{last['head']}` failed: "
               + (f"the measuring script reported the owner's input `{bad['input']}` as wrong: {bad['why']}\n\nThe owner "
                  "was shown this and kept the input as it is: it stands. Check it against the real service outside "
                  "the code that refused it and fix the program, or name that check in `checked` (contract below).\n\n"
                  + (f"What the owner put in that box, in their own words:\n\n> {typed}\n\nWhere it is not the value "
                     "the input asks for, it is the owner telling you what they mean: read it against the requirements "
                     "and the contract below before you change anything.\n\n" if typed else "")
                  if bad else f"{failure(report)}.\n\n")
               + watch_.text(oneshot_spec.store(spec["repo"]).folder / "measure", last)
               + ear_.text(oneshot_spec.store(spec["repo"]).folder / "measure", last)
               + (f"It ran the episodes {', '.join(f'`{e}`' for e in ran)} and stopped in `{last['episode']}`. "
                  f"The server follows the episode's retry policy ({last.get('retry', 'current')}) on the fixed build. A partial pass requires "
                  "a whole pass from the first episode.\n\n"
                  if (ran := [e["id"] for e in last.get("episodes") or []]) and last.get("episode") else "")
               + (f"Unobserved required metrics (still unresolved): {', '.join(missing)}.\n\n" if missing else "")
               + f"The metrics {'that failed' if auto else 'as measured'}:\n\n```json\n"
               f"{json.dumps(rows, ensure_ascii=False, indent=2)}\n```\n\n"
               + (f"The report's notes:\n\n```\n{last['notes']}\n```\n\n" if last.get("notes") else "")
               + f"The end of the measuring script's output:\n\n```\n{last.get('tail', '')[-1500:]}\n```\n\n"
               f"The end of the log of what it measured (the program, or the backend):\n\n```\n"
               f"{log}\n```\n"
               + (f"\n{logs}\n" if (logs := oneshot_logs.note(last.get("logs") or [])) else ""))
    elif (last.get("owner") or {}).get("approve") is False:
        why = (f"The owner listened to the real measurement of HEAD `{last['head']}` and refused it. They wrote, in "
               f"their own words:\n\n> {last['owner']['note']}\n\n"
               + watch_.text(oneshot_spec.store(spec["repo"]).folder / "measure", last)
               + ear_.text(oneshot_spec.store(spec["repo"]).folder / "measure", last) + "The metrics as measured:\n\n```json\n"
               f"{json.dumps(last.get('metrics') or [], ensure_ascii=False, indent=2)}\n```\n")
    else:
        return ""
    observations = {k: last[k] for k in ("timings", "violations") if last.get(k)}
    return (chapters.repair_note(spec, last, folder, specs.SPECS, chapter_plan) + why
            + (f"\nScenario evidence (seconds)\n```json\n{json.dumps(observations, ensure_ascii=False)}\n```\n" if observations else "")
            + "\nFind the cause against the real services, fix it and commit. The server reruns the real "
            "measurement before review.\n\n" + oneshot_build.build_text(spec))


# -- What the owner does ----------------------------------------------------------------------------------

def _require_idle_measure(o: dict) -> None:
    oneshot_spec.supported(o)
    if o.get("stage") != "measure" or o.get("working"):
        raise HTTPException(409, f"지금 할 수 없다 — {o.get('stage')}{' 진행 중' if o.get('working') else ''}")


def at_measure(repo: str) -> dict:
    """The spec while the run is at the measurement with no worker running; otherwise 409."""

    spec = oneshot_spec.spec_of(repo)
    _require_idle_measure(spec["oneshot"])
    return spec


def measuring(repo: str, plan_needed: bool = True) -> tuple[dict, dict | None, str]:
    """`(spec, plan, why the plan does not hold)` while the run is at the measurement with no worker running."""

    o = (spec := at_measure(repo))["oneshot"]
    try:
        return spec, planned(Path(spec["worktree"]), spec, o.get("built_head")), ""
    except ValueError as exc:
        if plan_needed:
            raise HTTPException(409, str(exc)) from None
        return spec, None, str(exc)


class Value(BaseModel):
    value: str = ""
    head: str = ""   # the input as the owner's screen showed it, with the built HEAD whose plan it read:
    env: str = ""    # a plan rebuilt since is refused
    kind: str = ""


def input_plan(spec: dict, *, built_only=False) -> tuple[str, dict]:
    """Smoke reads the current commit, including before the first successful build."""
    o = spec["oneshot"]
    if not spec.get("worktree"):
        raise ValueError("실측 계획을 읽을 작업트리가 없다")
    tree = Path(spec["worktree"])
    building = oneshot_spec.turn_stage(o) in ("tests", "build")
    head = oneshot_build.head(tree) if building and not built_only else o.get("built_head")
    if not head:
        raise ValueError("아직 커밋한 실측 계획이 없다")
    return head, planned(tree, spec, head)


def shown_input(head: str, plan: dict, iid: str, body: Value) -> dict:
    """The input the owner's screen showed, or 409 when the plan they followed is not this one. Its change retires
    a result waiting for the owner's verdict: a secret's through `oneshot_needs.stored`, before the store changes;
    a plain value's in the same save as the value (`plain_input`)."""

    x = next((x for x in plan["inputs"] if x["id"] == iid), None)
    if x is None:
        raise HTTPException(404, f"실측 계획에 없는 입력이다: {iid}")
    if (body.head, body.env, body.kind) != (head, x["env"], x["kind"]):
        raise HTTPException(409, "실측 계획이 그 사이 바뀌었다 — 다시 불러와 새 칸에 넣는다")
    return x


def plain_input(spec: dict, given: dict) -> dict:   # the same values again change nothing, a waiting result included
    return spec if given == kept(spec) else retire(
        spec, "입력이 바뀌었다 — 이 결과는 판정하지 않고 바뀐 입력으로 다시 잰다", measure_given=given,
        smoke_revision={**(spec["oneshot"].get("smoke_revision") or {}), "text_ts": time.time_ns()},
        input_since=len(spec["oneshot"].get("measures") or []))


def retire(spec: dict, why: str, top: dict | None = None, **fields) -> dict:
    """The result waiting for the owner, their verdict or their measurement after the server's own pass, set
    aside (`stale`) with `why`, saved with `fields` (and the spec's own `top` fields) in one save: what it
    measured is no longer what would be judged."""

    runs = list(spec["oneshot"].get("measures") or [])
    if runs and runs[-1]["status"] in ("owner", "passed") and not runs[-1].get("owner"):
        runs[-1] = {**runs[-1], "status": "stale", "error": why}
        fields["measures"] = runs
    return oneshot_spec.saved(spec["repo"], oneshot=fields, **(top or {})) if fields or top else spec


def in_lane(fn):
    """A measure request about a sliced run runs in the active slice's lane — the slice that is measuring — and an
    unsliced run's is untouched (`26-pipeline-pr-slices.md`, "The active slice and its lifecycle")."""

    import functools

    @functools.wraps(fn)
    def wrapped(repo, *a, **k):
        try:
            raw = oneshot_spec.raw(repo)
        except HTTPException:
            return fn(repo, *a, **k)
        with oneshot_spec.lane_of(raw):
            return fn(repo, *a, **k)

    return wrapped


class AiEvaluation(BaseModel):
    head: str
    policy: Literal["auto", "on", "off"]


@router.post("/api/oneshot/spec/{repo}/measure/ai-eval")
@in_lane
def ai_evaluation(repo: str, body: AiEvaluation) -> dict:
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.supported(o)
        if o.get("stage") not in ("tests", "build", "measure") or o.get("working") == "measure":
            raise HTTPException(409, "실측 전이나 실측이 멈췄을 때 설정을 바꿀 수 있습니다.")
        try:
            head, _ = screen_revision(spec, input_plan)
        except (OSError, ValueError):
            raise HTTPException(409, "현재 실측 계획을 읽을 수 없습니다.") from None
        if head != body.head:
            raise HTTPException(409, "빌드가 바뀌었습니다. 새로 고쳐 주세요.")
        if o.get("ai_eval", "auto") != body.policy:
            last = (o.get("measures") or [{}])[-1]
            restart = {"measure_restart_after": last["n"]} if last.get("status") == "failed" else {}
            spec = retire(spec, "눈·귀 AI 평가 설정이 바뀌어 다시 실측합니다.",
                          ai_eval=body.policy, episode_from=None, measure_fails=0, measure_fails_seen=[], **restart)
    return oneshot_spec.view(spec)


def editable_input(repo, iid, body, *, giving=False):
    spec = oneshot_spec.spec_of(repo)
    o = spec["oneshot"]
    current = (giving and body.kind == "secret") or (
        body.kind == "text" and o.get("stage") == "build" and o.get("stopped")
        and not o.get("working") and not o.get("inflight")
    )
    if current:
        oneshot_spec.supported(o)
    else:
        _require_idle_measure(o)
    try:
        head, plan = input_plan(spec, built_only=not current)
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(409, f"실측 계획을 확인할 수 없다 — {exc}") from None
    x = shown_input(head, plan, iid, body)
    if o.get("stage") == "build" and x.get("resolve"):
        raise HTTPException(409, "서버가 확인하는 입력입니다.")
    return spec, x


@router.post("/api/oneshot/spec/{repo}/measure/inputs/{iid}")
@in_lane
def give(repo: str, iid: str, body: Value) -> dict:
    """One input the owner got by following its steps: a secret to Credential Manager, other text to the spec."""

    with oneshot._lock:
        spec, x = editable_input(repo, iid, body, giving=True)
        value = body.value.strip()
        if not value or len(value) > MAX_TEXT:
            raise HTTPException(400, f"값이 비었거나 {MAX_TEXT}자를 넘는다")
        if x["kind"] == "secret":
            oneshot_needs.stored(repo, x["env"], value)
        else:
            plain_input(spec, {**kept(spec), x["env"]: {"value": value, "what": x["what"]}})
    if spec["oneshot"].get("stage") == "measure":
        remeasure(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def remeasure(repo: str) -> None:
    """A `measure-input` stop the owner answered with a new value: measured again at once, no build between. The
    measurement that asked may still be letting the tree go; it is waited for outside the lock."""

    if ((oneshot_spec.spec_of(repo)["oneshot"].get("stopped") or {}).get("reason") != "measure-input"):
        return
    if (thread := oneshot._workers.get(oneshot_spec.store(repo).key)) and thread.is_alive():
        thread.join(60)
    with oneshot._lock:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        if o.get("working") or (o.get("stopped") or {}).get("reason") != "measure-input":
            return   # another answer meanwhile started it, or the stop was answered otherwise
        spec, plan, _ = measuring(repo)
        o = spec["oneshot"]
        if not kept_input(o, o["measures"][-1]) and all(has(spec, x) for x in plan["inputs"]):
            launch(repo, spec, plan)


@router.delete("/api/oneshot/spec/{repo}/measure/inputs/{iid}")
@in_lane
def take_back(repo: str, iid: str, head: str = "", env: str = "", kind: str = "") -> dict:
    with oneshot._lock:
        spec, x = editable_input(repo, iid, Value(head=head, env=env, kind=kind))
        if x["kind"] == "secret":
            oneshot_needs.stored(repo, x["env"], None)
        else:
            plain_input(spec, {k: v for k, v in kept(spec).items() if k != x["env"]})
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


class Start(BaseModel):
    head: str = ""   # the built HEAD the owner saw; any other is refused with 409
    n: int = 0   # the measurement whose result the owner saw: a repair it sends is of that one, never a later one


def _queue_stop(o, pre_measure):
    stop = o.get("stopped") or {}
    if stop.get("source") == "gpu_queue":
        return stop
    if pre_measure:
        # A pre-measurement preserves an unrelated owner stop. Its own failure stays in the attempt.
        last = (o.get("pre_measures") or [{}])[-1]
        if last.get("status") == "stopped" and last.get("source") == "gpu_queue":
            return last
    return None


def checked_queue_stop(repo: str, *, pre_measure=False) -> dict:
    """Probe outside the run lock. Only the same stop may be retried under it."""
    spec = oneshot_spec.spec_of(repo)
    if stop := _queue_stop(spec["oneshot"], pre_measure):
        oneshot_spec.verify_queue(spec)
        return {"checked_stop": stop}
    return {}


def require_checked_queue(o, *, checked_stop=None, pre_measure=False):
    if _queue_stop(o, pre_measure) != checked_stop:
        raise HTTPException(409, "GPU 큐 중지 상태가 바뀌었습니다. 다시 확인하세요.")


@router.post("/api/oneshot/spec/{repo}/measure/start")
@in_lane
def start(repo: str, body: Start) -> dict:
    verification = checked_queue_stop(repo)
    with oneshot._lock:   # the request checked, then the owner's waiting words, then the old plan (`oneshot_tell`)
        if body.head != (now := at_measure(repo)["oneshot"]).get("built_head"):
            raise HTTPException(409, "빌드가 그 사이 바뀌었다 — 다시 불러와 새 화면에서 시작하라")
        require_checked_queue(now, **verification)
        if now.get("fix"):   # a repair still owed: only `[재개]` sends it on, the owner's waiting words included
            raise HTTPException(409, "빌드 에이전트의 수리가 끝나지 않았다 — 다시 불러와 [재개]로 이어 간다")
        if oneshot.diverted(oneshot_spec.store(repo), "measure"):
            return oneshot_spec.view(oneshot_spec.spec_of(repo))
        spec, plan, broken = measuring(repo, plan_needed=False)
        o = spec["oneshot"]   # a measurement stopped (a wrong input, a restart) starts again from here
        last = exclusions.latest(o)
        if o.get("dev_ui_repair"):
            spec = oneshot_spec.saved(repo, oneshot={"dev_ui_repair": None})
        if broken:   # the committed plan no longer holds: only the build agent can fix it
            then = repair(repo, {"broken": broken}, "plan")
        elif o.get("defects_pending"):   # defects the owner saw in this build are repaired before it is measured again
            then = oneshot_tell.mend(repo)
        elif (ready_for_review(o) and body.n == last["n"]) or (plan.get("pre_measure") and not plan["episodes"]):
            # Older servers parked a repaired build here even after the owner had approved.
            if why := pre_problem(spec, oneshot_spec.existing_folder(spec), plan):
                raise HTTPException(409, why)
            to_review(repo, o.get("measures") or [])
            then = lambda: oneshot_build.review_module().begin(repo)  # noqa: E731
        elif needs_repair(o, last):
            # The capped failure, or an input the owner kept as it was, goes to the build agent, never measured again;
            # an input an earlier version disputed at its cap is measured again, so the owner is asked about it.
            if body.n != last["n"]:   # a screen that never showed this result: the owner answers it first
                raise HTTPException(409, "그 사이 새 실측 결과가 나왔다 — 다시 불러와 그 결과를 보고 고른다")
            then = repair(repo, {"measure_fails": 0, **convergence.restart(o)})
        else:   # the same lock scope decides and launches: no other request's result slips in between
            if last and last["status"] == "failed" and last.get("input_error"):   # its count was the disputes'
                spec = oneshot_spec.saved(repo, oneshot={"measure_fails": 0})
            then = launch(repo, spec, plan, **verification)
    if then:   # the build agent's turn goes after the lock is let go
        then()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def needs_repair(o, last):
    return last and last["head"] == o["built_head"] and last["n"] != o.get("measure_restart_after") and (
        last["status"] == "failed" and not last.get("input_error") or kept_input(o, last))


def kept_input(o: dict, last: dict) -> bool:   # `last` called an input wrong, and none changed since it
    # A text dispute recorded before `given` existed is measured once more, so the repair can quote the owner.
    bad = last.get("input_error") or {}
    return last["status"] == "input" and int(o.get("input_since") or 0) < last["n"] \
        and not (bad.get("kind") == "text" and "given" not in bad)


def require_inputs(spec, plan):
    if missing := [x["id"] for x in plan["inputs"] if not has(spec, x)]:
        raise HTTPException(400, f"아직 넣지 않은 입력이 있다: {', '.join(missing)}")


def launch(repo: str, spec: dict, plan: dict, *, restart: bool = False, chapter_id: str | None = None,
           checked_stop=None) -> None:
    """Start under the run lock. Stage callers check inputs before launch and the worker checks again."""
    o = spec["oneshot"]
    require_checked_queue(o, checked_stop=checked_stop)
    if not chapter_id:
        require_inputs(spec, plan)
    if why := oneshot_budget_view.problem(spec, plan):
        raise HTTPException(409, why)
    if (last := exclusions.latest(o)) and last["head"] == o["built_head"] and waiting(last):
        raise HTTPException(409, "이 빌드의 실측이 판정을 기다린다 — 듣고 승인하거나 거절한다")
    HALTS[repo] = Halted()   # before the worker: a stop pressed as it starts is kept
    # A stop before the new verdict must not send the previous failure back to the builder.
    fields = {"episode_from": None, "fix": None, "measure_fails": 0, "measure_fails_seen": [],
              "measure_restart_after": last["n"]} if restart else {}
    if not chapter_id:
        fields.update(convergence.restart(o))
    HALTS[repo].previous_stop = o.get("stopped")
    args = (repo, "auto", chapter_id) if chapter_id else (repo,)
    oneshot.start_worker(oneshot_spec.store(repo), "measure", measure, args, fields)


@router.post("/api/oneshot/spec/{repo}/measure/stop")
@in_lane
def stop(repo: str) -> dict:
    with oneshot._lock:   # a stop accepted here is seen by `decided`, which saves the outcome under it
        if halt := HALTS.get(repo):
            halt.owner_stop = True
            halt.flag()
    if halt:   # a launch between its last look and its resume is waited for outside the shared lock
        halt.settled()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def approval_problem(spec, plan, last):
    return (exclusions.refusal(Path(spec["worktree"]), spec)
            or oneshot_build.missing_evidence(spec["oneshot"], last)
            or pre_problem(spec, oneshot_spec.existing_folder(spec), plan))


class Decision(BaseModel):
    head: str = ""
    n: int = 0   # the measurement the owner listened to: a later one, even of the same HEAD, is refused
    approve: bool = False
    note: str = ""


@router.post("/api/oneshot/spec/{repo}/measure/decide")
@in_lane
def decide(repo: str, body: Decision) -> dict:
    """Decide on a live owner run or a complete automated pass for the current build."""

    from . import oneshot_review   # it imports this module

    note = body.note.strip()
    with oneshot._lock:
        spec, plan, _ = measuring(repo, plan_needed=False)
        o, tree = spec["oneshot"], Path(spec["worktree"])
        runs = list(o.get("measures") or [])
        last = runs[-1] if runs else None
        if not last or last["head"] != o.get("built_head") or body.head != last["head"] or body.n != last["n"] \
                or not (waiting(last) or next_step(o, plan, spec=spec) == "decide"):
            raise HTTPException(409, "판정할 실측이 없다 — 다시 불러온다")
        if body.approve and (why := approval_problem(spec, plan, last)):
            raise HTTPException(409, why)
        if not body.approve and not note:
            raise HTTPException(400, "거절하려면 무엇이 틀렸는지 적는다")
        if len(note) > MAX_TEXT:
            raise HTTPException(400, f"글은 {MAX_TEXT}자까지다")
        # The tree is the one measured, read while no turn writes it. A moved one retires the result and goes back
        # through the build check, then a new measurement: never a verdict on code that is no longer there.
        let_go = hold(work._busy, work_lock, str(tree), "작업트리를 다른 턴이 쓰고 있다", kind="turn")
        try:   # held until the verdict is saved: no turn moves HEAD between the check and the record of it
            why = oneshot_review.moved(spec, tree, "built_head")
            if not why and body.approve and last.get("mode") == "auto" and "app" in plan:
                if changed := product.changed(last.get("build")):
                    retire(spec, changed)
                    raise HTTPException(409, f"{changed} — [자동 실측 시작]으로 다시 잰다")
            try:   # the mask, read apart from the launch toolchain: every secret of the plan, or none
                env, hide = env_of(spec, plan, oneshot_needs.gate_env(spec, dict(os.environ), True)) if plan \
                    else ({}, None)
                if hide is not None and not all(x["env"] in env for x in plan["inputs"] if x["kind"] == "secret"):
                    hide = None   # a secret the store no longer holds
            except (OSError, ValueError):   # a secret not read now
                hide = None
            if note and hide is None:   # a note is kept only behind a mask holding every secret
                raise HTTPException(409, "메모를 가릴 비밀값을 지금 읽지 못했다 — 메모 없이 승인하거나 다시 시도한다")
            hide = hide or {}   # no note: the record was masked when it was made
            runs[-1] = {**last, "owner": {"approve": body.approve, "note": masked(note, hide), "ts": time.time()}}
            if why:
                retire(spec, f"실측한 뒤 작업트리가 바뀌었다 — {why}")
                then = repair(repo, {"moved": why}, "moved")
            elif body.approve:
                spec = to_review(repo, runs)
                if o.get("revision"):
                    then = lambda: oneshot_review.begin(repo)   # noqa: E731 — stays local through independent review
                else:
                    then = lambda: (noted_comment(repo, masked(commented(spec, runs[-1]), hide)),   # noqa: E731
                                    oneshot_review.begin(repo))
            else:
                then = declined(repo, spec, runs)
        finally:
            let_go()
    then()
    with oneshot_spec.lane_of(oneshot_spec.raw(repo)):
        return oneshot_spec.view(oneshot_spec.spec_of(repo))


def declined(repo, spec, runs):
    try:
        then = oneshot_build.cross_slice(spec, "owner", runs[-1]["owner"]["note"],
                                         details=lambda: {"source": "measure"}, measures=runs)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return then or repair(repo, {"measures": runs})


def noted_comment(repo: str, why: str) -> None:
    """A comment that could not be posted: kept on its measurement, and told to the owner, whose screen has moved
    on to the review by then. A failed save of it is told too, and never keeps the review from starting."""

    if why:
        try:
            runs = list(oneshot_spec.spec_of(repo)["oneshot"].get("measures") or [])
            runs[-1] = {**runs[-1], "comment_error": why}
            oneshot_spec.saved(repo, oneshot={"measures": runs})
        except Exception as exc:
            why = f"{why} (그 사유를 원샷 기록에 저장하지도 못했다: {type(exc).__name__})"
        work.notice("실측 기록을 PR 에 달지 못했다", f"{repo} · {why} — 기록은 원샷 화면에 남아 있다")


@router.get("/api/oneshot/spec/{repo}/measure/{n}/clips/{name}")
@in_lane
def clip(repo: str, n: int, name: str) -> FileResponse:
    spec = oneshot_spec.spec_of(repo)
    record = next((m for m in spec["oneshot"].get("measures") or [] if m["n"] == n), None)
    if not record or name not in (record.get("clips") or []):
        raise HTTPException(404, "그런 클립이 없다")
    file = oneshot_spec.store(repo).folder / "measure" / record["folder"] / "clips" / name
    if not plain(file) or not all(plain(d, stat.S_IFDIR) for d in (file.parent, file.parent.parent)):   # no link
        raise HTTPException(404, "클립 파일이 없다")
    return FileResponse(file, media_type=CLIPS[file.suffix.lower()])


oneshot_spec.VIEWS.append(shown)   # the screen's fields, in `oneshot_kept`


def earlier_text_dispute(repo: str, o: dict) -> None:
    """A repair an earlier version sent for a `text` dispute it kept no words of goes back to the owner's question:
    `[실측 시작]` then measures again (`kept_input`), and the repair that follows quotes them. Only a repair the
    restart cut, or one with no stop: a question the build put to the owner is theirs to answer first."""

    last = (o.get("measures") or [None])[-1]
    bad = (last or {}).get("input_error") or {}
    if (o.get("stopped") or {}).get("reason", "restart") != "restart":
        return
    if last and o.get("fix") == "measure" and last["head"] == o.get("built_head") and last["status"] == "input" \
            and bad.get("kind") == "text" and "given" not in bad:
        oneshot_spec.saved(repo, oneshot={"fix": None, "working": None, "stopped": {
            "reason": "measure-input", "detail": bad.get("asked", ""), "state": "measure"}})


oneshot_spec.RECOVERS.append(earlier_text_dispute)


def secret_changed(repo: str, env: str):   # the fields to put back if the store refuses
    """A secret about to change by any route (these boxes, the R1 sheet, `forget`): a waiting result no longer ran
    with it. A running one is set aside when it ends, by `changes`, counted once the store changed."""
    o = (spec := oneshot_spec.spec_of(repo))["oneshot"]   # a changed value is measured again, never sent to the build
    runs = o.get("pre_measures") or []
    updated = [dict(r, status="stale", error="비밀 값이 바뀌었습니다.")
               if r["status"] == "passed" and env in r["env_names"] else r for r in runs]
    fields = {"pre_measures": updated} if updated != runs else {}
    undo = {"pre_measures": runs} if fields else {}
    revision = {"ts": time.time()}
    try:   # one no measurement reads (`reads`) leaves the results and a dispute as they are
        _, plan = input_plan(spec)
        if env.upper() not in reads(spec, plan):
            if fields:
                oneshot_spec.saved(repo, oneshot=fields)
            return undo
        for x in plan["inputs"]:
            if x["kind"] == "secret" and x["env"] == env:
                revision.update(id=x["id"], env=env)
    except (KeyError, OSError, ValueError):   # no plan to read: taken as one it reads
        pass
    retire(spec, "비밀 값이 바뀌었다 — 이 결과는 판정하지 않고 다시 잰다", input_since=len(o.get("measures") or []),
           smoke_revision=revision, **fields)
    return {**undo, "measures": o.get("measures") or [], "input_since": o.get("input_since"),
            "smoke_revision": o.get("smoke_revision")}


oneshot_needs.INPUT_PLAN = input_plan
oneshot_needs.CHANGED.append(secret_changed)
oneshot_spec.SHEETS.add("measure")
oneshot_spec.WAITS.add("measure")


def _resume_after_budget(repo: str) -> None:
    head = oneshot_spec.spec_of(repo)["oneshot"].get("built_head") or ""
    if not head:
        return
    try:
        start(repo, Start(head=head))
    except HTTPException:
        pass


oneshot_spec.ENTRIES["budget_resume"] = _resume_after_budget


def interrupted_repair(spec, o, last):
    if last_cut(o) or not last or (last["head"] != o.get("built_head") and last.get("rolled_back_to") != o.get("built_head")):
        if not (o.get("fix") == "measure" or chapters.current_defects(o)):
            return ""
        record = triage.latest(o)
        base = oneshot_spec.store(spec["repo"]).folder / "measure"
        note = chapters.repair_note(spec, record, chapters.run_folder(base, record), specs.SPECS, chapter_plan) if record else ""
        return note + cut_text(spec) + oneshot_build.build_text(spec)
    return None
