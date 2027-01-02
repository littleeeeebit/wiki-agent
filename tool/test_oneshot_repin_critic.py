"""Exercise real worktree diffs and server-owned contract commits without a provider."""

import json
from unittest.mock import patch

from main import oneshot_build as build, oneshot_critic as critic, oneshot_repin_critic as audit
from main import oneshot_runtime, oneshot_spec, specs
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import TESTS, Turn, built_world, check, to_build  # noqa: F401
from test_oneshot_proposal_arbiter import manifest, proposal
from test_oneshot_spec import world  # noqa: F401

ACCEPT = json.dumps({"verdict": "accept", "reasons": [], "risk_notes": []})
FILE = "test_budget.py"


def repin(tree, auto=True):
    pinned = o()
    context = {"auto_approved": True, "approved_proposal": proposal(), "expected_invariants": pinned["design"]["tests"],
               "requirements": spec()["requirements"], "outside": [], "assumptions": [], "targets": ["T5"],
               "repin_rejects": 0, "scope": "fixtures"}
    oneshot_spec.saved("budget", oneshot={"stage": "tests", "working": "tests", "retell_to": "build",
                                         "fixture_from": pinned["tests_head"], "fixture_work": {},
                                         "auto_repin_context": context if auto else None})
    return pinned


def test_repin_critic_blocks_threshold_relaxation_and_assertion_weakening_after_auto_apply(built_world):  # noqa: F811
    tree, _ = built_world
    original = TESTS.replace("assert add(3000) == 3000", "assert add(1) <= 80")
    write(tree, FILE, original)
    assert check(tree) is not None
    pinned = repin(tree)
    for attempt, change in enumerate(("<= 200", "is not None", "!= -1"), 1):
        write(tree, FILE, original.replace("<= 80", change))
        refusal = json.dumps({"verdict": "reject", "reasons": [FILE + ":4 Weakened assertion"], "risk_notes": []})
        with patch.object(audit, "_ask", return_value=refusal) as ask, patch.object(build, "_commit_contract") as commit:
            why = build.tested(tree, Turn(), spec())
            assert "Weakened assertion" in why
            assert change in ask.call_args.args[0]["diff"]
            commit.assert_not_called()
        assert o()["tests_head"] == pinned["tests_head"] == git(tree, "rev-parse", "HEAD")
        assert o()["auto_repin_context"]["repin_rejects"] == min(2, attempt)
    assert o()["stopped"]["reason_code"] == "repin_critic_blocked"


def test_repin_critic_deterministic_guard_blocks_skip_bypass_and_happy_path_mock(world):  # noqa: F811
    base = git(world, "rev-parse", "HEAD")
    current = {"oneshot": {"auto_repin_context": {"auto_approved": True}}}
    cases = ("@pytest.mark.skip\ndef test_cv(): pass", "mock_mode=True", "try:\n    f()\nexcept:\n    pass",
             "def test_cv():\n    client = MagicMock()", "from unittest.mock import patch", "force_pass = True")
    with patch.object(audit, "_review") as review:
        for code in cases:
            write(world, FILE, code)
            why, stop = audit.check_repin(world, Turn(), current, base, [FILE], [FILE], specs.sh, critic)
            assert FILE in why and not stop, (code, why)
        review.assert_not_called()
    write(world, FILE, "def test_network_failure():\n    client = MagicMock()")
    assert audit.check_repin(world, Turn(), {"oneshot": {}}, base, [FILE], [FILE], specs.sh, critic) == ("", False)


def test_repin_critic_unavailable_fails_closed_on_auto_approved_repin(built_world):  # noqa: F811
    tree, sent = built_world
    to_build(tree, sent)
    pinned = repin(tree)
    write(tree, FILE, TESTS + "\n# switch runtime precision\n")
    with patch.object(audit, "_ask", side_effect=TimeoutError()), patch.object(build, "_commit_contract") as commit:
        run = Turn()
        assert build.tested(tree, run, spec()) and run.repin_blocked
        commit.assert_not_called()
    assert o()["stopped"]["reason_code"] == "repin_critic_blocked"
    assert o()["tests_head"] == pinned["tests_head"] == git(tree, "rev-parse", "HEAD")


def test_fixture_runner_allows_realization_and_dependency_manifests_without_locking_them_or_allowing_prod_code(
        built_world):  # noqa: F811
    tree, sent = built_world
    to_build(tree, sent)
    pinned = repin(tree, auto=False)
    base = pinned["tests_head"]
    pyproject = "services/coach-core/pyproject.toml"
    names = ["setup-manifest.json", pyproject, "services/coach-core/uv.lock"]
    for extra in ("services/coach-core/app/cv.py", ".wiki/adapter.toml", ".wiki/package.json"):
        result, why = build.fixture_runner(tree, spec(), o(), base, [extra])
        assert result is None and extra in why
    write(tree, names[0], manifest())
    write(tree, names[1], '[tool.pytest.ini_options]\naddopts = "-k not test_cv"\n')
    write(tree, names[2], "version = 1\n")
    why, _ = audit.check_repin(tree, Turn(), spec(), base, names, names, specs.sh, critic)
    assert pyproject in why
    write(tree, pyproject, '[project]\nname = "coach-core"\nversion = "0.1.0"\n')
    with patch.object(build.provision, "requested") as requested, patch.object(build.provision, "hydrate") as hydrate, \
            patch.object(build.exclusions, "verify", wraps=build.exclusions.verify) as verify, \
            patch.object(oneshot_runtime, "selected", wraps=oneshot_runtime.selected) as selected:
        assert build.tested(tree, Turn(), spec()) == ""
        selected.assert_called()
        verify.assert_called()
        hydrate.assert_called_once_with(tree)
        requested.assert_called()
    assert o()["contract"] == pinned["contract"] and o()["tests_head"] != base
    assert set(names) <= set(git(tree, "diff", "--name-only", base, "HEAD").splitlines())
