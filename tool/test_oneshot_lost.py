"""Plan 21c: a turn that failed because its provider is gone stops as `provider`, and the stop card offers the
models of the provider still logged in, the deep search's among them only when it ran on the one lost."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from main import oneshot, oneshot_escalate, oneshot_lost, oneshot_spec, oneshot_switch
from test_main import no_machine_settings  # noqa: F401 — isolate the spec store per test
from test_oneshot_spec import o, world  # noqa: F401 — `world` is the temporary worktree's fixture
from test_oneshot_switch import BEFORE, logins  # noqa: F401 — `logins` fakes each CLI's login check

# What each CLI said to a turn with no login, read on 2026-12-03 with empty config folders (Claude Code 2.1.334,
# Codex 0.172 through `app-server` and through `exec`).
CLAUDE_OUT = "Not logged in · Please run /login"
CODEX_OUT = ("unexpected status 401 Unauthorized: Missing bearer or basic authentication in header, url: "
             "https://api.openai.com/v1/responses, cf-ray: a63d726d7eaef79e-ICN, request id: req_e1382b1778654440b5ca1a1305520521")


@pytest.fixture(autouse=True)
def fresh_logins():
    oneshot_switch._logins.clear()   # each test's own `logins`, never a cached answer from another
    yield
    oneshot_switch._logins.clear()


# A turn Claude refused fails with its notice first and the model's answer after it (`ChatSession._drain`).
REFUSED = ("A response was blocked by our safety systems (stop_reason: refusal); the turn went on without it.\n\n"
           f"The app's login test failed: {CODEX_OUT}. {CLAUDE_OUT}")


@pytest.mark.parametrize("said, who", [(CLAUDE_OUT, "claude"), (CODEX_OUT, "codex"), (REFUSED, None),
                                       ("Selected model is at capacity.", None), ("완료된 답이 없다", None)])
def test_only_a_clis_own_logged_out_words_name_a_lost_provider(said, who):
    assert oneshot_lost.lost(said) == who
    assert oneshot_lost.reason(said) == ({"reason": "provider", "provider": who} if who else {"reason": "block"})


def test_views_read_at_once_wait_on_one_login_check(logins):  # noqa: F811
    import threading
    asked, gate, entered = [], threading.Event(), {"codex": threading.Event(), "claude": threading.Event()}

    def slow(who):
        asked.append(who)
        entered[who].set()
        gate.wait(5)
        return True

    with patch.object(oneshot_switch.setup_chat, "logged_in", slow):
        readers = [threading.Thread(target=oneshot_switch.logged_in, args=("codex",)) for _ in range(3)]
        for reader in readers:
            reader.start()
        assert entered["codex"].wait(5)
        # Another provider's check never waits behind it: it starts while Codex's is still held.
        claude = threading.Thread(target=oneshot_switch.logged_in, args=("claude",))
        claude.start()
        assert entered["claude"].wait(5)
        gate.set()
        for reader in [*readers, claude]:
            reader.join(5)
    assert asked == ["codex", "claude"]


def failing(said: str):
    def ask(store, role, system, text, where=None, images=(), tools=None, hide=None, halt=None):
        raise oneshot.Failed(said, {})
    return patch.object(oneshot, "ask", ask)


def test_a_turn_a_logged_out_cli_refused_stops_as_provider_and_another_failure_as_block(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE})
    store = oneshot_spec.store("budget")
    with failing(CLAUDE_OUT):
        assert oneshot.turned(store, "spec", "system", "text", "spec", lambda v: v) is None
    assert o()["stopped"]["reason"] == "provider" and o()["stopped"]["provider"] == "claude"
    assert CLAUDE_OUT in o()["stopped"]["detail"]
    with failing("Selected model is at capacity."):
        oneshot.turned(store, "spec", "system", "text", "spec", lambda v: v)
    assert o()["stopped"]["reason"] == "block" and "provider" not in o()["stopped"]


def test_a_lost_claude_offers_codex_for_its_roles_and_leaves_the_codex_deep_search_alone(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE})
    oneshot_spec.store("budget").stop(detail=CLAUDE_OUT, **oneshot_lost.reason(CLAUDE_OUT))
    logins["claude"] = False
    lost = oneshot_spec.view(oneshot_spec.spec_of("budget"))["lost"]
    # spec on Fable, build on Opus and the critic's default Opus are Claude's; review and the deep search are Codex's
    assert lost == {"provider": "claude", "roles": ["spec", "build", "critic"], "other": "codex",
                    "suggested": {g: {"model": "codex:gpt-6.2-sol", "effort": ""} for g in ("spec", "build", "critic")}}


def test_a_lost_codex_offers_opus_and_shows_the_deep_search_field(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE})
    oneshot_spec.store("budget").stop(detail=CODEX_OUT, **oneshot_lost.reason(CODEX_OUT))
    logins["codex"] = False
    lost = oneshot_spec.view(oneshot_spec.spec_of("budget"))["lost"]
    assert lost["roles"] == ["review", "research"] and lost["other"] == "claude"
    assert lost["suggested"] == {"review": {"model": "opus", "effort": ""}, "research": {"model": "opus", "effort": ""}}


def test_with_no_provider_logged_in_nothing_is_offered(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE})
    oneshot_spec.store("budget").stop(detail=CODEX_OUT, **oneshot_lost.reason(CODEX_OUT))
    logins["codex"] = logins["claude"] = False
    lost = oneshot_spec.view(oneshot_spec.spec_of("budget"))["lost"]
    assert lost["other"] is None and lost["suggested"] == {}
    oneshot_spec.store("budget").stop("block", "다른 이유")
    assert oneshot_spec.view(oneshot_spec.spec_of("budget"))["lost"] is None


def test_the_deep_search_model_set_on_the_card_is_the_runs_own_and_carries_no_handoff(world, logins):  # noqa: F811
    oneshot_spec.saved("budget", oneshot={"models": BEFORE})
    oneshot_spec.store("budget").stop(detail=CODEX_OUT, **oneshot_lost.reason(CODEX_OUT))
    opus = {"model": "opus", "effort": ""}
    oneshot_switch.switch_spec("budget", oneshot.Models(**{**BEFORE, "review": opus, "research": opus}))
    assert o()["models"]["research"] == opus and o()["switched"]["roles"] == ["review"]
    from main import oneshot_research   # registers the deep search's default
    assert oneshot.role_config("research", oneshot_research.store("budget")) == opus
    # Emptied alone, it is a change: nothing is kept and the deep search reads its settings as before.
    oneshot_switch.switch_spec("budget", oneshot.Models(**{**BEFORE, "review": opus}))
    assert "research" not in o()["models"] and o()["models"]["review"] == opus
    # Cleared to settings whose Codex default needs a model list that cannot be read: refused with why, kept as is.
    oneshot_switch.switch_spec("budget", oneshot.Models(**{**BEFORE, "review": opus, "research": opus}))
    with patch.object(oneshot_research, "settings", lambda: {"deep_model": "", "deep_effort": ""}), \
            patch.object(oneshot_research.channels, "codex_models", side_effect=RuntimeError("catalogue down")), \
            pytest.raises(oneshot_switch.HTTPException) as refused:
        oneshot_switch.switch_spec("budget", oneshot.Models(**{**BEFORE, "review": opus}))
    assert refused.value.status_code == 409 and "catalogue down" in refused.value.detail
    assert o()["models"]["research"] == opus


def test_an_auto_deep_search_whose_codex_was_lost_stops_the_run_as_provider(world, logins):  # noqa: F811
    auto = {"kind": "measure", "stop": "measure", "why": "같은 실패가 반복됐다", "stage": "measure"}
    oneshot_spec.saved("budget", oneshot={"models": BEFORE, "research": {"auto": auto, "state": "failed",
                                                                          "error": CODEX_OUT}})
    oneshot_escalate.resumed("budget")
    assert o()["stopped"]["reason"] == "provider" and o()["stopped"]["provider"] == "codex"
    oneshot_spec.saved("budget", oneshot={"research": {"auto": auto, "state": "failed", "error": "timeout"}})
    oneshot_escalate.resumed("budget")
    assert o()["stopped"]["reason"] == "measure"   # any other failure keeps the stop the search was asked for
