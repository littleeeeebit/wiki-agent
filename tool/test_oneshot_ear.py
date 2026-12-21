"""oneshot step 23: the ear hears the product's output beside the real original, and what it hears leads the repair.

See `docs/plans/oneshot/23-the-agent-listens.md`. The measuring script is the stand-in of `test_oneshot_measure`,
leaving the product's whole output; wiki-agent fetches the original and cuts the windows itself. Gemini is not
reached (`oneshot_ear.ask` is replaced), nor the network (`oneshot_ear.fetched` is), and ffmpeg is stood in for
except where a test needs the real one.
"""

import http.client
import json
import shutil
import subprocess
import sys
import threading
import wave
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

import translate
from main import oneshot, oneshot_ear, oneshot_live_source, oneshot_spec
from main import oneshot_measure as measure
from main.oneshot_kept import listen_of
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_build import built_world, check, git, o, report, spec, write  # noqa: F401
from test_oneshot_measure import SCRIPT, at_measure, given  # noqa: F401 — `at_measure` is a fixture
from test_oneshot_spec import fenced, world  # noqa: F401 — `world` is a fixture

LISTEN = SCRIPT + '''
(out / "listen").mkdir()
(out / "listen" / "dub.mp3").write_bytes(b"ID3dub")   # the product's whole output, nothing else
(out / "listen" / "speakers.json").write_text(json.dumps({"speakers": [{"name": "Gigi", "gender": "여성", "at": 75}]}),
                                              encoding="utf-8")
'''
PLAN = {"what": "원본 영상 옆에 둔 한국어 더빙", "output": "listen/dub.mp3", "source": {"input": "M1", "start": 63}}
LOST = {"start": 2, "end": 5, "kind": "completeness", "severity": "major", "original": "ドアを開けて",
        "output": "무음", "heard": "Gigi 의 대사가 더빙되지 않고 빠졌다"}


def answered(*findings):
    """Gemini's answer carrying `findings`, and the requests it was asked, as `oneshot_ear.ask` returns them."""

    asked = []

    def ask(key, parts, schema=None):
        asked.append((key, parts))
        text = json.dumps({"scores": dict.fromkeys(oneshot_ear.KINDS[:-1], 2), "findings": list(findings)}, ensure_ascii=False)
        return {"candidates": [{"content": {"parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 100, "thoughtsTokenCount": 300}}
    return ask, asked


@pytest.mark.parametrize("fault, astra", [("", False), ("origin", False), ("output", False), ("", True)])
def test_episode_listening_uses_each_output_and_its_own_original(listening, fault, astra):  # noqa: F811
    tree, _, fetches = listening
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["listen"] = {"version": 2, "what": "더빙", "output": "listen/dub.mp3"}
    episodes = ["video", "dub13", "live"]
    template = plan["episodes"][0]
    metric = plan["metrics"][0]
    plan["metrics"], plan["episodes"] = [], []
    for i, eid in enumerate(episodes):
        inp = f"M{i + 3}"
        plan["inputs"].append({**plan["inputs"][0], "id": inp, "env": f"BUDGET_ORIGINAL_{i}"})
        plan["metrics"].append({**metric, "id": eid})
        start = {"artifact": "listen-source.json", "field": "start_s"} if eid == "live" else i + 1
        plan["episodes"].append({**template, "id": eid, "metrics": [eid],
                                 "listen": {"source": {"input": inp, "start_s": start}}})
    from test_oneshot_measure import debugging
    write(tree, ".wiki/measure.json", json.dumps(debugging(plan), ensure_ascii=False))
    write(tree, "measure.py", """
import hashlib, json, os, pathlib, subprocess, sys
out = pathlib.Path(sys.argv[1])
eid = os.environ["ONESHOT_EPISODE"]
stage = out / "stages" / eid / "intermediate"
stage.mkdir(parents=True)
(stage / "sample.json").write_text(json.dumps(eid))
(out / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id=eid, ok=True)])))
(out / "report.json").write_text(json.dumps({"metrics": {eid: True}}))
(out / "listen").mkdir()
(out / "clips").mkdir()
(out / "clips" / "sample.wav").write_bytes(b"RIFF")
if not (eid == "live" and FAULT == "output"):
    (out / "listen" / "dub.mp3").write_bytes(eid.encode())
if eid == "live":
    (out / "listen-source.json").write_text(json.dumps({"state":"ready","start_s":999}))
    if FAULT != "origin":
        ctx = json.loads(os.environ["ONESHOT_LISTEN_CONTEXT"])
        (out / "listen-output.json").write_text(json.dumps({**ctx, "state":"ready","files":[{"seq":43}],
            "output":{"path":"listen/dub.mp3","sha256":hashlib.sha256(eid.encode()).hexdigest()}}))
""".replace("FAULT", repr(fault)))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "three listening episodes")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "만들었다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    given()
    for i, eid in enumerate(episodes):
        measure.give("budget", f"M{i+3}", measure.Value(value=f"https://example.test/{eid}",
                     head=o()["built_head"], env=f"BUDGET_ORIGINAL_{i}", kind="text"))
    cuts = []
    def cut(source, prefix, start, halt, length=None, *, pcm=False):
        cuts.append((source.read_bytes(), start))
        return windows(1, 1)(source, prefix, start, halt, length, pcm=pcm)
    class Capture:
        def __init__(self, url, folder, halt):
            self.broadcast = "live-broadcast"
            self.path = folder / "independent.ts"
            self.path.write_bytes(url.encode())

        def close(self):
            pass

    def duration(path, halt):
        return 35 if path.name == "dub.mp3" else 100

    if astra:
        oneshot_spec.saved("budget", oneshot={"models": {"build": {"model": oneshot.ASTRA, "effort": ""}}})
    reply = fenced("oneshot-listen", {"scores": dict.fromkeys(oneshot_ear.KINDS[:-1], 4), "findings": []})
    with (patch.object(oneshot, "ask", return_value=(reply, {}, True)) if astra else nullcontext()), \
            patch.object(oneshot_ear, "ask", answered()[0]), patch.object(oneshot_ear, "cut", cut), \
            patch.object(oneshot_ear, "seconds", duration), patch.object(oneshot_live_source, "Recording", Capture), \
            patch.object(oneshot_live_source, "align", return_value=(37, {"coverage_s": [0, 35]})):
        measure.measure("budget")
    last = o()["measures"][-1]
    assert last["status"] == ("failed" if fault else "passed"), last.get("error")
    used = episodes[:-1] if fault else episodes
    assert [u for u, _ in fetches] == [f"https://example.test/{eid}" for eid in episodes[:2]]
    if not fault:
        assert cuts[-1][0] == b"https://example.test/live"
    assert cuts[::2] == [(eid.encode(), 0) for eid in used]
    assert [start for _, start in cuts[1::2]] == [1, 2, 37][:len(used)]
    assert len({e["folder"] for e in last["episodes"] if e.get("ear")}) == len(used)
    assert {e["ear"]["model"] for e in last["episodes"] if e.get("ear")} == {
        oneshot.ASTRA if astra else oneshot_ear.MODEL}
    assert {e["ear"]["usd_source"] for e in last["episodes"] if e.get("ear")} == {"watch" if astra else "direct"}


def windows(n_output, n_original):
    """ffmpeg's stand-in: the output cuts into `n_output` windows, the original into `n_original`."""

    def cut(source, prefix, start, halt, length=None, *, pcm=False):
        prefix.parent.mkdir(exist_ok=True)
        for i in range(n_output if prefix.name == "d" else n_original):
            if pcm:
                with wave.open(str(prefix.with_name(f"{prefix.name}-{i:03d}.wav")), "wb") as clip:
                    clip.setparams((1, 2, 8000, 0, "NONE", ""))
                    clip.writeframes(bytes(16000 * (30 if i == 0 else 5)))
            else:
                prefix.with_name(f"{prefix.name}-{i:03d}.mp3").write_bytes(b"ID3" + prefix.name.encode())
        return True
    return cut


@pytest.fixture
def listening(at_measure, tmp_path):  # noqa: F811 — the imported fixture, by its name
    tree, sent = at_measure
    write(tree, "measure.py", LISTEN)
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["listen"] = PLAN
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "listen")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "만들었다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    given()
    original, fetches = tmp_path / "original.webm", []
    original.write_bytes(b"original")

    def fetched(url, cache, halt):
        fetches.append((url, cache))
        return original

    with patch.object(translate, "setting", lambda name: "gemini-key" if name == "GEMINI_API_KEY" else None), \
            patch.object(oneshot_ear, "fetched", fetched), patch.object(oneshot_ear, "cut", windows(2, 2)), \
            patch.object(oneshot_ear, "seconds", lambda source, halt: 35.0):
        yield tree, sent, fetches


def test_astra_hears_both_sides_of_each_window_without_a_gemini_key(listening):
    oneshot_spec.saved("budget", oneshot={"models": {"spec": {"model": oneshot.ASTRA, "effort": "high"}}})
    heard = []

    def ask(local, role, system, text, where, images, **kwargs):
        assert role == "watch" and oneshot.role_config(role, local)["model"] == oneshot.ASTRA
        assert "ORIGINAL" in text and "OUTPUT" in text and not images
        heard.append([p.name for p in kwargs["audio"]])
        answer = {"scores": dict.fromkeys(oneshot_ear.KINDS[:-1], 4), "findings": [{**LOST, "severity": "minor"}]}
        return fenced("oneshot-listen", answer), {}, True

    with patch.object(oneshot, "ask", ask), patch.object(translate, "setting", return_value=None), \
            patch.object(oneshot_ear, "ask", side_effect=AssertionError("Gemini fallback")):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "passed" and run["ear"]["model"] == oneshot.ASTRA and run["ear"]["minor"] == 2
    assert heard == [["o-000.wav", "d-000.wav"], ["o-001.wav", "d-001.wav"]]


def test_astra_retries_a_finding_past_the_end_of_a_short_window(tmp_path):
    from test_oneshot_watch import store_at
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are unavailable")
    store, _ = store_at(tmp_path, {"build": {"model": oneshot.ASTRA, "effort": ""}})
    output = tmp_path / "out.wav"
    original = tmp_path / "original.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=2", str(output)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=66", str(original)], check=True)
    (tmp_path / "heard.json").write_text('{"output":"out.wav"}', encoding="utf-8")
    plan = {"listen": PLAN, "inputs": [{"id": "M1", "env": "INPUT"}]}
    replies = [(fenced("oneshot-listen", {"scores": dict.fromkeys(oneshot_ear.KINDS[:-1], 4),
                                          "findings": [{**LOST, "start": a, "end": b}]}), {}, True)
               for a, b in [(24, 25), (1, 1.5)]]
    with patch.object(oneshot, "ask", side_effect=replies) as ask:
        result = oneshot_ear.hear(tmp_path, {}, plan, {}, tmp_path, threading.Event(), {}, original, store=store)
    assert ask.call_count == 2
    assert [(f["start"], f["end"]) for f in result["major"]] == [(64, 64.5)]


@pytest.mark.parametrize("ext, length, expected", [
    ("wav", 29.97, [29.97]), ("wav", 30, [30]), ("wav", 31, [30, 1]),
    ("mp3", 29.97, [29.97]), ("mp3", 30, [30]), ("mp3", 30.01, [30, 0.01]),
])
def test_astra_only_evaluates_windows_with_playable_output(tmp_path, ext, length, expected):
    from test_oneshot_watch import store_at
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are unavailable")
    store, _ = store_at(tmp_path, {"build": {"model": oneshot.ASTRA, "effort": ""}})
    output = tmp_path / f"out.{ext}"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=duration={length}", str(output)], check=True)
    (tmp_path / "heard.json").write_text(json.dumps({"output": output.name}), encoding="utf-8")
    reply = fenced("oneshot-listen", {"scores": dict.fromkeys(oneshot_ear.KINDS[:-1], 4), "findings": []})
    with patch.object(oneshot, "ask", return_value=(reply, {}, True)) as ask:
        result = oneshot_ear.hear(tmp_path, {}, {"listen": {"what": "tone"}}, {}, tmp_path,
                                  threading.Event(), {}, store=store)
    assert result["windows"] == ask.call_count == len(expected)
    assert len(list((tmp_path / "windows").glob("d-*.wav"))) == len(expected)
    pairs = json.loads((tmp_path / "pairs.json").read_text(encoding="utf-8"))
    assert [w["duration"] for w in pairs["windows"]] == pytest.approx(expected)


@pytest.mark.parametrize("frames", [720000, 718895])
def test_astra_preserves_the_end_cue_and_accepts_the_advertised_limit(tmp_path, frames):
    from test_oneshot_watch import store_at
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is unavailable")
    store, _ = store_at(tmp_path, {"spec": {"model": oneshot.ASTRA, "effort": ""}})
    cue = b"\x00\x20\x00\xe0" * 480
    with wave.open(str(tmp_path / "out.wav"), "wb") as clip:
        clip.setparams((1, 2, 24000, 0, "NONE", ""))
        clip.writeframes(bytes(2 * frames - len(cue)) + cue)
    (tmp_path / "heard.json").write_text('{"output":"out.wav"}', encoding="utf-8")

    def respond(local, role, system, text, *args, audio, **kwargs):
        with wave.open(str(audio[-1])) as clip:
            assert clip.getnframes() == frames and clip.readframes(frames).endswith(cue)
        end = float(text.split("from 0 to ")[1].split()[0])
        assert end == frames / 24000
        finding = {**LOST, "start": 29, "end": end, "severity": "minor"}
        return fenced("oneshot-listen", {"scores": dict.fromkeys(oneshot_ear.KINDS[:-1], 4),
                                         "findings": [finding]}), {}, True

    with patch.object(oneshot, "ask", side_effect=respond) as ask:
        result = oneshot_ear.hear(tmp_path, {}, {"listen": {"what": "cue"}}, {}, tmp_path,
                                  threading.Event(), {}, store=store)
    assert result["minor"] == ask.call_count == 1


def test_astra_refusal_stops_listening_without_falling_back(tmp_path):
    from test_oneshot_watch import store_at
    store, state = store_at(tmp_path, {"evaluator": {"model": oneshot.ASTRA, "effort": ""}})
    folder = windows_in(tmp_path, 2)
    with patch.object(oneshot_ear, "prepared", return_value=True), \
            patch.object(translate, "setting", side_effect=AssertionError("Gemini key")), \
            patch.object(oneshot, "ask", side_effect=RuntimeError("unavailable-secret")) as ask, \
            pytest.raises(oneshot_ear.Deaf, match=r"unavailable-\[KEY\]"):
        oneshot_ear.hear(folder, {}, {"listen": PLAN}, {}, tmp_path, threading.Event(), {"secret": "[KEY]"}, store=store)
    assert ask.call_count == 1 and not state.get("stopped") and not (folder / "ear.json").exists()


def test_a_major_quoted_finding_fails_the_servers_measurement_and_leads_the_repair(listening):
    _, sent, fetches = listening
    ask, asked = answered(LOST, {**LOST, "start": 20, "end": 22, "kind": "scope", "heard": "영어 구간"})
    with patch.object(oneshot_ear, "ask", ask):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "failed" and run["metrics"][0]["ok"]   # every metric passed; the ear did not
    assert run["ear"]["majors"] == 2 and [f["start"] for f in run["ear"]["major"]] == [65.0, 95.0]   # original's time
    assert measure.shown(spec())["measure"]["runs"][-1]["ear"]["scores"]["timing"] == 2
    text = sent[-1][2]
    assert sent[-1][1] == "build" and "귀가 큰 문제 2개를 들었다 — 1:05 Gigi" in text
    assert text.index("«ドアを開けて» / output «무음»") < text.index("The metrics")   # what was heard comes first
    # wiki-agent fetched the original from the input's address itself, into the run's own cache
    store = oneshot_spec.store("budget").folder
    assert fetches == [("https://example.test/live", store / "listen-cache")]
    prompt = asked[0][1][0]["text"]
    assert asked[0][0] == "gemini-key" and '"Gigi"' in prompt and "Pitch never tells a speaker's gender" in prompt
    assert "ORIGINAL, the real" in prompt and [p["text"] for p in asked[0][1] if p.get("text", "").endswith(":")] \
        == ["ORIGINAL:", "OUTPUT:"]
    kept = store / "measure" / run["folder"] / "listen"
    assert sorted(p.name for p in kept.iterdir()) == ["ear.json", "heard.json", "pairs.json", "windows"]
    assert sorted(p.name for p in (kept / "windows").iterdir()) == ["d-000.mp3", "d-001.mp3", "o-000.mp3", "o-001.mp3"]


def test_a_finding_without_both_quotes_or_out_of_scope_never_fails_a_measurement(listening):
    vague = {**LOST, "original": "", "heard": "대사가 일부 빠졌다"}
    with patch.object(oneshot_ear, "ask", answered(vague, {**LOST, "kind": "scope"})[0]):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "passed" and run["ear"]["majors"] == 0 and run["ear"]["minor"] == 4


def rebuilt(tree, message):
    git(tree, "commit", "-am", message)
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "고쳤다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})


def test_speech_made_from_text_is_heard_alone_against_what_it_should_say(listening):
    tree, _, fetches = listening
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["listen"] = {"what": "입력 문장을 읽은 한국어 음성", "output": "listen/dub.mp3"}
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    write(tree, "measure.py", LISTEN + '(out / "listen" / "text.txt").write_text("안녕하세요 여러분", encoding="utf-8")\n')
    rebuilt(tree, "tts")
    ask, asked = answered()
    with patch.object(oneshot_ear, "ask", ask):
        measure.measure("budget")
    assert o()["measures"][-1]["status"] == "passed" and not fetches
    assert [p["text"] for p in asked[0][1] if p.get("text", "").endswith(":")] == ["OUTPUT:"]
    assert "안녕하세요 여러분" in asked[0][1][0]["text"] and "there is no original sound" in asked[0][1][0]["text"]


def test_disabled_legacy_ear_keeps_the_output_without_fetching_or_scoring(listening):
    _, _, fetches = listening
    measure.ai_evaluation("budget", measure.AiEvaluation(head=o()["built_head"], policy="off"))
    with patch.object(oneshot_ear, "hear", side_effect=AssertionError("unexpected evaluation")):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "passed" and run["ai_skipped"] and not fetches and "ear" not in run
    assert (oneshot_spec.store("budget").folder / "measure" / run["folder"] / "listen/dub.mp3").is_file()


def test_no_key_stops_for_the_owner_before_anything_is_fetched(listening):
    _, _, fetches = listening
    with patch.object(translate, "setting", lambda name: None), patch.object(oneshot_ear, "ask", answered()[0]):
        measure.measure("budget")
    assert "Gemini 키가 없어" in o()["stopped"]["detail"] and not o().get("measure_fails") and not fetches


def test_a_plan_with_listen_and_no_output_fails_with_its_reason(listening):
    tree, _, _ = listening
    write(tree, "measure.py", SCRIPT)   # the plan still declares `listen`
    rebuilt(tree, "no output")
    measure.measure("budget")
    assert o()["measures"][-1]["status"] == "failed" and "귀가 들을 출력이 없다" in o()["measures"][-1]["error"]


def test_a_defect_reported_while_the_ear_listens_reaches_the_repair(listening):
    from main import oneshot_tell
    halt, handed = measure.Halted(), []

    def told(key, parts, schema=None):   # the owner's defect lands while Gemini is answering
        halt.told = True
        halt.flag()
        return answered()[0](key, parts)

    with patch.dict(measure.HALTS, {"budget": halt}), patch.object(oneshot_ear, "ask", told), \
            patch.object(oneshot_tell, "handoff", lambda store: handed.append(store.key) or True):
        measure.measure("budget")
    assert handed and not o().get("stopped")


def test_a_plan_with_clips_must_say_what_the_ear_hears(listening):
    tree, _, _ = listening
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    del plan["listen"]
    with pytest.raises(ValueError, match="listen"):   # the build turn's to fix, never the design's
        measure.checked(plan, spec(), tree)
    assert measure.checked({**plan, "clips": False}, spec(), tree).get("listen") is None
    assert measure.checked({**plan, "listen": {"silent": "그림만 만든다"}}, spec(), tree)["listen"] == {
        "silent": "그림만 만든다"}
    for bad in ({"what": " ", "output": "listen/a.mp3"}, {**PLAN, "output": "../a.mp3"},
                {**PLAN, "output": "listen/a.txt"}, {**PLAN, "source": {"input": "M2"}},   # a secret holds no address
                {**PLAN, "source": {"input": "M1", "start": -1}}, {"silent": ""}):
        with pytest.raises(ValueError, match="listen"):
            measure.checked({**plan, "listen": bad}, spec(), tree)
    assert measure.checked({**plan, "listen": PLAN}, spec(), tree)["listen"] == {
        **PLAN, "source": {"input": "M1", "start": 63.0}}


def windows_in(folder, n):
    (folder / "listen").mkdir()
    (folder / "listen" / "a.mp3").write_bytes(b"ID3")
    pairs = {"windows": [{"start": 30 * i, "duration": 30, "original": "a.mp3", "output": "a.mp3"} for i in range(n)]}
    (folder / "listen" / "pairs.json").write_text(json.dumps(pairs), encoding="utf-8")
    (folder / "listen" / "heard.json").write_text(json.dumps({"output": "a.mp3", "speakers": [], "text": ""}),
                                                  encoding="utf-8")
    return folder / "listen"


def test_audio_masks_findings_before_storage_and_repair(tmp_path, monkeypatch):
    episode = tmp_path / "measure" / "first"
    episode.mkdir(parents=True)
    folder = windows_in(episode, 1)
    secret = "fake-private-value"
    monkeypatch.setattr(translate, "setting", lambda *args: "unit-key")
    monkeypatch.setattr(oneshot_ear, "prepared", lambda *args, pcm: True)
    monkeypatch.setattr(oneshot_ear, "ask", answered({**LOST, "output": secret, "heard": "x" * 295 + secret})[0])
    ear = oneshot_ear.hear(folder, {}, {"listen": PLAN}, {}, tmp_path, threading.Event(), {secret: "[K]"})
    assert ear["majors"] == 1 and ear["major"][0]["heard"].endswith("[K]")
    monkeypatch.setattr(oneshot_spec, "store", lambda repo: Mock(folder=tmp_path))
    monkeypatch.setattr(measure.oneshot_build, "build_text", lambda spec: "")
    last = {"status": "failed", "head": "abc", "error": "audio", "episodes": [
        {"id": "first", "folder": episode.name, "ear": ear}]}
    repair = measure.fixing({"repo": "example", "oneshot": {"built_head": "abc", "measures": [last]}})
    for text in (json.dumps(ear), (folder / "ear.json").read_text(encoding="utf-8"), repair):
        assert "[K]" in text and secret not in text


@pytest.mark.parametrize("probability", [0.49, 0.5])
def test_decision_ear_only_charges_confirmation_when_flagged(tmp_path, probability):
    folder = windows_in(tmp_path, 1)
    model = "gemini-decision-2"
    ask, calls = answered(LOST)
    store = Mock()
    store.get.return_value = {"models": {"evaluator": {"model": "gemini:" + model}}}
    with patch.object(translate, "setting", return_value="test"), patch.object(oneshot_ear, "prepared", return_value=True), \
            patch.object(oneshot_ear.oneshot_decision, "classify", return_value=({"clean_0": probability}, 1000)) as screen, \
            patch.object(oneshot_ear, "ask", ask):
        result = oneshot_ear.hear(folder, {}, {"listen": {"what": "dub"}}, {}, tmp_path, threading.Event(), {}, store=store)
    assert "clean_5" in screen.call_args.args[3]
    assert [part.get("text") for part in screen.call_args.args[2]] == ["ORIGINAL:", None, "OUTPUT:", None]
    assert result["model"] == model and result["screen_usd"] == .0001
    assert result["majors"] == result["confirmed_windows"] == len(calls) == int(probability >= .5)
    assert result["usd"] == (.0061 if calls else .0001)
    assert bool(result["scores"]) == bool(calls)


@pytest.mark.parametrize("failure", [http.client.IncompleteRead(b"private"), http.client.BadStatusLine("private")])
def test_decision_ear_wraps_broken_http_responses(tmp_path, failure):
    with patch.object(oneshot_ear.oneshot_decision, "classify", side_effect=failure), pytest.raises(oneshot_ear.Deaf) as exc:
        oneshot_ear.window("test", tmp_path, {"start": 0, "duration": 1}, "prompt", screen={"criteria": {}})
    assert "private" not in str(exc.value)


def test_decision_ear_stops_before_paid_confirmation(tmp_path):
    folder = windows_in(tmp_path, 1)
    halt = threading.Event()

    def stop(*args):
        halt.set()
        return {"clean_0": 1}, 100

    with patch.object(oneshot_ear.oneshot_decision, "classify", stop), patch.object(oneshot_ear, "ask") as ask:
        assert oneshot_ear.heard(folder, {}, {"listen": {"what": "dub"}}, "test", halt,
                                 model="gemini-decision-2") is None
    ask.assert_not_called()
    assert halt.is_set() and not (folder / "ear.json").exists()


def test_an_answer_that_is_not_a_verdict_is_deaf_never_a_pass(tmp_path):
    folder, plan = windows_in(tmp_path, 1), {"listen": {"what": "더빙"}}
    for text in ("{}", "[]", '{"findings": "cannot assess"}', '{"findings": 1}', '{"findings": ["x"]}'):
        reply = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        with patch.object(oneshot_ear, "ask", lambda key, parts, schema=None: reply), pytest.raises(oneshot_ear.Deaf, match="판정"):
            oneshot_ear.heard(folder, {}, plan, "k", threading.Event())
    with patch.object(oneshot_ear, "ask", answered()[0]):   # an empty list is a verdict: nothing wrong was heard
        assert oneshot_ear.heard(folder, {}, plan, "k", threading.Event())["majors"] == 0


def test_no_window_is_asked_after_one_fails(tmp_path):
    asked = []

    def refused(key, parts, schema=None):
        asked.append(1)
        raise oneshot_ear.Deaf("Gemini 가 귀의 요청을 거절했다 (HTTP 400)")

    with patch.object(oneshot_ear, "ask", refused), pytest.raises(oneshot_ear.Deaf, match="400"):
        oneshot_ear.heard(windows_in(tmp_path, 40), {}, {"listen": {"what": "더빙"}}, "k", threading.Event())
    assert len(asked) <= oneshot_ear.AT_ONCE


def test_what_the_script_left_is_read_strictly(tmp_path):
    listen = {"output": "listen/dub.mp3"}
    assert "귀가 들을 출력이 없다" in listen_of(tmp_path, listen, {})["error"]
    (tmp_path / "listen").mkdir()
    (tmp_path / "listen" / "dub.mp3").write_bytes(b"ID3")
    (tmp_path / "listen" / "speakers.json").write_text(json.dumps({"speakers": [{"gender": "여성"}]}), encoding="utf-8")
    assert "speakers" in listen_of(tmp_path, listen, {})["error"]   # a speaker with no name
    (tmp_path / "listen" / "speakers.json").unlink()
    (tmp_path / "listen" / "text.txt").write_text("읽을 글 sk-1", encoding="utf-8")
    assert listen_of(tmp_path, listen, {"sk-1": "[K]"}) == {"output": "dub.mp3", "speakers": [], "text": "읽을 글 [K]"}
    (tmp_path / "listen" / "text.txt").write_bytes(b"x" * (2 * 1024 * 1024))   # sized before it is read
    assert "text.txt" in listen_of(tmp_path, listen, {})["error"]
    (tmp_path / "listen" / "text.txt").unlink()
    (tmp_path / "listen" / "sk-1.mp3").write_bytes(b"ID3")   # a secret in the name is never kept
    error = listen_of(tmp_path, {"output": "listen/sk-1.mp3"}, {"sk-1": "[K]"})["error"]
    assert "귀가 들을 출력이 없다" in error and "sk-1" not in error


@pytest.mark.skipif(sys.platform != "win32", reason="a junction is Windows'")
def test_a_linked_listen_folder_is_never_read_through(tmp_path):
    outside, raw = tmp_path / "outside", tmp_path / "raw"
    outside.mkdir()
    raw.mkdir()
    (outside / "dub.mp3").write_bytes(b"ID3theirs")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(raw / "listen"), str(outside)], check=True, capture_output=True)
    assert "error" in listen_of(raw, {"output": "listen/dub.mp3"}, {})


def test_only_a_finished_download_is_kept_as_the_original(tmp_path):
    calls = []

    def ran(command, halt, seconds, what):   # yt-dlp's stand-in: stopped once mid-merge, then done
        part = Path(command[command.index("-o") + 1]).parent
        part.mkdir(exist_ok=True)
        calls.append(1)
        (part / ("original.webm.part-Frag1" if len(calls) == 1 else "original.webm")).write_bytes(b"x")
        return True

    with patch.object(oneshot_ear, "ran", ran):
        with pytest.raises(oneshot_ear.Deaf, match="받지 못했다"):
            oneshot_ear.fetched("https://example.test/v", tmp_path, threading.Event())
        got = oneshot_ear.fetched("https://example.test/v", tmp_path, threading.Event())
        assert got.parent == tmp_path and got.suffix == ".webm"
        assert oneshot_ear.fetched("https://example.test/v", tmp_path, threading.Event()) == got and len(calls) == 2
    assert [p.name for p in tmp_path.iterdir()] == [got.name]   # no piece left beside it


def test_a_childs_error_keeps_its_whole_text_for_the_mask(tmp_path):
    secret = "sk-" + "9" * 20
    failing = [sys.executable, "-c", f"import sys; sys.stderr.write({secret!r} + 'x' * 400); sys.exit(3)"]
    with pytest.raises(oneshot_ear.Deaf, match=secret):   # masked by `hear` before any cut
        oneshot_ear.ran(failing, threading.Event(), 60, "자식이 실패했다")
    with patch.object(oneshot_ear, "prepared", lambda *a, **kwargs: oneshot_ear.ran(failing, threading.Event(), 60, "w")), \
            patch.object(translate, "setting", lambda name: "k"), pytest.raises(oneshot_ear.Deaf) as caught:
        oneshot_ear.hear(tmp_path, {}, {}, {}, tmp_path, threading.Event(), {secret: "[KEY]"})
    assert secret not in str(caught.value) and "[KEY]" in str(caught.value)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg is not on this machine")
def test_ffmpeg_cuts_the_original_over_the_outputs_span_only(tmp_path):
    source = tmp_path / "s.wav"
    with wave.open(str(source), "wb") as w:   # 70 s of silence
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * 8000 * 70)
    assert oneshot_ear.cut(source, tmp_path / "w" / "o", 5, threading.Event())   # from 5 s: 65 s left
    assert [p.name for p in sorted((tmp_path / "w").iterdir())] == ["o-000.mp3", "o-001.mp3", "o-002.mp3"]
    assert oneshot_ear.cut(source, tmp_path / "v" / "o", 5, threading.Event(), 35.0)   # an output of 35 s
    last = sorted((tmp_path / "v").iterdir())
    assert len(last) == 2 and abs(oneshot_ear.seconds(last[1], threading.Event()) - 5) < 0.5   # ends with the output
    stopped = threading.Event()
    stopped.set()   # the owner's stop ends the length's read as it ends a cut, and it is no failure
    assert oneshot_ear.seconds(source, stopped) is None and not oneshot_ear.cut(source, tmp_path / "u" / "o", 0, stopped)


@pytest.mark.parametrize("window,limit", [({"start": 0}, 30), ({"start": 30, "duration": 2.25}, 2.25)])
def test_gemini_audio_clamps_encoder_padding_without_retry(tmp_path, window, limit):
    reply = answered({**LOST, "start": limit + 0.03, "end": limit + 0.05})[0]("key", [])
    with patch.object(oneshot_ear, "ask", return_value=reply) as ask:
        result = oneshot_ear.window("key", tmp_path, window, "prompt")
    finding, = result["findings"]
    assert ask.call_count == 1 and finding["start"] == finding["end"] == window["start"] + limit


def test_gemini_audio_retries_invalid_time_and_names_the_field(tmp_path):
    bad = answered({**LOST, "end": 31})[0]("key", [])
    with patch.object(oneshot_ear, "ask", return_value=bad) as ask, pytest.raises(
            oneshot_ear.Deaf, match=r"findings\[0\].*end.*30"):
        oneshot_ear.window("key", tmp_path, {"start": 0}, "prompt")
    assert ask.call_count == 2 and ask.call_args.kwargs["schema"] == oneshot_ear.SCHEMA
    assert "findings[0]" in ask.call_args.args[1][-1]["text"]
    with patch.object(oneshot_ear, "ask", side_effect=[bad, answered()[0]("key", [])]):
        result = oneshot_ear.window("key", tmp_path, {"start": 0}, "prompt")
    assert result["findings"] == [] and result["usd"] == pytest.approx(0.012)
