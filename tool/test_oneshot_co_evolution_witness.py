"""Replay a fixture replacement through Git and server-run JUnit, with local artifact stand-ins."""

# ruff: noqa: F811 -- pytest injects the imported fixtures by name

import hashlib
import json
import time
from unittest.mock import patch

import pytest

from main import handoff, oneshot_build as build, oneshot_proposal_arbiter as arbiter, oneshot_proposal_card as cards
from main import oneshot_repin_critic, oneshot_runtime, oneshot_spec, oneshot_stuck as stuck, oneshot_tell as tell
from oneshot_fixtures import git, o, spec, write
from test_handoff import block
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import APP, TESTS, Turn, built_world, to_build  # noqa: F401
from test_oneshot_proposal_arbiter import ENTRY, MODELS, manifest, proposal, reply, verdict
from test_oneshot_repin_critic import ACCEPT, FILE, repin
from test_oneshot_spec import world  # noqa: F401

MANIFEST = "setup-manifest.json"
OLD, NEW = b"INT8!", b"QDQ!!"
OLD_SHA, NEW_SHA = (hashlib.sha256(data).hexdigest() for data in (OLD, NEW))
CHECK = TESTS.replace("    from app import add", """    import json, os
    from pathlib import Path
    model = Path(json.loads(os.environ["ONESHOT_RUNTIME_PATHS"])["N3"][0])
    assert model.read_bytes() == b"QDQ!!"
    from app import add""")


@pytest.fixture
def model_world(built_world, tmp_path, monkeypatch):
    tree, sent = built_world
    to_build(tree, sent)
    for data, digest in ((OLD, OLD_SHA), (NEW, NEW_SHA)):
        (tmp_path / digest).write_bytes(data)

    def local(item, fetch):
        return tmp_path / item["sha256"]

    monkeypatch.setattr(oneshot_runtime, "model_file", local)
    monkeypatch.setattr(build.provision, "requested", lambda *a: None)
    monkeypatch.setattr(build.provision, "hydrate", lambda *a: None)
    write(tree, MANIFEST, manifest(OLD_SHA))
    write(tree, FILE, CHECK)
    write(tree, "app.py", APP)
    git(tree, "add", MANIFEST, FILE, "app.py")
    git(tree, "commit", "-m", "pin dynamic INT8 artifact")
    design = o()["design"]
    design["tests"][0].update(id="T5", invariants=["CPU only", "latency <= 80 ms"], realization_flexible=["model file"])
    design["outside"] = [{"id": "X1", "depends_on": ["P1"],
                          "needs": [{"id": "N3", "what": "real model", "kind": "tool"}]}]
    oneshot_spec.saved("budget", oneshot={"design": design, "tests_head": git(tree, "rev-parse", "HEAD"),
                                         "models": MODELS, "working": "build"})
    return tree


def test_proof_carrying_repin_builds_server_witness_and_ignores_agent_written_files(model_world):
    tree = model_world
    write(tree, "artifacts/repin_witness.json", json.dumps({"models": [{"sha256": "fake"}], "case_outcomes": {}}))
    previous = repin(tree, auto=False)
    write(tree, MANIFEST, manifest(NEW_SHA))
    with patch.object(oneshot_runtime, "verified", wraps=oneshot_runtime.verified) as verified:
        assert build.tested(tree, Turn(), spec()) == ""
        verified.assert_called_with(tree.parent / NEW_SHA, len(NEW), NEW_SHA)
    proof = o()["repin_witness"]
    assert proof["tests_head"] == o()["tests_head"] != previous["tests_head"]
    assert proof["executed_by"] == "server" and proof["case_outcomes"] == {"T5": "passed"}
    assert proof["manifest_sha256"] == hashlib.sha256((tree / MANIFEST).read_bytes()).hexdigest()
    assert proof["models"][0]["sha256"] == NEW_SHA and proof["models"][0]["verified"]
    assert NEW_SHA in build.build_text(spec())


def test_proof_carrying_repin_blocks_superseded_forbidden_artifact_sha256(model_world):
    tree = model_world
    previous = repin(tree, auto=False)
    state = build.rejected_pin(o(), proposal(), "unsupported kernel", {"T5": [OLD_SHA]})
    oneshot_spec.saved("budget", oneshot={"rrsi": state})
    write(tree, MANIFEST, manifest(OLD_SHA) + "\n")
    with pytest.raises(ValueError, match="이미 폐기된 모델"):
        build.tested(tree, Turn(), spec())
    assert o()["tests_head"] == previous["tests_head"] == git(tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("problem", ["digest", "missing", "skip", "unavailable"])
def test_proof_carrying_repin_blocks_unverified_or_skipped_model_tests(model_world, problem):
    tree = model_world
    previous = repin(tree, auto=False)
    write(tree, MANIFEST, manifest(NEW_SHA))
    if problem == "digest":
        (tree.parent / NEW_SHA).write_bytes(OLD)
    if problem == "missing":
        (tree.parent / NEW_SHA).unlink()
    if problem in ("skip", "unavailable"):
        line = 'import pytest; pytest.skip("missing")' if problem == "skip" else 'raise ModuleNotFoundError("missing")'
        write(tree, FILE, CHECK.replace("import json, os", line))
    assert build.tested(tree, Turn(), spec())
    assert o()["tests_head"] == previous["tests_head"] == git(tree, "rev-parse", "HEAD")
    assert not o().get("repin_witness")


def escalate(tree):
    run = Turn()
    run.author_calls = []
    check = build.probe(tree, run, spec())
    assert check["failed"] == ["T5"] and not check["unavailable"]
    entry = {**ENTRY, "ts": time.time(), "preflight": check}
    return handoff.applied(tree, tree, run, spec(), spec().get("escalations", []), entry, block("spec-update", proposal()))


def test_end_to_end_ow_ai_ccoach_t5_co_evolution_replay(model_world):
    tree = model_world
    with patch.object(arbiter, "_ask", return_value=reply(verdict())), patch.object(tell, "start") as restart:
        then = escalate(tree)
        restart.assert_not_called()
        then()
        restart.assert_called_once()
    assert o()["auto_repin_context"]["previous_manifest_digests"] == [OLD_SHA]
    assert tell.rewritten("budget")[0] == "tests"
    write(tree, MANIFEST, manifest(NEW_SHA))
    with patch.object(oneshot_repin_critic, "_ask", return_value=ACCEPT) as ask:
        assert build.tested(tree, Turn(), spec()) == ""
        assert "latency <= 80 ms" in ask.call_args.args[0]["expected_invariants"]["T5"]["invariants"]
    assert not o().get("auto_repin_context") and o()["stage"] == "build"
    assert o()["repin_witness"]["models"][0]["sha256"] == NEW_SHA
    assert o()["repin_witness"]["case_outcomes"] == {"T5": "passed"}
    write(tree, "app.py", APP.replace("return amount", "return 0"))
    git(tree, "commit", "-am", "reproduce a second T5 failure")
    with patch.object(arbiter, "_ask") as ask:
        assert escalate(tree) is None
        ask.assert_not_called()
    card = stuck.proposal(spec())["card"]
    assert o()["stopped"]["reason"] == "proposal_decision" and card["reason_code"] == "budget_exhausted"
    assert "문제가 남아" in card["problem_plain"] and cards.timeline(spec())["auto_co_evolutions"][0]["targets"] == ["T5"]
    with patch.object(tell, "start") as start:
        cards.decide("budget", cards.ProposalDecision(ts=card["escalation_ts"], card_id=card["card_id"], option_id="opt_1"))
        start.assert_called_once()
    assert not o().get("co_evolution_budget") and not o().get("proposal_card")
    assert tell.rewritten("budget")[0] == "tests" and not o().get("stopped")
