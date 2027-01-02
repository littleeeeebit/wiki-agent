"""The owner speaks to a run while it is built (`docs/plans/oneshot/14-owner-speaks-mid-build.md`)."""

import copy
import hashlib
import json
import os
import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from main import oneshot, oneshot_build, oneshot_sheet as sheet, oneshot_spec, oneshot_tell, specs
from oneshot_fixtures import o
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import DESIGN, GLOSSARY, REQS, fenced, world  # noqa: F401 — `world` is a fixture


def test_method_choice_on_rewrite_and_short_repair():
    design = oneshot_tell.rewrite_system(["android", "desktop"], {"stage": "build"})
    repair = oneshot_build.scoped_turn("build", {}, "Same failure on real inputs.")
    assert design.count("assumptions.why/rejected") == repair.count(oneshot.BUILD_METHOD) == 1
    assert design.count("Never repeat inference") == repair.count("Never repeat inference") == 1
    assert "oneshot-removed" in design and repair.endswith("Same failure on real inputs.")


def at(stage: str, **more) -> None:
    for claim in oneshot_tell._claimed.values():   # the fixture's stand-in start runs no worker to take its hold
        claim["held"] and claim["held"]()
    oneshot_tell._claimed.clear()
    oneshot_spec.saved("budget", requirements=REQS, oneshot={
        "glossary": GLOSSARY, "stage": stage, "design": sheet.parsed(DESIGN), "design_head": "d" * 40, "working": None,
        **more})
    tree = str(specs.load("budget", oneshot.BRANCH)["worktree"])
    oneshot_build.Turn.alive.discard(LIVE[0])
    if token := (more.get("inflight") or {}).get("turn"):   # a turn in flight is one still ending in the tree: its
        oneshot_tell.work._runs[tree] = MagicMock(spec=oneshot_build.Turn, over=False, done=True, repo="budget",
                                                  wake=threading.Lock(), halt=threading.Event())   # run is done, its
        oneshot_build.Turn.alive.add(token)   # marks not cleared yet
        LIVE[0] = token
    else:
        oneshot_tell.work._runs.pop(tree, None)


LIVE = [""]   # the stand-in turn `at` keeps alive


def say(text: str) -> dict:
    return oneshot_tell.tell("budget", oneshot_tell.Tell(text=text))


def test_the_owners_words_wait_for_the_next_step_from_the_first_build_turn_to_r3(world):  # noqa: F811 — the imported fixture, requested by name
    for stage in ("design", "pr"):   # the design talk and R1 take the words before; the pull request is published after
        at(stage)
        with pytest.raises(HTTPException) as refused:
            say("모델을 바꿔")
        assert refused.value.status_code == 409
    at("build", working="build")   # a build turn the server holds, none attached here: the words wait
    say("  번역 모델을 더 큰 것으로 바꿔  ")
    assert [{k: w[k] for k in ("text", "stage")} for w in o()["tell_pending"]] == [
        {"text": "번역 모델을 더 큰 것으로 바꿔", "stage": "build"}]
    assert o()["told"][0]["into_turn"] is False and o()["working"] == "build"   # nothing else started while it runs
    store = oneshot_spec.store("budget")
    assert not oneshot_tell.diverted(store, "retell")
    assert oneshot.diverted(store, "measure") and o()["working"] == "retell"   # the next step turns aside first
    at("board", tell_pending=[{"text": "더 크게", "stage": "r2"}])   # said while the screens are designed: they wait
    assert not oneshot.diverted(store, "frontend")
    at("split", tell_pending=[{"text": "더 크게", "stage": "review"}])   # said in the backend's review: taken in first
    assert oneshot.diverted(store, "split") and o()["working"] == "retell"
    at("pr", tell_pending=[{"text": "더 크게", "stage": "r3"}])   # said at R3: never published past
    assert oneshot.diverted(store, "pr")
    at("measure")
    say("소리를 줄여")   # an idle run takes them in at once
    assert o()["working"] == "retell"
    at("measure")
    with patch.object(oneshot_spec, "start", side_effect=HTTPException(503, "서버가 종료 중이다")):
        say("소리를 줄여")   # a start refused stops the run with its reason: no `working` is left without a worker
    assert o()["working"] is None and o()["stopped"]["reason"] == "block"
    at("build", working="retell", stopped=None, tell_pending=[{"text": "더 크게", "stage": "build"}])
    with patch.object(oneshot_spec, "start", side_effect=HTTPException(409, "이미 돌고 있다")):
        assert oneshot.diverted(store, "build")   # a turn's handoff meets the rewrite running: it is left alone
    assert o()["working"] == "retell" and not o().get("stopped")


def retold(made, reqs, stage="build", tests_head="t" * 40, during=None, committed="h" * 40, pending=None, **more):
    at(stage, tests_head=tests_head, tell_pending=pending or [{"text": "번역 모델을 바꿔", "stage": stage}], attempts=3,
       working="retell", **more)
    sent, recorded, asked = [], [], []

    def turned(store, role, prompt, text, *a, **k):
        asked.append({**oneshot.role_config(role, store), "text": text})
        if during:
            say(during)
        return made, reqs, GLOSSARY, []
    with patch.object(oneshot, "turned", turned), patch.object(oneshot_spec, "design_text", lambda spec: ""), \
         patch.object(oneshot_spec, "design_committed",
                      lambda repo, message, spec: recorded.append(spec["requirements"]) or committed), \
         patch.object(oneshot_build, "send", lambda *a, held: sent.append(a) or held()), \
         patch.object(oneshot_build, "tests_text", lambda spec: "TESTS"), \
         patch.object(oneshot_build, "build_text", lambda spec: "BUILD"):
        oneshot_tell.retell("budget")
    return sent, recorded, asked


def changed_reqs() -> list:
    reqs = copy.deepcopy(REQS)
    reqs[0]["text"] += " 번역은 더 큰 모델로 한다."
    return reqs


@pytest.mark.usefixtures("world")
def test_contract_rewrite_adds_shared_provider_keys_to_the_running_sheet(monkeypatch):
    from main import oneshot_needs as needs

    values = {}
    monkeypatch.setattr(needs.release, "secret_read", values.get)
    monkeypatch.setattr(needs.release, "secret_write", values.__setitem__)
    monkeypatch.setattr(needs, "kept", lambda repo: [])
    at("measure", working="retell", dev_ui_repair=dict(source="dev_ui", chapter_id="parse"),
       tell_pending=[{"text": "Add both providers", "stage": "measure", "contract": True}])
    first = {"id": "N8", "kind": "secret", "env": "OPENAI_API_KEY", "what": "OpenAI"}
    second = {"id": "N9", "kind": "secret", "env": "GEMINI_API_KEY", "what": "Gemini"}
    call = {"id": "X4", "target": "Embeddings", "does": "embed", "failure": "stop", "depends_on": ["R1", "P1"],
            "needs": [first]}
    delta = fenced("oneshot-outside", [call, {**call, "id": "X10", "target": "Evaluation", "needs": [first, second]}])
    monkeypatch.setattr(oneshot, "turned", lambda store, role, system, text, names, check, *a, **kw: check(delta, 1))
    monkeypatch.setattr(oneshot_spec, "design_committed", lambda *a: "d" * 40)
    assert oneshot_tell.rewritten("budget")[0] == "tests"
    assert o()["dev_ui_repair"] is None
    view = oneshot_spec.status("budget")
    assert [(n["id"], n["calls"], n["given"]) for n in view["needs"]] == [
        ("N8", ["X4", "X10"], False), ("N9", ["X10"], False)]
    inherited = {key: "host" for key in ("OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")}
    assert not needs.gate_env(oneshot_spec.spec_of("budget"), inherited)
    for nid, value in [("N8", "synthetic-openai"), ("N9", "synthetic-gemini"), ("N8", "replacement-openai")]:
        view = needs.give("budget", nid, needs.Given(value=value, source=view["brief"]["source"]))
        assert value not in json.dumps(view)
    spec = oneshot_spec.spec_of("budget")
    assert not needs.unready(spec)
    env, hide = needs.agent(spec)
    assert all(env[key] is None for key in inherited)
    gate = needs.gate_env(spec, inherited)
    assert gate == {"OPENAI_API_KEY": "replacement-openai", "GEMINI_API_KEY": "synthetic-gemini"}
    assert needs.given_in(spec, gate) == {**gate, "GOOGLE_API_KEY": None}
    assert hide == {"replacement-openai": "[N8]", "synthetic-gemini": "[N9]"}


@pytest.mark.usefixtures("world")
def test_design_review_reenters_for_new_evidence_and_requires_input_for_a_repeat(monkeypatch):
    from main import oneshot_stuck
    store = oneshot_spec.store("budget")
    at("build", retold=[{"review_key": "first", "changed": ["R1"], "words": ["first review"]}])
    starts = []
    monkeypatch.setattr(oneshot_tell, "start", lambda store: starts.append(store.key))
    oneshot_stuck.reconsider("budget", store, "build", "second failure", "second")
    pending = o()["tell_pending"]
    assert starts == ["spec:budget"] and "second failure" in pending[0]["text"]
    sent, recorded, _ = retold(sheet.parsed(DESIGN), changed_reqs(), pending=pending)
    assert recorded and sent == [("budget", "tests", "TESTS")]
    # The same fault on a changed design gets a new review. With no further change, replay costs no build.
    at("build", design=sheet.parsed(DESIGN))
    oneshot_spec.saved("budget", requirements=changed_reqs())
    oneshot_stuck.reconsider("budget", store, "build", "second failure", "second")
    second = o()["tell_pending"]
    assert len(starts) == 2 and second[0]["review_key"] != pending[0]["review_key"]
    sent, recorded, _ = retold(sheet.parsed(DESIGN), REQS, pending=second)
    assert not sent and not recorded and o()["stopped"]["reason"] == "design_input"
    oneshot_spec.saved("budget", requirements=changed_reqs())
    oneshot_stuck.reconsider("budget", store, "build", "second failure", "second")
    assert o()["stopped"]["reason"] == "design_input" and len(starts) == 2
    key = o()["stopped"]["review_key"]
    kept = oneshot_stuck.design_review("budget", oneshot_stuck.ReviewDecision(key=key, keep=True))
    assert kept["stopped"]["reason"] == "result_kept" and not kept["design_review"]
    assert oneshot_spec.resume("budget")["stopped"] == kept["stopped"]


def test_work_turn_uses_bounded_recent_design_context_without_changing_audit():
    history = [{"words": [f"old-{i}: " + "x" * 4000], "changed": ["M4"]} for i in range(40)]
    history.append({"words": ["maintenance instruction"], "scope": "maintenance"})
    state = {"retold": history}
    before = json.dumps(state)
    prompt = oneshot_tell.told(state, "BUILD")
    assert len(prompt) < oneshot_tell.MAX_HISTORY
    assert "old-39" in prompt and "old-36" not in prompt and "maintenance instruction" not in prompt
    assert "docs/design/" in prompt and json.dumps(state) == before
    state["retold"][-2]["words"] = ["x" * (oneshot_tell.MAX_HISTORY + 1)]
    assert len(oneshot_tell.told(state, "BUILD")) < oneshot_tell.MAX_HISTORY


def test_a_retold_design_is_committed_then_recorded_and_built_on_from_the_code_there_is(world):  # noqa: F811 — the imported fixture, requested by name
    sent, recorded, asked = retold(sheet.parsed(DESIGN), changed_reqs(), during="그리고 소리도 줄여",
                                   design_author={"model": "author-model", "effort": "high"})
    assert asked[0]["model"] == "author-model"   # the model that wrote the design rewrites it
    assert "Measurement progress:" in asked[0]["text"] and "after_measure" in asked[0]["text"]
    assert recorded[0][0]["text"].endswith("더 큰 모델로 한다.") and sent == [("budget", "tests", "TESTS")]
    assert o()["stage"] == "tests" and o()["retell_to"] == "build" and o()["design_head"] == "h" * 40
    assert o()["attempts"] == 0 and o()["retold"][0]["changed"] and o()["retold"][0]["words"] == ["번역 모델을 바꿔"]
    assert [w["text"] for w in o()["tell_pending"]] == ["그리고 소리도 줄여"]   # said during the turn: next
    assert specs.load("budget", oneshot.BRANCH)["requirements"][0]["text"].endswith("더 큰 모델로 한다.")


@pytest.mark.usefixtures("world")
def test_review_can_request_a_specific_input_and_deliver_the_answer_to_the_designer(monkeypatch):
    question = "다른 화자가 겹치지 않는 발화의 파일과 구간을 알려 주세요."
    word = {"review_key": "audio", "stage": "build", "text": "reconsider the rejected reference"}
    at("build", working="retell", tell_pending=[word])

    def ask(store, role, system, text, names, check, *args, **kwargs):
        assert "oneshot-input" in names
        return check('''```oneshot-input
"다른 화자가 겹치지 않는 발화의 파일과 구간을 알려 주세요."
```''', 0)

    monkeypatch.setattr(oneshot, "turned", ask)
    assert oneshot_tell.rewritten("budget") is None
    assert o()["stopped"]["detail"] == question and not o()["tell_pending"]
    monkeypatch.setattr(oneshot_tell, "start", lambda store: None)
    say("second.wav 20–24초")
    pending = o()["tell_pending"][0]
    assert pending["review_key"] == "audio"
    assert oneshot_tell.spoken(pending)["answering"] == [{"question": question, "answer": "second.wav 20–24초"}]
    plan = "Verify the supplied interval and evaluate its identity and quality under the approved design."

    def accept_input(store, role, system, text, names, check, *args, **kwargs):
        assert "second.wav" in text and "oneshot-plan" in names
        return check(f'```oneshot-plan\n"{plan}"\n```', 0)

    monkeypatch.setattr(oneshot, "turned", accept_input)
    monkeypatch.setattr(oneshot_tell, "next_build", lambda spec: oneshot_tell.told(spec["oneshot"], "build"))
    oneshot_spec.store("budget").put(tests_head="t" * 40, working="retell", stopped=None)
    stage, prompt = oneshot_tell.rewritten("budget")
    assert stage == "build" and plan in prompt and not o()["tell_pending"]


CHOICE = {"question": "Which reference should be used?", "header": "Reference", "options": [
    {"label": "New clip", "note": "Needs another recording", "preview": "**Clean speech**"}, {"label": "Current clip"}]}


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("with_detail", [True, False])
@pytest.mark.parametrize("choices", [CHOICE, {"questions": [CHOICE, {**CHOICE, "question": "Which fallback?", "multi": True}]}])
def test_review_stores_choices_and_exposes_them_in_the_view(monkeypatch, with_detail, choices):
    at("build", working="retell", tell_pending=[{"text": "Review the reference", "stage": "build", "review_key": "audio"}])
    detail = "Choose a reference within the current budget."

    def ask(store, role, system, text, names, check, *args, **kwargs):
        assert {"oneshot-input", "choices"} <= set(names.split(","))
        assert all(s in text for s in ("choices JSON block", "at most three questions", "recommendation first", "free-text"))
        return check((fenced("oneshot-input", "  " + detail + "  ") if with_detail else "") + fenced("choices", choices), 0)

    monkeypatch.setattr(oneshot, "turned", ask)
    assert oneshot_tell.rewritten("budget") is None
    stopped = oneshot_spec.view(oneshot_spec.spec_of("budget"))["stopped"]
    assert stopped == o()["stopped"]
    assert stopped["reason"] == "design_input" and stopped["review_key"] == "audio" and stopped["choices"] == choices
    assert stopped["detail"] == (detail if with_detail else "\n".join(q["question"] for q in choices.get("questions", [choices])))
    assert not o()["tell_pending"] and o()["working"] is None


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("answered", [False, True])
def test_review_rejects_invalid_requests_and_mixed_design_blocks(monkeypatch, answered):
    word = {"text": "Review the reference", "stage": "build", "review_key": "audio"}
    if answered:
        word["asked"] = [{"question": "Which reference?", "answer": "New clip"}]
    at("build", working="retell", tell_pending=[word])
    invalid_choices = [None, [], {}, {"question": "Q", "options": []}, {**CHOICE, "header": 1}, {**CHOICE, "multi": "yes"},
        {**CHOICE, "options": [{"label": "A", "note": []}]}, {**CHOICE, "options": [{"label": "A", "preview": None}]},
        {"questions": [CHOICE] * 4}, {**CHOICE, "options": [{"label": " A "}, {"label": "A"}]},
        {**CHOICE, "multi": True, "options": [{"label": "A,B"}]}]
    invalid = [fenced("choices", value) for value in invalid_choices]
    invalid += [fenced("oneshot-input", value) + fenced("choices", CHOICE) for value in (None, [], "", "  ", "x" * 4001)]
    invalid += [fenced("oneshot-plan", value) for value in (None, "", "x" * 4001)]
    for request in (fenced("oneshot-input", "Explain"), fenced("choices", CHOICE),
                    fenced("oneshot-input", "Explain") + fenced("choices", CHOICE)):
        invalid.extend(request + fenced(name, value) for name, value in (
            ("oneshot-modules", []), ("oneshot-plan", "Continue"), ("oneshot-removed", [])))
    if not answered:
        invalid.append(fenced("oneshot-plan", "Continue"))

    def ask(store, role, system, text, names, check, *args, **kwargs):
        for final in invalid:
            with pytest.raises(ValueError):
                check(final, 0)
        return check(fenced("oneshot-input", "Supply a reference"), 0)

    monkeypatch.setattr(oneshot, "turned", ask)
    assert oneshot_tell.rewritten("budget") is None
    assert o()["stopped"]["detail"] == "Supply a reference" and "choices" not in o()["stopped"]


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("turn", ["audio", ""])
def test_design_input_click_answer_preserves_context_and_continues_review(monkeypatch, turn):
    detail = "The current reference overlaps another speaker; choose within the current budget."
    at("build", stopped={"state": "build", "reason": "design_input", "review_key": "audio", "detail": detail,
                         "choices": CHOICE}, tests_head="t" * 40)
    app = FastAPI()
    app.include_router(oneshot_tell.router)
    answers = [{**CHOICE, "answer": "New clip", "picked": [0]},
               {"question": "Any constraints?", "options": [{"label": "None"}], "answer": "Keep the budget", "picked": None}]
    with TestClient(app) as client:
        old = client.post("/api/oneshot/spec/budget/tell", json={"text": "New clip", "asked": answers, "turn": "old"})
        assert old.status_code == 409 and not o().get("tell_pending")
        response = client.post("/api/oneshot/spec/budget/tell", json={"text": "New clip", "asked": answers, "turn": turn})
        assert response.status_code == 200 and response.json()["working"] == "retell"
        pending = o()["tell_pending"][0]
        shown = [oneshot_tell.Asked(**answer).shown() for answer in answers]
        assert pending["asked"] == shown and pending["review_key"] == "audio" and pending["contract"] is True
        assert oneshot_tell.spoken(pending) == {"said": "New clip", "answering": shown, "context": detail}
        # A second window can still show the old form while the first answer waits for the worktree.
        oneshot_spec.store("budget").put(working=None, stopped={"state": "build", "reason": "design_input",
                                                               "review_key": "audio", "detail": detail})
        twice = client.post("/api/oneshot/spec/budget/tell", json={"text": "New clip", "asked": answers, "turn": turn})
        assert twice.status_code == 409 and len(o()["tell_pending"]) == 1

    def continue_review(store, role, system, text, names, check, *args, **kwargs):
        assert "oneshot-plan" in names and detail in text and "Clean speech" in text
        assert '"chosen": true' in text and '"typed": true' in text and "Keep the budget" in text
        return check(fenced("oneshot-plan", "Verify the new reference and continue."), 0)

    monkeypatch.setattr(oneshot, "turned", continue_review)
    monkeypatch.setattr(oneshot_tell, "next_build", lambda spec: "BUILD")
    oneshot_spec.store("budget").put(working="retell", stopped=None)
    assert oneshot_tell.rewritten("budget") == ("build", "BUILD")
    assert not o()["tell_pending"] and o()["retold"][-1]["plan"] == "Verify the new reference and continue."


def test_a_word_said_while_the_design_turn_runs_cuts_it_and_goes_into_this_design(world):  # noqa: F811 — the imported fixture, requested by name
    at("build", tests_head="t" * 40, tell_pending=[{"text": "번역 모델을 바꿔", "stage": "build"}], working="retell")
    asked, sent = [], []

    def turned(store, role, prompt, text, *a, halt, **k):
        asked.append(text)
        if len(asked) == 1:
            say("생방송 지연은 3분")   # the owner speaks while this turn runs
            assert halt.is_set()   # the turn is cut
            return oneshot.CUT
        assert not halt.is_set()
        return sheet.parsed(DESIGN), changed_reqs(), GLOSSARY, []
    with patch.object(oneshot, "turned", turned), patch.object(oneshot_spec, "design_text", lambda spec: ""), \
         patch.object(oneshot_spec, "design_committed", lambda repo, message, spec: "h" * 40), \
         patch.object(oneshot_build, "send", lambda *a, held: sent.append(a) or held()), \
         patch.object(oneshot_build, "tests_text", lambda spec: "TESTS"):
        oneshot_tell.retell("budget")
    assert len(asked) == 2 and "생방송 지연은 3분" not in asked[0]
    assert "번역 모델을 바꿔" in asked[1] and "생방송 지연은 3분" in asked[1]   # begun again with every word
    assert o()["retold"][-1]["words"] == ["번역 모델을 바꿔", "생방송 지연은 3분"] and not o()["tell_pending"]
    assert not o().get("stopped") and sent == [("budget", "tests", "TESTS")] and not oneshot_tell._cuts


def test_a_cut_turn_answers_cut_and_stops_nothing_and_the_server_stopping_still_stops(world):  # noqa: F811 — the imported fixture, requested by name
    store = oneshot_spec.store("budget")
    at("build", working="retell")

    def ask(store, role, system, text, where, images, halt):
        assert halt.wait(5)   # the turn runs until it is cut
        raise oneshot.Failed("멈췄다", {})
    halt = threading.Event()
    threading.Timer(0.1, halt.set).start()
    with patch.object(oneshot, "ask", ask):
        assert oneshot.turned(store, "design", "", "T", "a,b", lambda *a: None, halt=halt) is oneshot.CUT
    assert not o().get("stopped") and not o().get("inflight")
    chat, halt, ended = MagicMock(), threading.Event(), threading.Event()
    with patch.object(oneshot.runtime, "stopping", threading.Event()) as stopping:
        stopping.set()
        oneshot.cutter(chat, halt, ended)   # the server stopping ends a turn that has its own halt
    assert halt.is_set() and chat.stop.call_args[0][0] is halt


def cut_turn(tmp_path, chat=None, check=lambda value, _: value, halt=None, **config):
    """`turned` on a stand-in store and session, the way a rewrite runs it: `(answer, spend)`."""

    state = {"stage": "build", "working": "retell"}
    store = oneshot.Store("fixture", lambda: state, lambda **v: state.update(v), "stage", tmp_path, lambda _: True)
    with patch.object(oneshot, "role_config", return_value={"model": "claude-fixture", "effort": "", **config}), \
         patch.object(oneshot.runtime, "stopping", threading.Event()), \
         patch.object(oneshot, "ChatSession", chat) if chat else patch.object(oneshot, "CUT", oneshot.CUT):
        got = oneshot.turned(store, "design", "", "rewrite", "a,b", check, halt=halt)
    return got, state.get("spend") or {}


def session(say, close=lambda: None):
    """A stand-in `ChatSession` whose turn yields `say()`'s events."""

    return type("Chat", (), {"is_codex": False, "__init__": lambda self, *a, **k: None,
                             "say": lambda self, *a: say(), "close": lambda self: close()})


def test_an_answer_a_word_meets_while_its_session_closes_stands(tmp_path):
    from agent.chat_events import Event
    halt = threading.Event()
    answer = session(lambda: iter([Event("done", "valid design", {"cost_usd": 0.25})]), halt.set)   # spoken at close
    got, spend = cut_turn(tmp_path, answer, halt=halt)
    assert got == "valid design" and spend["usd"] == 0.25   # kept: the word waits for the next rewrite


def test_what_a_cut_turn_wrote_is_kept_yet_the_restart_writes_afresh_with_the_new_words(tmp_path):
    # Merged with #467/#470: the cut copy is listed, so `adopted` never has the model continue the old words' answer.
    halt, asked = threading.Event(), []
    state = {"stage": "build", "working": "retell"}
    store = oneshot.Store("fixture", lambda: state, lambda **v: state.update(v), "stage", tmp_path, lambda _: True)

    def ask(store, role, system, text, *a, **k):
        asked.append(text)
        if len(asked) == 1:
            halt.set()   # the owner speaks while the first answer streams
            raise oneshot.Failed("멈췄다", {"streamed": "```oneshot-modules\n[half of the old answer"})
        return "new design", {"cost_usd": 0.1}, False
    with patch.object(oneshot, "role_config", return_value={"model": "claude-fixture", "effort": ""}), \
         patch.object(oneshot.runtime, "stopping", threading.Event()), patch.object(oneshot, "ask", ask):
        assert oneshot.turned(store, "design", "", "old words", "a,b", lambda v, _: v, halt=halt) is oneshot.CUT
        assert oneshot.turned(store, "design", "", "old and new words", "a,b", lambda v, _: v) == "new design"
    assert asked == ["old words", "old and new words"]   # written afresh, never "continue from" the old one
    saved = state["answers_saved"]
    assert [s["reason"] for s in saved] == ["cut by the owner's new words"] and not state.get("pending_answer")
    assert "half of the old answer" in Path(saved[0]["streamed"]).read_text(encoding="utf-8")   # kept on disk
    assert Path(saved[0]["streamed"]).name.startswith("owner-cut-refused-design-")   # unlisted, `adopted` would still skip it


@pytest.mark.parametrize("provider_failed", [False, True])
def test_a_word_said_while_the_answer_is_kept_restarts_the_rewrite(tmp_path, provider_failed):
    # R9: the owner speaks while the refused or failed answer is being saved; the rewrite still starts over.
    from agent.chat_events import Event
    halt, keep = threading.Event(), oneshot.answer_kept

    def say():
        if provider_failed:
            yield Event("delta", "partial old design")
            yield Event("error", "provider failed")
        else:
            yield Event("done", "malformed old design", {"cost_usd": 0.25})

    def keep_as_owner_speaks(*a, **k):
        halt.set()
        return keep(*a, **k)

    def reject(*a):
        raise ValueError("missing design block")
    with patch.object(oneshot, "answer_kept", keep_as_owner_speaks):
        got, _ = cut_turn(tmp_path, session(say), check=reject, halt=halt)
    assert got is oneshot.CUT and not list(tmp_path.glob("refused-*")) and list(tmp_path.glob("owner-cut-refused-*"))


def test_a_late_answer_kept_only_as_final_as_the_server_stops_is_saved_to_resume(tmp_path):
    # R10 P1: no streamed copy beside the final one; `cut_short` takes the final one.
    from agent.chat_events import Event
    state, halt, stopping = {"stage": "build", "working": "retell"}, threading.Event(), threading.Event()
    store = oneshot.Store("fixture", lambda: state, lambda **v: state.update(v), "stage", tmp_path, lambda _: True)

    def say():
        stopping.set()
        halt.set()
        yield Event("done", "late design", {"cost_usd": 0.25})
    with patch.object(oneshot.runtime, "stopping", stopping), patch.object(oneshot, "ChatSession", session(say)), \
         patch.object(oneshot, "role_config", return_value={"model": "claude-fixture", "effort": ""}):
        assert oneshot.turned(store, "design", "", "rewrite", "a,b", lambda v, _: v, halt=halt) is None
    assert state["stopped"]["reason"] == "restart"
    assert Path(state["pending_answer"]["streamed"]).read_text(encoding="utf-8") == "late design"


def test_an_owner_cut_is_never_adopted_even_if_the_server_dies_before_it_is_listed(tmp_path):
    # R10 P2: the copy is named `owner-cut-…` as it is written, not renamed afterwards.
    state, halt = {"stage": "build", "working": "retell"}, threading.Event()
    store = oneshot.Store("fixture", lambda: state, lambda **v: state.update(v), "stage", tmp_path, lambda _: True)

    def ask(*a, **k):
        halt.set()
        raise oneshot.Failed("멈췄다", {"streamed": "old partial design"})
    with patch.object(oneshot.runtime, "stopping", threading.Event()), patch.object(oneshot, "ask", ask), \
         patch.object(oneshot, "owner_cut", side_effect=SystemExit), \
         patch.object(oneshot, "role_config", return_value={"model": "claude-fixture", "effort": ""}):
        with pytest.raises(SystemExit):
            oneshot.turned(store, "design", "", "old words", "a,b", lambda v, _: v, halt=halt)
    assert oneshot.adopted(store, "design", "a,b", "old and new words") == {}


def test_an_owner_cut_left_unlisted_is_never_continued(tmp_path):
    # R8 P2: the listing fails after the copy is written; the restart still writes afresh.
    state, halt, requests, failing = {"stage": "build", "working": "retell"}, threading.Event(), [], [True]

    def put(**fields):
        if failing[0] and "answers_saved" in fields:
            raise OSError("cannot save answer listing")
        state.update(fields)

    def ask(store, role, system, text, *a, **k):
        requests.append(text)
        if len(requests) == 1:
            halt.set()
            raise oneshot.Failed("멈췄다", {"streamed": "old partial answer"})
        return "new design", {}, False
    store = oneshot.Store("fixture", lambda: state, put, "stage", tmp_path, lambda _: True)
    with patch.object(oneshot.runtime, "stopping", threading.Event()), patch.object(oneshot, "ask", ask), \
         patch.object(oneshot, "role_config", return_value={"model": "claude-fixture", "effort": ""}):
        with pytest.raises(OSError, match="cannot save answer listing"):
            oneshot.turned(store, "design", "", "old words", "a,b", lambda v, _: v, halt=halt)
        failing[0] = False
        assert oneshot.turned(store, "design", "", "old and new words", "a,b", lambda v, _: v) == "new design"
    assert requests == ["old words", "old and new words"]


def test_a_turn_cut_before_it_is_sent_starts_nothing_and_charges_nothing(tmp_path):
    halt, calls = threading.Event(), []

    def ask(*a, **k):
        calls.append(a)
        return "refused design", {"cost_usd": 0.1}, False

    def check(*a):   # the owner speaks as the first answer is refused
        halt.set()
        raise ValueError("refused design")
    with patch.object(oneshot, "ask", ask):
        got, spend = cut_turn(tmp_path, check=check, halt=halt)
    assert got is oneshot.CUT and len(calls) == 1 and spend["calls"] == 1   # the retry never went out


def test_an_answer_that_comes_after_the_cut_is_none_and_its_call_is_charged(tmp_path):
    from agent.chat_events import Event
    halt = threading.Event()

    def late():
        halt.set()   # the owner spoke; the old turn's answer still arrives
        yield Event("done", "old design", {"cost_usd": 0.25})
    got, spend = cut_turn(tmp_path, session(late), halt=halt)
    assert got is oneshot.CUT and spend["calls"] == 1 and spend["usd"] == 0.25
    assert any("old design" in p.read_text(encoding="utf-8") for p in tmp_path.glob("owner-cut-*.txt"))   # R8 P1: kept


def test_a_cut_after_the_attempts_check_but_before_the_send_charges_nothing(tmp_path):
    halt = threading.Event()

    def codex_role(*a):
        halt.set()   # the owner speaks between the attempt's check and the send
        return True
    with patch.object(oneshot, "codex_role", codex_role), patch.object(oneshot.ChatSession, "ensure"), \
         patch.object(oneshot.ChatSession, "_send") as sent:
        got, spend = cut_turn(tmp_path, halt=halt, model="codex:fixture")
    assert got is oneshot.CUT and not sent.called and not spend.get("calls")


def test_a_cut_while_codex_starts_charges_nothing(tmp_path):
    halt = threading.Event()

    def spawn(chat):   # the owner speaks before `initialize` is answered
        halt.set()
        chat._events.put({"type": "__closed__"})
    with patch.object(oneshot.ChatSession, "_spawn", spawn), \
         patch.object(oneshot.ChatSession, "_send", return_value=True) as sent:
        got, spend = cut_turn(tmp_path, halt=halt, model="codex:fixture")
    assert got is oneshot.CUT and "turn/start" not in [c.args[0]["method"] for c in sent.call_args_list]
    assert not spend.get("calls")


def test_a_retry_cut_while_it_works_keeps_the_reported_cost_and_its_own_unknown(tmp_path):
    from agent import chat_busy
    from agent.chat_events import Event
    from main import oneshot_profile
    halt, tries = threading.Event(), []

    def attempt(_):
        tries.append(1)
        if len(tries) == 1:
            yield Event("done", "at capacity", {"error": True, "cost_usd": 0.25})
            return
        yield Event("delta", "partial design from retry")
        halt.set()
        yield Event("error", "process closed")
    with patch.object(chat_busy, "WAITS", (0,)), patch.object(oneshot_profile, "estimate", return_value=0.01):
        got, spend = cut_turn(tmp_path, session(lambda: chat_busy.patiently(attempt, halt.is_set, lambda e: e)),
                              halt=halt)
    assert got is oneshot.CUT and spend["usd"] == 0.26 and spend["unknown"] == 1


def capacity_cut(tmp_path, attempts, cut_on_busy):
    """A design turn through the capacity retry: `attempts[n](halt)` yields attempt n's events, and
    `cut_on_busy(n)` cuts during the wait after attempt n. Estimates are 0.01."""
    from agent import chat_busy
    from main import oneshot_profile
    halt, tries = threading.Event(), []

    def attempt(_):
        tries.append(1)
        yield from attempts[len(tries) - 1](halt)

    def say():
        for event in chat_busy.patiently(attempt, halt.is_set, lambda event: event):
            if event.meta.get("tool") == "busy" and cut_on_busy(len(tries)):
                halt.set()
            yield event
    with patch.object(chat_busy, "WAITS", (0,)), patch.object(oneshot_profile, "estimate", return_value=0.01):
        return cut_turn(tmp_path, session(say), halt=halt)


def full(price):
    from agent.chat_events import Event

    def attempt(_):
        yield Event("done", "at capacity", {"error": True, "cost_usd": price})
    return attempt


def test_a_cut_after_an_unpriced_capacity_refusal_keeps_what_earlier_attempts_reported(tmp_path):
    from agent.chat_events import Event

    def unpriced(_):
        yield Event("delta", "partial design from retry")
        yield Event("error", "process closed: overloaded")   # refused as full, its cost never said
    got, spend = capacity_cut(tmp_path, [full(0.25), unpriced], lambda n: n == 2)   # cut in the second wait
    assert got is oneshot.CUT and spend["usd"] == 0.26 and spend["unknown"] == 1


@pytest.mark.parametrize("price", [0.0, 0.25])
@pytest.mark.parametrize("where", ["wait", "next attempt"])
def test_a_cut_capacity_wait_charges_a_reported_cost_zero_included(tmp_path, price, where):
    from agent.chat_events import Event

    def unsent(halt):   # cut as the next attempt starts, after the first one went out
        halt.set()
        yield Event("error", "멈췄다.", {"unsent": True})
    got, spend = capacity_cut(tmp_path, [full(price), unsent], lambda n: where == "wait")
    assert got is oneshot.CUT and spend["usd"] == price and not spend.get("unknown") and spend["calls"] == 1


def test_a_design_that_could_not_be_committed_leaves_the_record_as_the_files_are(world):  # noqa: F811 — the imported fixture, requested by name
    sent, recorded, _ = retold(sheet.parsed(DESIGN), changed_reqs(), committed=None)
    assert recorded and not sent and specs.load("budget", oneshot.BRANCH)["requirements"] == REQS
    assert o()["design_head"] == "d" * 40 and o()["tell_pending"] and not o().get("retold")   # the words still wait
    real = oneshot_spec.saved

    def cut(repo, **fields):   # the one save after the commit fails: nothing of the rewrite is recorded
        if "retold" in (fields.get("oneshot") or {}):
            raise OSError("disk full")
        return real(repo, **fields)
    with patch.object(oneshot_spec, "saved", cut), pytest.raises(OSError):
        retold(sheet.parsed(DESIGN), changed_reqs())
    assert specs.load("budget", oneshot.BRANCH)["requirements"] == REQS and o()["design_head"] == "d" * 40


def test_a_design_commit_retried_after_it_landed_returns_head_past_an_untracked_app_file(tmp_path):
    import subprocess
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, text=True, check=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (tmp_path / "core.md").write_text("design\n", encoding="utf-8")
    run("add", "core.md")
    run("commit", "-qm", "design")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")   # the build's own file, left untracked
    stopped = MagicMock()
    with patch.object(oneshot_spec, "store", lambda repo: stopped):
        assert oneshot_spec.commit("budget", tmp_path, ["core.md"], "again") == run("rev-parse", "HEAD").stdout.strip()
    assert not stopped.stop.called


def test_an_answer_given_as_the_asking_turn_closes_goes_in_once_it_lets_go_and_only_an_asked_stop_does(world):  # noqa: F811 — the imported fixture, requested by name
    store = oneshot_spec.store("budget")
    asked = {"reason": "asked", "detail": "묻는다", "state": "build"}
    at("build", stopped=asked, inflight={"turn": "t"}, tell_pending=[{"text": "세금을 더해", "stage": "build"}])
    store.put(inflight=None)
    oneshot_tell.answered(store)   # words said before the question never answer it
    assert o()["working"] is None and o()["stopped"]["reason"] == "asked"
    store.put(inflight={"turn": "t"})   # the question's turn has not let go yet
    say("세금 포함")
    assert o()["working"] is None and o()["tell_pending"]   # busy: only queued
    store.put(inflight=None)
    oneshot_tell.answered(store)   # `Turn.finish`, once its mark is gone
    assert o()["working"] == "retell"
    at("build", stopped={**asked, "reason": "block"}, tell_pending=o()["tell_pending"])
    oneshot_tell.answered(store)   # any other stop waits for `[지금 반영]`
    assert o()["working"] is None
    from main import work
    at("build", stopped=asked)
    tree = str(specs.load("budget", oneshot.BRANCH)["worktree"])
    with patch.dict(work._busy, {tree: object()}):   # a person's ordinary turn has the tree
        say("세금 포함")
        work.dispatch(Path(tree), MagicMock(halt=threading.Event()))   # it let go, and another took it at once
    assert o()["working"] is None   # the answer stays registered for that one's release
    queued = object()
    with patch.dict(work._queued, {tree: queued}), patch.object(work, "session", side_effect=AssertionError("queued")):
        work.dispatch(Path(tree), MagicMock(halt=threading.Event()))   # that one let go too
        assert o()["working"] == "retell" and work._queued[tree] is queued   # the rewrite goes first; the order waits
        work.dispatch(Path(tree), MagicMock(halt=threading.Event()))   # a late callback of an earlier release
        assert work._queued[tree] is queued   # the rewrite holds the tree from its start: nothing comes between
    dispatched = []
    with patch.object(work, "dispatch", lambda path, ended: dispatched.append(path)), \
         patch.object(oneshot_tell, "rewritten", lambda repo: ("build", "BUILD")), \
         patch.object(oneshot_build, "send", lambda *a, held: held()):   # a follow-up refused before any turn ran
        oneshot_tell.retell("budget")
    assert dispatched == [Path(tree)] and tree not in work._busy   # the order queued meanwhile still goes


def test_a_rewrite_claims_its_tree_from_its_start_to_its_follow_up_and_gives_it_back_on_any_failure(world):  # noqa: F811 — the imported fixture, requested by name
    from main import work
    store, tree = oneshot_spec.store("budget"), str(specs.load("budget", oneshot.BRANCH)["worktree"])
    at("measure")
    with patch.object(oneshot_spec, "start", side_effect=OSError("disk")):   # the `working` save fails
        oneshot_tell.start(store)
    assert tree not in work._busy and not oneshot_tell._claimed and o()["stopped"]["reason"] == "block"
    at("measure")
    oneshot_tell.start(store)
    assert tree in work._busy
    with patch.object(oneshot_spec, "spec_of", side_effect=OSError("disk")), pytest.raises(OSError):
        oneshot_tell.retell("budget")   # the worker's first read fails
    assert tree not in work._busy and not oneshot_tell._claimed
    at("build", working="retell")
    order = MagicMock()

    def send(repo: str, stage: str, text: str, held) -> None:   # the follow-up gets the rewrite's hold itself
        assert tree in work._busy   # a late callback, or a person's new turn, finds the tree held: none comes between
        work.dispatch(Path(tree), MagicMock(halt=threading.Event()))
        assert work._queued[tree] is order
        held()

    with patch.dict(work._queued, {tree: order}), patch.object(work, "session"), patch.object(work, "begin") as begin, \
         patch.object(oneshot_tell, "rewritten", lambda repo: ("build", "BUILD")), patch.object(oneshot_build, "send", send):
        oneshot_tell.retell("budget")
        assert begin.call_args[0][0] == Path(tree) and tree not in work._queued   # the order goes after it, once
    begin.call_args[0][3]()
    assert tree not in work._busy and not oneshot_tell._claimed
    at("build", tell_pending=[{"text": "더 크게", "stage": "build"}])   # said while the rewrite ran
    with patch.object(oneshot_tell, "rewritten", lambda repo: ("build", "BUILD")), \
         patch.object(oneshot_build, "resolve_tools", lambda *a: True), \
         patch.object(work, "session", side_effect=AssertionError("the old step went")):
        oneshot_tell.retell("budget")   # the real follow-up hands the tree on to the next rewrite
    assert o()["working"] == "retell" and oneshot_tell._claimed["budget"]["held"] and tree in work._busy
    with patch.object(oneshot_tell, "rewritten", lambda repo: None):
        oneshot_tell.retell("budget")   # the next rewrite takes over that claim and its hold
    assert tree not in work._busy and not oneshot_tell._claimed
    unreadable = MagicMock(get=MagicMock(side_effect=OSError("disk")))
    for store_of in (MagicMock(side_effect=OSError("disk")), MagicMock(return_value=unreadable)):
        held = oneshot_tell.hold(work._busy, oneshot_tell.work_lock, tree, "", kind="turn")
        with patch.object(oneshot_spec, "store", store_of), patch.object(oneshot_build, "resolve_tools", lambda *a: True), \
             pytest.raises(OSError):   # the run folder, or the run under the lock, cannot be read
            oneshot_build.send("budget", "build", "BUILD", held=held)
        assert tree not in work._busy   # the hold handed on goes with it


def test_a_choice_answers_only_the_turn_that_asked_and_the_words_are_kept_before_the_turn_hears_them(world):  # noqa: F811 — the imported fixture, requested by name
    choice = {"question": "세금은?", "answer": "포함", "picked": [0], "options": [{"label": "포함"}, {"label": "제외"}]}
    for busy in ({}, {"inflight": {"turn": "x"}}):   # idle and parked, or the tree still held
        at("build", stopped={"reason": "asked", "detail": "묻는다", "state": "build", "turn": "t1"}, **busy)
        with pytest.raises(HTTPException) as refused:   # an earlier turn's question, from a window left open
            oneshot_tell.tell("budget", oneshot_tell.Tell(text="포함", asked=[choice], turn="t0"))
        assert refused.value.status_code == 409 and not o().get("tell_pending") and o()["stopped"]["reason"] == "asked"
    oneshot_tell.tell("budget", oneshot_tell.Tell(text="포함", asked=[choice], turn="t1"))   # the one that asked
    assert o()["tell_pending"][-1]["answers"] == "t1" and o()["stopped"]["reason"] == "asked"   # waits for the tree
    with pytest.raises(HTTPException) as twice:   # a second choice for it meanwhile, from either window
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="제외", asked=[choice], turn="t1"))
    assert twice.value.status_code == 409 and len(o()["tell_pending"]) == 1
    oneshot_spec.saved("budget", oneshot={"stopped": None, "working": "retell"})   # answered: the rewrite took it
    with pytest.raises(HTTPException) as again:   # the same form sent twice, or from a second window
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="포함", asked=[choice], turn="t1"))
    assert again.value.status_code == 409 and len(o()["tell_pending"]) == 1
    oneshot_spec.saved("budget", oneshot={"stopped": {"reason": "asked", "detail": "묻는다", "state": "build",
                                                      "turn": "t1"}, "working": None})
    heard = []
    with patch.object(oneshot_tell, "steered", lambda *a: heard.append(a) or True), \
         patch.object(oneshot_spec, "saved", side_effect=OSError("disk")), pytest.raises(OSError):
        say("모델을 바꿔")   # not kept for the rewrite: the running turn never hears it either
    assert not heard
    with patch.object(oneshot_tell, "steered", lambda *a: True):
        say("모델을 바꿔")
    assert o()["told"][-1]["into_turn"] is True and o()["tell_pending"][-1]["text"] == "모델을 바꿔"
    real, saves = oneshot_spec.saved, []

    def mark_fails(repo: str, **fields):   # the words are kept; only the mark that the turn heard them fails
        saves.append(fields)
        if len(saves) > 1:
            raise OSError("disk")
        return real(repo, **fields)
    with patch.object(oneshot_tell, "steered", lambda *a: True), patch.object(oneshot_spec, "saved", mark_fails):
        say("소리를 줄여")   # accepted: no error the window would answer with a second copy
    assert [w["text"] for w in o()["tell_pending"]].count("소리를 줄여") == 1


def test_a_work_log_answer_carries_its_questions_to_the_design_model_within_their_own_bound(world):  # noqa: F811 — the imported fixture, requested by name
    at("build", stopped={"reason": "asked", "detail": "묻는다", "state": "build", "turn": "t1"}, inflight={"turn": "x"})

    def asked(chapter, answer):
        return {"header": chapter, "question": "이 부분은 어떤 모델을 쓸까?", "answer": answer, "picked": [1 if answer == "그대로" else 0],
                "options": [{"label": "새 모델", "note": "무손실 중간 파일을 거친다", "preview": "clip_start_ms"},
                            {"label": "그대로"}]}
    long = "가" * oneshot_tell.MAX_TELL   # the answer keeps its whole budget: the questions are bounded on their own
    steers = []
    turn = MagicMock(spec=oneshot_build.Turn, repo="budget", done=False, wake=MagicMock())
    turn.chat = MagicMock(steer=lambda text: steers.append(text) or True)
    with patch.object(oneshot_tell.work, "attached", lambda tree: turn):   # a build turn runs: it is told at once
        oneshot_tell.tell("budget", oneshot_tell.Tell(text=long, asked=[asked("재생", "새 모델"), asked("녹음", "그대로")],
                                                      turn="t1"))
    assert o()["tell_pending"][-1]["asked"][0]["header"] == "재생" and "이 부분은" in steers[0] and "재생" in steers[0]
    # which option was chosen, by its place: labels can collide, a joined answer can read as two
    assert [[x["chosen"] for x in a["options"]] for a in o()["tell_pending"][-1]["asked"]] == [[True, False], [False, True]]
    with pytest.raises(HTTPException) as refused:
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="네", asked=[asked("x" * oneshot_tell.MAX_ASKED, "네")]))
    assert refused.value.status_code == 400 and len(o()["tell_pending"]) == 1
    _, _, prompts = retold(sheet.parsed(DESIGN), REQS, pending=o()["tell_pending"])
    assert all(s in prompts[0]["text"] for s in ("재생", "무손실 중간 파일을 거친다", "clip_start_ms"))
    built = oneshot_tell.told(o(), "")   # every build and tests turn after reads the answer with its questions
    assert "이 부분은 어떤 모델을 쓸까?" in built and "clip_start_ms" in built


def test_words_said_while_the_screens_are_designed_wait_out_a_backend_rewrite(world):  # noqa: F811 — the imported fixture, requested by name
    sent, _, asked = retold(sheet.parsed(DESIGN), REQS, stage="split", pending=[
        {"text": "검토 때 한 말", "stage": "review"}, {"text": "화면 이야기", "stage": "split"}])
    assert "검토 때 한 말" in asked[0]["text"] and "화면 이야기" not in asked[0]["text"]
    assert [w["text"] for w in o()["tell_pending"]] == ["화면 이야기"] and sent[0][:2] == ("budget", "build")
    store = oneshot_spec.store("budget")
    assert not oneshot.diverted(store, "build")   # across the backend's rebuild it still waits
    at("build-front", tell_pending=o()["tell_pending"])
    assert oneshot.diverted(store, "build-front") and o()["working"] == "retell"   # the frontend build takes it


def test_a_handoff_a_rewrite_took_yields_and_a_turn_holding_the_tree_is_not_idle(world):  # noqa: F811 — the imported fixture, requested by name
    from main import work
    store = oneshot_spec.store("budget")
    at("build", working="retell")   # the rewrite has taken the words already: the old turn's handoff yields
    assert oneshot.diverted(store, "build") and o()["working"] == "retell"
    at("build")   # the tests turn saved its result but still holds the worktree
    tree = specs.load("budget", oneshot.BRANCH)["worktree"]
    with patch.dict(work._busy, {str(tree): object()}):
        say("소리를 줄여")
    assert o()["working"] is None and o()["tell_pending"]   # its handoff meets the words
    assert oneshot.diverted(store, "build") and o()["working"] == "retell"


def test_a_published_draft_takes_the_owners_words_before_the_old_measurement_plan(world):  # noqa: F811 — the imported fixture, requested by name
    from main import oneshot_measure, oneshot_publish
    at("measure", working="publish", built_head="b" * 40, tell_pending=[{"text": "입력 하나를 빼", "stage": "measure"}])
    with patch.object(oneshot_publish, "published", lambda repo: {"number": 1}), \
         patch.object(oneshot_measure, "measuring", side_effect=AssertionError("the old plan was checked first")):
        oneshot_publish.publish("budget")   # the draft's handoff reaches the measurement's start, which asks first
    assert o()["working"] == "retell"


def test_words_a_parked_run_holds_wait_for_the_owners_apply_and_a_hard_stop_is_never_cleared(world):  # noqa: F811 — the imported fixture, requested by name
    from main import work
    at("measure")
    tree = specs.load("budget", oneshot.BRANCH)["worktree"]
    with patch.dict(work._busy, {str(tree): object()}):   # the owner's measurement still holds the tree
        say("소리를 줄여")
        with pytest.raises(HTTPException):
            oneshot_tell.apply("budget")
    assert o()["working"] is None and o()["tell_pending"]   # it let go: the run is parked with the words shown
    oneshot_tell.apply("budget")   # `[지금 반영]`
    assert o()["working"] == "retell"
    at("review", stopped={"reason": "fake", "detail": "고정된 테스트가 가짜다", "state": "review"},
       tell_pending=[{"text": "소리를 줄여", "stage": "review"}], defects_pending=[])
    with pytest.raises(HTTPException) as say_refused:
        say("소리를 더 줄여")
    assert say_refused.value.status_code == 409 and "가짜" in say_refused.value.detail
    with pytest.raises(HTTPException) as defect_refused:
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="결함이다", defect=True))
    assert defect_refused.value.status_code == 409 and "가짜" in defect_refused.value.detail
    assert len(o()["tell_pending"]) == 1 and not o().get("defects_pending")
    with pytest.raises(HTTPException) as refused:
        oneshot_tell.apply("budget")
    assert "가짜" in refused.value.detail and o()["stopped"]["reason"] == "fake" and o()["working"] is None


def test_only_a_parked_run_takes_the_words_in_at_once_and_a_stale_measure_start_never_diverts(world):  # noqa: F811 — the imported fixture, requested by name
    from main import oneshot_measure
    at("build")   # between a tests turn and its build: the build's start meets the words, never a rival rewrite
    say("소리를 줄여")
    assert o()["working"] is None and o()["tell_pending"]
    at("build", working="build", tell_pending=o()["tell_pending"])   # an earlier screen's start, a build running
    with pytest.raises(HTTPException) as refused:
        oneshot_measure.start("budget", oneshot_measure.Start(head="b" * 40))
    assert refused.value.status_code == 409 and o()["working"] == "build"
    words = o()["tell_pending"]   # a measurement repair stopped with words said while it ran: only `[재개]` sends it on
    at("measure", fix="measure", built_head="c" * 40, tell_pending=words,
       stopped={"reason": "block", "detail": "x", "state": "measure"})
    with pytest.raises(HTTPException) as refused:
        oneshot_measure.start("budget", oneshot_measure.Start(head="c" * 40))
    assert refused.value.status_code == 409 and "[재개]" in refused.value.detail
    assert o()["working"] is None and o()["tell_pending"] == words and o()["fix"] == "measure"
    at("build", stopped={"reason": "block", "detail": "x", "state": "build"})   # a stopped run is parked
    say("소리를 줄여")
    assert o()["working"] == "retell"


def test_a_send_that_holds_the_tree_takes_words_said_by_then_first_and_a_rewrite_never_shares_the_tree(world):  # noqa: F811 — the imported fixture, requested by name
    from main import work
    at("build")
    started = []

    def tools(*a):   # the owner speaks after the send's first check, before it holds the tree: queued only
        say("소리를 줄여")
        return True
    with patch.object(oneshot_build, "resolve_tools", tools), \
         patch.object(oneshot_spec, "start", lambda repo, name: started.append(name)), \
         patch.object(work, "session", side_effect=AssertionError("the old prompt went")):
        oneshot_build.send("budget", "build", "BUILD")
    tree = specs.load("budget", oneshot.BRANCH)["worktree"]
    # the send let the tree go; the rewrite holds it from its start, so nothing comes between
    assert started == ["retell"] and list(oneshot_tell._claimed) == ["budget"]
    at("build", working="retell", tell_pending=[{"text": "소리를 줄여", "stage": "build"}])
    with patch.dict(work._busy, {str(tree): object()}), \
         patch.object(oneshot, "turned", side_effect=AssertionError("the design turn ran in a held tree")):
        oneshot_tell.retell("budget")   # another turn has the tree: the words stay, and the run stops parked
    assert o()["working"] is None and o()["tell_pending"] and o()["stopped"]["reason"] == "block"
    oneshot_tell.apply("budget")   # once that turn let go, `[지금 반영]` tries again
    assert o()["working"] == "retell"


def test_a_grant_that_cannot_be_cleared_never_keeps_the_tree_and_opens_nothing_once_its_turn_is_gone(world):  # noqa: F811 — the imported fixture, requested by name
    import guard_grant
    from main import work
    at("build")
    tree, real, broken = str(specs.load("budget", oneshot.BRANCH)["worktree"]), oneshot_spec.saved, [True]

    def saved(repo: str, **fields):
        if fields.get("adapter") is False and broken[0]:
            raise OSError("disk")
        return real(repo, **fields)

    def granted() -> bool:
        return bool(specs.load("budget", oneshot.BRANCH).get("adapter"))

    def live() -> bool:   # what the guard opens to whatever turn runs there now
        return guard_grant.live(specs.load("budget", oneshot.BRANCH))

    with patch.dict(oneshot_build.GRANTS, {"build": lambda spec: True}), patch.object(oneshot_spec, "saved", saved), \
         patch.object(oneshot_build, "resolve_tools", lambda *a: True), patch.object(work, "session"):
        with patch.object(work, "begin") as begin:
            oneshot_build.send("budget", "build", "BUILD")
        turn = begin.call_args[0][4]
        assert live()   # the turn's own grant, while it is the run's turn
        oneshot_build.admitted(Path(tree), turn)   # never refused to itself
        begin.call_args[0][3]()   # the turn ends, and clearing its grant fails: the tree still goes
        assert tree not in work._busy and live()   # until its end clears its mark, no other turn starts there
        order = work.Order(path=tree, text="Next turn")
        with patch.dict(work._runs, {tree: turn}):   # as `work.begin` registers it
            with pytest.raises(HTTPException) as refused:   # still ending: known in memory, nothing read
                work.begin(Path(tree), MagicMock(), "다른 일", lambda: None, work.Run(MagicMock()))
            assert refused.value.status_code == 409
            with patch.dict(work._queued, {tree: order}):
                work.dispatch(Path(tree), MagicMock(halt=threading.Event()))
                assert work._queued[tree] is order   # a queued order waits for that end, which dispatches it
            turn.finish()   # its end clears its mark, and its heartbeat stops
            assert tree not in work._busy and granted() and not live() and turn.over   # opening nothing to any turn
            oneshot_build.admitted(Path(tree), work.Run(MagicMock()))   # any turn may start again
            # Its end failed to clear the mark too: the grant opens on, and its turn is gone.
            stale = {**(o().get("inflight") or {}), "role": "build", "codex": False, "turn": turn.token}
            real("budget", oneshot={"inflight": stale, "working": None})
            spent = o().get("spend")
            assert live()
            with pytest.raises(HTTPException):   # clearing fails: refused, never opened to another turn
                oneshot_build.admitted(Path(tree), work.Run(MagicMock()))
            assert live()
            broken[0] = False   # the next turn to come clears both, in one save: no restart needed
            oneshot_build.admitted(Path(tree), work.Run(MagicMock()))
            assert not granted() and not live() and not o().get("inflight") and o().get("spend") != spent
            real("budget", adapter=turn.token, oneshot={"inflight": stale})
            for broken_read in (patch.object(oneshot_build.json, "loads", side_effect=ValueError("mid-write")),
                                patch.object(oneshot_build.os, "scandir", side_effect=PermissionError("listing"))):
                with broken_read, pytest.raises(HTTPException):   # a record or folder that cannot be read
                    oneshot_build.admitted(Path(tree), work.Run(MagicMock()))   # never opens the tree
                assert live()
            oneshot_spec.store("budget").stop("asked", "묻는다", turn="t1")
            oneshot_build.unstuck("budget")   # `[재개]` and the owner's answer clear them too, holding the tree
            assert not live() and not o().get("inflight") and tree not in work._busy
            # A build turn that ended on an error, its end's save failing too: its stage is still `working`.
            real("budget", adapter=turn.token, oneshot={"inflight": stale, "working": "build", "stopped": None})
            oneshot_build.admitted(Path(tree), work.Run(MagicMock()))
            assert not live() and not o().get("inflight") and o()["working"] is None
            assert o()["stopped"]["reason"] == "block"   # a stop `[재개]` takes on
            with patch.object(work, "dispatch") as dispatched, patch.object(oneshot_build, "hold") as taken:
                oneshot_build.unstuck("budget")   # nothing left to clear: the tree stays free for the run's follow-up
            assert not taken.called and not dispatched.called
            real("budget", adapter=turn.token, oneshot={"inflight": stale, "working": None})
            with patch.object(oneshot_build, "hold") as taken:   # only that ended turn's own marks, with no hold
                oneshot_build.unstuck("budget")
            assert not taken.called and not o().get("inflight") and not live()
            fresh = {**stale, "turn": "next"}   # a newer turn's marks, its turn alive (starting, running or closing)
            real("budget", adapter="next", oneshot={"inflight": fresh, "working": None})
            spent = o().get("spend")
            with patch.object(oneshot_build.Turn, "alive", {"next"}), patch.dict(work._runs):
                work._runs.pop(tree)   # its conversation reset meanwhile: it still charges itself, once
                oneshot_build.unstuck("budget")
                oneshot_build.admitted(Path(tree), work.Run(MagicMock()))   # admission revokes the grant only
            assert o()["inflight"]["turn"] == "next" and not live() and o().get("spend") == spent
            with patch.dict(work._runs), patch.object(oneshot_build, "hold") as taken:
                work._runs.pop(tree)   # its end has run (or it never had one), whatever the registry says
                oneshot_build.unstuck("budget")
            assert not o().get("inflight") and not taken.called and tree not in work._busy
            real("budget", adapter=False, oneshot={"inflight": None})
            stopped = MagicMock(spec=work.Run, halt=threading.Event())
            stopped.halt.set()   # the tree's latest turn was stopped with an order waiting on it
            with patch.dict(work._runs, {tree: stopped}), patch.dict(work._queued, {tree: order}), \
                 patch.object(work, "begin") as started:
                work.dispatch(Path(tree), MagicMock(halt=threading.Event()))   # an older turn's dispatcher, late
                assert tree not in work._queued and not started.called   # the stop drops it, whoever dispatches
            # The release hooks looked before a newer build turn let the tree go, and that turn is still ending:
            # read again as the order is taken, under the queue's lock, so the order is never taken to be refused.
            still = MagicMock(spec=oneshot_build.Turn, over=False, done=True, halt=threading.Event())
            with patch.dict(work._runs, {tree: still}), patch.dict(work._queued, {tree: order}), \
                 patch.object(work, "RELEASED", []), patch.object(work, "begin") as started:
                work.dispatch(Path(tree), MagicMock(halt=threading.Event()))
                assert work._queued[tree] is order and tree not in work._busy and not started.called
            broken[0] = True
        with patch.object(work, "begin", side_effect=RuntimeError("refused")):
            oneshot_build.send("budget", "build", "BUILD")   # refused at launch, its clearing failing too
        assert tree not in work._busy and not o().get("inflight") and o()["stopped"]["reason"] == "block"
        assert granted() and not live()
        broken[0] = False
        with patch.object(work, "begin") as begin:
            oneshot_build.send("budget", "tests", "TESTS")   # a turn with no grant: the one left is cleared first
        assert not granted()
        begin.call_args[0][3]()
        begin.call_args[0][4].finish()
    assert tree not in work._busy
    # a survey's grant opens the adapter to every turn of its spec; a malformed record opens nothing
    assert guard_grant.live({"adapter": True}) and not guard_grant.live({"adapter": "t", "oneshot": []})


def test_a_build_send_that_finds_a_rewrite_started_before_it_held_the_tree_yields(world):  # noqa: F811 — the imported fixture, requested by name
    from main import work
    at("build", working="retell")
    with patch.object(oneshot, "diverted", lambda store, what: False), \
         patch.object(oneshot_build, "resolve_tools", lambda *a: True), \
         patch.object(work, "session", side_effect=AssertionError("a second agent turn")):
        oneshot_build.send("budget", "build", "BUILD")
    tree = specs.load("budget", oneshot.BRANCH)["worktree"]
    assert o()["working"] == "retell" and not o().get("stopped") and str(tree) not in work._busy


def test_a_measurement_the_owner_spoke_into_hands_on_only_once_the_tree_is_let_go(world):  # noqa: F811 — the imported fixture, requested by name
    from main import oneshot_measure
    at("measure", working="measure", tell_pending=[{"text": "소리를 줄여", "stage": "measure"}])
    halt = oneshot_measure.Halted()
    halt.told = True
    halt.set()
    started = []
    with patch.dict(oneshot_measure.HALTS, {"budget": halt}), \
         patch.object(oneshot_spec, "start", lambda repo, name: started.append(name) or oneshot_spec.saved(
             repo, oneshot={"working": name})):
        handoff = oneshot_measure.decided("budget", oneshot_spec.store("budget"), {}, 0)
        assert callable(handoff) and not started   # `holding` still holds the tree here
        assert handoff() is True and started == ["retell"]


@pytest.mark.usefixtures("world")
def test_only_delivered_feedback_advances_the_current_experiment():
    from main import oneshot_rrsi
    at("build", working="build")
    flight = {"experiment": oneshot_rrsi.plan(o(), "build", "base", 3), "turn": "turn"}
    oneshot_spec.saved("budget", oneshot={"inflight": flight})
    for sent in (True, False):
        with patch.object(oneshot_tell, "steered", return_value=sent):
            oneshot_tell.reported("budget", f"오류 {sent}")
        current = o()
        assert (current["inflight"]["experiment"]["scope"] == oneshot_rrsi.scope(current, "build")) == sent


def test_a_reported_defect_never_reaches_the_design_model_and_the_build_turn_carries_it(world):  # noqa: F811 — the imported fixture, requested by name
    # vtuber-ko-dub 2026-12-01: the owner's observed faults (voices left in the background, a wrong voice) started a
    # design rewrite. A defect changes no design: it goes to the build agent.
    from main import oneshot_measure
    sent, report = [], lambda text: oneshot_tell.tell("budget", oneshot_tell.Tell(text=text, defect=True))
    with patch.object(oneshot_build, "send", lambda repo, stage, text, held=None: sent.append((stage, text))), \
         patch.object(oneshot_build, "build_text", lambda spec: oneshot_tell.told(spec["oneshot"], "BUILD")):
        at("build", dev_ui_repair=dict(source="dev_ui", chapter_id="parse"))
        report("배경음에 원래 목소리가 남는다")
        assert o()["dev_ui_repair"] is None
        assert o()["working"] is None and not o().get("tell_pending") and not sent and o()["told"][-1]["defect"]
        assert [d["text"] for d in o()["defects_pending"]] == ["배경음에 원래 목소리가 남는다"]
        at("measure", built_head="c" * 40)   # resting at the measurement: its repair turn starts at once
        report("화자와 다른 목소리가 나온다")
        assert o()["working"] == "build" and o()["fix"] == "measure" and not o().get("tell_pending")
        assert [s for s, _ in sent] == ["build"] and "reported these defects" in sent[0][1]
        assert "배경음에 원래 목소리가 남는다" in sent[0][1] and "화자와 다른 목소리가 나온다" in sent[0][1]
        at("measure", working="measure", fix=None)   # a measurement running stops and hands the run to the repair
        halt = oneshot_measure.Halted()
        report("소리가 끊긴다")
        with patch.dict(oneshot_measure.HALTS, {"budget": halt}):
            report("원음과 TTS가 겹친다")
            assert halt.is_set() and halt.told
            assert oneshot_measure.decided("budget", oneshot_spec.store("budget"), {}, 0)() is True
        assert [s for s, _ in sent] == ["build", "build"] and "원음과 TTS가 겹친다" in sent[1][1]
        # Said before the kinds were told apart: the waiting words turn into defects, the run's rewrite stopped
        # by a restart; an answer to the agent's question stays for the design.
        answer = {"text": "B 로", "stage": "measure", "ts": 2, "asked": [{"question": "Q"}], "answers": "t"}
        word = {"text": "목소리가 섞인다", "stage": "measure", "ts": 1}
        at("measure", working="retell", tell_pending=[word, answer], told=[{**word, "into_turn": False}])
        with pytest.raises(HTTPException) as refused:   # a rewrite running keeps its words
            oneshot_tell.as_defects("budget")
        assert refused.value.status_code == 409 and len(sent) == 2
        at("measure", built_head="c" * 40, tell_pending=[word, answer], told=[{**word, "into_turn": False}],
           stopped={"reason": "restart", "detail": "x", "state": "measure"})
        oneshot_tell.as_defects("budget")
        assert o()["tell_pending"] == [answer] and o()["told"][0]["defect"] and o()["working"] == "build"
        assert len(sent) == 3 and "목소리가 섞인다" in sent[2][1] and o()["stopped"] is None
    with pytest.raises(HTTPException) as refused:   # an answer to the agent's question is about the design
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="A", defect=True, asked=[{"question": "Q", "answer": "A"}]))
    assert refused.value.status_code == 400


def test_a_result_waiting_for_the_owners_verdict_is_set_aside_by_a_rewrite(world):  # noqa: F811 — the imported fixture, requested by name
    retold(sheet.parsed(DESIGN), REQS, stage="measure", measures=[{"n": 1, "head": "h", "mode": "owner", "status": "owner"}])
    assert o()["measures"][-1]["status"] == "stale" and "다시 잰다" in o()["measures"][-1]["error"]


@pytest.mark.usefixtures("world")
def test_resume_rechecks_a_rewrite_after_the_elapsed_hours_change(tmp_path):
    from main import oneshot_convergence, oneshot_measure  # noqa: F401 — registers the measurement sheet

    at("measure", measures=[{"ts": 1000, "status": "owner"}], tell_pending=[{"text": "기록을 남겨", "stage": "measure"}],
       stopped={"reason": "block", "state": "measure", "detail": "R28"})
    spec = oneshot_spec.spec_of("budget")
    spec["oneshot"]["spend"]["longest"]["design"] = 400
    kind = oneshot_spec.kinds_of(spec["oneshot"])

    def prompt(words):
        return oneshot_tell.rewrite_prompt(spec, [words], kind, review=False, answered_review=False)

    with patch.object(oneshot_convergence.time, "time", return_value=4600):
        original = prompt("기록을 남겨")
    saved = tmp_path / "refused.txt"
    item = {"id": "R28", "text": "기록을 남긴다"}
    saved.write_text(fenced("oneshot-spec", {"requirements": [item]}), encoding="utf-8")
    spec["oneshot"]["pending_answer"] = {
        "role": "design", "name": oneshot_tell.rewrite_blocks(kind),
        "asked": hashlib.sha256(original.encode()).hexdigest(), "at": 4990,
        "final": str(saved), "streamed": str(saved)}
    assert prompt("기록을 남겨") == original
    assert prompt("다른 요청") != original
    specs.save(spec)
    assert oneshot_spec.resume("budget")["working"] == "retell"
    with patch.object(oneshot, "ask", side_effect=AssertionError("unexpected model call")), \
         patch.object(oneshot_spec, "design_committed", return_value="h" * 40), \
         patch.object(oneshot_build, "tests_text", return_value="TESTS"), \
         patch.object(oneshot_build, "send", side_effect=lambda *args, held: held()) as send:
        oneshot_tell.retell("budget")
        assert send.call_args.args == ("budget", "tests", "TESTS")
    after = oneshot_spec.spec_of("budget")
    assert after["oneshot"]["pending_answer"] is None
    assert after["requirements"] == [*REQS, {**item, "status": "assumed",
                                            "source": {"kind": "decision", "locator": "빌드 중 설계 변경 1"}}]


def test_a_rewrite_answers_only_what_changes_and_every_other_item_stays_as_stored(world):  # noqa: F811 — the imported fixture, requested by name
    # Seen on 12-03: vtuber's design (106 tests) was too long to write out whole, and the rewrite gave no blocks.
    from test_oneshot_spec import fenced
    at("build")
    spec = specs.load("budget", oneshot.BRANCH)
    design, reqs = spec["oneshot"]["design"], spec["requirements"]
    every = set(sheet.every(design, reqs))
    kind = oneshot_spec.kinds_of(spec["oneshot"])
    turn = lambda final: oneshot_spec.design_turn(   # noqa: E731
        final, 1, spec, every, merge=lambda found: oneshot_tell.by_change(spec, found, kind))
    test = {**design["tests"][0], "then": design["tests"][0]["then"] + " 끝까지 확인한다."}
    added = {"id": "A9", "what": "새 가정", "why": "주인의 말", "rejected": "다른 방법", "depends_on": []}
    made, kept, _, _ = turn(fenced("oneshot-tests", [test]) + fenced("oneshot-assumptions", [added]))
    assert made["tests"][1:] == design["tests"][1:] and made["tests"][0]["then"].endswith("끝까지 확인한다.") and made["assumptions"][-1]["id"] == "A9"
    assert made["assumptions"][:-1] == design["assumptions"] and made["api"] == design["api"] and kept == reqs
    made, _, _, _ = turn(fenced(oneshot_tell.REMOVED, []))   # nothing changes: said so, not by silence
    assert made == design
    with pytest.raises(ValueError, match="oneshot-tests T1 → P1.*oneshot-tests T2 → P2"):
        turn(fenced(oneshot_tell.REMOVED, ["P1", "P2"]))
    changed = {k: v for k, v in reqs[0].items() if k not in ("source", "status")}
    assert turn(fenced("oneshot-spec", {"requirements": [changed]}))[1] == reqs
    for key in ("source", "status"):
        with pytest.raises(ValueError, match=key):
            turn(fenced("oneshot-spec", {"requirements": [{**changed, key: None}]}))
    for final, why in (("이 답에는 블록이 없다", "하나도 없다"), (fenced(oneshot_tell.REMOVED, ["T999"]), "없는 id"),
                       (fenced("oneshot-tests", [test]) + fenced(oneshot_tell.REMOVED, [test["id"]]), "지웠다"),
                       (fenced("oneshot-spec", None), "가진 객체"), (fenced("oneshot-spec", {}), "가진 객체"),
                       (fenced("oneshot-spec", {"requirements": {}}), "항목의 목록")):
        with pytest.raises(ValueError, match=why):
            turn(final)


def test_words_that_change_no_item_go_straight_to_the_build_and_a_late_run_to_the_frontend_build(world):  # noqa: F811 — the imported fixture, requested by name
    sent, recorded, _ = retold(sheet.parsed(DESIGN), REQS)
    assert not recorded and sent == [("budget", "build", "BUILD")] and o()["retold"][0]["changed"] == []
    with patch("main.oneshot_front_build.front_text", lambda spec: "FRONT"), \
         patch("main.oneshot_review.later_text", lambda o, kinds: ""):
        sent, _, _ = retold(sheet.parsed(DESIGN), REQS, stage="pc")
    assert sent[0][:2] == ("budget", "build-front") and sent[0][2].startswith("FRONT")
    assert "번역 모델을 바꿔" in sent[0][2] and sent[0][2].count(oneshot_tell.OWNER) == 1   # the words, told once
    sent, _, _ = retold(sheet.parsed(DESIGN), REQS, stage="tests", retell_to="build-front")
    assert sent[0][:2] == ("budget", "tests") and o()["retell_to"] == "build-front"   # the frontend's, kept


def test_a_retold_tests_turn_may_find_a_planned_test_passing_but_never_skipped(world):  # noqa: F811 — the imported fixture, requested by name
    at("tests")
    spec = specs.load("budget", oneshot.BRANCH)
    found = [("test_budget.py", t["test_name"], "", "passed") for t in oneshot_build.planned(spec)]
    assert oneshot_build.red(spec, found) and not oneshot_build.red(spec, found, again=True)
    skipped = [(*found[0][:3], "skipped"), *found[1:]]
    assert "건너뛴" in oneshot_build.red(spec, skipped, again=True)


def test_a_record_that_holds_nothing_refuses_only_its_own_tree(tmp_path):
    """realtime-screen-translator: a power loss zeroed one repository's record, and every turn anywhere was
    refused as a record that could not be read. Its own tree stays closed (its turn would carry no secrets'
    mask, PR #455 round 1); a record with content that does not parse, a trailing NUL included, still refuses."""
    tree = tmp_path / "tree"
    (tmp_path / "specs" / "ok").mkdir(parents=True)
    (tmp_path / "specs" / "ok" / f"{oneshot.BRANCH}.json").write_text(
        f'{{"worktree": "{tree.as_posix()}"}}', encoding="utf-8")
    zeroed = tmp_path / "specs" / "zeroed" / f"{oneshot.BRANCH}.json"
    zeroed.parent.mkdir()
    # Its own tree: the layout, in the volume's case rules (round 2), and a checkout of it on the oneshot branch.
    moved = tmp_path / "moved" / "zeroed"
    moved.mkdir(parents=True)
    for args in (["init", "-q", "-b", oneshot.BRANCH], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                                                         "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *args], cwd=moved, check=True, capture_output=True)
    own = [tmp_path / "zeroed-worktrees" / oneshot.BRANCH, moved,
           *([tmp_path / "Zeroed-worktrees" / oneshot.BRANCH.upper()] if os.name == "nt" else [])]
    with patch.object(specs, "SPECS", tmp_path / "specs"):
        for nothing in (b"\0" * 4096, b"", b" \r\n"):
            zeroed.write_bytes(nothing)
            assert oneshot_build.record(tmp_path / "elsewhere") is None
            assert oneshot_build.record(tree)[0] == "ok"
            for mine in own:
                with pytest.raises(HTTPException) as refused:
                    oneshot_build.record(mine)
                assert refused.value.status_code == 409 and "zeroed" in refused.value.detail
        for broken in (b'{"worktree": ', b'{"worktree": "x"}\0'):
            zeroed.write_bytes(broken)
            with pytest.raises(ValueError):
                oneshot_build.record(tmp_path / "elsewhere")   # every record is read for a tree no run owns


def slice_design() -> dict:
    """`DESIGN`'s parsed design with one more endpoint, serving a requirement no slice here owns."""

    design = sheet.parsed(DESIGN)
    design["api"] = [*design["api"], {"id": "P3", "method": "DELETE", "path": "/spendings/{id}",
                                      "does": "지출 한 건을 지운다", "request": {}, "response": {}, "errors": [],
                                      "depends_on": ["R3"]}]
    return design


def slice_reqs() -> list:
    return [*REQS, {"id": "R3", "text": "지출 한 건을 지울 수 있다",
                    "source": {"kind": "decision", "locator": "답 3"}, "status": "confirmed"}]


SLICE_PLAN = [{"id": "S1", "title": "걷는 뼈대", "modules": ["P1"], "requirements": ["R1"]},
              {"id": "S2", "title": "달별 목록", "modules": ["P2"], "requirements": ["R2"]}]


def test_a_build_turn_carries_only_the_active_slices_defects_and_changed_items(world):  # noqa: F811
    at("build", active_slice="S2", slices=SLICE_PLAN)
    told = [{"text": "S1 의 결함", "ts": 1, "stage": "build", "slice": "S1", "defect": True},
            {"text": "S2 의 결함", "ts": 2, "stage": "build", "slice": "S2", "defect": True},
            {"text": "조각 밖의 결함", "ts": 3, "stage": "build", "defect": True}]
    oneshot_spec.saved("budget", oneshot={
        "told": told, "retold": [{"changed": ["R1", "R2", "P1", "P2"], "words": ["바꿔"]}],
        "slices": [{**SLICE_PLAN[0]}, {**SLICE_PLAN[1], "tests_head": "t" * 40}]})
    build = oneshot_tell.told(o(), "BUILD")
    assert "S2 의 결함" in build and "S1 의 결함" not in build and "조각 밖의 결함" not in build
    tests = oneshot_tell.tests_told(o(), "TESTS")
    assert tests.split("changed:")[-1].splitlines()[0] == " R1, R2, P2."   # P1 is the other slice's: not this turn's
    # Another slice's turn reads its own: the same words are not a defect of S1's build.
    at("build", active_slice="S1", slices=SLICE_PLAN)
    oneshot_spec.saved("budget", oneshot={"told": told})
    assert "S1 의 결함" in oneshot_tell.told(o(), "BUILD") and "S2 의 결함" not in oneshot_tell.told(o(), "BUILD")


def test_a_retell_keeps_the_active_slices_changed_tests_and_outside_calls(world):  # noqa: F811
    design = slice_design()
    design["outside"] = [
        {"id": "X1", "target": "환율 API", "does": "환율을 받아 온다", "failure": "1로 계산한다",
         "depends_on": ["R2", "P2"]},
        {"id": "X2", "target": "번역 API", "does": "번역을 부른다", "failure": "원문을 둔다",
         "depends_on": ["R3", "P3"]}]
    at("build", active_slice="S2", design=design, slices=[
        {"id": "S2", "title": "달별 목록", "modules": ["P2"], "requirements": ["R2"], "tests_head": "t" * 40}])
    oneshot_spec.saved("budget", oneshot={
        "retold": [{"changed": ["T1", "T2", "X1", "X2", "R3", "P2"], "words": ["바꿔"]}]})
    tests = oneshot_tell.tests_told(o(), "TESTS")
    # The slice's own changed test, outside call and endpoint. T1 names the shared requirement R1 but another
    # slice's endpoint, and X2 names another slice's endpoint and requirement: both stay out.
    assert tests.split("changed:")[-1].splitlines()[0] == " T2, X1, P2."


def test_a_slices_first_tests_turn_is_no_retell_even_with_the_runs_old_tests_head(world):  # noqa: F811
    at("build", active_slice="S2", tests_head="o" * 40, slices=SLICE_PLAN,
       retold=[{"changed": ["R2"], "words": ["바꿔"]}])
    text = oneshot_tell.tests_told(o(), "TESTS")
    assert "The owner changed the design while it was being built" not in text
    assert "design items that changed" not in text


def test_a_defect_reported_for_a_slice_belongs_to_that_slice(world):  # noqa: F811
    with patch.object(oneshot_build, "send", lambda *a: None):
        at("build", active_slice="S2", slices=SLICE_PLAN)
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="이 조각에서만 보인다", defect=True))
    assert o()["told"][-1]["slice"] == "S2" and o()["defects_pending"][-1]["slice"] == "S2"
    assert "이 조각에서만 보인다" in oneshot_tell.told(o(), "BUILD")
    oneshot_spec.saved("budget", oneshot={"active_slice": "S1"})
    assert "이 조각에서만 보인다" not in oneshot_tell.told(o(), "BUILD")   # S1's build turn is another slice's


def sliced_tell():
    """Saved: a run on the slice S2, with a design and requirements a third unit owns too."""

    at("build", active_slice="S2", design=slice_design(), slices=SLICE_PLAN)
    oneshot_spec.saved("budget", requirements=slice_reqs())
    return specs.load("budget", oneshot.BRANCH)


def test_the_rewrite_prompt_carries_only_the_active_slices_requirements_and_design(world):  # noqa: F811
    spec = sliced_tell()
    text = oneshot_tell.rewrite_prompt(spec, ["R2 를 바꿔"], "webapp", review=False, answered_review=False)
    assert "지출 한 건을 지운다" not in text and "지출 한 건을 지울 수 있다" not in text
    assert "고른 달의 지출 목록을 돌려준다" in text and "지난 달 지출을 고르면 그 달 목록이 보인다" in text
    assert "S2" in text and "docs/design/backend.md" in text and "docs/design/api.yaml" in text   # design stays readable


def test_the_compacted_rewrite_prompt_indexes_only_the_active_slices_requirements(world):  # noqa: F811
    from main import oneshot_tell_prompt
    spec = sliced_tell()
    with patch.object(oneshot_tell_prompt, "COMPACT_PROMPT_BYTES", 10):
        text = oneshot_tell.rewrite_prompt(spec, ["R2 를 바꿔"], "webapp", review=False, answered_review=False)
    index = text.split("Current requirement and design index:")[1]
    assert "R2" in index and "P2" in index and "R3" not in index and "P3" not in index
    assert "docs/design/backend.md" in text


def test_rewrite_prompt_keeps_small_design_inline_and_compacts_large_design_with_instructions_first(world):  # noqa: F811
    at("build")
    spec = specs.load("budget", oneshot.BRANCH)
    small = oneshot_tell.rewrite_prompt(spec, ["작은 변경"], "webapp", review=False, answered_review=False)
    assert "\nThe current design:\n" in small and "작은 변경" in small

    # Build a large core-style design exceeding COMPACT_PROMPT_BYTES with committed design files on disk.
    tree = Path(spec["worktree"])
    (tree / "docs" / "design").mkdir(parents=True, exist_ok=True)
    (tree / "docs" / "design" / "core.md").write_text("# core\n", encoding="utf-8")
    (tree / "docs" / "design" / "core.json").write_text("{}\n", encoding="utf-8")
    big_spec = copy.deepcopy(spec)
    big_spec["requirements"] = [
        {"id": "R1", "text": "핵심 요구 R1 설명", "postconditions": ["done"]},
        *[{"id": f"R{i}", "text": f"요구 {i} " + ("가" * 150), "postconditions": ["done"]} for i in range(2, 60)],
    ]
    big_spec["oneshot"]["intent"]["kind"] = "desktop"
    big_spec["oneshot"]["intent"]["kinds"] = ["desktop"]
    big_spec["oneshot"]["design"] = {
        "modules": [
            {"id": "M1", "name": "huge_mod", "contract": "거대 모듈 " + ("나" * 16_000),
             "inputs": {}, "outputs": {}, "errors": [], "state": "", "stores": "", "calls": [], "depends_on": ["R1"]},
            {"id": "M2", "name": "small_mod", "contract": "작은 모듈",
             "inputs": {}, "outputs": {}, "errors": [], "state": "", "stores": "", "calls": [], "depends_on": ["R1"]},
        ],
        "outside": [],
        "assumptions": [{"id": "A1", "what": "가정", "why": "이유", "rejected": "대안", "depends_on": []}],
        "tests": [
            {"id": "T1", "test_name": "test_target_case", "given": "g", "when": "w", "then": "t",
             "depends_on": ["R1"], "after_measure": {"episode": "ep1", "approved_at": 1}},
            *[{"id": f"T{i}", "test_name": f"test_case_{i}", "given": "g" * 200, "when": "w", "then": "t",
               "depends_on": ["R1"]} for i in range(2, 120)],
        ],
    }
    said = ["R1 과 T1 과 M1 을 다시 검토해 주세요"]
    compact = oneshot_tell.rewrite_prompt(big_spec, said, ["desktop"], review=True, answered_review=False)
    assert "\nThe current design:\n" not in compact
    assert len(compact.encode("utf-8")) < oneshot_tell.COMPACT_PROMPT_BYTES
    assert compact.index("R1 과 T1 과 M1 을 다시 검토해 주세요") < compact.index("Current requirement and design index:")
    assert "oneshot-input" in compact and "Measurement progress:" in compact
    assert "docs/design/core.md" in compact and "docs/design/core.json" in compact
    assert '"id": "R1"' in compact and '"id": "T1"' in compact
    assert "omitted from inline JSON due to size" in compact and "M1" in compact.split("omitted from inline JSON")[1]
    assert "[after_measure=ep1]" in compact


def _init_retell_repo(tree: Path) -> None:
    import subprocess
    run = lambda *a: subprocess.run(["git", *a], cwd=tree, capture_output=True, text=True, check=True)  # noqa: E731
    run("init", "-q", "-b", oneshot.BRANCH)
    run("config", "user.email", "t@example.invalid")
    run("config", "user.name", "t")
    (tree / "src").mkdir(parents=True, exist_ok=True)
    (tree / "src" / "hub.rs").write_text("const CLEAN: bool = true;\n", encoding="utf-8")
    (tree / "src" / "old.rs").write_text("const OLD: bool = true;\n", encoding="utf-8")
    run("add", "src/hub.rs", "src/old.rs")
    run("commit", "-qm", "base")


def test_retell_entering_tests_purges_uncommitted_orphan_work_and_keeps_hooks_and_harvested(world):  # noqa: F811
    import subprocess
    spec = specs.load("budget", oneshot.BRANCH)
    tree = Path(spec["worktree"])
    _init_retell_repo(tree)
    run = lambda *a: subprocess.run(["git", *a], cwd=tree, capture_output=True, text=True, check=True)  # noqa: E731
    # Simulate aborted pre-retell build leaving dirty tracked, staged-new, renamed, and untracked orphan code.
    (tree / "src" / "hub.rs").write_text("const HDD: &str = \"D:\\\\StudioModels\";\n", encoding="utf-8")
    (tree / "src" / "staged_orphan.rs").write_text("orphan\n", encoding="utf-8")
    run("add", "src/staged_orphan.rs")
    run("mv", "src/old.rs", "src/renamed.rs")
    (tree / "scripts").mkdir(parents=True, exist_ok=True)
    (tree / "scripts" / "smoke-s4.mjs").write_text("orphan smoke\n", encoding="utf-8")
    (tree / ".wiki" / "decisions").mkdir(parents=True, exist_ok=True)
    (tree / ".wiki" / ".sync").write_text("1700000000\n", encoding="utf-8")
    (tree / ".wiki" / "decisions" / "2026-12-23-001-s1.md").write_text("harvested\n", encoding="utf-8")

    at("build", tests_head="t" * 40, working="retell", tell_pending=[{"text": "SSD로 바꿔", "stage": "build"}])
    with patch.object(oneshot, "turned", lambda *a, **k: (sheet.parsed(DESIGN), changed_reqs(), GLOSSARY, "")), \
         patch.object(oneshot_build, "tests_text", lambda spec: "TESTS"):
        result = oneshot_tell.rewritten("budget")
    assert result == ("tests", "TESTS")
    assert (tree / "src" / "hub.rs").read_text(encoding="utf-8") == "const CLEAN: bool = true;\n"
    assert (tree / "src" / "old.rs").read_text(encoding="utf-8") == "const OLD: bool = true;\n"
    assert not (tree / "src" / "renamed.rs").exists()
    assert not (tree / "src" / "staged_orphan.rs").exists()
    assert not (tree / "scripts" / "smoke-s4.mjs").exists()
    assert (tree / ".wiki" / ".sync").read_text(encoding="utf-8") == "1700000000\n"
    assert (tree / ".wiki" / "decisions" / "2026-12-23-001-s1.md").is_file()
    purged = o()["retold"][-1]["orphan_purged"]
    assert {"src/hub.rs", "src/old.rs", "src/renamed.rs", "src/staged_orphan.rs", "scripts/smoke-s4.mjs"} <= set(purged)
    patches = list(oneshot_spec.store("budget").folder.glob("orphan-work-*.patch"))
    assert patches and "StudioModels" in patches[0].read_text(encoding="utf-8")


def test_retell_fixtures_only_preserves_uncommitted_build_work(world):  # noqa: F811
    spec = specs.load("budget", oneshot.BRANCH)
    tree = Path(spec["worktree"])
    _init_retell_repo(tree)
    (tree / "src" / "hub.rs").write_text("in-progress build\n", encoding="utf-8")
    at("build", tests_head="t" * 40, contract=["test_budget.py"], working="retell",
       tell_pending=[{"text": "fix fixture", "stage": "build", "contract": True, "fixtures_only": True}])
    with patch.object(oneshot_build, "tests_text", lambda spec: "TESTS"):
        result = oneshot_tell.rewritten("budget")
    assert result == ("tests", "TESTS")
    assert (tree / "src" / "hub.rs").read_text(encoding="utf-8") == "in-progress build\n"
    assert "orphan_purged" not in o()["retold"][-1]


def test_retell_forbids_oneshot_slices_and_ignores_preexisting_soft_warnings(world):  # noqa: F811
    from test_oneshot_spec import fenced

    at("build")
    spec = specs.load("budget", oneshot.BRANCH)
    kind = oneshot_spec.kinds_of(spec["oneshot"])
    assert sheet.SLICE_BLOCK not in oneshot_tell.rewrite_blocks(kind)
    with pytest.raises(ValueError, match=sheet.SLICE_BLOCK):
        oneshot_tell.by_change(spec, {sheet.SLICE_BLOCK: {"slices": []}}, kind)

    # Seed a pre-existing soft warning (translation-ese `의 연쇄`) in the stored design.
    dirty_design = spec["oneshot"]["design"]
    dirty_design["api"][0]["does"] = "분야의 분야의 리스트의 결과를 조회한다"
    saved = oneshot_spec.saved("budget", oneshot={"design": dirty_design})
    assert sheet.soft(saved["oneshot"]["design"], saved["requirements"], saved["oneshot"].get("glossary") or [])
    every = set(sheet.every(saved["oneshot"]["design"], saved["requirements"]))

    # No-op delta passes on attempt=0 despite the pre-existing soft warning.
    noop = fenced(oneshot_tell.REMOVED, [])
    made, _, _, warnings = oneshot_spec.design_turn(
        noop, 0, saved, every, merge=lambda changes: oneshot_tell.by_change(saved, changes, kind),
    )
    assert made == dirty_design and warnings

    # Introducing a NEW soft warning on a modified item is still rejected on attempt=0.
    updated_item = {**dirty_design["api"][0], "does": "목록의 항목의 값의 상태를 반환한다"}
    with pytest.raises(ValueError, match="다음을 고쳐 다시 내라"):
        oneshot_spec.design_turn(
            fenced("oneshot-api", [updated_item]), 0, saved, every,
            merge=lambda changes: oneshot_tell.by_change(saved, changes, kind),
        )


def test_retell_fixtures_only_ignores_hook_and_managed_files(world):  # noqa: F811
    import apply
    import subprocess
    spec = specs.load("budget", oneshot.BRANCH)
    tree = Path(spec["worktree"])
    _init_retell_repo(tree)
    run = lambda *a: subprocess.run(["git", *a], cwd=tree, capture_output=True, text=True, check=True)  # noqa: E731
    (tree / ".wiki").mkdir(parents=True, exist_ok=True)
    (tree / ".wiki" / ".sync").write_text("1700000001\n", encoding="utf-8")
    run("add", "-f", ".wiki/.sync")
    run("commit", "-m", "seed sync")
    base = oneshot_build.head(tree)
    # Hook rewrites .wiki/.sync and drops managed .claude/settings.json alongside uncommitted product work.
    (tree / ".wiki" / ".sync").write_text("1799999999\n", encoding="utf-8")
    rules = sorted(apply.declared()[0])
    (tree / ".claude").mkdir(parents=True, exist_ok=True)
    (tree / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": rules}}) + "\n", encoding="utf-8")
    (tree / "src" / "hub.rs").write_text("in-progress build\n", encoding="utf-8")
    at("build", tests_head=base, contract=["test_budget.py"], working="retell",
       tell_pending=[{"text": "fix fixture", "stage": "build", "contract": True, "fixtures_only": True}])
    with patch.object(oneshot_build, "tests_text", lambda spec: "TESTS"):
        result = oneshot_tell.rewritten("budget")
    assert result == ("tests", "TESTS")
    fw = o()["fixture_work"]
    assert ".wiki/.sync" not in fw and ".claude/settings.json" not in fw and "src/hub.rs" in fw


def test_defect_and_design_tell_start_immediately_while_awaiting_manual_slice_merge(world):  # noqa: F811
    head = "a" * 40
    approved_fix = {
        "id": "F4",
        "title": "프로젝트 변경",
        "revision": True,
        "resume_slice": "S2",
        "branch": "oneshot-revision-f4",
        "worktree": str(Path(specs.load("budget", oneshot.BRANCH)["worktree"])),
        "status": "review",
        "stage": "review",
        "head": head,
        "pr": {"number": 10, "head": head, "base": "main", "branch": "oneshot-revision-f4"},
        "review": {"verdict": "approve", "head": head},
        "working": None,
        "stopped": None,
        "merge": None,
        "defects_pending": [],
    }
    sent = []
    with patch.object(oneshot_build, "send", lambda repo, stage, text, held=None: sent.append((stage, text))), \
         patch.object(oneshot_build, "build_text", lambda spec: oneshot_tell.told(spec["oneshot"], "BUILD")):
        # Without an approved PR, idle review is mid-transition and not yet parked.
        at("review", active_slice="F4", slices=SLICE_PLAN, fixes=[{**approved_fix, "pr": None}])
        assert oneshot_tell.parked(specs.load("budget", oneshot.BRANCH)) != ""
        # With an approved PR waiting for human merge, defect reports immediately launch a build repair turn.
        at("review", active_slice="F4", slices=SLICE_PLAN, fixes=[approved_fix])
        assert oneshot_tell.parked(specs.load("budget", oneshot.BRANCH)) == ""
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="실사용 평가에서 검색 후보가 모두 탈락한다", defect=True))
    assert len(sent) == 1 and sent[0][0] == "build"
    assert "실사용 평가에서 검색 후보가 모두 탈락한다" in sent[0][1]
    assert o()["stage"] == "build" and o()["fixes"][0]["stage"] == "build" and o()["fixes"][0]["working"] == "build"
    # Design words said while awaiting manual merge also start retell immediately rather than parking forever.
    started = []
    at("review", active_slice="F4", slices=SLICE_PLAN, fixes=[approved_fix])
    with patch.object(oneshot_tell, "start", lambda store, held=None, upgrade=False: started.append(store.key)):
        oneshot_tell.tell("budget", oneshot_tell.Tell(text="응답 메시지 형식을 한국어로 정리한다", defect=False))
    assert started == ["spec:budget:F4"]

