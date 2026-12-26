"""Shadow observations in the work routing and cost ledger."""

import json
import threading
from types import SimpleNamespace

import decision
from main import decisions, file_filter, subagent_router as router, work
from test_main import client, no_machine_settings  # noqa: F401
from test_specs import Worker, fresh_workers, made, repo, spec_block, started  # noqa: F401
from test_subagent_router import gemini_payload


def test_active_mode_observes_only_and_accounts_for_shared_request_once(tmp_path, monkeypatch):
    cfg = decision.Config("active", "jev-1.14.0", "file", key="test-jev-key", gemini_key="test-gemini-key")
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    monkeypatch.setattr(decisions, "hosted", lambda *_: cfg)
    monkeypatch.setattr(decisions, "registered", lambda *_: [])
    monkeypatch.setattr(decisions.skill_tool_router, "bind_turn_context", lambda *a, **kw: (" existing context", {}))
    chat = SimpleNamespace(id="cell", model="opus", effort="high", system="fixed", tools="Read,Grep",
                           hide={"hidden-value": "[N1]"})
    run = work.Run(chat, person=True)
    spec = {"repo": "project", "id": "task", "rev": 3}
    log = (spec["repo"], spec["id"])
    sent = []

    def send(key, body, timeout, cancel, dispatched, gemini):
        sent.append((key, json.loads(body)))
        dispatched()
        return gemini_payload(body, [router.DEPTH_OPTIONS["T1"], router.CATALOG["build"]["mechanical_finisher"].task])

    monkeypatch.setattr(decision, "send", send)
    text = "Assess hidden-value using test-gemini-key and test-jev-key"
    assert decisions.mid_session_context(spec, tmp_path, run, text) == text + " existing context"
    decisions.record_host_usage(log, {"tokens": {"in": 7, "out": 2}}, provider="claude", turn=run.turn)
    run.shadow.join(5)
    assert not run.shadow.is_alive() and len(sent) == 1
    assert run.chat is chat and (chat.tools, chat.system, chat.model, chat.effort) == ("Read,Grep", "fixed", "opus", "high")
    key, request = sent[0]
    assert key == cfg.gemini_key and json.loads(request["input"])["role"] == "build"
    records = decisions.history(log)
    for private in (cfg.key, cfg.gemini_key, "hidden-value"):
        assert private not in json.dumps([request, records])
    assert [r["predicted"] for r in records] == ["T1", "mechanical_finisher"]
    assert all(r["occasion"] == run.turn and r["mode"] == "shadow" and not r["proposal"] for r in records)
    summary = json.loads(decisions.summary_file(log).read_text(encoding="utf-8"))
    assert summary["decision"]["provider_calls"] == 1 and summary["joined"]["calls"] == 2
    assert summary["joined"]["tokens"]["input"] == 17
    assert set(summary["by_point"]) == {router.DEPTH, router.LEAF}
    coverage = decisions.coverage(cfg)
    assert coverage["manifest"]["subagent"] == router.VERSION
    for point in router.PROMPTS:
        assert coverage["points"][point]["mode"] == "shadow"
        info = next(i for i in coverage["items"] if i["point"] == point)
        assert info["provisional"] and not info["allowed_operations"]


def test_no_shadow_transport_when_off_missing_key_or_stopped(monkeypatch):
    run = work.Run(SimpleNamespace(id="offline"))
    sent = []
    monkeypatch.setattr(decision, "send", lambda *args: sent.append(args))
    for mode, key in [("off", "fixture"), ("active", ""), ("shadow", "fixture")]:
        if mode == "shadow":
            run.halt.set()
        cfg = decision.Config(mode, decision.GEMINI, "file", key=key)
        router.observe(run, cfg, "build", "task", "1.0", sent.append)
        assert run.shadow is None
    assert not sent


def test_work_start_dispatches_before_shadow_returns_and_shutdown_joins_it(repo, tmp_path, monkeypatch):  # noqa: F811
    cfg = decision.Config("active", decision.GEMINI, "file", key="fixture")
    pick = SimpleNamespace(cfg=cfg, record=None, candidate={}, operation="prepare_work_turn", done=lambda _: None)
    monkeypatch.setattr(decisions, "LOGS", tmp_path / "actions")
    monkeypatch.setattr(decisions, "choose", lambda *a, **kw: pick)
    monkeypatch.setattr(file_filter, "first", lambda *a, **kw: "")
    monkeypatch.setattr(decisions.skill_tool_router, "bind_turn_context", lambda *a, **kw: ("", {}))
    monkeypatch.setattr(work, "ChatSession", Worker)
    sending = threading.Event()

    def send(key, body, timeout, cancel, dispatched, gemini):
        dispatched()
        sending.set()
        if not cancel.wait(30):
            raise decision.JevError("timeout")
        raise decision.JevError("cancelled")

    monkeypatch.setattr(decision, "send", send)
    sid = made(repo, spec_block(goal="Check the failure"))[0]["id"]
    path = started(client(), sid)
    run = work._runs[path]
    assert sending.wait(5) and run.shadow.is_alive() and run.done
    assert len(Worker.made) == 1 and Worker.made[0].heard[0].startswith("Start.")
    work.close_all()
    assert not run.shadow.is_alive() and not work._turns
    rows = decisions.history((repo.name, sid))
    assert len(rows) == 2 and all(r["jev"]["status"] == "cancelled" for r in rows)
