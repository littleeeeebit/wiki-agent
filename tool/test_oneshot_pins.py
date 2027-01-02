"""The server routes a real pin conflict before a model's handoff becomes an owner question."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import handoff, oneshot_pins, oneshot_slice, oneshot_spec, oneshot_stuck, specs
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, built_world, fenced, git, o, report, spec, write  # noqa: F401
from test_oneshot_spec import world  # noqa: F401


@pytest.mark.parametrize("reply", ["choices", "escalation", "app-handoff", "done-report"])
@pytest.mark.parametrize("stage,fix", [("build", None), ("measure", "measure"), ("build-front", None)])
def test_a_build_conflicting_with_recorded_pins_goes_to_contract_review(built_world, reply, stage, fix):  # noqa: F811
    tree, sent = built_world
    names = ["contract.rs", "support.rs"]
    for name in names:
        write(tree, name, "original fixture\n")
    git(tree, "add", *names)
    git(tree, "commit", "-qm", "pin contracts")
    base = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", escalations=[{"ts": 1, "escalation": {"where": ["support.rs:12"]},
                                               "answer": {"kind": "guidance"}}],
                       oneshot={"stage": stage, "fix": fix, "working": "build", "tests_head": base, "contract": names})
    for name in names:
        write(tree, name, "changed fixture\n")
    # One change is already committed, the other still in the working tree.
    git(tree, "commit", "-qm", "first fixture", "--", names[0])
    final = {"choices": fenced("choices", {"question": "Register a pin exception?", "options": [
        {"label": "Route to app owner"}, {"label": "Confirm registration"}]}),
             "escalation": fenced("escalation", {"conflict": "immutable fixture", "where": names,
                                                  "question": "Register an exception?"}),
             "app-handoff": fenced("app-handoff", {"action": "register_exact_content_pin_exceptions"}),
             "done-report": report()}[reply]
    with patch.object(specs, "owner", return_value=spec()), patch.object(specs.channels, "repo_for", return_value=tree), \
            patch.object(handoff, "ask") as author:
        assert specs._check(tree, Turn(), final) is None
    author.assert_not_called()
    assert not sent and o()["stopped"]["reason"] == "block" and o()["tests_head"] == base
    proposal = oneshot_stuck.proposal(spec())
    assert proposal["pin_conflict"] and proposal["fixtures_only"] and proposal["blocks_resume"]
    for name in names:
        assert name in proposal["pin_details"] and git(tree, "hash-object", "--", name) in proposal["pin_details"]
    with pytest.raises(HTTPException) as edited:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=proposal["ts"], text="rewrite product design"))
    assert edited.value.status_code == 409
    with patch.object(oneshot_spec, "start"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=proposal["ts"]))
    assert o()["tell_pending"][-1]["fixtures_only"] and o()["tests_head"] == base
    assert o()["tell_pending"][-1]["text"] == proposal["pin_details"]


def test_an_unshortenable_pin_list_reaches_the_tests_turn_whole(built_world):  # noqa: F811
    from main import oneshot_tell
    from test_oneshot_tell import retold
    from test_oneshot_spec import DESIGN, REQS
    from main import oneshot_sheet as sheet

    changes = [{"id": f"contract_{i:03}.rs", "before": "a" * 40, "after": "b" * 40} for i in range(130)]
    oneshot_spec.saved("budget", oneshot={"stage": "build", "stopped": {"reason": "block"}, "working": None},
                       escalations=[{"ts": 1, "source": "pin-check", "answer": {
                           "kind": "person", "proposed": "spec-update",
                           "value": {"scope": "fixtures", "reason": "review fixtures", "changes": changes}}}])
    proposal = oneshot_stuck.proposal(spec())
    assert len(proposal["pin_details"]) > 12000 and len(proposal["text"]) < 12000
    assert "editing" not in proposal
    with patch.object(oneshot_spec, "start"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=1))
    pending = o()["tell_pending"]
    assert pending[-1]["fixtures_only"] and pending[-1]["text"] == proposal["pin_details"]
    sent, _, _ = retold(sheet.parsed(DESIGN), REQS, pending=pending)
    assert sent[0][:2] == ("budget", "tests")
    prompt = oneshot_tell.tests_told(o(), "tests")
    for change in changes:
        assert change["id"] in prompt and change["before"] in prompt and change["after"] in prompt


def test_a_routing_read_failure_leaves_mandatory_verification_in_force(tmp_path):
    o = {"stage": "build", "tests_head": "abc", "contract": ["contract.rs"]}
    with patch.object(oneshot_pins, "differences", side_effect=OSError("unavailable")), \
            patch.object(oneshot_pins.errorlog, "record") as log:
        assert not oneshot_pins.hold(tmp_path, Turn(), {"oneshot": o})
        log.assert_called_once_with("oneshot-pin-routing", "OSError")
        with pytest.raises(OSError):
            oneshot_pins.pinned(tmp_path, o)


def sliced(active: str, slices: list[dict], **oneshot) -> dict:
    """Saved: a sliced record with `slices` in merge order and `active` the slice the build is on."""

    return oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build", "slices": slices,
                                                 "active_slice": active, **oneshot})


@pytest.mark.parametrize("slice_at, fix_at, winner", [(20, 10, "S9"), (10, 10, "F4"), (None, None, "F4")])
def test_screen_pins_follow_merge_time_and_keep_the_last_entry_on_ties(slice_at, fix_at, winner):
    def merged(sid, at):
        return {"id": sid, "status": "merged", "contract": ["shared.kt"], "merge": {"at": at, "commit": f"c-{sid}"}}

    run = {"oneshot": {"slices": [merged("S9", slice_at)], "fixes": [merged("F4", fix_at)]}}
    assert oneshot_slice.screen_record(run)["pins"] == [
        {"slice": winner, "commit": f"c-{winner}", "contract": ["shared.kt"]}]


def contract_commit(tree, version):
    write(tree, "test_cost.py", f"assert cost == {version}\n")
    write(tree, "contracts.txt", f"version={version}")
    git(tree, "add", "test_cost.py", "contracts.txt")
    git(tree, "commit", "-qm", f"contracts {version}")
    return git(tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("source", ["synced", "base"])
def test_screen_pins_follow_synced_main_but_reject_edits_and_reverts(world, source):  # noqa: F811
    old, main = contract_commit(world, 1), contract_commit(world, 2)
    screen = {"base": old, "pins": [
        {"commit": old, "contract": ["test_cost.py"]}, {"commit": old, "contract": ["contracts.txt"]}]}
    screen[source] = main
    run = {"oneshot": {"screen": screen}}
    with patch.object(specs, "sh", wraps=specs.sh) as sh:
        assert list(oneshot_pins.screen_differences(world, run)) == []
    assert [c.args[0] for c in sh.call_args_list if c.args[0][1] == "merge-base"] == [
        ["git", "merge-base", "--is-ancestor", old, main]]
    write(world, "test_cost.py", "assert (cost == 2)\n")
    assert not oneshot_pins.screen_pinned(world, run)
    write(world, "test_cost.py", "assert cost == 1\n")
    git(world, "commit", "-qm", "screen reverted the test", "--", "test_cost.py")
    write(world, "contracts.txt", "tampered")
    assert [name for name, *_ in oneshot_pins.screen_differences(world, run)] == ["test_cost.py", "contracts.txt"]


def test_screen_pin_keeps_the_original_when_main_is_unrelated_or_lacks_the_file(world):  # noqa: F811
    old = contract_commit(world, 1)
    screen = {"pins": [{"commit": old, "contract": ["contracts.txt"]}]}
    run = {"oneshot": {"screen": screen}}
    git(world, "rm", "contracts.txt")
    git(world, "commit", "-qm", "removed contract")
    screen["synced"] = git(world, "rev-parse", "HEAD")
    assert "contracts.txt" in oneshot_pins.screen_pinned(world, run)
    write(world, "contracts.txt", "tampered")
    assert "contracts.txt" in oneshot_pins.screen_pinned(world, run)
    git(world, "checkout", "-qb", "unrelated", f"{old}^")
    screen["synced"] = contract_commit(world, 3)
    assert "contracts.txt" in oneshot_pins.screen_pinned(world, run)
    screen["pins"][0]["commit"] = f"{old}^"   # even an ancestor must contain the original file
    assert "contracts.txt" in oneshot_pins.screen_pinned(world, run)


def test_a_slice_pins_its_own_contract_files_and_a_merged_slices_file_is_no_conflict(built_world):  # noqa: F811
    tree, _ = built_world
    names = {"merged.rs": "merged fixture\n", "active.rs": "active fixture\n"}
    for name, text in names.items():
        write(tree, name, text)
    git(tree, "add", *names)
    git(tree, "commit", "-qm", "pin contracts")
    base = git(tree, "rev-parse", "HEAD")
    current = sliced("S2", [
        {"id": "S1", "title": "걷는 뼈대", "status": "merged", "modules": ["P1"], "requirements": ["R1"],
         "contract": ["merged.rs"], "tests_head": base, "slice_base": base, "head": base,
         "cases": [["tests", "test_merged_contract", "merged.rs"]]},
        {"id": "S2", "title": "지출 목록", "status": "active", "modules": ["P2"], "requirements": ["R2"],
         "contract": ["active.rs"], "tests_head": base, "slice_base": base, "head": base, "cases": []}])
    assert oneshot_pins.pinning(o()) == (base, ["active.rs"])
    # The merged slice's contract file lives on `main` and runs there as an ordinary regression check: changing it
    # is no pin conflict of the slice being built, so no pin route deadlocks the build on another slice's file.
    write(tree, "merged.rs", "the merged slice's fixture, corrected on main\n")
    git(tree, "commit", "-qm", "main moved", "--", "merged.rs")
    assert list(oneshot_pins.differences(tree, o())) == [] and oneshot_pins.pinned(tree, o()) == ""
    with patch.object(handoff, "person") as routed:
        assert not oneshot_pins.hold(tree, Turn(), current)
    routed.assert_not_called()
    assert oneshot_pins.regression(current) == [["tests", "test_merged_contract", "merged.rs"]]
    # The active slice's own contract file is pinned at its own tests commit and refused when it changes.
    write(tree, "active.rs", "changed fixture\n")
    assert "active.rs" in oneshot_pins.pinned(tree, o())
    with patch.object(handoff, "person") as routed:
        assert oneshot_pins.hold(tree, Turn(), current)
    assert routed.call_args[0][2][-1]["source"] == "pin-check"
    assert [c["id"] for c in routed.call_args[0][2][-1]["answer"]["value"]["changes"]] == ["active.rs"]
