"""The real account vault stays consistent across processes and unrelated target names."""

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from common.process import background_options
from main import credential_store, oneshot_needs, release


def test_a_busy_vault_never_reaches_the_native_api(tmp_path, monkeypatch):
    monkeypatch.setattr(credential_store.owner_data, "known", lambda _: tmp_path)
    monkeypatch.setattr(credential_store, "LOCK_SECONDS", 0)
    monkeypatch.setattr(credential_store, "_advapi", lambda: (ctypes, object()))
    with credential_store.credentials():
        for action in (lambda: release.secret_read("test"), lambda: release.secret_write("test", "value"),
                       lambda: release.secret_delete("test")):
            with pytest.raises(OSError, match="다른 요청"):
                action()
        assert oneshot_needs.kept("test") == []


def test_an_unknown_account_profile_never_uses_an_environment_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(credential_store.owner_data, "known", lambda _: None)
    monkeypatch.setattr(credential_store, "_advapi", lambda: (ctypes, object()))
    with pytest.raises(OSError, match="실제 사용자 폴더"):
        release.secret_write("test", "value")
    assert not (tmp_path / "wiki-agent-data").exists()


@pytest.mark.skipif(os.name != "nt", reason="Credential Manager is Windows only")
def test_redirected_appdata_cannot_split_the_account_vault_lock(tmp_path):
    script = """import sys
sys.path.insert(0, sys.argv[1])
from main import credential_store as store
store._advapi = lambda: (None, None)
store.LOCK_SECONDS = int(sys.argv[2])
try:
    with store.credentials():
        print('entered')
except OSError as error:
    assert '다른 요청' in str(error)
    print('blocked')
"""
    def run(where, *, wait=0):
        result = subprocess.run([sys.executable, "-c", script, str(Path(__file__).parent), str(wait)], capture_output=True,
                                text=True, encoding="utf-8", timeout=30 + wait,
                                env={**os.environ, "LOCALAPPDATA": str(tmp_path / where)}, **background_options())
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    with credential_store.credentials():   # holds only the lock; no native credential operation
        assert run("first") == run("second") == "blocked"
    # Another worker can acquire the account lock between our release and the child's first attempt.
    assert run("second", wait=credential_store.LOCK_SECONDS) == "entered"


@pytest.mark.skipif(os.name != "nt", reason="Credential Manager is Windows only")
def test_parallel_vault_access_preserves_every_write_and_removal():
    script = """import sys, uuid
sys.path.insert(0, sys.argv[1])
from main import oneshot_needs as needs, release
repo = sys.argv[2]
key = needs.name(repo, 'SERVICE_KEY')
try:
    for step in range(50):
        value = 'disposable-' + uuid.uuid4().hex
        release.secret_write(key, value)
        assert release.secret_read(key) == value, 'a successful write was lost'
        assert needs.kept(repo) == ['SERVICE_KEY'], 'the written target was not listed'
        assert release.secret_delete(key), 'a written target was not deleted'
        assert release.secret_read(key) is None, 'a deleted target reappeared'
finally:
    release.secret_delete(key)
"""
    repos = [f"test-vault-{uuid.uuid4().hex}" for _ in range(4)]
    children = []
    try:
        for repo in repos:
            children.append(subprocess.Popen([sys.executable, "-c", script, str(Path(__file__).parent), repo],
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                             encoding="utf-8", **background_options()))
        for child in children:
            out, err = child.communicate(timeout=120)
            assert child.returncode == 0, out + err
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
        for repo in repos:
            release.secret_delete(oneshot_needs.name(repo, "SERVICE_KEY"))
