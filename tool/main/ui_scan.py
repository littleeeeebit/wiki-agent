"""Local Chromium targets and the pinned Impeccable engine used by real-app scans."""

import hashlib
import json
import os
import re
import shutil
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from common import is_junction

from . import oneshot_look, refactor, ui_mocks
from .ui_profile import diagnostic

_current_logs = ContextVar("ui_app_logs", default=())


def app_log() -> str:
    logs = [diagnostic(read()) for read in _current_logs.get()]
    return oneshot_look.excerpt("\n".join(logs), 2000)


# Only elide a standalone, fail-checked Vite build. All other shell commands run verbatim.
BUILD = re.compile(r"^(?P<env>\$env:WIKI_DATA_HOME=\$env:APP_DATA_DIR;\s*)?"
                   r"npm(?:\.cmd)? --prefix web run build;\s*if\s*\(\$LASTEXITCODE\)\s*\{\s*exit 1\s*\};\s*")


def build_stamp(path: Path, command: str) -> str:
    """Fingerprint a successful build in this detached checkout, including the actual files served."""
    web = path / "web"
    dist = web / "dist"
    if not BUILD.match(command) or not (dist / "index.html").is_file():
        return ""
    try:
        scripts = json.loads((web / "package.json").read_text(encoding="utf-8"))["scripts"]
        if scripts.get("build") not in ("tsc -b && vite build", "vite build") or {"prebuild", "postbuild"} & scripts.keys():
            return ""
        digest = hashlib.sha256(str((path, command)).encode())
        for key, value in sorted(os.environ.items()):
            if key.startswith("VITE_") or key in ("NODE_ENV", "NODE_OPTIONS"):
                digest.update(json.dumps([key, value]).encode())
        files = [*web.glob("*"), web / "node_modules/.package-lock.json"]
        for folder in (web / "src", web / "public", dist):
            files.extend(folder.rglob("*"))
        for file in sorted(files):
            if file.is_symlink() or is_junction(file):
                return ""
            if file.is_file():
                digest.update(str(file.relative_to(path)).encode() + b"\0")
                with file.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
        return digest.hexdigest()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def application(path: Path, command: str, data: Path, stopped, profile=None):
    """The desktop's hub and data directories must never follow a UI launch into its checkout."""
    env = {**os.environ, "WIKI_ROOT": str(path.resolve()), "WIKI_DATA_HOME": str(data.resolve()),
           "WIKI_USER_HOME": str(data.resolve())}
    if (path / "tool/main/suite.py").is_file() and (path / "tool/graph.py").is_file():
        # Real suite transcripts in the fresh app data directory, including for older base commits.
        folder = data / "raw/work" / path.name
        folder.mkdir(parents=True, exist_ok=True)
        # A non-CLI selection keeps even older checkouts from polling the owner's default Codex account.
        with (data / "onboarding.json").open("x", encoding="utf-8") as stream:
            stream.write(json.dumps({"agents": ["example"]}))
        for name, result in [
            ("지도 검색", {"text": "검색 결과에서 선택한 문서로 이동합니다."}),
            ("모바일 화면에서 긴 작업 제목과 실행 시간 표시 확인", {"error": "화면 너비를 초과했습니다."}),
            ("문서 링크 검사", {"cancelled": True}),
            ("실행 기록 필터", None),
        ]:
            rows = [{"role": "user", "ts": 1797033600, "text": name}]
            if result is not None:
                rows.append({"role": "assistant", "ts": 1797033665, "model": "예시 모델", **result})
            with (folder / f"예시 · {name}.jsonl").open("x", encoding="utf-8") as stream:
                for row in rows:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    if profile is None:
        return oneshot_look.served(path, command, data, stopped, env)
    return _servers(path, command, data, stopped, env, profile)


@contextmanager
def _servers(path, command, data, stopped, env, profile):
    with ExitStack() as stack:
        logs = []
        stack.callback(_current_logs.reset, _current_logs.set(logs))
        api_url = None
        if backend := profile.get("backend"):
            port = oneshot_look.free_port()
            env["API_PORT"] = str(port)
            try:
                api_url = stack.enter_context(oneshot_look.served(
                    path, backend["command"], data, stopped, env, port=port, on_log=logs.append,
                    ready_path=backend.get("ready", "/")))
            except oneshot_look.LaunchFailed as exc:
                raise oneshot_look.LaunchFailed(exc.kind, f"backend · {exc}") from exc
        with oneshot_look.served(path, command, data, stopped, env, on_log=logs.append) as url, \
                ui_mocks.session(path, profile.get("mocks", ()), api_url):
            yield url


@contextmanager
def served(w, path: Path, command: str, data: Path, profile=None):
    build = BUILD.match(command)
    if build and ((profile or {}).get("backend") or path != w.home.place(w.repo, w.rid)):
        build = None
    if build and (stamp := build_stamp(path, command)) and (
            w.home.load(w.repo.name, w.rid) or {}).get("web_build") == stamp:
        command = (build["env"] or "") + command[build.end():]
        build = None
    with application(path, command, data, w.halt.is_set, profile) as url:
        if build:
            w.note(web_build=build_stamp(path, command))
        yield url


IMAGE_WAIT = """
const hasSource = i => i.currentSrc || i.getAttribute('src') || i.getAttribute('srcset');
const inViewport = (i, r = i.getBoundingClientRect()) =>
  i.getClientRects().length > 0 && (r.top >= 0 ? r.top < innerHeight : r.bottom > 0) &&
  (r.left >= 0 ? r.left < innerWidth : r.right > 0);
const loaded = (i, signal) => new Promise(resolve => {
  function finish() {
    clearInterval(poll);
    i.removeEventListener('load', finish);
    i.removeEventListener('error', finish);
    signal?.removeEventListener('abort', finish);
    resolve();
  }
  const poll = setInterval(() => { if (i.complete || !i.isConnected) finish(); }, 100);
  i.addEventListener('load', finish);
  i.addEventListener('error', finish);
  signal?.addEventListener('abort', finish);
  if (i.complete || !i.isConnected || signal?.aborted) finish();
});
"""


def settled(page) -> None:
    # Bound the wait in the driver. The app's event feed may never close.
    page.evaluate("""() => {""" + IMAGE_WAIT + """
      window.__uiPainted = false;
      const images = [...document.images].filter(i => hasSource(i) && (i.loading !== 'lazy' || inViewport(i)));
      async function waitImage(i) {
        await loaded(i, AbortSignal.timeout(10000));
        if (i.isConnected && i.complete && i.naturalWidth > 0) await i.decode().catch(() => {});
      }
      Promise.allSettled([document.fonts.ready, ...images.map(waitImage)]).then(() => {
        let previous, stable = 0;
        function frame() {
          const b = document.body;
          const size = [b.scrollWidth, b.scrollHeight, b.getBoundingClientRect().height, b.childElementCount].join();
          stable = previous === size ? stable + 1 : 0;
          previous = size;
          if (stable >= 2) window.__uiPainted = true;
          else requestAnimationFrame(frame);
        }
        requestAnimationFrame(frame);
      });
    }""")
    page.wait_for_function("() => window.__uiPainted", timeout=oneshot_look.PAGE_MS)


def browser(chromium):
    # Chromium owns the ephemeral loopback listener and its temporary profile.
    return chromium.launch(headless=True, channel="chromium",
                           args=["--enable-automation", "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0"])


def port(browser) -> int:
    session = browser.new_browser_cdp_session()
    try:
        args = session.send("Browser.getBrowserCommandLine")["arguments"]
        profile = Path(next(a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir=")))
        pages = [t for t in session.send("Target.getTargets")["targetInfos"] if t["type"] == "page"]
        if len(pages) != 1:
            raise refactor.Stop("detect", "브라우저에서 검사할 탭을 하나로 특정할 수 없다")
        return int((profile / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()[0])
    finally:
        session.detach()


def parallel() -> bool:
    """A second isolated browser only when there is room for both widths."""
    try:
        import psutil

        return (os.cpu_count() or 1) >= 4 and psutil.virtual_memory().available >= 4 * 1024**3 and (
            psutil.cpu_percent(interval=0.1) < 70)
    except (ImportError, OSError):
        return False


# impeccable@4.13.1, engine 0.1.35, skill/scripts/engine-checksums.txt.
WINDOWS_X64 = "e1c43dcb3affab0c6a06e37ecdba4a81f10f05b904ae918164636542901e1bd8"


@lru_cache(maxsize=4)
def verified(path: Path, mtime: int, size: int) -> bool:
    with path.open("rb") as binary:
        return hashlib.file_digest(binary, "sha256").hexdigest() == WINDOWS_X64


def engine(package: str) -> list[str]:
    """Skip npm on a verified Windows cache hit. The regular launcher handles a cold cache and other platforms."""
    if os.name == "nt" and package == "impeccable@4.13.1" and not os.getenv("IMPECCABLE_BIN"):
        cache = os.getenv("npm_config_cache") or Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData/Local")) / "npm-cache"
        for exe in Path(cache).glob("_npx/*/node_modules/@impeccable/cli-windows-x64/bin/impeccable.exe"):
            try:
                stat = exe.stat()
                if verified(exe, stat.st_mtime_ns, stat.st_size):
                    return [str(exe)]
            except OSError:
                continue
    npx = shutil.which("npx")
    if not npx:
        raise refactor.Stop("detect", "Node 의 `npx` 가 없어 Impeccable 검사를 돌리지 못했다 — Node 18.19 이상을 깔아라")
    return [npx, "--yes", package]
