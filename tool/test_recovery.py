"""Research before another nonconverging fix (`docs/plans/reliability/8-recovery.md`):
the triggers read off counted rounds and server finding ids, the barrier in
`loop.corrected` that sends no correction while research is owed, the bounded
research turn and its committed page, and the stops a person resumes.

The research host is `test_planning.Host` behind `recovery.ChatSession`; the
review loop runs as in `test_loop.py`, whose fixtures are borrowed.
"""
# ruff: noqa: F811 — a borrowed fixture is named again by each test that takes it

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.chat_events import Event
from agent.chat_session import ChatSession
from main import handoff, loop, recovery, specs, work
from test_loop import (Reviewer, allow, commit, denied, fixed, git, meta, pr_spec, template,  # noqa: F401
                       waited, world)
from test_main import client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_planning import SOURCE, Host
from test_specs import Worker, fresh_workers  # noqa: F401 — the fixture is autouse

FINDING = "[P1] a.txt:1 — wrong path"
OTHER = "[P1] b.txt:2 — leaks a handle"
LIMITS = {"seconds": 600, "calls": 3, "tokens": 100_000}
FOUND = {"problem": "The loader reads a relative path.", "failed_fixes": ["Round 1 joined the path twice."],
         "hypothesis": "The working directory differs under the gate.", "theory": "Paths resolve against the cwd.",
         "applicability": "a.txt is opened by name.", "counterevidence": [], "alternatives": ["Pin the cwd."],
         "experiment": "Run the gate from another folder.", "limits": "Only one platform checked.",
         "sources": [SOURCE], "claims": [{"id": "C1", "text": "cwd decides", "sources": ["S1"], "kind": "source"}]}


@pytest.fixture(autouse=True)
def fresh_hosts():
    Host.replies, Host.made = [], []


def researched(found=FOUND) -> str:
    return "Researched.\n\n```recovery-research\n" + json.dumps(found) + "\n```"


def item(fid, disposition=None, grade="P1", head=FINDING) -> dict:
    return {"grade": grade, "file": "a.txt", "line": 1, "head": head, "body": "", "id": fid,
            "disposition": disposition}


def rnd(n: int, *items, stale=False) -> dict:
    out = {"n": n, "head": f"{n:040x}", "base": "main", "verdict": "deny", "items": list(items),
           "findings": {g: sum(i["grade"] == g for i in items) for g in ("P0", "P1", "P2")}}
    return {**out, "stale": True} if stale else out


# -- the trigger -----------------------------------------------------------------------


F2 = item("F2", head=OTHER)


def raised(*ids_per_round) -> list[dict]:
    """Counted rounds 1, 2, ... raising the serious finding ids given for each."""
    return [rnd(n, *(item(fid, "fixed", head=f"[P1] {fid}:1 — x") for fid in ids)) for n, ids in
            enumerate(ids_per_round, 1)]


@pytest.mark.parametrize("rounds, state, expected", [
    # Three times is still fixing; the fourth raise researches, in whatever rounds it came.
    (raised(["F1"], ["F1"], ["F1"]), {}, []),
    (raised(["F1"], ["F1"], ["F1"], ["F1"]), {}, [("F1", "recurrence", [1, 2, 3, 4])]),
    (raised(["F1"], ["F2"], ["F1"], [], ["F1"], ["F1"]), {}, [("F1", "recurrence", [1, 3, 5, 6])]),
    # A repeat after a researched fix researches again; `prepared` stops it past `CYCLES`.
    (raised(["F1"], ["F1"], ["F1"], ["F1"], ["F1"]), {}, [("F1", "recurrence", [1, 2, 3, 4, 5])]),
    # Only the last round's findings are owed; one raised four times earlier and gone is not.
    (raised(["F1"], ["F1"], ["F1"], ["F1"], ["F2"]), {}, []),
    # Two issues at their fourth at once: both are owed, in the round's order.
    (raised(["F1", "F2"], ["F1", "F2"], ["F1", "F2"], ["F2", "F1"]), {},
     [("F2", "recurrence", [1, 2, 3, 4]), ("F1", "recurrence", [1, 2, 3, 4])]),
    # P2 is never serious; a finding without an id never matches another.
    ([rnd(n, item("F1", grade="P2")) for n in range(1, 5)], {}, []),
    ([rnd(n, item(None)) for n in range(1, 5)], {}, []),
    # A ruled issue is the person's call now.
    (raised(["F1"], ["F1"], ["F1"], ["F1"]), {"F1": {"phase": "ruled"}}, []),
])
def test_the_fourth_raise_of_one_serious_id_triggers(rounds, state, expected):
    assert [(t["issue"], t["kind"], t["rounds"]) for t in recovery.trigger(rounds, state)] == expected


def test_a_stale_round_is_not_counted():
    rounds = raised(["F1"], ["F1"], ["F1"])
    spec = {"rounds": [*rounds, {**rnd(4, item("F1")), "stale": True}]}
    assert recovery.trigger(loop.counted(spec), {}) == []
    spec["rounds"].append(rnd(4, item("F1")))
    assert recovery.trigger(loop.counted(spec), {})[0]["rounds"] == [1, 2, 3, 4]


def test_each_new_cycle_reads_the_settings_unless_a_person_gave_limits(world):
    fifth = [*FOUR[:3], rnd(4, item("F1", "fixed")), rnd(5, item("F1"))]
    auto = {**recovery.fresh("F1"), "cycles_started": 1, "phase": "fixed", "limits": dict(LIMITS),
            "limits_from": "settings"}
    for name, state, expected in (("auto", auto, {"seconds": 1200, "calls": 80, "tokens": 400_000}),
                                  ("person", {**auto, "limits_from": "person"}, LIMITS),
                                  ("legacy", {k: v for k, v in auto.items() if k != "limits_from"}, LIMITS)):
        lp, spec = correcting(world, f"cycle-{name}", {"F1": state}, rounds=fifth)
        with patch.object(recovery, "defaults", return_value={"seconds": 1200, "calls": 80, "tokens": 400_000}), \
                patch.object(recovery, "research", return_value=False) as research:
            recovery.prepared(lp, spec, Path(spec["worktree"]))
        got = research.call_args.args[4]
        assert got["cycles_started"] == 2 and got["limits"] == expected, name


def test_a_cycle_claimed_for_unnamed_findings_before_still_resumes_on_them():
    spec = {"rounds": [rnd(7, item(None, head="[P1] original issue"))],
            "recovery": {recovery.LEGACY: {**recovery.fresh(recovery.LEGACY), "trigger": {"kind": "backstop", "rounds": [7]},
                                           "active": {"cycle": 1, "round": 7, "head": rnd(7)["head"]}}}}
    s = spec["recovery"][recovery.LEGACY]
    assert "original issue" in recovery.asked(spec, recovery.LEGACY, s)
    assert recovery.trigger(loop.counted({"rounds": [rnd(n, item(None)) for n in range(1, 6)]}), {}) == []


def test_the_settings_give_the_limits_and_take_only_positive_ones():
    assert recovery.defaults() == {"seconds": 600, "calls": 40, "tokens": 200_000}
    web = client()
    assert web.get("/api/recovery/settings").json() == recovery.SETTINGS
    body = {"research_seconds": 300, "research_calls": 10, "research_tokens": 50_000}
    assert web.post("/api/recovery/settings", json=body).json() == body
    assert recovery.defaults() == {"seconds": 300, "calls": 10, "tokens": 50_000}
    assert web.post("/api/recovery/settings", json={**body, "research_calls": 0}).status_code == 400
    assert recovery.defaults()["calls"] == 10


def test_limits_are_positive_finite_and_never_assumed():
    assert recovery.limited({"seconds": 1, "calls": 2.0, "tokens": 3}) == {"seconds": 1.0, "calls": 2, "tokens": 3}
    for bad in (None, {}, {**LIMITS, "seconds": 0}, {**LIMITS, "calls": -1}, {**LIMITS, "tokens": float("inf")},
                {**LIMITS, "calls": True}, {**LIMITS, "seconds": "600"}, {**LIMITS, "calls": 0.5},
                {**LIMITS, "tokens": 10.5}):
        with pytest.raises(ValueError):
            recovery.limited(bad)


def test_the_research_block_is_checked(tmp_path):
    assert recovery.read(researched(), tmp_path)["claims"][0]["sources"] == ["S1"]
    for broken, why in (("no block", "블록"), (researched({**FOUND, "hypothesis": " "}), "hypothesis"),
                        (researched({**FOUND, "alternatives": "one"}), "alternatives"),
                        (researched({**FOUND, "claims": []}), "claims"),
                        (researched({**FOUND, "claims": [{**FOUND["claims"][0], "sources": ["S9"]}]}), "출처"),
                        (researched({**FOUND, "claims": [{**FOUND["claims"][0], "kind": "fact"}]}), "kind"),
                        (researched({**FOUND, "sources": [{**SOURCE, "url": "docs/missing.md"}]}), "URL")):
        with pytest.raises(ValueError, match=why):
            recovery.read(broken, tmp_path)


def test_research_rejects_uncatalogued_shell_examples_before_commit():
    assert "uncatalogued shell commands" in recovery.PROMPT
    state = {"trigger": {"kind": "repeat", "rounds": [1, 2]}, "active": {"cycle": 1, "round": 2}}
    root = Path(__file__).resolve().parents[1]
    page = recovery.rendered({}, "F1", state, FOUND)
    assert recovery.checked_page(root, page) == page
    unsafe = recovery.rendered({}, "F1", state, {**FOUND, "experiment": "Try `pytest example.py --uncatalogued`."})
    with pytest.raises(ValueError, match="uncatalogued"):
        recovery.checked_page(root, unsafe)


def test_the_page_goes_to_research_or_the_plan_folder():
    assert recovery.page_of({"id": "Fix-X"}, "F1", 2) == "docs/research/review-fix-x-f1-2.md"
    assert recovery.page_of({"id": "p", "planning": {"artifact_root": "docs/plans/p"}}, "unidentified", 1) \
        == "docs/plans/p/research-unidentified-1.md"


def test_the_next_counted_round_closes_a_researched_fix():
    state = {"F1": {**recovery.fresh("F1"), "attempts": [{"status": "fixed", "round": 2, "outcome": None}]}}
    assert recovery.observed({"recovery": state}, rnd(2, item("F1"))) is None, "the fixed round itself is not after it"
    assert recovery.observed({"recovery": state}, rnd(3, item("F1")))["F1"]["attempts"][0]["outcome"]["result"] \
        == "repeated"
    assert recovery.observed({"recovery": state}, rnd(3))["F1"]["attempts"][0]["outcome"]["result"] == "cleared"
    assert state["F1"]["attempts"][0]["outcome"] is None, "the loaded spec is not changed in place"


def test_resume_takes_limits_accepts_unknown_spend_or_records_a_ruling():
    s = recovery.fresh("F1")
    with pytest.raises(ValueError, match="멈춘"):
        recovery.resumed({"recovery": {"F1": s}}, LIMITS, "")
    s["phase"] = "limits"
    with pytest.raises(ValueError):
        recovery.resumed({"recovery": {"F1": s}}, None, "")
    assert recovery.resumed({"recovery": {"F1": s}}, LIMITS, "")["recovery"]["F1"]["phase"] == "required"
    # One stop for two issues without limits: one `[계속]` gives each its own allowance.
    both = recovery.resumed({"recovery": {"F1": s, "F2": {**s, "issue_id": "F2"}}}, LIMITS, "")["recovery"]
    assert both["F1"]["limits"] == both["F2"]["limits"] == LIMITS
    spent = {**s, "phase": "budget", "limits": LIMITS, "spent": {"seconds": 10.0, "calls": 3, "tokens": 50},
             "active": {"cycle": 1, "status": "researching"}}
    with pytest.raises(ValueError, match="이미 쓴"):
        recovery.resumed({"recovery": {"F1": spent}}, LIMITS, "")
    assert recovery.resumed({"recovery": {"F1": spent}}, {**LIMITS, "calls": 5}, "")["recovery"]["F1"]["phase"] \
        == "researching"
    unknown = {**spent, "phase": "unknown", "spent": {**spent["spent"], "unknown": True},
               "active": {"cycle": 1, "status": "researched"}}
    back = recovery.resumed({"recovery": {"F1": unknown}}, None, "")["recovery"]["F1"]
    assert back["spent"]["accepted"] and back["limits"] == LIMITS and back["phase"] == "fixing"
    assert not unknown["spent"].get("accepted"), "the loaded spec is not changed in place"
    out = {**s, "phase": "exhausted"}
    with pytest.raises(ValueError, match="적어야"):
        recovery.resumed({"recovery": {"F1": out}}, None, "")
    fields = recovery.resumed({"recovery": {"F1": out}, "rulings": ["earlier"]}, None, "defer F1 to PR 9")
    assert fields["recovery"]["F1"]["phase"] == "ruled" and fields["rulings"] == ["earlier", "F1: defer F1 to PR 9"]


def test_a_restart_marks_an_inflight_turn_s_spend_unknown():
    s = {**recovery.fresh("F1"), "active": {"cycle": 1, "inflight": True}}
    assert recovery.interrupted({"recovery": {"F1": recovery.fresh("F1")}}) is None
    marked = recovery.interrupted({"recovery": {"F1": s}})["F1"]
    assert marked["spent"]["unknown"] and not marked["active"]["inflight"]


def test_the_stop_reason_is_the_loop_s():
    assert loop.Why.RECOVERY.value == recovery.WHY


# -- the barrier, end to end ------------------------------------------------------------


def test_the_fourth_raise_is_researched_with_the_settings_limits_and_committed_before_the_fix(world):
    author = {"model": "codex:gpt-6-astra", "effort": "high"}
    spec = pr_spec(world, "recur", 7, author=author, cell={"model": "deepseek-flash", "effort": ""})
    sid, page = spec["id"], "docs/research/review-recur-f1-1.md"
    order = []
    again = denied([FINDING], meta(("loader", "reads its file", "F1")))
    Reviewer.replies = [denied([FINDING], meta(("loader", "reads its file"))), again, again, again, allow]

    def research(text, halt):
        order.append("research")
        assert "Round 4" in text and "Correction then: fixed" in text
        assert "uncatalogued shell commands" in text
        assert spec["goal"] in text
        return researched()

    def recorded(path, halt):
        order.append("fix")
        assert git(path, "log", "-1", "--format=%s").startswith("docs: research F1"), "the page is committed first"
        body = (path / page).read_text(encoding="utf-8")
        assert recovery.PENDING in body and "## Hypothesis" in body
        (path / page).write_text(body.replace(recovery.PENDING, "Observed: the gate passes from another folder "
                                              "with test_fix.py at the fix commit."), encoding="utf-8")
        return fixed((FINDING, "fixed"), name="fix-cwd.txt")(path, halt)

    Worker.replies = [fixed((FINDING, "fixed")), fixed((FINDING, "fixed")), fixed((FINDING, "fixed")), recorded]
    Host.replies = [research]
    with patch.object(recovery, "ChatSession", Host):
        loop.kick("proj", sid)
        waited(lambda: not loop._loops)
    done = specs.load("proj", sid)
    assert done["state"] == "머지 가능" and len(done["rounds"]) == 5, done["stopped"]
    assert order == ["research", "fix"], "no person was asked for limits; the fourth fix waited for the page"
    assert Host.made[0].tools == recovery.TOOLS
    assert (Host.made[0].model, Host.made[0].effort) == (author["model"], author["effort"])
    assert Worker.made[-1].model == "deepseek-flash"
    assert "`F1` (recurrence, rounds [1, 2, 3, 4]), cycle 1 of 2" in Worker.made[-1].heard[-1]
    assert page in git(world.origin, "diff", "--name-only", "main", sid).splitlines(), "the page is in the fix PR"
    s = done["recovery"]["F1"]
    assert s["phase"] == "fixed" and s["cycles_started"] == 1 and s["active"] is None
    assert s["limits"] == recovery.defaults()
    attempt = s["attempts"][0]
    assert (attempt["researcher"], attempt["researcher_source"], attempt["research_cell"]) == (
        author, "spec_author", Host.made[0].id)
    assert s["attempts"][0]["outcome"]["result"] == "cleared" and s["attempts"][0]["page"] == page
    assert s["spent"]["calls"] == 1 and s["spent"]["tokens"] == 15 and not s["spent"]["unknown"]


# -- the stops, against a spec the loop left mid-correction ------------------------------


FOUR = [rnd(1, item("F1", "fixed")), rnd(2, item("F1", "fixed")), rnd(3, item("F1", "fixed")), rnd(4, item("F1"))]


def correcting(w, name: str, recovery_state: dict, rounds=None) -> tuple[SimpleNamespace, dict]:
    spec = pr_spec(w, name, 7)
    spec.update(state=f"고치는 중 R{len(rounds or FOUR)}", recovery=recovery_state, rounds=rounds or FOUR)
    specs.save(spec)
    return SimpleNamespace(repo="proj", sid=name, halt=threading.Event(), run=None, born=None), spec


def prepared(lp, spec) -> tuple[dict | None, dict]:
    with patch.object(recovery, "ChatSession", Host):
        got = recovery.prepared(lp, spec, Path(spec["worktree"]))
    return got, specs.load("proj", lp.sid)


@pytest.mark.parametrize("missing", [{}, {"model": " ", "effort": ""}])
def test_missing_author_waits_then_reuses_the_configured_spec_model_on_retry(world, missing):
    lp, spec = correcting(world, "legacy-route", {})
    with patch.object(handoff, "configured", return_value=missing):
        got, after = prepared(lp, spec)
    issue = after["recovery"]["F1"]
    assert got is None and issue["phase"] == "host" and issue["spent"]["calls"] == 0 and not Host.made

    def resumed(card):
        return specs.update("proj", lp.sid, **recovery.resumed(card, None, ""), state="고치는 중 R4")

    author = {"model": "opus", "effort": "high"}
    Host.replies = [cut_turn, researched()]
    with patch.object(handoff, "configured", return_value=author):
        got, after = prepared(lp, resumed(after))
    assert got is None and after["recovery"]["F1"]["active"]["researcher_source"] == "project_settings"
    with patch.object(handoff, "configured", side_effect=AssertionError("already selected")):
        got, after = prepared(lp, resumed(after))
    assert got and [chat.model for chat in Host.made] == ["opus", "opus"]
    assert got[0]["cycles_started"] == 1 and got[0]["spent"]["calls"] == 2


def test_two_cycles_then_the_person_decides(world):
    lp, spec = correcting(world, "spent", {"F1": {**recovery.fresh("F1"), "cycles_started": 2, "limits": LIMITS}})
    got, after = prepared(lp, spec)
    assert got is None and after["stopped"]["reason"] == recovery.WHY and "2번" in after["stopped"]["detail"]
    assert after["recovery"]["F1"]["phase"] == "exhausted" and after["recovery"]["F1"]["cycles_started"] == 2
    assert not Host.made, "no third cycle"


@pytest.mark.parametrize("provider", ["claude", "codex", "exec"])
@pytest.mark.parametrize("outcome", ["failed", "unfinished", "completed"])
def test_format_retry_repeats_the_full_request_and_needs_its_own_web_evidence(world, provider, outcome):
    lp, spec = correcting(world, "retry-context", {})
    spec["author"] = {"model": "sonnet", "effort": ""}
    session = ChatSession(Path(spec["worktree"]), model="sonnet" if provider == "claude" else "codex:astra",
                          isolated=provider == "exec")
    send = session._events.put
    if provider == "claude":
        send({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "search",
                                                           "name": "WebSearch", "input": {"query": "paths"}}]}})
        send({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "other",
                                                      "content": "unrelated"}]}})
        if outcome != "unfinished":
            send({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "search",
                                                          "is_error": outcome == "failed", "content": outcome}]}})
    else:
        for phase in ["started"] if outcome == "unfinished" else ["started", "completed"]:
            item = {"id": "search", "type": "webSearch" if session.app else "web_search", "query": "paths"}
            if phase == "completed" and outcome == "failed":
                item["status"] = "failed"
            send({"method": "item/" + phase, "params": {"item": item}} if session.app else
                 {"type": "item." + phase, "item": item})
    send({"type": "__closed__"})
    events = [event for event in session._drain() if event.kind == "tool"]
    Host.replies = ["no block", (researched(), events, {"in": 1, "out": 1})]
    got, stopped = prepared(lp, spec)
    first, retry = Host.made
    assert first.closed and retry.closed and first.id != retry.id
    assert retry.heard[0].startswith(first.heard[0]) and "Your answer could not be read" in retry.heard[0]
    assert "Round 4" in retry.heard[0] and spec["goal"] in retry.heard[0]
    assert stopped["recovery"]["F1"]["spent"]["calls"] == 2
    page = Path(spec["worktree"]) / recovery.page_of(spec, "F1", 1)
    if outcome == "completed":
        assert got and page.is_file()
    else:
        assert not got and stopped["recovery"]["F1"]["phase"] == "web_unavailable" and not page.exists()
        if outcome == "failed":
            assert "모두 실패" in stopped["stopped"]["detail"]


def test_quota_stops_once_then_only_the_researcher_switches_on_resume(world):
    lp, spec = correcting(world, "research-switch", {})
    author = {"model": "agy:gemini-test", "effort": ""}
    worker = {"model": "opus", "effort": "medium"}
    spec = specs.update("proj", lp.sid, author=author, cell=worker, reviewer=worker)

    def exhausted(self, text, halt):
        yield Event("tool", "web", {"tool": "WebSearch"}, self.id)
        yield Event("done", "Individual quota reached.", {"quota_exhausted": True, "error": True,
                                                         "tokens": {"in": 10, "out": 2}}, self.id)

    with patch.object(Host, "say", exhausted):
        got, stopped = prepared(lp, spec)
    issue = stopped["recovery"]["F1"]
    assert not got and issue["phase"] == "quota" and issue["spent"]["calls"] == 1
    assert len(Host.made) == 1 and issue["active"]["researcher"] == author
    assert "할당량" in stopped["stopped"]["detail"] and not issue["active"]["inflight"]

    web = client()
    url = f"/api/specs/{lp.sid}/resume"
    choice = {"model": "codex:astra", "effort": "high"}
    models = [{"id": choice["model"], "efforts": [{"id": "high"}]}]
    with patch.object(loop.channels, "codex_models", return_value=models), patch.object(loop, "kick"):
        assert web.post(url, json={"research_model": {**choice, "effort": "invalid"}}).status_code == 400
        assert specs.load("proj", lp.sid)["recovery"] == stopped["recovery"]
        answer = web.post(url, json={"research_model": choice, "cell": {"model": "haiku"}})
        assert answer.status_code == 200, answer.text
    card = specs.load("proj", lp.sid)
    assert card["cell"] == card["reviewer"] == worker and card["author"] == author
    assert card["research_model"] == choice
    loop.store(research_models={"proj": {"model": "sonnet", "effort": ""}})
    Host.replies = ["invalid block", researched()]
    got, after = prepared(lp, card)
    issue = got[0]
    assert issue["cycles_started"] == 1 and issue["spent"]["calls"] == 3 and issue["spent"]["tokens"] > 12
    assert issue["active"]["researcher_source"] == "task" and issue["active"]["researcher"] == choice
    assert [chat.model for chat in Host.made] == ["agy:gemini-test", "codex:astra", "codex:astra"]
    assert (Path(after["worktree"]) / issue["active"]["page"]).is_file()


def test_project_researcher_and_task_reset_leave_other_models_and_projects_alone(world):
    lp, spec = correcting(world, "project-research", {})
    spec = specs.update("proj", lp.sid, author={"model": "haiku"}, research_model={"model": "opus"})
    web = client()
    settings = "/api/loop/settings"
    other = {"model": "opus", "effort": ""}
    loop.store(research_models={"elsewhere": other}, review_models={"proj": other})
    choice = {"model": "sonnet", "effort": "high"}
    body = {"repo": "proj", "research_model": choice, "rounds": 1, "concurrent": 1}
    saved = web.post(settings, json=body).json()
    assert saved["research_models"] == {"proj": choice, "elsewhere": other}
    assert saved["review_models"] == {"proj": other}
    Host.replies = [cut_turn, cut_turn, researched()]
    _, stopped = prepared(lp, spec)
    with patch.object(loop, "kick"):
        reply = web.post(f"/api/specs/{lp.sid}/resume", json={"research_model": {"model": ""}})
        assert reply.status_code == 200, reply.text
    _, stopped = prepared(lp, specs.load("proj", lp.sid))
    assert stopped["recovery"]["F1"]["active"]["researcher_source"] == "project"
    assert web.post(settings, json={**body, "research_model": {"model": ""}}).status_code == 200
    got, _ = prepared(lp, specs.update("proj", lp.sid, **recovery.resumed(stopped, None, ""), state="고치는 중 R4"))
    assert got and [chat.model for chat in Host.made] == ["opus", "sonnet", "haiku"]


def test_a_cut_turn_s_spend_is_unknown_until_the_person_accepts_it(world):
    active = {"cycle": 1, "round": 4, "head": rnd(4)["head"], "status": "researching", "inflight": True}
    lp, spec = correcting(world, "cut", {"F1": {**recovery.fresh("F1"), "cycles_started": 1, "limits": LIMITS,
                                                "active": active, "phase": "researching"}})
    got, after = prepared(lp, spec)
    assert got is None and after["recovery"]["F1"]["phase"] == "unknown"
    assert after["recovery"]["F1"]["spent"]["unknown"] and after["recovery"]["F1"]["cycles_started"] == 1
    assert not Host.made, "an unknown spend is never counted as zero"


def cut_turn(text, halt):
    halt.set()   # `/api/work/stop` on the research turn, after its answer was complete
    return researched()


def test_research_deadline_reaches_the_live_turn_and_transcript(world, monkeypatch):
    limits = {**LIMITS, "seconds": 0.5}
    lp, spec = correcting(world, "deadline", {"F1": {**recovery.fresh("F1"), "limits": limits}})
    path = Path(spec["worktree"])

    def interrupted(self, text, halt):
        assert halt.wait(5)
        yield Event("error", '프로세스가 닫혔다. [claude-code:unrecognized_model] {"model":"deepseek-flash"}')

    monkeypatch.setattr(Host, "say", interrupted)
    _, after = prepared(lp, spec)
    state = after["recovery"]["F1"]
    assert state["phase"] == "deadline" and state["spent"]["unknown"] and state["spent"]["calls"] == 1
    error = work._runs[str(path)].events[-1]
    assert error["kind"] == "error" and "시간 한도" in error["text"] and "0.5초" in error["text"]
    assert work.recall(path)[-1]["error"] == error["text"] and error["text"] in after["stopped"]["detail"]


@pytest.mark.parametrize("reply, phase", [((researched(), False, {"in": 1, "out": 1}), "web_unavailable"),
                                          (("no block", True, {"in": 1, "out": 1}), "budget"),
                                          (cut_turn, "host"),
                                          ((researched(), True, {"in": 1, "out": 1}), "page")])
def test_failed_research_never_falls_through_to_a_fix(world, reply, phase):
    limits = {**LIMITS, "calls": 1}
    lp, spec = correcting(world, f"fail-{phase.replace('_', '-')}", {"F1": {**recovery.fresh("F1"), "limits": limits}})
    Host.replies = [reply]
    if phase == "page":
        with patch.object(recovery.planning, "committed", side_effect=RuntimeError("commit 실패")):
            got, after = prepared(lp, spec)
    else:
        got, after = prepared(lp, spec)
    s = after["recovery"]["F1"]
    assert got is None and s["phase"] == phase and after["stopped"]["reason"] == recovery.WHY
    assert s["cycles_started"] == 1 and s["spent"]["calls"] == 1
    assert git(Path(spec["worktree"]), "rev-parse", "HEAD") == spec["pr"]["head"], "nothing was committed"
    assert not Worker.made


def slow_close(self):
    time.sleep(0.6)   # the timer is cancelled already: only the spend recorded afterwards shows it
    self.closed = True


@pytest.mark.parametrize("usage, limits, close, phase", [
    (None, {**LIMITS, "tokens": 1000}, Host.close, "unknown"),
    ({"in": 900, "out": 200}, {**LIMITS, "tokens": 1000}, Host.close, "budget"),
    ({"in": 1, "out": 1}, {**LIMITS, "seconds": 0.5}, slow_close, "budget")])
def test_a_good_answer_past_its_spend_keeps_its_page_and_stops_before_the_fix(world, usage, limits, close, phase):
    name = f"over-{phase}-{'slow' if close is slow_close else 'fast'}"
    lp, spec = correcting(world, name, {"F1": {**recovery.fresh("F1"), "limits": limits}})
    Host.replies = [(researched(), True, usage)]
    with patch.object(Host, "close", close):
        got, after = prepared(lp, spec)
    s = after["recovery"]["F1"]
    assert got is None and s["phase"] == phase and s["active"]["status"] == "researched"
    assert git(Path(spec["worktree"]), "log", "-1", "--format=%s").startswith("docs: research F1"), "the page stays"
    fields = recovery.resumed(after, {**LIMITS, "tokens": 2000} if phase == "budget" else None, "")
    specs.update("proj", lp.sid, **fields, state="고치는 중 R4")
    assert fields["recovery"]["F1"]["phase"] == "fixing"
    got, _ = prepared(lp, specs.load("proj", lp.sid))
    assert [s["issue_id"] for s in got] == ["F1"] and len(Host.made) == 1, "the page is not researched again"


def test_every_owed_issue_is_researched_before_the_one_fix(world):
    both = (item("F1", "fixed"), {**F2, "disposition": "fixed"})
    rounds = [rnd(1, *both), rnd(2, *both), rnd(3, *both), rnd(4, item("F1"), F2)]
    lp, spec = correcting(world, "two", {}, rounds=rounds)
    Host.replies = [researched(), researched()]
    got, after = prepared(lp, spec)
    assert [s["issue_id"] for s in got] == ["F1", "F2"] and len(Host.made) == 2
    assert all(s["limits"] == recovery.defaults() for s in got), "each issue starts with the settings' limits"
    path = Path(spec["worktree"])
    assert git(path, "log", "-2", "--format=%s").splitlines() == [
        "docs: research F2 before fixing it again (cycle 1)", "docs: research F1 before fixing it again (cycle 1)"]
    text = recovery.briefed(after, got)
    assert "`F1` (recurrence" in text and "`F2` (recurrence" in text
    state = recovery.finished(after, got, path)
    assert all(state[k]["active"] is None and state[k]["attempts"][-1]["status"] == "fixed" for k in ("F1", "F2"))


def test_a_plan_spec_s_research_lands_only_in_its_artifact_root(world):
    lp, spec = correcting(world, "plan-x", {"F1": {**recovery.fresh("F1"), "limits": LIMITS}})
    planner = {"model": "opus", "effort": "high"}
    spec = specs.update("proj", "plan-x", planning={"artifact_root": "docs/plans/plan-x", "roles": {"planner": planner}})
    Host.replies = [researched()]
    got, after = prepared(lp, spec)
    path, page = Path(spec["worktree"]), got[0]["active"]["page"]
    assert (Host.made[0].model, Host.made[0].effort) == (planner["model"], planner["effort"])
    assert page == "docs/plans/plan-x/research-f1-1.md" and got[0]["phase"] == "fixing"
    assert git(path, "show", "--name-only", "--format=", "HEAD").splitlines() == [page]
    assert "plan-file" in recovery.briefed(after, got), "the reviser returns the page; nothing else writes it"
    # The reviser's write boundary takes the page, and nothing beside or above it.
    assert recovery.planning.target(path, "docs/plans/plan-x", page) == (path / page).resolve()
    for outside in ("docs/plans/plan-x/notes.md", "docs/research/research-f1-1.md"):
        with pytest.raises(ValueError):
            recovery.planning.target(path, "docs/plans/plan-x", outside)


def test_the_fix_must_record_the_observed_result(world):
    lp, spec = correcting(world, "noted", {})
    path = Path(spec["worktree"])
    s = [{"active": {"page": "docs/research/x.md"}}]
    assert "없다" in recovery.unrecorded(path, s)
    (path / "docs/research").mkdir(parents=True)
    commit(path, "docs/research/x.md", f"# x\n\n## Result\n\n{recovery.PENDING}\n\n## Unresolved limits\n\nnone\n")
    assert "Result" in recovery.unrecorded(path, s)
    commit(path, "docs/research/x.md", "# x\n\n## Result\n\nObserved: passes.\n\n## Unresolved limits\n\nnone\n")
    assert recovery.unrecorded(path, s) == ""
