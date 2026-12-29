"""Screen events and provider message rendering, without process ownership."""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Event:
    """Only what the screen needs to know. Every other event kind is dropped here.

    `session_id` is this program's id for the session, fixed at construction.
    The CLI's own id is known only after its first reply and changes on a
    reconnect, so it cannot tell whose a late event is; it rides in
    `done.meta` for `--resume`. `parent_id` is the session that started this
    one — room for a coordinator, `None` until there is one.
    """

    kind: str          # "delta" | "progress" | "tool" | "hook" | "approval" | "done" | "error" | "context"
    text: str = ""
    meta: dict = field(default_factory=dict)
    session_id: str = ""
    parent_id: str | None = None


OUTPUT_EVERY = 0.5   # seconds one command's output gathers before it goes on as one event
OUTPUT_LIMIT = 4000  # characters of it an event carries, the latest


def merged(events, clock=time.monotonic):
    """A command's streamed output as one event per `OUTPUT_EVERY`, not one per write.

    A progress bar — a model download's — writes several times a second for as
    long as it runs, and each write was an event every watching screen redrew
    its whole turn for; the screen stopped answering, the project picker with
    it. Each command gathers its own, so two running at once still make one
    event each per `OUTPUT_EVERY`. Anything else that comes lets the gathered
    output go first.
    """

    held: dict[str, Event] = {}   # command -> its gathered output, in the order they began
    since = 0.0
    for ev in events:
        item = output_of(ev.kind, ev.meta)
        if item:
            if not held:
                since = clock()
            if item in held:
                held[item].text = (held[item].text + ev.text)[-OUTPUT_LIMIT:]
            else:
                held[item] = ev
            if clock() - since < OUTPUT_EVERY:
                continue
        yield from held.values()
        held.clear()
        if not item:
            yield ev
    yield from held.values()


def output_of(kind: str, meta: dict) -> str | None:
    """The command whose streamed output this event is, if it is one."""
    return meta.get("item_id") if kind == "tool" and meta.get("tool") == "commandExecution" else None


_VERIFY = re.compile(r"\b(?:pytest|unittest|ruff|mypy|tsc|vitest|jest|lint\.py|debt\.py|"
                     r"(?:npm|pnpm|yarn|cargo|go) (?:run )?(?:test|check|lint)|git diff --check)\b", re.I)


def check_result(command, code):
    """Private comparison event. Only a successful check can make a later check redundant."""
    key = ""
    if isinstance(command, str) and _VERIFY.search(command):
        key = hashlib.sha256(command.strip().encode("utf-8")).hexdigest()
    pytest = bool(key and re.search(r"(?:^|\s-m\s+|[;&|]\s*)pytest(?:\.exe)?(?:\s|$)", command, re.I))
    return Event("tool", "", {"tool": "tool_result", "check": key, "passed": type(code) is int and code == 0,
                              "pytest": pytest})


@dataclass
class TurnMetrics:
    """Count command starts only. Streamed output and command text never enter a call record."""

    seen: set[int] = field(default_factory=set)
    checks: int = 0
    repeats: int = 0
    calls: int = 0

    def observe(self, event: Event) -> None:
        tool = event.meta.get("tool")
        if (event.kind != "tool" or "item_id" in event.meta or "task_id" in event.meta or event.meta.get("error")
                or tool in ("busy", "background", "tool_result", "astra_guard", "tool_progress")):
            return
        self.calls += 1
        if event.meta.get("diff") or tool in ("Edit", "Write", "MultiEdit", "edit", "delete", "move"):
            self.seen.clear()
        elif tool in ("Bash", "commandExecution", "command_execution", "execute", "repo_command"):
            command = event.text.split(" · $ ", 1)[-1].strip()
            if _VERIFY.search(command):
                key = hash(command)
                self.checks += 1
                self.repeats += key in self.seen
                self.seen.add(key)

    def fields(self, chat) -> dict:
        return {"model_profile_id": chat.overlay_id, "reasoning_tier": chat.reasoning_tier,
                "subagent_leaf": chat.subagent_leaf, "tool_calls": self.calls,
                "redundant_verify_ratio": self.repeats / self.checks if self.checks else 0.0,
                "false_done_flag": False, "out_of_scope_churn": None if chat.write else 0}


def _claude_hook(ev: dict) -> tuple[str, str]:
    """What one Claude hook said to the person, and what it put in context.

    JSON output speaks by its fields; plain output of the two events that
    inject is context; a blocking exit (2) says why on stderr."""

    output = str(ev.get("output") or "").strip()
    said, context = "", ""
    try:
        data = json.loads(output) if output.startswith("{") else None
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        specific = data.get("hookSpecificOutput") or {}
        said = str(data.get("systemMessage") or specific.get("permissionDecisionReason")
                   or (data.get("reason") if data.get("decision") == "block" else "") or "")
        context = str(specific.get("additionalContext") or "")
    elif ev.get("hook_event") in ("SessionStart", "UserPromptSubmit"):
        context = output
    if str(ev.get("exit_code")) == "2":
        said = said or str(ev.get("stderr") or "").strip()
    return said, context


def _hook(name: str, said: str, context: str) -> Event | None:
    """One hook that said something, as the screen shows it; `None` for a
    silent one. The context rides in `meta` whole — it is what went in."""

    if not said.strip() and not context.strip():
        return None
    return Event("hook", said.strip() or f"{name} · 문맥 {len(context):,}자",
                 {"event": name, **({"context": context} if context.strip() else {})})


IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def _user(text: str, images=()) -> dict:
    """A stream-json user message: each image file as a base64 block, then the text."""

    pictures = [{"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[Path(p).suffix.lower()],
                                             "data": base64.b64encode(Path(p).read_bytes()).decode("ascii")}}
                for p in images]
    return {"type": "user", "message": {"role": "user", "content": [*pictures, {"type": "text", "text": text}]}}


def _tool_brief(block: dict) -> str:
    """One line per tool. All it has to show is what is being done — and for
    a command, the command itself beside what it says it is for: how long it
    may take is read off the command, not off its description."""

    name = str(block.get("name") or "?")
    args = block.get("input") or {}
    command = args.get("command")
    ran = f" · $ {command.strip()[:160]}" if isinstance(command, str) and command.strip() else ""
    for key in ("description", "file_path", "pattern", "path"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return f"{name} · {value.strip()[:90]}{ran}"
    return f"{name}{ran}"


DIFF_LINES = 200   # lines of one write's diff an event carries; the changes panel has the rest


def _clipped(lines: list[str]) -> str:
    more = len(lines) - DIFF_LINES
    return "\n".join(lines[:DIFF_LINES] + ([f"… {more}줄 더 — 코드 변경 현황에서 전체를 본다"] if more > 0 else []))


def _snippet(old: str, new: str) -> list[str]:
    """Two snippets as one hunk with no header: its line numbers would count from the snippet, not the file."""

    a, b = old.splitlines(), new.splitlines()
    return list(difflib.unified_diff(a, b, lineterm="", n=max(len(a), len(b))))[3:]


def _tool_meta(block: dict) -> dict:
    """A tool call's name and, for an edit, the lines it takes out and puts in, as the screen colours them.
    A `Write` may replace a file whose old lines only its result knows: `_result_meta` carries that one."""

    name = str(block.get("name") or "")
    args = block.get("input") or {}
    if name == "Edit" and isinstance(args.get("old_string"), str) and isinstance(args.get("new_string"), str):
        lines = _snippet(args["old_string"], args["new_string"])
    elif name == "MultiEdit" and isinstance(args.get("edits"), list):
        lines = [line for e in args["edits"] if isinstance(e, dict)
                 for line in ["⋯", *_snippet(str(e.get("old_string") or ""), str(e.get("new_string") or ""))]][1:]
    else:
        return {"tool": name}
    return {"tool": name, "diff": _clipped(lines)} if lines else {"tool": name}


def _result_meta(ev: dict) -> dict:
    """A `Write`'s result (`tool_use_result`): a new file as its content, a replaced one as Claude's own patch.
    It belongs to the event, not a block: with several results in one event no diff is said to be whose."""

    done = ev.get("tool_use_result")
    content = (ev.get("message") or {}).get("content")
    results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(content, list) else []
    if not isinstance(done, dict) or done.get("type") not in ("create", "update") or len(results) != 1:
        return {}
    if done["type"] == "create":
        lines = ["+" + line for line in str(done.get("content") or "").splitlines()]
    else:
        hunks = done.get("structuredPatch") if isinstance(done.get("structuredPatch"), list) else []
        lines = [line for h in hunks if isinstance(h, dict) and isinstance(h.get("lines"), list)
                 for line in ["⋯", *(x for x in h["lines"] if isinstance(x, str))]][1:]
    return {"diff": _clipped(lines)} if lines else {}


def _patch_meta(changes: object) -> dict:
    """Codex's `fileChange`: an added or deleted file comes as its content, an update as a unified diff."""

    lines: list[str] = []
    for c in changes if isinstance(changes, list) else []:
        if not isinstance(c, dict):
            continue
        kind = c.get("kind")
        kind = kind.get("type") if isinstance(kind, dict) else kind
        body = str(c.get("diff") or "").splitlines()
        mark = {"add": "+", "delete": "-"}.get(str(kind))
        if mark is None:   # an update: its own `---`/`+++` header names the path again
            hunk = next((i for i, line in enumerate(body) if line.startswith("@@")), 0)
            body, mark = body[hunk:], ""
        lines += [f"▸ {c.get('path')}", *(mark + line for line in body)]
    return {"diff": _clipped(lines)} if any(not line.startswith("▸ ") for line in lines) else {}
