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
    netcap.save(8, folder)   # 1 MB/s
    time.sleep(1.2)   # read again within a second
    start = time.monotonic()
    assert fetch(port, origin) == SIZE
    assert time.monotonic() - start >= 2.5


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
    assert ps.startswith("$env:HTTP_PROXY='http://127.0.0.1:1'; ") and ps.endswith("; uv sync")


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
    assert gpu_job.kind(["git", "clone", "https://example.invalid/x"], str(tmp_path), {}) == "program"
    assert gpu_job.kind(["git", "log"], str(tmp_path), {}) == "inspect"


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
    assert web.get("/api/net/settings").json() == {"download_mbps": 20}
