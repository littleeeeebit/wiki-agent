"""Owner decisions bind the displayed card, lane and escalation."""

# ruff: noqa: F811 -- pytest injects the imported fixture by name

import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from main import oneshot, oneshot_build as build, oneshot_confirm as confirm, oneshot_proposal_card as cards
from main import oneshot_research, oneshot_spec, oneshot_stuck as stuck, oneshot_tell as tell
from oneshot_fixtures import o, spec
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_proposal_arbiter import ENTRY, MODELS, proposal
from test_oneshot_spec import fenced, world  # noqa: F401
from test_oneshot_tell import at

URL = "/api/oneshot/spec/budget/"


def entry(scope="fixtures", *, bad=""):
    option = {"action_scope": scope, "label": bad or "정확도 유지", "summary": "기존 결과를 유지합니다.",
              "tradeoff": "계산에 더 오래 걸릴 수 있습니다.", "instruction": "정확도를 유지하세요."}
    decision = {"decision": "escalate_owner", "reason_code": "tradeoff", "tradeoff_summary": bad or "처리 시간이 늘어납니다.",
                "options": [option, {**option, "label": "기준 유지", "action_scope": "keep_strict"}]}
    return {**ENTRY, "ts": time.time(), "answer": {"kind": "person", "proposed": "spec-update",
                                                  "value": proposal(), "arbiter": decision}}


def hold(scope="fixtures"):
    at("build", working="build", models=MODELS, slice_started_at=time.time() - 5722,
       co_evolution_budget={"slice_total": 3}, tests_head="b" * 40)
    assert cards.hold(spec(), [entry(scope)])
    card = o()["proposal_card"]
    assert stuck.proposal(spec())["card"] == card
    return card


@pytest.fixture
def client(world):
    app = FastAPI()
    for component in (cards, oneshot_spec, stuck, tell, oneshot_research):
        app.include_router(component.router)
    with TestClient(app) as http:
        yield http


def test_proposal_card_rejects_code_jargon_via_shared_banned_patterns(world):
    at("build")
    for bad in ("vision_model_quantized.onnx", "session._model_path", "enable_cpu_mem_arena", "--flag",
                "/api/x", "`code`", "getModel", "a.gguf", "b.ckpt", "x.bin", "a.pth", "a.npz", "테스트.py를"):
        card = cards.build_card(spec(), entry(bad=bad))
        cards._checked(card, card)
        assert bad not in card["problem_plain"] and bad not in card["options"][0]["label"]
        assert not any(p.search(confirm.clean_plain(bad)) for p in confirm.BANNED.values())
        for key in cards.FIELDS:
            with pytest.raises(ValueError):
                cards._checked({**card, key: bad}, card)
        for key in cards.OPTION:
            with pytest.raises(ValueError):
                cards._checked({**card, "options": [{**opt, key: bad} for opt in card["options"]]}, card)


def test_proposal_decision_stop_blocks_generic_resume_and_side_channels(client):
    card = hold()
    assert o()["stopped"]["reason"] == "proposal_decision"
    for route, body in (("resume", {}), ("tell", {"text": "새 요청"}), ("research", {"text": "자료 조사"}),
                        ("proposal/apply", {"ts": card["escalation_ts"], "text": "계속"})):
        assert client.post(URL + route, json=body).status_code == 409, route
        assert o()["proposal_card"] == card


@pytest.mark.parametrize("scope", ["fixtures", "plan", "design", "timing", "keep_strict", "custom", "note"])
def test_proposal_decide_endpoint_validates_card_id_ts_and_routes_each_action_scope(client, scope):
    card = hold("plan" if scope in ("note", "custom") else scope)
    body = {"card_id": card["card_id"], "ts": card["escalation_ts"], "option_id": "opt_1"}
    post = lambda **more: client.post(URL + "proposal/decide", json={**body, **more})  # noqa: E731
    assert post(card_id="stale").status_code == post(ts=123).status_code == 409
    assert post(option_id="missing").status_code == post(option_id="custom", note="  ").status_code == 400
    assert post(note="x" * (tell.MAX_TELL + 1)).status_code == 400
    note = "속도 조건을 유지하세요." if scope in ("note", "custom") else ""
    with patch.object(tell, "start") as start, patch.object(build, "send") as send, \
            patch.object(stuck, "timing_binding", return_value=("\n검사 회차", {"test": "T5"})) as bind:
        response = post(option_id="custom" if scope == "custom" else "opt_1", note=note)
        assert response.status_code == 200, response.text[:300]
        assert post().status_code == 409
    assert not o().get("proposal_card") and not o().get("stopped") and not o().get("co_evolution_budget")
    assert time.time() - o()["slice_started_at"] < 60
    assert spec()["escalations"][-1]["owner_decision"]["note"] == note
    if scope == "keep_strict":
        assert send.call_args.args[:2] == ("budget", "build") and o()["rrsi"]["forbidden_paths"]
        start.assert_not_called()
        return
    start.assert_called_once()
    word = o()["tell_pending"][-1]
    assert bool(word.get("plan_only")) == (scope == "plan")
    assert bool(word.get("contract")) == (scope != "plan")
    assert bool(word.get("fixtures_only")) == (scope == "fixtures")
    assert bool(word.get("binding")) == bind.called == (scope == "timing")
    assert note in word["text"]


def test_stored_plan_card_rejects_stale_timing_and_dispatches_original_plan(world):
    at("build", models=MODELS, tests_head="b" * 40)
    record = entry()
    value = record["answer"]["value"] = proposal(scope="plan")
    options = record["answer"]["arbiter"]["options"]
    options.insert(0, {**options[0], "action_scope": "timing", "instruction": "검사 시점을 바꾸세요."})
    assert cards.hold(spec(), [record])
    stored = o()["proposal_card"]
    stale, *valid = stored["options"]
    shown = stuck.proposal(spec())["card"]
    assert shown["options"][:-1] == valid
    plan = shown["options"][-1]
    assert plan["action_scope"] == "plan" and plan["id"] not in {x["id"] for x in stored["options"]}
    body = cards.ProposalDecision(card_id=shown["card_id"], ts=shown["escalation_ts"], option_id=stale["id"])
    with pytest.raises(HTTPException) as error:
        cards.decide("budget", body)
    assert error.value.status_code == 400 and o()["proposal_card"] == stored
    assert "owner_decision" not in spec()["escalations"][-1]
    body.option_id = plan["id"]
    with patch.object(tell, "start") as start:
        cards.decide("budget", body)
    start.assert_called_once()
    word = o()["tell_pending"][-1]
    assert word["plan_only"] and word["text"] == stuck.word(spec(), value)
    assert not any(word.get(key) for key in ("contract", "fixtures_only", "binding"))
    assert spec()["escalations"][-1]["owner_decision"]["option_id"] == plan["id"]


def test_background_polish_respects_stop_and_charges_spend_idempotently(world):
    card = hold()
    store = oneshot_spec.store("budget")
    revised = {**card, "title": "우선할 기준을 정해 주세요",
               "options": [{**opt, "instruction": "untrusted"} for opt in card["options"]]}
    good = fenced("oneshot-proposal-card", revised)
    with patch.object(oneshot, "ask", return_value=(good, {"cost_usd": 0.01}, False)) as ask:
        cards._polish(store, card)
        cards._polish(store, card)
        ask.assert_called_once()
    assert o()["spend"]["calls"] == 1 and o()["proposal_card"]["plain_status"] == "ready"
    assert o()["proposal_card"]["options"][0]["instruction"] == card["options"][0]["instruction"]
    card = hold()
    with patch.object(oneshot, "ask", return_value=("invalid", {"cost_usd": 0.01}, False)):
        cards._polish(store, card)
    assert o()["proposal_card"]["plain_status"] == "fallback" and o()["spend"]["calls"] == 2
    for new in (None, {**card, "card_id": "another"}):
        card = hold()

        def replace(*args):
            store.put(proposal_card=new)
            return good, {"cost_usd": 0.01}, False

        with patch.object(oneshot, "ask", side_effect=replace):
            cards._polish(store, card)
        assert o()["proposal_card"] == new
    card = hold()
    with patch.object(oneshot.runtime.stopping, "is_set", return_value=True), patch.object(oneshot, "ask") as ask:
        cards._polish(store, card)
        ask.assert_not_called()
    assert o()["proposal_card"]["plain_status"] == "fallback"
