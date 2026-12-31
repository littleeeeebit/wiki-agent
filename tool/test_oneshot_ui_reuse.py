"""Oneshot webapp frontend reuse of the `[화면 개선]` (`ui_improve`) pipeline."""

from __future__ import annotations

import subprocess
import threading
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import (
    oneshot,
    oneshot_build,
    oneshot_critique,
    oneshot_front as front,
    oneshot_front_build as front_build,
    oneshot_spec,
    oneshot_ui,
    oneshot_ui_text,
    specs,
    ui_candidates,
    ui_improve,
    ui_mockup_audit,
    ui_steps,
)
from oneshot_fixtures import o
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_front import FEATURES, FREQUENCY, OPS, head
from test_oneshot_spec import world  # noqa: F401

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)


def _concepts_reply(screens_list=None):
    return {
        "screens": screens_list or [
            {"name": "지출 기록", "path": "/", "purpose": "오늘 지출을 적고 달별 목록을 본다",
             "primary": True, "features": ["add-spending", "month-list"]},
        ],
        "hold": "",
        "label": "원샷 가계부 백지 설계 2안",
        "concepts": [
            {
                "name": "장부 워크벤치",
                "label": "한 줄 입력과 월별 장부를 나란히 둔다",
                "line": "입력 띠를 상단에 두고 장부를 아래에 배치한다",
                "pc": "상단 빠른 입력 + 하단 장부 표",
                "phone": "하단 고정 입력 바 + 카드 목록",
                "interaction_archetype": "rapid-entry ledger",
                "analogy_domain": "cash register tape",
                "structural_transfer": "running receipt rail with instant total",
                "references": [],
            },
            {
                "name": "달력 타임라인",
                "label": "날짜 흐름 위에서 지출을 기록한다",
                "line": "일자별 리듬에 따라 소비 흐름을 읽는다",
                "pc": "좌측 달력 레일 + 우측 입력·목록",
                "phone": "상단 주간 띠 + 세로 피드",
                "interaction_archetype": "chronological stream",
                "analogy_domain": "flight logbook",
                "structural_transfer": "date-indexed strip with summary header",
                "references": [],
            },
        ],
    }


def _seed_board(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "ui-runs")
    oneshot_spec.saved("budget", oneshot={
        "stage": "board",
        "built_head": head(world),
        "tests_head": head(world),
        "gate": "pytest",
        "contract": ["tests/test_api.py"],
        "inventory": OPS,
        "features": FEATURES,
        "first_screen": "오늘 쓴 돈 적기",
    })


def test_oneshot_concept_shape_enforces_feature_board_and_api_routes():
    meta = {"features": FEATURES, "frequency": {**FREQUENCY, "export": "never"}, "api_ops": OPS}
    parsed = oneshot_ui_text.validate_screens(_concepts_reply(), meta)
    assert [s["path"] for s in parsed] == ["/"]
    screens, marks, reasons = oneshot_ui_text.build_screens_and_marks(parsed, meta)
    assert len(screens) == 1 and screens[0]["shots"] == {}
    actions = screens[0]["composition"]["actions"]
    assert [a["keys"] for a in actions] == [["feature:add-spending"], ["feature:month-list"]]
    assert marks == {"1": "keep", "2": "hide"}
    assert "2" in reasons

    # `never` feature placed on a screen is refused.
    bad_never = _concepts_reply([
        {"name": "홈", "path": "/", "purpose": "홈", "primary": True,
         "features": ["add-spending", "month-list", "export"]},
    ])
    with pytest.raises(ValueError, match="never"):
        oneshot_ui_text.validate_screens(bad_never, meta)

    # `every` feature missing from primary `/` is refused.
    bad_every = _concepts_reply([
        {"name": "홈", "path": "/", "purpose": "홈", "primary": True, "features": ["month-list"]},
        {"name": "입력", "path": "/add", "purpose": "입력", "primary": False, "features": ["add-spending"]},
    ])
    with pytest.raises(ValueError, match="every"):
        oneshot_ui_text.validate_screens(bad_every, meta)

    # Route colliding with an API path is refused.
    bad_route = _concepts_reply([
        {"name": "홈", "path": "/", "purpose": "홈", "primary": True, "features": ["add-spending"]},
        {"name": "목록", "path": "/spendings", "purpose": "목록", "primary": False, "features": ["month-list"]},
    ])
    with pytest.raises(ValueError, match="API 경로"):
        oneshot_ui_text.validate_screens(bad_route, meta)


@pytest.mark.parametrize("direct", [False, True])
def test_identified_runs_greenfield_without_reading_throwaway_shell(world, tmp_path, monkeypatch, direct):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    launched = []
    with patch.object(ui_improve, "launch", lambda repo, run: launched.append((repo, run))):
        front.submit_board("budget", front.Board(frequency={**FREQUENCY, "export": "never"},
                                                first_screen="오늘 쓴 돈", direct=direct))
    repo_path, run = launched[0]
    assert ui_improve.ui_roles.resolve(run, "fast") == ("main", run["role"])

    seen_calls = []

    def fake_asked(w, r, phase, prompt, block, shape, images=(), **kwargs):
        seen_calls.append({"phase": phase, "prompt": prompt, "images": images, "kwargs": kwargs})
        return shape(_concepts_reply())

    class FakeWorker:
        def __init__(self, repo, rid):
            self.repo, self.rid = repo, rid
            self.halt = threading.Event()
            self.phase = "identity"

        def note(self, **fields):
            return ui_improve.update(self.repo.name, self.rid, **fields)

    with patch.object(ui_improve, "asked", fake_asked), \
         patch.object(ui_candidates, "referenced", lambda w, concepts, folder: concepts), \
         patch.object(ui_improve, "removed", lambda repo, rid: None):
        after = ui_candidates.identified(FakeWorker(repo_path, run["id"]), run)

    assert len(seen_calls) == 1
    assert seen_calls[0]["images"] == ()
    assert seen_calls[0]["kwargs"]["tools"] == ("" if direct else "WebSearch,WebFetch")
    assert "throwaway backend-measurement shells" in seen_calls[0]["prompt"]
    if direct:
        assert after["phase"] == "build" and after["candidates"]["progressive"]
        assert len(after["candidates"]["items"]) == 2
        assert not any(i["concept"]["references"] for i in after["candidates"]["items"])
    else:
        assert after["phase"] == "presets" and after["state"] == "waiting"
    assert after["candidates"]["depth"] == "fresh"
    assert after["candidates"]["screens"] == ["지출 기록"]
    assert after["candidates"]["marks"] == {"1": "keep", "2": "hide"}


def test_reopen_board_and_adopt_commits_design_and_instructs_shell_removal(world, tmp_path, monkeypatch):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    launched = []
    with patch.object(ui_improve, "launch", lambda repo, run: launched.append((repo, run))):
        front.submit_board("budget", front.Board(frequency={**FREQUENCY, "export": "never"}, first_screen="오늘 쓴 돈"))
    path, design = launched[0]
    ref = oneshot_ui.DesignRun(rid=design["id"])
    ui_improve.update(path.name, ref.rid, phase="presets", state="waiting")
    with patch.object(ui_steps, "current_repo", return_value=path), pytest.raises(HTTPException):
        ui_steps.back(ref.rid, ui_steps.Back(to="depth"))
    # Correct the board before starting any candidate.
    reopened = oneshot_ui.reopen_board_ui("budget", ref)
    assert reopened["stage"] == "board" and o().get("ui_run") is None
    with patch.object(ui_improve, "current_repo", return_value=path), pytest.raises(HTTPException):
        ui_improve.resume(ref.rid)

    # Submit again, simulate a finished candidate mockup, and adopt it into oneshot `build-front`.
    launched.clear()
    with patch.object(ui_improve, "launch", lambda repo, run: launched.append((repo, run))):
        front.submit_board("budget", front.Board(frequency={**FREQUENCY, "export": "never"}, first_screen="오늘 쓴 돈"))
    repo_path, run = launched[0]
    rid = run["id"]
    ui_improve.update(repo_path.name, rid, state="waiting", phase="presets")
    with pytest.raises(HTTPException):
        oneshot_ui.reopen_board_ui("budget", ref)
    with pytest.raises(HTTPException):
        front.decide("budget", front.R2(reopen=True))
    assert o()["stage"] == "r2" and o()["ui_run"] == rid
    folder = ui_improve.folder_of(repo_path.name, rid) / "candidates" / "1" / "0"
    (folder / "screens").mkdir(parents=True, exist_ok=True)
    html_file = folder / "screens" / "1.html"
    html_file.write_text(
        "<!doctype html><html><head><style id='ui-design-tokens'>:root{--bg:#fff}</style>"
        "<style id='ui-shell-styles'>main{padding:16px}</style></head>"
        "<body><main data-ui-shell='main'><button data-feature='add-spending'>적기</button>"
        "<button data-feature='month-list'>목록</button></main></body></html>",
        encoding="utf-8",
    )
    shot_1920, shot_375 = folder / "1920.png", folder / "375.png"
    shot_1920.write_bytes(PNG)
    shot_375.write_bytes(PNG)
    screens, marks, _ = oneshot_ui_text.build_screens_and_marks(
        oneshot_ui_text.validate_screens(_concepts_reply(), run["oneshot"]), run["oneshot"]
    )
    ui_improve.update(repo_path.name, rid, state="done", phase="done", screens=screens, candidates={
        **run["candidates"],
        "screens": [s["name"] for s in screens],
        "purposes": [{"screen": screens[0]["name"], "purpose": "오늘 지출을 적고 달별 목록을 본다"}],
        "marks": marks,
        "items": [{
            "id": 1, "preset": "concept", "state": "done", "repairs": 0,
            "concept": _concepts_reply()["concepts"][0],
            "summary": "백지에서 새로 설계한 장부 워크벤치",
            "mockups": {screens[0]["name"]: str(html_file)},
            "shots": {"1920": str(shot_1920), "375": str(shot_375)},
            "views": {screens[0]["name"]: {
                "mockup": str(html_file),
                "shots": {"1920": str(shot_1920), "375": str(shot_375)},
                "findings": [],
            }},
        }],
    })

    with patch.object(ui_improve, "current_repo", return_value=repo_path):
        assert ui_improve.runs()["runs"] == []
    for request in (ref, oneshot_ui.DesignRun(rid=rid)):
        with pytest.raises(HTTPException) as refused:
            oneshot_ui.reopen_board_ui("budget", request)
        assert refused.value.status_code == 409
    with pytest.raises(HTTPException):
        oneshot_ui.adopt_ui("budget", oneshot_ui.AdoptUi(rid=ref.rid, cid=1))
    assert o()["stage"] == "r2" and o()["ui_run"] == rid
    assert oneshot_ui.live_run("budget", oneshot_spec.spec_of("budget"))["candidates"]["items"][0]["state"] == "done"
    begun = []
    with patch.object(oneshot_ui.oneshot_front_build, "begin", begun.append):
        after = oneshot_ui.adopt_ui("budget", oneshot_ui.AdoptUi(rid=rid, cid=1))

    assert begun == ["budget"]
    assert after["stage"] == "build-front"
    assert (world / "docs/design/frontend.md").is_file()
    assert (world / "docs/design/design-system.json").is_file()
    assert (world / "docs/design/mock/S1.html").is_file()
    assert (world / "docs/design/shots/S1-1920.png").is_file()
    assert (world / "docs/design/shots/S1-375.png").is_file()
    assert subprocess.run(["git", "status", "--porcelain"], cwd=world, capture_output=True, text=True).stdout == ""

    spec = specs.load("budget", oneshot.BRANCH)
    prompt = front_build.front_text(spec)
    assert oneshot_ui_text.SCREEN_SCOPE in prompt and oneshot_ui_text.MOCK_SCOPE in prompt
    retry = oneshot_build.scoped_turn("build-front", spec["oneshot"], "retry")
    assert retry == oneshot_ui_text.SCREEN_SCOPE + oneshot_ui_text.MOCK_SCOPE + oneshot.BUILD_METHOD + "\n\nretry"
    assert oneshot_build.scoped_turn("build-front", spec["oneshot"], prompt) == prompt
    assert oneshot_build.scoped_turn("build", spec["oneshot"], "retry") == oneshot.BUILD_METHOD + "\n\nretry"
    assert "mock/S1.html" in spec["done"][0] and "Keep ONLY the backend" not in prompt
    assert "Strip the throwaway backend-measurement shell FIRST" in prompt
    assert "DELETE" in prompt
    assert "docs/design/mock/S1.html" in prompt
    assert "docs/design/design-system.json" in prompt
    assert "`export`" in prompt

    critique = oneshot_critique.critique_text(spec, {"findings": []}, [shot_1920])
    assert oneshot_ui_text.MOCK_SCOPE in critique
    pictures, missing = oneshot_critique.pictures(spec, 1)
    assert "1-1920.png" in [p.name for p in pictures] and "S1-desktop-full.png" in missing
    assert "장부 워크벤치" in critique and "C1" in critique
    assert "docs/design/design-system.json" in critique
    assert "오늘 지출을 적고 달별 목록을 본다" in critique and "S1.states" in critique


def test_action_audit_checks_data_feature_with_empty_baseline():
    screen = {
        "name": "홈",
        "composition": {"actions": [
            {"id": 1, "do": "지출 적기", "keys": ["feature:add-spending"]},
            {"id": 2, "do": "달별 목록", "keys": ["feature:month-list"]},
        ]},
    }
    marks = {"1": "keep", "2": "hide"}
    res_missing = {"floor": []}
    ui_mockup_audit.check_actions(res_missing, screen, 1920, marks, {"elements": [], "folded": []}, before={})
    assert len(res_missing["floor"]) == 1 and res_missing["floor"][0]["rule"] == "missing-keep-actions"

    res_ok = {"floor": []}
    record = {"elements": [(["feature:add-spending", "text:적기"], True), (["feature:month-list", "text:목록"], True)],
              "folded": []}
    ui_mockup_audit.check_actions(res_ok, screen, 1920, marks, record, before={})
    assert res_ok["floor"] == []


def test_greenfield_debug_screen_is_checked_before_adoption(tmp_path):
    debug = dict(id="dev-debug", name="디버그", why="개발자 점검")
    meta = dict(features=[*FEATURES, debug], dev_ui=True,
                frequency={**FREQUENCY, "export": "never", "dev-debug": "rarely"})
    prompt = oneshot_ui_text.concept_text(meta, concepts=2, limits="", labelled="")
    assert "dev-debug" in prompt and "settings or advanced" in prompt
    reply = _concepts_reply()
    first = reply["screens"][0]
    first["features"].append("dev-debug")
    with pytest.raises(ValueError, match="dev-debug"):
        oneshot_ui_text.validate_screens(reply, meta)
    run = dict(screens=[first], candidates={"screens": [first["name"]]})
    spec = dict(repo="demo", oneshot=meta)
    with pytest.raises(HTTPException) as exc:
        oneshot_ui.record_ui("demo", None, spec, tmp_path, tmp_path, run, {})
    assert exc.value.status_code == 409 and "dev-debug" in exc.value.detail
    meta["front"] = {"screens": oneshot_ui._front_screens([first], {})}
    with pytest.raises(oneshot_build.OwnerAction):
        front_build.built_front(tmp_path, None, spec, "")
    first["features"].pop()
    reply["screens"].append(dict(name="고급", purpose="고급 설정", path="/settings", primary=False, features=["dev-debug"]))
    assert oneshot_ui_text.validate_screens(reply, meta)[1]["features"] == ["dev-debug"]
