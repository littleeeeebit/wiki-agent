"""Exercise Gemini's real wire encoding, validation and policy with an in-memory transport."""

import json
import threading

import pytest

import decision
from main import decisions, subagent_router as router, tracing


def gemini_payload(body, targets):
    request = json.loads(body)
    assert request["model"] == decision.GEMINI and list(request["questions"]) == ["q0", "q1"]
    answers = {}
    for (name, q), target in zip(request["questions"].items(), targets, strict=True):
        options = q["criteria"]
        assert q["type"] == "choice" and tuple(options) == router.IDS[:len(options)]
        chosen = next(key for key, meaning in options.items() if meaning == target)
        answers[name] = {"type": "choice", "choice": chosen, "confidence": 1.0,
                         "probabilities": {key: float(key == chosen) for key in options}}
    return {"answers": answers, "usage": {"total_input_tokens": 10, "total_output_tokens": 3}}


@pytest.mark.parametrize("role", list(router.CATALOG))
def test_wire_rotation_decodes_same_rubric_for_each_role(role, monkeypatch):
    leaf = "none" if role == "ui" else next(iter(router.CATALOG[role]))
    targets = [router.DEPTH_OPTIONS["T1"], router.options(role)[router.LEAF][leaf]]
    seen = [set(), set()]
    sends = []

    def send(key, body, timeout, cancel, dispatched, gemini):
        assert gemini and key == "fixture" and 0 < timeout <= 6
        dispatched()
        sends.append(body)
        return gemini_payload(body, targets)

    monkeypatch.setattr(decision, "send", send)
    cfg = decision.Config("shadow", decision.GEMINI, "file", key="fixture")
    for i in range(64):
        rows = list(router._ask(role, "Please look into this change.", cfg, str(i), "2.3", threading.Event()))
        assert len(sends) == i + 1 and [r["point"] for r in rows] == [router.DEPTH, router.LEAF]
        assert [r["predicted"] for r in rows] == ["T1", leaf]
        assert set(rows[1]["bindings"].values()) == {*router.CATALOG[role], "none"}
        for row, choices in zip(rows, seen, strict=True):
            assert row["selected"] is row["proposal"] is None and row["mode"] == "shadow"
            assert decisions.replay(row)["matches"]
            choices.add(row["jev"]["answer"]["choice"])
        if len(seen[0]) == 2 and len(seen[1]) == len(router.CATALOG[role]) + 1:
            break
    else:
        pytest.fail("The same semantic choice must be tested in every option position")


@pytest.mark.parametrize("fault,status", [("unknown", "invalid"), ("cancel", "cancelled"), ("timeout", "unavailable")])
def test_failed_observation_has_no_recommendation_or_second_pass(fault, status, monkeypatch):
    halt = threading.Event()
    sends = []

    def send(key, body, timeout, cancel, dispatched, gemini):
        assert cancel is halt
        sends.append(body)
        dispatched()
        if fault == "timeout":
            raise decision.JevError("timeout")
        payload = gemini_payload(body, [router.DEPTH_OPTIONS["T2"], router.NONE])
        if fault == "cancel":
            halt.set()
        else:
            payload["answers"]["q1"]["choice"] = "invented"
        return payload

    monkeypatch.setattr(decision, "send", send)
    cfg = decision.Config("shadow", decision.GEMINI, "file", key="fixture")
    rows = list(router._ask("build", "Investigate the failure", cfg, "turn", "1.0", halt))
    assert len(sends) == 1 and len(rows) == 2
    for row in rows:
        assert row["jev"]["status"] == status and row["predicted"] is None
        assert row["jev"]["call"]["provider"] == "gemini"


def test_provisional_policy_binds_model_and_all_rubrics(tmp_path, monkeypatch):
    data = json.loads(router.ARTIFACT.read_text(encoding="utf-8"))
    assert (data["model"], data["prompt_version"]) == (decision.GEMINI, router.VERSION)
    assert router.policy().problem == data["problem"] and not router.policy().fitted
    path = tmp_path / "policy.json"
    monkeypatch.setattr(router, "ARTIFACT", path)
    assert router.policy().problem
    path.write_text(json.dumps({**data, "prompt_version": "old"}), encoding="utf-8")
    assert router.policy().problem == "artifact_for_other_prompts"
    path.write_text(json.dumps({**data, "model": "another"}), encoding="utf-8")
    assert router.policy().problem == "artifact_for_another_model"


def test_missing_normalization_and_small_allowance_never_send_partial_catalog(monkeypatch):
    sent = []
    monkeypatch.setattr(decision, "send", lambda *args: sent.append(args))
    monkeypatch.setattr(router.translate, "english", lambda *a, **kw: [{"status": "unavailable", "request": "n"}])
    cfg = decision.Config("shadow", decision.GEMINI, "file", key="fixture")
    rows = list(router._ask("spec", "task", cfg, "turn", "1.0", threading.Event()))
    assert len(rows) == 2 and all(r["jev"]["reason"] == "normalization_failed" for r in rows)
    assert tracing.summarize_task(rows)["decision"]["provider_calls"] == 1
    cfg.limits["candidates"] = 2
    rows = list(router._ask("spec", "task", cfg, "turn", "1.0", threading.Event()))
    assert len(rows) == 2 and all(r["jev"]["reason"] == "candidates" for r in rows)
    assert tracing.summarize_task(rows)["decision"]["calls"] == 0 and not sent
