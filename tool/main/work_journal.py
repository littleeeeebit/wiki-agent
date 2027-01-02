"""A work turn's masked events until its transcript row is durable. Recovery never runs a command."""

import json
import os
import time
from pathlib import Path

from agent import deepseek
from common import Veil, errorlog, within
from . import memory, tracing


def partial(events: list[dict]) -> str:
    """Progress already holds the preceding deltas as a step."""
    start = next((i + 1 for i in range(len(events) - 1, -1, -1) if events[i]["kind"] == "progress"), 0)
    return "".join(e["text"] for e in events[start:] if e["kind"] == "delta")


class Journal:
    def __init__(self, log: Path, path: Path, turn: str, **fields):
        self.log = log
        self.file = log.parent / (turn + (".queued" if "queued" in fields else ".pending"))
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.file.open("x", encoding="utf-8", newline="\n")
        self.synced = time.monotonic()
        self.leaf = fields.get("leaf")
        self.resume = None
        try:
            self.write({"log": log.name, "path": str(path), "turn": turn, "started_at": time.time(), **fields}, True)
        except Exception:
            self.close()
            raise

    def write(self, row: dict, sync: bool) -> None:
        self.stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.stream.flush()
        if sync or time.monotonic() - self.synced >= 5:
            os.fsync(self.stream.fileno())
            self.synced = time.monotonic()

    def event(self, payload: dict, chat) -> None:
        if self.stream.closed:
            return
        kind, meta = payload["kind"], payload.get("meta") or {}
        # Only fields used by steps() and the final row. Tool inputs can contain entire files.
        keep = {"tool", "item_id", "diff", "phase", "pre_tokens", "id", "by", "allow", "answer", "answers"}
        if kind == "approval" and Veil.question(meta):
            keep.add("input")
        if kind == "done":
            keep.update(("model", "actual_model", "tokens", "cost_usd", "ms", "error"))
            if not self.leaf:
                keep.add("session_id")
        row = {"kind": kind, "text": payload.get("text", ""), "ts": payload["ts"],
               "meta": {k: v for k, v in meta.items() if k in keep}}
        if kind in ("done", "error"):
            row["meta"].update(tracing.turn_fields(meta))
        # The event's session_id belongs to the UI. Only the provider's thread can resume a cut first turn.
        # A leaf's progress survives a restart, but its disposable thread must never replace the coordinator.
        thread = None if self.leaf or getattr(chat, "isolated", False) else getattr(chat, "session_id", None)
        model = getattr(chat, "model", None) or deepseek.CLAUDE_DEFAULT
        if kind == "done" or (thread, model) != self.resume:
            self.resume = thread, model
            row["resume"] = Veil(getattr(chat, "hide", None)).meta(
                {"session_id": thread, "model": model, "provider": deepseek.provider(model)})
        try:
            self.write(row, kind in ("done", "answered", "said"))
        except (OSError, ValueError, TypeError) as exc:
            self.close()
            errorlog.record("work-journal", exc, turn=self.file.stem)

    def close(self) -> None:
        try:
            self.stream.close()
        except OSError as exc:
            errorlog.record("work-journal-close", exc, turn=self.file.stem)

    def discard(self) -> None:
        self.close()
        try:
            self.file.unlink(missing_ok=True)
        except OSError as exc:
            errorlog.record("work-journal-cleanup", exc, turn=self.file.stem)


def _needed(log: Path, header: dict, events: list[dict]) -> bool:
    sent = False
    for row in memory.rows(log):
        if row.get("path") != header["path"]:
            continue
        if memory.cleared(row) and row["ts"] >= header["started_at"]:
            return False
        if row.get("turn") == header["turn"]:
            if "queued" in header or row.get("role") == "assistant":
                return False
            sent = True
    # A pending header alone can precede the user row. The queued file still owns the instruction then.
    return sent or bool(events) or "queued" in header


def _reason(header: dict, events: list[dict], done: dict | None) -> str:
    if "queued" in header:
        return f"서버가 종료되어 대기하던 지시를 보내지 못했습니다.\n지시: {header.pop('queued')}"
    # A fallback can change providers after the header was written. Freeze the answer's identity before checks.
    resume = done.get("resume", {}) if done else next((e["resume"] for e in reversed(events) if "resume" in e), {})
    if resume.get("provider"):
        header["provider"] = resume["provider"]
    if done is None:
        error = next((e for e in reversed(events) if e["kind"] == "error"), None)
        if error:
            header.update(tracing.turn_fields(error["meta"]))
        if resume.get("session_id") and not any(e["kind"] == "error" for e in events):
            header.update(session_id=resume["session_id"], model=resume["model"])
        return "서버가 종료되어 작업이 중단됐습니다. 다시 요청하기 전에 실행 결과를 확인하세요."
    meta = done["meta"]
    header.update(tracing.turn_fields(meta, header.get("provider", "")))
    header.update({k: meta[k] for k in ("model", "actual_model", "tokens", "cost_usd", "ms") if k in meta})
    if not meta.get("error") and meta.get("session_id"):
        header["session_id"] = meta["session_id"]
    return "답변을 받은 뒤 서버가 종료됐습니다. 후속 검사와 작업 결과를 확인하세요."


def _restore(root: Path, file: Path, details) -> None:
    with file.open("rb") as stream:
        header = json.loads(stream.readline())
        name = header.pop("log")
        log = file.with_name(name)
        if (not name.endswith(".jsonl") or not within(root, log.parent.name, name)
                or header["turn"] != file.stem or not isinstance(header["path"], str)
                or not isinstance(header["started_at"], (int, float))):
            raise ValueError("Invalid work journal")
        events = [json.loads(line) for line in stream if line.endswith(b"\n")]
    if not _needed(log, header, events):
        return
    done = next((e for e in events if e["kind"] == "done"), None)
    reason = _reason(header, events, done)
    text = done["text"] if done is not None else partial(events)
    memory.append(log, {**header, "role": "assistant", "text": text, **details(events), "error": reason,
                        "interrupted": True, "ts": events[-1]["ts"] if events else header["started_at"]})


def recover(root: Path, details) -> None:
    """Only under the server ownership lock, before any workflow resumes."""
    for file in (*root.glob("*/*.pending"), *root.glob("*/*.queued")):
        try:
            if not within(root, file.parent.name, file.name):
                continue
            _restore(root, file, details)
            file.unlink()
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            errorlog.record("work-recovery", exc, file=str(file))
