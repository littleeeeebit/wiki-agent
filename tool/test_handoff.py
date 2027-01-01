"""The implementer's first read, and the conflicts it hands back to the spec's author (`main.handoff`)."""

import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import channels, handoff, loop, query, specs
from main import oneshot_needs as needs
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_specs import made, repo as repository_fixture, spec_block

repo = repository_fixture


def block(name: str, value) -> str:
    return f"Stopping here.\n\n```{name}\n{json.dumps(value)}\n```\n"


ESCALATION = {"condition": "architecture change", "conflict": "The queue cannot commit inside the open transaction",
              "where": ["a.txt:1"], "question": "Where does the queue commit?"}


class Run:
    def __init__(self, person=False):
        self.events, self.chat, self.turn, self.person = [], SimpleNamespace(id="c", parent_id=None), "t", person
        self.halt = threading.Event()
        self.saving = threading.Lock()

    def put(self, event):
        self.events.append(event)


@pytest.fixture
def task(repo):
    sid = made(repo, spec_block(escalate=["The queue needs its own transaction"]))[0]["id"]
    specs.update("proj", sid, worktree=str(repo), author={"model": "opus", "effort": "high"})
    # The card owns the checkout as a started task's worktree would.
    with patch.object(specs, "owner", side_effect=lambda path: specs.load("proj", sid)):
        yield repo, sid


def test_checked_wants_a_task_and_ranked_documents_that_exist(repo):
    (repo / "docs").mkdir()
    (repo / "docs/backend.md").write_text("old\n" * 128 + "new\n" * 201, encoding="utf-8")
    good = {"task": {"kind": "fix", "what": " Fix  the reader "},
            "precedence": [{"ref": "docs/backend.md:129-329", "role": "current", "why": "in-app reader"},
                           {"ref": "docs/backend.md:1-128", "role": "legacy"}, {"ref": "docs/", "role": "reference"}],
            "escalate": [handoff.DEFAULT_ESCALATE[0], "Own transaction"]}
    shown = handoff.checked(repo, good)
    assert shown["task"] == {"kind": "fix", "what": "Fix the reader"}
    assert shown["escalate"] == ["Own transaction"], "the standing conditions are not stored twice"
    for bad, why in [({**good, "task": {"kind": "rewrite", "what": "x"}}, "`task`"),
                     ({**good, "precedence": []}, "`precedence`"),
                     ({**good, "precedence": [{"ref": "docs/backend.md:300-400", "role": "current"}]}, "줄 범위"),
                     ({**good, "precedence": [{"ref": "gone.md", "role": "current"}]}, "없다"),
                     ({**good, "precedence": [{"ref": "../x.md", "role": "current"}]}, "밖"),
                     ({**good, "precedence": [{"ref": "a.txt", "role": "main"}]}, "`role`")]:
        with pytest.raises(ValueError, match=why):
            handoff.checked(repo, bad)
    # Checked in another checkout (a survey's): only inside the repository is asked.
    assert handoff.checked(repo, {**good, "precedence": [{"ref": "gone.md", "role": "current"}]}, strict=False)


def test_oneshot_escalation_carries_measurement_progress_and_an_honest_route(task):
    _, sid = task
    spec = specs.load("proj", sid)
    spec["oneshot"] = {"stage": "build", "measures": [{"ts": 10}],
                       "retold": [{"review_key": "first", "ts": 11}, {"review_key": "second", "ts": 12}]}
    spec["escalations"] = [{"ts": 11, "answer": {"value": "Keep limits"}}]
    prompt = handoff.question(spec, ESCALATION)
    assert "2 design rewrites" in prompt and "1 escalations" in prompt and "2/2" in prompt
    assert "after_measure" in prompt and "oneshot-input" in prompt and "Never lower quality" in prompt


def test_escalation_and_approved_dependency_context_follow_the_active_slice(monkeypatch):
    from main import oneshot_build, oneshot_spec, oneshot_switch

    head = "abcd1234ef567890"
    approved = {"head": head, "n": 4, "owner": {"approve": True}, "notes": "private notes"}
    o = {"stage": "build", "active_slice": "S2", "slices": [
        {"id": "S1", "status": "merged", "head": head, "measures": [approved]},
        {"id": "S2", "stage": "build", "depends_on": ["S1", "S3"]},
        {"id": "S3", "status": "merged", "head": "changed", "measures": [approved]}]}
    key = ["latency", "timing", head]
    local = {"slice": "S2", "conflict_key": key, "answer": {"kind": "guidance", "value": {"text": "local answer"}}}
    foreign = {**local, "slice": "S1", "escalation": {"conflict": "old latency miss"}}
    spec = {"rev": 1, "worktree": "", "oneshot": o, "escalations": [local, foreign]}
    monkeypatch.setattr(oneshot_spec, "spec_of", lambda _: spec)
    store = SimpleNamespace(key="spec:demo")
    author = handoff.question(spec, ESCALATION)
    build = oneshot_build.scoped_turn("build", o, "Build", spec)
    for prompt in (author, build):
        assert "S1 #4 at abcd1234ef56" in prompt and "S3 #4" not in prompt and "private notes" not in prompt
    assert "Previous escalation" not in author and "Last escalation" not in oneshot_switch.document(store, include_omm=False)
    assert handoff.prior_answer(spec["escalations"], {}, key, {}, o, None) is None
    assert not handoff.current_escalation(o, {"ts": 1})
    spec["escalations"].append(local)
    assert handoff.prior_answer(spec["escalations"], {}, key, {}, o, None) is local
    assert "local answer" in handoff.question(spec, ESCALATION)
    assert "local answer" in oneshot_switch.document(store, include_omm=False)


def test_handoff_carries_only_active_slice_rulings_and_their_checks(task):
    _, sid = task
    spec = specs.load("proj", sid)
    active = {"queue": {"by": "arbiter", "keep": "owner", "note": "Commit after closing the transaction",
                        "verification": ["Observe a single commit", "No commit on rollback"]},
              "retry": {"by": "owner", "keep": "review", "note": "Keep retry limit private-value"}}
    other = {"archive": {"keep": "build", "note": "Unrelated archive decision"}}
    spec["oneshot"] = {"stage": "build", "active_slice": "S1", "rulings": other,
                       "slices": [{"id": "S1", "fix": "review", "rulings": active},
                                  {"id": "S2", "rulings": other}]}
    prompt = handoff.question(spec, ESCALATION, hide={"private-value": "[N1]"})
    assert "[자동 중재]" in prompt and "주인이 직접 정함" not in prompt
    assert "Commit after closing the transaction" in prompt and "No commit on rollback" in prompt
    assert "[주인 결정]" in prompt and "Keep retry limit [N1]" in prompt
    assert "Unrelated archive decision" not in prompt and "private-value" not in prompt


def test_text_puts_the_task_order_lengths_and_stop_conditions_first(repo):
    (repo / "b.md").write_text("x\n" * 329, encoding="utf-8")
    spec = {"task": {"kind": "fix", "what": "Fix the reader"}, "escalate": ["Own transaction"],
            "precedence": [{"ref": "b.md:180-329", "role": "current"}, {"ref": "b.md:1-128", "role": "legacy"}]}
    text = handoff.text(repo, spec)
    assert text.startswith("## Read this first\n\n**Task (fix):** Fix the reader")
    assert "1. `b.md` lines 180–329 (329 lines) — **current**" in text
    assert "2. `b.md` lines 1–128 (329 lines) — **legacy**" in text
    assert text.index(handoff.DEFAULT_ESCALATE[0]) < text.index("- Own transaction")
    assert handoff.text(repo, {"goal": "a spec from before the fields"}) == ""


def test_an_implementer_may_not_move_the_goal_or_the_handoff():
    spec = {"rev": 2, "goal": "Fix the reader", "out": []}
    assert handoff.narrowed(spec, {"goal": "Fix  the reader", "out": ["cache"], "done": ["x"]}, person=False) == ""
    assert "goal" in handoff.narrowed(spec, {"goal": "Rebuild the capture pipeline"}, person=False)
    assert "`precedence`" in handoff.narrowed(spec, {"goal": "Fix the reader", "precedence": []}, person=False)
    assert handoff.narrowed(spec, {"goal": "Rebuild the capture pipeline"}, person=True) == ""


def test_a_server_turn_moving_the_goal_is_told_to_escalate_then_stopped(task):
    repo, sid = task
    moved = {"rev": 1, "reason": "simpler", "goal": "Rebuild the capture pipeline", "out": [], "done": ["x"]}
    sent = []
    with patch.object(specs, "again", side_effect=lambda path, chat, text, spec: sent.append(text) or True):
        specs._check(repo, Run(), block("spec-update", moved))()
        specs._check(repo, Run(), block("spec-update", moved))()
    assert len(sent) == 1 and "`escalation`" in sent[0]
    spec = specs.load("proj", sid)
    assert spec["rev"] == 1 and spec["goal"] != moved["goal"] and "상위 판단" in spec["fault"]
    # A Stop that lands while the refusal is recorded sends no turn telling the implementer to escalate.
    stopped = Run()
    with patch.object(specs, "again", side_effect=lambda *a: sent.append("again") or True):
        then = specs._check(repo, stopped, block("spec-update", moved))
        stopped.halt.set()
        then()
    assert sent == [sent[0]]


def test_guidance_keeps_the_spec_and_resumes_the_implementer(task):
    repo, sid = task
    asked, sent = [], []
    with patch.object(handoff, "ask", side_effect=lambda path, author, system, text, run: asked.append((author, text))
                      or block("guidance", {"text": "Commit inside CacheStore.write."})), \
         patch.object(specs, "again", side_effect=lambda path, chat, text, spec: sent.append(text) or True):
        then = specs._check(repo, Run(), block("escalation", ESCALATION))
        then()
    assert asked[0][0]["model"] == "opus" and "The queue cannot commit" in asked[0][1]
    assert "Read this first" in asked[0][1], "the author sees the spec as the implementer has it"
    assert "Commit inside CacheStore.write." in sent[0] and "revision 1" in sent[0]
    spec = specs.load("proj", sid)
    assert spec["rev"] == 1 and spec["escalations"][0]["answer"]["kind"] == "guidance"


def test_next_switch_applies_to_existing_escalations_and_inherited_research(task):
    repo, sid = task
    original = {"model": "agy:original", "effort": ""}
    worker = {"model": "haiku", "effort": "low"}
    spec = specs.update("proj", sid, author=original, source={"focus": "next", "author": original}, cell=worker)
    model = {"id": "codex:replacement", "efforts": [{"id": "high"}, {"id": "low"}], "default_effort": "low"}
    with patch.object(channels, "codex_models", return_value=[model]), \
         patch.object(handoff, "ask", return_value=block("guidance", {"text": "Continue."})) as ask:
        for effort in ("high", "low"):
            pick = {"model": model["id"], "effort": effort}
            query.configure("next", query.Config(repo="proj", **pick))
            query._config.clear()  # the next conflict may come after a restart, in a different window
            with patch.object(query, "_project", "other"):
                assert specs._check(repo, Run(), block("escalation", ESCALATION)) is not None
                assert ask.call_args.args[1] == pick
                assert loop.research_choice(spec, {"researcher": original}, loop.settings()) == (pick, "project_settings")
    saved = specs.load("proj", sid)
    assert saved["author"] == saved["source"]["author"] == original and saved["cell"] == worker
    assert [entry["responder"]["effort"] for entry in saved["escalations"]] == ["high", "low"]
    assert all(entry["responder_source"] == "project_settings" for entry in saved["escalations"])
    assert ask.call_count == 2


@pytest.mark.parametrize("pick", [{"model": "codex:gone", "effort": "high"}, {"model": None}])
def test_unavailable_next_pick_never_calls_the_old_author_or_default(task, pick):
    repo, sid = task
    query.chosen("proj", "next", pick)
    with patch.object(channels, "codex_models", return_value=[]), patch.object(handoff, "ask") as ask:
        assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
    ask.assert_not_called()
    assert "명세 모델" in specs.load("proj", sid)["fault"]


def test_next_pick_respects_task_roles_and_research_overrides():
    pick = {"model": "sonnet", "effort": "high"}
    original = {"model": "opus", "effort": "medium"}
    spec = {"repo": "proj", "source": {"focus": "next", "author": original}}
    query.chosen("proj", "next", pick)
    assert handoff.assigned(spec) == (pick, "project_settings")
    for role in ("refactor", "planning", "oneshot"):
        assert handoff.assigned({**spec, role: {"run": "r"}}) == (original, "spec_author")
    settings = {"research_models": {"proj": original}}
    assert loop.research_choice(spec, {}, settings) == (original, "project")
    assert loop.research_choice({**spec, "research_model": pick}, {}, settings) == (pick, "task")


def test_the_authors_turn_shows_in_the_implementers_turn(tmp_path):
    """2026-12-03, owner P0: the screen showed only the handoff line while the author worked, so its steps and
    its answer go into the implementer's turn, under the implementer's session the screen follows."""

    class Chat:
        def __init__(self, *a, **k):
            self.roots = k.get("read_roots")

        def say(self, text, halt):
            assert self.roots == (tmp_path,)
            yield SimpleNamespace(kind="tool", text="Read src/gemini.rs", meta={})
            # A command's output chunk: a secret split across chunks would pass the per-event mask, so none go.
            yield SimpleNamespace(kind="tool", text="sk-part", meta={"tool": "commandExecution", "item_id": "i1"})
            yield SimpleNamespace(kind="progress", text="Checking the grounding reply", meta={})
            yield SimpleNamespace(kind="delta", text="part", meta={})
            yield SimpleNamespace(kind="done", text=block("guidance", {"text": "Go on."}), meta={})

        def stop(self, halt):
            pass

        def close(self):
            pass

    run = Run()
    with patch("main.agent_session.ChatSession", Chat):
        final = handoff.ask(Path("."), {"model": "opus", "effort": "high"}, "system", "text", run, (tmp_path,))
    shown = [(e["kind"], e["text"], e["session_id"]) for e in run.events]
    # Its words go as `said`: a `progress` after the implementer's answer would empty it on the live screen.
    assert [k for k, _, _ in shown] == ["tool", "said", "said"] and {s for _, _, s in shown} == {"c"}
    assert shown[0][1] == "명세 작성 모델 `opus` · Read src/gemini.rs" and "Go on." in shown[2][1] and "Go on." in final

    class Broken(Chat):
        def say(self, text, halt):
            yield SimpleNamespace(kind="error", text="rate limited", meta={})

    run = Run()
    with patch("main.agent_session.ChatSession", Broken), pytest.raises(RuntimeError, match="rate limited"):
        handoff.ask(Path("."), {"model": "", "effort": ""}, "system", "text", run)
    assert run.events[-1]["text"] == "명세 작성 모델 `기본 모델`의 턴이 실패했다 — rate limited"

    class Unstarted(Chat):
        def say(self, text, halt):
            raise FileNotFoundError("CLI unavailable")
            yield   # a generator, as `ChatSession.say` is

    run = Run()
    with patch("main.agent_session.ChatSession", Unstarted), pytest.raises(FileNotFoundError):
        handoff.ask(Path("."), {"model": "opus"}, "system", "text", run)
    assert run.events[-1]["text"] == "명세 작성 모델 `opus`의 턴이 실패했다 — CLI unavailable"

    # A turn with values to hide: a clipped tool preview or CLI failure could cut one anywhere, past the
    # whole-value mask, so each shows by name only; the author's own words and answer still show whole.
    class Clipped(Chat):
        def say(self, text, halt):
            yield SimpleNamespace(kind="tool", text="Read · " + "x" * 77 + "fixtureprefix", meta={"tool": "Read"})
            yield SimpleNamespace(kind="progress", text="Checking the grounding reply", meta={})
            yield SimpleNamespace(kind="error", text="codex exited: prefix-suffix trace", meta={})

    run = Run()
    run.chat.hide = {"fixtureprefix-suffix": "[N1]"}
    with patch("main.agent_session.ChatSession", Clipped), pytest.raises(RuntimeError):
        handoff.ask(Path("."), {"model": "opus"}, "system", "text", run)
    assert [e["text"] for e in run.events] == ["명세 작성 모델 `opus` · Read",
                                               "명세 작성 모델 `opus` · Checking the grounding reply",
                                               "명세 작성 모델 `opus`의 턴이 실패했다 — CLI 오류"]


def test_blank_author_asks_the_person_without_an_agent_turn(task):
    repo, sid = task
    spec = specs.update("proj", sid, author={"model": " ", "effort": ""})
    with patch("main.query.config", return_value={"model": "", "effort": ""}):
        assert handoff.configured(spec) == {}
    with patch.object(handoff, "ask") as ask:
        assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
    ask.assert_not_called()
    assert specs.load("proj", sid)["escalations"][-1]["answer"]["kind"] == "person"


def test_the_author_revises_the_spec_and_its_handoff(task):
    repo, sid = task
    update = {"rev": 1, "reason": "The queue commits inside the transaction", "goal": "Queue inside the transaction",
              "out": [], "done": ["The queue test passes"], "task": {"kind": "change", "what": "Move the queue"},
              "precedence": [{"ref": "a.txt:1-1", "role": "current"}]}
    sent = []
    with patch.object(handoff, "ask", return_value=block("spec-update", update)), \
         patch.object(specs, "again", side_effect=lambda path, chat, text, spec: sent.append(text) or True):
        specs._check(repo, Run(), block("escalation", ESCALATION))()
    # The running session started on revision 1: the turn carries revision 2 whole.
    assert "revision 2" in sent[0] and "**Task (change):** Move the queue" in sent[0] and "Queue inside" in sent[0]
    spec = specs.load("proj", sid)
    assert (spec["rev"], spec["goal"], spec["task"]["kind"]) == (2, "Queue inside the transaction", "change")
    assert spec["precedence"] == [{"ref": "a.txt:1-1", "role": "current"}]


def test_no_prerequisite_task_is_split_off(task):
    """realtime-screen-translator revision 7: a prerequisite card split off mid-task left the task waiting for
    good. Work that must land first is a revision in this branch; the author is never offered a `split`."""
    repo, sid = task
    assert "split" not in handoff.ANSWERS and "```split" not in handoff.PROMPT
    first = spec_block(slug="untangle-transaction", goal="Untangle the transaction boundary")
    with patch.object(handoff, "ask", return_value=block("split", {"reason": "it must land first", "spec": first})):
        assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
    assert specs.load("proj", "untangle-transaction") is None
    assert "선행 작업" not in specs.load("proj", sid)["fault"]


def test_no_count_of_author_answers_stops_the_task(task):
    """realtime-screen-translator: caps of two answers per revision and four in a row kept stopping working
    tasks. Every escalation goes to the author, however many came before; only no author reaches the person."""
    repo, sid = task
    update = {"rev": 1, "reason": "The person widened acceptance", "goal": "Read the chapter ahead", "out": [],
              "done": ["The chapter is read ahead"], "task": {"kind": "feature", "what": "Read ahead"},
              "precedence": [{"ref": "a.txt", "role": "current"}]}
    answers = [block("guidance", {"text": "Ask the person."}), block("spec-update", update),
               *[block("guidance", {"text": "Go on."})] * 8]
    with patch.object(handoff, "ask", side_effect=answers) as ask, patch.object(specs, "again", return_value=True):
        for _ in answers:
            assert specs._check(repo, Run(), block("escalation", ESCALATION)) is not None
    spec = specs.load("proj", sid)
    assert ask.call_count == len(answers) and spec["rev"] == 2 and not spec.get("fault")
    # A card older than the author's record: the spec model the settings pick answers, never a fault with no cell
    # to answer in (video-translate-overlay-2 playlist-recommendations).
    specs.update("proj", sid, author={}, source={"focus": "next"}, escalations=[], fault=None)
    picked = {"model": "codex:gpt-6.2-sol", "effort": "high"}
    with patch("main.query.config", return_value={"repo": "proj", **picked}) as config, \
         patch.object(handoff, "ask", return_value=block("guidance", {"text": "Go on."})) as ask:
        assert specs._check(repo, Run(), block("escalation", ESCALATION)) is not None
    assert config.call_args[0] == ("next", "proj") and ask.call_args[0][1] == picked
    assert not specs.load("proj", sid).get("fault")
    for focus in ("pr", "release"):   # an adopted PR's or a release repair's card names no channel: `next` answers
        specs.update("proj", sid, source={"focus": focus}, escalations=[], fault=None)
        with patch("main.query.config", return_value={"repo": "proj", **picked}) as config, \
             patch.object(handoff, "ask", return_value=block("guidance", {"text": "Go on."})):
            assert specs._check(repo, Run(), block("escalation", ESCALATION)) is not None
        assert config.call_args[0] == ("next", "proj")
    from fastapi import HTTPException
    # The Codex list unreadable, or a saved pick malformed (`"model": null`): the person, as before.
    for unreadable in (HTTPException(503, "codex list"), AttributeError("'NoneType' object has no attribute")):
        specs.update("proj", sid, escalations=[], fault=None)
        with patch("main.query.config", side_effect=unreadable), patch.object(handoff, "ask") as ask:
            assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
        assert not ask.called and "명세 모델을 확인할 수 없습니다" in specs.load("proj", sid)["fault"]
    # An unfinished oneshot approved before its approval kept the author asks the spec model its run pinned, and
    # only from a turn its stage's check owns: never a person's turn, never one at an owner gate.
    fixed, approved = {"model": "fable", "effort": "high"}, {"stage": "build", "design_head": "abc"}
    for o, person, asked in (({**approved, "models": {"spec": fixed}}, False, "author"),
                             ({**approved, "models": {"spec": fixed}}, True, "check"),
                             ({**approved, "stage": "r2", "models": {"spec": fixed}}, False, "check"),
                             ({"stage": "tests", "models": {"spec": fixed}}, False, "person"),   # no design approved
                             ({**approved, "models": {"spec": {"model": "", "effort": ""}}}, False, "person")):
        specs.update("proj", sid, oneshot={**o, "working": o["stage"]}, escalations=[], fault=None)
        with patch.object(handoff, "ask", return_value=block("guidance", {"text": "Go on."})) as ask, \
             patch("main.oneshot_spec.store"), patch("main.oneshot_needs.leaked", return_value=""), \
             patch("main.oneshot_build.send") as send, patch("main.oneshot_build.checked", return_value=None) as check:
            then = specs._check(repo, Run(person), block("escalation", ESCALATION))
        assert ask.called == (asked == "author") and check.called == (asked == "check")
        if asked == "author":   # the pinned model is asked, and its guidance is the builder's next turn
            assert ask.call_args[0][1] == fixed and then is not None
        else:
            assert then is None and not send.called
        assert asked != "person" or "명세 모델을 확인할 수 없습니다" in specs.load("proj", sid)["fault"]
    # A repair at the measurement is a build turn (plan 13): it goes up, and the guidance is sent as a build turn.
    specs.update("proj", sid, oneshot={**approved, "stage": "measure", "fix": "measure", "working": "build",
                                       "models": {"spec": fixed}}, escalations=[], fault=None)
    with patch.object(handoff, "ask", return_value=block("guidance", {"text": "Go on."})) as ask, \
         patch("main.oneshot_spec.store"), patch("main.oneshot_needs.leaked", return_value=""), \
         patch("main.oneshot_build.send") as send, patch("main.oneshot_build.checked", return_value=None):
        then = specs._check(repo, Run(), block("escalation", ESCALATION))
        assert ask.called and then is not None
        then()
    assert send.call_args[0][1] == "build"   # never under the measurement's `working`


def test_an_answer_outside_the_three_goes_to_the_person(task):
    repo, sid = task
    with patch.object(handoff, "ask", return_value="I think it is fine."):
        assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
    assert "하나로 답하지 않았다" in specs.load("proj", sid)["fault"]


def test_a_stop_at_the_revisions_save_owns_the_result(task):
    repo, sid = task
    run, loads, load = Run(), [], specs.load
    update = {"rev": 1, "reason": "r", "goal": "Another goal", "out": [], "done": ["x"]}

    def reloaded(*a):   # the Stop lands while the answer's spec is read back, before it is saved
        loads.append(a)
        if len(loads) == 2:
            run.halt.set()
        return load(*a)
    with patch.object(handoff, "ask", side_effect=lambda *a: loads.clear() or block("spec-update", update)), \
         patch.object(specs, "load", side_effect=reloaded), patch.object(specs, "again") as again:
        assert specs._check(repo, run, block("escalation", ESCALATION)) is None
    assert specs.load("proj", sid)["rev"] == 1 and not again.called


def test_a_stop_during_validation_returns_only_after_the_save(task):
    repo, sid = task
    run, order, checked = Run(), [], handoff.checked
    update = {"rev": 1, "reason": "r", "goal": "Another goal", "out": [], "done": ["x"]}

    def stop():   # as `work.stop`
        run.halt.set()
        with run.saving:
            pass
        order.append(("stopped", specs.load("proj", sid)["rev"]))

    def validating(*a, **k):   # the Stop is pressed while the revision is being checked
        stopper.start()
        stopper.join(0.3)
        order.append("validated")
        return checked(*a, **k)
    stopper = threading.Thread(target=stop)
    with patch.object(handoff, "ask", side_effect=lambda *a: block("spec-update", update)), \
         patch.object(handoff, "checked", side_effect=validating), patch.object(specs, "again") as again:
        then = specs._check(repo, run, block("escalation", ESCALATION))
        stopper.join(5)
        if then:   # the follow-up `work` runs once the worktree is released
            then()
    # Stop answered after the save it waited for, and the follow-up was skipped.
    assert order == ["validated", ("stopped", 2)] and not again.called


def test_whatever_halts_the_turn_ends_the_authors_turn(tmp_path):
    class Chat:
        def __init__(self, *a, **k):
            self.stopped = threading.Event()

        def say(self, text, halt):
            self.stopped.wait(5)
            yield SimpleNamespace(kind="error", text="stopped", meta={})

        def stop(self, halt):
            self.stopped.set()

        def close(self):
            pass
    run = Run()
    threading.Timer(0.2, run.halt.set).start()   # the review loop's Stop sets the halt and nothing else
    with patch("main.agent_session.ChatSession", Chat), pytest.raises(RuntimeError):
        handoff.ask(tmp_path, {"model": "opus"}, "", "", run)


def test_a_oneshot_escalation_that_goes_nowhere_leaves_the_stage_resumable(task):
    repo, sid = task
    specs.update("proj", sid, oneshot={"stage": "tests", "working": "tests"})
    run = Run()
    with patch("main.oneshot_spec.store") as store, patch("main.oneshot_needs.leaked", return_value=""):
        assert specs._check(repo, run, block("escalation", {"conflict": "x"})) is None
    assert store.return_value.stop.call_args[0][0] == "block" and run.checked


def test_a_oneshot_escalation_holding_a_secret_never_reaches_the_author_or_the_card(task):
    repo, sid = task
    specs.update("proj", sid, oneshot={"stage": "tests", "working": "tests"})
    run = Run()
    run.chat.hide = {"tok-31415926": "[N1]"}   # value → label, as `oneshot_needs.hidden` builds it
    with patch("main.oneshot_needs.leaked", return_value="`API_TOKEN` 이 답에 있다") as leaked, \
         patch.object(handoff, "ask") as ask, patch("main.oneshot_build.checked", return_value=None) as checked:
        assert specs._check(repo, run, block("escalation", {**ESCALATION, "question": "tok-31415926?"})) is None
    assert leaked.called and checked.called and not ask.called
    assert "tok-31415926" not in json.dumps(specs.load("proj", sid), ensure_ascii=False)
    # A clean escalation goes on. What the author's turn raises is a CLI's clipped stderr, which can start or end
    # inside the value, past the whole-value mask: the card keeps only the error's type.
    with patch("main.oneshot_needs.leaked", return_value=""), patch("main.oneshot_spec.store"), \
         patch.object(handoff, "ask", side_effect=RuntimeError("codex exited: 31415926 trace")):
        specs._check(repo, run, block("escalation", ESCALATION))
    saved = specs.load("proj", sid)
    assert "31415926" not in json.dumps(saved, ensure_ascii=False)
    assert saved["fault"] == "상위 모델 왕복이 실패했다 — RuntimeError"
    assert handoff.clipped("x", {"RuntimeError": "[N2]"}, "RuntimeError") == "[N2]"   # a name can be a value too
    # An author reply whose decoded value holds it is used for nothing: not saved, not sent on.
    escaped = "Here.\n\n```guidance\n{\"text\": \"use \\u0074ok-31415926\"}\n```\n"   # JSON's \u0074 is "t"
    assert "tok-31415926" not in escaped and "tok-31415926" in needs.decoded(escaped)
    with patch("main.oneshot_needs.leaked", return_value=""), patch("main.oneshot_spec.store"), \
         patch.object(handoff, "ask", return_value=escaped), patch.object(specs, "again") as again:
        specs._check(repo, run, block("escalation", ESCALATION))
    saved = specs.load("proj", sid)
    assert not again.called and saved["escalations"][-1]["answer"] == {"kind": "refused"}
    assert "tok-31415926" not in json.dumps(saved, ensure_ascii=False) and "비밀 값이 있어" in saved["fault"]
    # A need id the value meets is never written either: the refusal names nothing, and every exit is masked.
    run.chat.hide = {"n1": "[N1]"}
    specs.update("proj", sid, escalations=[])   # a fresh round: the earlier ones above used the round budget
    with patch("main.oneshot_needs.leaked", return_value=""), patch("main.oneshot_spec.store") as store, \
         patch.object(handoff, "ask", return_value="```guidance\n{\"text\": \"n1\"}\n```\n"):
        specs._check(repo, run, block("escalation", ESCALATION))
    stopped = store.return_value.stop.call_args[0][1]
    assert "n1" not in stopped.casefold().replace("[n1]", "") and "비밀 값이 있어" in stopped


def test_a_published_oneshots_escalation_is_scanned_as_it_decodes_before_the_author_sees_it(task):
    repo, sid = task
    specs.update("proj", sid, oneshot={"stage": "done"})   # published: the build checks own it no longer
    run = Run()
    run.chat.hide = {"tok-31415926": "[N1]"}
    seen = []
    with patch("main.oneshot_needs.leaked", side_effect=lambda p, s, h, final: seen.append(final) or "[N1] 답"), \
         patch.object(handoff, "ask") as ask:
        specs._check(repo, run, block("escalation", ESCALATION))
    assert seen and not ask.called and "[N1]" in specs.load("proj", sid)["fault"]
    # A spec-update is scanned the same way before it can save a revision.
    rev = specs.load("proj", sid)["rev"]
    with patch("main.oneshot_needs.leaked", return_value="[N1] 답") as leaked, patch.object(specs, "revise") as revise:
        specs._check(repo, run, block("spec-update", {"rev": rev, "reason": "tok-31415926", "out": [], "done": ["x"]}))
    assert leaked.called and not revise.called and specs.load("proj", sid)["rev"] == rev


def test_an_unfinished_oneshots_hold_gates_the_handoff_with_nothing_carried(task):
    repo, sid = task
    specs.update("proj", sid, oneshot={"stage": "tests", "working": "tests"})
    run = Run()   # no secrets carried this turn: the recorded hold still refuses (`still_tainted`)
    with patch("main.oneshot_needs.leaked", return_value="기록에 남아 있다") as leaked, \
         patch.object(handoff, "ask") as ask, patch("main.oneshot_build.checked", return_value=None) as checked:
        specs._check(repo, run, block("escalation", ESCALATION))
    assert leaked.call_args[0][2] is None and checked.called and not ask.called


def test_a_rewritten_goal_carries_the_task_and_a_promoted_range_is_checked_again(task, repo):
    repo, sid = task
    with patch.object(specs, "again", return_value=True):
        specs._check(repo, Run(person=True), block("spec-update", {"rev": 1, "reason": "owner", "goal": "Replace the login",
                                                                  "out": [], "done": ["x"]}))
    assert specs.load("proj", sid)["task"] == {"kind": "fix", "what": "Replace the login"}
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    kept = [{"ref": "a.txt:1-3", "role": "legacy"}]
    good = {"task": {"kind": "fix", "what": "x"}}
    assert handoff.checked(repo, {**good, "precedence": kept}, kept=kept)
    with pytest.raises(ValueError, match="줄 범위"):
        handoff.checked(repo, {**good, "precedence": [{"ref": "a.txt:1-3", "role": "current"}]}, kept=kept)


def test_a_stop_while_the_author_answers_applies_nothing_and_sends_nothing(task):
    repo, sid = task
    run = Run()
    with patch.object(handoff, "ask", side_effect=lambda *a: run.halt.set() or block("guidance", {"text": "Go."})), \
         patch.object(specs, "again") as again:
        assert specs._check(repo, run, block("escalation", ESCALATION)) is None
    assert not again.called and "사람이 멈춤" in specs.load("proj", sid)["fault"]
    assert specs.load("proj", sid)["escalations"][-1]["answer"]["kind"] == "stopped"


def test_a_repeated_guidance_is_a_new_answer_owed_to_the_loop(task):
    """PR #453 round 1: uncapped, the author can give the same guidance twice on one revision. An owed record
    equal to the last made the loop miss the second, ask for a report instead, and stop with it still owed."""
    repo, sid = task
    specs.update("proj", sid, state="고치는 중 R1")
    owed = []
    with patch.object(handoff, "ask", return_value=block("guidance", {"text": "Go on."})), \
         patch("main.loop.asked"), patch.object(specs, "again"):
        for _ in range(2):
            assert specs._check(repo, Run(), block("escalation", ESCALATION))() is None
            owed.append(specs.load("proj", sid)["handoff_owed"])
    assert owed[0]["text"] == owed[1]["text"] and owed[0] != owed[1]


def test_a_review_loop_takes_the_authors_revision_and_sends_its_turn_itself(task):
    """Held for the person, the author's revision never took effect while a review loop ran."""
    repo, sid = task
    original = specs.update("proj", sid, state="고치는 중 R1")["author"]
    pick = {"model": "sonnet", "effort": "high"}
    query.chosen("proj", "next", pick)
    update = {"rev": 1, "reason": "r", "goal": "Another goal", "out": [], "done": ["x"]}
    saves, save = [], specs.save
    with patch.object(handoff, "ask", return_value=block("spec-update", update)) as ask, \
         patch("main.loop.asked") as asked, patch.object(specs, "again") as again, \
         patch.object(specs, "save", side_effect=lambda s: saves.append(dict(s)) or save(s)):
        assert specs._check(repo, Run(), block("escalation", ESCALATION))() is None
        spec = specs.load("proj", sid)
        assert ask.call_args.args[1] == pick and spec["author"] == original
        assert (spec["rev"], spec["goal"], spec["state"]) == (2, "Another goal", "고치는 중 R1") and not asked.called
        assert spec["handoff_owed"] == {"kind": "spec-update", "rev": 2, "report_at": None,   # `loop.handed` sends it
                                        "at": spec["escalations"][-1]["ts"]}
        # The revision's own save carries its answer and the delivery it owes: none stands without the other.
        revised = [s for s in saves if s["rev"] == 2]
        assert revised and all(s.get("handoff_owed") and s.get("escalations") for s in revised)
        # A `split` is no answer: refused for the person, and no card of it is made.
        split = block("split", {"reason": "first", "spec": spec_block(slug="first-thing")})
        with patch.object(handoff, "ask", return_value=split):
            specs.update("proj", sid, escalations=[])
            assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
        assert specs.load("proj", "first-thing") is None and asked.call_count == 1
        # A prerequisite review's acceptance reports to its own controller: that answer stays the person's.
        specs.update("proj", sid, state="고치는 중 R1", fault=None, escalations=[], prerequisite_review={"id": "p"})
        with patch.object(handoff, "ask", return_value=block("guidance", {"text": "Go on."})):
            assert specs._check(repo, Run(), block("escalation", ESCALATION)) is None
        assert "선행 리뷰 중" in specs.load("proj", sid)["fault"] and asked.call_count == 2
        assert specs.load("proj", sid)["escalations"][-1]["answer"]["kind"] == "person"
        specs.update("proj", sid, state="고치는 중 R1", fault=None, prerequisite_review=None)
        # The repair's own goal change is still refused: the loop keeps its retries, nothing else sends one.
        assert specs._check(repo, Run(), block("spec-update", {**update, "rev": 2, "goal": "Mine"}))() is None
    assert asked.call_count == 3 and not again.called and specs.load("proj", sid)["rev"] == 2


def test_a_persons_turn_moves_the_task_with_the_goal(task):
    repo, sid = task
    change = {"rev": 1, "reason": "owner", "goal": "Another goal", "out": [], "done": ["x"],
              "task": {"kind": "change", "what": "Do the other thing"}}
    with patch.object(specs, "again", return_value=True):
        specs._check(repo, Run(person=True), block("spec-update", change))
    spec = specs.load("proj", sid)
    assert (spec["rev"], spec["goal"], spec["task"]["what"]) == (2, "Another goal", "Do the other thing")


def test_moved_entries_are_checked_in_the_authors_tree_and_standing_ones_never_again(task, tmp_path):
    repo, sid = task
    (tmp_path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    spec = specs.load("proj", sid)
    specs.revise(repo, spec, {"rev": 1, "reason": "r", "goal": spec["goal"], "out": [], "done": ["x"],
                              "precedence": [{"ref": "a.txt:1-2", "role": "current"}]}, author=True, checkout=tmp_path)
    (tmp_path / "a.txt").write_text("", encoding="utf-8")   # the standing range no longer fits
    spec = specs.load("proj", sid)
    specs.revise(repo, spec, {"rev": 2, "reason": "r", "goal": spec["goal"], "out": [], "done": ["y"],
                              "task": {"kind": "fix", "what": "Reworded"}}, author=True, checkout=tmp_path)
    assert specs.load("proj", sid)["precedence"] == [{"ref": "a.txt:1-2", "role": "current"}]


def test_a_role_that_is_no_word_is_a_validation_error(repo):
    with pytest.raises(ValueError, match="`role`"):
        handoff.checked(repo, {"task": {"kind": "fix", "what": "x"}, "precedence": [{"ref": "a.txt", "role": []}]})


def test_a_card_on_the_cli_default_names_the_model_it_ran_on():
    from main import query
    assert query.author({"model": "", "effort": ""}, {"model": "claude-sonnet-4-6"})["model"] == "claude-sonnet-4-6"


def test_approved_draft_gaps_are_work_and_obsolete_decisions_do_not_return(task):
    path, sid = task
    spec = specs.load("proj", sid)
    spec.update(oneshot={"stage": "tests", "revision": {"checkpoint": "old"},
                         "source_exclusions": [{"terms": ["retired"], "ts": 10}]},
                escalations=[{"ts": 8, "answer": {"value": "buy large quota"}}])
    question = handoff.question(spec, ESCALATION)
    assert "buy large quota" not in question and "retired" in question
    assert "draft fails" in question and handoff.DEFAULT_ESCALATE[0] not in question
    assert handoff.DEFAULT_ESCALATE[1] in question


def test_nested_author_usage_is_separate_with_no_double_charge_for_elapsed_time(monkeypatch):
    from main import oneshot_build

    report = {"tool_counts": {}}
    events = [SimpleNamespace(kind="tool", text="read", meta={"tool": "Read"}),
              SimpleNamespace(kind="done", text="guidance", meta={"tokens": {"in": 36, "out": 2}})]
    assert handoff.relay(events, lambda *args: None, "model", None, False, report) == ("guidance", "")
    monkeypatch.setattr(oneshot_build.time, "time", lambda: 15)
    run = SimpleNamespace(verify_head="", author_calls=[(True, 4, report)], started_at=5, events=[],
                          stage="tests", prompt_chars=30, codex=True)
    spend = oneshot_build.Turn._charge(run, {}, {"meta": {"tokens": {"in": 10, "out": 7}}})["spend"]
    assert spend["calls"] == 2 and spend["seconds"] == 10
    assert spend["usage"]["author"]["input"] == 36 and spend["usage"]["author"]["tools"] == 1
    assert spend["usage"]["tests"]["seconds"] == 6 and spend["usage"]["tests"]["input"] == 10


@pytest.mark.parametrize("shutdown", [True, False])
def test_handoff_distinguishes_restart_from_human_stop(shutdown):
    from main import runtime, oneshot_spec

    spec = {"id": "task", "repo": "proj", "oneshot": {"stage": "tests"}}
    with patch.object(runtime.stopping, "is_set", return_value=shutdown), patch.object(specs, "update", return_value=spec), \
            patch.object(specs, "failed"), patch.object(oneshot_spec, "store") as store:
        handoff.stopped(spec, Run(), [])
    reason, detail = store.return_value.stop.call_args.args
    assert reason == ("restart" if shutdown else "block")
    assert ("사람이 멈춤" in detail) != shutdown


def test_question_inlines_cited_excerpts_and_skips_private_files(task):
    repo, sid = task
    spec = specs.load("proj", sid)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "demo.py").write_text("\n".join(f"line_{i} = {i}" for i in range(1, 25)), encoding="utf-8")
    (repo / ".env").write_text("SECRET=never_show\n", encoding="utf-8")
    esc = {**ESCALATION, "where": ["src/demo.py:10-14", ".env:1-2", "../outside.txt:1"]}
    q = handoff.question(spec, esc)
    assert "### src/demo.py:" in q and "10: line_10 = 10" in q and "14: line_14 = 14" in q
    assert "SECRET=never_show" not in q and "### .env" not in q and "### ../outside.txt" not in q


def test_guidance_keeps_the_measurement_repair_on_its_build_lane(task):
    from main import oneshot_build, oneshot_spec

    repo, sid = task
    lane = {"id": "S2", "stage": "measure", "working": "build", "fix": "measure", "worktree": str(repo)}
    root = specs.update("proj", sid, oneshot={"stage": "measure", "slices": [lane]})
    spec = oneshot_spec.lane_view(root, "S2")
    answer = {"text": "Keep the write atomic."}
    entry = {"ts": 1.0, "rev": spec["rev"], "escalation": ESCALATION}
    with patch.object(oneshot_build, "send") as send:
        then = handoff.applied(repo, repo, Run(), spec, [], entry, block("guidance", answer))
        then()
    send.assert_called_once()
    assert send.call_args.args[:2] == ("proj", "build")
    assert send.call_args.args[2].count(answer["text"]) == 1
    saved = specs.load("proj", sid)
    assert saved["oneshot"] == root["oneshot"]
    assert saved["escalations"] == [{**entry, "answer": {"kind": "guidance", "value": answer}}]


def test_oneshot_guidance_during_review_repair_preserves_blocking_findings(task):
    from main import oneshot_build, oneshot_review

    repo, sid = task
    spec = specs.load("proj", sid)
    spec["oneshot"] = {"stage": "build", "fix": "review", "working": "build", "tests_head": "abc",
                       "contract": [], "gate": "pytest", "reviews": []}
    specs.save(spec)
    sent = []
    guidance_reply = '```guidance\n{"text": "Keep strict grounding."}\n```'
    run = Run()
    with patch.object(oneshot_review, "build_turn", return_value="FIX_P1_FINDINGS_HERE"), \
            patch.object(oneshot_build, "send", side_effect=lambda r, st, txt: sent.append((r, st, txt))):
        nxt = handoff.applied(repo, repo, run, spec, [], {"ts": 1.0, "rev": spec["rev"], "escalation": ESCALATION},
                              guidance_reply)
        assert callable(nxt)
        nxt()
    assert len(sent) == 1 and sent[0][1] == "build"
    assert "Keep strict grounding." in sent[0][2] and "FIX_P1_FINDINGS_HERE" in sent[0][2]


def test_prior_answer_ignores_empty_preflight_rejection_guidance():
    key = ["T32", "fixtures", "head1", "pin1", "design1", 1, {"model": "spec"}]
    stale = {
        "ts": 1.0, "conflict_key": key,
        "answer": {"kind": "guidance", "value": {"text": "Reproduce the failure. Server evidence: {}"}},
    }
    valid = {
        "ts": 2.0, "conflict_key": key, "preflight": {"cases": 1, "failed": []},
        "answer": {"kind": "guidance", "value": {"text": "Keep the existing test."}},
    }
    assert handoff.prior_answer([stale], {"target": "T32", "scope": "fixtures"}, key, {}, {}, SimpleNamespace(STARTED=1)) is None
    assert handoff.prior_answer([stale, valid], {"target": "T32", "scope": "fixtures"}, key, {}, {}, SimpleNamespace(STARTED=1)) is valid
