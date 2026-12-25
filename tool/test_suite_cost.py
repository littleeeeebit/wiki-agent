"""Regression tests for scheduling, duration reporting and the reviewed budget."""

import json
from types import SimpleNamespace

import pytest

from tool import suite_cost as cost


def test_plan_is_stable_balanced_and_includes_new_modules():
    weights = {"a": [90, 5], "b": [60, 1], "c": [30, 2], "obsolete": [1, 1]}
    assert cost.distribute(["a", "b", "c"], weights, 2) == [["a"], ["b", "c"]]
    files = ["a", "c", "new", "b"]
    groups = cost.distribute(files, weights, 2)
    assert groups == cost.distribute(list(reversed(files)), weights, 2)
    assert sorted(sum(groups, [])) == sorted(files)
    assert cost.distribute(files, {}, 2) == [["a", "c"], ["b", "new"]]
    for invalid in (0, 5):
        with pytest.raises(ValueError):
            cost.distribute(files, weights, invalid)


def test_discovery_keeps_both_pytest_patterns_in_nested_packages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    expected = {"tool/test_first.py", "tool/nested/second_test.py"}
    for name in expected | {"tool/nested/helper.py", "other/test_other.py"}:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert cost.modules() == expected


def test_windows_snapshot_distributes_the_current_suite_once(monkeypatch):
    monkeypatch.chdir(cost.SNAPSHOT.parents[2])
    files, weights = cost.modules(), cost.baseline()
    groups = cost.distribute(files, weights, 4)
    assert sorted(sum(groups, [])) == sorted(files)
    totals = [sum(weights.get(k, [0])[0] for k in group) for group in groups]
    assert min(totals) > 0 and max(totals) <= 1.15 * min(totals)


def test_cost_growth_accounts_for_runner_speed_and_new_files():
    weights = {str(i): [100, 2] for i in range(8)}
    files = {k: {"seconds": 140, "count": 2} for k in weights}
    result = cost.comparison(files, weights)
    assert not result["over_budget"] and result["scale"] == 1.4 and result["normalized"] == 800
    slow = {k: {"seconds": 210, "count": 2} for k in weights}
    capped = cost.comparison(slow, weights)
    assert capped["scale"] == 1.5 and capped["over_budget"]
    files["extra"] = {"seconds": 560, "count": 1}
    result = cost.comparison(files, weights)
    assert result["over_budget"] and result["largest_increases"][0] == ("extra", 400)


def test_small_files_and_one_dominant_regression_cannot_set_the_runner_speed():
    weights = {"loop": [1900, 1], **{f"small{i}": [15, 1] for i in range(16)},
               **{f"medium{i}": [100, 1] for i in range(10)}}
    files = {k: {"seconds": seconds * (0.7 if k.startswith("small") else 0.99), "count": 1}
             for k, (seconds, _) in weights.items()}
    faster = cost.comparison(files, weights)
    assert not faster["over_budget"] and faster["scale"] == 1
    for k, (seconds, _) in weights.items():
        files[k]["seconds"] = seconds * (1.5 if k.startswith("small") else 1)
    files["loop"]["seconds"] += 1600
    slower = cost.comparison(files, weights)
    assert slower["over_budget"] and slower["largest_increases"][0] == ("loop", 1600)


def test_rebalancing_cannot_raise_the_long_term_budget():
    costs = {str(i): [2000, 1] for i in range(10)}
    measured = {k: {"seconds": 2000, "count": 1} for k in costs}
    result = cost.comparison(measured, costs)
    assert result["over_budget"] and result["limit"] == cost.REFERENCE_SECONDS * 1.25


def test_refresh_rejects_incomplete_or_mixed_runs_and_uses_median(monkeypatch):
    left = dict(commit="same", run_id="123", attempt="1", shard=0, shards=2, exit=0,
                files={"a": {"seconds": 2, "count": 5}})
    right = dict(left, shard=1, files={"b": {"seconds": 3, "count": 4}})
    for invalid in ([left], [left, left], [left, dict(right, commit="other")],
                    [left, dict(right, attempt="2")], [left, dict(right, run_id="456")],
                    [left, dict(right, exit=1)], [left, dict(right, files=left["files"])]):
        with pytest.raises(ValueError):
            cost.complete_run(invalid)
    files = cost.complete_run([left, right])
    monkeypatch.setattr(cost, "modules", lambda: {"a", "new"})
    assert cost.snapshot([files, files, {"a": {"seconds": 100, "count": 6}}]) == {"a": [2, 6]}


@pytest.mark.parametrize("status, seconds, expected", [(0, 5, 0), (0, 400, 1), (1, 5, 1), (2, 400, 2)])
def test_reports_count_cases_once_and_keep_prior_failures(tmp_path, monkeypatch, status, seconds, expected):
    monkeypatch.setattr(cost, "baseline", lambda: {})
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("PYTEST_SHARD", "0")
    monkeypatch.setenv("PYTEST_SHARDS", "4")
    path = tmp_path / "nested" / "report.json"
    timings = cost.Timings(path)
    session = SimpleNamespace(config=SimpleNamespace(pluginmanager=SimpleNamespace(get_plugin=lambda _: None)),
                              exitstatus=status)
    node = "tool/test_new.py::test_example"
    for stage, duration in [("setup", 2), ("call", seconds), ("teardown", 1)]:
        failed = status == 1 and stage == "call"
        timings.pytest_runtest_logreport(SimpleNamespace(nodeid=node, when=stage, duration=duration, failed=failed,
                                                        skipped=False, outcome="failed" if failed else "passed"))
    timings.pytest_sessionfinish(session, status)
    result = json.loads(path.read_bytes())
    assert result["files"] == {"tool/test_new.py": {"count": 1, "seconds": seconds + 3}}
    assert result["tests"][node]["call"] == seconds
    if status == 1:
        assert result["tests"][node]["outcome"] == "failed"
    assert result["budget"]["over_budget"] == (seconds == 400)
    assert result["exit"] == session.exitstatus == expected


def test_candidate_requires_distinct_runs_and_keeps_commit_outcomes_separate(tmp_path, monkeypatch, capsys):
    roots = []
    for i in range(3):
        root = tmp_path / str(i)
        root.mkdir()
        roots.append(str(root))
        report = dict(commit=str(i), run_id=str(i), attempt="1", shard=0, shards=1, exit=0,
                      files={"a": {"seconds": i + 1, "count": 1}}, elapsed=1, budget={"worker_seconds": i + 1},
                      tests={"a::test": {"outcome": "skipped" if i == 0 else "passed"}})
        (root / "pytest-costs.json").write_text(json.dumps(report), encoding="utf-8")
    target = tmp_path / "candidate.json"
    monkeypatch.setattr(cost, "modules", lambda: {"a"})
    argv = ["suite_cost", "--candidate", str(target)]
    monkeypatch.setattr(cost.sys, "argv", argv + roots[:1] * 3)
    with pytest.raises(SystemExit):
        cost.main()
    assert not target.exists()
    monkeypatch.setattr(cost.sys, "argv", argv + roots)
    cost.main()
    assert json.loads(target.read_bytes()) == {"a": [2, 1]}
    assert "0 a::test ['skipped']" in capsys.readouterr().out
