"""The machine's download ceiling (plan 17): one forward proxy on 127.0.0.1 that every download wiki-agent and its
agents start goes through, all of it drawing from one shared bucket at the owner's ceiling.

- `ceiling()` is the owner's number in Mbps, from the settings screen (50 unless they changed it; 0 is none).
- `ensure()` returns the running proxy's address, starting it first when none answers. The server calls it at
  start; the pretool hook calls it for each shell call it routes.
- `routed(env)` is `env` with the proxy variables set; `common.host.unproxied` strips them for an agent CLI.
- `prefixed(command, dialect)` is a shell call with the variables set in front of it, in that shell's own syntax.

The proxy tunnels HTTPS (`CONNECT`) and forwards plain HTTP. It reads the ceiling about once a second, so a change
in the settings screen takes effect without a restart. UDP and a program that reads only the Windows system proxy
pass it by; plan 17 names that limit.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import socket
import threading
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_MBPS = 50
MAX_MBPS = 100_000
NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
LOCAL = "localhost,127.0.0.1,::1"
CHUNK = 16 * 1024
BURST = 0.05   # seconds of the ceiling a quiet line may spend at once: a start never runs at line speed
IDENTITY = "http://netcap.invalid/identity"   # the proxy answers this itself, with its record's token
STATS = "http://netcap.invalid/stats"
IDLE = 600   # seconds a connection may carry nothing either way before it is ended: a host that never closes is let go


def home() -> Path:
    """The ceiling's folder, one per owner account. `WIKI_AGENT_NET_HOME` gives a test one of its own."""

    if given := os.environ.get("WIKI_AGENT_NET_HOME"):
        return Path(given)
    if os.name == "nt":
        import gpu_queue
        return gpu_queue._local_appdata() / "wiki-agent-data" / "net"
    return Path.home() / ".local" / "share" / "wiki-agent-data" / "net"


def ceiling(folder: Path | None = None) -> int:
    """The owner's ceiling in Mbps: the saved number, or 50 when none is saved or it does not read."""

    try:
        value = json.loads(((folder or home()) / "settings.json").read_text(encoding="utf-8")).get("mbps")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_MBPS
    return value if type(value) is int and 0 <= value <= MAX_MBPS else DEFAULT_MBPS


def save(mbps: int, folder: Path | None = None) -> int:
    if type(mbps) is not int or not 0 <= mbps <= MAX_MBPS:
        raise ValueError(f"내려받기 상한은 0–{MAX_MBPS} Mbps 사이의 정수다 (0 은 제한 없음)")
    folder = folder or home()
    folder.mkdir(parents=True, exist_ok=True)
    fd, part = tempfile.mkstemp(prefix="settings-", suffix=".part", dir=folder)   # one per save: two saves never meet
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump({"mbps": mbps}, file)
        os.replace(part, folder / "settings.json")
    finally:
        Path(part).unlink(missing_ok=True)
    return mbps


# -- The proxy ---------------------------------------------------------------------------------------------------

class Bucket:
    """One budget of bytes per second for every connection at once; 0 Mbps lets everything through."""

    def __init__(self, mbps: int):
        self.downloaded_bytes = 0
        self.set(mbps)
        self.tokens, self.at = self.rate * BURST, time.monotonic()

    def set(self, mbps: int) -> None:
        self.mbps, self.rate = mbps, mbps * 1_000_000 / 8

    async def take(self, n: int) -> None:
        while self.mbps:
            now = time.monotonic()
            self.tokens = min(max(self.rate * BURST, CHUNK), self.tokens + (now - self.at) * self.rate)
            self.at = now
            if self.tokens >= n:
                self.tokens -= n
                return
            await asyncio.sleep(min(0.25, (n - self.tokens) / self.rate))


async def _pipe(reader, writer, bucket: Bucket | None, moved: list | None = None) -> None:
    """One direction, to its end: a clean end is passed on as that direction's end alone (a half-close), so the
    other direction still carries what answers it; the caller closes both once both are done. `moved` is the
    connection's last activity, shared by both directions: a quiet direction beside a busy one is never idle."""

    moved = moved or [time.monotonic()]
    try:
        while True:
            try:
                data = await asyncio.wait_for(reader.read(CHUNK), IDLE / 4)
            except asyncio.TimeoutError:
                if time.monotonic() - moved[0] < IDLE:
                    continue
                raise
            if not data:
                break
            moved[0] = time.monotonic()
            if bucket:
                await bucket.take(len(data))
            writer.write(data)
            await writer.drain()
            if bucket is not None:
                bucket.downloaded_bytes += len(data)
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError, asyncio.CancelledError, asyncio.TimeoutError):
        writer.close()


def _close(*writers) -> None:
    for w in writers:
        try:
            w.close()
        except Exception:  # noqa: BLE001 -- already gone
            pass


async def _client(reader, writer, bucket: Bucket, token: str = "") -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        line, _, rest = head.partition(b"\r\n")
        method, target, version = line.decode("latin-1").split(" ", 2)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError):
        _close(writer)
        return
    if token and target == IDENTITY:   # `running` asks who answers on the recorded port
        writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(token)}\r\n\r\n{token}".encode())
        await writer.drain()
        _close(writer)
        return
    if token and method == "GET" and target == STATS:
        body = json.dumps({"token": token, "downloaded_bytes": bucket.downloaded_bytes}).encode()
        writer.write(f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        await writer.drain()
        _close(writer)
        return
    length = 0
    try:
        if method.upper() == "CONNECT":
            host, _, port = target.rpartition(":")
            up_reader, up_writer = await asyncio.open_connection(host.strip("[]"), int(port))
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
        else:
            # Plain HTTP carries one request per connection: a second request on a kept-alive connection may name
            # another host, so the request goes on with `Connection: close`, its body by its length and no more.
            headers = [h for h in rest.decode("latin-1").split("\r\n") if h and not re.match(
                r"(proxy-)?connection\s*:|keep-alive\s*:", h, re.I)]
            if any(re.match(r"transfer-encoding\s*:", h, re.I) for h in headers):
                raise ValueError("a chunked request body")
            length = next((int(h.split(":", 1)[1]) for h in headers if re.match(r"content-length\s*:", h, re.I)), 0)
            if length < 0:
                raise ValueError("a negative body length")
            scheme, _, after = target.partition("://")
            hostport, slash, path = after.partition("/")
            host, _, port = hostport.rpartition(":") if ":" in hostport.rsplit("]", 1)[-1] else (hostport, "", "")
            if scheme.lower() != "http" or not host:
                raise ValueError(f"not an absolute http address: {target}")
            up_reader, up_writer = await asyncio.open_connection(host.strip("[]"), int(port or 80))
            # The head goes first, the body after it as it comes: an `Expect: 100-continue` client waits for the
            # host's answer before it sends the body, and an upload is never held in memory.
            up_writer.write("\r\n".join([f"{method} {slash}{path} {version}", *headers, "Connection: close", "", ""])
                            .encode("latin-1"))
            await up_writer.drain()
    except (OSError, ValueError) as error:
        writer.write(f"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n{type(error).__name__}".encode())
        _close(writer)
        return
    # What comes down is what the line carries: only that side draws from the bucket. A tunnel runs both ways to
    # both ends. A plain request ends with its answer: a client that only finished sending (a half-close) still gets
    # it, and one that broke off before its body was sent ends it. Both ways share one last-activity time.
    moved = [time.monotonic()]
    try:
        if method.upper() == "CONNECT":
            await asyncio.gather(_pipe(reader, up_writer, None, moved), _pipe(up_reader, writer, bucket, moved))
        else:
            up = asyncio.ensure_future(_body(reader, up_writer, length, moved))
            down = asyncio.ensure_future(_pipe(up_reader, writer, bucket, moved))
            await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
            if down.done() or up.result():
                await down
            up.cancel()
            down.cancel()
    finally:
        _close(writer, up_writer)


async def _body(reader, up_writer, length: int, moved: list) -> bool:
    """The request's body, `length` bytes as they come, then whatever the client sends after it read and dropped,
    never sent to the first request's host. True when the body was whole, False when the client broke off first.
    Each piece of the body is the connection's activity, so an upload the host answers only at its end is not idle."""

    try:
        while length > 0:
            data = await reader.read(min(CHUNK, length))
            if not data:
                return False
            moved[0] = time.monotonic()
            up_writer.write(data)
            await up_writer.drain()
            length -= len(data)
        while await reader.read(CHUNK):
            pass
        return True
    except (ConnectionError, OSError):
        return False


async def serve(folder: Path, port: int = 0, ready=None, token: str = "") -> None:
    """On `port` when it is free, so a replaced proxy keeps the address the server's children already carry."""

    bucket = Bucket(ceiling(folder))
    try:
        server = await asyncio.start_server(lambda r, w: _client(r, w, bucket, token), "127.0.0.1", port)
    except OSError:
        server = await asyncio.start_server(lambda r, w: _client(r, w, bucket, token), "127.0.0.1", 0)
    bound = server.sockets[0].getsockname()[1]
    if ready:
        ready(bound)
    async with server:
        while True:
            await asyncio.sleep(1)
            bucket.set(ceiling(folder))


# -- Finding or starting it ----------------------------------------------------------------------------------------

def _answers(port: int, token: str) -> bool:
    """Whether the proxy on `port` is the one on record: it answers `IDENTITY` with the record's token, which another
    program that took the port after the proxy ended does not know."""

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as s:
            s.settimeout(1.0)
            s.sendall(f"GET {IDENTITY} HTTP/1.1\r\nHost: netcap.invalid\r\n\r\n".encode())
            got = b""
            while len(got) < 4096 and (data := s.recv(4096)):
                got += data
    except OSError:
        return False
    return got.startswith(b"HTTP/1.1 200") and got.partition(b"\r\n\r\n")[2] == token.encode()


def _recorded(folder: Path) -> tuple[int, str]:
    try:
        kept = json.loads((folder / "proxy.json").read_text(encoding="utf-8"))
        port, token = kept["port"], kept["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0, ""
    return (port, token) if type(port) is int and 0 < port < 65536 and isinstance(token, str) and token else (0, "")


def running(folder: Path | None = None) -> str:
    """The running proxy's address, or "" when the one on record does not answer as itself."""

    port, token = _recorded(folder or home())
    return f"http://127.0.0.1:{port}" if port and _answers(port, token) else ""


def download_counter(folder: Path | None = None) -> tuple[str, int] | None:
    """The authenticated proxy instance and downstream count, or no measurement when it cannot be read."""

    port, token = _recorded(folder or home())
    if not port:
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as sock:
            sock.settimeout(1.0)
            sock.sendall(f"GET {STATS} HTTP/1.1\r\nHost: netcap.invalid\r\n\r\n".encode())
            got = b""
            while len(got) < 4096 and (data := sock.recv(4096)):
                got += data
        value = json.loads(got.partition(b"\r\n\r\n")[2])
        count = value.get("downloaded_bytes")
        if got.startswith(b"HTTP/1.1 200 ") and value.get("token") == token and type(count) is int and count >= 0:
            return token, count
    except (OSError, ValueError, AttributeError):
        pass
    return None


def downloaded_bytes(folder: Path | None = None) -> int | None:
    """The downstream count alone, for callers that do not need to distinguish proxy instances."""

    found = download_counter(folder)
    return found[1] if found is not None else None


def ensure(folder: Path | None = None, wait: float = 5.0) -> str:
    """The proxy's address, started first if none answers. One starter at a time (`start.lock`); a second one waits
    for the first's record. A detached process of its own, so it outlives the hook or the server that started it."""

    if os.environ.get("WIKI_AGENT_NETCAP") == "off":   # the tests' own switch (`conftest`)
        return ""
    folder = folder or home()
    if found := running(folder):
        return found
    folder.mkdir(parents=True, exist_ok=True)
    with _locked(folder / "start.lock"):
        if found := running(folder):
            return found
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | 0x01000000  # BREAKAWAY
        args = [sys.executable, str(Path(__file__).resolve()), "serve", str(folder), str(_recorded(folder)[0])]
        try:
            child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
        except OSError:   # a job that refuses breakaway: started inside it, and replaced when it ends
            child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=flags & ~0x01000000, close_fds=True)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if found := running(folder):
                return found
            time.sleep(0.05)
        # Not ready in time: ended before the lock is let go, so a late one never runs beside the next start, a
        # second bucket at the same ceiling.
        child.kill()
        child.wait(5)
    raise OSError("내려받기 속도 상한 프록시가 뜨지 않았다")


def watched(every: float = 5.0, stop: threading.Event | None = None) -> threading.Thread:
    """The server's watch: its children read the proxy's address from `os.environ`, so a proxy that ended (its
    starter's job closed it, where Windows refused the breakaway) is started again, and one that came back on
    another port, its old one taken, is followed there, within `every` seconds."""

    stop = stop or threading.Event()

    def run() -> None:
        while not stop.wait(every):
            try:
                url = ensure()
            except Exception:  # noqa: BLE001 -- tried again on the next tick
                continue
            if url and os.environ.get("HTTPS_PROXY") != url:
                os.environ.update(variables(url))

    thread = threading.Thread(target=run, name="netcap-watch", daemon=True)
    thread.start()
    return thread


class _locked:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.file = open(self.path, "a+b")
        if os.name == "nt":
            import msvcrt
            end = time.monotonic() + 10
            while True:
                try:
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                    return self
                except OSError:
                    if time.monotonic() > end:
                        raise
                    time.sleep(0.05)
        import fcntl
        fcntl.flock(self.file, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_):
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.file.close()


# -- What a child gets -----------------------------------------------------------------------------------------------

def variables(url: str) -> dict[str, str]:
    found = {n: url for n in NAMES} | {n.lower(): url for n in NAMES}
    return found | {"NO_PROXY": LOCAL, "no_proxy": LOCAL, "NODE_USE_ENV_PROXY": "1"}


def routed(env: dict, url: str) -> dict:
    return {**env, **variables(url)}


def prefixed(command: str, dialect: str, url: str) -> str:
    """`command` with the variables set first in its own shell: PowerShell's `$env:`, otherwise `export`."""

    pairs = variables(url).items()
    if dialect != "ps":
        return "export " + " ".join(f"{k}='{v}'" for k, v in pairs) + "; " + command
    # PowerShell's `using` statements and a script `param` block (with its attributes) must come before any other
    # statement, past comments: such a call is left as it was, never reordered.
    rest = command.lstrip()
    while rest[:1] in ("#", "<", "["):
        if m := re.match(r"<#.*?#>|#[^\n]*", rest, re.S):
            rest = rest[m.end():].lstrip()
            continue
        if rest[:1] != "[":
            break
        depth = 0   # an attribute, with the brackets of a type literal inside it (`[OutputType([string])]`)
        for end, ch in enumerate(rest):
            depth += {"[": 1, "]": -1}.get(ch, 0)
            if not depth:
                break
        if depth:
            break
        rest = rest[end + 1:].lstrip()
    if re.match(r"(using\s|param\s*\()", rest, re.I):
        return command
    # A line of its own, so the script's first line still opens it (`#Requires` reads only at a line's start).
    return "; ".join(f"$env:{k}='{v}'" for k, v in pairs) + "\n" + command


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(argv) >= 2 and argv[0] == "serve":
        folder = Path(argv[1])
        folder.mkdir(parents=True, exist_ok=True)

        token = secrets.token_hex(16)

        def ready(port: int) -> None:
            part = folder / "proxy.json.part"
            part.write_text(json.dumps({"port": port, "pid": os.getpid(), "token": token}), encoding="utf-8")
            os.replace(part, folder / "proxy.json")

        asyncio.run(serve(folder, int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 0, ready, token))
        return 0
    print("usage: netcap.py serve <folder>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
