"""Scenario-specific evidence, review decisions and restart points."""

import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

import translate
from main import oneshot_episode_evaluation as review, oneshot_measure as measure, oneshot_measure_episodes as runner, oneshot_review, oneshot_spec
from main.oneshot_measure_plan import episodes_of, evaluations
from main.oneshot_review import measured_text
from oneshot_fixtures import git
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_watch import store_at


def scenarios(*rules, watch=None, listen=None, policy="auto"):
    episodes = [{"id": name, "what": name, "minutes": 1, "metrics": [name]}
                for name in ("first", "second", "third", "last")[:len(rules)]]
    evaluations(episodes, [{"evaluation": r} for r in rules], watch, listen, policy)
    return {"episodes": episodes, "watch": watch, "listen": listen, "measure": {"command": "run {out}"},
            "metrics": [{"id": e["id"], "person": False, "pass": {"op": "==", "value": True}} for e in episodes]}


@pytest.mark.parametrize("rule", [
    {"target": "video"}, {"target": "audio"}, {"gate": "ai"}, {"target": "text", "min_score": True},
    {"target": "image", "criteria": [" "]}, {"retry": ["third"]}, {"retry": ["first", "first"]},
    {"gate": "owner", "min_score": 4}, {"retry": []}, {"unknown": True},
])
def test_invalid_rules_fail_before_the_first_run(rule):
    with pytest.raises(ValueError):
        scenarios({}, rule, {})


@pytest.mark.parametrize("retry,order", [("current", ["third", "last"]), ("all", ["first", "second", "third", "last"]),
                                        (["first"], ["first", "third", "last"])])
def test_retry_selection(retry, order):
    plan = scenarios({}, {}, {"retry": retry}, {})
    assert [e["id"] for e in runner.sequence({"episode_from": "third"}, plan, "auto")] == order
    assert runner.sequence({"episode_from": "third"}, plan, "owner") == plan["episodes"]


@pytest.fixture
def running(tmp_path, monkeypatch):
    halt = threading.Event()
    monkeypatch.setitem(review.HALTS, "example", halt)
    monkeypatch.setitem(review.RUNNING, "example", {"halt": halt})
    monkeypatch.setattr(oneshot_spec, "spec_of", lambda repo: {})
    monkeypatch.setattr(oneshot_spec, "view", lambda spec: {})
    monkeypatch.setattr(oneshot_spec, "store", lambda repo: store_at(tmp_path)[0])
    return halt


@pytest.mark.parametrize("case", ["image", "ui", "metrics_image", "metrics_ui", "metrics", "video_overflow",
                                  "missing_metrics", "fold_failed", "person_skipped", "legacy"])
@pytest.mark.parametrize("mode", ["auto", "owner"])
def test_whole_measurement_requires_complete_scenario_evidence(case, mode, tmp_path, monkeypatch, running):
    target = case.removeprefix("metrics_")
    static = target in ("image", "ui")
    person = case in ("missing_metrics", "fold_failed", "person_skipped")
    rules = [{"target": target if static else "metrics"}]
    if case.startswith("metrics_"):
        rules.insert(0, {"target": "metrics"})
    if case == "metrics_ui":
        rules[-1]["gate"] = "owner"
    if person:
        rules.append({"target": "text", "gate": "owner"})
    plan = scenarios(*rules, listen={"silent": "silent"})
    plan.pop("watch")
    plan.update(inputs=[], clips=not person)
    plan["metrics"][0]["person"] = person
    if case == "legacy" or person:
        del plan["episodes"][0]["evaluation"]
    approval = Mock(return_value="")

    def gate(command, tree, halt, env, **kwargs):
        out = Path(command.removeprefix("run "))
        name = env[runner.product.EPISODE]
        report = {"metrics": {name: True}}
        if person and name == "first" and case != "fold_failed":
            report = {} if case == "missing_metrics" else {"metrics": {}}
        (out / "report.json").write_text(json.dumps(report), encoding="utf-8")
        if (static or person) and name == plan["episodes"][-1]["id"]:
            (out / "watch").mkdir()
            (out / ("watch/output.png" if static else "watch/output.txt")).write_bytes(b"sample")
        if case == "video_overflow":
            (out / "clips").mkdir()
            for i in range(12):
                (out / "clips" / f"{i}.wav").write_bytes(b"sample")
            (out / "clips/z.mp4").write_bytes(b"video")
        return 0, "", None

    monkeypatch.setattr(review.watch, "see", lambda *args: {"scores": {"c1": 5}, "majors": 0})
    monkeypatch.setattr(review, "approval", approval)
    if case == "fold_failed":
        monkeypatch.setattr(runner, "folded", lambda *args: False)
    record = measured_scenarios(tmp_path, monkeypatch, plan, gate, mode)
    passed = static or case == "person_skipped" and mode == "auto"
    assert record["status"] == (("passed" if mode == "auto" else "owner") if passed else "failed")
    assert approval.call_count == int((person or case == "metrics_ui") and passed)
    if case == "video_overflow":
        assert "watch" in record["error"] and len(record["clips"]) == 12
    if case == "missing_metrics":
        assert record["episode"] == "first" and "metrics" in record["error"]


def test_episode_tiers_default_to_live_and_replay_is_mandatory_on_resume():
    episodes = scenarios({}, {}, {}, {})["episodes"]
    ids = [e["id"] for e in episodes]
    assert all(e["tier"] == "live" for e in episodes_of(episodes, ids))
    episodes[1]["tier"] = "canary"
    episodes[2]["tier"] = "replay"
    assert [e["id"] for e in runner.sequence({"episode_from": "second"}, {"episodes": episodes}, "auto")] == [
        "third", "second", "last"]
    episodes[1]["tier"] = "invalid"
    with pytest.raises(ValueError, match="tier"):
        episodes_of(episodes, ids)


@pytest.mark.parametrize("failure", [False, True])
def test_replay_barrier_precedes_canary_and_live(tmp_path, monkeypatch, running, failure):
    plan = scenarios({}, {}, {})
    del plan["listen"], plan["watch"]
    plan.update(inputs=[], clips=False)
    plan["episodes"][0]["tier"] = "canary"
    plan["episodes"][2]["tier"] = "replay"
    calls = []

    def gate(command, tree, halt, env, **kwargs):
        name = env[runner.product.EPISODE]
        calls.append(name)
        out = Path(command.removeprefix("run "))
        (out / "report.json").write_text(json.dumps({"metrics": {name: not failure}}), encoding="utf-8")
        return 0, "", None

    record = measured_scenarios(tmp_path, monkeypatch, plan, gate, "auto")
    assert calls == (["third"] if failure else ["third", "first", "second"])
    assert record["status"] == ("failed" if failure else "passed")
    assert measure.oneshot_measure_scope.slice_episodes({}, plan)[0]["id"] == "third"


def measured_scenarios(tmp_path, monkeypatch, plan, gate, mode, *, head="abc", measures=()):
    spec = {"repo": "example", "oneshot": {"built_head": head, "pr1": {"head": head}, "measures": measures}}
    store, decided = Mock(folder=tmp_path), Mock()
    monkeypatch.setattr(oneshot_review, "holding", lambda repo, label, body, **kw: body(store, spec, tmp_path)())
    monkeypatch.setattr(oneshot_spec, "spec_of", lambda repo: spec)
    monkeypatch.setattr(measure, "planned", lambda *args: plan)
    monkeypatch.setattr(measure, "env_of", lambda *args: ({}, {}))
    monkeypatch.setattr(measure, "decided", decided)
    monkeypatch.setattr(measure.oneshot_owner_data, "measured", Mock(return_value=Mock(close=lambda: {"state": "clean"})))
    monkeypatch.setattr(measure.disk_guard, "DiskWatch", Mock(return_value=Mock(close=lambda: {})))
    monkeypatch.setattr(measure.gpu_queue, "launched", lambda *args, **kw: nullcontext())
    monkeypatch.setattr(runner.product, "started", lambda *args, **kw: nullcontext())
    monkeypatch.setattr(runner.specs, "gate", gate)
    monkeypatch.setattr(runner.oneshot_build, "run_as", lambda command, *args: command)
    monkeypatch.setattr(runner.oneshot_build, "literal", lambda path: path)
    measure.measure("example", mode)
    return decided.call_args.args[2]


@pytest.mark.parametrize("case", ["pass", "threshold", "milliseconds", "twice", "missing", "omitted", "pollution",
                                  "recall_collapse", "contract", "functional", "count", "severe", "unknown_time",
                                  "crash", "cut", "error", "input_error"])
def test_only_the_marginal_episode_gets_one_confirmation(tmp_path, monkeypatch, running, case):
    plan = scenarios({}, {}, {})
    del plan["listen"], plan["watch"]
    plan.update(inputs=[], clips=False)
    for e in plan["episodes"]:
        del e["evaluation"]
    middle = plan["episodes"][1]
    middle["max_step_seconds"] = 30
    scale = 1000 if case == "milliseconds" else 1
    if case in ("threshold", "milliseconds", "count"):
        middle["metrics"].append("elapsed")
        unit = {"threshold": "s", "milliseconds": "ms", "count": "items"}[case]
        plan["metrics"].append({"id": "elapsed", "unit": unit, "pass": {"op": "<=", "value": 30 * scale}})
    calls = []

    def gate(command, tree, halt, env, **kwargs):
        name = env[runner.product.EPISODE]
        calls.append(name)
        out = Path(command.removeprefix("run "))
        report = {"metrics": {name: True}}
        if name == "second":
            retry = calls.count(name) > 1
            assert not (out / "report.json").exists()
            if retry and case == "missing":
                return 0, "", ""
            elapsed = (31.64 if case == "twice" else 10.46) if retry else 34.5
            report["timings"] = {"query": elapsed, "other": 34.501 if case == "severe" else 5}
            if case == "pass":
                chapter = {"id": "second", "ok": retry, "summary": str(elapsed)}
                (out / "chapters.json").write_text(json.dumps({"chapters": [chapter]}), encoding="utf-8")
            if retry and case == "omitted":
                del report["timings"]["query"]
            if "elapsed" in middle["metrics"]:
                report["metrics"]["elapsed"] = elapsed * scale
            if case == "functional":
                report["metrics"][name] = False
            if case in ("pollution", "recall_collapse", "contract"):
                report["violations"] = [{"scenario": "query", "kind": case, "detail": "bad"}]
            if case == "unknown_time":
                report["violations"] = [{"scenario": "unknown", "kind": "latency", "detail": "slow"}]
            if case in ("error", "input_error"):
                report[case] = "bad"
        (out / "report.json").write_text(json.dumps(report), encoding="utf-8")
        return (1 if name == "second" and case == "crash" else 0), "", ("cut" if name == "second" and case == "cut" else "")

    passed = case in ("pass", "threshold", "milliseconds")
    retried = passed or case in ("twice", "missing", "omitted")
    mode = "owner" if case == "threshold" else "auto"
    record = measured_scenarios(tmp_path, monkeypatch, plan, gate, mode)
    assert calls == ["first", "second"] + ["second"] * retried + ["third"] * passed
    assert [e["id"] for e in record["episodes"]] == list(dict.fromkeys(calls))
    second = record["episodes"][1]
    assert ("latency_retry" in second) == retried
    if retried:
        assert second["latency_retry"]["timings"] == {"query": 34.5}
    if case == "pass":
        saved = json.loads((tmp_path / "measure" / record["folder"] / "chapters.json").read_text(encoding="utf-8"))
        chapter = next(c for c in saved["chapters"] if c["id"] == "second")
        assert chapter["ok"] and chapter["summary"] == "10.46"
    if passed:
        assert record["status"] == ("passed" if mode == "auto" else "owner")
        assert not record.get("violations") and record["timings"]["second.query"] == 10.46
        assert all(m["ok"] for m in record["metrics"]) and all(e["ok"] for e in record["episodes"])
    else:
        assert record["status"] == "failed" and record["episode"] == "second"
        if case == "twice":
            assert record["timings"]["second.query"] == 31.64 and record["violations"][0]["kind"] == "latency"


@pytest.mark.parametrize("case", ["timeout", "twice", "http", "network", "temporary_exit", "second_slow",
                                  "not_parent", "failed_parent", "partial", "refused", "undecided", "unknown", "local",
                                  "pollution", "contract", "recall_collapse", "assertion", "exception", "crash",
                                  "metric", "cut", "malformed", "input", "mixed", "notes", "dns", "second_crash", "replay"])
def test_upstream_confirmation_requires_an_isolated_failure_and_passing_parent(
        tmp_path, monkeypatch, running, oneshot_base, case):
    base, identity = oneshot_base
    shutil.copytree(base / ".git", tmp_path / ".git")
    for key, value in identity.items():
        monkeypatch.setenv(key, value)
    parent = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "commit", "--allow-empty", "-m", "review fix")
    head = git(tmp_path, "rev-parse", "HEAD")
    previous = {"head": head if case == "not_parent" else parent,
                "status": "failed" if case == "failed_parent" else "passed", "partial": case == "partial"}
    if case == "refused":
        previous["owner"] = {"approve": False}
    if case in ("network", "undecided"):
        previous["status"] = "owner"
        if case == "network":
            previous["owner"] = {"approve": True}
    plan = scenarios({}, {})
    del plan["listen"], plan["watch"]
    plan.update(inputs=[], clips=False)
    for e in plan["episodes"]:
        del e["evaluation"]
    if case == "second_slow":
        plan["episodes"][0]["max_step_seconds"] = 10
    if case in ("replay", "twice"):
        plan["episodes"][0]["tier"] = "replay" if case == "replay" else "canary"
    calls = []

    def gate(command, tree, halt, env, **kwargs):
        name = env[runner.product.EPISODE]
        calls.append(name)
        file = Path(command.removeprefix("run ")) / "report.json"
        assert not file.exists()
        data = {"metrics": {name: True}}
        message = "external service timed out"
        if name == "first" and (len(calls) == 1 or case in ("twice", "dns", "second_crash")):
            if case == "temporary_exit":
                return 75, message, None
            data = {"error": message}
            if case == "dns":
                data["error"] = "external DNS resolution failed"
            if case == "second_crash" and len(calls) > 1:
                data["error"] = "RuntimeError: upstream timeout"
            if case in ("unknown", "local", "assertion"):
                data["error"] = {"unknown": "timeout", "local": "http://127.0.0.1 network timeout",
                                 "assertion": "AssertionError: upstream timeout"}[case]
            if case in ("pollution", "contract", "recall_collapse", "http", "metric"):
                kind = "upstream" if case in ("http", "metric") else case
                data = {"metrics": {name: case != "metric"},
                        "violations": [{"kind": kind, "scenario": name, "detail": "external HTTP 503"}]}
            if case == "network":
                data = {"metrics": {name: True}, "violations": ["network unavailable"]}
            if case == "mixed":
                data = {"metrics": {name: True}, "violations": [message, "pollution"]}
            if case == "notes":
                data["notes"] = "Assertion failed"
            if case == "malformed":
                data["violations"] = [{}]
            if case == "input":
                data["input_error"] = "bad"
        elif case == "second_slow":
            data["timings"] = {"query": 11}
        file.write_text(json.dumps(data), encoding="utf-8")
        return int(case == "crash"), ("TypeError: failed" if case == "exception" else ""), ("cut" if case == "cut" else "")

    result = measured_scenarios(tmp_path, monkeypatch, plan, gate, "auto", head=head, measures=[previous])
    passed = case in ("timeout", "http", "network", "temporary_exit")
    retried = passed or case in ("twice", "second_slow", "dns", "second_crash")
    assert calls == ["first"] + ["first"] * retried + ["second"] * passed
    first = result["episodes"][0]
    assert ("upstream_retry" in first) == retried and "latency_retry" not in first
    assert result["status"] == ("passed" if passed else "failed")
    if retried:
        assert first["upstream_retry"]["parent"] == parent
    if passed:
        assert all(m["ok"] for m in result["metrics"]) and not result.get("violations")
        assert "재측정" in result["notes"]
    else:
        assert result["episode"] == "first"
        previous.update(n=1, metrics=[{"id": "first", "ok": True}])
        store = Mock()
        store.get.return_value = {"measures": [previous], "measure_fails": 1}
        repair = Mock(return_value="repair")
        monkeypatch.setattr(measure, "repair", repair)
        monkeypatch.setattr(measure.oneshot_escalate, "counted", lambda *a: {"measure_fails": 2})
        if case in ("twice", "dns"):
            assert measure.result("example", store, result) is None
            assert result["status"] == "infra_degraded" and "measure_fails" not in store.put.call_args.kwargs
            assert store.stop.call_args.args[0] == "infra_degraded" and "first" in store.stop.call_args.args[1]
            repair.assert_not_called()
        else:
            assert measure.result("example", store, result) == "repair"
            repair.assert_called_once()


def test_metrics_then_custom_review_stops_at_first_low_score(tmp_path, monkeypatch, running):
    plan = scenarios(*({"target": target, "criteria": ["Readable"], "min_score": 4}
                       for target in ("image", "ui", "text", "image")), policy="on")
    calls = []

    def gate(command, tree, halt, env, **kwargs):
        name = env[runner.product.EPISODE]
        calls.append(name)
        out = Path(command.removeprefix("run "))
        (out / "report.json").write_text(json.dumps({"metrics": {name: True}}), encoding="utf-8")
        (out / "watch").mkdir()
        (out / ("watch/output.txt" if name == "third" else "watch/output.png")).write_bytes(b"sample")
        return 0, "", None

    def answer(*args, **kwargs):
        result = {"scores": {"c1": 3 if len(calls) == 3 else 4}, "findings": []}
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(result)}]}}]}

    monkeypatch.setattr(runner.specs, "gate", gate)
    monkeypatch.setattr(runner.oneshot_build, "run_as", lambda command, *args: command)
    monkeypatch.setattr(runner.oneshot_build, "literal", lambda path: path)
    monkeypatch.setattr(translate, "setting", lambda *args: "unit-key")
    ask = Mock(side_effect=answer)
    monkeypatch.setattr(review.watch, "ask", ask)
    raw = tmp_path / "run.raw"
    raw.mkdir()
    record = {"mode": "auto"}
    _, _, cut, ran = runner.episodes_run("example", plan, {}, tmp_path, raw, {}, running, {}, "auto", record)
    assert calls == ran == ["first", "second", "third"]
    assert "Readable 3" in cut and "sample" in str(ask.call_args)
    assert [e["eye"]["backend"] for e in record["episodes"]] == ["image", "ui", "text"]
    assert [e["ok"] for e in record["episodes"]] == [True, True, False]
    assert len({e["folder"] for e in record["episodes"]}) == 3


@pytest.mark.parametrize("answer", [True, False, None])
def test_approval_only_for_current_evidence_and_stops_cleanly(answer, running, tmp_path, monkeypatch):
    plan = scenarios({"target": "text", "gate": "ai_owner", "criteria": ["Readable"]})
    e, episode = plan["episodes"][0], {"id": "first"}
    monkeypatch.setattr(review.watch, "see", lambda *args: pytest.fail("automatic text review"))
    (tmp_path / "watch").mkdir()
    path = tmp_path / "watch/output.txt"
    path.write_text("kept", encoding="utf-8")
    live = review.RUNNING["example"]
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(review.evaluate, "example", e, episode, {}, tmp_path, review.media(plan, e),
                             [], {}, running, {})
        try:
            until = time.monotonic() + 5
            while "approval" not in live and not result.done() and time.monotonic() < until:
                time.sleep(.01)
            key = live["approval"]["key"]
            assert episode["ai_skipped"] and not live["approval"]["scores"]
            assert review.evidence("example", key, "watch").path == path
            with pytest.raises(HTTPException) as stale:
                review.decide("example", review.Approval(key="expired", approve=True))
            assert stale.value.status_code == 409
            with pytest.raises(HTTPException) as empty:
                review.decide("example", review.Approval(key=key, approve=False))
            assert empty.value.status_code == 400
            if answer is None:
                running.set()
            else:
                review.decide("example", review.Approval(key=key, approve=answer, note="reason"))
            assert bool(result.result(timeout=5)) == (answer is False)
            assert "approval" not in live
            with pytest.raises(HTTPException):
                review.evidence("example", key, "watch")
        finally:
            running.set()
    if answer is not None:
        assert episode["owner"]["approve"] == answer
        assert "reason" in measured_text({"measures": [{"head": "x", "owner": {"approve": True},
                                                        "episodes": [episode]}]}, "x")


@pytest.mark.parametrize("target,policy", [("text", "auto"), ("video_audio", "off")])
def test_skipped_ai_keeps_evidence_but_never_calls_either_model(target, policy, tmp_path, running, monkeypatch):
    media = {} if target == "text" else {"watch": {"what": "scene", "output": "watch/ad.mp4"},
                                         "listen": {"what": "speech", "output": "listen/sound.wav"}}
    plan = scenarios({"target": target, "min_score": 4}, policy=policy, **media)
    e, episode = plan["episodes"][0], {}
    assets = review.media(plan, e)
    assert "watch" in assets and ("listen" in assets) == (target == "video_audio")
    assert "min_score" not in e["evaluation"]
    monkeypatch.setattr(oneshot_spec, "store", lambda repo: pytest.fail("unexpected AI evaluation"))
    assert not review.evaluate("example", e, episode, {}, tmp_path, assets, [], {}, running, {})
    assert episode == {"ai_skipped": True}


def test_astra_scenario_prepares_separate_audio_before_video(tmp_path, running, monkeypatch):
    plan = scenarios({"target": "video_audio"}, watch={"what": "scene", "output": "watch/ad.mp4"},
                     listen={"what": "speech", "output": "listen/sound.wav"})
    e, episode = plan["episodes"][0], {}
    selected = store_at(tmp_path, {"build": {"model": review.oneshot.ASTRA}})[0]
    monkeypatch.setattr(oneshot_spec, "store", lambda repo: selected)
    hear = Mock(return_value={"majors": 0})
    monkeypatch.setattr(review.ear, "hear", hear)

    def see(*args):
        assert "ear" in episode
        return {"majors": 0}

    monkeypatch.setattr(review.watch, "see", see)
    assert not review.evaluate("example", e, episode, {}, tmp_path, review.media(plan, e), [], {}, running, {})
    assert hear.call_count == 1 and hear.call_args.kwargs["store"] is selected


def test_combined_audio_and_video_require_both_verdicts(tmp_path, running, monkeypatch):
    plan = scenarios({"target": "video_audio"}, watch={"what": "scene", "output": "watch/ad.mp4"},
                     listen={"what": "speech", "output": "listen/sound.wav"})
    e, episode = plan["episodes"][0], {}
    assert plan["listen"]["episodes"] == plan["watch"]["episodes"] == ["first"]
    monkeypatch.setattr(review.watch, "see", lambda *args: {"majors": 0})
    monkeypatch.setattr(review.ear, "hear", lambda *args, store: {})
    with pytest.raises(review.ear.Deaf):
        review.evaluate("example", e, episode, {}, tmp_path, review.media(plan, e), [], {}, running, {})
    assert "eye" in episode


@pytest.mark.parametrize("gate", ["ai", "ai_owner"])
def test_audio_source_and_owner_playback(tmp_path, running, monkeypatch, gate):
    plan = scenarios({"target": "audio", "gate": gate}, listen={"what": "speech", "output": "listen/sound.wav",
                     "source": {"input": "source", "start": 2}})
    plan["inputs"] = [{"id": "source", "env": "URL"}]
    assets = review.media(plan, plan["episodes"][0])
    (tmp_path / "heard.json").write_text('{"output":"sound.wav"}', encoding="utf-8")
    sound = tmp_path / "sound.wav"
    sound.write_bytes(b"speech")

    def cut(source, dest, start, halt, *args, pcm=False):
        dest.parent.mkdir(exist_ok=True)
        dest.with_name(dest.name + "-000.mp3").write_bytes(b"window")
        return True

    fetch = Mock(return_value=tmp_path / "original.wav")
    monkeypatch.setattr(review.ear, "fetched", fetch)
    monkeypatch.setattr(review.ear, "cut", cut)
    monkeypatch.setattr(review.ear, "seconds", lambda *args: 1)
    assert review.ear.prepared(tmp_path, assets, {"URL": "source-location"}, tmp_path, running)
    fetch.assert_called_once_with("source-location", tmp_path, running)
    assert sound.exists() == (gate == "ai_owner")


def test_owner_only_never_calls_model(tmp_path, running, monkeypatch):
    plan = scenarios({"target": "audio", "gate": "owner"}, listen={"what": "speech", "output": "listen/sound.wav"})
    e = plan["episodes"][0]
    monkeypatch.setattr(review.ear, "hear", lambda *args, store: pytest.fail("unexpected AI evaluation"))
    monkeypatch.setattr(review, "approval", lambda *args: "declined")
    assert review.evaluate("example", e, {}, {}, tmp_path, review.media(plan, e), [], {}, running, {}) == "declined"


def test_owner_rejection_sets_checkpoint_for_repair(monkeypatch):
    store = Mock()
    store.get.return_value = {}
    monkeypatch.setattr(measure, "repair", lambda repo, fields: fields)
    monkeypatch.setattr(measure.oneshot_escalate, "counted", lambda *args: {"measure_fails": 0})
    record = {"status": "failed", "mode": "owner", "episode": "second", "retry": "current", "error": "declined"}
    assert measure.result("example", store, record)["episode_from"] == "second"
