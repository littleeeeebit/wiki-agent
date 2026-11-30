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
import socket
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_MBPS = 50
MAX_MBPS = 100_000
NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
LOCAL = "localhost,127.0.0.1,::1"
CHUNK = 16 * 1024
BURST = 0.05   # seconds of the ceiling a quiet line may spend at once: a start never runs at line speed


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
    part = folder / "settings.json.part"
    part.write_text(json.dumps({"mbps": mbps}), encoding="utf-8")
    os.replace(part, folder / "settings.json")
    return mbps


# -- The proxy ---------------------------------------------------------------------------------------------------

class Bucket:
    """One budget of bytes per second for every connection at once; 0 Mbps lets everything through."""

    def __init__(self, mbps: int):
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


async def _pipe(reader, writer, bucket: Bucket | None) -> None:
    try:
        while data := await reader.read(CHUNK):
            if bucket:
                await bucket.take(len(data))
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001 -- already gone
            pass


async def _client(reader, writer, bucket: Bucket) -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        writer.close()
        return
    line, _, rest = head.partition(b"\r\n")
    try:
        method, target, version = line.decode("latin-1").split(" ", 2)
    except ValueError:
        writer.close()
        return
    try:
        if method.upper() == "CONNECT":
            host, _, port = target.rpartition(":")
            up_reader, up_writer = await asyncio.open_connection(host.strip("[]"), int(port))
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
        else:   # plain HTTP: an absolute URI, sent on as a path
            scheme, _, after = target.partition("://")
            hostport, slash, path = after.partition("/")
            host, _, port = hostport.rpartition(":") if ":" in hostport.rsplit("]", 1)[-1] else (hostport, "", "")
            up_reader, up_writer = await asyncio.open_connection(host.strip("[]"), int(port or 80))
            up_writer.write(f"{method} {slash}{path} {version}\r\n".encode("latin-1") + rest)
            await up_writer.drain()
    except (OSError, ValueError) as error:
        writer.write(f"HTTP/1.1 502 Bad Gateway\r\n\r\n{type(error).__name__}".encode())
        writer.close()
        return
    # What comes down is what the line carries: only that side draws from the bucket.
    await asyncio.gather(_pipe(reader, up_writer, None), _pipe(up_reader, writer, bucket))


async def serve(folder: Path, port: int = 0, ready=None) -> None:
    """On `port` when it is free, so a replaced proxy keeps the address the server's children already carry."""

    bucket = Bucket(ceiling(folder))
    try:
        server = await asyncio.start_server(lambda r, w: _client(r, w, bucket), "127.0.0.1", port)
    except OSError:
        server = await asyncio.start_server(lambda r, w: _client(r, w, bucket), "127.0.0.1", 0)
    bound = server.sockets[0].getsockname()[1]
    if ready:
        ready(bound)
    async with server:
        while True:
            await asyncio.sleep(1)
            bucket.set(ceiling(folder))


# -- Finding or starting it ----------------------------------------------------------------------------------------

def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _recorded(folder: Path) -> int:
    try:
        port = json.loads((folder / "proxy.json").read_text(encoding="utf-8"))["port"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    return port if type(port) is int and 0 < port < 65536 else 0


def running(folder: Path | None = None) -> str:
    """The running proxy's address, or "" when the one on record does not answer."""

    port = _recorded(folder or home())
    return f"http://127.0.0.1:{port}" if port and _answers(port) else ""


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
        args = [sys.executable, str(Path(__file__).resolve()), "serve", str(folder), str(_recorded(folder))]
        try:
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
        except OSError:   # a job that refuses breakaway: started inside it, and replaced when it ends
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags & ~0x01000000, close_fds=True)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if found := running(folder):
                return found
            time.sleep(0.05)
    raise OSError("내려받기 속도 상한 프록시가 뜨지 않았다")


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
    if dialect == "ps":
        return "".join(f"$env:{k}='{v}'; " for k, v in pairs) + command
    return "export " + " ".join(f"{k}='{v}'" for k, v in pairs) + "; " + command


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(argv) >= 2 and argv[0] == "serve":
        folder = Path(argv[1])
        folder.mkdir(parents=True, exist_ok=True)

        def ready(port: int) -> None:
            part = folder / "proxy.json.part"
            part.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
            os.replace(part, folder / "proxy.json")

        asyncio.run(serve(folder, int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 0, ready=ready))
        return 0
    print("usage: netcap.py serve <folder>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
