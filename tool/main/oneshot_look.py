"""oneshot S7's shooting harness: the built app started by its `live_cmd`, every screen shot at every viewport
in every state, and the mechanical findings read off the pages. A server routine, never a model.

`docs/plans/oneshot/4-frontend.md` ("Look: the shooting harness") is the design. The build fixes the
conventions it relies on: the app serves its screens and its API on one port, the port and the data folder
come from `PORT` and `APP_DATA_DIR`, each screen is served at its own route (`/months`), and `e2e/seed.json` lists the
API calls that fill it. A placement or console finding is high by definition.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from common import masked, process, shell, within

from . import ui_page_audit
from .oneshot_screens import VIEWPORTS, api_paths

READY_SECONDS = 180
PAGE_MS = 15_000
SETTLE_MS = 800
MAX_CLICKS = 15
CLICKABLE = "a, button, [role=button], [role=tab], [role=menuitem], summary"
SEED = "e2e/seed.json"
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
LOG_LIMIT = 4000


class LaunchFailed(ValueError):
    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind


def excerpt(text: str, limit: int = LOG_LIMIT) -> str:
    """Plain log text, keeping both the first error and the end of a long build."""

    text = ANSI.sub("", text).strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head - 5
    if tail <= 0:
        return text[:limit]
    return text[:head] + "\n...\n" + text[-tail:]


def finding(severity: str, sid: str, view: str, state: str, what: str) -> dict:
    return {"severity": severity, "screen": sid, "viewport": view, "state": state, "what": what}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def never() -> bool:
    return False


def halted(stopped) -> None:
    if stopped():
        raise ValueError("화면 검사 중에 멈췄다 — [재개] 로 빌드부터 다시 검사한다")


class _Row(ctypes.Structure):   # MIB_TCPROW_OWNER_PID
    _fields_ = [(n, ctypes.c_uint32) for n in ("state", "local", "port", "remote", "remote_port", "pid")]


class _Row6(ctypes.Structure):   # MIB_TCP6ROW_OWNER_PID
    _fields_ = [("local", ctypes.c_ubyte * 16), ("scope", ctypes.c_uint32), ("port", ctypes.c_uint32),
                ("remote", ctypes.c_ubyte * 16), ("remote_scope", ctypes.c_uint32), ("remote_port", ctypes.c_uint32),
                ("state", ctypes.c_uint32), ("pid", ctypes.c_uint32)]


def listeners(port: int) -> set[int] | None:
    """The pids listening on TCP `port`, IPv4 and IPv6, or `None` where this system has no table to read.
    A pid of 0 stands for a listener whose owner this process cannot see. A table that cannot be read
    raises `OSError`: not knowing is never taken for "nobody else"."""

    if os.name == "nt":
        found = set()
        table = ctypes.windll.iphlpapi.GetExtendedTcpTable
        for family, row in ((socket.AF_INET, _Row), (socket.AF_INET6, _Row6)):
            for _ in range(3):   # the table can grow between asking its size and reading it
                size = ctypes.c_uint32(0)
                table(None, ctypes.byref(size), False, family, 3, 0)   # TCP_TABLE_OWNER_PID_LISTENER
                buf = ctypes.create_string_buffer(size.value + 4096)
                size = ctypes.c_uint32(len(buf))
                if not table(buf, ctypes.byref(size), False, family, 3, 0):
                    break
            else:
                raise OSError(f"TCP 리스너 표를 읽지 못했다 (포트 {port})")
            count = ctypes.c_uint32.from_buffer(buf).value
            rows = (row * count).from_buffer(buf, ctypes.sizeof(ctypes.c_uint32))   # after `dwNumEntries`
            found |= {r.pid for r in rows if socket.ntohs(r.port & 0xFFFF) == port}
        return found
    if not Path("/proc/net/tcp").is_file():   # ponytail: macOS has no /proc; the launcher check stands alone
        return None
    inodes = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        if name.endswith("6") and not Path(name).is_file():   # a kernel without IPv6
            continue
        for line in Path(name).read_text().splitlines()[1:]:   # unreadable: `OSError`, as above
            cols = line.split()
            if cols[3] == "0A" and int(cols[1].rsplit(":", 1)[1], 16) == port:   # LISTEN
                inodes.add(f"socket:[{cols[9]}]")
    found, seen = set(), set()
    for proc in Path("/proc").iterdir() if inodes else ():
        if proc.name.isdigit():
            try:
                held = {os.readlink(fd) for fd in (proc / "fd").iterdir()} & inodes
            except OSError:   # another user's process, or gone
                continue
            if held:
                found.add(int(proc.name))
                seen |= held
    return found | ({0} if inodes - seen else set())   # a listener with no owner found is nobody's we know


class _Entry(ctypes.Structure):   # PROCESSENTRY32W
    _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32),
                ("heap", ctypes.c_size_t), ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32),
                ("parent", ctypes.c_uint32), ("priority", ctypes.c_long), ("flags", ctypes.c_uint32),
                ("exe", ctypes.c_wchar * 260)]


if os.name == "nt":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    _k32.CreateToolhelp32Snapshot.argtypes = (ctypes.c_uint32, ctypes.c_uint32)
    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    _k32.OpenProcess.restype = ctypes.c_void_p
    _k32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    _k32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    _k32.CloseHandle.argtypes = (ctypes.c_void_p,)


def parents() -> dict[int, int]:
    """Every process's parent pid, from one Toolhelp snapshot; empty when no snapshot is taken."""

    snap = _k32.CreateToolhelp32Snapshot(2, 0)   # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        return {}
    found: dict[int, int] = {}
    try:
        entry = _Entry(size=ctypes.sizeof(_Entry))
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            found[entry.pid] = entry.parent
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    return found


class Tree:
    """The app's processes. On POSIX its process group (`process.contained`). On Windows the job does
    not hold them all: a packaged launcher such as the Store's `pwsh` starts its children outside it.
    So a watcher follows them by parent pid while the app runs and keeps a handle on each one found;
    a held handle keeps its pid from being reused, so a child whose parent has exited is still traced
    through that parent, and the handles are what `reap` kills.
    ponytail: a process that starts a child and exits within one watch interval is missed with it."""

    WATCH_SECONDS = 0.2

    def __init__(self, proc, job) -> None:
        self.proc, self.job, self.held = proc, job, {}   # pid → handle
        self.lock, self.done, self.watcher = threading.Lock(), threading.Event(), None
        if os.name == "nt":
            self.watcher = threading.Thread(target=self.watching, daemon=True, name="oneshot-look-tree")
            self.watcher.start()

    def watching(self) -> None:
        while not self.done.wait(self.WATCH_SECONDS):
            self.watch()

    def watch(self) -> None:
        parent = parents()
        with self.lock:
            known, more = {self.proc.pid, *self.held}, True   # `Popen` holds the launcher's own handle
            while more:
                more = {p for p, up in parent.items() if up in known and p not in known and p != up}
                for pid in more:
                    if handle := _k32.OpenProcess(0x1001, False, pid):   # QUERY_LIMITED_INFORMATION | TERMINATE
                        self.held[pid] = handle
                known |= set(self.held)
                more &= set(self.held)   # an unopened pid may be reused: nothing is traced through it

    def owns(self, pids: set[int]) -> bool:
        if os.name != "nt":
            try:
                return all(pid and os.getpgid(pid) == self.job for pid in pids)
            except OSError:
                return False
        self.watch()
        with self.lock:
            return pids <= {self.proc.pid, *self.held}

    def reap(self) -> None:
        """Every process of the app killed: the job's, and on Windows each one the watcher holds."""

        self.done.set()
        if self.watcher:   # a scan still running would register a handle after the kill: let it land first
            self.watcher.join()
            self.watch()
        process.terminated(self.job)
        if self.proc.poll() is None:
            self.proc.kill()
        with self.lock:
            for handle in self.held.values():
                _k32.TerminateProcess(handle, 1)
                _k32.CloseHandle(handle)
            self.held.clear()


def owned(apps: Tree, port: int) -> bool | None:
    """Whether something listens on `port` and every listener is one of the app's processes; `None`
    while nobody listens yet, or while the table cannot be read."""

    try:
        found = listeners(port)
    except OSError:
        return None   # not knowing sends nothing; the deadline ends a table that never reads
    if found is None:
        return True   # nothing to read on this system: the launcher's being alive is the check
    if not found:
        return None
    return apps.owns(found)


def _ipv6_only(port: int, ipv6_since: float | None, read_log) -> float | None:
    try:
        with socket.create_connection(("::1", port), timeout=0.5):
            ipv6_since = ipv6_since or time.monotonic()
    except OSError:
        return None
    if ipv6_since and time.monotonic() - ipv6_since >= 3:
        raise LaunchFailed("bind", f"[::1]:{port} 만 응답합니다. --host 127.0.0.1 을 지정하세요.\n"
                           + read_log()) from None
    return ipv6_since


def _remove_log(path):
    # Windows job termination is asynchronous. Children can briefly retain inherited handles.
    for delay in (0.02, 0.05, 0.1, 0.2, 0.5, 1):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(delay)
    with suppress(OSError):
        path.unlink(missing_ok=True)


@contextmanager
def served(tree: Path, cmd: str, data: Path, stopped=never, base: dict | None = None, *,
           port=None, ready_path="/", on_log: Callable[[Callable[[], str]], None] | None = None):
    """The app running from `cmd` in `tree` on a free port with its data in `data`: its URL.
    Every process it started is killed on the way out; a tree it cannot own is never started, and
    a port another program took meanwhile is refused before a request goes to it. `base` is the environment it
    starts from, the server's own when `None`."""

    port = port or free_port()
    ipv6_since = None
    env = {**(os.environ if base is None else base), "PORT": str(port), "APP_DATA_DIR": str(data), "PYTHONUNBUFFERED": "1"}
    argv, use_shell = shell.launch("gate", command=cmd)
    with ExitStack() as stack:
        log = tempfile.NamedTemporaryFile("w+", encoding="utf-8", errors="replace", delete=False)
        path = Path(log.name)
        stack.callback(_remove_log, path)
        stack.enter_context(log)

        def read_log():
            # Seeking the inherited handle would also move the writer's file offset.
            return excerpt(path.read_text(encoding="utf-8", errors="replace"))

        if on_log:
            on_log(read_log)
        proc = subprocess.Popen(argv, shell=use_shell, cwd=tree, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
                                **{**process.background_options(), "creationflags":
                                   process.background_options().get("creationflags", 0) | process.SUSPENDED})
        job = process.contained(proc)
        apps = Tree(proc, job)
        stack.callback(apps.reap)
        if not job:   # its children would outlive the kill, holding the port and the data folder
            proc.kill()
            proc.wait()
            raise LaunchFailed("tree", "`live_cmd` 의 프로세스 트리를 묶지 못해 앱을 띄우지 않았다")
        process.resumed(proc)
        url, deadline = f"http://127.0.0.1:{port}", time.monotonic() + READY_SECONDS
        while True:
            halted(stopped)
            mine = owned(apps, port)
            if mine is False:   # the seed's writes would go to that program
                raise LaunchFailed("port", f"다른 프로그램이 포트 {port} 를 잡았다 — 앱이 띄운 프로세스가 아니라 요청을 보내지 않았다")
            if mine and proc.poll() is None:   # an answer from a port whose launcher exited is someone else's
                try:
                    with urllib.request.urlopen(url + ready_path, timeout=5) as answer:
                        if answer.status == 200 and proc.poll() is None:
                            break
                except (urllib.error.URLError, OSError) as exc:
                    ipv6_since = (_ipv6_only(port, ipv6_since, read_log)
                                  if isinstance(getattr(exc, "reason", exc), ConnectionRefusedError) else None)
                else:
                    ipv6_since = None
            else:
                ipv6_since = None
            if proc.poll() is not None or time.monotonic() > deadline:
                code = proc.poll()   # None: still running at the deadline, a first build for instance
                why = f"{READY_SECONDS}초 안에 응답하지 않았다 — 명령은 아직 실행 중이었다 (첫 빌드가 길 수 있다)" \
                    if code is None else f"명령이 먼저 끝났다 (종료 코드 {code})"
                raise LaunchFailed("timeout" if code is None else "exited",
                                   f"`live_cmd` 가 {url}{ready_path} 에 앱을 띄우지 못했다 — {why}\n\n{read_log()}")
            time.sleep(0.5)
        yield url


def seeded(tree: Path, url: str, seed: str = SEED) -> None:
    """`seed` (`e2e/seed.json` unless named) replayed through the API: the `full` state, made the way a person
    would make it."""

    file = (tree / seed).resolve()
    if not file.is_relative_to(tree.resolve()):   # a named file is the repository's own
        raise LaunchFailed("seed", f"`{seed}` 는 저장소 밖을 가리킨다")
    try:
        calls = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchFailed("seed", f"`{seed}` 가 없거나 JSON 이 아니다 — {exc}") from exc
    if not isinstance(calls, list) or not calls or not all(
            isinstance(c, dict) and isinstance(c.get("method"), str) and isinstance(c.get("path"), str)
            and c["path"].startswith("/") for c in calls):
        raise LaunchFailed("seed", f"`{seed}` 는 `{{method, path, body}}` 호출의 비지 않은 목록이다")
    for c in calls:
        body = json.dumps(c["body"]).encode("utf-8") if "body" in c else None
        request = urllib.request.Request(url + c["path"], data=body, method=c["method"].upper(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30):
                pass
        except (urllib.error.URLError, OSError) as exc:
            raise LaunchFailed("seed", f"`{seed}` 의 `{c['method']} {c['path']}` 가 실패했다 — {exc}") from exc


def opened(browser, url: str, route: str, view: str, state: str, api: re.Pattern, found: list[str]):
    """A page at `route`, its API answering as `state` asks: `loading` never answers, `error` answers 500."""

    width, height = VIEWPORTS[view]
    page = browser.new_page(viewport={"width": width, "height": height})
    held = []

    def routed(r) -> None:
        path = urllib.parse.urlsplit(r.request.url).path
        if r.request.resource_type in ("fetch", "xhr") and api.fullmatch(path):
            if state == "loading":
                held.append(r)   # never answered while the shot is taken
                return
            if state == "error":
                r.fulfill(status=500, content_type="application/json", body='{"detail": "error"}')
                return
        r.continue_()

    # A failed request logs a console error by itself, so `error` counts uncaught errors only.
    if state != "error":
        page.on("console", lambda m: m.type == "error" and found.append(f"콘솔 오류 {m.text[:200]}"))
    page.on("pageerror", lambda e: found.append(f"페이지 오류 {str(e)[:200]}"))
    page.route("**/*", routed)
    page.goto(f"{url}{route}", wait_until="domcontentloaded", timeout=PAGE_MS)
    if state != "loading":
        try:
            page.wait_for_load_state("networkidle", timeout=PAGE_MS)
        except Exception:   # a page that keeps polling is shot as it stands  # noqa: BLE001
            pass
    page.wait_for_timeout(SETTLE_MS)
    return page


# Shown and inside the viewport as it stands: `is_visible` alone counts an element far below the fold.
IN_VIEW = """el => { const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth; }"""


def in_view(element) -> bool:
    return element.is_visible() and element.evaluate(IN_VIEW)


def visible(page, fid: str) -> bool:
    found = page.locator(f'[data-feature="{fid}"]')
    return any(in_view(found.nth(i)) for i in range(min(found.count(), 5)))


def one_click(browser, url: str, route: str, view: str, api: re.Pattern, fid: str, stopped=never) -> bool:
    """Whether some single click on the first screen, on a control in view without scrolling, makes the
    feature visible in view, there or where it leads."""

    page = opened(browser, url, route, view, "full", api, [])
    try:
        n = min(page.locator(CLICKABLE).count(), MAX_CLICKS)
    finally:
        page.close()
    for i in range(n):
        halted(stopped)
        page = opened(browser, url, route, view, "full", api, [])
        try:
            target = page.locator(CLICKABLE).nth(i)
            if not in_view(target):   # Playwright would scroll to it: that is more than one click
                continue
            target.click(timeout=3_000)
            page.wait_for_timeout(SETTLE_MS)
            if visible(page, fid):
                return True
        except Exception:   # a control that cannot be clicked opens nothing  # noqa: BLE001
            continue
        finally:
            page.close()
    return False


def placement(browser, url: str, front: dict, frequency: dict, view: str, api: re.Pattern,
              stopped=never) -> list[dict]:
    """The owner's map read from the DOM in the `full` state; each breach is high."""

    first = next(s for s in front["screens"] if s["primary"])
    out = []
    page = opened(browser, url, first["route"], view, "full", api, [])
    try:
        on_first = {f: visible(page, f) for f in frequency}
        present = {f: page.locator(f'[data-feature="{f}"]').count() > 0 for f in frequency}
    finally:
        page.close()
    for f, cls in frequency.items():
        if cls == "every" and not on_first[f]:
            out.append(finding("high", first["id"], view, "full", f"늘 쓰는 기능 `{f}` 가 첫 화면에 바로 보이지 않는다"))
        if cls in ("rarely", "never") and present[f]:
            out.append(finding("high", first["id"], view, "full", f"`{f}` 는 첫 화면에 없어야 한다"))
        if cls == "sometimes" and not on_first[f] and not one_click(browser, url, first["route"], view, api, f, stopped):
            out.append(finding("high", first["id"], view, "full", f"가끔 쓰는 기능 `{f}` 가 한 번 눌러서 보이지 않는다"))
    return out


def look(tree: Path, cmd: str, front: dict, frequency: dict, ops: list[str], views: list[str],
         folder: Path, stopped=never, *, env: dict | None = None, hide: dict[str, str] | None = None) -> list[dict]:
    """Every screen at every viewport in `empty`, `full`, `loading` and `error`, shot into `folder` as
    `<screen>-<viewport>-<state>.png`; the findings, the placement check's included. The app starts from `env`,
    and neither a finding nor a refusal carries a value of `hide` (`common.masked`)."""

    try:
        found = _looked(tree, cmd, front, frequency, ops, views, folder, stopped, env, hide)
    except ValueError as exc:
        raise ValueError(masked(str(exc), hide)) from None
    return [{**f, "what": masked(f["what"], hide)} for f in found]   # the rest are the run's own names


def _looked(tree: Path, cmd: str, front: dict, frequency: dict, ops: list[str], views: list[str],
            folder: Path, stopped, env: dict | None, hide: dict[str, str] | None = None) -> list[dict]:
    from playwright.sync_api import sync_playwright

    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    api, findings = api_paths(ops), []
    shown: dict[str, bool] = {f: False for f in frequency}
    with tempfile.TemporaryDirectory() as scratch, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="chromium")
        try:
            for data_state, states in (("empty", ["empty"]), ("full", ["full", "loading", "error"])):
                data = Path(scratch) / data_state
                data.mkdir()
                with served(tree, cmd, data, stopped, env) as url:
                    if data_state == "full":
                        seeded(tree, url)
                    for s in front["screens"]:
                        mock = None
                        if front.get("ui_improve") and data_state == "full":
                            mock = within(tree, "docs", "design", "mock", f"{s['id']}.html")
                            if not mock or not mock.is_file():
                                raise LaunchFailed("mock", f"{s['id']} 채택 목업을 읽을 수 없다")
                        for view in views:
                            for state in states:
                                halted(stopped)   # a stop ends the look: the app and the browser go below
                                findings += shot(browser, url, s, view, state, api, folder, shown, hide, mock)
                    if data_state == "full":
                        for view in views:
                            findings += placement(browser, url, front, frequency, view, api, stopped)
        finally:
            browser.close()
    first = next(s for s in front["screens"] if s["primary"])
    for f, cls in frequency.items():
        if cls == "never" and shown[f]:
            findings.append(finding("high", first["id"], views[0], "full", f"화면에 없기로 한 `{f}` 가 화면에 있다"))
        if cls != "never" and not shown[f]:
            findings.append(finding("high", first["id"], views[0], "full", f"`{f}` 가 어느 화면에도 없다"))
    return findings


# The text a frame carries, drawn or not, as separate streams: the text and CDATA nodes outside code of its document
# and of each open shadow root, joined so a value split across elements reads as one; beside each, its rendered
# text, where hidden text between two visible parts no longer splits them: the nodes `innerText`'s rule keeps (laid
# out, their element's `visibility` visible; never the getter, which on a hidden root reads stylesheets); as
# `values`, the value, placeholder and alt of its fields and images. Matching is a union and ignores case, so no
# `text-transform` hides a value. A secret in hidden text has reached the browser all the same. Never markup or a
# stylesheet, which a short secret would match on a clean page.
SHOWN = """() => {
  const code = new Set(['SCRIPT', 'STYLE', 'TEMPLATE', 'NOSCRIPT']), texts = [], values = [];
  const outside = (n, root) => {
    for (let p = n.parentNode; p && p !== root; p = p.parentNode)
      if (code.has(String(p.nodeName).toUpperCase())) return false;
    return true;
  };
  const drawn = n => {   // a node's text where it is drawn, else null
    const range = document.createRange(), el = n.parentElement || n.parentNode.host;
    range.selectNodeContents(n);
    const shown = range.getClientRects().length && (!el || getComputedStyle(el).visibility === 'visible');
    return shown ? n.data : null;
  };
  const plain = (root, read = n => n.data) => { const out = [], walk = document.createTreeWalker(root,
    NodeFilter.SHOW_TEXT | NodeFilter.SHOW_CDATA_SECTION);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const text = outside(n, root) ? read(n) : null;
      if (text !== null) out.push(text);
    }
    return out.join(''); };
  const read = root => [plain(root), plain(root, drawn)];
  texts.push(...read(document));
  const visit = root => {
    for (const el of root.querySelectorAll('*')) {
      for (const a of ['value', 'placeholder', 'alt']) if (el.hasAttribute(a)) values.push(el.getAttribute(a));
      if (typeof el.value === 'string') values.push(el.value);
      if (el.shadowRoot) { texts.push(...read(el.shadowRoot)); visit(el.shadowRoot); }
    }
  };
  visit(document);
  return {texts, values};
}"""
# Each frame's document, marked on first sight: a frame showing another document since gets another mark.
DOCUMENT = "() => document.__look ??= performance.timeOrigin + '-' + Math.random()"


@contextmanager
def still(page):
    """No script of `page` or of any of its frames runs inside, so what is read there is what a screenshot taken
    there shows. A frame in another process gets its own session; one in the page's stops with the page."""

    from playwright.sync_api import Error

    sessions = [page.context.new_cdp_session(page)]
    for frame in page.frames[1:]:
        try:
            sessions.append(page.context.new_cdp_session(frame))
        except Error:   # in the page's process
            pass
    for s in sessions:
        s.send("Emulation.setScriptExecutionDisabled", {"value": True})
    # An animation not started yet, held, starts later in its before phase, so the picture and the read differ:
    # every one starts first. ponytail: a second at most, then held as it is
    for _ in range(40):
        try:
            if not any(f.evaluate("() => document.getAnimations().some(a => a.pending)") for f in page.frames):
                break
        except Error:   # a frame gone: the read after says so
            break
        time.sleep(0.025)
    for s in sessions:
        s.send("Animation.setPlaybackRate", {"playbackRate": 0})   # a CSS animation can show or hide rendered text
    try:
        yield
    finally:
        for s in sessions:
            try:
                s.send("Emulation.setScriptExecutionDisabled", {"value": False})
                s.send("Animation.setPlaybackRate", {"playbackRate": 1})
                s.detach()
            except Error:   # a frame gone with the page
                pass


def secrets_shown(page, hide: dict[str, str]) -> str:
    """Why `page` now carries a value of `hide` in its text, naming only its label, or empty."""

    from playwright.sync_api import Error

    from . import oneshot_needs   # it reaches the stages that import this module

    try:
        read = [frame.evaluate(SHOWN) for frame in page.frames]
        texts, values = [t for r in read for t in r["texts"]], [v for r in read for v in r["values"]]
        if not all(isinstance(x, str) for x in texts + values):
            raise TypeError
    except (Error, TypeError, KeyError):
        return "화면의 프레임 하나를 읽지 못해 비밀 값이 보이지 않는지 확인하지 못했다"
    # A value as spelled, or in any casing `text-transform` can draw
    return shown_secret(oneshot_needs.carried(texts, values, hide))


def shown_secret(leaked: list[str]) -> str:
    """The finding for a screen whose text holds the secrets `leaked` names, or empty."""

    if leaked:
        return f"화면이 담은 글자에 비밀 값 {', '.join(leaked)} 이 들어 있다 — 비밀은 서버에서만 쓰고 화면에 내보내지 않는다"
    return ""


def documents(page) -> list[str] | None:
    from playwright.sync_api import Error

    try:
        return [frame.evaluate(DOCUMENT) for frame in page.frames]
    except Error:   # a frame gone while it was read
        return None


def same_picture(page, hide: dict[str, str], picture: str) -> str:
    """Write the screenshot of a still `page` to `picture` when what was read is what was shot: no value of `hide`
    shows, and every frame still holds the document read, since a refresh navigates with scripts off. Else why."""

    for _ in range(3):
        if (before := documents(page)) is None:
            continue
        if why := secrets_shown(page, hide):
            return why
        data = page.screenshot(full_page=True)
        if documents(page) == before:
            Path(picture).write_bytes(data)
            return ""
    return "찍는 동안 화면이 다른 문서로 바뀌어 비밀 값이 보이지 않는지 확인하지 못했다"


EDITABLE = ("input:visible:enabled:not([readonly]):not([type=button],[type=submit],[type=reset],[type=image]), "
            "textarea:visible:enabled:not([readonly]), select:visible:enabled, [contenteditable=true]:visible")


def mock_fields(browser, mock: Path, viewport: dict) -> int:
    """Compare rendered fields without running the mock's scripts or fetching external resources."""
    page = browser.new_page(viewport=viewport, java_script_enabled=False)
    try:
        page.route("**/*", lambda route: route.abort())
        page.set_content(mock.read_text(encoding="utf-8"), timeout=PAGE_MS)
        return page.locator(EDITABLE).count()
    finally:
        page.close()


def shot(browser, url: str, s: dict, view: str, state: str, api: re.Pattern, folder: Path, shown: dict,
         hide: dict[str, str] | None = None, mock: Path | None = None) -> list[dict]:
    """One screen shot. With `hide`, the page is still while it is read and shot, and a screen that could show
    one of its values is a high finding and is never shot, since the critic sends its picture to a model."""

    errors: list[str] = []
    page = opened(browser, url, s["route"], view, state, api, errors)
    try:
        picture = str(folder / f"{s['id']}-{view}-{state}.png")
        if not hide:
            page.screenshot(path=picture, full_page=True)
        else:
            # ponytail: text only; a secret drawn into a canvas, an image or a stylesheet's `content` is not seen
            with still(page):
                errors += [why for why in [same_picture(page, hide, picture)] if why]
        wide = page.evaluate("document.documentElement.scrollWidth") > VIEWPORTS[view][0]
        if state == "full":
            if mock:
                errors.extend(ui_page_audit.repeated_features(page, s))
            if mock and not page.locator(EDITABLE).count():
                if count := mock_fields(browser, mock, page.viewport_size):
                    errors.append(f"채택 목업의 입력란 {count}개가 모두 사라졌다. 필요한 백엔드와 저장 동작까지 구현한다.")
            for f in shown:
                shown[f] = shown[f] or page.locator(f'[data-feature="{f}"]').count() > 0
    finally:
        page.close()
    out = [finding("high", s["id"], view, state, e) for e in dict.fromkeys(errors)]
    if wide:
        out.append(finding("medium", s["id"], view, state, "가로로 넘친다 (scrollWidth 가 화면 폭보다 크다)"))
    return out
