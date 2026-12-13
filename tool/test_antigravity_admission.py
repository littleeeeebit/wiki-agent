"""Publisher checks, debug admission and ACP startup deadlines."""

from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent import antigravity_acp as acp, antigravity_trust as trust, antigravity_worker as worker
from agent.antigravity_winapi import Windows


@pytest.mark.skipif(os.name != "nt", reason="Windows Authenticode")
def test_reject_unsigned_and_catalog_only_images(tmp_path, monkeypatch):
    signer = Mock(return_value=True)
    monkeypatch.setattr(trust, "_google_signer", signer)
    unsigned = tmp_path / "unsigned.exe"
    unsigned.write_bytes(b"unsigned")
    win = Windows()
    for path in (unsigned, Path(os.environ["SystemRoot"]) / "System32/cmd.exe"):
        with pytest.raises(ValueError, match="서명이 유효하지 않습니다"), win.verified_image(path):
            pytest.fail("Untrusted image admitted")
    signer.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Windows Authenticode")
def test_reject_trusted_embedded_non_google_signer(monkeypatch):
    dll, _ = trust._libraries()
    verify, signer = dll.WinVerifyTrust, trust._google_signer
    checks = []

    def record_verify(hwnd, action, data):
        assert hwnd.value == trust.w.HWND(-1).value
        status = verify(hwnd, action, data)
        checks.append((data._obj.action, status))
        return status

    def record_signer(state):
        checks.append(("publisher", signer(state)))
        return checks[-1][1]

    monkeypatch.setattr(dll, "WinVerifyTrust", record_verify)
    monkeypatch.setattr(trust, "_google_signer", record_signer)
    path = Path(os.environ["SystemRoot"]) / "explorer.exe"
    with pytest.raises(ValueError, match="서명이 유효하지 않습니다"), Windows().verified_image(path):
        pytest.fail("Microsoft publisher admitted")
    assert checks[-3:] == [(1, 0), ("publisher", False), (2, 0)]


@pytest.mark.skipif(os.name != "nt", reason="Windows Authenticode")
def test_installed_image():
    path = shutil.which("agy.exe")
    if not path:
        pytest.skip("Antigravity CLI is not installed")
    start = time.monotonic()
    with Windows().verified_image(path):
        assert time.monotonic() - start < 10


@pytest.mark.skipif(os.name != "nt", reason="Windows trust fallback")
@pytest.mark.parametrize("status", [0x800B010A, 0x800B010E, 0x80092012, 0x80092013, 0x800B010C, 0x80096010])
def test_only_chain_and_revocation_cache_misses_can_retry(monkeypatch, status):
    verify = Mock(side_effect=[status, 0])
    monkeypatch.setattr(trust, "_verify", verify)
    if status in (0x800B010C, 0x80096010):
        with pytest.raises(ValueError):
            trust.verify_publisher("file")
        assert verify.call_count == 1
    else:
        trust.verify_publisher("file")
        assert [call.args[-1] for call in verify.call_args_list] == [0x1080, 0x80]


@pytest.mark.skipif(os.name != "nt", reason="Windows image sharing")
def test_verified_image_passes_locked_handle_only_to_default_verifier(tmp_path, monkeypatch):
    path = tmp_path / "agy.exe"
    path.touch()
    win = Windows()
    verify = Mock(return_value=0)
    monkeypatch.setattr(trust, "_verify", verify)
    with win.verified_image(path) as image:
        verify.assert_called_once_with(path, image, 0x1080)
    override = Mock()
    monkeypatch.setattr(win, "verify_publisher", override)
    with win.verified_image(path):
        override.assert_called_once_with(path)
    assert verify.call_count == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows handle duplication")
@pytest.mark.parametrize("outcome", ["success", "timeout", "error"])
def test_online_owns_duplicate_until_native_return(tmp_path, monkeypatch, outcome):
    path = tmp_path / "agy.exe"
    path.touch()
    win = Windows()
    release = threading.Event()
    join = threading.Thread.join
    threads = []
    duplicates = []

    def verify(file, duplicate, flags):
        duplicates.append(duplicate)
        assert win.file_identity(duplicate) == identity
        if outcome == "timeout":
            assert release.wait(10)
        if outcome == "error":
            raise SystemExit("native failure")
        return 0

    def short_join(thread, timeout):
        threads.append(thread)
        assert timeout == 30
        join(thread, 0.01)

    monkeypatch.setattr(trust, "_verify", verify)
    try:
        with win.handle(path, access=0x80000000, share=1) as image:
            identity = win.file_identity(image)
            if outcome == "timeout":
                monkeypatch.setattr(threading.Thread, "join", short_join)
                with pytest.raises(ValueError, match="서명이 유효하지 않습니다"):
                    trust._online(path, image)
            elif outcome == "error":
                with pytest.raises(SystemExit, match="native failure"):
                    trust._online(path, image)
            else:
                assert trust._online(path, image) == 0
            assert win.file_identity(image) == identity
        if outcome == "timeout":
            with pytest.raises(PermissionError):
                path.write_bytes(b"locked")
    finally:
        release.set()
        for thread in threads:
            join(thread, 5)
            assert not thread.is_alive()
    assert len(duplicates) == 1 and duplicates[0] != image
    path.write_bytes(b"released")


@pytest.fixture
def admission(monkeypatch):
    win = Mock()
    win.verified_image.return_value = nullcontext(42)
    win.suspended.return_value = nullcontext((1, [2]))
    stop = threading.Event()
    watch = Mock()
    monkeypatch.setattr(worker, "_watch", watch)
    session = worker.worker_session(win, None, None, None, "agy", None, {}, win.policy, stop, [], None)
    return win, stop, watch, session


def test_verification_precedes_supervision_and_clock(admission, monkeypatch):
    win, stop, watch, session = admission
    caller = threading.current_thread()
    clock = Mock(return_value=0)
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=clock))

    @contextmanager
    def verify(path):
        assert threading.current_thread() is caller
        clock.assert_not_called()
        clock.return_value = 100
        yield 42
        assert stop.is_set()

    win.verified_image.side_effect = verify
    watch.side_effect = lambda *args: args[7]()
    with session as streams:
        assert streams == [2]
        assert win.suspended.call_args.kwargs["image"] == 42


def test_signature_failure_before_thread_start(admission, monkeypatch):
    win, _, _, session = admission
    win.verified_image.side_effect = ValueError("signature")
    monkeypatch.setattr(worker.threading, "Thread", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="signature"), session:
        pytest.fail()


def test_cancel_before_spawn(admission):
    win, stop, _, session = admission
    stop.set()
    with pytest.raises(worker.RecoveryError), session:
        pytest.fail()
    win.verified_image.assert_not_called()
    win.suspended.assert_not_called()
    win.policy.retire.assert_called_once_with()


def test_cancel_during_admission(admission, monkeypatch):
    _, stop, watch, session = admission
    cleanup = threading.Event()
    original = stop.set

    def cancel():
        if stop.is_set():
            cleanup.set()
        original()

    monkeypatch.setattr(stop, "set", cancel)

    def wait_for_cleanup(*args):
        stop.set()
        assert cleanup.wait(2)

    watch.side_effect = wait_for_cleanup
    with pytest.raises(worker.RecoveryError, match="before admission"), session:
        pytest.fail()


@pytest.mark.parametrize("started", [False, True])
def test_cleanup_preserves_first_error(admission, monkeypatch, started):
    _, stop, watch, session = admission
    monkeypatch.setattr(worker, "PARENT_ADMISSION_TIMEOUT", 0.3)

    def fail_on_exit(*args):
        args[-1]("wait-create-event")
        if started:
            args[7]()
        assert stop.wait(3)
        raise RuntimeError("cleanup")

    watch.side_effect = fail_on_exit
    expected = (LookupError, "caller") if started else (
        worker.RecoveryError, r"ACP 부모 프로세스 진입 시간 초과 \(단계: wait-create-event, \d+\.\d초\)")
    with pytest.raises(expected[0], match=expected[1]), session:
        raise LookupError("caller")


def test_empty_job_retires_without_create_event(monkeypatch):
    win = Mock()
    win.k.GetSystemDirectoryW.return_value = win.k.ResumeThread.return_value = 1
    win.handle.side_effect = lambda *args, **kwargs: nullcontext(42)
    win.k.WaitForDebugEvent.side_effect = [False]
    win.job_count.return_value = 0
    monkeypatch.setattr(worker.c, "get_last_error", lambda: 121, raising=False)
    stop = threading.Event()
    stop.set()
    worker._watch(win, None, 1, Mock(), [], 2, Mock(), Mock(), stop, [], 3, Mock())
    win.job_count.assert_called_once_with(1)


@pytest.mark.parametrize("resume", [None, "id"])
def test_startup_deadlines(monkeypatch, resume):
    session = object.__new__(acp.Session)
    monkeypatch.setattr(acp, "time", SimpleNamespace(monotonic=lambda: 10))
    deadlines = {}

    def call(method, params, deadline):
        deadlines[method] = deadline
        if method == "initialize":
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
        if method == "session/set_model":
            session.options = [{"id": "model", "currentValue": "x"}]
            return {}
        return {"sessionId": "id", "models": {"availableModels": [{"modelId": "x"}], "currentModelId": "y"}}

    session._call = call
    session.open(".", {}, "x", resume=resume)
    assert deadlines == {"initialize": 55, "session/load" if resume else "session/new": 70, "session/set_model": 55}
