"""The loopback relay that alone holds the DeepSeek key (`deepseek.relay()` owns the one a process uses).

The CLI's endpoint is this relay and its key a token only the relay accepts. A request that carries the token, and no
other credential, goes on to DeepSeek with the real key and DeepSeek's own headers alone. Anything else ends here.
A policy that sends the CLI somewhere else sends the token, never the key, and a credential a policy adds never
reaches DeepSeek.

Ownership: one asyncio loop on one thread owns the listener, every caller's connection, each request's own connection
to DeepSeek and every socket under them; no other thread touches a socket. Each connection is a task. A caller that
hangs up cancels its task, which cancels the exchange with DeepSeek wherever it is: connecting, the TLS handshake,
sending, waiting for headers or streaming. `close()` aborts every transport, cancels every task, closes the listener,
stops the loop and removes the token folder.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import shutil
import ssl
import tempfile
import threading
import time
import urllib.parse

from common import errorlog, settings

try:
    import h11
except ModuleNotFoundError:  # Standalone hooks import agent.model_profiles without the chat dependencies.
    h11 = None

# Request headers the relay passes on. Everything else (any credential, cookie or custom header a policy adds) stays.
FORWARD = {"content-type", "accept", "anthropic-version", "anthropic-beta", "user-agent"}
# Response headers it passes back. The rest (connection fields, cookies, whatever an upstream or a proxy adds) stays.
BACK = {"content-type", "retry-after", "request-id", "x-request-id"}
BACK_PREFIX = ("anthropic-ratelimit-", "x-ratelimit-")
LARGEST = 64 << 20   # bytes in one request: a turn with several screenshots stays well inside
WORKERS = 16         # connections served at once; the app's turns each hold one
IDLE = 120.0         # seconds the relay waits on a silent caller before it lets the connection go
UPSTREAM = 600.0     # seconds DeepSeek may stay silent mid-answer
CONNECT = 30.0       # seconds to reach DeepSeek at all
JOIN = 10.0          # seconds `close` waits for the loop to wind down
LINGER = 5.0         # seconds a finished connection reads away what its caller still sends
LONGEST_EVENT = 8 << 20   # bytes in one server-sent event; past it the stream ends there
LONGEST_BODY = 32 << 20   # bytes in one JSON answer; past it the caller gets the relay's error instead
BOM = b"\xef\xbb\xbf"


def nominated(headers: list[tuple[str, str]]) -> set[str]:
    """The header names a `Connection` field marks as this connection's own: never passed across."""

    return {n.strip().lower() for k, v in headers if k == "connection" for n in v.split(",") if n.strip()}


def octets(headers) -> list[tuple[bytes, bytes]]:
    """Header fields back to the bytes they came as: read as Latin-1, so any octet a field may carry round-trips, where
    h11 would encode a string as ASCII and refuse it."""

    return [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers]


def media_type(headers: list[tuple[str, str]]) -> str | None:
    """The media type alone, lower case: `Text/Event-Stream; charset=utf-8` is `text/event-stream` (RFC 9110 8.3.1).
    None when copies disagree, since then no one can say how a reader will take the body."""

    values = [v for k, v in headers if k == "content-type"]
    if len(values) > 1 or any("," in v for v in values):   # repeated, or several joined into one field
        return None
    return values[0].split(";")[0].strip().lower() if values else ""


def plain(headers: list[tuple[str, str]]) -> bool:
    """The body comes as sent, no content coding over it: the scrubber reads what the caller will read."""

    return all(c.strip().lower() in ("", "identity") for k, v in headers if k == "content-encoding" for c in v.split(","))


async def drained(writer: asyncio.StreamWriter) -> None:
    """A write that waits on a peer that stopped reading gives up after `IDLE` and aborts that connection, so it never
    holds a turn's slot, whoever catches the timeout."""

    try:
        async with asyncio.timeout(IDLE):
            await writer.drain()
    except TimeoutError:
        writer.transport.abort()
        raise


def _redact(value, key: str):
    if isinstance(value, str):
        return value.replace(key, "[key]")
    if isinstance(value, list):
        return [_redact(v, key) for v in value]
    if isinstance(value, dict):
        return {_redact(k, key): _redact(v, key) for k, v in value.items()}
    return value


def _single_members(pairs):
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):   # a member a dict would shadow is one the redactor never sees
        raise ValueError("a JSON object names a member twice")
    return dict(pairs)


TOKEN_FIELDS = {"input_tokens": "in", "output_tokens": "out",
                "cache_read_input_tokens": "cache_read", "cache_creation_input_tokens": "cache_write"}


def record_usage(value, request: dict) -> None:
    """Messages deltas are cumulative within one response, including cached token fields."""
    if not isinstance(value, dict):
        return
    source = value.get("message") if value.get("type") == "message_start" else value
    usage = source.get("usage") if isinstance(source, dict) else None
    if isinstance(usage, dict):
        for field, name in TOKEN_FIELDS.items():
            count = usage.get(field)
            if type(count) is int and count >= 0:
                request[name] = count


def turn_tokens(requests: list[dict]) -> dict | None:
    if not requests or any("in" not in counts or "out" not in counts for counts in requests):
        return None
    return {name: sum(counts.get(name, 0) for counts in requests) for name in TOKEN_FIELDS.values()}


def rewritten_json(raw: bytes, key: str, observe=None) -> bytes:
    """`raw` decoded, the key gone from every string, and written again by the relay: what goes on is only this
    serialization, never the bytes that came, so nothing the redactor did not read can reach a caller. Raises
    ValueError for anything that is not plainly JSON (a member named twice, a number Python will not convert,
    NaN, bytes that are not UTF-8) and `TooDeep` past Python's nesting. ASCII out, so no code unit fails to encode."""

    try:
        value = json.loads(raw, object_pairs_hook=_single_members)
        cleaned = json.dumps(_redact(value, key), allow_nan=False).encode("ascii")
        if observe is not None:
            observe(value)
        return cleaned
    except RecursionError as exc:   # nested deeper than Python decodes, while another parser might: never passed on
        raise TooDeep from exc


class TurnRequests(list):
    """Per-turn usage list that also tracks the monotonic timestamp of the last upstream progress."""

    def __init__(self) -> None:
        super().__init__()
        self.last_activity: float = 0.0

    def touch(self, at: float | None = None) -> None:
        self.last_activity = time.monotonic() if at is None else at


class TooDeep(ValueError):
    """JSON nested past what the scrubber can read: the answer is refused, or the stream ends, rather than passed on
    scrubbed only literally."""


class Events:
    """A server-sent event stream cut into whole events, each with the key gone: literal anywhere, JSON-escaped in its
    data. Line endings (CRLF, CR or LF) become LF, and every BOM at the start of any line goes (the WHATWG parser
    drops one at the stream's start, Anthropic's SDK one at every line's), so no parser finds one left to strip and
    the fields read here are the fields any of them reads, blank lines included. A CR is a line end at once; an LF right after it, even in the next chunk,
    is dropped. A BOM split across chunks waits for its last byte."""

    def __init__(self, key: str, usage=None, on_activity=None):
        self.usage = usage
        self.on_activity = on_activity
        self.provisional = {}
        self.key, self.pending, self.after_cr = key, b"", False
        self.line_start, self.held = True, b""   # at the start of a line; the first bytes of a BOM seen there
        self.broken = False   # an event could not go on: the stream ends after the events before it

    def _observe(self, value):
        if not isinstance(value, dict):
            return
        kind = value.get("type")
        if self.on_activity is not None and kind not in (None, "ping", "error"):
            self.on_activity()
        if self.usage is None:
            return
        if kind == "error":
            self._invalidate()
        elif kind == "message_stop":
            self.usage.update(self.provisional)
        elif kind in ("message_start", "message_delta"):
            record_usage(value, self.provisional)

    def _invalidate(self):
        if self.usage is not None:
            self.usage.clear()
            self.usage = None

    def _unbom(self, data: bytes) -> bytes:
        data, self.held = self.held + data, b""
        out, i = bytearray(), 0
        while i < len(data):
            if self.line_start:
                if data.startswith(BOM, i):   # every leading BOM, not one: what goes out has none for a parser
                    i += len(BOM)             # to strip again, so it reads each line the way it was checked here
                    continue
                if len(data) - i < len(BOM) and BOM.startswith(data[i:]):
                    self.held = data[i:]
                    break
                self.line_start = False
                continue
            end = data.find(b"\n", i)
            if end < 0:
                out += data[i:]
                break
            out += data[i:end + 1]
            i, self.line_start = end + 1, True
        return bytes(out)

    def feed(self, chunk: bytes) -> list[bytes]:
        """The events this chunk completed, cleaned. An event that cannot go on (past `LONGEST_EVENT` in or out, or
        data not plainly JSON) sets `broken` and ends the list there: the events before it still go on, so what the
        caller gets does not depend on how the transport split the stream."""

        if not chunk or self.broken:
            return []
        if self.after_cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        self.after_cr = chunk.endswith(b"\r")
        self.pending += self._unbom(chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
        out = []
        try:
            while (end := self.pending.find(b"\n\n")) >= 0:
                if end > LONGEST_EVENT:   # measured before it is cleaned or sent, however it arrived
                    raise ValueError("an event past LONGEST_EVENT")
                out.append(clean_event(self.pending[:end], self.key, self._observe) + b"\n\n")
                self.pending = self.pending[end + 2:]
            # The first newline of a delimiter still waiting for its second is not part of the event.
            if len(self.pending) - self.pending.endswith(b"\n") > LONGEST_EVENT:
                raise ValueError("an event past LONGEST_EVENT")
        except ValueError:
            self._invalidate()
            self.broken, self.pending = True, b""
        return out

    def rest(self) -> bytes:
        """At the end of the stream: an unfinished event goes out cleaned."""

        rest, self.pending, self.held = self.pending + self.held, b"", b""   # a BOM never finished is just bytes
        try:
            return clean_event(rest, self.key, self._observe) if rest else b""
        except ValueError:
            self._invalidate()
            raise


def clean_event(event: bytes, key: str, observe=None) -> bytes:
    """One LF-framed event (without its blank line) with the key gone: literal in every field, and its data, which
    DeepSeek's Anthropic stream always sends as JSON, written again by `rewritten_json`. Data that is not plainly
    JSON raises ValueError, and the stream ends there."""

    event = event.replace(key.encode(), b"[key]")
    lines = event.split(b"\n")
    field = [line == b"data" or line.startswith(b"data:") for line in lines]
    data = [line[5:].removeprefix(b" ") for line, is_data in zip(lines, field) if is_data]
    if not data:
        return event
    fixed = rewritten_json(b"\n".join(data), key, observe)
    out = b"\n".join([line for line, is_data in zip(lines, field) if not is_data] + [b"data: " + fixed])
    if len(out) > LONGEST_EVENT:   # ASCII escapes can grow it sixfold: the whole event that goes out, measured as
        raise ValueError("an event past LONGEST_EVENT once written again")   # it came, before its blank line
    return out


def clean_body(body: bytes, key: str, usage=None) -> bytes:
    """A JSON answer written again by `rewritten_json` (ValueError when it is not plainly JSON, or past
    `LONGEST_BODY` once written); an empty one stays."""

    if not body.strip():
        return body
    observe = None if usage is None else lambda value: record_usage(value, usage)
    cleaned = rewritten_json(body, key, observe)
    if len(cleaned) > LONGEST_BODY:
        raise ValueError("an answer past LONGEST_BODY once written again")
    return cleaned


PART = 64 << 10   # bytes queued on a caller's connection at a time: a slow reader holds no more than this


async def send_body(writer: asyncio.StreamWriter, conn: h11.Connection, data: bytes) -> None:
    """`data` as the response body's next bytes, in parts of `PART`, each drained before the next is queued."""

    for at in range(0, len(data), PART):
        writer.write(conn.send(h11.Data(data=data[at:at + PART])))
        await drained(writer)


def error_kind(body: bytes, key: str) -> str:
    """The error's type and message from DeepSeek's JSON, decoded and redacted before it is cut short; `?` when it is
    not that shape."""

    try:
        error = json.loads(body.decode("utf-8")).get("error") or {}
        kind, said = error.get("type"), error.get("message")
    except (ValueError, AttributeError, RecursionError):
        return "?"
    if not isinstance(kind, (str, type(None))) or not isinstance(said, (str, type(None))):   # text only, never nested
        return "?"
    return f"{kind or '?'} — {said or ''}".replace(key, "[key]")[:300]


class Relay:
    def __init__(self, upstream: str, env: Path):
        if h11 is None:
            raise ModuleNotFoundError("DeepSeek relay requires h11 from requirements-chat.txt")
        # No pool, no cookie jar: each request opens its own connection, so nothing one turn leaves reaches the next.
        parts = urllib.parse.urlsplit(upstream)
        self.tls = ssl.create_default_context() if parts.scheme == "https" else None
        self.host, self.netloc, self.prefix = parts.hostname, parts.netloc, parts.path.rstrip("/")
        self.upstream_port = parts.port or (443 if self.tls else 80)
        self.env = env
        self.token = secrets.token_urlsafe(32)
        self._turns: dict[str, TurnRequests] = {}
        self._lock = threading.Lock()
        self.tasks: set[asyncio.Task] = set()
        self.writers: set[asyncio.StreamWriter] = set()   # until their transport is gone, not just their task
        self.reapers: set[asyncio.Task] = set()
        self.stopping = False   # set first thing in `_stop`: a connection accepted after it is aborted at once
        self.folder: Path | None = None
        self.loop = asyncio.new_event_loop()
        ready, failed = threading.Event(), []

        def run():
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(self._start())
            except BaseException as exc:   # handed to the constructor, which raises it
                failed.append(exc)
                return
            finally:
                ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, name="deepseek-relay", daemon=True)
        self.thread.start()
        ready.wait()
        if failed:
            self.thread.join()
            self.loop.close()
            raise failed[0]
        try:   # a construction that fails half way leaves neither the listener nor the token behind
            self.folder = Path(tempfile.mkdtemp(prefix="deepseek-relay-"))
            (self.folder / ".env").write_text(f"DEEPSEEK_API_KEY={self.token}\n", encoding="utf-8")
        except BaseException:
            self.close()
            raise

    async def _start(self) -> None:
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @contextmanager
    def measure(self, token: str):
        """A session token is valid only during its current turn. In-flight replies keep their original bucket."""
        requests = TurnRequests()
        with self._lock:
            self._turns[token] = requests
        try:
            yield requests
        finally:
            with self._lock:
                self._turns.pop(token)

    def _admit(self, headers: list[tuple[str, str]]) -> TurnRequests | None:
        """The request carries the token, at most once in each credential header, and no other credential."""

        given = {name: [v for k, v in headers if k == name]
                 for name in ("x-api-key", "authorization", "proxy-authorization")}
        sent = given["x-api-key"] + given["authorization"]
        if not sent or given["proxy-authorization"] or any(len(v) > 1 for v in given.values()):
            return None
        token = sent[0].removeprefix("Bearer ")
        if not all(v in (token, f"Bearer {token}") for v in sent):
            return None
        if token == self.token:
            return TurnRequests()
        with self._lock:
            return self._turns.get(token)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # A connection counts until its transport is gone, lingering included; full, or closing: aborted unread.
        if self.stopping or len(self.writers) >= WORKERS:
            writer.transport.abort()
            return
        task = asyncio.current_task()
        self.tasks.add(task)
        self.writers.add(writer)
        try:
            await self._serve(reader, writer)
        except TimeoutError:   # silent, or no longer reading, past `IDLE`: nothing to linger for
            writer.transport.abort()
        except (OSError, h11.ProtocolError):
            pass   # the caller broke off mid-message, or went away
        finally:
            self.tasks.discard(task)
            reaper = asyncio.ensure_future(self._reap(reader, writer))
            self.reapers.add(reaper)
            reaper.add_done_callback(self.reapers.discard)

    async def _reap(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """A lingering close: the answer is sent and the write side shut, then what the caller still sends (a body
        refused unread) is read away for `LINGER`, since closing with it unread resets the connection on Windows and
        the caller loses the answer. A caller that never reads is aborted after `IDLE`."""

        try:
            if writer.can_write_eof():
                writer.write_eof()
            async with asyncio.timeout(LINGER):
                await hangup(reader)
        except Exception:   # noqa: BLE001 - gone, aborted by `close`, or still sending: it closes all the same
            pass
        writer.close()
        try:
            async with asyncio.timeout(IDLE):
                await writer.wait_closed()
        except Exception:   # noqa: BLE001 - the same: nothing is left open past this
            writer.transport.abort()
        finally:
            self.writers.discard(writer)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = h11.Connection(h11.SERVER)

        # `asyncio.timeout`, never `wait_for`: on Python 3.11 `wait_for` can hand back a result that finished as the
        # task was cancelled, and the cancellation is lost.
        async def next_event():
            async with asyncio.timeout(IDLE):
                while (event := conn.next_event()) is h11.NEED_DATA:
                    conn.receive_data(await reader.read(65536))
                return event

        try:
            request = await next_event()
        except h11.RemoteProtocolError:   # two different lengths, a broken chunk header, and the like
            return await answer(None, writer, 400, "DeepSeek 중계: 요청 형식이 틀렸다")
        if not isinstance(request, h11.Request):
            return None
        headers = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in request.headers]
        path, method = request.target.decode("latin-1"), request.method.decode("latin-1")

        def fail(status: int, message: str):   # a HEAD's answer carries no body, or h11 refuses to send it
            return answer(conn, writer, status, message, head=method == "HEAD")

        turn = self._admit(headers)
        if turn is None:   # before any body is read
            return await fail(401, "DeepSeek 중계: 이 앱이 준 토큰이 아니다")
        if method not in ("GET", "POST"):
            return await fail(405, f"DeepSeek 중계가 넘기지 않는 방식: {method}")
        if not path.startswith("/v1/"):
            return await fail(404, f"DeepSeek 중계가 넘기지 않는 경로: {path}")
        declared = [v for k, v in headers if k == "content-length"]
        # h11 refuses lengths that disagree and merges equal ones (RFC 9110 section 8.6); chunked never comes in.
        if any(k == "transfer-encoding" for k, _ in headers):
            return await fail(400, "DeepSeek 중계: 본문을 나눠 보내지 마라")
        if method == "GET" and declared and int(declared[0]) != 0:
            return await fail(400, "DeepSeek 중계: GET 에는 본문이 없다")
        if method == "POST" and not declared:
            return await fail(411, "DeepSeek 중계: 본문 길이가 없다")
        if declared and int(declared[0]) > LARGEST:   # h11 has already refused a length that is not a number
            return await fail(413, "DeepSeek 중계: 요청이 너무 크다")
        body = bytearray()
        # A caller that hangs up before its body is whole makes h11 raise: nothing half sent goes on.
        while not isinstance(event := await next_event(), h11.EndOfMessage):
            body += event.data
        key = settings.deepseek_key(self.env)
        if not key:
            return await fail(503, settings.MISSING_DEEPSEEK_KEY)
        work = asyncio.ensure_future(self._forward(conn, writer, method, path, headers, bytes(body), key, turn))
        gone = asyncio.ensure_future(hangup(reader))
        try:
            await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:   # the caller gone: the exchange with DeepSeek is cancelled wherever it stands
            for task in (work, gone):
                task.cancel()
            await asyncio.gather(work, gone, return_exceptions=True)

    async def _forward(self, conn, writer, method: str, path: str, headers, body: bytes, key: str, turn: list) -> None:
        """One fresh connection to DeepSeek for this request, owned by this task: cancelling the task anywhere
        (connecting, the TLS handshake, sending, waiting, streaming) closes it, since asyncio closes a transport
        whose setup is cancelled and the `finally` aborts it after."""

        dropped = nominated(headers)
        sent = [(k, v) for k, v in headers if k in FORWARD and k not in dropped]
        sent += [("host", self.netloc), ("x-api-key", key), ("authorization", f"Bearer {key}"),
                 ("accept-encoding", "identity"), ("connection", "close")]
        if method == "POST":
            sent.append(("content-length", str(len(body))))
        try:
            async with asyncio.timeout(CONNECT):
                up_reader, up_writer = await asyncio.open_connection(self.host, self.upstream_port, ssl=self.tls)
        except (OSError, asyncio.TimeoutError) as exc:
            return await answer(conn, writer, 502, f"DeepSeek 에 닿지 못했다 — {type(exc).__name__}")
        up = h11.Connection(h11.CLIENT)

        async def next_up():
            while (event := up.next_event()) is h11.NEED_DATA:
                async with asyncio.timeout(UPSTREAM):
                    up.receive_data(await up_reader.read(65536))
            return event

        try:
            up_writer.write(up.send(h11.Request(method=method, target=self.prefix + path, headers=octets(sent)))
                            + (up.send(h11.Data(data=body)) if body else b"") + up.send(h11.EndOfMessage()))
            await drained(up_writer)
            while isinstance(reply := await next_up(), h11.InformationalResponse):
                pass
            if not isinstance(reply, h11.Response):
                raise ConnectionError("DeepSeek closed before it answered")
            usage = None
            if method == "POST" and path.partition("?")[0] == "/v1/messages" and reply.status_code == 200:
                usage = {}
                turn.append(usage)
            await self._stream(conn, writer, reply, next_up, key, usage, on_activity=getattr(turn, "touch", None))
        except (OSError, asyncio.TimeoutError, h11.ProtocolError) as exc:
            if conn.our_state is h11.SEND_RESPONSE:
                await answer(conn, writer, 502, f"DeepSeek 에 닿지 못했다 — {type(exc).__name__}")
            # once the headers have gone out, the caller sees a stream that ends early: nothing more is written
        finally:
            up_writer.transport.abort()

    async def _stream_json(self, conn, writer, start: h11.Response, chunks, key: str, usage, on_activity) -> None:
        body = bytearray()   # one JSON answer, cleaned whole before a byte of it goes out
        async for chunk in chunks():
            body += chunk
            if len(body) > LONGEST_BODY:
                return await answer(conn, writer, 502, "DeepSeek 의 답이 너무 크다 — 넘기지 않는다")
        # What is not plainly JSON the scrubber cannot read the way a client might: it does not go on. Written
        # again before any of the answer is sent.
        try:
            cleaned = clean_body(bytes(body), key, usage)
        except ValueError:
            return await answer(conn, writer, 502, "DeepSeek 의 답이 읽을 수 있는 JSON 이 아니다 — 넘기지 않는다")
        if on_activity is not None:
            on_activity()
        writer.write(conn.send(start))
        await send_body(writer, conn, cleaned)
        writer.write(conn.send(h11.EndOfMessage()))
        return await drained(writer)

    async def _stream(self, conn, writer, reply: h11.Response, next_up, key: str, usage, on_activity=None) -> None:
        async def chunks():
            while isinstance(event := await next_up(), h11.Data):
                yield bytes(event.data)

        back = [(k.decode("latin-1").lower(), v.decode("latin-1").replace(key, "[key]")) for k, v in reply.headers]
        dropped = nominated(back)
        kept = [(k, v) for k, v in back if k not in dropped and (k in BACK or k.startswith(BACK_PREFIX))]
        if 300 <= reply.status_code < 400:   # handed on, a client that follows it would leave the relay
            return await answer(conn, writer, 502, "DeepSeek 이 요청을 다른 곳으로 돌렸다 — 따라가지 않는다")
        if reply.status_code >= 400:   # the relay's own words: whatever upstream or a proxy wrote stays here
            said = bytearray()
            async for chunk in chunks():
                said += chunk
                if len(said) >= 1 << 20:
                    break
            return await answer(conn, writer, reply.status_code,
                                f"DeepSeek 오류 {reply.status_code}: {error_kind(bytes(said), key)}", kept)
        kind = media_type(back)
        if kind is None or not plain(back):   # a body the scrubber cannot read the way the caller will never goes on
            return await answer(conn, writer, 502, "DeepSeek 의 답 형식이 모호하거나 압축돼 있다 — 넘기지 않는다")
        start = h11.Response(status_code=reply.status_code, headers=octets(kept + [("connection", "close")]))
        if kind != "text/event-stream":
            return await self._stream_json(conn, writer, start, chunks, key, usage, on_activity)
        writer.write(conn.send(start))
        await drained(writer)
        events = Events(key, usage, on_activity=on_activity)
        async for chunk in chunks():
            ready = events.feed(chunk)   # a whole event goes on the moment it is complete
            if ready:
                await send_body(writer, conn,b"".join(ready))
            if events.broken:   # past `LONGEST_EVENT`, or data not plainly JSON (`TooDeep` included)
                return None   # the stream ends there, unfinished, which the caller can tell
        try:
            rest = events.rest()
        except ValueError:
            return None
        if rest:
            await send_body(writer, conn,rest)
        writer.write(conn.send(h11.EndOfMessage()))
        await drained(writer)

    async def _stop(self) -> None:
        self.stopping = True   # before the listener closes: a handler already queued aborts its connection
        self.server.close()
        await asyncio.sleep(0)   # let queued handlers run into `stopping`
        for writer in list(self.writers):   # a caller that stopped reading holds nothing open past this
            writer.transport.abort()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for writer in list(self.writers):   # those the cancelled tasks just handed to `_reap`
            writer.transport.abort()
        await asyncio.gather(*self.reapers, return_exceptions=True)
        await self.server.wait_closed()

    def close(self) -> None:
        if self.thread.is_alive():
            try:
                asyncio.run_coroutine_threadsafe(self._stop(), self.loop).result(JOIN)
            except Exception as exc:   # noqa: BLE001 - the loop stops and the folder goes regardless, on record
                errorlog.record("deepseek-relay", exc, stage="stop")
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(JOIN)
            if self.thread.is_alive():
                errorlog.record("deepseek-relay", "the relay's loop thread did not stop", stage="join")
        if not self.thread.is_alive() and not self.loop.is_closed():
            self.loop.close()
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)


async def hangup(reader: asyncio.StreamReader) -> None:
    """Returns when the caller hangs up (the person pressed Stop); whatever it sends after its request is ignored."""

    while await reader.read(65536):
        pass


async def answer(conn: h11.Connection | None, writer: asyncio.StreamWriter, status: int, message: str,
                 kept=(), head: bool = False) -> None:
    """The relay's own JSON error, then the connection closes. `conn` is None once h11 has refused the request; a
    HEAD gets the status and headers alone."""

    # ASCII escapes: a lone surrogate an upstream message carried cannot stop the status from going out.
    payload = json.dumps({"type": "error", "error": {"type": "api_error", "message": message}}).encode("ascii")
    headers = [(k, v) for k, v in kept if k != "content-type"]
    headers += [("content-type", "application/json"), ("content-length", str(len(payload))), ("connection", "close")]
    try:
        if conn is None:
            head = f"HTTP/1.1 {status} Error\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers) + "\r\n"
            writer.write(head.encode("latin-1") + payload)
        else:
            sent = conn.send(h11.Response(status_code=status, headers=octets(headers)))
            writer.write(sent + (b"" if head else conn.send(h11.Data(data=payload))) + conn.send(h11.EndOfMessage()))
        await drained(writer)
    except (OSError, TimeoutError):
        pass
