"""oneshot step 23: the ear hears the product's output beside the real original, and what it hears leads the repair.

See `docs/plans/oneshot/23-the-agent-listens.md`. The measuring script is the stand-in of `test_oneshot_measure`,
leaving the product's whole output; wiki-agent fetches the original and cuts the windows itself. Gemini is not
reached (`oneshot_ear.ask` is replaced), nor the network (`oneshot_ear.fetched` is), and ffmpeg is stood in for
except where a test needs the real one.
"""

import json
import shutil
import threading
import wave
from unittest.mock import patch

import pytest

import translate
from main import oneshot_ear, oneshot_spec
from main import oneshot_measure as measure
from main.oneshot_kept import listen_of
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_build import built_world, check, git, o, report, spec, write  # noqa: F401
from test_oneshot_measure import SCRIPT, at_measure, given  # noqa: F401 — `at_measure` is a fixture
from test_oneshot_spec import world  # noqa: F401 — `world` is a fixture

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

    def ask(key, parts):
        asked.append((key, parts))
        text = json.dumps({"scores": {"completeness": 2}, "findings": list(findings)}, ensure_ascii=False)
        return {"candidates": [{"content": {"parts": [{"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 100, "thoughtsTokenCount": 300}}
    return ask, asked


def windows(n_output, n_original):
    """ffmpeg's stand-in: the output cuts into `n_output` windows, the original into `n_original`."""

    def cut(source, prefix, start, halt):
        prefix.parent.mkdir(exist_ok=True)
        for i in range(n_output if prefix.name == "d" else n_original):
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
            patch.object(oneshot_ear, "fetched", fetched), patch.object(oneshot_ear, "cut", windows(2, 5)):
        yield tree, sent, fetches


def test_a_major_quoted_finding_fails_the_servers_measurement_and_leads_the_repair(listening):
    _, sent, fetches = listening
    ask, asked = answered(LOST, {**LOST, "start": 20, "end": 22, "kind": "scope", "heard": "영어 구간"})
    with patch.object(oneshot_ear, "ask", ask):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "failed" and run["metrics"][0]["ok"]   # every metric passed; the ear did not
    assert run["ear"]["majors"] == 2 and [f["start"] for f in run["ear"]["major"]] == [65.0, 95.0]   # original's time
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
    # the original runs past the output: only the windows the output covers are heard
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

    def told(key, parts):   # the owner's defect lands while Gemini is answering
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
    pairs = {"windows": [{"start": 30 * i, "original": "a.mp3", "output": "a.mp3"} for i in range(n)]}
    (folder / "listen" / "pairs.json").write_text(json.dumps(pairs), encoding="utf-8")
    (folder / "listen" / "heard.json").write_text(json.dumps({"output": "a.mp3", "speakers": [], "text": ""}),
                                                  encoding="utf-8")
    return folder / "listen"


def test_an_answer_that_is_not_a_verdict_is_deaf_never_a_pass(tmp_path):
    folder, plan = windows_in(tmp_path, 1), {"listen": {"what": "더빙"}}
    for text in ("{}", "[]", '{"findings": "cannot assess"}', '{"findings": 1}', '{"findings": ["x"]}'):
        reply = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        with patch.object(oneshot_ear, "ask", lambda key, parts: reply), pytest.raises(oneshot_ear.Deaf, match="판정"):
            oneshot_ear.heard(folder, {}, plan, "k", threading.Event())
    with patch.object(oneshot_ear, "ask", answered()[0]):   # an empty list is a verdict: nothing wrong was heard
        assert oneshot_ear.heard(folder, {}, plan, "k", threading.Event())["majors"] == 0


def test_no_window_is_asked_after_one_fails(tmp_path):
    asked = []

    def refused(key, parts):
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


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not on this machine")
def test_ffmpeg_cuts_from_the_start_into_thirty_second_windows(tmp_path):
    source = tmp_path / "s.wav"
    with wave.open(str(source), "wb") as w:   # 70 s of silence
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * 8000 * 70)
    assert oneshot_ear.cut(source, tmp_path / "w" / "o", 5, threading.Event())   # from 5 s: 65 s left
    assert [p.name for p in sorted((tmp_path / "w").iterdir())] == ["o-000.mp3", "o-001.mp3", "o-002.mp3"]
