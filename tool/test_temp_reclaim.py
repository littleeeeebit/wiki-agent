"""Process identity, gate lifetime and private coding cache ownership."""

import json
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

import pytest

import desktop_session
import native_process

from agent import antigravity_coding as coding
from common import temp_reclaim as scratch


@pytest.mark.parametrize("dead", [False, None, True])
def test_only_proven_exit_reclaims(tmp_path, monkeypatch, dead):
    folder = tmp_path / "run-123"
    folder.mkdir()
    scratch.stamp_owner(folder, "gate")
    if os.name == "nt":
        monkeypatch.setattr(scratch.process_identity, "exited", lambda owner: dead)
    else:
        def probe(*args):
            if dead:
                raise ProcessLookupError
            if dead is None:
                raise PermissionError
        monkeypatch.setattr(os, "kill", probe)
    assert scratch.reclaim_stale(tmp_path, ("run-",)) == int(dead is True)
    assert folder.exists() == (dead is not True)


@pytest.mark.parametrize("kind", ["tools", "history", "coding"])
def test_coding_scratch_stamps_owner_and_retires_through_long_path_cleanup(tmp_path, monkeypatch, kind):
    calls = []
    remove = scratch.remove_tree
    monkeypatch.setattr(scratch, "remove_tree", lambda path: calls.append(path) or remove(path))
    with coding.Scratch(kind, tmp_path) as name:
        path = Path(name)
        assert path.name.startswith(scratch.LEGACY)
        record = json.loads((path / scratch.OWNER).read_text(encoding="utf-8"))
        assert record["pid"] == os.getpid() and record["kind"] == kind
        assert not scratch.reclaim_stale(tmp_path, scratch.LEGACY)
    assert calls == [path] and not path.exists()
    path.mkdir()
    os.utime(path, (1, 1))
    assert scratch.reclaim_stale(tmp_path, scratch.LEGACY) == 1


def test_legacy_grace_and_unreadable_marker(tmp_path):
    for name in ("wiki-agy-tools-old", "wiki-agy-tools-active", "wiki-agy-tools-unknown", "other"):
        folder = tmp_path / name
        folder.mkdir()
        if name.endswith("active"):
            (folder / "recent").touch()
        if name.endswith("unknown"):
            (folder / scratch.OWNER).write_text("{", encoding="utf-8")
        os.utime(folder, (1, 1))
    assert scratch.reclaim_stale(tmp_path, ("wiki-agy-tools-", "other")) == 1
    assert not (tmp_path / "wiki-agy-tools-old").exists()


def test_gate_cleanup_on_error_and_service_shutdown(tmp_path, monkeypatch):
    env = {"TEMP": str(tmp_path)}
    with pytest.raises(RuntimeError), scratch.gate(env, None):
        first = Path(env["TEMP"])
        assert (first / scratch.OWNER).is_file()
        raise RuntimeError
    assert not first.exists()
    jobs = scratch.GateJobs()
    env["TEMP"] = str(tmp_path)
    with scratch.gate(env, jobs):
        jobs.append(7)
        second = Path(env["TEMP"])
    assert first != second and second.is_dir()
    stopped = []
    monkeypatch.setattr(scratch.process, "terminated", lambda job: stopped.append((job, second.is_dir())))
    jobs.close()
    assert not second.exists() and stopped == [(7, True)]


def test_toolchain_readers_survive_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(coding, "_prepared", None)
    old = tempfile.TemporaryDirectory(dir=tmp_path)
    with tempfile.TemporaryDirectory(dir=tmp_path) as name, ExitStack() as other:
        with ExitStack() as reader:
            coding._replace_tools(("old", old), reader)
            coding._replace_tools(("new", name), other)
            assert Path(old.name).exists()
        assert not Path(old.name).exists()


def test_history_replacement_does_not_copy_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(coding, "_history", None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / "Temp").mkdir()
    head = "1"

    def invoke(args):
        if args[0] == "clone":
            Path(args[-1]).mkdir()
            (Path(args[-1]) / "HEAD").write_text(head, encoding="utf-8")
        return head

    coding._copy_history(tmp_path, tmp_path / "one", invoke)
    old = coding._history[2]
    head = "2"
    coding._copy_history(tmp_path, tmp_path / "two", invoke)
    assert not Path(old.name).exists()
    assert not (tmp_path / "two" / scratch.OWNER).exists()
    assert (tmp_path / "two/HEAD").read_text() == head
    coding._history[2].cleanup()

@pytest.mark.skipif(os.name != "nt", reason="Windows process handles")
def test_native_identity_and_desktop_exit_still_protect_live_gate(tmp_path):
    folder = tmp_path / "run-child"
    folder.mkdir()
    command = ("import os,sys; from pathlib import Path; from common.temp_reclaim import stamp_owner; "
               "stamp_owner(Path(sys.argv[1]), 'gate'); print(os.getpid(), flush=True); sys.stdin.readline()")
    with subprocess.Popen([sys.executable, "-c", command, str(folder)], cwd=Path(__file__).parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert int(child.stdout.readline()) == child.pid
            owner = json.loads((folder / scratch.OWNER).read_text(encoding="utf-8"))["owner"]
            assert native_process.same(owner, native_process.identity(child.pid))
            assert desktop_session.exited(owner) is False
            assert scratch.reclaim_stale(tmp_path, ("run-",)) == 0
        finally:
            child.communicate(timeout=10)
    assert desktop_session.exited(owner) is True
    assert scratch.reclaim_stale(tmp_path, ("run-",)) == 1
