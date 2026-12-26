"""Only reclaim private scratch space whose owner demonstrably exited."""

import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

import desktop_session
import native_process
from common import process
from common.build_cache import linked
from common.tree_cleanup import remove_tree

OWNER = ".wiki-owner.json"
LEGACY = ("wiki-agy-policy-", "wiki-agy-tools-", "wiki-agy-history-", "wiki-agent-gate-")
START = time.time()


def stamp_owner(folder: Path, kind: str):
    pid = os.getpid()
    owner = native_process.identity(pid) if os.name == "nt" else {"pid": pid, "created": START}
    record = dict(pid=pid, owner=owner, created_at=time.time(), kind=kind)
    with (folder / OWNER).open("x", encoding="utf-8") as marker:
        json.dump(record, marker)


def exited(record):
    owner = record.get("owner")
    if not isinstance(owner, dict):
        return False
    pid = owner.get("pid")
    if type(pid) is not int or pid <= 0 or pid != record.get("pid") or not owner.get("created"):
        return False
    if os.name == "nt":
        if type(owner["created"]) is not int or not isinstance(owner.get("exe"), str) or not owner["exe"]:
            return False
        return desktop_session.exited(owner) is True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def old(folder, cutoff):
    if linked(folder) or folder.stat().st_mtime > cutoff:
        return False
    return not folder.is_dir() or all(old(p, cutoff) for p in folder.iterdir())


def abandoned(folder, cutoff):
    marker = folder / OWNER
    if linked(marker):
        return False
    if marker.exists():
        if not marker.is_file() or marker.stat().st_size > 16384:
            return False
        record = json.loads(marker.read_text(encoding="utf-8"))
        return isinstance(record, dict) and exited(record)
    return folder.name.startswith(LEGACY) and old(folder, cutoff)


def cleanup(folder):
    with suppress(OSError):
        if folder.is_dir() and not linked(folder):
            remove_tree(folder)


def reclaim_stale(parent: Path, prefixes: tuple[str, ...], *, legacy_max_age_seconds: float = 21600) -> int:
    count = 0
    cutoff = time.time() - legacy_max_age_seconds
    if linked(parent):
        return 0
    with suppress(OSError):
        for folder in parent.iterdir():
            if not folder.name.startswith(prefixes):
                continue
            with suppress(OSError, ValueError, TypeError, OverflowError, RecursionError):
                if not linked(folder) and folder.is_dir():
                    pinned = folder.stat()
                    if abandoned(folder, cutoff) and not linked(folder) and os.path.samestat(pinned, folder.stat()):
                        remove_tree(folder)
                        count += 1
    return count


def startup():
    roots = {Path(tempfile.gettempdir()), Path(os.environ.get("TEMP") or tempfile.gettempdir())}
    if os.name == "nt" and os.getenv("LOCALAPPDATA"):
        roots.add(Path(os.environ["LOCALAPPDATA"]) / "Temp")
    for root in roots:
        if not linked(root):
            reclaim_stale(root, LEGACY)
            reclaim_stale(root / "wiki-agent-gate", ("run-", *LEGACY))


class GateJobs(list):
    """Setup services outlive their gate until verification closes the job handles."""

    def __init__(self):
        super().__init__()
        self.scratch = []

    def close(self):
        for job in self:
            process.terminated(job)
        for folder in self.scratch:
            cleanup(folder)


@contextmanager
def gate(env, jobs):
    root = Path(env.get("TEMP") or tempfile.gettempdir()) / "wiki-agent-gate"
    if linked(root):
        raise OSError(f"linked gate scratch: {root}")
    folder = root / f"run-{os.getpid()}-{uuid.uuid4().hex}"
    folder.mkdir(parents=True)
    try:
        stamp_owner(folder, "gate")
        env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(folder)
        yield
    finally:
        if isinstance(jobs, GateJobs) and jobs:
            jobs.scratch.append(folder)
        else:
            cleanup(folder)
