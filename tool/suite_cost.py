"""Deterministic Windows test assignment and opt-in pytest timing on the controller."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
import time

import pytest


SNAPSHOT = Path(__file__).resolve().parents[1] / ".github/scripts/windows-costs.json"
# Keep this independent of the weights. Rebalancing must not silently ratchet the budget up.
REFERENCE_SECONDS = 12_601


def modules():
    return {p.as_posix() for pattern in ("test_*.py", "*_test.py") for p in Path("tool").rglob(pattern)
            if p.is_file()}


def baseline():
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def distribute(files, costs, count):
    """Longest processing time first. Unknown modules share the median, never zero."""
    if not 1 <= count <= len(files):
        raise ValueError("Each Windows shard needs at least one module")
    default = median(v[0] for v in costs.values()) if costs else 1
    groups = [[] for _ in range(count)]
    totals = [0.0] * count
    for name in sorted(files, key=lambda f: (-costs.get(f, [default])[0], f)):
        i = totals.index(min(totals))
        groups[i].append(name)
        totals[i] += max(0.01, costs.get(name, [default])[0])
    return [sorted(group) for group in groups]


def pytest_addoption(parser):
    parser.addoption("--suite-report", help="Write per-test phase timings from this pytest controller")


def pytest_configure(config):
    path = config.getoption("--suite-report")
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Timings(Path(path)))


def runner_scale(files, costs):
    """Discount only broad slowdowns. A dominant module cannot explain its own regression."""
    samples = [(v["seconds"] / costs[k][0], costs[k][0]) for k, v in files.items()
               if k in costs and costs[k][0] >= 5 and v["count"] == costs[k][1]]
    if len(samples) < 5:
        return 1
    # Require two thirds of both files and baseline time, even after excluding
    # the largest contributor to the proposed slowdown.
    total = sum(weight for _, weight in samples)
    support = largest = 0
    for count, (ratio, weight) in enumerate(sorted(samples, reverse=True), 1):
        if ratio <= 1:
            break
        support += weight
        largest = max(largest, weight)
        if 3 * (count - 1) >= 2 * (len(samples) - 1) and 3 * (support - largest) >= 2 * (total - largest):
            return min(1.5, ratio)
    return 1


def comparison(files, costs):
    scale = runner_scale(files, costs)
    expected = sum(costs.get(k, [0])[0] for k in files)
    reference = expected * min(1, REFERENCE_SECONDS / max(1, sum(v[0] for v in costs.values())))
    actual = sum(v["seconds"] for v in files.values())
    growth = {k: round(v["seconds"] / scale - costs.get(k, [0])[0], 2) for k, v in files.items()}
    limit = reference + max(300, reference * 0.25)
    return {"worker_seconds": round(actual, 2), "expected": round(expected, 2), "scale": round(scale, 3),
            "normalized": round(actual / scale, 2), "limit": round(limit, 2),
            "largest_increases": sorted(growth.items(), key=lambda x: -x[1])[:10],
            "over_budget": actual / scale > limit}


class Timings:
    def __init__(self, path):
        self.start = time.monotonic()
        self.path = path
        self.tests = {}

    def pytest_runtest_logreport(self, report):
        row = self.tests.setdefault(report.nodeid, {})
        row[report.when] = round(row.get(report.when, 0) + report.duration, 5)
        if report.failed or (report.skipped and row.get("outcome") != "failed"):
            row["outcome"] = report.outcome

    def pytest_sessionfinish(self, session, exitstatus):
        files = {}
        for node, phases in sorted(self.tests.items()):
            name = node.split("::")[0].replace("\\", "/")
            row = files.setdefault(name, {"seconds": 0, "count": 0})
            row["count"] += 1
            row["seconds"] += sum(phases.get(stage, 0) for stage in ("setup", "call", "teardown"))
        for row in files.values():
            row["seconds"] = round(row["seconds"], 3)
        report = {"elapsed": round(time.monotonic() - self.start, 2), "exit": int(exitstatus),
                  "files": files, "tests": self.tests}
        hosted = os.environ.get("GITHUB_ACTIONS") == "true" and "PYTEST_SHARD" in os.environ
        if hosted:
            report["commit"] = os.environ.get("PYTEST_COMMIT")
            report["run_id"] = os.environ.get("GITHUB_RUN_ID")
            report["attempt"] = os.environ.get("GITHUB_RUN_ATTEMPT")
            report["shard"] = int(os.environ["PYTEST_SHARD"])
            report["shards"] = int(os.environ["PYTEST_SHARDS"])
            report["budget"] = comparison(files, baseline())
            if exitstatus == 0 and report["budget"]["over_budget"]:
                session.exitstatus = pytest.ExitCode.TESTS_FAILED
                report["exit"] = int(session.exitstatus)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(report, sort_keys=True) + "\n", encoding="utf-8")
        if hosted:
            terminal = session.config.pluginmanager.get_plugin("terminalreporter")
            if terminal:
                terminal.write_line(f"Windows suite cost: {report['budget']}")
                if exitstatus == 0 and report["budget"]["over_budget"]:
                    terminal.write_line("Windows test cost exceeds budget. Inspect pytest-costs.json.", red=True)


def complete_run(reports):
    """Only complete, non-overlapping measurements of a single commit may inform future assignments."""
    identities = {(r.get("commit"), r.get("run_id"), r.get("attempt")) for r in reports}
    if len(identities) != 1 or not all(next(iter(identities))):
        raise ValueError("Reports must identify one commit, run and attempt")
    first = reports[0]
    if sorted(r["shard"] for r in reports) != list(range(first["shards"])):
        raise ValueError("One complete Windows matrix is required per directory")
    files = {}
    for report in reports:
        if (report["shards"] != first["shards"]
                or report["exit"] or not report["files"] or files.keys() & report["files"].keys()):
            raise ValueError("Mixed commits, incomplete tests or duplicate modules")
        files.update(report["files"])
    return files


def snapshot(runs):
    result = {}
    for name in sorted(modules()):
        samples = [r[name] for r in runs if name in r]
        if samples:
            result[name] = [max(0.01, round(median(s["seconds"] for s in samples), 2)),
                            max(s["count"] for s in samples)]
    return result


def main():
    parser = argparse.ArgumentParser(description="Inspect downloaded Windows cost artifacts by run directory")
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--candidate", type=Path, help="Write a new file for review")
    args = parser.parse_args()
    runs = []
    run_ids = set()
    outcomes = {}
    for root in args.runs:
        reports = [json.loads(p.read_bytes()) for p in root.rglob("pytest-costs.json")]
        if not reports:
            parser.error(f"No Windows costs in {root}")
        for report in reports:
            phases = ("setup", "call", "teardown")
            totals = {p: round(sum(row.get(p, 0) for row in report["tests"].values()), 2) for p in phases}
            print("Run", report["run_id"], "attempt", report["attempt"], "shard", report["shard"], totals)
            for node, row in report["tests"].items():
                outcomes.setdefault((report["commit"], node), set()).add(row.get("outcome", "passed"))
        elapsed = [r["elapsed"] for r in reports]
        print(root, "slowest shard (s)", max(elapsed), "spread (s)", round(max(elapsed) - min(elapsed), 2),
              "worker seconds", round(sum(r["budget"]["worker_seconds"] for r in reports), 2))
        if args.candidate:
            runs.append(complete_run(reports))
            run_ids.add(reports[0]["run_id"])
    for (commit, node), states in sorted(outcomes.items()):
        if states != {"passed"}:
            print(commit, node, sorted(states))
    if args.candidate:
        if len(run_ids) < 3 or len(run_ids) != len(runs):
            parser.error("Use at least three distinct complete runs to refresh estimates")
        costs = snapshot(runs)
        print("Candidate worker seconds", round(sum(v[0] for v in costs.values())))
        with args.candidate.open("x", encoding="utf-8", newline="\n") as out:
            out.write("{\n" + ",\n".join(f"  {json.dumps(k)}: {v}" for k, v in costs.items()) + "\n}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
