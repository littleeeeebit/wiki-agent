"""Plan 17: the download ceiling's proxy, against servers on 127.0.0.1 only."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import netcap

SIZE = 3_000_000


class Bytes(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", str(SIZE))
        self.end_headers()
        block = b"x" * 65536
        left = SIZE
        while left:
            self.wfile.write(block[:min(left, len(block))])
            left -= min(left, len(block))

    def log_message(self, *args):
        pass


@pytest.fixture
def origin():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Bytes)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture
def proxy(tmp_path):
    netcap.save(40, tmp_path)   # 5 MB/s
    found, loop = {}, asyncio.new_event_loop()
    ready = threading.Event()
    task = None

    def run():
        nonlocal task
        asyncio.set_event_loop(loop)
        task = loop.create_task(netcap.serve(tmp_path, ready=lambda p: (found.update(port=p), ready.set())))
        try:
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass

    threading.Thread(target=run, daemon=True).start()
    assert ready.wait(5)
    yield tmp_path, found["port"]
    loop.call_soon_threadsafe(task.cancel)


def fetch(proxy_port: int, origin_port: int) -> int:
    """A plain-HTTP GET through the proxy, read to its end; the byte count."""

    with socket.create_connection(("127.0.0.1", proxy_port)) as s:
        s.sendall(f"GET http://127.0.0.1:{origin_port}/x HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
                  .encode())
        got = b""
        while data := s.recv(65536):
            got += data
    return len(got.partition(b"\r\n\r\n")[2])


def test_one_download_is_held_to_the_ceiling(proxy, origin):
    _, port = proxy
    start = time.monotonic()
    assert fetch(port, origin) == SIZE
    took = time.monotonic() - start
    # 3 MB at 5 MB/s, less a 0.05 s burst: 0.55 s, and not held back far past it
    assert 0.5 <= took <= 1.2, took


def test_four_downloads_share_one_ceiling(proxy, origin):
    _, port = proxy
    start, sizes = time.monotonic(), []
    threads = [threading.Thread(target=lambda: sizes.append(fetch(port, origin))) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    took = time.monotonic() - start
    assert sizes == [SIZE] * 4 and took >= 4 * SIZE / 5_000_000 * 0.9, took   # 12 MB at 5 MB/s, not 4 × 5


def test_a_changed_ceiling_takes_effect_while_it_downloads(proxy, origin):
    folder, port = proxy
    netcap.save(8, folder)   # 1 MB/s: 3 MB would take 3 s
    time.sleep(1.2)   # read again within a second
    start = time.monotonic()
    threading.Timer(0.3, lambda: netcap.save(80, folder)).start()   # raised mid-transfer, read within a second
    assert fetch(port, origin) == SIZE
    assert 0.5 < time.monotonic() - start < 2.4


def test_zero_lets_everything_through(proxy, origin):
    folder, port = proxy
    netcap.save(0, folder)
    time.sleep(1.2)
    start = time.monotonic()
    assert fetch(port, origin) == SIZE and time.monotonic() - start < 0.4


def test_connect_tunnels_bytes_unchanged(proxy):
    _, port = proxy
    echo = socket.socket()
    echo.bind(("127.0.0.1", 0))
    echo.listen()

    def serve_once():
        conn, _ = echo.accept()
        with conn:
            conn.sendall(conn.recv(1024)[::-1])

    threading.Thread(target=serve_once, daemon=True).start()
    with socket.create_connection(("127.0.0.1", port)) as s:
        s.sendall(f"CONNECT 127.0.0.1:{echo.getsockname()[1]} HTTP/1.1\r\n\r\n".encode())
        assert s.recv(1024).startswith(b"HTTP/1.1 200")
        s.sendall(b"abc\x00\xff")
        assert s.recv(1024) == b"\xff\x00cba"
    echo.close()


def test_the_ceiling_is_50_unless_saved_and_refuses_what_is_not_a_whole_number(tmp_path):
    assert netcap.ceiling(tmp_path) == 50
    (tmp_path / "settings.json").write_text(json.dumps({"mbps": "fast"}), encoding="utf-8")
    assert netcap.ceiling(tmp_path) == 50
    for bad in (-1, 1.5, True, netcap.MAX_MBPS + 1):
        with pytest.raises(ValueError):
            netcap.save(bad, tmp_path)
    assert netcap.save(0, tmp_path) == 0 and netcap.ceiling(tmp_path) == 0


def test_a_second_starter_reuses_the_proxy_and_a_dead_one_is_replaced(tmp_path, monkeypatch):
    assert netcap.ensure(tmp_path) == ""   # the tests' switch: no hooked call in a test starts one
    monkeypatch.delenv("WIKI_AGENT_NETCAP")
    first = netcap.ensure(tmp_path)
    assert netcap.ensure(tmp_path) == first
    pid = json.loads((tmp_path / "proxy.json").read_text(encoding="utf-8"))["pid"]
    import psutil
    psutil.Process(pid).kill()
    psutil.Process(pid).wait(5)
    second = netcap.ensure(tmp_path)
    assert second == first and netcap.running(tmp_path) == second   # its old port, which the children carry
    psutil.Process(json.loads((tmp_path / "proxy.json").read_text(encoding="utf-8"))["pid"]).kill()


def test_a_child_gets_the_variables_and_an_agent_cli_does_not():
    env = netcap.routed({"PATH": "p"}, "http://127.0.0.1:1")
    assert env["HTTPS_PROXY"] == env["https_proxy"] == "http://127.0.0.1:1" and "127.0.0.1" in env["NO_PROXY"]
    assert env["NODE_USE_ENV_PROXY"] == "1" and __import__("common.host").host.unproxied(env) == {"PATH": "p"}
    assert netcap.prefixed("uv sync", "posix", "http://127.0.0.1:1").startswith("export HTTP_PROXY='http://")
    ps = netcap.prefixed("uv sync", "ps", "http://127.0.0.1:1")
    assert ps.startswith("$env:HTTP_PROXY='http://127.0.0.1:1'; ") and ps.endswith("'1'\nuv sync")
    required = netcap.prefixed("#Requires -Version 7\ncurl.exe --version", "ps", "http://127.0.0.1:1")
    assert required.split("\n")[1:] == ["#Requires -Version 7", "curl.exe --version"]   # still a line's start


def test_a_hooked_call_downloads_through_the_proxy_and_an_inspection_is_left_alone(monkeypatch, tmp_path):
    import gpu_job
    monkeypatch.setattr(netcap, "ensure", lambda folder=None: "http://127.0.0.1:9")
    for host, payload, dialect in [
        ("claude", {"tool_name": "Bash", "tool_input": {"command": "uv sync"}}, "posix"),
        ("claude", {"tool_name": "PowerShell", "tool_input": {"command": "uv sync"}}, "ps"),
        ("codex", {"tool_name": "Bash", "tool_input": {"cmd": "uv sync"}}, "ps"),
    ]:
        monkeypatch.setattr(gpu_job, "programs", lambda p, h, d=dialect: ([(["uv", "sync"], [str(tmp_path)])], d))
        monkeypatch.setattr(gpu_job, "kind", lambda *a: "program")
        given = gpu_job.verdict(payload, host)["hookSpecificOutput"]["updatedInput"]
        key = "cmd" if host == "codex" else "command"
        assert given[key] == netcap.prefixed("uv sync", dialect, "http://127.0.0.1:9"), host
    monkeypatch.undo()
    monkeypatch.setattr(netcap, "ensure", lambda folder=None: "http://127.0.0.1:9")
    monkeypatch.setattr(gpu_job, "programs", lambda p, h: ([(["git", "status"], [str(tmp_path)])], "posix"))
    assert gpu_job.verdict({"tool_name": "Bash", "tool_input": {"command": "git status"}}) is None


def test_what_may_download_is_read_apart_from_the_gpu_kind():
    import gpu_job

    def may(*words):
        return gpu_job.downloads([(list(words), ["."])])

    assert may("Invoke-WebRequest", "https://example.invalid/") and may("git", "ls-remote", "https://e.invalid/r")
    assert may("git", "-C", "repo", "fetch") and may("uv", "sync") and may("curl", "-O", "x")
    assert not may("git", "log", "--grep", "fetch") and not may("git", "-C", "fetch", "status")
    assert not may("rg", "x") and not may("cd", "x") and not may("sed", "-n", "1p", "f")


def test_a_codex_call_is_proxied_in_its_own_shell_and_an_argv_or_asking_one_is_left_alone(monkeypatch, tmp_path):
    import gpu_job
    monkeypatch.setattr(netcap, "ensure", lambda folder=None: "http://127.0.0.1:9")
    monkeypatch.setattr(gpu_job, "programs", lambda p, h: ([(["uv", "sync"], [str(tmp_path)])], "ps"))
    monkeypatch.setattr(gpu_job, "kind", lambda *a: "program")
    plain = {"tool_name": "exec_command", "tool_input": {"cmd": "uv sync"}}
    assert gpu_job.verdict(plain, "codex")["hookSpecificOutput"]["updatedInput"]["cmd"].startswith("$env:")
    bash = {"tool_name": "exec_command", "tool_input": {"cmd": "uv sync", "shell": "C:/Program Files/Git/bin/bash.exe"}}
    assert gpu_job.verdict(bash, "codex")["hookSpecificOutput"]["updatedInput"]["cmd"].startswith("export ")
    for left in ({"tool_name": "exec_command", "tool_input": {"cmd": ["uv", "one;two"]}},   # no shell to prefix
                 {**plain, "permission_mode": "default"},                                   # its question stays
                 {"tool_name": "exec_command", "tool_input": {"cmd": "uv sync", "shell": "cmd.exe"}}):
        assert "updatedInput" not in (gpu_job.verdict(left, "codex") or {}).get("hookSpecificOutput", {}), left


@pytest.mark.skipif(__import__("os").name != "nt", reason="the GPU queue is Windows'")
def test_a_codex_gpu_job_in_bash_is_wrapped_in_bash(monkeypatch):
    import gpu_job
    payload = {"tool_name": "exec_command", "permission_mode": "bypassPermissions",
               "tool_input": {"cmd": "uv run train.py", "shell": "bash.exe"}}
    monkeypatch.setattr(gpu_job, "programs", lambda p, h: ([(["uv", "run"], ["."])], "ps"))
    monkeypatch.setattr(gpu_job, "judged", lambda *a: "gpu")
    monkeypatch.setattr(gpu_job.machine, "sample", lambda: {})
    monkeypatch.setattr(gpu_job.gpu_queue, "ancestry", lambda *a: [{"pid": 1, "created": 2}])
    monkeypatch.setattr(gpu_job, "mark", lambda: None)
    monkeypatch.setattr(netcap, "ensure", lambda folder=None: "http://127.0.0.1:9")
    cmd = gpu_job.verdict(payload, "codex")["hookSpecificOutput"]["updatedInput"]["cmd"]
    assert "--dialect posix" in cmd and not cmd.startswith("&") and "$(cat /proc/$$/winpid)" in cmd


def test_powershell_that_must_open_with_using_or_param_is_left_as_it_was():
    url = "http://127.0.0.1:9"
    for script in ("using namespace System\ncurl.exe --version", "using namespace System; curl.exe --version",
                   "<# Notes #>\nusing namespace System\ncurl.exe --version", "# a note\nusing module X\nx",
                   "[CmdletBinding()]\nparam($x)\n$x", "param($x) $x",
                   "[CmdletBinding()]\n[OutputType([string])]\nparam([string]$x)\n$x"):
        assert netcap.prefixed(script, "ps", url) == script, script
    assert netcap.prefixed("[string]$v = 'x'; curl.exe $v", "ps", url).startswith("$env:")   # a cast, not a param
    out = netcap.prefixed("# fetch it\ncurl.exe --version", "ps", url)
    assert out.startswith("$env:HTTP_PROXY='http://127.0.0.1:9'; ") and out.endswith("# fetch it\ncurl.exe --version")


def test_a_claude_rewrite_with_no_load_line_still_reaches_the_host(monkeypatch):
    import claude_pretool
    import gpu_job
    monkeypatch.setattr(gpu_job.machine, "sample", lambda: {})
    monkeypatch.setattr(gpu_job.machine, "load_line", lambda *a: "")
    monkeypatch.setattr(netcap, "ensure", lambda folder=None: "http://127.0.0.1:9")
    out = claude_pretool.verdict({"tool_name": "Bash", "tool_input": {"command": "uv sync"}},
                                 frozenset(claude_pretool.MEMBERS))
    assert out["hookSpecificOutput"]["updatedInput"]["command"].endswith("; uv sync")


def test_git_through_our_proxy_is_not_a_rewrite_and_through_another_it_is(monkeypatch, tmp_path):
    import guard_grant
    (tmp_path / "config").write_text('[remote "origin"]\n\turl = https://github.com/a/b\n', encoding="utf-8")
    monkeypatch.setattr(guard_grant, "git_configs", lambda: [])
    monkeypatch.setattr(guard_grant, "ours", lambda: "http://127.0.0.1:5")
    for name in ("HTTPS_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:5")
    assert guard_grant.remote_hosts(tmp_path) == (("origin", "github.com"),)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    assert guard_grant.remote_hosts(tmp_path) == (("origin", guard_grant.UNREAD),)


def test_the_settings_screen_reads_and_saves_the_ceiling(monkeypatch, tmp_path):
    from test_main import client
    monkeypatch.setenv("WIKI_AGENT_NET_HOME", str(tmp_path))
    web = client()
    assert web.get("/api/net/settings").json() == {"download_mbps": 50}
    assert web.post("/api/net/settings", json={"download_mbps": 20}).json() == {"download_mbps": 20}
    assert netcap.ceiling(tmp_path) == 20
    assert web.post("/api/net/settings", json={"download_mbps": -1}).status_code == 400
    for raw in (False, "0", 1.5):   # never read as 0, no ceiling
        assert web.post("/api/net/settings", json={"download_mbps": raw}).status_code == 422
    assert web.get("/api/net/settings").json() == {"download_mbps": 20}


def test_a_measured_desktop_program_keeps_the_proxy(monkeypatch):
    import os

    from main.oneshot_measure_app import environment
    for name, value in netcap.variables("http://127.0.0.1:9").items():
        monkeypatch.setenv(name, value)
    extra = environment({"oneshot": {}}, {"inputs": []}, {}, dict(os.environ), "auto")
    assert extra["HTTPS_PROXY"] == "http://127.0.0.1:9" and extra["NODE_USE_ENV_PROXY"] == "1"


def test_another_program_on_the_recorded_port_is_not_taken_for_the_proxy(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = listener.getsockname()[1]
        (tmp_path / "proxy.json").write_text(json.dumps({"port": port, "pid": 0, "token": "t"}), encoding="utf-8")
        threading.Thread(target=lambda: listener.accept()[0].close(), daemon=True).start()
        assert netcap.running(tmp_path) == ""


def test_a_kept_alive_second_request_never_reaches_the_first_host():
    seen = []

    def origin(label):
        async def handle(reader, writer):
            try:
                while True:
                    head = await reader.readuntil(b"\r\n\r\n")
                    seen.append((label, head.splitlines()[0].decode()))
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    if b"connection: close" in head.lower():   # as a host does
                        break
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()
        return handle

    async def main():
        a = await asyncio.start_server(origin("A"), "127.0.0.1", 0)
        b = await asyncio.start_server(origin("B"), "127.0.0.1", 0)
        proxy = await asyncio.start_server(lambda r, w: netcap._client(r, w, netcap.Bucket(0)), "127.0.0.1", 0)
        async with a, b, proxy:
            reader, writer = await asyncio.open_connection(*proxy.sockets[0].getsockname())
            try:
                for server, path in ((a, "/one"), (b, "/two")):
                    port = server.sockets[0].getsockname()[1]
                    writer.write(f"GET http://127.0.0.1:{port}{path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
                    try:
                        await writer.drain()
                        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 1)
                    except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
                        pass
            finally:
                writer.close()
            await asyncio.sleep(0.2)

    asyncio.run(main())
    assert seen == [("A", "GET /one HTTP/1.1")]


def test_connect_passes_a_half_close_on_and_reads_the_answer():
    async def origin(reader, writer):
        await reader.read()
        writer.write(b"reply")
        writer.close()

    async def main():
        server = await asyncio.start_server(origin, "127.0.0.1", 0)
        proxy = await asyncio.start_server(lambda r, w: netcap._client(r, w, netcap.Bucket(0)), "127.0.0.1", 0)
        async with server, proxy:
            reader, writer = await asyncio.open_connection(*proxy.sockets[0].getsockname())
            try:
                writer.write(f"CONNECT 127.0.0.1:{server.sockets[0].getsockname()[1]} HTTP/1.1\r\n\r\n".encode())
                await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
                writer.write(b"request")
                writer.write_eof()
                return await asyncio.wait_for(reader.read(), 2)
            finally:
                writer.close()

    assert asyncio.run(main()) == b"reply"


def test_the_server_follows_a_proxy_that_came_back_elsewhere(monkeypatch):
    addresses = iter(["http://127.0.0.1:2", "http://127.0.0.1:3"])
    monkeypatch.setattr(netcap, "ensure", lambda folder=None: next(addresses, "http://127.0.0.1:3"))
    for name in netcap.variables(""):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    stop = threading.Event()
    netcap.watched(0.05, stop)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and netcap.os.environ.get("HTTPS_PROXY") != "http://127.0.0.1:3":
        time.sleep(0.02)
    stop.set()
    time.sleep(0.1)
    assert netcap.os.environ["HTTPS_PROXY"] == netcap.os.environ["http_proxy"] == "http://127.0.0.1:3"
    for name in netcap.variables(""):   # the watch set them outside monkeypatch: taken out here
        netcap.os.environ.pop(name, None)


async def _through(origin, send) -> bytes:
    """`send(reader, writer, origin_port)` through a fresh unthrottled proxy to `origin`; what it returns."""
    server = await asyncio.start_server(origin, "127.0.0.1", 0)
    proxy = await asyncio.start_server(lambda r, w: netcap._client(r, w, netcap.Bucket(0)), "127.0.0.1", 0)
    async with server, proxy:
        reader, writer = await asyncio.open_connection(*proxy.sockets[0].getsockname())
        try:
            return await send(reader, writer, server.sockets[0].getsockname()[1])
        finally:
            writer.close()


def test_an_expect_continue_upload_reaches_the_host_before_its_body():
    async def origin(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        await writer.drain()
        got = await reader.readexactly(3)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\n" + got)
        writer.close()

    async def send(reader, writer, port):
        writer.write(f"POST http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n"
                     "Expect: 100-continue\r\n\r\n".encode())
        await writer.drain()
        assert (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)).startswith(b"HTTP/1.1 100")
        writer.write(b"abc")
        return await asyncio.wait_for(reader.read(), 2)

    assert asyncio.run(_through(origin, send)).endswith(b"\r\n\r\nabc")


def test_a_plain_request_whose_client_only_finished_sending_still_gets_its_answer():
    async def origin(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(0.1)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nreply")
        writer.close()

    async def send(reader, writer, port):
        writer.write(f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        await writer.drain()
        writer.write_eof()
        return await asyncio.wait_for(reader.read(), 2)

    assert asyncio.run(_through(origin, send)).endswith(b"reply")


def test_a_tunnel_quiet_one_way_is_not_idle_while_the_other_way_carries(monkeypatch):
    monkeypatch.setattr(netcap, "IDLE", 0.4)

    async def origin(reader, writer):
        try:
            for _ in range(24):   # 1.2 s of a slow download, past the idle limit, the client sending nothing
                writer.write(b"x")
                await writer.drain()
                await asyncio.sleep(0.05)
        finally:
            writer.close()

    async def send(reader, writer, port):
        writer.write(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        await writer.drain()
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
        return await asyncio.wait_for(reader.read(), 4)

    assert asyncio.run(_through(origin, send)) == b"x" * 24


def test_a_slow_plain_upload_answered_at_its_end_is_not_idle(monkeypatch):
    monkeypatch.setattr(netcap, "IDLE", 0.4)

    async def origin(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        await reader.readexactly(24)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        writer.close()

    async def send(reader, writer, port):
        writer.write(f"POST http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: x\r\nContent-Length: 24\r\n\r\n".encode())
        for _ in range(24):   # 1.2 s, past the idle limit, the host saying nothing until the end
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(0.05)
        return await asyncio.wait_for(reader.read(), 3)

    assert asyncio.run(_through(origin, send)).endswith(b"\r\n\r\nok")


def test_a_start_not_ready_in_time_is_ended_before_the_lock_is_let_go(tmp_path, monkeypatch):
    from unittest.mock import Mock
    monkeypatch.delenv("WIKI_AGENT_NETCAP")
    child = Mock()
    monkeypatch.setattr(netcap.subprocess, "Popen", lambda *a, **k: child)
    with pytest.raises(OSError):
        netcap.ensure(tmp_path, wait=0)
    assert child.kill.called and child.wait.called


def test_two_saves_at_once_never_share_a_file(tmp_path):
    from unittest.mock import patch
    replace = netcap.os.replace

    def other_save_first(src, dst):
        with patch.object(netcap.os, "replace", replace):
            netcap.save(12, tmp_path)
        replace(src, dst)

    with patch.object(netcap.os, "replace", other_save_first):
        netcap.save(25, tmp_path)
    assert netcap.ceiling(tmp_path) == 25 and not list(tmp_path.glob("*.part"))


def test_download_counter_keeps_the_proxy_identity_and_bytes_compatibility(tmp_path):
    async def scenario():
        bucket = netcap.Bucket(0)
        bucket.downloaded_bytes = 500
        server = await asyncio.start_server(lambda r, w: netcap._client(r, w, bucket, "instance"), "127.0.0.1", 0)
        async with server:
            record = tmp_path / "proxy.json"
            port = server.sockets[0].getsockname()[1]
            record.write_text(json.dumps({"port": port, "token": "instance"}), encoding="utf-8")
            assert await asyncio.to_thread(netcap.download_counter, tmp_path) == ("instance", 500)
            assert await asyncio.to_thread(netcap.downloaded_bytes, tmp_path) == 500
            record.write_text(json.dumps({"port": port, "token": "different"}), encoding="utf-8")
            assert await asyncio.to_thread(netcap.download_counter, tmp_path) is None
        assert netcap.download_counter(tmp_path) is None

    assert netcap.download_counter(tmp_path) is None
    asyncio.run(scenario())


@pytest.mark.parametrize("value", [{"token": "t", "downloaded_bytes": -1}, {"token": "t", "downloaded_bytes": True},
                                  {"token": "t", "downloaded_bytes": 1.5}, {"token": "wrong", "downloaded_bytes": 2},
                                  [], {"token": "t"}])
def test_download_counter_rejects_invalid_or_unauthenticated_stats(tmp_path, monkeypatch, value):
    from unittest.mock import MagicMock

    (tmp_path / "proxy.json").write_text(json.dumps({"port": 1234, "token": "t"}), encoding="utf-8")
    sock = MagicMock()
    sock.recv.side_effect = [b"HTTP/1.1 200 OK\r\n\r\n" + json.dumps(value).encode(), b""]
    connection = MagicMock()
    connection.__enter__.return_value = sock
    monkeypatch.setattr(netcap.socket, "create_connection", lambda *a, **k: connection)
    assert netcap.download_counter(tmp_path) is None
