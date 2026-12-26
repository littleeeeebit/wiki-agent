"""Regression tests for Antigravity ACL lease recovery and worktree teardown coupling."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def _launch_sid() -> str:
    return "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))


def _snapshot(manager, path):
    with manager.win.handle(path) as handle:
        return manager.win.snapshot(handle)


@pytest.fixture
def acl_fixture():
    if os.name != "nt":
        pytest.skip("Windows ACL lease tests require Windows")
    from agent.antigravity_windows import Leases

    base = Path(tempfile.mkdtemp(prefix="wiki-agy-acl-rec-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp"))
    manager = Leases(base / "journal")
    with manager.win.locked(manager.mutex + "-test-fixture", timeout_ms=0xFFFFFFFF):
        try:
            yield manager, base
        finally:
            if manager.file.exists():
                for lease in list(manager.read()["leases"]):
                    manager.release(lease, retired=True)
                assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
            shutil.rmtree(base)


@pytest.mark.parametrize("recreate", [False, True])
def test_acl_release_restores_remaining_objects_when_target_deleted_or_recreated(acl_fixture, recreate):
    from agent.antigravity_windows import ALL

    manager, base = acl_fixture
    worktree = base / "oneshot-fix-s1-1"
    sibling = base / "other-checkout"
    worktree.mkdir()
    sibling.mkdir()
    sibling_before = _snapshot(manager, sibling)
    base_before = _snapshot(manager, base)

    sid = _launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (job_name, _):
        lease = manager.acquire(sid, job_name, [(sibling, ALL, True), (worktree, ALL, True)], token=token)
        worktree.rmdir()
        replacement_before = None
        if recreate:
            worktree.mkdir()
            replacement_before = _snapshot(manager, worktree)

        manager.release(lease, retired=True)

    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
    assert _snapshot(manager, sibling) == sibling_before
    assert _snapshot(manager, base) == base_before
    if recreate:
        assert _snapshot(manager, worktree) == replacement_before


def test_acl_release_restores_moved_object_by_file_id_without_touching_replacement(acl_fixture):
    from agent.antigravity_windows import ALL

    manager, base = acl_fixture
    worktree = base / "oneshot-initial"
    moved = base / "oneshot-moved"
    worktree.mkdir()
    original_before = _snapshot(manager, worktree)
    base_before = _snapshot(manager, base)

    sid = _launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (job_name, _):
        lease = manager.acquire(sid, job_name, [(worktree, ALL, True)], token=token)
        worktree.rename(moved)
        worktree.mkdir()
        replacement_before = _snapshot(manager, worktree)

        manager.release(lease, retired=True)

    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
    assert _snapshot(manager, moved) == original_before
    assert _snapshot(manager, worktree) == replacement_before
    assert _snapshot(manager, base) == base_before


def test_acl_live_deleted_target_fails_closed_until_retired_and_replacement_still_blocks(acl_fixture):
    from agent.antigravity_windows import ALL, RecoveryError

    manager, base = acl_fixture
    deleted_tree = base / "oneshot-fix-s1-1"
    other_repo = base / "video-translate-overlay-2"
    deleted_tree.mkdir()
    other_repo.mkdir()
    other_before = _snapshot(manager, other_repo)

    sid1, sid2 = _launch_sid(), _launch_sid()
    with ExitStack() as stack:
        token1 = stack.enter_context(manager.win.restricted_token(sid1))
        job1, _ = stack.enter_context(manager.win.lifetime())
        lease1 = manager.acquire(sid1, job1, [(deleted_tree, ALL, True)], token=token1)
        try:
            # While the lease is still live, a vanished target fails closed.
            deleted_tree.rmdir()
            with pytest.raises(FileNotFoundError):
                manager.recover()

            # Recreating the path while lease1 is still live fails closed as replaced.
            deleted_tree.mkdir()
            with pytest.raises(RecoveryError, match="replaced"):
                manager.recover()
        finally:
            # Once retired, release verifies the original NTFS File ID was deleted, leaves the
            # replacement untouched, restores all other objects, and unblocks unrelated launches.
            manager.release(lease1, retired=True)

        token2 = stack.enter_context(manager.win.restricted_token(sid2))
        job2, _ = stack.enter_context(manager.win.lifetime())
        lease2 = manager.acquire(sid2, job2, [(other_repo, ALL, True)], token=token2)
        manager.release(lease2, retired=True)
        assert _snapshot(manager, other_repo) == other_before

    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}


def test_acl_dead_process_recovery_self_heals_deleted_worktree_lease(acl_fixture):
    from agent.antigravity_windows import ALL

    manager, base = acl_fixture
    worktree = base / "oneshot-fix-s1-1"
    sibling = base / "other-checkout"
    worktree.mkdir()
    sibling.mkdir()
    sibling_before = _snapshot(manager, sibling)
    base_before = _snapshot(manager, base)

    sid = _launch_sid()
    with manager.win.restricted_token(sid) as token, manager.win.lifetime() as (job_name, _):
        lease = manager.acquire(sid, job_name, [(sibling, ALL, True), (worktree, ALL, True)], token=token)
        # Simulate the owning server dying while the worktree was already deleted.
        worktree.rmdir()
        with manager.locked():
            data = manager.read()
            data["leases"][lease]["created"] = 1  # dead/mismatched process stamp
            manager.save(data)

        manager.recover()

    assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
    assert _snapshot(manager, sibling) == sibling_before
    assert _snapshot(manager, base) == base_before


def test_retire_stale_agy_closes_only_idle_sessions_with_missing_paths(tmp_path):
    from agent import chat_session

    missing_repo = tmp_path / "gone"
    existing_repo = tmp_path / "alive"
    existing_repo.mkdir()
    missing_ver = tmp_path / "gone-ver"
    closed = []

    def make_fake(name, repo, *, verification=None, busy=False):
        lock = threading.Lock()
        if busy:
            lock.acquire()

        class FakeChat:
            def __init__(self):
                self.repo = repo
                self.verification = verification
                self._agy_stack = object()
                self._turn = lock

            def close(self):
                self._agy_stack = None
                closed.append(name)

        return FakeChat()

    c_missing = make_fake("missing", missing_repo)
    c_missing_ver = make_fake("missing_ver", existing_repo, verification=missing_ver)
    c_busy = make_fake("busy", missing_repo, busy=True)
    c_alive = make_fake("alive", existing_repo)
    c_self = make_fake("self", missing_repo)

    with chat_session._live_lock:
        for obj in (c_missing, c_missing_ver, c_busy, c_alive, c_self):
            chat_session._live.add(obj)
    try:
        chat_session.retire_stale_agy(exclude=c_self)
        assert set(closed) == {"missing", "missing_ver"}
        assert c_busy._agy_stack is not None
        assert c_alive._agy_stack is not None
        assert c_self._agy_stack is not None
    finally:
        c_busy._turn.release()
        with chat_session._live_lock:
            for obj in (c_missing, c_missing_ver, c_busy, c_alive, c_self):
                chat_session._live.discard(obj)


def test_work_forget_matches_case_and_descendants(tmp_path):
    from main import work

    parent = tmp_path / "Repo-Worktrees"
    child = parent / "Oneshot-Fix-S1-1"
    sibling = tmp_path / "Other-Worktrees" / "task-1"
    child.mkdir(parents=True)
    sibling.mkdir(parents=True)

    closed = []
    child_chat = SimpleNamespace(close=lambda: closed.append("child"))
    sibling_chat = SimpleNamespace(close=lambda: closed.append("sibling"))

    with work._lock:
        work._sessions[str(child)] = child_chat
        work._sessions[str(sibling)] = sibling_chat
    try:
        # Case-altered path on Windows or parent directory still matches and closes child only.
        target = Path(str(child).lower()) if os.name == "nt" else child
        work.forget(target)
        assert closed == ["child"]
        assert str(child) not in work._sessions
        assert str(sibling) in work._sessions

        work.forget(sibling.parent)
        assert closed == ["child", "sibling"]
        assert str(sibling) not in work._sessions
    finally:
        with work._lock:
            work._sessions.pop(str(child), None)
            work._sessions.pop(str(sibling), None)


def test_drop_worktree_closes_sessions_and_cells_before_git_remove(tmp_path):
    from main import loop, oneshot_build, specs, work

    repo = tmp_path / "repo"
    tree = tmp_path / "repo-worktrees" / "oneshot-fix-s1-1"
    repo.mkdir()
    tree.mkdir(parents=True)
    (tree / ".git").touch()

    events = []
    fake_work_chat = SimpleNamespace(close=lambda: events.append("close-work"))
    fake_cell = SimpleNamespace(repo=tree, verification=None, close=lambda: events.append("close-cell"))

    def fake_sh(cmd, cwd, timeout=60):
        events.append(("git", cmd[:3]))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with work._lock:
        work._sessions[str(tree)] = fake_work_chat
    with loop._lock:
        loop._cells[("repo", 99)] = fake_cell
    try:
        with patch.object(specs, "sh", fake_sh):
            notes = oneshot_build._drop_worktree(repo, {"worktree": str(tree)})
        assert notes == []
        assert events[:2] == ["close-work", "close-cell"]
        assert events[2][1][:2] == ["git", "-c"]
        assert ("git", ["git", "worktree", "remove"]) in events[3:]
        assert str(tree) not in work._sessions
        assert ("repo", 99) not in loop._cells
    finally:
        with work._lock:
            work._sessions.pop(str(tree), None)
        with loop._lock:
            loop._cells.pop(("repo", 99), None)


def test_oneshot_turn_settle_closes_agy_worker_once_and_keeps_session_id():
    from main import oneshot, oneshot_build

    closed = []

    class FakeAgyChat:
        id = "c1"
        is_agy = True
        session_id = "agy-sess-123"
        settled = None

        def close(self):
            closed.append(self.session_id)

    chat = FakeAgyChat()
    with patch.object(oneshot, "heartbeat", lambda *a, **k: None):
        turn = oneshot_build.Turn(chat, "budget", "build", False)
    try:
        turn.settle()
        turn.settle()
        assert closed == ["agy-sess-123"]
        assert chat.session_id == "agy-sess-123"
    finally:
        turn.ended.set()
        oneshot_build.Turn.alive.discard(turn.token)


def test_loop_cleared_forgets_session_even_when_worktree_already_deleted(tmp_path):
    from main import loop, specs, work

    repo = tmp_path / "repo"
    repo.mkdir()
    gone_tree = tmp_path / "repo-worktrees" / "gone-task"
    closed = []
    with work._lock:
        work._sessions[str(gone_tree)] = SimpleNamespace(close=lambda: closed.append("work"))
    with loop._lock:
        loop._cells[("repo", 77)] = SimpleNamespace(repo=gone_tree, verification=None,
                                                    close=lambda: closed.append("cell"))
    try:
        fake_list = subprocess.CompletedProcess([], 0, f"worktree {repo}\0", "")
        with patch.object(specs, "sh", lambda *a, **k: fake_list):
            msg = loop.cleared(repo, gone_tree)
        assert msg == "작업트리는 이미 없다"
        assert closed == ["work", "cell"]
        assert str(gone_tree) not in work._sessions
        assert ("repo", 77) not in loop._cells
    finally:
        with work._lock:
            work._sessions.pop(str(gone_tree), None)
        with loop._lock:
            loop._cells.pop(("repo", 77), None)


def test_query_forget_repo_closes_matching_chat_sessions(tmp_path):
    from main import query

    repo = tmp_path / "frameweave-studio"
    other = tmp_path / "video-translate-overlay-2"
    repo.mkdir()
    other.mkdir()
    closed = []

    with query._lock:
        query._sessions[("frameweave-studio", "next")] = SimpleNamespace(repo=repo, close=lambda: closed.append("fw"))
        query._sessions[("video-translate-overlay-2", "next")] = SimpleNamespace(repo=other, close=lambda: closed.append("vto"))
    try:
        query.forget_repo(repo)
        assert closed == ["fw"]
        assert ("frameweave-studio", "next") not in query._sessions
        assert ("video-translate-overlay-2", "next") in query._sessions
    finally:
        with query._lock:
            query._sessions.pop(("frameweave-studio", "next"), None)
            query._sessions.pop(("video-translate-overlay-2", "next"), None)
