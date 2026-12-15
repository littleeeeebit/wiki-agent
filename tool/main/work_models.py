"""Validate work orders and recover the worker for pre-selection specs."""

from pathlib import Path

from fastapi import HTTPException

from common import errorlog
from .query import _lock, chosen


NO_MODEL = "작업 모델을 먼저 선택하세요 — 빈 모델로는 실행하지 않는다"


def work_model(name: str, choice: dict | None = None) -> dict:
    with _lock:
        return chosen(name, "_worker", choice).get("_worker") or {}


def checked_cell(cell: dict) -> dict:
    from . import refactor_api

    if not isinstance(cell, dict) or not isinstance(cell.get("model"), str) or not cell["model"].strip():
        raise HTTPException(400, NO_MODEL)
    if not isinstance(cell.get("effort", ""), str):
        raise HTTPException(400, "추론 강도를 확인하세요")
    role = refactor_api.runnable("구현", refactor_api.Role.model_validate(cell))
    fast = cell.get("fast", False)
    if not isinstance(fast, bool):
        raise HTTPException(400, "FAST 설정을 확인하세요")
    return {**role.model_dump(), "fast": fast}


def remember_model(repo: Path, cell: dict) -> None:
    try:
        work_model(repo.name, cell)
    except OSError as exc:  # The turn already owns its hold.
        errorlog.record("work-model", exc, repo=repo.name)


def instruction(body) -> tuple[dict, str]:
    cell = checked_cell(body.model_dump())
    body.model, body.effort = cell["model"], cell["effort"]
    text = body.text.strip() or ("첨부 자료를 검토해 주세요." if body.attachments else "")
    if not text:
        raise HTTPException(400, "빈 지시")
    return cell, text


class MissingWorker(HTTPException):
    """An existing task cannot continue until a worker has been chosen."""


def pinned_cell(spec: dict | None) -> dict | None:
    """An empty legacy cell has no worker to pin. Its first explicit selection fixes it."""
    if spec and ((spec.get("refactor") or {}).get("roles") or (spec.get("oneshot") or {}).get("models")):
        cell = spec.get("cell") or {}
        if (cell.get("model") or "").strip():
            return cell
    return None


def for_spec(spec: dict) -> dict:
    cell = spec.get("cell") or {}
    if (cell.get("model") or "").strip():
        return cell
    try:
        return checked_cell(work_model(spec["repo"]) if spec.get("repo") else {})
    except HTTPException as exc:
        raise MissingWorker(exc.status_code, exc.detail) from exc


def spec_session(path: Path, spec: dict):
    from . import work

    cell = for_spec(spec)
    return work.session(path, cell["model"], cell.get("effort", ""), cell.get("fast", False))
