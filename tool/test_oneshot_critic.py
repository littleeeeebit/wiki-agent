"""The diff critic may spend one cheap opinion and at most one repair by default."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent import chat_session
from main import oneshot_build as build, oneshot_critic as critic, oneshot_measure, oneshot_review as review, \
    oneshot_slice, oneshot_smoke, oneshot_spec
from main.oneshot_refusal import ProtocolWhy
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, built_world, report  # noqa: F401
from test_oneshot_review_gate import gate_slice  # noqa: F401
from test_oneshot_spec import world  # noqa: F401

ACCEPT = {"verdict": "accept", "reasons": [], "risk_notes": []}
ISSUE = "app.py:3 Validation is now optional."
REJECT = {"verdict": "reject", "reasons": [ISSUE], "risk_notes": ["Check missing keys."]}
DIFF = "--- a/app.py\n+++ b/app.py\n@@ -2,2 +2,2 @@\n context\n-old\n+return answer\n"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("ONESHOT_CRITIC", "1")
    monkeypatch.delenv("ONESHOT_CRITIC_MAX_REJECTS", raising=False)
    monkeypatch.delenv("ONESHOT_CRITIC_MODEL", raising=False)
    monkeypatch.delenv("ONESHOT_CRITIC_EFFORT", raising=False)
    provider = Mock(side_effect=AssertionError("unexpected model call"))
    monkeypatch.setattr(critic.agent, "oneshot", provider)
    return provider


@pytest.mark.parametrize("name, line, why", [
    ("src/auth.py", "key = 'private-value'", "secret"),
    ("src/Auth.java", "  @Disabled", "disabled"),
    ("tests/query.py", "@pytest.mark.skip", "disabled"),
    ("src/client.py", "return mock_response", "mock"),
    ("src/order.ts", "const BYPASS_VALIDATION = true", "bypass"),
    ("contracts/spec.json", '"use_mock": true', "mock"),
    ("src/logic.py", "if os.getenv('PYTEST_CURRENT_TEST'):", "bypass"),
])
def test_precheck_only_added_lines_and_exact_location(name, line, why, offline):
    diff = DIFF.replace("app.py", name).replace("return answer", line)
    reasons = critic.precheck(diff, ["contracts/spec.json"], {"private-value": "[credential]"})
    assert len(reasons) == 1 and reasons[0].startswith(name + ":3 ") and why in reasons[0]
    assert "private-value" not in reasons[0]
    offline.assert_not_called()


def test_test_doubles_deletions_context_and_required_literals_are_allowed():
    diff = DIFF.replace("app.py", "tests/test_math.py").replace("return answer", "USE_MOCK = True")
    diff += "\ndiff --git a/app.py b/app.py\n+++ b/app.py\n@@ -3,2 +4,2 @@\n-@Disabled\n secret\n+RATE = 0.25\n"
    assert not critic.precheck(diff, [], {"secret": "[N1]"})
    assert critic.precheck(diff, ["tests/test_math.py"], {})[0].startswith("tests/test_math.py:3 ")


def test_cutoff_never_sends_a_partial_secret():
    prefix = DIFF + "+" + "x" * (critic.DIFF_BYTES - len(DIFF) - 7)
    assert critic._clip(prefix + "private-value\n") == DIFF.rstrip("\n")


def done(raw):
    return [SimpleNamespace(kind="done", text=raw, meta={})]


@pytest.mark.parametrize("roles, target", [
    ({"build": "codex:a", "review": "agy:b-xhigh", "spec": "opus"}, ("agy:b-xhigh", "")),
    ({"build": "agy:a-high", "review": "codex:b"}, ("codex:b", "low")),
    ({"build": "codex:a", "review": "codex:b", "spec": "agy:c-high", "research": "opus"}, ("agy:c-high", "")),
    ({"build": "opus", "review": "sonnet", "research": "codex:c"}, ("codex:c", "low")),
    ({"build": "agy:a", "review": "opus"}, ("haiku", "low")),
    ({"build": "agy:a-medium"}, ("agy:a-medium", "")),
    ({"build": "codex:a", "review": "codex:b"}, ("codex:a", "low")),
    ({"build": "haiku"}, ("sonnet", "low")),
    ({}, ("haiku", "low")),
])
def test_critic_prefers_another_configured_provider(roles, target):
    models = {role: {"model": model, "effort": "high"} for role, model in roles.items()}
    assert critic._critic_target({"models": models}) == target


def test_critic_override_and_fenced_json_reach_the_screen(monkeypatch, offline, tmp_path):
    monkeypatch.setenv("ONESHOT_CRITIC_MODEL", "codex:custom")
    assert critic._critic_target({}) == ("codex:custom", "low")
    monkeypatch.setenv("ONESHOT_CRITIC_EFFORT", "medium")
    offline.side_effect = lambda *a, **kw: done("  ```json\n" + json.dumps(REJECT) + "\n```\n")
    assert critic.screen({"oneshot": {}}, tmp_path, "abc", DIFF, "intent") == REJECT
    assert offline.call_args.args[2:4] == ("codex:custom", "medium")


def test_measure_repair_critic_uses_only_the_matching_slice_failure(tmp_path, offline):
    metric = {"id": "producer_delay", "what": "Producer latency private-value C:/private/path", "unit": "ms",
              "value": 28, "pass": {"op": "<=", "value": 20}, "ok": False, "requirements": ["R2"], "calls": ["X1"]}
    failed = {"head": "base", "status": "failed", "episode": "render", "mode": "auto", "tail": "raw-log",
              "metrics": [metric, {"id": "missing", "ok": False, "value": None}, {"id": "green", "ok": True, "value": 5}]}
    stale = {**failed, "episode": "stale", "metrics": [{**metric, "id": "old_delay"}]}
    active = {"id": "S2", "title": "Output", "modules": ["M2"], "requirements": ["R2"],
              "measures": [failed, {**stale, "head": "other"}]}
    sample = {"goal": "prose " * 900, "oneshot": {"fix": "measure", "built_head": "base", "active_slice": "S2",
              "slices": [{"id": "S1", "measures": [stale]}, active]}}
    offline.side_effect = lambda *a, **kw: done(json.dumps(REJECT))
    assert critic.screen(sample, tmp_path, "candidate", DIFF, "edit", hide={"private-value": "[N1]"},
                         plan={"metrics": [{"id": "claim", "calls": []}]}) == REJECT
    offline.assert_called_once()
    scope = offline.call_args.args[1]["scope"]
    assert len(scope) <= 4000
    failure, _ = json.JSONDecoder().raw_decode(scope.split('"host_failure": ', 1)[1])
    assert failure == {"episode": "render", "unobserved": ["missing"],
                       "failed": [{k: v for k, v in {**metric, "what": "Producer latency [N1] [path]"}.items() if k != "ok"}]}
    assert not any(s in scope for s in ("stale", "old_delay", "private", "raw-log", "claim"))

    write(tmp_path, ".wiki/measure.json", "{}")
    base = {"tests_head": "base", "gate": "pytest", "contract": [], "design": {"modules": []}}
    for fix in ("measure", "review"):
        text = build.build_text({"worktree": str(tmp_path), "requirements": [], "oneshot": {**base, "fix": fix}})
        assert ("oneshot-answers" in text) == (fix == "review")


def test_isolated_structured_call_has_only_safe_bounded_context(monkeypatch, tmp_path):
    calls = []

    class Session:
        def __init__(self, where, **kwargs):
            calls.append((where, kwargs))

        def say(self, message, halt):
            calls.append(json.loads(message))
            return done(json.dumps(ACCEPT))

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(chat_session, "ChatSession", Session)
    monkeypatch.setattr(critic.agent, "oneshot", chat_session.oneshot)
    cfg = {"build": {"model": "haiku", "effort": "high"}, "review": {"model": "opus", "effort": "max"}}
    sample = {"goal": "private-value", "requirements": [{"id": "R1", "text": "Require 0.25"}],
              "oneshot": {"models": cfg}}
    plan = {"metrics": [{"id": "inherited", "calls": ["X1", "private-value"]}]}
    found = critic.screen(sample, tmp_path, "abc", DIFF + "+한글\n" * 20000, "fix private-value",
                          plan=plan, hide={"private-value": "[N1]"})
    assert found == ACCEPT
    (folder, settings), payload, closed = calls
    assert folder != tmp_path and not folder.exists() and closed == "closed"
    assert settings["tools"] == "" and settings["isolated"] and settings["output_schema"] == critic.SCHEMA
    assert settings["model"] != cfg["build"]["model"] and settings["effort"] == "low"
    assert cfg["build"]["effort"] == "high" and cfg["review"]["effort"] == "max"
    assert "Require 0.25" in payload["scope"] and "private-value" not in str(payload)
    assert payload["candidate"] == "abc" and payload["intent"] == "fix [N1]"
    assert "inherited" not in payload["diff"] and "inherited: X1, [N1]" in payload["declared_metric_calls"]
    assert 60000 <= len(payload["diff"].encode()) <= critic.DIFF_BYTES and "\ufffd" not in payload["diff"]


@pytest.mark.parametrize("answer", [
    "", "oops", "[]", "null", "{}", '{"verdict":"reject"}',
    "preface\n```json\n" + json.dumps(REJECT) + "\n```",
    ("```json\n" + json.dumps(REJECT) + "\n```\n") * 2,
    json.dumps({**REJECT, "extra": 1}), json.dumps({**REJECT, "reasons": []}),
    json.dumps({**REJECT, "reasons": ["no location"]}), json.dumps({**ACCEPT, "risk_notes": "text"}),
    json.dumps({**ACCEPT, "verdict": "maybe"}), TimeoutError(), ConnectionError("private-value"),
])
def test_bad_provider_never_refuses_or_logs_payload(tmp_path, offline, answer, caplog):
    offline.side_effect = answer if isinstance(answer, Exception) else lambda *a, **kw: done(answer)
    result = critic.screen({"oneshot": {}}, tmp_path, "candidate", DIFF, "private-value")
    assert result == {"verdict": "accept", "risk_notes": ["critic_unavailable"]}
    assert "critic unavailable" in caplog.text and "private-value" not in caplog.text
    offline.assert_called_once()


def test_stalled_provider_receives_its_own_cancellation(monkeypatch, tmp_path, offline):
    def delayed(*args, **kwargs):
        args[4].wait(5)
        return done(json.dumps(REJECT))

    assert critic.TIMEOUT == 30
    monkeypatch.setattr(critic, "TIMEOUT", 0.1)
    offline.side_effect = delayed
    assert critic.screen({"oneshot": {}}, tmp_path, "test", DIFF, "intent")["risk_notes"] == ["critic_unavailable"]
    assert offline.call_args.args[4].is_set()


@pytest.fixture
def candidate(gate_slice, monkeypatch, offline):  # noqa: F811
    tree, head, _ = gate_slice
    store = oneshot_spec.store("budget")
    events = []

    def gate(path, run, current, commands, env, **opts):
        events.append("gate")
        return {"ok": True, "head": build.head(path), "gate_cases": [
            (*case, "passed") for case in store.get()["review_cases" if opts.get("review") else "cases"]]}

    def provider(*args, **kwargs):
        events.append("critic")
        return done(json.dumps(ACCEPT))

    offline.side_effect = provider
    monkeypatch.setattr(build, "judged", gate)
    monkeypatch.setattr(oneshot_measure, "check_startup", lambda *args: events.append("startup") or "")
    monkeypatch.setattr(oneshot_smoke, "smoked", lambda *args: events.append("smoke") or "")

    def evaluate(run=None):
        return build.built(tree, run or Turn(), oneshot_spec.spec_of("budget"), report())

    return SimpleNamespace(tree=tree, head=head, store=store, events=events, evaluate=evaluate)


def test_accept_reaches_measure_after_fast_gate(candidate, offline):
    assert not candidate.evaluate()
    assert candidate.events == ["gate", "critic", "startup", "smoke"]
    payload = offline.call_args.args[1]
    assert payload["intent"] == "candidate" and "+++ b/app.py" in payload["diff"]
    row = oneshot_slice.current(spec())
    assert row["stage"] == "measure" and row["gate"]["tier"] == "fast" and row["critic_rejects"] == 0


def test_critic_sees_cumulative_repairs_since_review_after_fix_clears(candidate, offline):
    tree = candidate.tree
    candidate.store.put(slice_base=candidate.store.get()["tests_head"], built_head=candidate.head,
                        reviews=[{"head": candidate.head, "verdict": "refuse"}], fix="")
    for name in ("first.py", "second.py"):
        candidate.store.put(turn_head=build.head(tree))
        write(tree, name, "x = 1")
        git(tree, "add", name)
        git(tree, "commit", "-m", "repair")
    assert not critic.check(tree, Turn(), oneshot_spec.spec_of("budget"), build.head(tree))
    offline.assert_called_once()
    diff = offline.call_args.args[1]["diff"]
    assert "first.py" in diff and "second.py" in diff and "app.py" not in diff


def test_critic_omits_only_unchanged_design_between_implementation_edits(candidate, offline):
    tree, store = candidate.tree, candidate.store
    approved, edited, *_ = oneshot_spec.design_files(store.get())
    write(tree, approved, "approved\n" * 10000)
    write(tree, edited, "original")
    git(tree, "add", approved, edited)
    git(tree, "commit", "-m", "owner revision")
    store.put(slice_base=store.get()["tests_head"], design_head=build.head(tree), retold=[{"changed": ["R2"]}])
    write(tree, edited, "later edit")
    write(tree, "helper.py", "x = 1")
    git(tree, "add", edited, "helper.py")
    git(tree, "commit", "-m", "implementation")
    assert not critic.check(tree, Turn(), oneshot_spec.spec_of("budget"), build.head(tree))
    offline.assert_called_once()
    payload = offline.call_args.args[1]
    diff = payload["diff"]
    assert approved not in diff and edited in diff and "+later edit" in diff
    assert "app.py" in diff and "helper.py" in diff
    assert json.loads(payload["scope"])["requirements"][0]["id"] == "R2"


def test_retell_prioritizes_current_patch_and_latest_owner_exception(candidate, offline):
    tree, store = candidate.tree, candidate.store
    base = store.get()["tests_head"]
    sheet = next(iter(oneshot_spec.design_files(store.get())))
    write(tree, sheet, "updated design")
    git(tree, "add", sheet)
    git(tree, "commit", "-m", "revised design")
    design = build.head(tree)
    write(tree, "test_extra.py", "def test_extra(): assert 1 + 1 == 2")
    git(tree, "add", "test_extra.py")
    git(tree, "commit", "-m", "new tests")
    store.put(slice_base=base, design_head=design, tests_head=build.head(tree), built_head="",
              retold=[{"ts": 1, "changed": ["R1"]}, {"ts": 2, "changed": ["R2"]}])
    write(tree, "current.py", "x = 1")
    git(tree, "add", "current.py")
    git(tree, "commit", "-m", "implementation")
    current = oneshot_spec.spec_of("budget")
    current["requirements"] = [{"id": "R1", "text": "older " * 1000},
                               {"id": "R2", "text": "Use available inputs", "audit": "x" * 5000,
                                "postconditions": ["earlier " * 600, "Independent outputs remain useful"]}]
    assert not critic.check(tree, Turn(), current, build.head(tree))
    offline.assert_called_once()
    payload = offline.call_args.args[1]
    diff = payload["diff"]
    assert diff.index("current.py") < diff.index("Earlier work") < diff.index("app.py")
    assert "Independent outputs remain useful" in payload["scope"] and len(payload["scope"]) <= 4000


def test_intent_masks_secrets_before_shortening_the_commit_subject(candidate, offline):
    turn = Turn()
    turn.chat.hide = {"chat-value": "[N1]"}
    turn.gate_hide = {"private-value": "[N2]"}
    git(candidate.tree, "commit", "--allow-empty", "-m", "chat-value " + "x" * 82 + " private-value")
    assert not candidate.evaluate(turn)
    assert offline.call_args.args[1]["intent"] == turn.trial_summary == "[N1] " + "x" * 82 + " [N2]"


def test_failed_fast_gate_spends_no_critic_call(candidate, offline, monkeypatch):
    monkeypatch.setattr(build, "_offline_build", lambda *a: (candidate.head, [], "gate failed"))
    assert candidate.evaluate() == "gate failed"
    assert not candidate.events
    offline.assert_not_called()


def test_unrecordable_refusal_cannot_block_evaluation(candidate, offline, monkeypatch):
    offline.side_effect = lambda *a, **kw: done(json.dumps(REJECT))
    store = candidate.store
    monkeypatch.setattr(store, "put", Mock(side_effect=OSError("read-only")))
    monkeypatch.setattr(oneshot_spec, "slice_store", lambda *a: store)
    assert not critic.check(candidate.tree, Turn(), oneshot_spec.spec_of("budget"), candidate.head)
    store.put.assert_called_once()
    assert "critic_rejects" not in store.get()


def test_refusal_changes_head_without_resetting_the_cap_and_reaches_final_review(candidate, offline):
    offline.side_effect = lambda *a, **kw: done(json.dumps(REJECT))
    turn = Turn()
    turn.trial_summary = "Keep validation on all paths."
    why = candidate.evaluate(turn)
    assert isinstance(why, ProtocolWhy) and ISSUE in why
    assert offline.call_args.args[1]["intent"] == turn.trial_summary
    assert candidate.events == ["gate"] and candidate.store.get()["critic_rejects"] == 1
    candidate.store.put(turn_head=candidate.head)
    write(candidate.tree, "helper.py", "x = 1")
    git(candidate.tree, "add", "helper.py")
    git(candidate.tree, "commit", "-m", "repair")
    assert not candidate.evaluate() and candidate.events == ["gate", "gate", "startup", "smoke"]
    offline.assert_called_once()
    row = oneshot_slice.current(spec())
    assert row["stage"] == "measure" and row["critic_risk_notes"] == [ISSUE, *REJECT["risk_notes"]]
    assert "critic_rejects" not in o() and "critic_risk_notes" not in o()
    assert ISSUE in review.review_text(oneshot_spec.spec_of("budget"), row["head"], "diff")
    candidate.store.put(review_head=row["head"])
    assert ISSUE not in review.review_text(oneshot_spec.spec_of("budget"), row["head"], "diff")


@pytest.mark.parametrize("field", ["measures", "reviews"])
def test_cap_is_at_most_two_and_resets_with_evaluation_history(candidate, offline, monkeypatch, field):
    monkeypatch.setenv("ONESHOT_CRITIC_MAX_REJECTS", "50")
    offline.side_effect = lambda *a, **kw: done(json.dumps(REJECT))

    def check():
        return critic.check(candidate.tree, Turn(), oneshot_spec.spec_of("budget"), candidate.head)

    assert check() and check() and not check()
    assert candidate.store.get()["critic_rejects"] == 2
    candidate.store.put(**{field: [{"head": candidate.head}]})
    assert check() and candidate.store.get()["critic_rejects"] == 1
    assert offline.call_count == 3


@pytest.mark.parametrize("line", ["@pytest.mark.skip", "api_key = 'private-value'"])
def test_deterministic_rejection_never_sends_sensitive_diff(candidate, offline, line):
    write(candidate.tree, "test_new.py", line)
    git(candidate.tree, "add", "test_new.py")
    git(candidate.tree, "commit", "-m", "defect")
    turn = Turn()
    turn.chat.hide = {"private-value": "[N1]"}
    why = critic.check(candidate.tree, turn, oneshot_spec.spec_of("budget"), build.head(candidate.tree))
    assert isinstance(why, ProtocolWhy) and "test_new.py:1" in why
    assert "private-value" not in why and "private-value" not in str(candidate.store.get()["critic_risk_notes"])
    offline.assert_not_called()


def test_unavailable_still_runs_smoke_and_reaches_review_notes(candidate, offline):
    offline.side_effect = OSError()
    assert not candidate.evaluate()
    assert candidate.events == ["gate", "startup", "smoke"]
    assert candidate.store.get()["critic_risk_notes"] == ["critic_unavailable"]


def test_verify_replay_skips_critic(candidate, offline):
    run = Turn()
    run.verify_head = candidate.head
    candidate.store.put(fix="verify", review_head=candidate.head)
    assert not candidate.evaluate(run)
    assert candidate.events == ["gate", "startup", "smoke"]
    assert "critic_round" not in candidate.store.get()
    offline.assert_not_called()


def test_empty_diff_inactive_slice_and_env_bypass(candidate, offline, monkeypatch):
    candidate.store.put(slice_base=candidate.head)
    assert not critic.check(candidate.tree, Turn(), oneshot_spec.spec_of("budget"), candidate.head)
    git(candidate.tree, "commit", "--allow-empty", "-m", "empty")
    assert not critic.check(candidate.tree, Turn(), oneshot_spec.spec_of("budget"), build.head(candidate.tree))
    candidate.store.put(slice_base="", verify={"measure": []})
    assert not critic.check(candidate.tree, Turn(), oneshot_spec.spec_of("budget"), candidate.head)
    candidate.store.put(verify={"measure": ["R1"]})
    monkeypatch.setenv("ONESHOT_CRITIC", "off")
    assert not candidate.evaluate()
    assert "critic_round" not in candidate.store.get()
    offline.assert_not_called()
