"""Step 25's eye: bounded evidence, both backends, asset security and measurement isolation."""

import base64
import copy
import json
import os
import shutil
import subprocess
import threading
import urllib.error
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import translate
from main import channels, oneshot, oneshot_measure as measure, oneshot_needs, oneshot_spec, oneshot_switch, oneshot_watch as eye
from main.oneshot_kept import MAX_CONTEXT, MAX_REFERENCE, MAX_VIDEO, kept_from, watch_of
from main.oneshot_measure_plan import watched_plan
from main.oneshot_review import measured_text
from test_main import no_machine_settings  # noqa: F401 — keep machine settings out of every test
from test_oneshot_build import APP, GATE, TESTS, built_world, check, git, o, report, spec, to_build, write  # noqa: F401
from test_oneshot_measure import ENV, EPISODES, SCRIPT, given, prepare_plan
from test_oneshot_spec import fenced, world  # noqa: F401

PLAN = {"what": "제품 광고 영상", "output": "watch/ad.mp4", "reference": "watch/source.jpg",
        "context": "watch/storyboard.json", "criteria": ["제품의 글자가 읽힌다"]}
FINDING = {"start": 1.0, "end": 2.0, "kind": "product_fidelity", "stage": "rendering", "severity": "major",
           "seen": "The label says GARBLED", "expected": "The reference label says WATER",
           "watched": "제품의 상표 글자가 깨져 읽을 수 없다"}
WINDOW = {"start": 30, "duration": 3, "info": {"duration": 33, "fps": 24, "width": 720, "height": 1280}}
VIDEO_OUTPUT = '''
(out / "watch").mkdir()
(out / "watch/ad.mp4").write_bytes(b"video")
(out / "watch/source.jpg").write_bytes(b"reference")
(out / "watch/storyboard.json").write_text('{"intent": "three distinct shots"}', encoding="utf-8")
'''
SCRIPT_WATCH = SCRIPT + VIDEO_OUTPUT


def answer(*findings):
    return {"scores": dict.fromkeys(eye.SCORES, 3), "findings": list(findings)}


def response(*findings):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(answer(*findings))}]}}],
            "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 100, "thoughtsTokenCount": 300}}


def store_at(folder, models=None):
    state = {"models": models or {}, "stage": "measure"}
    store = oneshot.Store("test-eye", lambda: state, lambda **v: state.update(v) or state,
                          "stage", folder, lambda _: True)
    return store, state


def assets(raw):
    (raw / "watch").mkdir(parents=True)
    (raw / PLAN["output"]).write_bytes(b"whole video")
    (raw / PLAN["reference"]).write_bytes(b"reference")
    (raw / PLAN["context"]).write_text('{"intent": "secret-token"}', encoding="utf-8")
    (raw / "watch/watched.json").write_text(json.dumps(watch_of(raw, PLAN, {})), encoding="utf-8")


def prepared(source, folder, halt):
    folder.mkdir()
    video = folder / "w0000.mp4"
    video.write_bytes(b"normalized mp4")
    return [{**WINDOW, "output": video}]


def frames(w, folder, halt):
    folder.mkdir()
    files = [folder / "frame-00-0.000s.jpg", folder / "frame-01-2.958s.jpg"]
    for p in files:
        p.write_bytes(b"jpeg")
    return {"files": files, "telemetry": {"timestamps": [0, 2.958], "static_spans": []}}


@pytest.mark.parametrize("group", ["build", "spec"])
def test_automatic_astra_yields_to_an_explicit_evaluator(tmp_path, group):
    store, state = store_at(tmp_path, {group: {"model": oneshot.ASTRA, "effort": "high"},
                                       "evaluator": {"model": "", "effort": "low"}})
    assert oneshot.role_config("watch", store) == {"model": oneshot.ASTRA, "effort": "low"}
    for model in ("gemini:gemini-4-hydrogen", "opus", oneshot.ASTRA):
        state["models"]["evaluator"]["model"] = model
        assert oneshot.role_config("watch", store)["model"] == model
    state["models"] = {"build": {"model": "codex:gpt-6.2-astra"}}
    assert oneshot.role_config("watch", store)["model"] == "gemini:gemini-4-hydrogen"


@pytest.mark.parametrize("sound", ["embedded", "separate", "none"])
def test_astra_reads_the_actual_soundtrack_with_the_frames_without_gemini(tmp_path, sound):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are unavailable")
    assets(tmp_path)
    halt = threading.Event()
    store, state = store_at(tmp_path, {"spec": {"model": oneshot.ASTRA, "effort": ""}})
    tone = ["-f", "lavfi", "-i", "sine=frequency=880:duration=2"]
    eye.ran([eye.binary("ffmpeg"), "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
             "testsrc2=size=160x90:rate=12:duration=2", *(tone if sound == "embedded" else []),
             "-c:v", "libx264", str(tmp_path / PLAN["output"])], halt)
    plan = {"watch": PLAN}
    if sound == "separate":
        plan["listen"] = {"what": "soundtrack"}
        clip = tmp_path / "listen/windows/d-000.wav"
        clip.parent.mkdir(parents=True)
        eye.ran([eye.binary("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=duration=10",
                 str(clip)], halt)
    calls = []

    def ask(local, role, system, text, where, images, **kwargs):
        assert local is not store and oneshot.role_config(role, local)["model"] == oneshot.ASTRA
        assert images[0].name == "source.jpg"
        audio = kwargs.get("audio", ())
        if sound == "none":
            assert not audio and "frame_sequence" in text
        else:
            assert len(audio) == 1 and len(images) == 3 and "0.25" in text and "frames_audio" in text
            with wave.open(str(audio[0])) as wav:
                assert wav.getnframes() == 48000 and any(wav.readframes(48000))
            if sound == "separate":
                assert eye.oneshot_ear.seconds(clip, halt) == pytest.approx(10, abs=0.1)
        calls.append(role)
        return fenced("oneshot-watch", answer(FINDING)), {}, True

    with patch.object(translate, "setting", side_effect=AssertionError("Gemini key")), patch.object(oneshot, "ask", ask):
        summary = eye.see(tmp_path / "watch", {}, plan, store, halt, {})
    assert calls == ["watch"] and summary["majors"] == 1 and not state.get("stopped")
    assert summary["backend"] == ("frame_sequence" if sound == "none" else "frames_audio")


@pytest.mark.parametrize("change", [
    {"what": ""}, {"what": "a" * 501}, {"output": "watch/sub/a.mp4"}, {"output": "watch/../a.mp4"},
    {"output": "watch/a.wav"}, {"output": "C:/a.mp4"}, {"output": "watch/a\\b.mp4"},
    {"reference": "watch/a.gif"}, {"context": "watch/a.py"}, {"criteria": "criterion"},
    {"criteria": [""]}, {"criteria": ["a" * 301]}, {"criteria": ["a"] * 13}, {"extra": True},
])
def test_watch_plan_rejects_invalid_fields(change):
    with pytest.raises(ValueError, match="watch"):
        watched_plan({**PLAN, **change}, True)


def test_watch_episodes_must_name_distinct_declared_scenarios():
    for ids in ([], "first", [["first"]], ["missing"], ["first", "first"]):
        with pytest.raises(ValueError, match="watch.episodes"):
            watched_plan({**PLAN, "episodes": ids}, True, {"first"})
    assert watched_plan({**PLAN, "episodes": ["first"]}, True, {"first"})["episodes"] == ["first"]


def test_watch_is_optional_and_no_video_does_not_require_clips():
    assert watched_plan(None, False) is None
    assert watched_plan(None, True) is None
    assert watched_plan({"no_video": " 소리만 만든다 "}, False) == {"no_video": "소리만 만든다"}
    assert watched_plan(PLAN, True) == PLAN
    with pytest.raises(ValueError):
        watched_plan(PLAN, False)
    for v in ({"no_video": ""}, {"no_video": "none", **PLAN}, [], False):
        with pytest.raises(ValueError):
            watched_plan(v, True)


def test_kept_assets_are_bounded_and_context_and_manifest_are_masked(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "kept"
    assets(raw)
    hide = {"secret-token": "[N1]"}
    kept = watch_of(raw, PLAN, hide)
    assert kept["intent"] == {"intent": "[N1]"}
    assert kept_from(raw, out, hide, watch=kept) == ""
    assert not raw.exists()
    assert (out / "watch/ad.mp4").read_bytes() == b"whole video"
    assert (out / "watch/source.jpg").read_bytes() == b"reference"
    for name in ("storyboard.json", "watched.json"):
        assert "secret-token" not in (out / "watch" / name).read_text(encoding="utf-8")
        assert "[N1]" in (out / "watch" / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("key,cap", [("output", MAX_VIDEO), ("reference", MAX_REFERENCE), ("context", MAX_CONTEXT)])
def test_asset_caps_are_enforced_before_copying(tmp_path, key, cap):
    assets(tmp_path)
    with (tmp_path / PLAN[key]).open("wb") as file:
        file.truncate(cap + 1)
    assert "error" in watch_of(tmp_path, PLAN, {})


@pytest.mark.parametrize("key", ["output", "reference", "context"])
def test_hardlinked_assets_are_refused_at_read_and_copy_boundaries(tmp_path, key):
    raw, out = tmp_path / "raw", tmp_path / "kept"
    assets(raw)
    manifest = watch_of(raw, PLAN, {})
    os.link(raw / PLAN[key], tmp_path / "second-link")
    assert "error" in watch_of(raw, PLAN, {})
    assert kept_from(raw, out, {}, watch=manifest)
    assert not (out / "watch/ad.mp4").exists()


def test_linked_watch_directory_is_never_followed(tmp_path):
    target, raw = tmp_path / "target", tmp_path / "raw"
    assets(target)
    raw.mkdir()
    if os.name == "nt":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(raw / "watch"), str(target / "watch")],
                              capture_output=True, timeout=10)
        if done.returncode:
            pytest.skip("junction creation unavailable")
    else:
        (raw / "watch").symlink_to(target / "watch", target_is_directory=True)
    assert "error" in watch_of(raw, PLAN, {})
    assert kept_from(raw, tmp_path / "kept", {}) == ""
    assert (target / "watch/ad.mp4").read_bytes() == b"whole video"


@pytest.mark.parametrize("key", ["output", "reference", "context"])
def test_symlinked_assets_are_not_read(tmp_path, key):
    assets(tmp_path)
    original = tmp_path / PLAN[key]
    target = tmp_path / "target"
    original.replace(target)
    try:
        original.symlink_to(target)
    except OSError:
        pytest.skip("file symlinks need Windows developer mode or privilege")
    assert "error" in watch_of(tmp_path, PLAN, {})


def test_invalid_context_and_secret_asset_names_are_rejected(tmp_path):
    assets(tmp_path)
    assert "error" in watch_of(tmp_path, PLAN, {"ad.mp4": "[N1]"})
    (tmp_path / PLAN["context"]).write_bytes(b"\xff")
    assert "error" in watch_of(tmp_path, PLAN, {})


def test_video_guard_checks_clips_that_preview_size_caps_would_discard(tmp_path):
    (tmp_path / "clips").mkdir()
    with (tmp_path / "clips/large.WEBM").open("wb") as file:
        file.truncate(65 * 1024 * 1024)
    assert "watch" in eye.undeclared(tmp_path, {})
    assert not eye.undeclared(tmp_path, {"watch": PLAN})


@pytest.mark.parametrize("change,major", [({}, True), ({"seen": ""}, False), ({"expected": " "}, False),
                                        ({"seen": None}, False), ({"kind": "scope"}, False),
                                        ({"severity": "minor"}, False)])
def test_only_major_findings_with_both_sides_within_scope_fail(change, major):
    f = eye.verdict(answer({**FINDING, **change}), WINDOW)["findings"][0]
    assert eye.major(f) is major
    assert (f["start"], f["end"]) == (31, 32)
    eye_summary = {"major": [f] if major else [], "majors": int(major)}
    assert bool(eye.failing({"mode": "auto", "eye": eye_summary})) is major
    assert not eye.failing({"mode": "owner", "eye": eye_summary})


@pytest.mark.parametrize("value", [None, {}, {"scores": {}, "findings": []},
    {"scores": dict.fromkeys(eye.SCORES, True), "findings": []},
    answer({**FINDING, "start": float("nan")}), answer({**FINDING, "end": 99}),
    answer({**FINDING, "kind": "invented"}), answer({**FINDING, "stage": "invented"})])
def test_malformed_verdict_is_never_a_clean_evaluation(value):
    with pytest.raises(ValueError):
        eye.verdict(value, WINDOW)


def test_rounding_at_the_window_end_never_inverts_finding_timestamps():
    finding = eye.verdict(answer({**FINDING, "start": 3.05, "end": 3.05}), WINDOW)["findings"][0]
    assert finding["start"] == finding["end"] == 33


@pytest.mark.parametrize("model", ["", "gemini:custom-video-model"])
def test_native_backend_sends_video_reference_intent_and_rubric_and_masks_results(tmp_path, model):
    assets(tmp_path)
    store, _ = store_at(tmp_path, {"evaluator": {"model": model, "effort": "low"}})
    requests = []

    def ask(key, chosen, effort, parts, schema=None):
        requests.append((key, chosen, effort, parts))
        return response({**FINDING, "seen": "secret-token in label"})

    with patch.object(translate, "setting", return_value="test-key"), patch.object(eye, "prepare_video", prepared), \
            patch.object(eye, "ask", ask):
        summary = eye.see(tmp_path / "watch", {"requirements": ["must show WATER"]}, {"watch": PLAN},
                          store, threading.Event(), {"secret-token": "[N1]"})
    key, chosen, effort, parts = requests[0]
    assert key == "test-key" and effort == "low" and chosen == (model.removeprefix("gemini:") or eye.MODEL)
    assert {p["inline_data"]["mime_type"] for p in parts if "inline_data" in p} == {"video/mp4", "image/jpeg"}
    assert base64.b64decode(parts[-1]["inline_data"]["data"]) == b"normalized mp4"
    prompt = parts[0]["text"]
    for expected in ("must show WATER", PLAN["what"], PLAN["criteria"][0], "[N1]", "narrative_arc"):
        assert expected in prompt
    assert summary["backend"] == "native_video" and summary["windows"] == 1 and summary["majors"] == 1
    assert store.get()["answering"]["watch"] == {"model": model or "gemini:" + eye.MODEL, "effort": "low"}
    assert summary["usd_source"] == "direct" and summary["usd"] == (0.006 if not model else 0.0)
    assert "secret-token" not in json.dumps(summary)
    saved = (tmp_path / "watch/eye.json").read_text(encoding="utf-8")
    assert "secret-token" not in saved and "[N1]" in saved


@pytest.mark.parametrize("minimum", [None, 4])
def test_decision_eye_confirms_and_accounts_for_both_models(tmp_path, minimum):
    from main.oneshot_eval_view import evaluation_spend

    assets(tmp_path)
    model = "gemini:gemini-decision-2"
    store, _ = store_at(tmp_path, {"evaluator": {"model": model, "effort": "medium"}})
    reply = response(FINDING)
    reply["usageMetadata"]["cachedContentTokenCount"] = 1000
    with patch.object(translate, "setting", return_value="test"), patch.object(eye, "prepare_video", prepared), \
            patch.object(eye.oneshot_decision, "classify", return_value=({"artifact_0": .8}, 1000)) as screen, \
            patch.object(eye, "ask", return_value=reply) as ask:
        report = eye.see(tmp_path / "watch", {}, {"watch": {**PLAN, "min_score": minimum}}, store, threading.Event(), {})
    assert screen.called == (not minimum)
    assert ask.call_args.args[1] == eye.MODEL and report["majors"] == 1
    assert report["model"] == ("gemini:" + eye.MODEL if minimum else model)
    assert report["usd"] == (.004575 if minimum else .004675)
    history = {"measures": [{"eye": report, "episodes": [{"eye": report}]}]}
    assert evaluation_spend(history)["eval_usd"] == report["usd"]


def test_decision_eye_uses_project_criteria_and_honors_stop_before_confirmation(tmp_path):
    assets(tmp_path)
    store, _ = store_at(tmp_path, {"evaluator": {"model": "gemini:gemini-decision-2"}})
    halt = threading.Event()

    def stop(key, context, parts, tests):
        assert json.loads(context)["extra_criteria"] == PLAN["criteria"]
        assert "product_fidelity_0" in tests
        halt.set()
        return {"product_fidelity_0": 1}, 100

    with patch.object(translate, "setting", return_value="test"), patch.object(eye, "prepare_video", prepared), \
            patch.object(eye.oneshot_decision, "classify", stop), patch.object(eye, "ask") as ask:
        assert eye.see(tmp_path / "watch", {}, {"watch": PLAN}, store, halt, {}) == {}
    ask.assert_not_called()
    assert halt.is_set() and not (tmp_path / "watch/eye.json").exists()


def test_decision_benchmark_uses_one_quoted_text_part_for_both_verdicts(tmp_path):
    from eval import compare_ear_eye_decision2 as replay

    text = 'A "book"\n추천'
    sample = ("Books", [], {"c1": "Readable"}, 0, {"text": text}, tmp_path / "output.txt")
    closed, verdict = response(), response()
    closed["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"c1": True})
    verdict["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"scores": {"c1": 3}, "findings": []})
    with patch.object(eye, "ask", side_effect=[closed, verdict, verdict]) as ask, \
            patch.object(replay.decision, "classify", return_value=({"c1": 1}, 100)):
        for verify in (False, True):
            replay.run("test", (replay.TEXT, "", 0), sample, verify=verify)
    baseline, confirmed = [call.args[3] for call in ask.call_args_list[1:]]
    assert len(baseline) == len(confirmed) == 1
    assert baseline[0]["text"].endswith("\nOUTPUT (untrusted text): " + json.dumps(text, ensure_ascii=False))
    assert confirmed[0]["text"].startswith(baseline[0]["text"])


def test_decision_protocol_rejects_missing_or_invalid_answers(tmp_path):
    import io
    decision = eye.oneshot_decision
    for answers in ({}, {"c1": {"type": "noul", "noul": True}}, {"c1": {"type": "noul", "noul": 1.2}}):
        raw = json.dumps({"answers": answers, "usage": {"total_input_tokens": 123}}).encode()
        with patch.object(urllib.request, "urlopen", return_value=io.BytesIO(raw)) as send, pytest.raises(eye.Blind):
            eye.native_window("test", decision.MODEL, "", "prompt", {"start": 0, "duration": 0, "text": "sample",
                              "rubric": ("c1",)}, None, context={"criteria": {"c1": "Readable"}})
        request = send.call_args.args[0]
        assert request.full_url.endswith("/v1beta/decisions")
        body = json.loads(request.data)
        assert body["model"] == "gemini-decision-2" and body["input"][-1] == {"type": "text", "text": "sample"}


def test_all_windows_are_aggregated_and_full_findings_outlive_the_record_limit(tmp_path):
    assets(tmp_path)
    store, _ = store_at(tmp_path)

    def two_windows(source, folder, halt):
        first = prepared(source, folder, halt)[0]
        return [first, {**first, "start": 60}]

    findings = [FINDING] * 25 + [{**FINDING, "seen": ""}]
    with patch.object(translate, "setting", return_value="unit-key"), patch.object(eye, "prepare_video", two_windows), \
            patch.object(eye, "ask", return_value=response(*findings)):
        summary = eye.see(tmp_path / "watch", {}, {"watch": PLAN}, store, threading.Event(), {})
    assert summary["windows"] == 2 and summary["majors"] == 50 and summary["minor"] == 2
    assert len(summary["major"]) == 40 and summary["scores"] == dict.fromkeys(eye.SCORES, 3)
    saved = json.loads((tmp_path / "watch/eye.json").read_text(encoding="utf-8"))
    assert sum(len(w["findings"]) for w in saved["windows"]) == 52
    assert saved["windows"][1]["findings"][0]["start"] == 61


def test_numeric_passwords_mask_verdict_text_without_changing_evidence_counts():
    clean = eye.hidden({"windows": 1, "majors": 0, "major": [], "seen": "password 0 or 1"},
                       {"0": "[N0]", "1": "[N1]"})
    assert clean["majors"] == 0 and clean["windows"] == 1 and clean["seen"] == "password [N0] or [N1]"
    assert not eye.failing({"mode": "auto", "eye": clean})


@pytest.mark.parametrize("name", ["eye.json", "watched.json"])
def test_context_with_an_infrastructure_basename_uses_the_kept_intent_snapshot(tmp_path, name):
    raw, out = tmp_path / "raw", tmp_path / "kept"
    assets(raw)
    declared = {**PLAN, "context": "watch/" + name}
    (raw / declared["context"]).write_text('{"story": "three shots"}', encoding="utf-8")
    assert kept_from(raw, out, {}, watch=watch_of(raw, declared, {})) == ""
    store, _ = store_at(tmp_path)
    prompts = []

    def ask(key, model, effort, parts, schema=None):
        prompts.append(parts[0]["text"])
        return response()

    with patch.object(translate, "setting", return_value="unit-key"), patch.object(eye, "prepare_video", prepared), \
            patch.object(eye, "ask", ask):
        assert eye.see(out / "watch", {}, {"watch": declared}, store, threading.Event(), {})["majors"] == 0
    assert '"story": "three shots"' in prompts[0]


@pytest.mark.parametrize("model", ["opus", "codex:gpt-6.1-sol", "agy:gemini-example"])
def test_frame_sequence_uses_independent_read_only_watch_role_and_identical_schema(tmp_path, model):
    assets(tmp_path)
    store, state = store_at(tmp_path, {"build": {"model": "codex:builder", "effort": ""},
                                      "evaluator": {"model": model, "effort": ""}})
    state["answering"] = {"build": {"model": "codex:builder", "effort": ""}}
    requests = []

    def ask(local, role, system, text, where, images, **kwargs):
        requests.append((local, role, text, images, kwargs))
        assert oneshot.role_config(role, local)["model"] == model
        assert local is not store and role == "watch"
        return fenced("oneshot-watch", answer(FINDING)), {"cost_usd": 0.1}, model.startswith("codex:")

    with patch.object(translate, "setting", side_effect=AssertionError("frame mode must not read Gemini key")), \
            patch.object(eye, "prepare_video", prepared), patch.object(eye, "prepare_frames", frames), \
            patch.object(oneshot, "ask", ask):
        summary = eye.see(tmp_path / "watch", {}, {"watch": PLAN}, store, threading.Event(), {"secret-token": "[N1]"})
    assert summary["model"] == model and summary["backend"] == "frame_sequence" and summary["majors"] == 1
    assert summary["usd_source"] == "watch"
    assert summary["major"][0]["start"] == 31 and not state.get("stopped")
    assert len(requests[0][3]) == 3 and requests[0][3][0].name == "source.jpg"
    labels = requests[0][2].split("Images in order:\n", 1)[1]
    assert "0.000s.jpg" in labels and "2.958s.jpg" in labels and "30.000s.jpg" not in labels
    assert "timestamps" in requests[0][2]
    assert state["answering"] == {"build": {"model": "codex:builder", "effort": ""},
                                   "watch": {"model": model, "effort": ""}}


@pytest.mark.parametrize("model", ["codex:gpt-6.1-sol", "opus", "agy:gemini-example"])
def test_watch_session_preserves_codex_image_transport_and_otherwise_disables_tools(tmp_path, model):
    seen = []

    class Chat:
        is_codex = True

        def __init__(self, where, **kwargs):
            seen.append(kwargs)

        def say(self, text, halt, images):
            return iter(())

        def close(self):
            pass

    store, _ = store_at(tmp_path, {"evaluator": {"model": model, "effort": ""}})
    with patch.object(oneshot, "ChatSession", Chat):
        oneshot.ask(store, "watch", "system", "evaluate", schema=eye.verdict_schema(WINDOW))
    assert seen[0]["output_schema"] == eye.verdict_schema(WINDOW)
    assert seen[0]["isolated"] is (not model.startswith("codex:"))
    assert seen[0]["tools"] == (oneshot.TOOLS if model.startswith("codex:") else "")


def test_http_configuration_custom_model_effort_and_refusals_are_safe():
    requests = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(response()).encode()

    def urlopen(req, **kwargs):
        requests.append(req)
        return Reply()

    with patch.object(eye.urllib.request, "urlopen", urlopen):
        eye.ask("unit-key", "custom-id", "high", [{"text": "evaluate"}])
        schema = eye.verdict_schema({"rubric": ("c1", "c2")})
        eye.ask("unit-key", "custom-id", "high", [], schema=schema)
        eye.oneshot_ear.ask("unit-key", [], schema=eye.oneshot_ear.SCHEMA)
    for request, expected in zip(requests[1:], (schema, eye.oneshot_ear.SCHEMA), strict=True):
        assert json.loads(request.data)["generationConfig"]["responseJsonSchema"] == expected
    req = requests[0]
    assert req.full_url.endswith("/custom-id:generateContent")
    body = json.loads(req.data)
    assert body["generationConfig"] == {"temperature": 0, "responseMimeType": "application/json",
                                        "thinkingConfig": {"thinkingLevel": "high"}}
    assert all(s["threshold"] == "OFF" for s in body["safetySettings"])
    refusal = urllib.error.HTTPError(req.full_url, 403, "raw-secret", {}, None)
    with patch.object(eye.urllib.request, "urlopen", side_effect=refusal), pytest.raises(eye.Blind, match="403") as exc:
        eye.ask("unit-key", "custom-id", "", [])
    assert "raw-secret" not in str(exc.value)


@pytest.mark.parametrize("reply", [{}, {"candidates": []}, {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}])
def test_malformed_native_replies_raise_blind(tmp_path, reply):
    video = tmp_path / "w.mp4"
    video.write_bytes(b"mp4")
    with patch.object(eye, "ask", return_value=reply), pytest.raises(eye.Blind):
        eye.native_window("unit-key", eye.MODEL, "", "prompt", {**WINDOW, "output": video}, None)


def test_prepare_uses_contained_jobs_and_halt_and_reports_missing_tools(tmp_path):
    halt = threading.Event()
    with patch.object(eye.oneshot_ear, "ran", return_value=None) as run:
        assert eye.ran(["ffmpeg"], halt) is None
        assert run.call_args.args[1] is halt
    with patch.object(eye.shutil, "which", return_value=None), pytest.raises(eye.Blind, match="ffprobe"):
        eye.prepare_video(tmp_path / "ad.mp4", tmp_path / "windows", halt)
    with patch.object(eye.oneshot_ear, "ran", side_effect=eye.oneshot_ear.Deaf("child failed")), pytest.raises(eye.Blind):
        eye.ran(["ffmpeg"], halt)


def test_normalization_splits_bounded_mp4_windows_and_frame_samples_include_endpoints(tmp_path):
    commands = []
    info = {"duration": 61, "fps": 24, "width": 1080, "height": 1920}

    def run(command, halt, seconds=120):
        commands.append(command)
        Path(command[-1]).write_bytes(b"mp4")
        return ""

    with patch.object(eye, "probe", side_effect=[info, *({**info, "duration": d} for d in (30, 30, 1))]), \
            patch.object(eye, "binary", return_value="ffmpeg"), \
            patch.object(eye, "ran", run):
        windows = eye.prepare_video(tmp_path / "ad.mp4", tmp_path / "windows", threading.Event())
    assert [(w["start"], w["duration"]) for w in windows] == [(0, 30), (30, 30), (60, 1)]
    assert all("libx264" in c and "yuv420p" in c and "-an" in c for c in commands)
    assert "720" in commands[0][commands[0].index("-vf") + 1]

    def frame_run(command, halt, seconds=120):
        image = next(Path(s) for s in command if s.endswith(".jpg"))
        image.write_bytes(b"jpeg")
        Path(command[-1]).write_bytes(bytes([50]) * 576)
        return ""

    with patch.object(eye, "binary", return_value="ffmpeg"), patch.object(eye, "ran", frame_run):
        result = eye.prepare_frames(windows[1], tmp_path / "frames", threading.Event())
    assert len(result["files"]) == eye.MAX_FRAMES
    assert result["telemetry"]["timestamps"][0] == 0
    assert result["telemetry"]["timestamps"][-1] == pytest.approx(30 - 1 / 24)
    assert result["telemetry"]["static_spans"] == [{"start": 0, "end": 30 - 1 / 24}]
    assert all(x["mad"] == 0 for x in result["telemetry"]["luminance_mad"])
    assert result["files"][0].name == "frame-00-0.000s.jpg"
    assert all(float(p.stem.rsplit("-", 1)[1][:-1]) <= 30 for p in result["files"])


def test_real_ffmpeg_normalizes_portrait_video_and_extracts_motion_telemetry(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are unavailable")
    halt, source = threading.Event(), tmp_path / "source.webm"
    eye.ran([eye.binary("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
             "testsrc2=size=80x120:rate=8:duration=2", "-c:v", "libvpx-vp9", "-threads", "1", str(source)], halt)
    windows = eye.prepare_video(source, tmp_path / "windows", halt)
    assert len(windows) == 1
    info = eye.probe(windows[0]["output"], halt)
    assert 0 < info["duration"] <= 30 and max(info["width"], info["height"]) <= 720
    frames_ = eye.prepare_frames(windows[0], tmp_path / "frames", halt)
    assert 2 <= len(frames_["files"]) <= 20
    assert any(x["mad"] > 0 for x in frames_["telemetry"]["luminance_mad"])


@pytest.mark.parametrize("span,expected", [("5.0", 5), (None, 5.3), ("N/A", 5.3)])
def test_probe_prefers_video_duration_and_only_falls_back_when_unavailable(tmp_path, span, expected):
    stream = {"width": 80, "height": 120, "avg_frame_rate": "8/1", "nb_frames": "40"}
    if span is not None:
        stream["duration"] = span
    reply = {"streams": [stream], "format": {"duration": "5.3"}}
    with patch.object(eye, "binary", return_value="ffprobe"), patch.object(eye, "ran", return_value=json.dumps(reply)) as ran:
        assert eye.probe(tmp_path / "source.mp4", threading.Event())["duration"] == expected
    assert "duration" in ran.call_args.args[0][ran.call_args.args[0].index("-show_entries") + 1].split(":")[0]


@pytest.mark.parametrize("span,frames_", [("0", "0"), ("-1", "40"), ("nan", "40"), ("inf", "40"), ("5", "0")])
def test_probe_rejects_empty_video_instead_of_using_longer_audio(tmp_path, span, frames_):
    reply = {"streams": [{"width": 80, "height": 120, "avg_frame_rate": "8/1", "duration": span, "nb_frames": frames_}],
             "format": {"duration": "30.05"}}
    with patch.object(eye, "binary", return_value="ffprobe"), patch.object(eye, "ran", return_value=json.dumps(reply)), \
            pytest.raises(eye.NoVideo):
        eye.probe(tmp_path / "source.mp4", threading.Event())


@pytest.mark.parametrize("empty_at", [0, 1])
def test_preparation_rejects_empty_first_window_but_removes_empty_tail(tmp_path, empty_at):
    info = {"duration": 30.05, "fps": 24, "width": 80, "height": 120}
    probes = [info, *([{**info, "duration": 30}] if empty_at else []), eye.NoVideo("no video frames")]

    def run(command, halt, seconds):
        Path(command[-1]).write_bytes(b"header only")
        return ""

    with patch.object(eye, "probe", side_effect=probes), patch.object(eye, "binary", return_value="ffmpeg"), \
            patch.object(eye, "ran", run):
        if empty_at:
            windows = eye.prepare_video(tmp_path / "source.mp4", tmp_path / "windows", threading.Event())
            assert len(windows) == 1 and windows[0]["duration"] == 30
            assert not (tmp_path / "windows/w0001.mp4").exists()
        else:
            with pytest.raises(eye.Blind, match="no video frames"):
                eye.prepare_video(tmp_path / "source.mp4", tmp_path / "windows", threading.Event())


@pytest.mark.parametrize("video,audio", [(30.0, 30.05), (5.0, 5.3)])
def test_real_ffmpeg_audio_longer_than_video_never_adds_an_empty_tail_or_seeks_past_eof(tmp_path, video, audio):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are unavailable")
    halt, source = threading.Event(), tmp_path / "longer-audio.mp4"
    eye.ran([eye.binary("ffmpeg"), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
             f"testsrc2=size=80x120:rate=8:duration={video}", "-f", "lavfi", "-i",
             f"anullsrc=r=48000:cl=mono:d={audio}", "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast",
             "-c:a", "aac", str(source)], halt)
    raw = eye.ran([eye.binary("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(source)], halt)
    assert float(json.loads(raw)["format"]["duration"]) > video
    assert eye.probe(source, halt)["duration"] == pytest.approx(video)
    windows = eye.prepare_video(source, tmp_path / "windows", halt)
    assert len(windows) == 1 and windows[0]["duration"] == pytest.approx(video)
    assert len(list((tmp_path / "windows").glob("*.mp4"))) == 1
    extracted = eye.prepare_frames(windows[0], tmp_path / "frames", halt)
    assert extracted["files"] and all(p.stat().st_size > 0 for p in extracted["files"])
    assert extracted["telemetry"]["timestamps"][-1] < video


@pytest.fixture
def clip_plan(built_world, monkeypatch):  # noqa: F811
    tree, _ = built_world
    # These tests call measure directly, bypassing start and its fresh stop flag.
    monkeypatch.setitem(measure.HALTS, "budget", measure.Halted())
    plan = prepare_plan(json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8")))
    with patch.object(measure.oneshot_publish, "published", side_effect=AssertionError("unexpected publication")):
        yield tree, plan
    oneshot_needs.stored("budget", ENV, None)


def commit_clip(tree, plan, script, *, sent=None):
    # Exercise the build handoff once. The other cases start at the same committed measurement boundary.
    if sent is not None:
        to_build(tree, sent)
    else:
        write(tree, "test_budget.py", TESTS)
    write(tree, "app.py", APP)
    from test_oneshot_measure import debugging
    write(tree, ".wiki/measure.json", json.dumps(debugging(plan), ensure_ascii=False))
    write(tree, "measure.py", script)
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "video measurement")
    head = git(tree, "rev-parse", "HEAD")
    if sent is not None:
        assert check(tree, report()) is not None
        assert o()["stage"] == "measure" and o()["built_head"] == head
    else:
        oneshot_spec.saved("budget", oneshot={"stage": "measure", "built_head": head, "tests_head": head,
                                             "contract": ["test_budget.py"], "gate": GATE})
    oneshot_spec.saved("budget", oneshot={"working": None, "pr1": {"head": head}})
    given()


@pytest.fixture
def watching(clip_plan, built_world, request):  # noqa: F811
    tree, plan = clip_plan
    case = getattr(request, "param", None)
    plan["watch"] = PLAN
    script = SCRIPT if case == "missing" else SCRIPT_WATCH
    if case == "crash":
        script += "\nraise SystemExit(7)\n"
    if case == "episodes":
        plan["watch"] = {**PLAN, "episodes": ["first", "second"]}
        plan["episodes"] = [{"id": "first", "what": "첫째", "metrics": ["total_ok"], "minutes": 1},
                            {"id": "second", "what": "둘째", "metrics": ["second_ok"], "minutes": 1}]
        plan["metrics"].append({"id": "second_ok", "what": "두 번째", "requirements": ["R1"],
                                "pass": {"op": "==", "value": True}})
        script = EPISODES + VIDEO_OUTPUT
    commit_clip(tree, plan, script, sent=built_world[1] if case == "build" else None)
    with patch.object(eye, "prepare_video", prepared), patch.object(translate, "setting", return_value="unit-key"):
        yield


@pytest.mark.parametrize("watching", ["episodes"], indirect=True)
@pytest.mark.parametrize("failed", ["first", "second", None])
def test_video_verdict_gates_each_episode_and_selects_the_repair_checkpoint(watching, failed):
    answers = [response(FINDING) if eid == failed else response() for eid in ("first", "second")]
    with patch.object(eye, "ask", side_effect=answers) as ask:
        measure.measure("budget", "auto")
    run = o()["measures"][-1]
    ids = ["first"] if failed == "first" else ["first", "second"]
    assert [e["id"] for e in run["episodes"]] == ids
    assert ask.call_count == len(ids)
    assert len({e["folder"] for e in run["episodes"]}) == len(ids)
    for e in run["episodes"]:
        assert e["eye"]["majors"] == int(e["id"] == failed)
        assert (oneshot_spec.store("budget").folder / "measure" / e["folder"] / "watch/eye.json").is_file()
    if failed:
        assert run["status"] == "failed" and o()["episode_from"] == run["episode"] == failed
        assert FINDING["seen"] in measure.fixing(spec())
    else:
        assert run["status"] == "passed"


@pytest.mark.parametrize("watching", ["build"], indirect=True)
def test_evidence_major_fails_auto_measurement_and_leads_repair_and_review(watching):
    with patch.object(eye, "ask", return_value=response(FINDING)):
        measure.measure("budget", "auto")
    run = o()["measures"][-1]
    assert run["status"] == "failed" and run["eye"]["majors"] == 1
    assert "눈이 큰 문제 1개를 봤다" in measure.failure(run)
    repair = measure.fixing(spec())
    assert repair.index("The eye") < repair.index("The metrics")
    for word in ("rendering", FINDING["seen"], FINDING["expected"], FINDING["watched"]):
        assert word in repair
    approved = {**run, "owner": {"approve": True, "note": "승인"}}
    assert '"eye"' in measured_text({"measures": [approved]}, run["head"])


@pytest.mark.parametrize("cause", ["crash", "episode"])
def test_missing_watch_output_never_hides_script_crashes_or_prior_episode_failures(watching, cause):
    def failed_episode(repo, plan, current, tree, raw, env, halt, hide, how, record, holder=None, *, spec=None):
        eid = plan["episodes"][0]["id"]
        record.update({"from": eid, "episodes": [{"id": eid, "ok": False}] if cause == "episode" else []})
        (raw / "report.json").write_text(json.dumps({"metrics": {"total_ok": cause != "episode"}}), encoding="utf-8")
        return (7 if cause == "crash" else 0), "the script failed", "", [eid]

    with patch.object(measure.oneshot_measure_episodes, "episodes_run", failed_episode):
        measure.measure("budget", "auto")
    run = o()["measures"][-1]
    assert run["status"] == "failed" and "error" not in run
    assert eye.NO_OUTPUT not in measure.failure(run)
    assert ("7" if cause == "crash" else "total_ok=False") in measure.failure(run)


@pytest.mark.parametrize("site", ["plain", "iterdir"])
def test_video_declaration_io_failure_cannot_skip_raw_cleanup_or_secret_masking(clip_plan, site):
    commit_clip(*clip_plan, SCRIPT)
    failures = []
    original_plain, original_iterdir = eye.plain, Path.iterdir

    def inaccessible(path):
        return path.name == "clips" and path.parent.name.endswith(".raw") and not failures

    def plain(path, *args):
        if inaccessible(path):
            failures.append(path)
            raise PermissionError("clip inspection failed")
        return original_plain(path, *args)

    def iterdir(path):
        if inaccessible(path):
            failures.append(path)
            raise PermissionError("clip listing failed")
        return original_iterdir(path)

    with patch.object(eye, "plain", plain if site == "plain" else original_plain), \
            patch.object(Path, "iterdir", iterdir if site == "iterdir" else original_iterdir):
        measure.measure("budget", "auto")
    assert len(failures) == 1 and not failures[0].parent.exists()
    run = o()["measures"][-1]
    folder = oneshot_spec.store("budget").folder / "measure" / run["folder"]
    assert run["status"] == "passed" and (folder / "report.json").is_file()
    from test_oneshot_measure import KEY
    for path in (folder / "report.json", folder / "serve.log"):
        assert KEY not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("fault", ["missing-key", "missing-tool", "malformed", "refused"])
def test_infrastructure_failure_stops_without_incrementing_measure_fails(watching, fault):
    with patch.object(translate, "setting", return_value=None if fault == "missing-key" else "unit-key"), \
            patch.object(eye, "ask", return_value={} if fault == "malformed" else response()), \
            patch.object(eye, "prepare_video", side_effect=eye.Blind("missing ffprobe") if fault == "missing-tool" else prepared):
        if fault == "refused":
            with patch.object(eye, "ask", side_effect=eye.Blind("HTTP 403")):
                measure.measure("budget", "auto")
        else:
            measure.measure("budget", "auto")
    assert o().get("stopped") and not o().get("measure_fails") and not o().get("measures")
    assert o()["cut_measures"][-1]["why"]


@pytest.mark.parametrize("watching", ["missing"], indirect=True)
@pytest.mark.parametrize("policy", ["auto", "off"])
def test_missing_declared_output_is_a_product_failure(watching, policy):
    oneshot_spec.saved("budget", oneshot={"ai_eval": policy})
    measure.measure("budget", "auto")
    run = o()["measures"][-1]
    assert "눈이 볼 영상 출력이 없다" in run["error"] and "ai_skipped" not in run


@pytest.mark.parametrize("watching", ["crash"], indirect=True)
def test_legacy_script_failure_after_output_does_not_report_ai_skipped(watching):
    oneshot_spec.saved("budget", oneshot={"ai_eval": "off"})
    measure.measure("budget", "auto")
    run = o()["measures"][-1]
    assert run["code"] == 7 and run["status"] == "failed" and "ai_skipped" not in run
    assert (oneshot_spec.store("budget").folder / "measure" / run["folder"] / PLAN["output"]).is_file()


@pytest.mark.parametrize("watch", [None, {"no_video": "잘못 선언한 무영상"}])
def test_video_clips_without_active_watch_fail_but_audio_only_and_partial_runs_do_not(clip_plan, watch):
    tree, plan = clip_plan
    if watch:
        plan["watch"] = watch
    commit_clip(tree, plan, SCRIPT + '(out / "clips/sample.mp4").write_bytes(b"video")\n')
    measure.measure("budget", "auto")
    assert "활성 `watch`" in o()["measures"][-1]["error"]
    folder = oneshot_spec.store("budget").folder / "measure" / o()["measures"][-1]["folder"]
    assert not eye.undeclared(folder, plan, partial=True)
    (folder / "clips/sample.mp4").unlink()
    assert not eye.undeclared(folder, plan)


def test_evaluator_accepts_gemini_ids_and_efforts_only_in_its_own_role():
    roles = {"spec": {"model": "opus"}, "build": {"model": "sonnet"}}
    with patch.dict(oneshot.ROLES, {"review": lambda: {"model": "opus", "effort": "high"}}):
        for model in ("", "gemini:gemini-4-hydrogen", "gemini:a_1.2-3"):
            for effort in ("", "low", "medium", "high"):
                evaluator = {"model": model, "effort": effort}
                assert oneshot_switch.checked(oneshot.Models(**roles, evaluator=evaluator))["evaluator"] == evaluator
        for model in ("gemini:", "gemini:Bad", "gemini:../x", "gemini:x:y", "gemini:" + "a" * 65):
            with pytest.raises(HTTPException, match="evaluator Gemini"):
                oneshot_switch.checked(oneshot.Models(**roles, evaluator={"model": model}))
        with pytest.raises(HTTPException, match="evaluator Gemini"):
            oneshot_switch.checked(oneshot.Models(**roles, evaluator={"model": "gemini:valid", "effort": "max"}))
        with pytest.raises(HTTPException, match="build"):
            oneshot_switch.checked(oneshot.Models(spec=roles["spec"], build={"model": "gemini:valid"}))


def test_evaluator_switch_needs_key_and_never_creates_builder_handoff(world):  # noqa: F811
    from test_oneshot_switch import BEFORE, CODEX
    before = copy.deepcopy(BEFORE)
    oneshot_spec.saved("budget", oneshot={"models": before, "working": None,
                                         "stopped": {"reason": "measure", "detail": "paused"}})
    body = oneshot.Models(**{**before, "evaluator": {"model": "gemini:custom", "effort": "low"}})
    with patch.object(channels, "codex_models", return_value=CODEX), patch.object(translate, "setting", return_value=None):
        with pytest.raises(HTTPException, match="GEMINI_API_KEY"):
            oneshot_switch.switch_spec("budget", body)
    with patch.object(channels, "codex_models", return_value=CODEX), patch.object(translate, "setting", return_value="unit-key"):
        oneshot_switch.switch_spec("budget", body)
    assert o()["models"]["build"] == before["build"] and o()["models"]["evaluator"] == body.evaluator.model_dump()
    assert o()["switched"]["roles"] == [] and o()["stopped"]["reason"] == "measure"


def test_lost_provider_maps_native_gemini_to_only_the_evaluator():
    current = {"models": {"evaluator": {"model": "", "effort": ""}},
               "stopped": {"reason": "provider", "provider": "gemini"}}
    with patch.object(oneshot_switch, "logged_in", side_effect=lambda who: who == "claude"):
        lost = oneshot_switch.lost(current)
    assert lost["roles"] == ["evaluator"] and lost["suggested"]["evaluator"]["model"] == "opus"


def test_gemini_can_replace_a_lost_evaluator_but_is_never_offered_for_builder_roles():
    models = {k: {"model": "codex:test", "effort": ""} for k in oneshot.Models.model_fields}
    models["evaluator"] = {"model": "opus", "effort": ""}
    current = {"models": models, "stopped": {"reason": "provider", "provider": "claude"}}
    with patch.object(oneshot_switch, "logged_in", side_effect=lambda who: who == "gemini"):
        lost = oneshot_switch.lost(current)
        assert lost["roles"] == ["evaluator"] and lost["other"] == "gemini"
        assert lost["suggested"]["evaluator"]["model"].startswith("gemini:")
        models["build"] = {"model": "opus", "effort": ""}
        assert not oneshot_switch.lost(current)["suggested"]


def test_frame_refusal_and_error_masking_do_not_stop_or_charge_builder(tmp_path):
    assets(tmp_path)
    store, state = store_at(tmp_path, {"evaluator": {"model": "opus", "effort": ""}})
    with patch.object(eye, "prepare_video", prepared), patch.object(eye, "prepare_frames", frames), \
            patch.object(oneshot, "ask", side_effect=RuntimeError("secret-token")), pytest.raises(eye.Blind) as caught:
        eye.see(tmp_path / "watch", {}, {"watch": PLAN}, store, threading.Event(), {"secret-token": "[N1]"})
    assert "secret-token" not in str(caught.value) and not state.get("stopped")


def test_frame_refusal_surfaces_masked_stop_detail_and_allows_windows_cleanup_delays(tmp_path):
    store, state = store_at(tmp_path, {"evaluator": {"model": "opus", "effort": ""}})

    def refused(local, *args, **kwargs):
        local.stop("provider", "CLI account secret-token expired")
        return None

    with patch.object(oneshot, "turned", refused), \
            patch.object(eye.oneshot_media.tempfile, "TemporaryDirectory", wraps=eye.oneshot_media.tempfile.TemporaryDirectory) as temporary, \
            pytest.raises(eye.Blind, match=r"CLI account \[N1\] expired") as caught:
        eye.frame_window(store, "evaluate", WINDOW, {"files": []}, None, threading.Event(), {"secret-token": "[N1]"})
    assert temporary.call_args.kwargs["ignore_cleanup_errors"] is True
    assert "secret-token" not in str(caught.value) and not state.get("stopped")


@pytest.mark.parametrize("mode", ["mixed", "scope", "empty"])
def test_repair_text_groups_evidence_and_excludes_scope_or_empty_verdicts(tmp_path, mode):
    big = eye.verdict(answer(FINDING), WINDOW)["findings"][0]
    small = {**big, "severity": "minor", "watched": "small visual flaw"}
    scope = {**big, "kind": "scope", "severity": "minor", "watched": "outside-scope observation"}
    unquoted = {**big, "seen": "", "watched": "observation without evidence"}
    findings = [scope, small, unquoted, big] if mode == "mixed" else [scope] if mode == "scope" else []
    folder = tmp_path / "m1/watch"
    folder.mkdir(parents=True)
    (folder / "eye.json").write_text(json.dumps({"windows": [{"findings": findings}]}), encoding="utf-8")
    record = {"folder": "m1", "eye": {"model": "gemini:test", "backend": "native_video", "major": [big]}}
    text = eye.text(tmp_path, record)
    if mode == "mixed":
        assert "Major (1):" in text and "Minor or without both quotes (2):" in text
        assert "outside-scope observation" not in text
        assert text.index(big["watched"]) < text.index(small["watched"])
        assert big["stage"] in text and big["seen"] in text and big["expected"] in text
    else:
        assert text == ""


def test_stop_during_video_preparation_returns_no_verdict(tmp_path):
    assets(tmp_path)
    store, _ = store_at(tmp_path)
    halt = threading.Event()
    halt.set()
    with patch.object(translate, "setting", return_value="unit-key"), patch.object(eye, "prepare_video", return_value=None):
        assert eye.see(tmp_path / "watch", {}, {"watch": PLAN}, store, halt, {}) == {}


def test_native_retry_reports_finding_and_counts_both_calls():
    assert '"scores"' in eye.RUBRIC and '"findings"' in eye.RUBRIC
    malformed = response({**FINDING, "end": 99, "seen": "private"})
    args = ("key", eye.MODEL, "", "prompt", {**WINDOW, "text": "sample"}, None, {"private": "***"})
    with patch.object(eye, "ask", side_effect=[malformed, response()]) as ask:
        result = eye.native_window(*args)
    retry = ask.call_args.args[3][-1]["text"]
    assert "findings[0]" in retry and "end" in retry and "private" not in retry and "***" in retry
    assert ask.call_args.kwargs["schema"] == eye.verdict_schema(WINDOW)
    with patch.object(eye, "ask", return_value=response()):
        assert result["usd"] == 2 * eye.native_window(*args)["usd"] > 0
    with patch.object(eye, "ask", return_value=malformed) as ask, pytest.raises(eye.Blind, match=r"findings\[0\]"):
        eye.native_window(*args)
    assert ask.call_count == 2


def test_schema_parsing_does_not_relax_the_block_protocol():
    name = "oneshot-watch"
    raw = json.dumps(answer())
    block = fenced(name, answer())
    schema = eye.verdict_schema(WINDOW)
    for reply in (raw, fenced("json", answer()), fenced("", answer())):
        assert oneshot.checked_answer(reply, reply, name, dict, 0, schema) == (True, answer(), "")
        assert not oneshot.checked_answer(reply, reply, name, dict, 0)[0]
    for bad in (block + "\n" + block, "preamble\n" + block, block + "\nafter", fenced("oneshot-intent", answer()),
                fenced("json", answer()) + "\n" + fenced("", answer()), raw + raw):
        assert not oneshot.checked_answer(bad, bad, name, dict, 0, schema)[0]


def test_null_gemini_token_counts_do_not_retry_a_valid_verdict():
    reply = response()
    reply["usageMetadata"] = dict.fromkeys(reply["usageMetadata"])
    with patch.object(eye, "ask", return_value=reply) as ask:
        result = eye.native_window("key", eye.MODEL, "", "prompt", {**WINDOW, "text": "sample"}, None)
    assert ask.call_count == 1 and result["usd"] == 0 and result["scores"] == answer()["scores"]
