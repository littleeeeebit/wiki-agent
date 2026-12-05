"""Disposable Windows fixtures shared by worker and lease tests."""

import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

import apply
from agent import antigravity


@pytest.fixture(name="acl_fixture")
def owned_acl_fixture():
    if os.name != "nt":
        pytest.skip("Windows file security and restricted tokens")
    from agent.antigravity_windows import Leases
    base = Path(tempfile.mkdtemp(prefix="wiki-agy-acl-test-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp"))
    manager = Leases(base / "journal")
    try:
        yield manager, base
    finally:
        if manager.file.exists():
            for lease in list(manager.read()["leases"]):
                manager.release(lease, retired=True)
            assert manager.read() == {"version": 1, "leases": {}, "objects": {}}
        assert base.resolve() == base
        assert base.resolve().parent == (Path(os.environ["LOCALAPPDATA"]) / "Temp").resolve()
        assert base.name.startswith("wiki-agy-acl-test-")
        shutil.rmtree(base)


def launch_sid():
    return "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))


def wired(repo):
    settings = {"unrelated": {"enabled": False}}
    apply.configure(settings, repo, None, sys.executable, "agy")
    path = repo / antigravity.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return settings
