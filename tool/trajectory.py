"""trajectory — what was carried into which utterance, and whether that turn
was corrected."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from census import DEFAULT_MARKERS, Markers  # noqa: E402
from common import indexes  # noqa: E402

KEEP = 4000         # How much of an utterance to keep. `inject.MAX_RENDERED`:
                    # `trigger_audit replay` and `ab` read the utterance back,
                    # and rows before 2026-09-25 were cut at 500
RESUME_MAX = 120    # The census's own value: `이어서` inside a long
                    # instruction is not a request to resume
TAIL = 8192         # How much of the tail to read to find the last line
FILENAME = "trajectory.jsonl"


def path_for(wiki: Path) -> Path:
    return wiki / FILENAME


def hush(wiki: Path) -> None:
    """`.wiki/` is committed and this file changes every turn.

    What gets committed is the measurement taken from here, not the stream.
    `.wiki/.sync` is already ignored for the same reason; that one is held by
    the repository's own `.gitignore`, while this file appears in every target
    repository and so adds itself.
    """

    ignore = wiki / ".gitignore"
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    if FILENAME in lines:
        return
    # The line ending is not left to the environment. Written with the Windows
    # default, the lines already there flip to CRLF too, and adding one line
    # shows up as a diff of the whole file.
    # Replaced whole, never truncated in place: `hook_deadline` can end the
    # process mid-write, and an emptied ignore file exposes what it hid.
    body = "\n".join([*lines, FILENAME]) + "\n"
    at = indexes.head(wiki.parent)
    fresh = ignore.with_name(f".gitignore.{os.getpid()}.tmp")
    fresh.write_text(body, encoding="utf-8", newline="\n")
    os.replace(fresh, ignore)
    indexes.record(wiki.parent, {indexes.HUSH_IGNORE: body.encode("utf-8")}, at)


def last_row(path: Path) -> dict | None:
    """The last line. The whole file is not read — this is a hook on every turn.

    Reading only the tail can cut the first line in half. Scanning backwards
    and taking the first line that parses steps over that fragment on its own.
    """

    if not path.exists():
        return None
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - TAIL))
        chunk = handle.read().decode("utf-8", errors="replace")
    for line in reversed(chunk.splitlines()):
        if not line.strip():
            continue
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def verdict(prompt: str, markers: Markers) -> str:
    """What this utterance says about the turn before it.

    Only `resume` looks at length. `이어서` inside a long instruction is not a
    request to resume, it is just an instruction, and census already drew that
    line at 120 characters. The same value is used here.

    A marker, not a verdict. Which of these is a false positive is for a
    person to see — scoring it here would be exactly the automatic judgement
    that makes a census untrustworthy.
    """

    if any(re.search(pattern, prompt) for pattern in markers.correction):
        return "교정"
    if len(prompt) < RESUME_MAX and any(
        re.search(pattern, prompt) for pattern in markers.resume
    ):
        return "재개요구"
    if any(re.search(pattern, prompt) for pattern in markers.partial):
        return "부분수행"
    return "ok"


def record(
    wiki: Path | None,
    prompt: str,
    injected: list[str],
    cost: int,
    session: str,
    **extra: object,
) -> str | None:
    """Record one turn, and score the previous line when it is the same session.

    `extra` lands in the row as given — `sent`, `full`, `tx`, `txp` and
    `reset` from `inject`. What each one means is written where it is made.

    Every failure is swallowed: one record is not worth stopping a session
    over — `craft/hooks-fail-open`. It is not swallowed silently, though. The
    exception's name comes back, and whether it reaches a screen is decided by
    whoever owns the stream. A library writing straight to someone else's
    stderr cannot know who pinned that stream's encoding.
    """

    if wiki is None:
        return None
    try:
        wiki.mkdir(parents=True, exist_ok=True)
        hush(wiki)
        path = path_for(wiki)
        row: dict[str, object] = {
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "session": session,
            "utterance": prompt[:KEEP],
            "chars": len(prompt),
            "injected": injected,
            "cost": cost,
            **extra,
        }
        previous = last_row(path)
        if session and previous and previous.get("session") == session:
            row["prev"] = verdict(prompt, Markers.load(DEFAULT_MARKERS))
        with path.open("a+b") as handle:
            # A row cut before its newline (`hook_deadline` exits mid-write)
            # is closed first, or this row would run onto it and break too.
            # ponytail: no lock across processes, so a row cut between this
            # check and the write still swallows this one; it reads as a reset,
            # one turn resends everything. A file lock if that ever shows up.
            # Appending mode writes at the end wherever the read left off.
            end = handle.seek(0, os.SEEK_END)
            torn = False
            if end:
                handle.seek(end - 1)
                torn = handle.read(1) != b"\n"
            handle.write((b"\n" if torn else b"") + (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception as error:  # noqa: BLE001
        return type(error).__name__
    return None


def session_rows(path: Path, session: str) -> list[dict]:
    """This session's rows, oldest first. The hook reads this on every turn.

    A line that does not contain the id as a substring is skipped without
    `json.loads` — a thousand rows cost a few milliseconds that way. If the
    file ever reaches tens of thousands of rows, read the tail instead.

    A broken line that may be this session's — a row the hook's deadline cut —
    drops the rows before it. It may have recorded a compact, so nothing older
    is trusted and the next turn sends everything; the rows written after it
    count again, so one cut row does not blind the session for good.
    """

    if not session or not path.exists():
        return []
    found = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if session not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                found = []
                continue
            if row.get("session") == session:
                found.append(row)
    return found


def rows(wiki: Path) -> list[dict]:
    """The reading side. Defined in two places, this format drifts in two places."""

    return read(path_for(wiki))


def read(path: Path) -> list[dict]:
    """`rows` for a file named directly — `trigger_audit` takes paths."""

    if not path.exists():
        return []
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found
