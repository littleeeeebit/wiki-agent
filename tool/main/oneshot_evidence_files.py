"""File boundaries shared by measurement and chapter evidence."""

import json
import math
import os
import stat
import subprocess
import tempfile

from common import process
from pathlib import Path

MAX_CLIPS, MAX_CLIP = 12, 64 * 1024 * 1024


def strict(text: str):
    """JSON whose numbers are numbers: `NaN`, `Infinity` or a float too large for one is `ValueError`, so a plan,
    a report and the screen built from them always serialize again."""

    def number(s: str) -> float:
        if not math.isfinite(v := float(s)):
            raise ValueError("유한한 수가 아닌 값이 있다")   # never the token itself: it may be a secret
        return v
    value = json.loads(text, parse_constant=number, parse_float=number)
    json.dumps(value, ensure_ascii=False).encode("utf-8")   # a lone surrogate escape is `UnicodeEncodeError`
    return value


def plain(p: Path, kind: int = stat.S_IFREG) -> bool:
    """`p` is a file (or, with `stat.S_IFDIR`, a folder) of its own: no symbolic link, junction or other reparse
    point, and a file with no second hard link. So nothing kept or served is a file the measurement did not write.
    Only a missing entry is "no": any other failed look (`OSError`) is raised, never taken for an absent file."""

    try:
        st = os.lstat(p)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return not getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT \
        and stat.S_IFMT(st.st_mode) == kind and (kind == stat.S_IFDIR or st.st_nlink == 1)


def staged(p: Path, write) -> None:
    """`p` only once `write` has written all of it beside, under a `.part` name: a failed write leaves no
    partial file there, and no `.part`."""

    part = p.with_name(p.name + ".part")
    try:
        write(part)
        os.replace(part, p)
    finally:
        part.unlink(missing_ok=True)


def written(p: Path, text: str) -> None:
    staged(p, lambda part: part.write_text(text, encoding="utf-8"))


def committed(path: Path, rev: str, name: str) -> bytes | None:
    """`name` as commit `rev` holds it, byte for byte, or `None` when it does not. Git writes into a file, not a
    pipe, as `specs.sh` does on Windows: a timeout never waits for a pipe a child of git still holds open."""

    with tempfile.TemporaryFile() as out:
        done = subprocess.run(["git", "show", f"{rev}:{name}"], cwd=path, stdout=out, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, timeout=60, **process.background_options())
        out.seek(0)
        return None if done.returncode else out.read()
