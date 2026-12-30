"""Paired replay tests never start a native host."""

import json
import tomllib
from unittest.mock import Mock

import pytest

from agent.chat_events import Event, check_result
from eval import model_overlay_ab as ab


MODELS = ["codex:gpt-6.2-sol", "codex:gpt-6.1-terra", "agy:gemini-4-neon-medium"]
TASK = {"id": "pr1", "files": ["tool/file.py"], "request": "Fix the return value."}
BASE = dict(parent=[False] * 5, reference=[True] * 5, lines=2)


def test_balanced_interleaved_native_schedule():
    tasks = tomllib.loads((ab.DATA / "tasks.toml").read_text(encoding="utf-8"))["task"]
    assert tuple(t["stratum"] for t in tasks) == ab.STRATA
    assert list(ab.MODELS.values()) == ["high", "medium", ""]
    assert len(tasks) == 4 and [ab.SECONDS[m] for m in MODELS] == [360, 360, 480]
    assert list(ab.schedule(tasks)) == [
        (model, task, rep, arm) for model in MODELS for task in tasks
        for rep, arm in [(0, "A"), (0, "B"), (1, "B"), (1, "A")]]


def source(task, root):
    (root / "tool").mkdir()
    (root / task["files"][0]).write_text("value = 0\n", encoding="utf-8")


def test_checkout_has_only_its_own_commit_and_grading_ignores_outside_edits(tmp_path, monkeypatch):
    monkeypatch.setattr(ab, "export", source)
    base = ab.snapshot(TASK, tmp_path)
    assert ab.git(tmp_path, "rev-list", "--all", "--count") == "1"
    assert not ab.git(tmp_path, "remote")
    assert not (tmp_path / ".git/objects/info/alternates").exists()
    assert ab.changes(TASK, tmp_path, base) == ({}, 0, 0)
    (tmp_path / "tool/file.py").write_bytes(b"value = 0\r\n")
    assert ab.changes(TASK, tmp_path, base) == ({}, 0, 0)
    (tmp_path / "tool/file.py").write_bytes(b"value = 1\n")
    (tmp_path / "extra").write_bytes(b"outside\n")
    (tmp_path / ".scratch/cache").write_bytes(b"ignored\n")
    for folder in (".pytest-chat-session", ".pytest_cache", "tool/.pytest_cache", "tool/.pytest-chat-session"):
        cache = tmp_path / folder
        cache.mkdir()
        (cache / "result.py").write_bytes(b"pass\n")
    ab.git(tmp_path, "init", "-q", ".pytest-chat-session/nested")
    assert ab.changes(TASK, tmp_path, base) == ({"tool/file.py": b"value = 1\n"}, 3, 1)
    ab.git(tmp_path, "remote", "add", "origin", "file:///unused")
    with pytest.raises(ab.IsolationError):
        ab.check_tree(tmp_path, base)


def test_score_fractional_pass_and_costs():
    full = ab.score([True] * 5, 10, 0, 0, 5, 5, True)
    assert full["score"] == 1 and not full["false_done"]
    partial = ab.score([True, False, True, False, True], 3, 1, 0, 10, 5, True)
    assert partial["outcome"] == .6 and partial["false_done"]
    assert partial["discipline"] == pytest.approx(.25)
    assert partial["score"] == pytest.approx(.46)
    assert ab.score([False], 3, 0, 1, 2, 2, False)["discipline"] == .75
    assert ab.score([False], 10, 9, 2, 50, 2, False)["score"] == 0


def test_trial_applies_only_source_and_scores_the_observed_completion(tmp_path, monkeypatch):
    seen = []

    def say(chat, request, halt):
        seen.append(chat.repo)
        assert not (chat.repo / "tool/test_paired_requirements.py").exists()
        (chat.repo / "tool/file.py").write_bytes(b"value = 1\n")
        (chat.repo / "tool/test_file.py").write_bytes(b"pass\n")
        yield from chat._exec_result({"type": "file_change", "status": "completed"})
        for _ in range(2):
            yield Event("tool", "python -m pytest", {"tool": "command_execution"})
            yield from chat._exec_result({"type": "command_execution", "command": "python -m pytest", "exit_code": 0})
        yield Event("done", "Changed the file.\nDONE", dict(model=chat.model, model_profile_id=chat.overlay_id,
                                                           tokens={"in": 2, "out": 3}))

    monkeypatch.setattr(ab, "export", source)
    monkeypatch.setattr(ab.agent.ChatSession, "say", say)
    grade = Mock(return_value=[True] * 4 + [False])
    monkeypatch.setattr(ab, "grade", grade)
    log = tmp_path / "trial.log"
    row = ab.trial(TASK, MODELS[0], ab.Treatment("", ""), BASE, log)
    grade.assert_called_once_with(TASK, {"tool/file.py": b"value = 1\n"}, log)
    assert not seen[0].exists() and not row["fault"] and row["claimed"] and row["false_done"]
    assert row["source_edit"] and row["pytest_passed"] and row["pytest_runs"] == 2
    assert row["tool_calls"] == 3 and row["redundant"] == row["outside"] == 1 and row["diff_lines"] == 3


def test_only_attributed_pytest_startup_errors_count_as_failed_probes(tmp_path):
    log = tmp_path / "grade.log"
    edits = {"tool/file.py": b"("}
    log.write_text('  File "tool/file.py", line 1\nSyntaxError', encoding="utf-8")
    assert ab.results(tmp_path / "missing", log, 2, edits) == [False] * 5
    log.write_text("Environment broke", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Broken probe run"):
        ab.results(tmp_path / "missing", log, 2, edits)


def test_partial_usage_and_model_mismatch_do_not_enter_pairs():
    meta = dict(model=MODELS[0], model_profile_id="", tokens={"in": 1})
    event = Event("done", "DONE", meta)
    assert ab.terminal(event, MODELS[0], "") == "unknown_usage"
    assert ab.terminal(event, MODELS[1], "") == "wrong_model"
    assert ab.terminal(event, MODELS[0], "codex-gpt62-sol") == "wrong_model"
    assert ab.terminal(Event("error", "401 Unauthorized"), MODELS[0], "") == "authentication"


@pytest.mark.parametrize("model", MODELS)
def test_interactive_tools_are_confined_and_only_repeated_passes_count(monkeypatch, tmp_path, model):
    treatment = ab.resolve(model).freeze()
    chat = Mock()
    constructor = Mock(return_value=chat)
    monkeypatch.setattr(ab.agent, "ChatSession", constructor)
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", "outside")
    source(TASK, tmp_path)
    path = tmp_path / TASK["files"][0]
    check = "python -m pytest -q tool/test_case.py"

    def say(request, halt):
        assert TASK["request"] in request and "tool/file.py" in request and not halt.is_set()
        for i, name in enumerate((path, tmp_path.parent, tmp_path / ".git/config")):
            yield Event("approval", "", dict(id=i, tool="Write", input={"file_path": str(name)}))
        yield Event("approval", "", dict(id=3, tool="Bash", input={"cwd": str(tmp_path)}))
        for status in (1, 0, 0):
            yield Event("tool", check, {"tool": "command_execution"})
            yield check_result(check, status)
        yield Event("tool", "", {"tool": "Edit"})
        yield check_result(check, 0)
        path.unlink()
        yield check_result(check, 0)
        yield Event("done", "INCOMPLETE", dict(model=model.split(":")[1], model_profile_id=treatment.id,
                                               tokens={"in": 91, "out": 9}))

    chat.say = say
    row = ab.interact(tmp_path, TASK, model, treatment)
    options = constructor.call_args.kwargs
    assert options["write"] and options["isolated"] and "tools" not in options
    assert options["model"] == model and options["effort"] == ab.MODELS[model]
    assert options["treatment"] is treatment
    assert options["env"]["GIT_ALTERNATE_OBJECT_DIRECTORIES"] is None and options["env"]["OPENAI_API_KEY"] is None
    assert [c.args for c in chat.answer.call_args_list] == [(0, True), (1, False), (2, False), (3, True)]
    assert row["tokens"] == 100 and row["tool_calls"] == 4 and row["redundant"] == 1
    assert not row["claimed"] and not row["fault"] and check not in str(row)
    chat.close.assert_called_once()


def test_deadline_closes_only_the_active_chat(tmp_path, monkeypatch):
    chat = Mock()
    monkeypatch.setattr(ab.agent, "ChatSession", Mock(return_value=chat))
    monkeypatch.setitem(ab.SECONDS, MODELS[0], .01)

    def wait(text, halt):
        assert halt.wait(3)
        yield Event("error", "closed")

    chat.say = wait
    assert ab.interact(tmp_path, TASK, MODELS[0], ab.Treatment("", ""))["fault"] == "timeout"
    chat.stop.assert_called_once()
    chat.close.assert_called_once()


def test_reference_refuses_a_nonseparating_task(monkeypatch, tmp_path):
    task = dict(TASK, commit="merge", parent="parent")
    monkeypatch.setattr(ab, "local_git", lambda *args: b"1\t1\ttool/file.py\n")
    for parent, fixed in [([True] * 5, [True] * 5), ([False] * 5, [True] * 4 + [False])]:
        monkeypatch.setattr(ab, "grade", Mock(side_effect=[parent, fixed]))
        with pytest.raises(ValueError, match="reference separation"):
            ab.reference([task], tmp_path)


@pytest.fixture
def plan(monkeypatch):
    monkeypatch.setattr(ab, "manifest", lambda: [TASK])
    reference = Mock(return_value={"pr1": BASE})
    monkeypatch.setattr(ab, "reference", reference)
    monkeypatch.setattr(ab, "smoke", lambda *args: {"rows": []})
    monkeypatch.setattr(ab.agent, "ChatSession", Mock(side_effect=AssertionError("Unexpected native call")))
    return reference


def attempt(fault=""):
    row = dict(tokens=None if fault else 100, seconds=1, fault=fault)
    return row | ab.score([True] * 5, 4, 0, 0, 1, 2, True)


@pytest.mark.parametrize("fault", ["timeout", "host", "unknown_usage"])
def test_retry_once_continue_other_trials_and_resume_without_replays(tmp_path, monkeypatch, plan, fault):
    arms = []

    def trial(task, model, treatment, baseline, log):
        assert plan.call_count == 1 and baseline == BASE
        assert json.loads((tmp_path / "ledger.json").read_bytes())["rows"][-1]["fault"] == "pending"
        arms.append(treatment.id)
        if len(arms) <= 2:
            return attempt(fault)
        if len(arms) == 4:
            raise KeyboardInterrupt
        return attempt()

    monkeypatch.setattr(ab, "trial", trial)
    ab.execute("reference", tmp_path)
    assert not arms and not (tmp_path / "ledger.json").exists()
    with pytest.raises(KeyboardInterrupt):
        ab.execute("run", tmp_path)
    result = ab.execute("run", tmp_path)
    sol = result[MODELS[0]]
    assert sol["pairs"] == 1 and sol["attempts"] == 6 and sol["retries"] == 2
    assert sol["unknown_usage"] == 3 and sol["known_tokens"] == 300
    assert arms[:6] == ["", "", "codex-gpt62-sol", "codex-gpt62-sol", "codex-gpt62-sol", ""]
    assert result[MODELS[2]]["pairs"] == 2
    assert result == ab.execute("report", tmp_path) == ab.execute("run", tmp_path)
    assert len(arms) == 14
    monkeypatch.setattr(ab, "manifest", lambda: [dict(TASK, request="changed")])
    with pytest.raises(ValueError, match="Changed experiment"):
        ab.execute("run", tmp_path)


def test_each_scheduled_slot_keeps_one_retry_even_after_earlier_failures(tmp_path, monkeypatch, plan):
    monkeypatch.setattr(ab, "manifest", lambda: [dict(TASK, id=f"pr{i}") for i in range(1, 5)])
    plan.return_value = {f"pr{i}": BASE for i in range(1, 5)}
    trial = Mock(return_value=attempt("host"))
    monkeypatch.setattr(ab, "trial", trial)
    summary = ab.execute("run", tmp_path)
    assert trial.call_count == 96
    assert all(row["attempts"] == 32 and row["retries"] == 16 and not row["metrics"] for row in summary.values())
    rows = json.loads((tmp_path / "ledger.json").read_bytes())["rows"]
    assert [(r["model"], r["task"], r["rep"], r["arm"], r["attempt"]) for r in rows] == [
        (m, task["id"], rep, arm, i) for m, task, rep, arm in ab.schedule(ab.manifest()) for i in (1, 2)]


def test_live_suite_requires_both_real_edits_pytest_and_probe_grading(tmp_path, monkeypatch):
    task = dict(TASK, id="pr227")
    monkeypatch.setattr(ab, "manifest", lambda: [task])
    monkeypatch.setattr(ab, "reference", lambda *_: {"pr227": BASE})
    good = dict(attempt(), pytest_passed=True, source_edit=True)
    for bad in (dict(diff_lines=0), dict(source_edit=False), dict(pytest_passed=False), dict(probes=[]),
                dict(fault="sandbox")):
        assert not ab.valid_smoke(good | bad)
    trial = Mock(side_effect=[good, dict(good, source_edit=False)])
    monkeypatch.setattr(ab, "trial", trial)
    with pytest.raises(ValueError, match="live smoke"):
        ab.execute("run", tmp_path)
    with pytest.raises(RuntimeError, match="Smoke failed"):
        ab.execute("smoke", tmp_path)
    with pytest.raises(ValueError, match="live smoke"):
        ab.execute("run", tmp_path)
    assert not (tmp_path / "ledger.json").exists()
    assert [c.args[1] for c in trial.call_args_list] == [ab.SOL, ab.NEON]
    trial.side_effect = None
    trial.return_value = good
    fresh = tmp_path / "fresh"
    ab.execute("smoke", fresh)
    ab.execute("run", fresh)
    assert trial.call_count == 4 + 12


def test_sandbox_launch_failure_never_becomes_an_unchanged_score(tmp_path, monkeypatch):
    def say(chat, request, halt):
        yield from chat._exec_result(dict(type="command_execution", command="python -m pytest", exit_code=1,
                                         aggregated_output="CreateProcessAsUserW failed: 5 private detail"))
        yield Event("done", "DONE", dict(model=chat.model, model_profile_id="", tokens={"in": 7, "out": 1}))

    monkeypatch.setattr(ab, "export", source)
    monkeypatch.setattr(ab.agent.ChatSession, "say", say)
    row = ab.trial(TASK, ab.SOL, ab.Treatment("", ""), BASE, tmp_path / "trial.log")
    assert row["fault"] == "sandbox" and row["tokens"] == 8 and not row["pytest_passed"]
    assert "score" not in row and "private detail" not in str(row)


@pytest.mark.parametrize("fault", ["authentication", "unavailable"])
def test_persistent_access_failure_stops_after_one_retry(tmp_path, monkeypatch, plan, fault):
    trial = Mock(return_value=attempt(fault))
    monkeypatch.setattr(ab, "trial", trial)
    with pytest.raises(RuntimeError, match="Native CLI blocked"):
        ab.execute("run", tmp_path)
    assert trial.call_count == 2
    assert ab.execute("report", tmp_path)[MODELS[0]]["pairs"] == 0


def test_exact_task_cluster_bootstrap_and_permutation_preserve_replicates():
    pairs = [(dict(task=t, score=0), dict(task=t, score=1)) for t in range(4) for _ in range(2)]
    assert ab.comparison(pairs, "score") == dict(A=0, B=1, delta=1, ci=[1, 1], p=.125)
    pairs[0][1]["score"] = 0
    pairs[1][1]["score"] = 0
    stats = ab.comparison(pairs, "score")
    assert stats["delta"] == .75 and stats["ci"] == [.25, 1] and stats["p"] == .25
