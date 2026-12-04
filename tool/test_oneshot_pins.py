"""The server routes a real pin conflict before a model's handoff becomes an owner question."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import handoff, oneshot_pins, oneshot_spec, oneshot_stuck, specs
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, built_world, fenced, git, o, report, spec, write  # noqa: F401
from test_oneshot_spec import world  # noqa: F401


@pytest.mark.parametrize("reply", ["choices", "escalation", "app-handoff", "done-report"])
def test_a_build_conflicting_with_recorded_pins_goes_to_contract_review(built_world, reply):  # noqa: F811
    tree, sent = built_world
    names = ["contract.rs", "support.rs"]
    for name in names:
        write(tree, name, "original fixture\n")
    git(tree, "add", *names)
    git(tree, "commit", "-qm", "pin contracts")
    base = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", escalations=[{"ts": 1, "escalation": {"where": ["support.rs:12"]},
                                               "answer": {"kind": "guidance"}}],
                       oneshot={"stage": "build", "working": "build", "tests_head": base, "contract": names})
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
        assert name in proposal["text"] and git(tree, "hash-object", "--", name) in proposal["text"]
    with pytest.raises(HTTPException) as edited:
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=proposal["ts"], text="rewrite product design"))
    assert edited.value.status_code == 409
    with patch.object(oneshot_spec, "start"):
        oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=proposal["ts"]))
    assert o()["tell_pending"][-1]["fixtures_only"] and o()["tests_head"] == base


def test_a_routing_read_failure_leaves_mandatory_verification_in_force(tmp_path):
    o = {"stage": "build", "tests_head": "abc", "contract": ["contract.rs"]}
    with patch.object(oneshot_pins, "differences", side_effect=OSError("unavailable")), \
            patch.object(oneshot_pins.errorlog, "record") as log:
        assert not oneshot_pins.hold(tmp_path, Turn(), {"oneshot": o})
        log.assert_called_once_with("oneshot-pin-routing", "OSError")
        with pytest.raises(OSError):
            oneshot_pins.pinned(tmp_path, o)
