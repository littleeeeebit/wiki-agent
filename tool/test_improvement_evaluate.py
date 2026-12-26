"""The supplied adapter grades frozen commands and reports actual usage."""

import json
import os
import subprocess
import sys

import pytest

import agent
import improvement_replay as replay
from improvement import git

from improvement_evaluate import evaluate
from improvement import Refused, execute


def request(tmp_path):
    return {"stage": "evaluate", "root": str(tmp_path), "split": "evolve", "ids": ["a", "b"],
            "model": "fixed-policy-v1", "trials": 2, "limits": {"seconds": 20, "calls": 20, "tokens": 1000}}


def test_offline_commands_have_explicit_zero_inference_cost(tmp_path, monkeypatch):
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path / "cache"))
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {
        "a": {"argv": [sys.executable, "-c", "raise SystemExit(0)"], "inference": False, "seconds": 5},
        "b": {"argv": [sys.executable, "-c", "raise SystemExit(1)"], "inference": False, "seconds": 5}},
        "guards": {"evolve": {"integrity": [], "required_a": ["a"], "required_b": ["b"]}}}
    result = evaluate(request(tmp_path), manifest, tmp_path)
    assert result["usage"] == {"calls": 0, "tokens": 0}
    assert [r["reward"] for r in result["trials"]] == [1, 1, 0, 0]
    assert result["guards"] == {"integrity": True, "required_a": True, "required_b": False}


def test_inference_commands_report_cost_and_get_isolated_trial_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path / "cache"))
    # The task checks the pinned model and separate repetition cache before scoring.
    code = ("import json, os, sys; r = json.load(sys.stdin); "
            "assert r['stage'] == 'task' and r['id'] in ('a', 'b') and r['trial'] in (0, 1); "
            "assert r['split'] == 'evolve' and r['model'] == 'fixed-policy-v1'; "
            "assert r['limits']['calls'] == 2 and r['limits']['tokens'] == 30; "
            "assert 0 < r['limits']['seconds'] <= 5; "
            "assert os.environ['WIKI_IMPROVEMENT_MODEL'] == 'fixed-policy-v1'; "
            "print(json.dumps({'reward': 0.8, 'usage': {'calls': 2, 'tokens': 30}}))")
    task = {"argv": [sys.executable, "-c", code], "inference": True, "seconds": 5,
            "max_usage": {"calls": 2, "tokens": 30}}
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {"a": task, "b": task},
                "guards": {"evolve": {"integrity": []}}}
    result = evaluate(request(tmp_path), manifest, tmp_path)
    assert result["usage"] == {"calls": 8, "tokens": 120}
    assert all(r["tokens"] == 30 and r["reward"] == .8 for r in result["trials"])
    assert len(list((tmp_path / "cache").glob("*/*"))) == 4
    assert json.dumps(result)


def test_inference_usage_is_not_assumed_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path / "cache"))
    task = {"argv": [sys.executable, "-c", "print('{}')"], "inference": True, "seconds": 5,
            "max_usage": {"calls": 1, "tokens": 1}}
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {"a": task, "b": task},
                "guards": {"evolve": {"integrity": []}}}
    with pytest.raises(ValueError, match="usage is unavailable"):
        evaluate(request(tmp_path), manifest, tmp_path)


@pytest.mark.parametrize("split", ["evolve", "held_out"])
@pytest.mark.parametrize("ids", [[], ["unknown-task"]])
def test_invalid_guard_checks_are_refused_before_any_task(tmp_path, monkeypatch, split, ids):
    import improvement_evaluate

    def unexpected_execution(*args):
        pytest.fail("An invalid mandatory guard must be refused before spending any budget")

    monkeypatch.setattr(improvement_evaluate, "execute", unexpected_execution)
    data = {**request(tmp_path), "split": split}
    task = {"argv": [sys.executable, "-c", "raise SystemExit(0)"], "inference": False, "seconds": 5}
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {"a": task, "b": task},
                "guards": {split: {"integrity": [], "safety": ids}}}
    with pytest.raises(ValueError, match="require real task checks|belong to the evaluated split"):
        evaluate(data, manifest, tmp_path)


def test_command_timeout_and_output_limit_are_enforced(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        execute([sys.executable, "-c", "import time; time.sleep(10)"], tmp_path, None, .05, dict(os.environ))
    with pytest.raises(Refused, match="output exceeded"):
        execute([sys.executable, "-c", "import sys; sys.stdout.write('x' * 2000001)"],
                tmp_path, None, 5, dict(os.environ))


@pytest.mark.parametrize("cap", [None, {}, {"calls": True, "tokens": 1}, {"calls": 0, "tokens": 1}])
def test_inference_requires_enforced_caps_before_launch(tmp_path, monkeypatch, cap):
    import improvement_evaluate

    monkeypatch.setattr(improvement_evaluate, "execute", lambda *args: pytest.fail("Must not launch"))
    task = {"argv": [sys.executable, "-c", "print('{}')"], "inference": True, "seconds": 5, "max_usage": cap}
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {"a": task},
                "guards": {"evolve": {"integrity": []}}}
    with pytest.raises(ValueError, match="usage ceiling"):
        evaluate({**request(tmp_path), "ids": ["a"]}, manifest, tmp_path)


@pytest.mark.parametrize("key", ["calls", "tokens"])
def test_trial_cannot_start_without_its_whole_usage_allowance(tmp_path, monkeypatch, key):
    import improvement_evaluate

    monkeypatch.setattr(improvement_evaluate, "execute", lambda *args: pytest.fail("Must not launch"))
    task = {"argv": [sys.executable, "-c", "print('{}')"], "inference": True, "seconds": 5,
            "max_usage": {"calls": 2, "tokens": 2}}
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {"a": task},
                "guards": {"evolve": {"integrity": []}}}
    data = request(tmp_path)
    data["limits"][key] = 1
    result = evaluate({**data, "ids": ["a"]}, manifest, tmp_path)
    assert "cannot cover" in result["error"]
    assert result["usage"] == {"calls": 0, "tokens": 0}
    assert not (tmp_path / "cache").exists()


@pytest.mark.parametrize("actual", [1, 2])
def test_exact_budget_or_violation_never_starts_another_trial(tmp_path, monkeypatch, actual):
    import improvement_evaluate

    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path / "cache"))
    launches = []

    def counted(*args):
        launches.append(json.loads(args[2]))
        return 0, json.dumps({"reward": 1, "usage": {"calls": actual, "tokens": actual}}).encode("utf-8"), ""

    monkeypatch.setattr(improvement_evaluate, "execute", counted)
    task = {"argv": [sys.executable, "-c", "print('{}')"], "inference": True, "seconds": 5,
            "max_usage": {"calls": 1, "tokens": 1}}
    manifest = {"schema": "wiki-improvement-tasks/1", "tasks": {"a": task},
                "guards": {"evolve": {"integrity": []}}}
    data = {**request(tmp_path), "ids": ["a"], "limits": {"seconds": 20, "calls": 1, "tokens": 1}}
    result = evaluate(data, manifest, tmp_path)
    assert len(launches) == 1
    assert result["usage"] == {"calls": actual, "tokens": actual}
    assert ("cannot cover" if actual == 1 else "violated") in result["error"]
    assert len(list((tmp_path / "cache").glob("*/*"))) == 1


def test_replay_grades_in_fresh_checkouts_and_charges_each_turn(tmp_path, monkeypatch):
    # Synthetic history also runs on shallow clones without the two historical PR objects.
    repo = tmp_path / "origin"
    (repo / "tool").mkdir(parents=True)
    for name in ("pytest.ini", "conftest.py", "verification.toml"):
        (repo / name).touch()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "fixture@example.test")
    git(repo, "config", "user.name", "fixture")
    source = repo / "tool/calc.py"
    source.write_text("def double(n): return n\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    source.write_text("def double(n): return n * 2\n", encoding="utf-8")
    (repo / "tool/test_calc.py").write_text(
        "from calc import double\nimport pytest\n@pytest.fixture\ndef sample(): return double(2)\n"
        "def test_double(sample): assert sample == 4\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "merge")
    task = {"merge_base": base, "merge_commit": git(repo, "rev-parse", "HEAD"), "source": "tool/calc.py",
            "focus": "double", "request": "Double n", "hidden": [{"path": "tool/test_calc.py", "tests": ["test_double"]}],
            "stress": ["def test_negative(): assert double(-3) == -6"]}
    monkeypatch.setattr(replay.ablation, "ROOT", repo)
    monkeypatch.setattr(replay.ablation, "PLAN", {"baseline": base, "contracts": [], "tasks": [
        {**task, "id": "pr198"}, {**task, "id": "pr166", "request": "sealed"}]})
    monkeypatch.setattr(replay, "RESULTS", tmp_path / "results")
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path / "cache"))
    folders = []
    workspace = replay.ablation.workspace

    def isolated(task, condition, root, env):
        workspace(task, condition, root, env)
        assert not git(root, "remote") and git(root, "rev-list", "--count", "HEAD") == "1"
        assert not (root / "tool/test_calc.py").exists()
        folders.append(root)

    def solution(after):
        return json.dumps({"replacements": [{"before": "return n", "after": after}]})

    replies = [solution("return 4"), solution("return n\nunknown_name"),
               solution("return n\nfrom missing_example import value"), solution("raise ValueError()"),
               "plain text", "```\n{}\n```", solution("return n * 2")]
    n = len(replies)

    class Policy:
        def __init__(self, folder, **options):
            assert options["isolated"] and options["model"] == "codex:policy" and not options["tools"]
            assert folder != repo and not list(folder.iterdir())

        def say(self, text, halt):
            assert "test_negative" not in text and "sealed" not in text and "test_calc" not in text
            data = json.loads(text)
            assert data["guidance"] == {"guide.md": "check signs"} and "n * 2" not in data["source"]
            yield agent.Event("done", replies[len(folders) - 1], {"tokens": {"in": 12, "out": 3}})

        def close(self):
            pass

    monkeypatch.setattr(agent, "ChatSession", Policy)
    monkeypatch.setattr(replay.ablation, "workspace", isolated)
    req = {**request(tmp_path), "profile": "cli", "soft_cap": True, "model": "codex:policy", "ids": ["pr198"],
           "scope": "hub", "repo_key": "abc", "files": {"guide.md": "check signs"},
           "trials": n, "limits": {"seconds": 150, "calls": n, "tokens": 15 * n - 1}}
    manifest = replay.benchmark()
    with pytest.raises(ValueError, match="split"):
        replay.evaluate({**req, "ids": ["pr166"]}, manifest)
    result = replay.evaluate(req, manifest)
    assert result["usage"] == {"calls": n, "tokens": 15 * n}, result
    rows = result["trials"]
    assert [(r["reward"], r["tokens"]) for r in rows] == [(0, 15)] * (n - 1) + [(1, 15)]
    assert rows[0]["checks"] == [True, False] and rows[-1]["checks"] == [True, True]
    assert len(set(folders)) == n and all(not root.exists() for root in folders)
    assert next(replay.RESULTS.rglob("report.json")).is_file()
    assert not git(repo, "status", "--porcelain")


def test_replay_grader_failure_keeps_usage_and_stops(tmp_path, monkeypatch):
    def workspace(task, condition, root, env):
        source = root / task["source"]
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("n = 1", encoding="utf-8")

    def unavailable(*args, **kwargs):
        raise RuntimeError("missing report")

    usage = {"calls": 1, "tokens": 15}
    reply = {"usage": usage, "replacements": [{"before": "1", "after": "2"}]}
    monkeypatch.setattr(replay.ablation, "workspace", workspace)
    monkeypatch.setattr(replay.ablation, "probe", unavailable)
    monkeypatch.setattr(replay.improvement_host, "native", lambda *args: reply)
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path))
    monkeypatch.setattr(replay, "RESULTS", tmp_path)
    req = {**request(tmp_path), "ids": ["pr198"], "profile": "cli", "soft_cap": True, "scope": "hub",
           "repo_key": "abc", "files": {}}
    result = replay.evaluate(req, replay.benchmark())
    assert "missing report" in result["error"] and result["usage"] == usage and not result["trials"]


def test_replay_stops_before_another_turn_when_allowance_crossed(tmp_path, monkeypatch):
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(tmp_path))
    monkeypatch.setattr(replay, "RESULTS", tmp_path)
    calls = []

    def trial(*args):
        calls.append(args)
        return {"reward": 1, "checks": [True, True], "usage": {"calls": 1, "tokens": 1001}}

    monkeypatch.setattr(replay, "trial", trial)
    req = {**request(tmp_path), "ids": ["pr198"], "profile": "cli", "soft_cap": True, "scope": "hub", "repo_key": "abc"}
    result = replay.evaluate(req, replay.benchmark())
    assert len(calls) == 1 and result["usage"]["tokens"] == 1001 and "error" in result
