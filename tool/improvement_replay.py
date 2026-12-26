"""Frozen historical PR replay for the CLI profile. Only --build runs reference checks."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import improvement
import improvement_host
from eval import agent_text_ablation as ablation

RESULTS = ablation.ROOT / "eval/improvement/results"
SYSTEM = """Implement the request using the supplied harness guidance. Only the named source
file may change. Return just JSON with a replacements array of objects with before and after
strings. Each before must match exactly once in the source, including indentation.
Use the smallest complete replacements. Tests run separately."""


def benchmark() -> dict:
    tasks = {task["id"]: task for task in ablation.PLAN["tasks"]}
    return {"schema": "wiki-improvement-tasks/1", "tasks": tasks,
            "splits": {"evolve": ["pr198"], "held_out": ["pr166"]},
            "guards": {split: {"integrity": []} for split in ("evolve", "held_out")}}


def build() -> Path:
    manifest = benchmark()
    RESULTS.mkdir(parents=True, exist_ok=True)
    for name, task in manifest["tasks"].items():
        for revision in ("merge_base", "merge_commit"):
            log = RESULTS / f"{name}-{revision}.log"
            checks = ablation.probe(task, task[revision], log)
            if not checks or any(ok != (revision == "merge_commit") for ok in checks):
                raise ValueError(f"Expected failing base and passing merge for every check, see {log}")
    path = RESULTS / "tasks.json"
    improvement.atomic(path, manifest)
    return path


def edited(source: str, replacements: list) -> bytes | None:
    if not isinstance(replacements, list):
        return None
    text = source
    for change in replacements:
        if not isinstance(change, dict):
            return None
        before, after = change.get("before"), change.get("after")
        if not isinstance(before, str) or not isinstance(after, str) or text.count(before) != 1:
            return None
        text = text.replace(before, after, 1)
    return text.encode("utf-8") if text != source else None


def trial(request: dict, task: dict, log: Path, deadline: float) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "repo"
        ablation.workspace(task, "C", root, ablation.isolated(Path(tmp) / "home"))
        source = (root / task["source"]).read_text(encoding="utf-8")
        payload = {"request": task["request"], "path": task["source"], "focus": task["focus"],
                   "source": source, "guidance": request["files"]}
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            return {"error": "Replay time exhausted", "usage": {"calls": 0, "tokens": 0}}
        result = improvement_host.native(SYSTEM, payload, request["model"], "", seconds)
    if "error" in result:
        return result
    candidate = edited(source, result.get("replacements"))
    checks = []
    if candidate:
        try:
            compile(candidate, task["source"], "exec")
        except (SyntaxError, ValueError):
            return {"usage": result["usage"], "reward": 0.0, "checks": []}
        try:
            checks = ablation.probe(task, task["merge_base"], log, candidate, timeout=deadline - time.monotonic())
        except ablation.CandidateError:
            pass
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"usage": result["usage"], "error": f"Replay grading failed: {exc}"}
    return {"usage": result["usage"], "reward": float(bool(checks) and all(checks)), "checks": checks}


def evaluate(request: dict, manifest: dict) -> dict:
    if manifest != benchmark() or request["ids"] != manifest["splits"][request["split"]]:
        raise ValueError("Replay inputs or frozen split changed")
    if request.get("profile") != "cli" or request["stage"] != "evaluate" or not request.get("soft_cap"):
        raise ValueError("Replay requires a CLI evaluation with a soft cap")
    limits = request["limits"]
    deadline = time.monotonic() + limits["seconds"]
    usage = {"calls": 0, "tokens": 0}
    rows = []
    report = {"trials": rows, "usage": usage, "guards": {"integrity": True}}
    owner = improvement.digest([request["scope"], request["repo_key"], os.environ["WIKI_IMPROVEMENT_CACHE"]])
    folder = RESULTS / owner
    folder.mkdir(parents=True, exist_ok=True)
    for name in request["ids"]:
        for n in range(request["trials"]):
            if any(usage[k] >= limits[k] for k in usage) or time.monotonic() >= deadline:
                return {**report, "error": "Replay allowance exhausted before the next turn"}
            result = trial(request, manifest["tasks"][name], folder / f"{name}-{n}.log", deadline)
            cost = result["usage"]
            usage["calls"] += cost["calls"]
            if cost["tokens"] is None:
                usage["tokens"] = None
                return {**report, "error": "Unknown CLI usage"}
            usage["tokens"] += cost["tokens"]
            if "error" in result:
                return {**report, "error": result["error"]}
            rows.append({"id": name, "trial": n, "reward": result["reward"], "tokens": cost["tokens"],
                         "checks": result["checks"]})
            improvement.atomic(folder / "report.json", report)
    return report


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", action="store_true")
    mode.add_argument("--tasks", type=Path)
    args = parser.parse_args()
    if args.build:
        print(build())
        return 0
    result = evaluate(json.load(sys.stdin), json.loads(args.tasks.read_text(encoding="utf-8")))
    print(json.dumps(result, allow_nan=False))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
