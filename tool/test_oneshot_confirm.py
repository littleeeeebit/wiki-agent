"""Tests for readable requirement-change confirmation cards and 3-part general design-refusal UX."""

# ruff: noqa: F811 -- pytest injects imported fixtures by name

import copy
import hashlib
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import requirement_fidelity as fidelity
from main import (
    oneshot,
    oneshot_confirm as confirm,
    oneshot_sheet as sheet,
    oneshot_slice,
    oneshot_spec,
    oneshot_tell,
    specs,
)
from oneshot_fixtures import o
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_spec import DESIGN, GLOSSARY, REQS, fenced, world  # noqa: F401

REAL_SCHEDULE_POLISH = confirm.schedule_polish


def _two_original_reqs() -> list[dict]:
    return [
        {
            "id": "R1",
            "text": "지출을 적으면 이번 달 합계에 더해진다",
            "source": {"kind": "original", "locator": "주인의 문장"},
            "status": "confirmed",
            "postconditions": ["합계가 늘어난다", "기록이 저장된다"],
        },
        {
            "id": "R2",
            "text": "지난 달 지출을 고르면 그 달 목록이 보인다",
            "source": {"kind": "original", "locator": "주인의 문장"},
            "status": "confirmed",
            "postconditions": ["그 달 목록이 보인다"],
            "depends_on": ["R1"],
        },
    ]


def _setup_run(reqs=None, **more) -> None:
    for claim in oneshot_tell._claimed.values():
        if claim["held"]:
            claim["held"]()
    oneshot_tell._claimed.clear()
    oneshot_spec.saved(
        "budget",
        requirements=reqs or _two_original_reqs(),
        oneshot={
            "glossary": GLOSSARY,
            "stage": "measure",
            "design": sheet.parsed(DESIGN),
            "design_head": "d" * 40,
            "tests_head": "t" * 40,
            "working": None,
            "stopped": None,
            "pending_answer": None,
            "req_confirm": None,
            "req_confirm_grant": None,
            **more,
        },
    )


def _changed_reqs_block(reqs: list[dict]) -> str:
    updated = copy.deepcopy(reqs)
    updated[0]["text"] = "지출을 적으면 메모와 함께 이번 달 합계에 더해진다"
    updated[1]["postconditions"] = ["선택한 기간 목록이 보인다"]
    spec_block = {"requirements": [{"id": r["id"], "text": r["text"], "status": r["status"],
                                    "postconditions": r["postconditions"]} for r in updated]}
    return fenced("oneshot-spec", spec_block) + fenced("oneshot-removed", [])


def _partial_restored_block(reqs: list[dict]) -> str:
    updated = copy.deepcopy(reqs)
    updated[0]["text"] = "지출을 적으면 메모와 함께 이번 달 합계에 더해진다"
    spec_block = {"requirements": [{"id": r["id"], "text": r["text"], "status": r["status"],
                                    "postconditions": r["postconditions"]} for r in updated]}
    return fenced("oneshot-spec", spec_block) + fenced("oneshot-removed", [])


def _both_restored_block(reqs: list[dict]) -> str:
    spec_block = {"requirements": [{"id": r["id"], "text": r["text"], "status": r["status"],
                                    "postconditions": r["postconditions"]} for r in reqs]}
    return fenced("oneshot-spec", spec_block) + fenced("oneshot-removed", [])


def _fake_ask(replies: list[str], seen: list[str]):
    def _ask(_store, _role, _system, prompt, *_args, **_kwargs):
        seen.append(prompt)
        reply = replies.pop(0)
        return reply, {"cost_usd": 0.01, "streamed": reply, "asked": {"model": "test-model", "effort": ""}}, False
    return _ask


def test_unauthorized_requirements_collects_all_flagged_items_and_risks():
    reqs = _two_original_reqs()
    proposed = copy.deepcopy(reqs)
    proposed[0]["text"] = "지출과 메모를 함께 저장한다"
    proposed[1]["postconditions"] = ["새 조건만 남는다"]
    spec = {"requirements": reqs, "oneshot": {"sentence": "가계부", "tell_pending": [{"text": "색상을 바꿔줘"}]}}

    with pytest.raises(fidelity.UnauthorizedRequirementsError) as exc_info:
        fidelity.requirements(spec, proposed, "rewrite")

    err = exc_info.value
    assert [item["id"] for item in err.items] == ["R1", "R2"]
    assert "R1, R2" in str(err)
    by_id = {item["id"]: item for item in err.items}
    assert by_id["R1"]["risk"] == "edit"
    assert by_id["R1"]["kinds"] == ["내용 수정"]
    assert by_id["R2"]["risk"] == "remove"
    assert "완료 조건 축소" in by_id["R2"]["kinds"]
    assert by_id["R2"]["lost_postconditions"] == ["그 달 목록이 보인다"]
    assert by_id["R2"]["added_postconditions"] == ["새 조건만 남는다"]


def test_retell_stops_with_confirm_requirements_and_blocks_generic_resume(world):
    reqs = _two_original_reqs()
    _setup_run(reqs, tell_pending=[{"text": "색상 테마를 밝게 바꿔줘", "stage": "measure", "ts": 1.0}])
    seen: list[str] = []
    replies = [_changed_reqs_block(reqs)]

    with (
        patch.object(oneshot, "ask", side_effect=_fake_ask(replies, seen)),
        patch.object(confirm, "schedule_polish"),
        patch.object(oneshot_spec, "design_committed", return_value="h" * 40),
    ):
        assert oneshot_tell.rewritten("budget") is None

    state = o()
    assert state["stopped"]["reason"] == "confirm_requirements"
    rc = state["req_confirm"]
    assert [item["id"] for item in rc["items"]] == ["R1", "R2"]
    assert rc["plain_status"] == "polishing"
    assert len(seen) == 1

    with pytest.raises(HTTPException) as refused:
        oneshot_spec.resume("budget")
    assert refused.value.status_code == 409


def test_confirm_all_replays_saved_answer_with_zero_model_calls(world):
    reqs = _two_original_reqs()
    _setup_run(reqs, tell_pending=[{"text": "색상 테마를 밝게 바꿔줘", "stage": "measure", "ts": 1.0}])
    seen: list[str] = []
    replies = [_changed_reqs_block(reqs)]

    with (
        patch.object(oneshot, "ask", side_effect=_fake_ask(replies, seen)),
        patch.object(confirm, "schedule_polish"),
        patch.object(oneshot_spec, "design_committed", return_value="h" * 40),
    ):
        assert oneshot_tell.rewritten("budget") is None
        asked_hash = o()["req_confirm"]["asked"]

        started = []
        with patch.object(oneshot_tell, "start", lambda st: started.append(st.key)):
            res = confirm.confirm_requirements(
                "budget", confirm.ConfirmRequirements(asked=asked_hash, approved_ids=["R1", "R2"]),
            )
        assert started == ["spec:budget"]
        assert res["req_confirm"] is None
        assert o()["stopped"] is None

        out = oneshot_tell.rewritten("budget")

    assert out is not None and out[0] == "tests"
    assert len(seen) == 1
    assert o()["req_confirm_grant"] is None
    assert o()["req_confirm"] is None
    saved_reqs = {r["id"]: r for r in specs.load("budget", oneshot.BRANCH)["requirements"]}
    assert "메모" in saved_reqs["R1"]["text"]
    assert saved_reqs["R2"]["postconditions"] == ["선택한 기간 목록이 보인다"]


def test_confirm_partial_builds_targeted_fix_and_restores_only_unchecked(world):
    reqs = _two_original_reqs()
    _setup_run(reqs, tell_pending=[{"text": "색상 테마를 밝게 바꿔줘", "stage": "measure", "ts": 1.0}])
    seen: list[str] = []
    replies = [_changed_reqs_block(reqs), _partial_restored_block(reqs)]

    with (
        patch.object(oneshot, "ask", side_effect=_fake_ask(replies, seen)),
        patch.object(confirm, "schedule_polish"),
        patch.object(oneshot_spec, "design_committed", return_value="h" * 40),
    ):
        assert oneshot_tell.rewritten("budget") is None
        asked_hash = o()["req_confirm"]["asked"]
        with patch.object(oneshot_tell, "start"):
            confirm.confirm_requirements(
                "budget", confirm.ConfirmRequirements(asked=asked_hash, approved_ids=["R1"]),
            )
        out = oneshot_tell.rewritten("budget")

    assert out is not None and out[0] == "tests"
    assert len(seen) == 2
    assert "R2" in seen[1] and "Restore ONLY" in seen[1] and "Keep the approved changes to R1" in seen[1]
    saved_reqs = {r["id"]: r for r in specs.load("budget", oneshot.BRANCH)["requirements"]}
    assert "메모" in saved_reqs["R1"]["text"]
    assert saved_reqs["R2"]["postconditions"] == ["그 달 목록이 보인다"]


def test_confirm_none_restores_all_unchecked_items(world):
    reqs = _two_original_reqs()
    _setup_run(reqs, tell_pending=[{"text": "색상 테마를 밝게 바꿔줘", "stage": "measure", "ts": 1.0}])
    seen: list[str] = []
    replies = [_changed_reqs_block(reqs), _both_restored_block(reqs)]

    with (
        patch.object(oneshot, "ask", side_effect=_fake_ask(replies, seen)),
        patch.object(confirm, "schedule_polish"),
        patch.object(oneshot_spec, "design_committed", return_value="h" * 40),
    ):
        assert oneshot_tell.rewritten("budget") is None
        asked_hash = o()["req_confirm"]["asked"]
        with patch.object(oneshot_tell, "start"):
            confirm.confirm_requirements(
                "budget", confirm.ConfirmRequirements(asked=asked_hash, approved_ids=[]),
            )
        out = oneshot_tell.rewritten("budget")

    assert out is not None
    assert len(seen) == 2
    assert "R1, R2" in seen[1] and "Restore ONLY" in seen[1]


def test_confirm_sliced_lane_isolates_state_and_replays(world):
    reqs = _two_original_reqs()
    tree = specs.load("budget", oneshot.BRANCH)["worktree"]
    s4 = {
        "id": "S4", "title": "슬라이스 4", "walking_skeleton": False, "modules": [],
        "requirements": ["R1", "R2"], "depends_on": [], "verify": {"smoke": [], "measure": []},
        "branch": "oneshot/s4", "worktree": tree, "base": "main", "slice_base": "b" * 40,
        "status": "measure", "stage": "measure", "head": "h" * 40, "tests_head": "t" * 40,
        "working": None, "stopped": None, "tell_pending": [
            {"text": "색상 테마를 밝게 바꿔줘", "stage": "measure", "ts": 1.0, "slice": "S4"},
        ],
    }
    oneshot_spec.saved(
        "budget",
        requirements=reqs,
        oneshot={
            "glossary": GLOSSARY, "stage": "measure", "design": sheet.parsed(DESIGN),
            "design_head": "d" * 40, "active_slice": "S4", "slices": [s4], "working": None, "stopped": None,
        },
    )
    seen: list[str] = []
    replies = [_changed_reqs_block(reqs)]
    with (
        patch.object(oneshot, "ask", side_effect=_fake_ask(replies, seen)),
        patch.object(confirm, "schedule_polish"),
        patch.object(oneshot_spec, "design_committed", return_value="h" * 40),
    ):
        with oneshot_slice.at("S4"):
            assert oneshot_tell.rewritten("budget") is None
        raw = specs.load("budget", oneshot.BRANCH)["oneshot"]
        assert raw.get("req_confirm") is None
        s4_saved = oneshot_slice.find({"oneshot": raw}, "S4")
        assert s4_saved["stopped"]["reason"] == "confirm_requirements"
        asked_hash = s4_saved["req_confirm"]["asked"]

        with patch.object(oneshot_tell, "start"):
            confirm.confirm_requirements(
                "budget", confirm.ConfirmRequirements(asked=asked_hash, approved_ids=["R1", "R2"]),
            )
        with oneshot_slice.at("S4"):
            assert oneshot_tell.rewritten("budget") is not None
    assert len(seen) == 1


def test_r1_redesign_confirm_flow_via_pending_edit(world):
    reqs = _two_original_reqs()
    items = sheet.decidable(sheet.parsed(DESIGN), reqs)
    decisions = {i: {"approve": True} for i in items}
    decisions["P1"] = {"edit": "색상 표시를 보완해 주세요"}
    oneshot_spec.saved(
        "budget",
        requirements=reqs,
        oneshot={
            "glossary": GLOSSARY, "stage": "r1", "design": sheet.parsed(DESIGN),
            "working": None, "stopped": None,
            "r1": {"round": 1, "decisions": decisions, "marks": {}, "warnings": []},
        },
    )
    started = []
    source = oneshot_spec.brief.shown(oneshot_spec.spec_of("budget"), "r1")["source"]
    with patch.object(oneshot_spec, "start", lambda repo, work, *args, **fields: started.append((work, args, fields))):
        oneshot_spec.decide("budget", oneshot_spec.Decisions(decisions=decisions, source=source, slice_merge=True))
    assert started and started[0][0] == "redesign"
    pe = started[0][2]["r1"]["pending_edit"]
    oneshot_spec.saved("budget", oneshot={"r1": started[0][2]["r1"]})

    full_design = "".join(fenced(k, v) for k, v in DESIGN.items())
    reply = full_design + fenced("oneshot-spec", {
        "requirements": [
            {**reqs[0], "text": "지출을 적으면 메모와 함께 이번 달 합계에 더해진다"},
            reqs[1],
        ],
        "glossary": GLOSSARY,
    })
    seen: list[str] = []
    with (
        patch.object(oneshot, "ask", side_effect=_fake_ask([reply], seen)),
        patch.object(confirm, "schedule_polish"),
        patch.object(oneshot_spec, "briefed"),
    ):
        oneshot_spec.redesign("budget", pe["comments"], pe["reach"])
        assert o()["stopped"]["reason"] == "confirm_requirements"
        asked_hash = o()["req_confirm"]["asked"]

        restarted = []
        with patch.object(oneshot_spec, "start", lambda repo, work, *args: restarted.append((work, args))):
            confirm.confirm_requirements(
                "budget", confirm.ConfirmRequirements(asked=asked_hash, approved_ids=["R1"]),
            )
        assert restarted == [("redesign", (pe["comments"], pe["reach"]))]
        oneshot_spec.redesign("budget", pe["comments"], pe["reach"])

    assert len(seen) == 1
    assert o()["r1"]["round"] == 2
    assert "pending_edit" not in o()["r1"]


@pytest.mark.parametrize("bad_text", [
    "백틱 `예시` 포함",
    "shot_asset_links 로 연결",
    "inlineData 로 전송",
    "test_sample 실패",
    "model.safetensors 교체",
    "--audio 옵션",
    "/api/projects/1 호출",
])
def test_checked_plain_rejects_code_jargon(bad_text):
    value = {"items": [{
        "id": "R1",
        "title": "지출 기록",
        "change_summary": bad_text,
        "before_plain": "기존 동작입니다.",
        "after_plain": "바뀐 동작입니다.",
        "postconditions_note": "",
    }]}
    with pytest.raises(ValueError, match="금지된 코드 표기"):
        confirm.checked_plain(value, ["R1"])


def test_polish_items_retries_once_and_stale_hash_is_discarded(world):
    reqs = _two_original_reqs()
    items = [fidelity._diff_item(reqs[0], {**reqs[0], "text": "새 설명"}, False, False, True, set())]
    _setup_run(reqs, req_confirm=confirm.build_confirm_state("hash-a", "design", "oneshot-spec", "x.txt", "이유", items))

    bad = fenced("oneshot-confirm", {"items": [{
        "id": "R1", "title": "지출 기록", "change_summary": "shot_asset_links 수정",
        "before_plain": "기존입니다.", "after_plain": "새 설명입니다.", "postconditions_note": "",
    }]})
    good = fenced("oneshot-confirm", {"items": [{
        "id": "R1", "title": "지출 기록", "change_summary": "메모를 함께 남길 수 있게 바뀝니다.",
        "before_plain": "금액만 적어서 합계에 더했습니다.", "after_plain": "금액과 메모를 함께 적을 수 있습니다.",
        "postconditions_note": "완료 기준은 그대로 유지됩니다.",
    }]})
    seen: list[str] = []
    store = oneshot_spec.store("budget")
    with patch.object(oneshot, "ask", side_effect=_fake_ask([bad, good], seen)):
        polished = confirm.polish_items(store, "hash-a", items, ["메모 추가"])
    assert len(seen) == 2
    assert polished["R1"]["title"] == "지출 기록"

    confirm._apply_polish_result(store, "hash-stale", polished)
    assert o()["req_confirm"]["plain_status"] == "polishing"
    confirm._apply_polish_result(store, "hash-a", polished)
    assert o()["req_confirm"]["plain_status"] == "ready"
    assert o()["req_confirm"]["items"][0]["change_summary"] == "메모를 함께 남길 수 있게 바뀝니다."


def test_grant_is_strictly_scoped_to_asked_hash():
    reqs = _two_original_reqs()
    text_a = "prompt-a"
    text_b = "prompt-b"
    hash_a = hashlib.sha256(text_a.encode()).hexdigest()
    spec = {
        "requirements": reqs,
        "oneshot": {"req_confirm_grant": {"asked": hash_a, "approved": ["R1"], "rejected": []}},
    }
    applied_a = oneshot_spec.with_confirm_grant(spec, spec["oneshot"], text_a)
    applied_b = oneshot_spec.with_confirm_grant(spec, spec["oneshot"], text_b)
    assert applied_a["oneshot"]["confirmed_req_edits"] == ["R1"]
    assert "confirmed_req_edits" not in applied_b["oneshot"]


def test_general_refusal_uses_clean_detail_and_structured_refusal_metadata(world, tmp_path):
    store = oneshot_spec.store("budget")
    saved = tmp_path / "refused-design-1-streamed.txt"
    saved.write_text("bad output", encoding="utf-8")
    oneshot.pending(
        store, "design", "oneshot-modules,oneshot-api", "prompt",
        {"final": str(saved), "streamed": str(saved)},
        {"asked": {"model": "test", "effort": ""}}, "필수 항목이 비었습니다", None,
    )
    stopped = o()["stopped"]
    assert stopped["reason"] == "block"
    assert "oneshot-modules,oneshot-api" not in stopped["detail"]
    assert str(saved) not in stopped["detail"]
    assert "걸린 블록만 고쳐 받는다" in stopped["detail"]
    assert stopped["refusal"] == {
        "role": "design",
        "blocks": ["oneshot-modules", "oneshot-api"],
        "reason": "필수 항목이 비었습니다",
        "saved_path": str(saved),
    }


def test_confirm_endpoint_ignores_stale_or_invalid_ids(world):
    reqs = _two_original_reqs()
    items = [fidelity._diff_item(reqs[0], {**reqs[0], "text": "새 설명"}, False, False, True, set())]
    rc = confirm.build_confirm_state("hash-1", "design", "oneshot-spec", "x.txt", "이유", items, plain_status="ready")
    _setup_run(reqs, req_confirm=rc, stopped={"reason": "confirm_requirements", "detail": "확인 필요", "state": "measure"})

    with pytest.raises(HTTPException) as bad_hash:
        confirm.confirm_requirements("budget", confirm.ConfirmRequirements(asked="wrong", approved_ids=[]))
    assert bad_hash.value.status_code == 409

    with pytest.raises(HTTPException) as bad_id:
        confirm.confirm_requirements("budget", confirm.ConfirmRequirements(asked="hash-1", approved_ids=["R99"]))
    assert bad_id.value.status_code == 400
    assert Path(rc["saved_path"]).name == "x.txt"
    assert json.dumps(rc, ensure_ascii=False)


def test_schedule_polish_updates_ready_and_falls_back_on_error(world):
    reqs = _two_original_reqs()
    items = [fidelity._diff_item(reqs[0], {**reqs[0], "text": "새 설명"}, False, False, True, set())]
    store = oneshot_spec.store("budget")

    real_thread = threading.Thread
    spawned: list[threading.Thread] = []

    def track_thread(*args, **kwargs):
        t = real_thread(*args, **kwargs)
        spawned.append(t)
        return t

    good = fenced("oneshot-confirm", {"items": [{
        "id": "R1", "title": "지출 기록", "change_summary": "메모를 함께 남깁니다.",
        "before_plain": "금액만 적었습니다.", "after_plain": "금액과 메모를 함께 적습니다.",
        "postconditions_note": "",
    }]})

    _setup_run(reqs, req_confirm=confirm.build_confirm_state("hash-ok", "design", "oneshot-spec", "x.txt", "이유", items))
    with (
        patch.object(confirm.threading, "Thread", side_effect=track_thread),
        patch.object(oneshot, "ask", return_value=(good, {"cost_usd": 0.01}, False)),
    ):
        REAL_SCHEDULE_POLISH(store, "hash-ok", items, ["메모 추가"])
        spawned[-1].join(timeout=5)
    assert not spawned[-1].is_alive()
    assert o()["req_confirm"]["plain_status"] == "ready"
    assert o()["req_confirm"]["items"][0]["change_summary"] == "메모를 함께 남깁니다."

    _setup_run(reqs, req_confirm=confirm.build_confirm_state("hash-err", "design", "oneshot-spec", "x.txt", "이유", items))
    with (
        patch.object(confirm.threading, "Thread", side_effect=track_thread),
        patch.object(oneshot, "ask", side_effect=RuntimeError("boom")),
    ):
        REAL_SCHEDULE_POLISH(store, "hash-err", items, ["메모 추가"])
        spawned[-1].join(timeout=5)
    assert not spawned[-1].is_alive()
    assert o()["req_confirm"]["plain_status"] == "fallback"
    assert (store.key, "hash-ok") not in confirm.ACTIVE
    assert (store.key, "hash-err") not in confirm.ACTIVE
