"""The program's own log files, for the next build note (plan 15b, "The logs, for the next note").

Under the measurement's data folder, the files whose names end `.log`, `.txt` or `.jsonl`: each one's identity
(volume serial and file index) and size recorded at the start (`at_start`); at the end (`kept`), a file with the same
identity under the same name and at least that size keeps only the bytes after it, one that shrank was truncated and
is kept whole, and one with a new identity was created or replaced and is kept whole. A file whose identity was at
the start under another name was rotated away and is not kept. Newest first, up to `LIMIT` bytes in all, masked as
the output is. A reparse point, a file with a second link, and a name that shows a secret are not copied.

The copies go to `%TEMP%\\wiki-agent-oneshot\\<repo>\\<trial or measurement>-<n>-<start>\\`, which the build can
read; the note names them, and they are removed when a build turn after that note ends checked (`removed`). The
measurement keeps its own copy in its folder (`program-logs`), which nothing removes.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from common import masked

from .oneshot_kept import plain, removed as gone, spelled, staged

NAMES = (".log", ".txt", ".jsonl")
SECRETISH = re.compile(r"token|secret|cred|key|auth|cookie|session", re.I)   # a state file that may hold one
LIMIT = 5 * 1024 * 1024


def root(repo: str) -> Path:
    return Path(tempfile.gettempdir()) / "wiki-agent-oneshot" / repo


def _files(data: Path):
    """(relative name, stat) of each log file under `data`, never through a linked folder."""

    if not plain(data, stat.S_IFDIR):
        return
    for top, dirs, names in os.walk(data):
        dirs[:] = [d for d in dirs if plain(Path(top) / d, stat.S_IFDIR)]
        for name in names:   # a state file at the top too: a failure the program kept only there (12-02)
            if name.lower().endswith(NAMES) or Path(top) == data and name.lower().endswith(".json") \
                    and not SECRETISH.search(name):
                p = Path(top) / name
                yield p.relative_to(data).as_posix(), p, os.lstat(p)


def at_start(data: Path) -> dict[str, list[int]]:
    """Each log file's identity and size now, by its name under `data`."""

    try:
        return {rel: [st.st_dev, st.st_ino, st.st_size] for rel, _, st in _files(data)}
    except OSError:
        return {}   # nothing to cut by: every file found at the end is kept whole


def kept(data: Path, start: dict[str, list[int]], hide: dict[str, str], into: Path) -> list[str]:
    """The log files written during the measurement, copied into `into`, masked; the lines that name them, and
    each file not copied with why."""

    hide = spelled(hide)
    was = {(dev, ino): (rel, size) for rel, (dev, ino, size) in start.items()}
    found, said = [], []
    try:
        for rel, p, st in _files(data):
            if masked(rel, hide) != rel:
                continue   # its name shows a secret: never shown, not even as refused
            if not plain(p):
                said.append(f"- `{rel}`: a link or a file with a second link, not copied")
                continue
            before = was.get((st.st_dev, st.st_ino))
            if before is not None and before[0] != rel:
                continue   # rotated away under another name: its identity is not new
            cut = before[1] if before is not None and st.st_size >= before[1] else 0
            if st.st_size > cut:
                found.append((st.st_mtime, rel, p, cut))
    except OSError as exc:
        said.append(f"- the data folder could not be read whole ({type(exc).__name__})")
    left = LIMIT
    for _, rel, p, cut in sorted(found, reverse=True):   # newest first
        if left <= 0:
            said.append(f"- `{rel}`: past the {LIMIT // (1024 * 1024)} MB of logs kept, not copied")
            continue
        try:
            with open(p, "rb") as f:
                f.seek(cut)
                text = masked(f.read(left).decode("utf-8", "replace"), hide)
            target, body = into / rel, text.encode("utf-8")
            target.parent.mkdir(parents=True, exist_ok=True)
            staged(target, lambda part, body=body: part.write_bytes(body))   # its line endings as the program wrote
            left -= len(body)
            said.append(f"- `{target}`" + (f": only what was written after its first {cut} bytes" if cut else ""))
        except OSError as exc:
            said.append(f"- `{rel}`: could not be copied ({type(exc).__name__})")
    return said


def measured(data: Path, start: dict[str, list[int]], hide: dict[str, str], repo: str, record: dict,
             out: Path) -> list[str]:
    """`kept` for a measurement: the build's copy, removed when its turn ends, and the measurement's own in `out`
    (`program-logs`), which stays with its record."""

    lines = kept(data, start, hide, copies := root(repo) / f"measurement-{record['n']}-{int(record['ts'])}")
    try:
        if copies.is_dir() and out.is_dir():
            shutil.copytree(copies, out / "program-logs", dirs_exist_ok=True)
    except OSError as exc:   # the build's copy still stands
        lines.append(f"- the measurement's own copy failed ({type(exc).__name__})")
    return lines


def note(lines: list[str]) -> str:
    """The note's paragraph naming the copies, or empty."""

    return ("The program's own log files from that measurement, masked, are copied here for you to read; they are "
            "removed when this turn ends:\n" + "\n".join(lines)) if lines else ""


def removed(repo: str) -> None:
    """Every copy named to the build so far, removed: called when a build turn ends checked, which took its note.
    ponytail: removes every copy of the repo, not only the note's; a note is only ever waiting while no build
    turn runs, so none is lost."""

    gone(root(repo))
