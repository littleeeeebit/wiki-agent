"""Ordered measurement chapters, retained intermediate evidence and the owner's independent workbench."""

from __future__ import annotations

import secrets
import stat
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import oneshot_chapter_engine as engine, oneshot_spec, specs
from .oneshot_chapter_engine import (MEDIA, TEXT, analyze_chapters, artifacts, derive_chapters, document,
                                     pin_for, preview, relative, results, safe_file, tasks)
from .oneshot_chapter_engine import declared_chapters, repair_focus_text  # noqa: F401
from .oneshot_kept import RUNNING, plain
from .oneshot_measure import env_of, planned, product

router = APIRouter(prefix="/api/oneshot/spec/{repo}/chapters")


def load_workbench(repo):
    return engine.load_workbench(specs.SPECS, repo)


def save_workbench(repo, data):
    engine.save_workbench(specs.SPECS, repo, data)


def selected(spec, run_n):
    o = spec["oneshot"]
    runs = o.get("measures") or []
    live = RUNNING.get(spec["repo"]) if o.get("working") == "measure" else None
    if live and live.get("head") == o.get("built_head") and run_n in (None, live["n"]):
        return live, live
    if run_n is None:
        return (runs[-1] if runs else {"head": o.get("built_head")}), None
    for record in runs:
        if record["n"] == run_n:
            return record, None
    raise HTTPException(404, "해당 실측 기록이 없습니다.")


def directory(repo, record):
    folder = record.get("folder")
    base = oneshot_spec.store(repo).folder / "measure"
    if relative(folder) and "/" not in folder and plain(base, stat.S_IFDIR):
        return base / folder
    return None


def context(spec, run_n):
    record, live = selected(spec, run_n)
    if not record.get("head") or not spec.get("worktree"):
        raise HTTPException(409, "실측 계획이 아직 없습니다.")
    try:
        plan = planned(Path(spec["worktree"]), spec, record["head"])
        _, hide = env_of(spec, plan)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "실측 계획과 입력값을 확인해 주세요.") from exc
    if live and "app" in plan:
        live = {**live, "tasks": tasks(document(product.folder(spec), "data/oneshot-state.json"))}
    return record, live, plan, directory(spec["repo"], record), hide


def inspect_run(spec, run_n, board):
    record, live, plan, base, hide = context(spec, run_n)
    rows = derive_chapters(plan, spec, record, base)
    analysis = analyze_chapters(rows, plan, record, base, live, board, hide=hide)
    return dict(**analysis, head=record["head"], run_n=record.get("n"), focus_cases=board["focus_cases"],
                pinned_cause=pin_for(board, record))


@router.get("")
def view(repo: str, run_n: int | None = None):
    spec = oneshot_spec.spec_of(repo)
    return inspect_run(spec, run_n, load_workbench(repo))


@router.get("/{run_n}/{chapter_id}/artifact/{name}")
def artifact(repo: str, run_n: int, chapter_id: str, name: str):
    spec = oneshot_spec.spec_of(repo)
    record, _, plan, base, hide = context(spec, run_n)
    chapter = next((c for c in derive_chapters(plan, spec, record, base) if c["id"] == chapter_id), None)
    if chapter:
        for item in artifacts(base, chapter, results(base).get(chapter_id, {}), hide):
            if item["name"] != name or not (file := safe_file(base, item["path"])):
                continue
            headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
            if file.suffix.lower() in TEXT:
                return PlainTextResponse(preview(file, hide), headers=headers)
            return FileResponse(file, media_type=MEDIA[file.suffix.lower()], headers=headers)
    raise HTTPException(404, "해당 산출물이 없습니다.")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class Slice(Input):
    start_s: float | None = Field(None, ge=0)
    end_s: float | None = Field(None, ge=0)
    query: str = Field("", max_length=2000)
    items: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def interval(self):
        if (self.start_s is None) != (self.end_s is None) or self.end_s is not None and self.end_s <= self.start_s:
            raise ValueError("시작과 끝을 순서대로 입력해 주세요.")
        return self


class Details(Input):
    title: str = Field(min_length=1, max_length=80)
    symptom: str = Field(min_length=1, max_length=2000)
    slice: Slice = Field(default_factory=Slice)


class Focus(Details):
    chapter_id: str
    episode_id: str | None = None
    source_run_n: int | None = Field(None, ge=1)
    pin_as_root_cause: bool = False


class Changes(Details):
    status: Literal["active", "passed", "archived"] = "active"


class Pin(Input):
    run_n: int = Field(ge=1)
    chapter_id: str | None
    note: str = Field("", max_length=2000)


def validate_target(repo, n, chapter_id, episode=None):
    spec = oneshot_spec.spec_of(repo)
    record, _, plan, base, _ = context(spec, n)
    rows = derive_chapters(plan, spec, record, base)
    row = next((r for r in rows if r["id"] == chapter_id), None)
    if chapter_id is not None and not row:
        raise HTTPException(422, "챕터를 확인해 주세요.")
    if episode and (episode not in [e["id"] for e in plan["episodes"]] or row.get("episode", episode) != episode):
        raise HTTPException(422, "에피소드를 확인해 주세요.")
    return record.get("n")


@router.post("/focus")
def add(repo: str, body: Focus):
    n = validate_target(repo, body.source_run_n, body.chapter_id, body.episode_id)
    if body.pin_as_root_cause and not n:
        raise HTTPException(422, "실측 후 원인을 고정할 수 있습니다.")
    with engine.workbench_lock:
        board = load_workbench(repo)
        case = body.model_dump(exclude={"pin_as_root_cause"})
        case.update(id="fc_" + secrets.token_hex(6), status="active", created_at=time.time(), source_run_n=n)
        board["focus_cases"].append(case)
        if body.pin_as_root_cause:
            board["pinned_causes"][str(n)] = {"chapter_id": body.chapter_id, "note": body.symptom}
        save_workbench(repo, board)
    return view(repo, n)


def change(repo, case_id, patch, run_n):
    selected(oneshot_spec.spec_of(repo), run_n)
    with engine.workbench_lock:
        board = load_workbench(repo)
        cases = board["focus_cases"]
        case = next((c for c in cases if c["id"] == case_id), None)
        if case is None:
            raise HTTPException(404, "집중 테스트가 없습니다.")
        if patch is None:
            cases.remove(case)
        else:
            try:
                fields = Changes.model_validate({k: case[k] for k in Changes.model_fields} | patch)
            except ValidationError as exc:
                raise HTTPException(422, "집중 테스트 입력을 확인해 주세요.") from exc
            case.update(fields.model_dump())
        save_workbench(repo, board)
    return view(repo, run_n)


@router.patch("/focus/{case_id}")
def update(repo: str, case_id: str, body: dict, run_n: int | None = None):
    return change(repo, case_id, body, run_n)


@router.delete("/focus/{case_id}")
def delete(repo: str, case_id: str, run_n: int | None = None):
    return change(repo, case_id, None, run_n)


@router.post("/pin-cause")
def pin(repo: str, body: Pin):
    validate_target(repo, body.run_n, body.chapter_id)
    with engine.workbench_lock:
        board = load_workbench(repo)
        if body.chapter_id is None:
            board["pinned_causes"].pop(str(body.run_n), None)
        else:
            board["pinned_causes"][str(body.run_n)] = body.model_dump()
        save_workbench(repo, board)
    return view(repo, body.run_n)
