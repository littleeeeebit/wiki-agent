"""Ordered measurement chapters, retained intermediate evidence and the owner's independent workbench."""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import oneshot_dev_session
from . import oneshot, oneshot_measure, oneshot_chapter_engine as engine, oneshot_pipeline as pipeline, oneshot_spec, specs
from .oneshot_chapter_engine import (MEDIA, TEXT, analyze_chapters, derive_chapters, document,
                                     pin_key, preview, results, retained_artifacts, safe_file, tasks)
from .oneshot_chapter_engine import declared_chapters, repair_focus_text  # noqa: F401
from .oneshot_kept import RUNNING
from .oneshot_measure import env_of, in_lane, last_cut, planned, product

oneshot_spec.PIPELINE = pipeline
router = APIRouter(prefix="/api/oneshot/spec/{repo}/chapters")


def load_workbench(repo):
    return engine.load_workbench(specs.SPECS, repo)


def save_workbench(repo, data):
    engine.save_workbench(specs.SPECS, repo, data)


def latest_stage_test(o):
    return engine.newest(o, "stage_tests")


def selected(spec, run_n):
    o = spec["oneshot"]
    runs = o.get("measures") or []
    live = RUNNING.get(spec["repo"]) if o.get("working") == "measure" else None
    if live and live.get("head") == o.get("built_head") and run_n in (None, 0, live["n"]):
        if live.get("manual"):
            return {**live, "n": None}, live
        return live, live
    if run_n in (0, None):
        last = runs[-1] if runs and runs[-1]["head"] == o.get("built_head") else None
        winner = max(filter(None, (last, last_cut(o), latest_stage_test(o))),
                     key=lambda r: r.get("ts", 0), default=None)
        if winner:
            return (winner if winner is last else {**winner, "n": None}), None
        return {"head": o.get("built_head")}, None
    for record in runs:
        if record["n"] == run_n:
            return record, None
    raise HTTPException(404, "해당 실측 기록이 없습니다.")


def directory(repo, record):
    return engine.run_folder(oneshot_spec.store(repo).folder / "measure", record)


def context(spec, run_n):
    record, live = selected(spec, run_n)
    if not record.get("head") or not spec.get("worktree"):
        raise HTTPException(409, "실측 계획이 아직 없습니다.")
    plan = oneshot_measure.chapter_plan(spec, record, planned)
    try:
        _, hide = env_of(spec, plan)
    except (ValueError, OSError) as exc:
        if live:
            raise HTTPException(409, "실측 입력값을 확인해 주세요.") from exc
        return record, None, plan, None, None  # No file reads when the masking values are unavailable.
    if live:
        hide.update(oneshot_dev_session.masks(spec["repo"]))
        base = live.get("raw_dir")
        live = {**live, "chapter_results": {**live.get("chapter_results", {}), **results(base)}}
        if "app" in plan:
            live["tasks"] = tasks(document(product.folder(spec), "data/oneshot-state.json"))
        return record, live, plan, base, hide
    return record, live, plan, directory(spec["repo"], record), hide


def available(spec, record, base, row, live, hide):
    if not live:
        key = row["id"]
        kept = list(retained_artifacts(base, row, results(base).get(key, {}), hide))
        if kept or hide is None or not record.get("manual") or record.get("chapter_id") == key:
            yield from kept
            return
        o = spec["oneshot"]
        prior = engine.newest(o, "stage_tests", chapter_id=key)
        boundary = engine.newest(o, "measures", "cut_measures")
        if prior and (not boundary or prior.get("ts", 0) > boundary.get("ts", 0)):
            folder = directory(spec["repo"], prior)
            for item in retained_artifacts(folder, row, results(folder).get(key, {}), hide):
                yield {**item, "captured": folder}
        return
    result = live["chapter_results"].get(row["id"], {})
    if not isinstance(result.get("ok"), bool):
        return
    seen = set()
    try:
        for item in engine.stage_artifacts(base, row, result, hide):
            seen.add(item["name"])
            yield item
    except OSError:
        pass  # The episode may have moved its output into capture.
    capture = live.get("capture")
    if capture and (temp := capture.temp):
        for item in capture.rows.get(row["id"], {}).get("artifacts", []):
            if item["name"] not in seen:
                seen.add(item["name"])
                yield {**item, "path": Path(item["path"]).name, "captured": temp.name}


def generation_for(spec, record, plan):
    if record["head"] == spec["oneshot"].get("built_head"):
        return pipeline.ensure(spec, record["head"], plan)
    return "historical"


def inspect_run(repo, run_n):
    spec = oneshot_spec.spec_of(repo)
    board = load_workbench(repo)
    record, live, plan, base, hide = context(spec, run_n)
    rows = derive_chapters(plan, spec, live or record, base)
    analysis = analyze_chapters(rows, plan, record, base, live, board, hide=hide, spec=spec)
    generation = generation_for(spec, record, plan)
    runs = spec["oneshot"].get("measures") or []
    previous = next((r for r in reversed(runs) if r.get("n", 0) < (record.get("n") or len(runs)+1)), {})
    before = {m["id"]: m.get("value") for m in previous.get("metrics") or []}
    measured = {m["id"]: m for m in record.get("metrics") or []}
    declared = {r["id"]: r for r in rows}
    for row in analysis["chapters"]:
        if live or record.get("manual"):
            row["artifacts"] = list(available(spec, record, base, declared.get(row["id"], row), live, hide))
            for item in row["artifacts"]:
                item.pop("captured", None)
        row["standalone"] = bool(row.pop("stage_command", "")) and not plan.get('display_only')
        row["readings"] = [dict(id=k, value=measured[k].get("value"), ok=measured[k].get("ok"), previous=before.get(k))
                           for k in row["metrics"] if k in measured]
    o = spec["oneshot"]
    feedback = [w for w in o.get("told", []) if w.get("source") == "dev_ui"]
    return dict(**analysis, last_diagnosis=o.get("last_diagnosis"), feedback=feedback[-5:], generation=generation, pages=list(pipeline.pages(analysis["chapters"], plan)),
                head=record["head"], run_n=record.get("n"), focus_cases=board["focus_cases"])


@router.get("")
@in_lane
def view(repo: str, run_n: int | None = None):
    return inspect_run(repo, run_n)


class LiveMedia(FileResponse):
    """Defer headers until the file is open, since capture may move after stat."""

    async def __call__(self, scope, receive, send):
        pending, started = None, False

        async def forward(message):
            nonlocal pending, started
            if message["type"] == "http.response.start":
                pending = message
                return
            if pending:
                headers, pending = pending, None
                await send(headers)
                started = True
            await send(message)

        try:
            await super().__call__({**scope, "extensions": {}}, receive, forward)
        except (OSError, RuntimeError) as exc:
            # Starlette can wrap the open failure before producing any headers.
            if started or (isinstance(exc, RuntimeError) and not isinstance(exc.__context__, OSError)
                           and not isinstance(exc.__cause__, OSError) and "does not exist" not in str(exc)):
                raise
            await PlainTextResponse("해당 산출물이 없습니다.", status_code=404)(scope, receive, send)


@router.get("/{run_n}/{chapter_id}/artifact/{name}")
@in_lane
def artifact(repo: str, run_n: int, chapter_id: str, name: str):
    spec = oneshot_spec.spec_of(repo)
    record, live, plan, base, hide = context(spec, run_n)
    chapter = next((c for c in derive_chapters(plan, spec, live or record, base) if c["id"] == chapter_id), None)
    if chapter:
        for item in available(spec, record, base, chapter, live, hide):
            if item["name"] != name or not (file := safe_file(item.get("captured", base), item["path"])):
                continue
            headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
            try:
                info = file.stat()
                if not 0 < info.st_size <= engine.MAX_CLIP:
                    continue
                if file.suffix.lower() in TEXT:
                    return PlainTextResponse(preview(file, hide), headers=headers)
                response = LiveMedia if live else FileResponse
                return response(file, media_type=MEDIA[file.suffix.lower()], headers=headers, stat_result=info)
            except OSError:
                break  # Finalization moved the capture between lookup and read.
    raise HTTPException(404, "해당 산출물이 없습니다.")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class Stage(Input):
    head: str
    chapter_id: str | None = None


@router.post("/test")
@in_lane
def test_stage(repo: str, body: Stage):
    with oneshot._lock:
        spec, plan, _ = oneshot_measure.measuring(repo)
        o = spec["oneshot"]
        if (body.head != o.get("built_head") or o.get("fix") or o.get("defects_pending") or o.get("tell_pending")
                or (o.get('stopped') or {}).get('reason') not in (None, 'measure', 'measure-input', 'restart')):
            raise HTTPException(409, "빌드 상태가 바뀌었습니다. 새 화면에서 다시 시도하세요.")
        if body.chapter_id:
            if not any(r["id"] == body.chapter_id and r.get("stage_command") for r in plan.get("chapters", [])):
                raise HTTPException(422, "단독 테스트를 지원하지 않는 단계입니다.")
            oneshot_measure.launch(repo, spec, plan, chapter_id=body.chapter_id)
            then = None
        else:
            last = (o.get("measures") or [{}])[-1]
            if last.get("head") == body.head and oneshot_measure.waiting(last):
                raise HTTPException(409, "주인 판정이 필요합니다.")
            then = oneshot_measure.repair(repo, {"broken": "Upgrade the existing measurement script to support "
                                           "standalone stage tests and the stage cache contract below."}, "plan")
    if then:
        then()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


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
    record, live, plan, base, _ = context(spec, n)
    rows = derive_chapters(plan, spec, live or record, base)
    if chapter_id == engine.FINAL:
        rows = analyze_chapters(rows, plan, record, base, live)['chapters']
    row = next((r for r in rows if r["id"] == chapter_id), None)
    if chapter_id is not None and not row:
        raise HTTPException(422, "챕터를 확인해 주세요.")
    if n is not None and record.get("manual"):
        raise HTTPException(422, "단독 테스트에는 원인을 고정할 수 없습니다.")
    if episode and (episode not in [e["id"] for e in plan["episodes"]] or row and row.get("episode", episode) != episode):
        raise HTTPException(422, "에피소드를 확인해 주세요.")
    n = record.get("n")
    completed = record.get("head") if not live and n and record in spec["oneshot"].get("measures", []) else None
    return n, pin_key(spec, n), completed


@router.post("/focus")
@in_lane
def add(repo: str, body: Focus):
    n, key, head = validate_target(repo, body.source_run_n, body.chapter_id, body.episode_id)
    if body.pin_as_root_cause and not head:
        raise HTTPException(422, "실측 후 원인을 고정할 수 있습니다.")
    with engine.workbench_lock:
        board = load_workbench(repo)
        case = body.model_dump(exclude={"pin_as_root_cause"})
        case.update(id="fc_" + secrets.token_hex(6), status="active", created_at=time.time(), source_run_n=n)
        board["focus_cases"].append(case)
        if body.pin_as_root_cause:
            board["pinned_causes"][key] = {"chapter_id": body.chapter_id, "note": body.symptom, "head": head}
        save_workbench(repo, board)
    return inspect_run(repo, n)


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
    return inspect_run(repo, run_n)


@router.patch("/focus/{case_id}")
@in_lane
def update(repo: str, case_id: str, body: dict, run_n: int | None = None):
    return change(repo, case_id, body, run_n)


@router.delete("/focus/{case_id}")
@in_lane
def delete(repo: str, case_id: str, run_n: int | None = None):
    return change(repo, case_id, None, run_n)


@router.post("/pin-cause")
@in_lane
def pin(repo: str, body: Pin):
    _, key, head = validate_target(repo, body.run_n, body.chapter_id)
    if not head:
        raise HTTPException(422, "실측 후 원인을 고정할 수 있습니다.")
    with engine.workbench_lock:
        board = load_workbench(repo)
        if body.chapter_id is None:
            board["pinned_causes"].pop(key, None)
        else:
            board["pinned_causes"][key] = dict(body.model_dump(), head=head)
        save_workbench(repo, board)
    return inspect_run(repo, body.run_n)
