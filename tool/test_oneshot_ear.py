"""oneshot step 23: the ear hears the output beside the real original, and what it hears leads the repair.

See `docs/plans/oneshot/23-the-agent-listens.md`. The measuring script is the stand-in of `test_oneshot_measure`,
writing the ear's windows too; Gemini is not reached (`oneshot_ear.ask` is replaced).
"""

import json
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
cache = pathlib.Path(os.environ["ONESHOT_LISTEN_CACHE"])   # the original, fetched once and kept
if not (cache / "orig.mp3").exists():
    (cache / "orig.mp3").write_bytes(b"ID3orig")
(out / "listen").mkdir()
(out / "listen" / "o-0063.mp3").write_bytes((cache / "orig.mp3").read_bytes())
(out / "listen" / "d-0063.mp3").write_bytes(b"ID3dub")
(out / "listen" / "pairs.json").write_text(json.dumps({
    "windows": [{"start": 63, "original": "listen/o-0063.mp3", "output": "listen/d-0063.mp3"}],
    "speakers": [{"name": "Gigi", "gender": "여성", "at": 75}]}), encoding="utf-8")
'''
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


@pytest.fixture
def listening(at_measure):  # noqa: F811 — the imported fixture, by its name
    tree, sent = at_measure
    write(tree, "measure.py", LISTEN)
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["listen"] = {"what": "원본 영상 옆에 둔 한국어 더빙"}
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "listen")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "만들었다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    given()
    with patch.object(translate, "setting", lambda name: "gemini-key" if name == "GEMINI_API_KEY" else None):
        yield tree, sent


def test_a_major_quoted_finding_fails_the_servers_measurement_and_leads_the_repair(listening):
    _, sent = listening
    ask, asked = answered(LOST, {**LOST, "start": 20, "end": 22, "kind": "scope", "heard": "영어 구간"})
    with patch.object(oneshot_ear, "ask", ask):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "failed" and run["metrics"][0]["ok"]   # every metric passed; the ear did not
    assert run["ear"]["majors"] == 1 and run["ear"]["major"][0]["start"] == 65.0   # on the input's timeline
    text = sent[-1][2]
    assert sent[-1][1] == "build" and "귀가 큰 문제 1개를 들었다 — 1:05 Gigi" in text
    assert text.index("«ドアを開けて» / output «무음»") < text.index("The metrics")   # what was heard comes first
    prompt = asked[0][1][0]["text"]
    assert asked[0][0] == "gemini-key" and '"Gigi"' in prompt and "Pitch never tells a speaker's gender" in prompt
    assert [p["inline_data"]["mime_type"] for p in asked[0][1] if "inline_data" in p] == ["audio/mpeg"] * 2
    kept = oneshot_spec.store("budget").folder / "measure" / run["folder"] / "listen"
    assert sorted(p.name for p in kept.iterdir()) == ["d-0063.mp3", "ear.json", "o-0063.mp3", "pairs.json"]
    assert (oneshot_spec.store("budget").folder / "listen-cache" / "orig.mp3").exists()   # kept for the next run


def test_a_finding_without_both_quotes_or_out_of_scope_never_fails_a_measurement(listening):
    vague = {**LOST, "original": "", "heard": "대사가 일부 빠졌다"}
    with patch.object(oneshot_ear, "ask", answered(vague, {**LOST, "kind": "scope"})[0]):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "passed" and run["ear"]["majors"] == 0 and run["ear"]["minor"] == 2


def test_no_key_stops_for_the_owner_and_is_never_counted_against_the_build(listening):
    with patch.object(translate, "setting", lambda name: None), patch.object(oneshot_ear, "ask", answered()[0]):
        measure.measure("budget")
    assert "Gemini 키가 없어" in o()["stopped"]["detail"] and not o().get("measure_fails")


def test_a_plan_with_listen_and_no_windows_fails_with_its_reason(listening):
    tree, _ = listening
    write(tree, "measure.py", SCRIPT)   # the plan still declares `listen`
    git(tree, "commit", "-am", "no windows")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "고쳤다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    measure.measure("budget")
    assert o()["measures"][-1]["status"] == "failed" and "귀가 들을 짝이 없다" in o()["measures"][-1]["error"]


def test_the_plan_and_the_windows_are_read_strictly(tmp_path, listening):
    tree, _ = listening
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="listen"):
        measure.checked({**plan, "listen": {"what": " "}}, spec(), tree)
    (tmp_path / "listen").mkdir()
    (tmp_path / "listen" / "a.mp3").write_bytes(b"x")
    for windows in ([{"start": 0, "original": "listen/a.mp3", "output": "../a.mp3"}],   # outside `listen/`
                    [{"start": 0, "original": "listen/a.mp3", "output": "listen/a.txt"}],   # not a sound file
                    [{"start": -1, "original": "listen/a.mp3", "output": "listen/a.mp3"}], []):
        (tmp_path / "listen" / "pairs.json").write_text(json.dumps({"windows": windows}), encoding="utf-8")
        assert "error" in listen_of(tmp_path, {})
    good = [{"start": 3, "original": "listen/a.mp3", "output": "listen/a.mp3"}]
    (tmp_path / "listen" / "pairs.json").write_text(json.dumps({"windows": good}), encoding="utf-8")
    assert listen_of(tmp_path, {}) == {"windows": [{"start": 3.0, "original": "a.mp3", "output": "a.mp3"}],
                                       "speakers": []}
