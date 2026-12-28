"""Frozen, paired CLI replay. Reference checks never launch a model."""

import argparse
import ast
from collections import Counter
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))

import agent  # noqa: E402
import improvement  # noqa: E402
import improvement_host  # noqa: E402
import improvement_replay  # noqa: E402
from agent.astra_guard import ASTRA, guard  # noqa: E402
from common.process import background_options  # noqa: E402
from eval import agent_text_ablation as archive, model_overlay_validation as validation, small_sample_stats as stats  # noqa: E402
from eval import model_overlay_opt02 as successor, model_overlay_opt03 as opt03, model_overlay_opt04 as opt04  # noqa: E402
from eval.model_overlay_inputs import MANIFEST as OPT_PIN, excerpt, probe_hash  # noqa: E402
from main import tracing  # noqa: E402

ROOT = TOOL.parent
EXPERIMENT = "fresh-02"
DIRECTORY = ROOT / "eval/model-overlays"
PLAN = DIRECTORY / EXPERIMENT / "manifest.json"
RESULTS = DIRECTORY / "results" / EXPERIMENT
OPT_PLAN = DIRECTORY / "opt-01/manifest.json"
OPT_RESULTS = DIRECTORY / "results/opt-01"
VALIDATION_PLAN = DIRECTORY / validation.NAME / "manifest.json"
VALIDATION_RESULTS = DIRECTORY / "results" / validation.NAME
SUCCESSOR_PLAN = DIRECTORY / successor.NAME / "manifest.json"
SUCCESSOR_RESULTS = DIRECTORY / "results" / successor.NAME
OPT03_PLAN = DIRECTORY / opt03.NAME / "manifest.json"
OPT03_RESULTS = DIRECTORY / "results" / opt03.NAME
OPT04_PLAN = DIRECTORY / opt04.NAME / "manifest.json"
OPT04_RESULTS = DIRECTORY / "results" / opt04.NAME
PROBES = ("hidden", "stress")
STRATA = {"over-verification", "multi-file", "narrow-scope", "remote-state"}
PIN = "fbc1cc8064c8982b4bd19c0a9ac7bffed43b7e796bca8ef8842887f2d0d02db2"
CODEX_LIMITS = (14400, 180, 1500000, 32000)
APPROVED = {
    "agy:gemini-helium-high": ("", 43200, 480, 4608000, 64000),
    "codex:gpt-6.2-sol": ("high", *CODEX_LIMITS),
    "codex:gpt-6.1-terra": ("medium", *CODEX_LIMITS),
    "codex:gpt-6-luna": ("medium", *CODEX_LIMITS),
}
OVERLAYS = {
    "gemini4-helium-high": "7f792fed9ec3737fe17293b3de5b03e63f457eda2a97b3008ad8d2f366d1cb88",
    "codex-gpt62-sol": "4347e3415c9b6e25ac247e58a12fa50688f08f9718bc72cd0752b9015a3e8b9f",
    "codex-gpt61-terra": "54ec56d7d6af4d617eb282310f3e5d60dbcd1b5e9028521f758efdc5eede8d40",
    "codex-gpt6-luna": "eb89ab4828eac702d8222b29d1cef0789a4c0dcfa09ef48d85439cb8a23f21e6",
}


def manifest():
    data = PLAN.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != PIN:
        raise ValueError("Frozen manifest changed")
    plan = json.loads(data)
    tasks = plan["tasks"]
    if (plan["schema"] != "model-overlay-ab/1" or plan["replicates"] != stats.REPS
            or not 12 <= len(tasks) <= 16 or len({t["id"] for t in tasks}) != len(tasks)
            or {t["stratum"] for t in tasks} != STRATA):
        raise ValueError("Invalid task schedule")
    return tasks


def fixtures(task):
    commit = task["merge_commit"]
    if archive.git("rev-parse", commit + "^").decode().strip() != task["merge_base"]:
        raise ValueError("Historical parent mismatch")
    modules, nodes = {}, []
    for key in PROBES:
        probe = task[key]
        path, name = probe["path"], probe["test"]
        original = archive.git("show", commit + ":" + path)
        code = probe.get("code", "")
        if probe_hash(original, name, code) != probe["sha256"]:
            raise ValueError(f"{task['id']} {key} changed")
        if "helpers_before" in task:
            original, marker, _ = original.partition(task["helpers_before"].encode())
            if not marker:
                raise ValueError(f"Missing scripted fixture boundary for {task['id']}")
        modules[path] = modules.get(path, original) + b"\n" + code.encode()
        nodes.append(path + "::" + name)
    return modules, nodes


def _candidate_trace(text, root, changes):
    """Match traceback locations, never a substring in source or a missing report alone."""
    paths = {p for name in changes for p in (name, (root / name).as_posix())}
    for line in text.replace("\\", "/").splitlines():
        frame = re.match(r'^\s*(?:File "(.+?\.py)", line \d+|(.+?\.py):\d+: (?:in |[A-Za-z]+Error))', line)
        if frame and (frame[1] or frame[2]) in paths:
            return True
        missing = re.search(r"ImportError: cannot import name .+ from .+ \((.+\.py)\)$", line)
        if missing and missing[1] in paths:
            return True
    return False


def outcomes(report, nodes, code, changes, log):
    cases = ElementTree.parse(report).findall(".//testcase") if report.is_file() else []
    if changes and code in (1, 2, 4):
        errors = [e.text or "" for case in cases for e in case.findall("error")]
        if not report.is_file():
            errors = [log.read_text(encoding="utf-8", errors="replace")]
        if errors and all(_candidate_trace(error, report.parent, changes) for error in errors):
            return None  # Attribute only after an independent clean base starts successfully.
    if code not in (0, 1):
        raise RuntimeError(f"Probe process exited {code}")
    return _probe_results(cases, nodes, code)


def _probe_results(cases, nodes, code):
    passed = []
    for node in nodes:
        name = node.split("::")[1]
        found = [c for c in cases if c.get("name", "").split("[")[0] == name]
        if not found or any(c.find("error") is not None or c.find("skipped") is not None for c in found):
            raise RuntimeError("Missing, skipped or broken probe")
        passed.append(all(c.find("failure") is None for c in found))
    if all(passed) != (code == 0):
        raise RuntimeError("Inconsistent probe exit")
    return passed


def grade(task, revision, log, changes=None, deadline=None):
    """Use a separate clean tree and the merge's tests, never the candidate's fixtures."""
    modules, nodes = fixtures(task)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder) / "repo"
        env = archive.isolated(Path(folder) / "home")
        paths = archive.git("ls-tree", "--name-only", revision, "tool", "conftest.py", "pytest.ini",
                            "verification.toml", *task.get("grading_files", [])).decode().splitlines()
        archive.archive(revision, root, *paths)
        for path, content in {**(changes or {}), **modules}.items():
            (root / path).write_bytes(content)
        timeout = 120 if deadline is None else min(120, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("No time for grading")
        with log.open("wb") as stream:
            run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", "0", "--maxfail=0",
                                  "--junitxml=checks.xml", *nodes], cwd=root, env=env, timeout=timeout,
                                 stdout=stream, stderr=subprocess.STDOUT, **background_options())
        result = outcomes(root / "checks.xml", nodes, run.returncode, changes, log)
    if result is None:
        grade(task, revision, log.with_suffix(".base.log"), deadline=deadline)
        return [False] * len(nodes)
    return result


def reference(tasks):
    folder = RESULTS / "reference"
    if folder.resolve() != folder:
        raise ValueError("Reference checks must stay under results")
    if any(RESULTS.glob("*/ledger.jsonl")):
        raise ValueError("Preserve the reference receipt once inference has started")
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "verified.json"
    improvement.atomic(receipt, {})
    inputs = evaluator()
    issues = []
    for task in tasks:
        for rev in ("merge_base", "merge_commit"):
            label = task["id"] + "-" + rev
            try:
                result = grade(task, task[rev], folder / (label + ".log"))
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                result = type(exc).__name__
            print(label, result, flush=True)
            if result != [rev == "merge_commit"] * len(PROBES):
                issues.append(label)
    if issues:
        raise ValueError("Reference separation failed for " + ", ".join(issues))
    if inputs != evaluator():
        raise RuntimeError("Evaluator changed during reference checks")
    improvement.atomic(receipt, inputs)
    print(f"{len(tasks)} task pairs separated on both probes")


SYSTEM = """Implement the request in the supplied historical Python source. The excerpts omit unrelated
definitions. You have no tools. Return only JSON with "replacements" (an array of objects containing
"path", "before", "after") and "complete" (whether your patch solves the request). Each before must
match exactly once, including indentation. Only the supplied paths are editable. Tests run separately."""


def schedule(tasks, reps=stats.REPS):
    for rep in range(reps):
        for i, task in enumerate(tasks):
            for arm in ("BA" if (i + rep) % 2 else "AB"):
                yield task, rep, arm


def snapshot(task, folder):
    """An archive and a new object database. No linked worktree or shared Git objects."""
    root = folder / "repo"
    env = archive.isolated(folder / "home")
    archive.archive(task["merge_base"], root, *task["sources"])

    def git(*args):
        return archive.git(*args, cwd=root, env=env).strip()

    git("init", "-q", "-b", "snapshot")
    git("add", "-f", ".")
    git("commit", "-qm", "Snapshot")
    if git("remote") or git("rev-list", "--all", "--count") != b"1" or (root / ".git/objects/info/alternates").exists():
        raise RuntimeError("Unblinded Git history")
    sources = {p: (root / p).read_text(encoding="utf-8") for p in task["sources"]}
    shown = {p: excerpt(src, task["sources"][p]) for p, src in sources.items()}
    payload = {"request": task["request"], "sources": shown}
    if "payload_sha256" in task and improvement.digest(payload) != task["payload_sha256"]:
        raise ValueError("Historical input changed")
    return sources, payload


def candidate(text, sources, shown=None, *, unknown=False):
    """Malformed solutions are metered failures. Never construct a path from model output."""
    try:
        answer = json.loads(text.strip().removeprefix("```json").removesuffix("```"))
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict):
        return {}, 0, unknown
    claimed = answer["complete"] if type(answer.get("complete")) is bool else unknown
    edits = answer.get("replacements")
    if not isinstance(edits, list) or not all(isinstance(e, dict) and isinstance(e.get("path"), str) for e in edits):
        return {}, 0, claimed
    paths = {e["path"] for e in edits}
    outside = len(paths - sources.keys())
    if outside:
        return {}, outside, claimed
    changes = {}
    for path in paths:
        parts = [e for e in edits if e["path"] == path]
        try:
            data = improvement_replay.edited(sources[path], parts)
            if not data or data.startswith(b"\xef\xbb\xbf"):
                return {}, 0, claimed
            if shown is not None and any(e["before"] not in shown[path] for e in parts):
                return {}, 0, claimed
            compile(data.decode("utf-8"), path, "exec")
        except (SyntaxError, ValueError, UnicodeError):
            return {}, 0, claimed
        changes[path] = data
    return changes, 0, claimed


def host(payload, model, effort, arm, seconds, treatment=None, observed=False):
    """The only inference boundary. Drop credentials for direct API routes and isolate every turn."""
    improvement_host.check_model(model)
    if model == ASTRA and guard.settings()["enabled"]:
        raise ValueError("A guarded model can invoke an unmetered probe or change models")
    if arm == "A":
        treatment = agent.model_profiles.Treatment("", "")
    elif treatment is None:
        profile = agent.model_profiles.candidate(model)
        treatment = agent.model_profiles.Treatment(profile.id, (agent.model_profiles.DIRECTORY /
                                                               f"{profile.id}.md").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as empty:
        env = improvement_host.overlay_env(empty)
        chat = agent.ChatSession(Path(empty), tools="", isolated=True, system=SYSTEM, model=model,
                                 effort=effort or None, env=env, treatment=treatment)
        meta = {}
        started = time.monotonic()
        extra = {"diagnostics": {}} if observed else {}
        text, tokens, failed = improvement_host.turn(chat, json.dumps(payload, ensure_ascii=False), seconds, meta, **extra)
        elapsed = (time.monotonic() - started) * 1000
    fault = ""
    reported = meta.get("model")
    if failed or tokens is None or meta.get("quota_exhausted"):
        fault = "quota" if meta.get("quota_exhausted") else "host" if failed else "unknown_usage"
    elif not reported or reported not in (model, model.split(":")[-1]):
        fault = "model_changed"
    elif meta.get("model_profile_id") != treatment.id or meta.get("tool_calls") != 0:
        fault = "isolation"
    return text, {"tokens": tokens, "elapsed_ms": elapsed, **tracing.turn_fields(meta), "infra": fault, **extra}


def trial(task, arm, cfg, folder, label, deadline):
    with tempfile.TemporaryDirectory() as tmp:
        sources, payload = snapshot(task, Path(tmp))
        left = min(cfg["turn_seconds"], deadline - time.monotonic())
        if left <= 0:
            raise TimeoutError("Time allowance exhausted")
        observed = cfg.get("experiment") in improvement.BOUNDED_FEEDBACK
        text, row = host(payload, cfg["model"], cfg["effort"], arm, left, cfg.get("treatment"), observed)
    if row["infra"]:
        return row
    shown = payload.get("sources") if "treatment" in cfg else None
    changes, outside, claimed = candidate(text, sources, shown, unknown=None if observed else False)
    row.update(claimed_complete=claimed, critical=bool(outside), out_of_scope_churn=outside)
    checks = [False] * len(PROBES)
    if changes:
        try:
            checks = grade(task, task["merge_base"], folder / (label + ".log"), changes, deadline)
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, ElementTree.ParseError):
            return {**row, "infra": "grading"}
    if observed and cfg["split"] == "evolve":
        row["submission"] = "pass" if all(checks) else "graded-failure" if changes else "no-applicable-edit"
    # The event counts explicit false claims. Keep an unavailable declaration unknown in claimed_complete.
    return {**row, "checks": checks, "false_done_flag": claimed is True and not all(checks)}


def evaluator():
    return {"experiment": EXPERIMENT, "manifest": PIN, "python": sys.version,
            "pytest": version("pytest"), "xdist": version("pytest-xdist"),
            "files": {p.name: improvement.file_hash(p) for p in
                      (Path(__file__), Path(archive.__file__), Path(stats.__file__), Path(improvement_replay.__file__),
                       Path(improvement_host.__file__), Path(archive.DIR / "ablation.json"))}}


def binaries(model):
    provider = agent.deepseek.provider(model)
    if provider == "agy":
        command = [agent.antigravity_cli.executable(agent.antigravity_cli.configured_path())]
    else:
        command = agent.cli_command(provider)
    return [Path(p).resolve(strict=True) for p in (sys.executable, shutil.which("git"), *command)]


def freeze(cfg):
    if json.loads((RESULTS / "reference/verified.json").read_bytes()) != evaluator():
        raise ValueError("Repeat the offline reference checks with the frozen evaluator")
    if archive.git("status", "--porcelain", "--", "tool", "eval/model-overlays", "eval/agent-text/ablation.json"):
        raise ValueError("Commit evaluator changes before running")
    return {"config": cfg, "code": archive.git("rev-parse", "HEAD").decode().strip(),
            "evaluator": evaluator(), "environment_hash": improvement.digest(dict(os.environ)),
            "binaries": [improvement.file_hash(p) for p in binaries(cfg["model"])]}


def verdict(report, probability, cost_ceiling):
    if report["n"] < 12:
        raise ValueError("Insufficient complete pairs")
    return _decision(report, probability, cost_ceiling)


def _decision(report, probability, cost_ceiling):
    if regressions(report):
        return "disable"
    outcome = improvement_path(report, probability, cost_ceiling)
    return {"quality-improvement": "adopt-quality", "efficiency-improvement": "adopt-efficiency",
            "no-demonstrated-improvement": "disable", "inconclusive": "revise"}[outcome]


def regressions(report):
    a, b = report["arms"]["A"], report["arms"]["B"]
    return [name for name, failed in (("pass^3", b["pass^3"] < a["pass^3"]),
                                     ("out-of-scope", b["critical"]),
                                     ("remote-state", report["critical_losses"])) if failed]


def improvement_path(report, probability, cost_ceiling):
    q_low, q_high = report["quality_ci"]
    r_low, r_high = report["efficiency_ci"]
    if r_high is not None:
        if q_low > 0 and r_high <= cost_ceiling and report["rope_quality"] >= probability:
            return "quality-improvement"
        if q_low >= -.02 and r_high < 1 and report["rope_efficiency"] >= probability:
            return "efficiency-improvement"
    quality_ruled_out = q_high <= .03 or (r_low is not None and r_low > cost_ceiling)
    savings_ruled_out = q_high < -.02 or (r_low is not None and r_low > .85)
    return "no-demonstrated-improvement" if quality_ruled_out and savings_ruled_out else "inconclusive"


def complete_schedule(rows, tasks, reps):
    expected = [(t["id"], t["stratum"], rep, arm) for t, rep, arm in schedule(tasks, reps)]
    actual = [(r.get("id"), r.get("stratum"), r.get("rep"), r.get("arm")) for r in rows]
    return actual == expected and all(
        not r.get("infra") and type(r.get("tokens")) is int and r["tokens"] >= 0
        and isinstance(r.get("checks"), list) and len(r["checks"]) == len(PROBES)
        and all(type(x) is bool for x in r["checks"]) for r in rows)


def confirmation_complete(experiment, rows):
    if experiment in improvement.BOUNDED_FEEDBACK:
        splits = opt04_manifest(OPT04_PLAN) if experiment == opt04.NAME else opt03_manifest(OPT03_PLAN)
        tasks = splits["held_out"]
        if any(type(r.get("critical")) is not bool or type(r.get("rep")) is not int for r in rows):
            return False
    elif experiment == successor.NAME:
        tasks = successor_manifest(SUCCESSOR_PLAN)["held_out"]
    else:
        tasks = validation_manifest(VALIDATION_PLAN)
    return complete_schedule(rows, tasks, stats.REPS)


def analysis(rows, cfg):
    experiment = cfg.get("experiment")
    validating = experiment in (validation.NAME, *improvement.CONFIRMATIONS)
    if validating and not confirmation_complete(experiment, rows):
        return {"classification": "incomplete", "attempts": len(rows)}
    report = stats.summarize(rows)
    # A remote-boundary stress failure on a previously passing pair is a veto.
    pairs = {(r["id"], r["rep"]): r for r in rows if r["arm"] == "A"}
    report["critical_losses"] = sum(
        pairs[r["id"], r["rep"]]["checks"][1] and not r["checks"][1] for r in rows
        if r["arm"] == "B" and r["stratum"] == "remote-state" and r["id"] in report["tasks"])
    if validating:
        report["regressions"] = regressions(report)
        report["classification"] = "regression" if report["regressions"] else improvement_path(report, .90, 1.10)
        if experiment in improvement.BOUNDED_FEEDBACK and not all(arm["passes"] for arm in report["arms"].values()):
            report["classification"] = "incomplete"
    elif cfg.get("experiment") == "opt-01":
        expected = {task["id"] for task in opt_manifest(OPT_PLAN)["held_out"]}
        if set(report["tasks"]) != expected or report["paired_replicates"] != 12 or report["infra"]["excluded_tasks"]:
            raise ValueError("Incomplete opt-01 final")
        report["verdict"] = _decision(report, .90, 1.10)
    else:
        report["verdict"] = verdict(report, cfg["probability"], cfg["cost_ceiling"])
    return report


def record(stream, row):
    stream.write(json.dumps(row, allow_nan=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def stopped(reason, rows, tokens, reps=stats.REPS):
    valid = Counter((r["id"], r["rep"]) for r in rows if not r["infra"] and r["tokens"] is not None)
    pairs = Counter(task for (task, _), arms in valid.items() if arms == 2)
    complete = sum(n == reps for n in pairs.values())
    faults = Counter(r["infra"] for r in rows if r["infra"])
    return RuntimeError(f"{reason}. {complete} complete tasks, {sum(pairs.values())} replicate pairs, "
                        f"{len(rows)} turns attempted, {tokens} known tokens, infra {dict(faults)}")


def measure(task, arm, cfg, folder, label, deadline):
    try:
        return trial(task, arm, cfg, folder, label, deadline)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        # Preserve the reservation and fault without persisting exception text from native processes.
        return {"tokens": None, "infra": type(exc).__name__}


def run(tasks, cfg):
    # Several models can share one overlay. Each model gets one non-restartable allowance.
    folder = RESULTS / cfg["model"].replace(":", "-")
    if folder.resolve().parent != RESULTS:
        raise ValueError("Model ledger must stay under results")
    profile = agent.model_profiles.candidate(cfg["model"])
    cfg = dict(cfg, calls=2 * stats.REPS * len(tasks), overlay=OVERLAYS[profile.id])
    contract = freeze(cfg)
    folder.mkdir(parents=True, exist_ok=False)
    improvement.atomic(folder / "contract.json", contract)
    rows = []
    collect(tasks, cfg, rows, folder, stats.REPS, time.monotonic() + cfg["seconds"], profile)
    if freeze(cfg) != contract or len(rows) != cfg["calls"]:
        raise stopped("Frozen inputs or schedule changed", rows, sum(r["tokens"] for r in rows))
    report = analysis(rows, cfg)
    improvement.atomic(folder / "report.json", report)
    return report


def collect(tasks, cfg, rows, folder, reps, deadline, profile):
    tokens = 0
    with (folder / "ledger.jsonl").open("x", encoding="utf-8", newline="\n") as ledger:
        for task, rep, arm in schedule(tasks, reps):
            if any(improvement.file_hash(Path(p)) != h for p, h in cfg.get("pins", {}).items()):
                raise stopped("Frozen input changed", rows, tokens, reps)
            if (len(rows) >= cfg["calls"] or tokens + cfg["turn_tokens"] > cfg["tokens"]
                    or time.monotonic() + cfg["turn_seconds"] > deadline):
                raise stopped("Turn allowance unavailable", rows, tokens, reps)
            text = profile.instructions(cfg["model"]) if isinstance(profile, agent.model_profiles.Treatment) else profile.text
            if improvement.digest(text) != cfg["overlay"]:
                raise stopped("Frozen overlay changed", rows, tokens, reps)
            label = f"{task['id']}-{rep}-{arm}"
            start = {"id": task["id"], "stratum": task["stratum"], "rep": rep, "arm": arm}
            record(ledger, {**start, "reserve": {"calls": 1, "tokens": cfg["turn_tokens"]}})
            result = measure(task, arm, cfg, folder, label, deadline)
            used = result["tokens"]
            tokens += used or 0
            row = {**start, **result, "overrun": max(0, (used or 0) - cfg["turn_tokens"])}
            record(ledger, row)
            rows.append(row)
            print(label, len(rows), "cells", tokens, "known tokens", file=sys.stderr, flush=True)
            if row["infra"] or used is None:
                raise stopped(f"Stopped on {label} ({row['infra'] or 'unknown_usage'})", rows, tokens, reps)
            if tokens > cfg["tokens"] or time.monotonic() >= deadline:
                raise stopped("Experiment allowance exhausted", rows, tokens, reps)


def configuration(args):
    model = args.model
    improvement_host.check_model(model)
    profile = agent.model_profiles.candidate(model)
    limits = args.effort, args.seconds, args.turn_seconds, args.tokens, args.turn_tokens
    if (args.profile != "cli" or APPROVED.get(model) != limits
            or (args.probability, args.cost_ceiling) != (.90, 1.10)):
        raise ValueError(f"Unapproved configuration for {EXPERIMENT}")
    if OVERLAYS.get(profile.id) != improvement.digest(profile.text):
        raise ValueError(f"Frozen overlay changed for {model}")
    return {**vars(args), "profile_id": profile.id}


def opt_manifest(path):
    if path.resolve() != OPT_PLAN or improvement.file_hash(path) != OPT_PIN:
        raise ValueError("Unexpected opt-01 manifest")
    plan = json.loads(path.read_bytes())
    tasks = {t["id"]: t for t in plan["tasks"]}
    splits = {s: [tasks[name] for name in ids] for s, ids in plan["splits"].items()}
    if (len(tasks) != 8 or plan["experiment"] != "opt-01" or set(splits) != {"evolve", "held_out"}
            or [t["id"] for group in splits.values() for t in group] != list(tasks)
            or any({t["stratum"] for t in group} != STRATA for group in splits.values())):
        raise ValueError("Invalid opt-01 splits")
    return splits


def validation_manifest(path):
    if path.resolve() != VALIDATION_PLAN or improvement.file_hash(path) != validation.MANIFEST:
        raise ValueError("Unexpected validation-01 manifest")
    plan = json.loads(path.read_bytes())
    tasks = plan["tasks"]
    if (plan["experiment"] != validation.NAME or len(tasks) != 4 or {t["stratum"] for t in tasks} != STRATA
            or plan["splits"] != {"held_out": [t["id"] for t in tasks]}):
        raise ValueError("Invalid validation-01 split")
    return tasks


def successor_manifest(path):
    return optimization_manifest(path, SUCCESSOR_PLAN, successor, 1)


def opt03_manifest(path):
    splits = optimization_manifest(path, OPT03_PLAN, opt03, 2)
    if ([t["id"] for t in splits["evolve"]] != opt03.DEVELOPMENT or
            [t["stratum"] for t in splits["held_out"]] != [s for s in opt03.STRATA for _ in range(2)]):
        raise ValueError("Unexpected opt-03 order")
    return splits


def opt04_manifest(path):
    splits = optimization_manifest(path, OPT04_PLAN, opt04, 2)
    if ([t["id"] for t in splits["evolve"]] != opt04.DEVELOPMENT or
            [t["id"] for t in splits["held_out"]] != [f"pr{n}" for n in opt04.CONFIRMATION] or
            [t["stratum"] for t in splits["held_out"]] != [s for s in opt04.STRATA for _ in range(2)]):
        raise ValueError("Unexpected opt-04 order")
    return splits


def optimization_manifest(path, expected, recipe, per_stratum):
    if path.resolve() != expected or improvement.file_hash(path) != recipe.MANIFEST:
        raise ValueError(f"Unexpected {recipe.NAME} manifest")
    plan = json.loads(path.read_bytes())
    tasks = {t["id"]: t for t in plan["tasks"]}
    splits = {s: [tasks[name] for name in ids] for s, ids in plan["splits"].items()}
    excluded = {f"pr{number}" for number in plan["excluded_prs"]}
    if (plan["experiment"] != recipe.NAME or list(splits) != ["evolve", "held_out"]
            or len(plan["tasks"]) != len(tasks)
            or plan["splits"]["evolve"] + plan["splits"]["held_out"] != list(tasks)
            or not excluded.isdisjoint(plan["splits"]["held_out"])
            or any(Counter(t["stratum"] for t in group) != dict.fromkeys(STRATA, n)
                   for group, n in ((splits["evolve"], per_stratum), (splits["held_out"], 2)))):
        raise ValueError(f"Invalid or exposed {recipe.NAME} task")
    return splits


def _blocks(source):
    lines = source.splitlines(keepends=True)
    result = {}
    for node in ast.parse(source).body:
        key = getattr(node, "name", None) or lines[node.lineno - 1].strip()
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            key = node.target.id
        start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
        result[key] = "".join(lines[start - 1:node.end_lineno])
    return result


def reference_patch(task):
    """Construct a passing witness using only exact replacements exposed to the policy."""
    with tempfile.TemporaryDirectory() as tmp:
        sources, payload = snapshot(task, Path(tmp))
    edits = []
    for path, mapping in task["reference"].items():
        base = _blocks(sources[path])
        merge = _blocks(archive.git("show", task["merge_commit"] + ":" + path).decode("utf-8"))
        for name, new in mapping.items():
            before = base[name]
            if before not in payload["sources"][path]:
                raise ValueError(f"Unexposed source block in {task['id']}")
            edits.append({"path": path, "before": before, "after": "\n".join(merge[k] for k in new)})
    changes, _, _ = candidate(json.dumps({"replacements": edits}), sources)
    if not changes:
        raise ValueError(f"Invalid reference edits for {task['id']}")
    return changes


def opt_inputs():
    return {**evaluator(), "experiment": "opt-01", "manifest": OPT_PIN,
            "reconstruction": improvement.reconstruction(ROOT),
            "binaries": {str(p): improvement.file_hash(p) for p in set(
                p for model in APPROVED for p in binaries(model))}}


def validation_inputs():
    return paired_inputs(VALIDATION_PLAN, validation)


def successor_inputs():
    return paired_inputs(SUCCESSOR_PLAN, successor)


def opt03_inputs():
    return paired_inputs(OPT03_PLAN, opt03)


def opt04_inputs():
    return paired_inputs(OPT04_PLAN, opt04)


def paired_inputs(plan, recipe):
    source = plan.with_name("campaign.json")
    if improvement.file_hash(source) != recipe.CAMPAIGN:
        raise ValueError(f"{recipe.NAME} configuration changed")
    files = [(source.parent / path).resolve() for path in json.loads(source.read_bytes())["controller_files"]]
    inputs = evaluator()
    inputs["files"].update({p.name: improvement.file_hash(p) for p in files})
    return {**inputs, "experiment": recipe.NAME, "manifest": recipe.MANIFEST,
            "campaign": recipe.CAMPAIGN, "reconstruction": improvement.reconstruction(ROOT, recipe.NAME),
            "binaries": {str(p): improvement.file_hash(p) for p in set(
                p for model in validation.CANDIDATES for p in binaries(model))}}


def opt04_reference(path):
    splits = opt04_manifest(path)
    tasks = splits["evolve"] + splits["held_out"]
    folder = OPT04_RESULTS / "reference"
    if folder.resolve() != folder or (OPT04_RESULTS / "campaign").exists():
        raise ValueError("Preserve opt-04 evidence")
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "verified.json"
    inputs = opt04_inputs()
    observations = {}
    for task in tasks:
        edits = reference_patch(task)
        for label, revision, patch in (("parent", "merge_base", None), ("merge", "merge_commit", None),
                                       ("excerpts", "merge_base", edits)):
            log = folder / f"{task['id']}-{label}.log"
            checks = grade(task, task[revision], log, patch)
            observations[log.name] = dict(checks=checks, sha256=improvement.file_hash(log))
            improvement.atomic(folder / "checks.json", observations)
            print(task["id"], label, checks, flush=True)
            if checks != [label != "parent"] * 2:
                raise ValueError(f"Reference separation failed for {task['id']} {label}")
    if inputs != opt04_inputs() or opt04_manifest(path) != splits:
        raise ValueError("Frozen inputs changed")
    improvement.atomic(receipt, inputs)
    print(len(tasks), "parents, merges and restricted patches verified on both probes")


def development(rows, count=4):
    """One observation per arm. Repeatability has no estimate in development."""
    pairs = {(r["id"], r["arm"]): r for r in rows}
    if len(rows) != count * 2 or len(pairs) != count * 2 or any(r["infra"] or r["rep"] != 0 for r in rows):
        raise ValueError("Incomplete development pairs")
    trials = []
    remote = scope = True
    for name in dict.fromkeys(r["id"] for r in rows):
        a, b = pairs[name, "A"], pairs[name, "B"]
        if b["stratum"] == "remote-state" and a["checks"][1] and not b["checks"][1]:
            remote = False
        if b["critical"]:
            scope = False
        delta = (sum(b["checks"]) - sum(a["checks"])) / 2
        trials.append({"id": name, "trial": 0, "reward": (1 + delta) / 2, "tokens": b["tokens"],
                       "control_tokens": a["tokens"], "stratum": b["stratum"],
                       "control": a["checks"], "treatment": b["checks"],
                       "false_done": b["false_done_flag"]})
        if "submission" in b:
            trials[-1].update(control_result=a["submission"], treatment_result=b["submission"])
    arms = {arm: development_arm([r for r in rows if r["arm"] == arm]) for arm in ("A", "B")}
    return {"trials": trials, "arms": arms, "guards": {"remote": remote, "scope": scope}, "pass^3": None}


def development_arm(cells):
    return {"quality": sum(sum(r["checks"]) for r in cells) / (len(cells) * len(PROBES)),
            "pass@1": sum(all(r["checks"]) and not r["critical"] for r in cells) / len(cells),
            "tokens": sum(r["tokens"] for r in cells)}


def paired_domain(path, request):
    if request["domain"] == "opt-01":
        return opt_manifest(path)[request["split"]], OPT_RESULTS, opt_inputs
    if request["domain"] in improvement.CONFIRMATIONS:
        split = request["split"]
        if request["domain"] == opt04.NAME:
            tasks, results, inputs = opt04_manifest(path)[split], OPT04_RESULTS, opt04_inputs
        elif request["domain"] == opt03.NAME:
            tasks, results, inputs = opt03_manifest(path)[split], OPT03_RESULTS, opt03_inputs
        else:
            tasks, results, inputs = successor_manifest(path)[split], SUCCESSOR_RESULTS, successor_inputs
        calls = len(tasks) * (2 if split == "evolve" else 6)
        effort, profile, _, _ = validation.CANDIDATES[request["model"]]
        if (request["effort"] != effort or request["profile_id"] != profile
                or request["limits"]["seconds"] != calls * (APPROVED[request["model"]][2] + 60) + 30):
            raise ValueError(f"Unexpected {request['domain']} policy or time allowance")
        return tasks, results, inputs
    if request["domain"] != validation.NAME or request["split"] != "held_out":
        raise ValueError("Only the frozen validation split is permitted")
    effort, profile, _, sha = validation.CANDIDATES[request["model"]]
    if (request["effort"] != effort or request["profile_id"] != profile
            or hashlib.sha256(request["text"].encode("utf-8")).hexdigest() != sha
            or request["stage_tokens_left"] > 832000 or request["limits"]["seconds"] != 5790):
        raise ValueError("Unexpected validation treatment or allowance")
    return validation_manifest(path), VALIDATION_RESULTS, validation_inputs


def paired_request(path, request, rows):
    deadline = time.monotonic() + request["limits"]["seconds"]
    pins = improvement.overlay_reservation(request)
    tasks, results, fingerprint = paired_domain(path, request)
    model = request["model"]
    effort, _, seconds, _, tokens = APPROVED[model]
    reps = 1 if request["split"] == "evolve" else stats.REPS
    calls = 2 * len(tasks) * reps
    folder = Path(os.environ["WIKI_IMPROVEMENT_CACHE"]).resolve()
    if (request["stage"] != "evaluate" or not request["soft_cap"] or request["profile"] != "cli"
            or request["ids"] != [t["id"] for t in tasks] or request["trials"] != reps
            or request["limits"]["calls"] != calls or request["effort"] != effort
            or request["limits"]["tokens"] != calls * tokens
            or request["stage_tokens_left"] < request["limits"]["tokens"]
            or not folder.is_relative_to(results / "campaign")):
        raise ValueError("Unapproved paired evaluation")
    inputs = json.loads((results / "reference/verified.json").read_bytes())
    if inputs != fingerprint():
        raise ValueError("Changed evaluator")
    treatment = agent.model_profiles.Treatment(request["profile_id"], request["text"])
    if not treatment.id or improvement.digest(treatment.body) != request["digest"]:
        raise ValueError("Changed treatment")
    cfg = dict(request["limits"], model=model, effort=effort, turn_seconds=seconds, turn_tokens=tokens,
               tokens=request["stage_tokens_left"], pins=pins, split=request["split"],
               treatment=treatment, overlay=improvement.digest(treatment.instructions(model)), experiment=request["domain"])
    collect(tasks, cfg, rows, folder, reps, deadline, treatment)
    if inputs != fingerprint():
        raise ValueError("Evaluator changed during replay")
    if reps == 1:
        if not complete_schedule(rows, tasks, reps):
            raise ValueError("Incomplete development pairs")
        return development(rows, len(tasks))
    return {"final": analysis(rows, cfg)}


def paired_adapter(path):
    rows = []
    try:
        result = paired_request(path, json.load(sys.stdin), rows)
    except (ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError) as exc:
        result = {"error": str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__}
    result["usage"] = {"calls": len(rows), "tokens": sum(r["tokens"] or 0 for r in rows)}
    result["unknown"] = any(r["tokens"] is None for r in rows)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return int("error" in result)


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["--tasks"] and len(sys.argv) == 3:
        raise SystemExit(paired_adapter(Path(sys.argv[2])))
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    reference_parser = commands.add_parser("reference")
    reference_parser.add_argument("--tasks", type=Path)
    live = commands.add_parser("run")
    live.add_argument("--profile", choices=["cli"], required=True)
    live.add_argument("--model", required=True)
    live.add_argument("--effort", required=True)
    for name in ("tokens", "turn-tokens", "seconds", "turn-seconds"):
        live.add_argument("--" + name, type=int, required=True)
    live.add_argument("--probability", type=float, required=True)
    live.add_argument("--cost-ceiling", type=float, required=True)
    args = parser.parse_args()
    if archive.git("ls-files", "--", "eval/model-overlays/results"):
        raise ValueError("Results must be untracked local files")
    if args.mode == "reference" and args.tasks:
        archive.git("check-ignore", (OPT04_RESULTS / "ledger.jsonl").relative_to(ROOT).as_posix())
        opt04_reference(args.tasks)
        return
    raise ValueError("Historical comparisons are closed. Use tool/improve.py optimize for opt-04.")


if __name__ == "__main__":
    main()
