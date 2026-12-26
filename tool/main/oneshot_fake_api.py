"""HTTP endpoint for owner decisions on pinned contract test `fake` stops."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import oneshot, oneshot_build, oneshot_fake, oneshot_fix, oneshot_review, oneshot_slice, oneshot_spec, specs

router = APIRouter()


class FakeDecision(BaseModel):
    action: Literal["rewrite", "keep", "keep_active", "fix_upstream"]
    head: str
    note: str = ""


def _apply_rewrite(repo: str, o: dict, shown: dict, note: str, remaining_defects: list[dict]):
    if shown["kind"] == "upstream":
        raise HTTPException(409, "이전 조각의 검사 파일은 현재 조각에서 직접 고칠 수 없습니다.")
    items = shown["items"]
    fake_fix = oneshot_fake.build_fake_fix(shown["head"], shown["round"], items, shown["other_indices"], note)
    attempts = oneshot_fake.bump_attempts(o.get("fake_attempts"), items, minimum=oneshot_fake.MAX_AUTO_FAKE_FIX)
    oneshot_spec.saved(repo, oneshot={
        "stage": "tests", "working": "tests", "stopped": None, "attempts": 0, "fix": None,
        "retell_to": "build", "defects_pending": remaining_defects,
        "fake_fix": fake_fix, "fake_attempts": attempts,
    })
    return lambda: oneshot_build.send(repo, "tests", oneshot_build.tests_text(oneshot_spec.spec_of(repo)))


def _apply_keep(repo: str, o: dict, shown: dict, note: str, remaining_defects: list[dict]):
    rulings = dict(o.get("rulings") or {})
    default_note = "소유자가 이 검사 코드를 유지하기로 결정했습니다."
    for it in shown["items"]:
        key, label = oneshot_fake.ruling_key(it)
        rulings[key] = {"area": label, "keep": "build", "note": note or default_note, "round": shown["round"]}
    reviews = o.get("reviews") or []
    last = next((r for r in reversed(reviews) if r.get("head") == shown["head"]), None)
    updated_o = {**o, "rulings": rulings}
    other = [
        last["findings"][i] for i in shown.get("other_indices") or []
        if last and 0 <= i < len(last.get("findings") or [])
        and not oneshot_review.ruled_out(updated_o, last["findings"][i])
    ]
    if other and last is not None:
        return oneshot_review.to_build(
            repo, updated_o, reviews, last, rulings=rulings, stopped=None, defects_pending=remaining_defects,
        )
    if remaining_defects:
        oneshot_spec.saved(repo, oneshot={
            "stage": "build", "working": "build", "stopped": None, "attempts": 0, "fix": None,
            "rulings": rulings, "defects_pending": remaining_defects,
        })
        return lambda: oneshot_build.send(repo, "build", oneshot_build.build_text(oneshot_spec.spec_of(repo)))
    oneshot_spec.saved(repo, oneshot={
        "stage": "review", "working": "review", "stopped": None, "attempts": 0,
        "rulings": rulings, "defects_pending": remaining_defects,
    })
    return lambda: oneshot_review.begin(repo)


def _apply_fix_upstream(repo: str, o: dict, shown: dict, note: str, remaining_defects: list[dict]):
    owner_slice = shown.get("owner_slice")
    if shown["kind"] != "upstream" or not owner_slice:
        raise HTTPException(409, "수정할 이전 조각을 하나로 특정할 수 없습니다.")
    raw = oneshot_spec.raw(repo)
    target = oneshot_slice.find(raw, str(owner_slice))
    if not target or target.get("status") != "merged":
        raise HTTPException(409, f"이전 조각 `{owner_slice}` 의 병합 기록을 찾지 못했습니다.")
    root = Path(specs.channels.repo_for(repo))
    try:
        main, why = oneshot_build._synced_main(root, raw)
        if why:
            raise ValueError(why)
        oneshot_fix.git(specs.sh, root, "merge-base", "--is-ancestor", target["merge"]["commit"], main)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, str(exc)) from exc
    unlocked = sorted({p for it in shown["items"] for p in it["target_files"]})
    detail = str((o.get("stopped") or {}).get("detail") or oneshot_fake.detail_text(shown["items"]))
    current_head = str(o.get("built_head") or shown["head"])
    updated = oneshot_fix.record(raw, root, main, target, "review", detail, unlocked, current_head)
    updated["fixes"][-1].update(
        stage="tests",
        unlocked_contracts=unlocked,
        fake_fix=oneshot_fake.build_fake_fix(shown["head"], shown["round"], shown["items"], [], note),
    )
    if "tests" not in target:
        target_design, _ = oneshot_slice.part({**raw, "oneshot": {**raw["oneshot"], "active_slice": target["id"]}})
        updated["fixes"][-1]["tests"] = [t["id"] for t in target_design.get("tests") or [] if isinstance(t, dict) and t.get("id")]
    paused_fields: dict = {"stopped": None, "defects_pending": remaining_defects}
    if shown.get("other_indices"):
        paused_fields["pending_review_findings"] = {"head": shown["head"], "indices": list(shown["other_indices"])}
        paused_fields["fix"] = "review"
    oneshot_spec.saved(repo, oneshot={**updated, **paused_fields})
    fix_id = updated["active_slice"]
    return lambda: oneshot_build.start_fix(repo, fix_id)


@router.post("/api/oneshot/spec/{repo}/fake-decision")
@oneshot_spec.on_displayed_lane
def fake_decision(repo: str, body: FakeDecision) -> dict:
    oneshot_build.unstuck(repo)
    note = body.note.strip()
    if len(note) > oneshot_fake.MAX_NOTE:
        raise HTTPException(400, f"메모는 {oneshot_fake.MAX_NOTE}자까지 적을 수 있습니다.")
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.supported(o)
        shown = oneshot_fake.view_of(spec)
        if shown is None or shown["head"] != body.head:
            raise HTTPException(409, "가짜 검사 결정 대상이 바뀌었습니다. 화면을 새로고침해 확인하세요.")
        trapped = oneshot_fake.trapped_review_defects(o, shown["round"])
        remaining_defects = [w for w in o.get("defects_pending") or [] if w not in trapped]
        if body.action == "rewrite":
            then = _apply_rewrite(repo, o, shown, note, remaining_defects)
        elif body.action in ("keep", "keep_active"):
            then = _apply_keep(repo, o, shown, note, remaining_defects)
        else:
            then = _apply_fix_upstream(repo, o, shown, note, remaining_defects)
    if callable(then):
        then()
    return oneshot_spec.view(oneshot_spec.raw(repo))
