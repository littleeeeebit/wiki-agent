"""One best-effort observation before an unresponsive desktop job is closed."""

import ctypes as ct
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path, PureWindowsPath

from common import masked, process, process_identity
from . import oneshot_state
from .oneshot_chapter_engine import safe_file
from .oneshot_gate_failure import STARTUP_OBSERVATIONS


def _tasks(data, started):
    file = safe_file(data, oneshot_state.STATE)
    if not file or file.stat().st_mtime < started:
        return []
    state = json.loads(oneshot_state.snapshot_text(file, limit=1 << 20))
    return [t for t in state.get("tasks", []) if isinstance(t, dict) and t.get("state") in ("running", "failed")
            and isinstance(t.get("id"), str) and len(t["id"]) <= 80
            and re.fullmatch(r"[\w.-]+(?:[/:][\w.-]+)*", t["id"]) and not PureWindowsPath(t["id"]).drive
            and ".." not in t["id"] and type(t.get("progress")) is int and 0 <= t["progress"] < 2**63][:8]


def _sample(pid):
    home = Path(sys.executable).parent
    if not home.is_absolute():
        return []
    exe = safe_file(home, "Lib/site-packages/bin/py-spy.exe") or safe_file(home, "Scripts/py-spy.exe")
    if not exe:
        return []
    limit = 1 << 20
    with subprocess.Popen([str(exe), "dump", "--pid", str(pid), "--nonblocking", "--json"],
                          cwd=exe.parent, env={"SystemRoot": os.environ["SystemRoot"]}, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **process.background_options()) as proc:
        timer = threading.Timer(2, proc.kill)
        timer.start()
        try:
            raw = proc.stdout.read(limit + 1)
            if len(raw) <= limit and not proc.wait(timeout=1):
                return json.loads(raw)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
    return []


def _waits(pid, tids):
    """WCT with critical-section inspection only. Never request traversal into another process."""
    from ctypes import wintypes as w

    class Lock(ct.Structure):
        _fields_ = [("name", w.WCHAR * 128), ("timeout", ct.c_longlong), ("alertable", w.BOOL)]

    class Object(ct.Union):
        _fields_ = [("lock", Lock), ("thread", w.DWORD * 4)]

    class Node(ct.Structure):
        _fields_ = [("kind", w.DWORD), ("status", w.DWORD), ("obj", Object)]

    api = ct.WinDLL("advapi32")
    api.OpenThreadWaitChainSession.restype = w.HANDLE
    api.GetThreadWaitChain.argtypes = (w.HANDLE, ct.c_size_t, w.DWORD, w.DWORD, ct.POINTER(w.DWORD),
                                      ct.POINTER(Node), ct.POINTER(w.BOOL))
    api.CloseThreadWaitChainSession.argtypes = (w.HANDLE,)
    session = api.OpenThreadWaitChainSession(0, None)
    if not session:
        return
    try:
        for tid in tids:
            nodes, count, cycle = (Node * 16)(), w.DWORD(16), w.BOOL()
            if not api.GetThreadWaitChain(session, 0, 0, tid, ct.byref(count), nodes, ct.byref(cycle)):
                continue
            if (count.value >= 3 and [n.kind for n in nodes[:3]] == [8, 1, 8]
                    and nodes[0].obj.thread[:2] == [pid, tid]):
                yield tid, nodes[2].obj.thread[0], nodes[2].obj.thread[1]
    finally:
        api.CloseThreadWaitChainSession(session)


def _frame(frame, file):
    name, line = frame.get("name"), frame.get("line")
    if (re.fullmatch(r"[\w.-]{1,72}", file) and isinstance(name, str) and re.fullmatch(r"[\w.<>]{1,64}", name)
            and type(line) is int and 0 < line < 10**7):
        return f"{file}:{line} {name}"
    return ""


def _location(frames, roots):
    """Prefer the nearest source under a launch root, then a relative caller, then the first visible frame."""
    first = caller = ""
    rank = 2
    for frame in frames:
        file = PureWindowsPath(frame.get("filename") or "")
        if not (location := _frame(frame, file.name)):
            continue
        first = first or location
        if any(p.lower() in ("..", ".venv", "site-packages") for p in file.parts):
            continue
        if any(file.is_relative_to(root) for root in roots):
            rank, caller = 0, location
            break
        if not caller and not file.anchor and len(file.parts) > 1:
            rank, caller = 1, location
    return rank, f"{first} via {caller}" if caller and caller != first else first


def _stack(job, tasks, roots):
    wanted = {t["pid"] for t in tasks if t["state"] == "running" and type(t.get("pid")) is int}
    members = sorted(job.members(), key=lambda m: (
        m["pid"] not in wanted, not PureWindowsPath(m["exe"]).name.startswith("python")))
    for member in members[:16]:
        pid = member["pid"]
        if not process_identity.same(member, process_identity.identity(pid, tree={})):
            continue
        sample = _sample(pid)
        if not process_identity.same(member, process_identity.identity(pid, tree={})):
            return ""
        stacks = {t["os_thread_id"]: t["frames"][:128] for t in sample[:64]
                  if t.get("pid") == pid and type(t.get("os_thread_id")) is int and 0 < t["os_thread_id"] < 2**32
                  and t.get("frames")}
        try:
            waits = _waits(pid, stacks)
            edge = next(((a, b) for a, process_id, b in waits if process_id == pid and b and b != a), None)
        except (AttributeError, OSError):
            edge = None
        locations = {tid: _location(frames, roots) for tid, frames in stacks.items()}
        if edge:
            waiter, owner = edge
            waiting = locations[waiter][1] or "?"
            held = locations.get(owner, (None, ""))[1] or "?"
            return f"thread {waiter} {waiting} waits on critical section held by thread {owner} {held}"
        ranked = sorted(locations.items(), key=lambda item: item[1][0])
        lines = [f"thread {tid} {where}" for tid, (_, where) in ranked if where]
        return "sampled frames: " + " | ".join(lines[:4]) if lines else ""
    return ""


def observe(data, started, job, roots, hide):
    tasks, lines = [], []
    try:
        tasks = _tasks(data, started)
        lines = [f"{t['id']} {t['state']} progress={t['progress']}" for t in tasks[:3]]
    except Exception:
        pass  # Partial state must not displace the original timeout.
    try:
        if sys.platform == "win32" and (stack := _stack(job, tasks, roots)):
            lines.append(stack)
    except Exception:
        pass  # Inspection is optional and its errors can contain private paths.
    return STARTUP_OBSERVATIONS + masked(" | ".join(lines), hide)[:1000] if lines else ""
