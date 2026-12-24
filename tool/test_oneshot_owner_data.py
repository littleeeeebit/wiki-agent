"""A oneshot build turn on a shared machine: the owner's data folders watched over it, its session marked, its
GPU jobs ended at its check (plan 15a)."""

import os
import threading
import time
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import gpu_queue
import owner_data
from main import oneshot, oneshot_build, oneshot_measure as measure, oneshot_owner_data as watched, oneshot_spec, \
    specs, work
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_build import SEND, TESTS, Turn, built_world, check, o, to_build, write  # noqa: F401
from test_oneshot_measure import ENV, at_measure, given  # noqa: F401
from test_oneshot_spec import fenced, world  # noqa: F401 — `world` is a fixture

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the watch is Windows'")


@pytest.fixture
def owner(built_world, tmp_path, monkeypatch):  # noqa: F811 — the imported fixture, requested by name
    """The world, its owner's data folder `AppData\\Roaming\\tree` already there, and no watch left over."""

    roaming, local = tmp_path / "AppData" / "Roaming", tmp_path / "AppData" / "Local"
    roaming.mkdir(parents=True)
    local.mkdir(parents=True)
    monkeypatch.setattr(owner_data, "bases", lambda: [roaming, local])
    (roaming / "tree").mkdir()
    yield (*built_world, roaming / "tree")
    for repo in list(watched._watches):
        watched.cleared(repo)


def begun(tree) -> None:
    """The watch `send` starts before the turn, for the fixture's turn (`Turn.token`)."""

    watched.begin("budget", tree, oneshot_spec.store("budget"), "turn", "x", None)


def test_a_change_refuses_the_turn_before_any_stage_is_saved_and_a_clean_retry_passes(owner):
    tree, sent, data = owner
    begun(tree)
    assert o()["owner_watch"]["turn"] == "turn"   # the hold, written before the turn is sent
    write(tree, "test_budget.py", TESTS)
    (data / "settings.json").write_text("{}", encoding="utf-8")   # the turn ran the product against real data
    then = check(tree)
    assert o()["stage"] == "tests" and o()["attempts"] == 1 and not o().get("tests_head")
    assert o()["owner_watch"] is None and "budget" not in watched._watches   # closed with the check
    then()
    assert sent[-1][:2] == ("budget", "tests") and "주인의 실제 데이터 폴더가 바뀌었다" in sent[-1][2]
    assert "settings.json" in sent[-1][2]
    begun(tree)
    to_build(tree, sent)   # nothing written there this time: the first clean retry passes


def test_a_contract_test_writing_there_is_read_before_the_tests_are_pinned(owner):
    tree, sent, data = owner
    begun(tree)
    write(tree, "test_budget.py", f"open(r'{data / 'cache.bin'}', 'w').write('x')\n" + TESTS)
    then = check(tree)
    assert o()["stage"] == "tests" and not o().get("tests_head")   # the gate ran, then the watch was read
    then()
    assert "cache.bin" in sent[-1][2]


def test_the_servers_last_command_before_the_tests_are_pinned_is_inside_the_window(owner):
    tree, sent, data = owner
    begun(tree)
    write(tree, "test_budget.py", TESTS)
    real = specs.sh

    last = []

    def sh(argv, cwd, *a, **k):   # the head read after the commit's status check: the last before the save
        if argv[:3] == ["git", "status", "--porcelain"] and "--" in argv:
            last.append(True)
        elif argv[:3] == ["git", "rev-parse", "HEAD"] and last:
            (data / "after.bin").write_text("x", encoding="utf-8")
        return real(argv, cwd, *a, **k)
    with patch.object(specs, "sh", sh):
        then = check(tree)
    assert o()["stage"] == "tests" and not o().get("tests_head")
    then()
    assert "after.bin" in sent[-1][2]


def test_a_question_after_a_change_is_refused_rather_than_asked(owner):
    tree, sent, data = owner
    to_build(tree, sent)
    begun(tree)
    (data / "x").write_text("x", encoding="utf-8")
    asked = fenced("choices", {"question": "합계는 세금 포함인가?", "options": [{"label": "포함"}, {"label": "제외"}]})
    then = check(tree, "물어본다.\n\n" + asked)
    assert (o().get("stopped") or {}).get("reason") != "asked" and then is not None
    then()
    assert sent[-1][1] == "build" and "주인의 실제 데이터 폴더가 바뀌었다" in sent[-1][2]


ESCALATION = "막혔다.\n\n" + fenced("escalation", {"conflict": "명세가 서로 맞지 않는다", "where": ["S3"],
                                                     "question": "어느 쪽인가?"})


def escalate(tree, turn=None, answer=None):
    """A build reply ending in a valid `escalation`, through `specs._check` as `work.run_turn` sends it, the spec's
    author recorded; only the author's request is stubbed, by `answer` (a callable), or refused when `None`."""

    from main import handoff
    specs.update("budget", oneshot.BRANCH, author={"model": "m", "cli": "claude"})
    asked = []
    ask = answer or (lambda *a, **k: asked.append(a) or "")   # the handoff catches a raise: each request is counted
    with patch.object(handoff, "ask", ask), patch.object(specs.channels, "repo_for", lambda r: tree), \
            patch.object(specs, "owner", lambda path: specs.load("budget", oneshot.BRANCH)):
        then = specs._check(tree, turn or Turn(), ESCALATION)
    assert not asked, "the author was asked"
    return then


def test_an_escalation_after_a_change_is_refused_rather_than_handed_up(owner):
    tree, sent, data = owner
    to_build(tree, sent)
    begun(tree)
    (data / "x").write_text("x", encoding="utf-8")
    then = escalate(tree)
    assert then is not None and not specs.load("budget", oneshot.BRANCH).get("escalations")
    then()
    assert sent[-1][1] == "build" and "주인의 실제 데이터 폴더가 바뀌었다" in sent[-1][2]
    assert o()["owner_watch"] is None and "budget" not in watched._watches


def test_a_change_while_the_author_answers_is_refused_and_the_answer_goes_unused(owner):
    tree, sent, data = owner
    to_build(tree, sent)
    begun(tree)

    def answer(*a, **k):   # the owner ran their copy while the author thought
        (data / "during.txt").write_text("x", encoding="utf-8")
        return fenced("guidance", {"text": "S3 쪽을 따른다."})
    then = escalate(tree, answer=answer)
    assert not specs.load("budget", oneshot.BRANCH).get("escalations")   # no ruling saved
    then()
    assert sent[-1][1] == "build" and "during.txt" in sent[-1][2] and "S3 쪽을 따른다" not in sent[-1][2]


def test_a_clean_escalation_reaches_the_author_and_its_answer_is_sent_on(owner):
    tree, sent, _ = owner
    to_build(tree, sent)
    begun(tree)
    then = escalate(tree, answer=lambda *a, **k: fenced("guidance", {"text": "S3 쪽을 따른다."}))
    assert specs.load("budget", oneshot.BRANCH)["escalations"][0]["answer"]["kind"] == "guidance"
    then()
    assert sent[-1][1] == "build" and "S3 쪽을 따른다" in sent[-1][2] and "budget" not in watched._watches


def test_a_persons_escalation_keeps_its_session_and_gpu_job(owner, tmp_path, monkeypatch):
    tree, sent, _ = owner
    to_build(tree, sent)
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    closed, turn = [], Turn(person=True)
    turn.chat = SimpleNamespace(id="c", parent_id=None, job_uuid="cd" * 16, close=lambda: closed.append(True))
    gpu_queue.wrapped("cd" * 16).parent.mkdir(parents=True)
    gpu_queue.wrapped("cd" * 16).write_text("", encoding="utf-8")
    escalate(tree, turn)
    assert closed == [] and gpu_queue.wrapped("cd" * 16).exists()   # outside a build turn nothing reads the mark


def test_an_escalation_ends_the_turns_gpu_jobs_and_closes_its_watch_before_and_after_the_author(owner, tmp_path,
                                                                                                  monkeypatch):
    tree, sent, _ = owner
    to_build(tree, sent)
    begun(tree)
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    closed, seen = [], []
    turn = Turn()
    turn.chat = SimpleNamespace(id="c", parent_id=None, job_uuid="ab" * 16, close=lambda: closed.append(True))
    gpu_queue.wrapped("ab" * 16).parent.mkdir(parents=True)
    gpu_queue.wrapped("ab" * 16).write_text("", encoding="utf-8")
    with patch.object(watched, "read", lambda repo: seen.append(list(closed)) or ""):
        escalate(tree, turn, answer=lambda *a, **k: fenced("guidance", {"text": "S3 쪽을 따른다."}))
    # Read before the author — the escalation's own, then the preflight's — and again after; the first closes the CLI.
    assert seen == [[True], [True], [True]] and not gpu_queue.wrapped("ab" * 16).exists()
    assert "budget" not in watched._watches   # and its watch closed after


def test_an_unforeseen_check_failure_saves_its_stop_with_what_the_watch_saw(owner):
    tree, sent, data = owner
    to_build(tree, sent)
    begun(tree)
    stage = oneshot_build.turn_stage(o())

    def broken(*a):
        (data / "during.bin").write_text("x", encoding="utf-8")   # the check's own command wrote there, then failed
        raise RuntimeError("임시 폴더를 지우지 못했다")
    with patch.dict(oneshot_build.STAGES, {stage: (broken, *oneshot_build.STAGES[stage][1:])}), \
            pytest.raises(RuntimeError):
        check(tree)
    detail = o()["stopped"]["detail"]
    assert "임시 폴더를 지우지 못했다" in detail and "during.bin" in detail


def test_a_refusal_whose_count_cannot_be_saved_leaves_the_turns_end_its_stop_and_reason(owner):
    tree, sent, data = owner
    to_build(tree, sent)
    begun(tree)
    stage, real, turn = oneshot_build.turn_stage(o()), oneshot_spec.store, Turn()

    def unsaved(repo):   # the attempt count's save fails
        store = real(repo)
        put = store.put
        store.put = lambda **fields: (_ for _ in ()).throw(OSError("disk")) if "attempts" in fields else put(**fields)
        return store
    with patch.dict(oneshot_build.STAGES, {stage: (lambda *a: "게이트 실패 — x", *oneshot_build.STAGES[stage][1:])}), \
            patch.object(oneshot_spec, "store", unsaved), pytest.raises(OSError):
        oneshot_build.checked(tree, turn, specs.load("budget", oneshot.BRANCH), "끝")
    assert turn.checked is False and "게이트 실패" in turn.stop_detail


def test_a_refusals_attempt_count_read_that_fails_still_sends_the_watched_refusal(owner):
    tree, sent, data = owner
    to_build(tree, sent)
    begun(tree)
    stage, was = oneshot_build.turn_stage(o()), o().get("attempts") or 0

    def head(path):   # the count's Git read: written there, then it failed
        (data / "count.bin").write_text("x", encoding="utf-8")
        raise OSError("git did not start")
    with patch.dict(oneshot_build.STAGES, {stage: (lambda *a: "게이트 실패 — x", *oneshot_build.STAGES[stage][1:])}), \
            patch.object(oneshot_build, "head", head):
        then = check(tree)
    assert then is not None and o()["attempts"] == was + 1   # counted, and the retry is still sent
    then()
    assert "게이트 실패" in sent[-1][2] and "count.bin" in sent[-1][2]


def test_a_turn_that_never_reached_its_check_tells_the_next_build_turn(owner):
    tree, _, data = owner
    begun(tree)
    (data / "late.txt").write_text("x", encoding="utf-8")
    watched.settle(SimpleNamespace(token="turn", repo="budget", turn="t1"), tree)
    assert "late.txt" in o()["owner_note"] and o()["owner_watch"] is None
    watched.settle(SimpleNamespace(token="other", repo="budget"), tree)   # another turn's end: nothing of this one
    told = []
    with stubbed(told):
        SEND("budget", "tests", "x")
    assert told[0].startswith("The server's watch of the owner's data folders") and "late.txt" in told[0]
    assert told[0].endswith("x") and o()["owner_note"] is None


def test_a_build_watch_verdict_is_masked_with_its_sessions_mask_before_it_is_saved(owner):
    tree, _, data = owner
    secret = "hunter2secret"   # a credential the turn held, spelled in a path it wrote
    chat = SimpleNamespace(hide={secret: "<KEY>"})
    watched.begin("budget", tree, oneshot_spec.store("budget"), "turn", "x", None, chat)
    (data / f"{secret}.txt").write_text("x", encoding="utf-8")
    assert "<KEY>.txt" in watched.read("budget") and secret not in watched.read("budget")
    watched.settle(SimpleNamespace(token="turn", repo="budget", turn="t1", chat=chat), tree)
    assert "<KEY>.txt" in o()["owner_note"] and secret not in o()["owner_note"]
    launched = "launch2secret"   # a measurement's secret a launch inside the window (`serve_check`) holds
    watched.begin("budget", tree, oneshot_spec.store("budget"), "turn", "x", None, chat)
    watched.also("budget", {launched: "<M1>"})
    (data / f"{launched}.txt").write_text("x", encoding="utf-8")
    assert "<M1>.txt" in watched.read("budget") and launched not in watched.read("budget")
    watched.also("budget", {"hunter2secretXYZ": "<M2>"})   # a launch's longer value holding the session's
    (data / "hunter2secretXYZ.txt").write_text("x", encoding="utf-8")
    assert "<M2>.txt" in watched.read("budget") and "XYZ" not in watched.read("budget")
    # In one window, the session's value changed in a path, and a launch's value its label `<KEY>` spells, while
    # the session's value is the launch's label: relabelled against both, neither shows, whatever the passes.
    watched.begin("budget", tree, oneshot_spec.store("budget"), "turn", "x", None, chat)
    watched.also("budget", {"KEY": secret})
    (data / f"{secret}-again.txt").write_text("x", encoding="utf-8")
    seen = watched.read("budget")
    assert "-again.txt" in seen and secret not in seen and "key" not in seen.lower()


def test_a_late_stop_of_a_measurement_says_its_own_attempts_verdict(measured):
    halt = measure.Halted()
    halt.seen, store = "이 턴 동안 주인의 실제 데이터 폴더가 바뀌었다 — `x`", oneshot_spec.store("budget")
    halt.set()
    with patch.dict(measure.HALTS, {"budget": halt}):
        assert measure.moved_repair("budget", store, "작업트리가 바뀌었다") is None   # the tree-moved callback
    assert "주인의 실제 데이터 폴더가 바뀌었다" in o()["stopped"]["detail"]


def stubbed(told: list):
    """`send`'s outside calls stubbed, the turn's text kept as `work.begin` got it, which then refuses it."""

    from contextlib import ExitStack

    def begin(path, chat, text, release, turn):
        told.append(text)
        raise RuntimeError("멈춤")

    stack = ExitStack()
    for target, name, value in (
            (work, "notice", lambda *a: None), (work, "remember", lambda *a, **k: None), (work, "begin", begin),
            (work, "session", lambda *a: SimpleNamespace(id="c", parent_id=None, repo="")),
            (oneshot, "role_config", lambda *a: {"model": "m", "effort": "e"}), (oneshot, "codex_role", lambda *a: False)):
        stack.enter_context(patch.object(target, name, value))
    return stack


def test_a_hold_no_watch_backs_stops_the_run_until_the_owner_resumes(owner):
    tree, _, _ = owner
    oneshot_spec.saved("budget", oneshot={"owner_watch": {"turn": "gone", "started": 1}})   # a server stopped mid-turn
    told = []
    with stubbed(told):
        SEND("budget", "tests", "x")
    assert told == [] and o()["stopped"]["detail"] == watched.LEFTOVER and str(tree) not in work._busy
    oneshot_spec.saved("budget", oneshot={"stopped": None, "working": "tests"})
    tree, sent, _ = owner
    oneshot_build.resume("budget")   # the owner's resume clears the hold and sends the turn (the fixture's `send`)
    assert sent[-1][:2] == ("budget", "tests") and o()["owner_watch"] is None
    with stubbed(told):
        SEND("budget", "tests", "x")
    assert len(told) == 1 and o()["stopped"]["detail"] != watched.LEFTOVER


def test_an_owners_turn_and_a_build_turn_each_start_the_cli_again_marked_only_for_the_build(owner, monkeypatch):
    tree, _, _ = owner
    monkeypatch.setattr(specs, "owner", lambda path: specs.load("budget", oneshot.BRANCH))
    made = []

    class Chat:
        is_codex, fast = False, False

        def __init__(self, path, env=None, bypass=False, **k):
            made.append(dict(env or {}))
            self.bypass, self.closed, self.read_roots = bypass, False, k["read_roots"]

        def reconfigure(self, model, effort):
            pass

        def close(self):
            self.closed = True

    with patch.object(work, "ChatSession", Chat), patch.dict(work._sessions, clear=True):
        build = work.session(tree, "opus", "low", False, "build")
        assert work.session(tree, "opus", "low", False, "build") is build   # the same role: the same CLI
        mine = work.session(tree, "opus", "low")
        again = work.session(tree, "opus", "low", False, "build")
    assert build.closed and mine.closed and not again.closed
    assert [e.get("WIKI_AGENT_ROLE") for e in made] == ["build", None, "build"]


@pytest.mark.parametrize("queued", [True, False])
def test_a_build_turn_that_queued_a_gpu_job_has_its_cli_closed_before_the_check(owner, tmp_path, monkeypatch, queued):
    tree, sent, _ = owner
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    closed = []
    turn = Turn()
    turn.chat = SimpleNamespace(id="c", parent_id=None, job_uuid="ef" * 16, close=lambda: closed.append(True))
    if queued:
        gpu_queue.wrapped("ef" * 16).parent.mkdir(parents=True)
        gpu_queue.wrapped("ef" * 16).write_text("", encoding="utf-8")
    write(tree, "test_budget.py", TESTS)
    assert oneshot_build.checked(tree, turn, specs.load("budget", oneshot.BRANCH), check.__globals__["told"]())
    assert closed == ([True] if queued else []) and not gpu_queue.wrapped("ef" * 16).exists()


# -- The server's own measurement -------------------------------------------------------------------------------

@pytest.fixture
def measured(at_measure, tmp_path, monkeypatch):  # noqa: F811 — the imported fixture, requested by name
    roaming = tmp_path / "AppData" / "Roaming"
    (roaming / "tree").mkdir(parents=True)
    monkeypatch.setattr(owner_data, "bases", lambda: [roaming])
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    (tmp_path / "load.json").write_text('{"cpu": 1, "ram": [1, 32], "gpus": [], "holders": []}', encoding="utf-8")
    monkeypatch.setenv("WIKI_AGENT_LOAD_FILE", str(tmp_path / "load.json"))
    given()
    return (*at_measure, roaming / "tree")


@pytest.mark.parametrize("wrong_input", [False, True])
def test_a_change_to_the_owners_folder_fails_the_servers_measurement(measured, wrong_input):
    tree, sent, data = measured
    real, read = measure.product.started, measure.report_of
    wrong = (lambda *a: {**read(*a), "input_error": {"input": "audio", "prompt": "x"}}) if wrong_input else read

    @contextmanager
    def writing(*a, **k):   # the program, once it runs, writes into the owner's real folder
        with real(*a, **k) as build:
            (data / "state.db").write_text("x", encoding="utf-8")
            yield build

    # the script may also say an input was wrong: the change still fails it, never the owner's input stop
    with patch.object(measure.product, "started", writing), patch.object(measure, "report_of", wrong):
        measure.measure("budget", "owner")
    record = o()["measures"][-1]
    assert record["status"] == "failed" and "주인의 실제 데이터 폴더가 바뀌었다" in record["error"]
    assert "input_error" not in record
    assert "state.db" in record["error"] and sent[-1][1] == "build"


@pytest.mark.parametrize("then", ["teardown", "stale", "halt"])
def test_a_measurements_watch_verdict_is_masked_and_kept_past_a_teardown_error_or_a_stale_result(measured, then):
    tree, sent, data = measured
    real, env = measure.product.started, measure.env_of
    secret = "hunter2secret"   # held in the measurement's mask, and part of a path the program writes

    @contextmanager
    def writing(*a, **k):
        with real(*a, **k) as build:
            (data / f"{secret}.db").write_text("x", encoding="utf-8")
            if then == "halt":   # the owner stops the measurement
                a[4].set()
            elif then == "stale":
                measure.give("budget", "M2", measure.Value(value="replacement", head=o()["built_head"],
                                                            env=ENV, kind="secret"))
            yield build
        if then == "teardown":   # the program's exit is not proven
            raise RuntimeError("exit unproven")

    with patch.object(measure.product, "started", writing), \
            patch.object(measure, "env_of", lambda *a: (env(*a)[0], {**env(*a)[1], secret: "<KEY>"})), \
            patch.object(measure, "launch") as launch, \
            patch.dict(measure.HALTS, {"budget": measure.Halted()}):   # as `start` makes it; never left set
        measure.measure("budget", "owner")
    launch.assert_not_called()
    if then == "stale":
        assert o()["measures"][-1]["status"] == "stale"
    detail = o()["stopped"]["detail"]
    assert "주인의 실제 데이터 폴더가 바뀌었다" in detail and "<KEY>.db" in detail and secret not in detail
    assert secret not in json.dumps(o().get("measures") or [], ensure_ascii=False)
    assert "<KEY>.db" in o()["owner_note"]   # whatever ended it, the next build turn is told
    if then == "halt":   # a retry, no build between, sees another path: both are kept; its stop says only its own
        (data / f"{secret}.db").unlink()
        with patch.object(measure.product, "started", writing), \
                patch.dict(measure.HALTS, {"budget": measure.Halted()}):
            secret, first = "other", o()["owner_note"]
            measure.measure("budget", "owner")
        assert first in o()["owner_note"] and "other.db" in o()["owner_note"]
        assert "other.db" in o()["stopped"]["detail"] and "<KEY>.db" not in o()["stopped"]["detail"]


def test_a_measurement_behind_another_gpu_job_shows_its_place_and_starts_after_it(measured):
    from main import oneshot_kept

    tree, sent, _ = measured
    hold, holding = threading.Event(), threading.Event()

    def agent_job():
        with gpu_queue.held("agent job", say=lambda line: None):
            holding.set()
            hold.wait(60)

    ahead = threading.Thread(target=agent_job)
    ahead.start()
    holding.wait(30)
    oneshot_spec.saved("budget", oneshot={"working": "measure"})
    runner = threading.Thread(target=measure.measure, args=("budget", "owner"))
    runner.start()
    try:
        deadline = time.monotonic() + 30
        while (oneshot_kept.shown(specs.load("budget", oneshot.BRANCH))["measure"]["running"] or {}).get("gpu") != 1:
            assert time.monotonic() < deadline, "the card never showed the place"
            time.sleep(0.05)
        assert not o().get("measures")   # nothing launched while it waits
    finally:
        hold.set()
        ahead.join(30)
        runner.join(120)
    assert o()["measures"][-1]["status"] == "owner"
