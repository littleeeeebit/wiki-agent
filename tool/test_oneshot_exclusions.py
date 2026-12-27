"""An owner decision applies to the whole running project, including restored executable tests."""

import os
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
import pytest

from main import (oneshot_build as build, oneshot_eval_view as evaluation, oneshot_measure_episodes as episodes,
                  oneshot_exclusions as rules, oneshot_measure as measure,
                  oneshot_measurement_evidence as evidence, oneshot_measure_plan as plans,
                  oneshot_needs as needs, oneshot_pre_measure as pre, oneshot_publish as publish,
                  oneshot_spec as spec, oneshot_slice as slices, specs)
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_spec import world  # noqa: F401


def restricted(tree):
    return {"repo": "budget", "worktree": str(tree), "oneshot": {
        "source_exclusions": [{"ts": 10, "terms": ["옛서비스", "legacy.example", "LEGACY_ACCESS_KEY"]}]}}


def test_separate_url_path_components_do_not_form_an_excluded_endpoint():
    assert not rules.hit(["srchBooks"], "https://library.example/api/srch/bookSearch.do")
    assert rules.hit(["srchBooks"], '"/api/" + "srch" + "Books"') == "srchBooks"


def test_pasted_credentials_never_enter_the_owner_record_or_model_prompt():
    for token in ["sk-fixturetoken", "AIza" + "x" * 35, "Bearer fixture", "ab" * 32]:
        with pytest.raises(ValueError, match="키 값") as exc:
            rules.added({}, ["legacy.example", token])
        assert token not in str(exc.value)
    assert rules.added({}, ["LEGACY_API_KEY"]) == ["LEGACY_API_KEY"]


def test_a_redaction_reference_does_not_blacklist_the_tracing_service():
    o = {"design": {"outside": [
        {"target": "Trace", "does": "mask legacy.example keys", "needs": [{"env": "TRACE_TOKEN"}]},
        {"target": "Relay", "needs": [{"env": "OPAQUE", "what": "legacy.example key"}]},
        {"target": "Legacy.Example", "needs": [{"env": "EXTERNAL_KEY"}]},
    ]}}
    assert rules.credentials(o, ["legacy.example"]) == {"OPAQUE", "EXTERNAL_KEY"}


def test_only_owner_registration_survives_every_lane_and_invalidates_auto_merge(world):  # noqa: F811 — world is a pytest fixture
    spec.saved("budget", oneshot={"auto_merge": {"run": "0123456789abcdef"}})
    body = spec.Exclusions(run="0123456789abcdef", terms=[" 옛서비스 ", "옛 서비스", "legacy.example"])
    spec.exclude("budget", body)
    raw = spec.raw("budget")
    o = raw["oneshot"]
    assert rules.terms(o) == ["옛서비스", "legacy.example"] and not o["auto_merge"]
    assert not o.get("working") and "옛서비스" in spec.design_text(raw)
    o.update(slices=[{"id": "S1"}, {"id": "S2"}])
    for sid in ("S1", "S2"):
        assert rules.terms(slices.view(raw, sid)) == rules.terms(o)
    with pytest.raises(HTTPException) as duplicate:
        spec.exclude("budget", body)
    assert duplicate.value.status_code == 400
    spec.saved("budget", oneshot={"working": "tests"})
    with pytest.raises(HTTPException) as working:
        spec.exclude("budget", spec.Exclusions(run=body.run, terms=["another.example"]))
    assert working.value.status_code == 409
    assert rules.terms(spec.raw("budget")["oneshot"]) == rules.terms(o)


@pytest.mark.parametrize("ref", ["옛 서비스", "LEGACY.EXAMPLE", "legacy%2eexample", r"legacy\u002eexample",
                                 '"leg" + "acy" + ".example"', "legacy_access_KEY"])
def test_restoring_a_provider_in_a_helper_never_starts_the_gate(world, ref):  # noqa: F811 — world is a pytest fixture
    doc = restricted(world)
    (world / "live-fixture.kt").write_text(f"call({ref})", encoding="utf-8")
    with patch.object(specs, "gate") as gate, patch.object(specs, "judge") as judge:
        with pytest.raises(ValueError, match="live-fixture.kt"):
            build._run_junit_once(world, None, doc, "run", None, {}, {})
        with pytest.raises(ValueError, match="live-fixture.kt"):
            build.judged(world, None, doc, ["run"], {})
        gate.assert_not_called()
        judge.assert_not_called()
    assert "live-fixture.kt" in publish.unready(doc, world)
    assert "live-fixture.kt" in needs.publishable(world, doc)
    assert "live-fixture.kt" in build._ready_for_review(doc, {"worktree": str(world)})


def test_unchanged_sheet_and_new_input_are_checked_before_any_provider_is_opened(world):  # noqa: F811 — world is a pytest fixture
    doc = restricted(world)
    o = doc["oneshot"]
    o["design"] = {"outside": [{"id": "X2", "what": "옛 서비스", "needs": [
        {"id": "N2", "what": "로그인", "kind": "secret", "env": "SECONDARY_KEY"}]}]}
    with pytest.raises(ValueError, match="X2"):
        rules.verify(world, doc)
    plan = {"inputs": [{"id": "M1", "env": "LEGACY_ACCESS_KEY", "kind": "secret"}]}
    with patch.object(needs.release, "secret_read", side_effect=AssertionError("excluded secret accessed")):
        with pytest.raises(ValueError, match="제외"):
            plans.checked(plan, doc, world)
        with pytest.raises(ValueError, match="제외"):
            measure.env_of(doc, plan)
        with pytest.raises(HTTPException, match="제외"):
            pre.environment(doc, plan, {"env": ["LEGACY_ACCESS_KEY"]})
        assert not needs.secrets(doc)
        env = needs.gate_env(doc, {"legacy_access_key": "ambient", "SECONDARY_KEY": "ambient", "KEEP": "ok"})
        assert "SECONDARY_KEY" not in env and "legacy_access_key" not in env and env["KEEP"] == "ok"
        with patch.dict(os.environ, LEGACY_ACCESS_KEY="ambient"):
            assert needs.agent(doc)[0]["LEGACY_ACCESS_KEY"] is None
        assert not needs.shown(doc) and "SECONDARY_KEY" not in needs.told(doc)


def test_obsolete_key_cannot_return_via_a_renamed_call_or_plan_after_a_rewrite(world):  # noqa: F811 — world is a pytest fixture
    raw = spec.raw("budget")
    outside = {"id": "X2", "target": "legacy.example", "needs": [
        {"id": "N2", "kind": "secret", "what": "키", "env": "SECONDARY_KEY"}]}
    spec.saved("budget", oneshot={"design": {"outside": [outside]}})
    body = spec.Exclusions(run=raw["oneshot"]["run"], terms=["legacy.example"])
    with patch.object(spec, "view", return_value={}), patch.object(needs.release, "secret_read") as read:
        spec.exclude("budget", body)
        read.assert_not_called()
    doc = spec.raw("budget")
    doc["worktree"] = str(world)
    o = doc["oneshot"]
    assert o["source_exclusions"][-1]["env"] == ["SECONDARY_KEY"]
    outside["target"] = "Renamed"
    with pytest.raises(ValueError, match="SECONDARY_KEY"):
        rules.design(o, [], {"outside": [outside]}, [])
    o["design"] = {}
    plan = {"inputs": [{"id": "M1", "kind": "secret", "env": "SECONDARY_KEY"}]}
    with patch.object(needs.release, "secret_read", side_effect=AssertionError("excluded key accessed")):
        with pytest.raises(ValueError, match="SECONDARY_KEY"):
            measure.env_of(doc, plan)
        with pytest.raises(HTTPException, match="SECONDARY_KEY"):
            pre.environment(doc, plan, {"env": ["SECONDARY_KEY"]})
        assert needs.given_in(doc, {"SECONDARY_KEY": "stale"})["SECONDARY_KEY"] is None
        assert needs.gate_env(doc, {"SECONDARY_KEY": "stale", "KEEP": "ok"}) == {"KEEP": "ok"}
        assert needs.agent(doc)[0]["SECONDARY_KEY"] is None
    (world / "adapter.py").write_text("read('secondary_key')", encoding="utf-8")
    assert "adapter.py" in rules.refusal(world, doc)


def test_restored_code_cannot_skip_the_check_at_smoke_or_no_change_merge(world):  # noqa: F811 — world is a pytest fixture
    doc = restricted(world)
    (world / "restored.kt").write_text("legacy.example", encoding="utf-8")
    with patch.object(measure, "planned") as plan, patch.object(build, "_is_already_landed") as merged:
        assert "restored.kt" in measure.build_check(world, None, doc, None)
        assert "restored.kt" in build._gate("budget", doc, {}, world)
        plan.assert_not_called()
        merged.assert_not_called()
    guidance = build._rescue_tests_guidance(
        {"oneshot": {**doc["oneshot"], "rescue": {"core": "S1", "from_tests_head": "historical"}}},
        {"id": "S1", "tests_head": "old"})
    assert "current owner exclusions" in guidance


def test_blocked_hosts_are_pure_data_and_a_dirty_checkout_cannot_hide_an_earlier_commit(world):  # noqa: F811 — world is a pytest fixture
    doc = restricted(world)
    target = world / ".wiki/blocked-hosts.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text('["legacy.example"]', encoding="utf-8")
    rules.verify(world, doc)
    target.write_text('{"url":"legacy.example"}', encoding="utf-8")
    with pytest.raises(ValueError, match="호스트"):
        rules.verify(world, doc)
    target.write_text('[]', encoding="utf-8")
    with pytest.raises(ValueError, match="호스트"):
        rules.verify(world, doc)
    target.write_text('["legacy.example"]', encoding="utf-8")
    test = world / "restored.kt"
    test.write_text("legacy.example", encoding="utf-8")
    specs.sh(["git", "add", "--", "restored.kt"], world).check_returncode()
    specs.sh(["git", "commit", "-m", "restore"], world).check_returncode()
    assert "restored.kt" in rules.refusal(world, doc)
    test.write_text("safe", encoding="utf-8")
    rules.verify(world, doc)
    assert "작업트리" in rules.refusal(world, doc)


def test_old_episode_cannot_skip_an_earlier_stage_or_show_an_approval(tmp_path):
    o = restricted(tmp_path)["oneshot"]
    plan = {"episodes": [dict(id=i, what=i, metrics=[], minutes=1) for i in ["core", "portal"]], "metrics": []}
    old = {"n": 1, "ts": 9, "head": "h", "status": "owner", "owner": {"approve": True}}
    o.update(built_head="h", stage="measure", episode_from="portal", measures=[old])
    assert rules.latest(o) is None
    assert episodes.sequence(o, plan, "auto") == plan["episodes"]
    assert not any(row["approved_head"] for row in evaluation.tracks(o, plan, None))
    o["measures"].append({"n": 2, "ts": 11, "head": "h", "status": "failed"})
    assert episodes.sequence(o, plan, "auto") == plan["episodes"][1:]


def test_previous_owner_and_pre_measure_approvals_cannot_cross_a_new_decision(world):  # noqa: F811 — world is a pytest fixture
    o = restricted(world)["oneshot"]
    old = {"id": "p", "n": 1, "status": "passed", "ts": 8, "head": "h", "owner": {"approve": True}}
    o.update(built_head="h", measures=[old], pre_measures=[old])
    assert evidence.next_mode(o) == "auto" and not evidence.measured(o, "h")
    assert not evidence.pre_latest(o, "h")
    new = {"n": 2, "head": "h", "status": "passed", "mode": "auto", "ts": 11}
    o["measures"].append(new)
    assert not evidence.measured(o, "h") and evidence.next_mode(o) == "owner"
    o["measures"].append({**new, "mode": "owner", "n": 3, "owner": {"approve": True}})
    assert evidence.measured(o, "h") == o["measures"][-1]


def test_safe_execution_still_reaches_the_server_once_and_strips_the_key(world):  # noqa: F811 — world is a pytest fixture
    doc = restricted(world)
    assert not rules.refusal(world, doc)
    with patch.object(specs, "gate", return_value=(0, "", False)) as gate:
        build._run_junit_once(world, SimpleNamespace(halt=None), doc, "run", world / "out.xml",
                              {"LEGACY_ACCESS_KEY": "ambient", "KEEP": "ok"}, {})
        gate.assert_called_once()
        assert gate.call_args.kwargs["env"] == {"KEEP": "ok"}


def test_only_cited_inherited_exclusions_get_local_revision_guidance(tmp_path):
    from main.oneshot_rescue import git

    git(tmp_path, "init", "-b", "main")
    for f in ("client.py", "other.py"):
        (tmp_path / f).write_text("host = 'legacy.example'", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Test", "-c", "user.email=me@example.org", "commit", "-m", "draft")
    spec = restricted(tmp_path)
    spec["oneshot"].update(stage="tests", revision={"checkpoint": git(tmp_path, "rev-parse", "HEAD").strip()})
    (tmp_path / "new.py").write_text("legacy.example", encoding="utf-8")
    issue = {"scope": "plan", "where": ["client.py:10"]}
    assert build.cleanup_evidence(tmp_path, spec, issue) == ["client.py", "other.py"]
    for change in ({"scope": "design"}, {"where": ["irrelevant.py"]}, {"where": ["new.py"]}):
        assert not build.cleanup_evidence(tmp_path, spec, {**issue, **change})
    with pytest.raises(rules.ExcludedFiles, match=r"client.py.+new.py.+other.py"):
        rules.verify(tmp_path, spec)
