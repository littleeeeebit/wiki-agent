"""The build's two startup checks stay off the user's desktop, including the first-run setup."""

import os
import shutil
import stat
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

import gate_resources
import gpu_queue
import gpu_profile
from common import masked

from . import oneshot_state
from .oneshot_evidence_files import plain

SKELETON_WAIT = 30.0


def private_desktop(root: Path, name: str):
    import desktop_session

    return desktop_session.look(root, name, disposable=True, own=True)


def dev_url(plan):
    if "serve" in plan:
        return "http://" + urlsplit(plan["serve"]["health"]).netloc + plan.get("dev_ui", {}).get("route", "/")
    return None


class StaticMarkers(HTMLParser):
    """Plain HTML can be checked without launching another browser inside the measurement lease."""

    def __init__(self):
        super().__init__()
        self.markers = set()
        self.dynamic = False

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag in {"script", "style", "link", "template", "noscript", "details", "dialog", "meta", "svg"} or (
                fields.keys() & {"style", "hidden", "disabled", "inert", "aria-hidden"}):
            self.dynamic = True
        if tag in {"div", "article", "section", "button", "form", "textarea", "output", "ol", "ul", "table", "aside"}:
            self.markers.update((fields.get("id"), fields.get("data-dev-ui")))


def route(url):
    parts = urlsplit(url)
    return parts.scheme, parts.netloc, parts.path.rstrip("/")


def static_page(url, required, opener):
    try:
        with opener.open(url, timeout=5) as response:
            if response.status != 200 or route(response.geturl()) != route(url):
                raise ValueError("개발자 화면 경로가 200으로 응답하지 않았습니다.")
            if response.headers.get_content_type() != "text/html":
                return False
            data = response.read(1024 * 1024 + 1)
    except HTTPError as exc:
        # The static probe never follows redirects. Let the browser check a slash redirect.
        with exc:
            target = exc.headers.get("Location")
            if exc.code in (301, 302, 303, 307, 308) and target and route(urljoin(url, target)) == route(url):
                return False
        raise ValueError("개발자 화면 경로가 200으로 응답하지 않았습니다.") from exc
    except OSError as exc:
        raise ValueError("개발자 화면 경로를 열 수 없습니다.") from exc
    if len(data) > 1024 * 1024:
        return False
    page = StaticMarkers()
    page.feed(data.decode("utf8", "replace"))
    page.close()
    return not page.dynamic and set(required.values()) <= page.markers


def desktop_skeleton(halt, required):
    deadline = time.monotonic() + SKELETON_WAIT
    while True:
        if callable(getattr(halt, "is_set", None)) and halt.is_set():
            raise ValueError("사람이 멈췄다")
        if callable(getattr(halt, "finished", None)) and halt.finished():
            raise ValueError("개발자 화면을 확인하기 전에 PC 프로그램이 끝났다")
        state, error = oneshot_state.read(halt.data)
        dev = (state or {}).get("dev_ui")
        if not error and state.get("ready") is True and isinstance(dev, dict) and dev.get("ready") is True:
            shown = dev.get("skeleton")
            return [k for k in required if not isinstance(shown, dict) or shown.get(k) is not True]
        if time.monotonic() >= deadline:
            raise ValueError("oneshot-state.json의 dev_ui.ready가 필요합니다.")
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


def skeleton(plan, halt, opener=None):
    if not (ui := plan.get("dev_ui")):
        return
    required = ui["skeleton"]
    if "app" in plan:
        missing = desktop_skeleton(halt, required)
    elif opener and static_page(dev_url(plan), required, opener):
        return
    else:
        from playwright.sync_api import Error, sync_playwright
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page()
                url = dev_url(plan)
                response = page.goto(url, timeout=15000)
                if not response or response.status != 200 or route(page.url) != route(url):
                    raise ValueError("개발자 화면 경로가 200으로 응답하지 않았습니다.")
                visible = """ids => ids.filter(id => !Array.from(document.querySelectorAll('[data-dev-ui],[id]'))
                    .some(el => (el.id === id || el.dataset.devUi === id) && el.getClientRects().length
                        && getComputedStyle(el).visibility !== 'hidden' && !el.disabled))"""
                deadline = time.monotonic() + 5
                while (missing := page.evaluate(visible, list(required.values()))) and time.monotonic() < deadline:
                    time.sleep(.1)
                browser.close()
        except Error as exc:
            raise ValueError("개발자 화면을 확인하지 못했습니다.") from exc
    if missing:
        raise ValueError("개발자 화면에 필요한 요소가 없습니다 — " + ", ".join(missing))


def reset_desktop_state(halt):
    data = getattr(halt, "data", None)
    halt.data = None
    if not isinstance(data, Path):
        return
    state = data / oneshot_state.STATE
    try:
        if not plain(data, stat.S_IFDIR) or os.path.lexists(state) and not plain(state):
            raise ValueError("PC 프로그램의 상태 파일 경로를 확인하세요.")
        state.unlink(missing_ok=True)
    except OSError as exc:
        raise ValueError("PC 프로그램의 이전 상태 파일을 지우지 못했습니다.") from exc


def head_of(specs, path, spec) -> str:
    """The HEAD this launch checks: the worktree's own, never a stale `built_head` from the build before."""

    try:
        done = specs.sh(["git", "rev-parse", "HEAD"], path)
        head = done.stdout.strip() if done.returncode == 0 else ""
    except (AttributeError, OSError, ValueError):
        head = ""
    return head or spec["oneshot"].get("built_head") or ""


def _check_mode(spec, plan, path, env, halt, log, hide, mode, *, phase, resources, fingerprint,
                product, specs, run, quiet=False, check=None):
    data_dir = product.folder(spec) / "data" if "app" in plan and spec.get("repo") else None
    keys = gate_resources.plan_keys(plan, data_dir=data_dir, desktop=False)
    req = gpu_profile.request(resources, spec.get("repo", ""), phase, fingerprint, keys=keys)
    extra = {"quiet": True} if quiet else {}
    with gpu_queue.launched("serve_check", halt, say=lambda line: specs.note(run, line), request=req) as holder, \
            gpu_profile.watch(spec.get("repo", ""), phase, fingerprint, holder=holder, resources=resources) as prof, \
            product.started(spec, plan, path, env, halt, log, hide, mode, holder=holder,
                            desktop=private_desktop, **extra):
        check()
        prof.bounded = True


def _clean_serve_log(log: Path) -> None:
    error = None
    for _ in range(40):   # a file the ended backend held a moment ago: Windows lets it go shortly
        try:
            shutil.rmtree(log.parent)
            break
        except FileNotFoundError:
            break
        except OSError as exc:
            error = exc
            time.sleep(0.25)
    if log.parent.exists():   # never left quietly: the owner's, not the build's (`RuntimeError`)
        raise RuntimeError(f"빌드 검사의 임시 로그 폴더 `{log.parent}` 를 지우지 못했다"
                           f"{f' ({type(error).__name__}: {error})' if error else ''} — 손으로 지운 뒤 [재개]를 누른다")


def serving(path, run, spec, plan, env, hide, halt, *, product, specs) -> str:
    """At the build's gate: the backend starts and answers its health address, or why not."""

    try:
        blocked = product.DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"}
        auto_env = {k: v for k, v in env.items() if k.upper() not in blocked}
        log = Path(tempfile.mkdtemp(prefix="oneshot-serve-")) / "serve.log"
        resources = (plan.get("serve") or plan.get("app") or {}).get("resources") or {}
        fingerprint = gpu_profile.product(plan, head_of(specs, path, spec), tree=str(path), env=env,
                                          tools=gpu_profile.tools(spec.get("oneshot")))
        try:   # a server launch: its GPU place and lease first, the floor too, before its deadline starts
            for again in (False, True):   # a PC program's first-run setup run to its end, then a start setting up nothing
                _check_mode(spec, plan, path, {**auto_env, product.MODE: "auto"}, halt, log, hide, "auto",
                            phase="serve", resources=resources, fingerprint=fingerprint, product=product, specs=specs,
                            run=run, check=lambda again=again: oneshot_state.settled(halt, again))
                if not getattr(halt, "members", None):
                    break   # a backend keeps no setup to do again
            # WebView caches written by the workbench must never count as repeated setup.
            if plan.get("dev_ui"):
                if "app" in plan:
                    reset_desktop_state(halt)
                dev_env = {**auto_env, product.MODE: "dev", "ONESHOT_DEV_UI": "1"}

                def verify_dev():
                    if "app" in plan and not isinstance(getattr(halt, "data", None), Path):
                        raise ValueError("개발자 화면의 상태 폴더가 없습니다.")
                    oneshot_state.settled(halt, False)
                    skeleton(plan, halt, getattr(product, "NO_REDIRECT", None))

                _check_mode(spec, plan, path, dev_env, halt, log, hide, "dev",
                            phase="serve.dev", resources=resources, fingerprint=fingerprint, product=product,
                            specs=specs, run=run, quiet=True, check=verify_dev)
        finally:
            _clean_serve_log(log)
    except ValueError as exc:
        return masked(str(exc), hide)
    if specs.dirty(path):   # the HEAD the build passed is the one measured, so the tree stays as committed
        return "백엔드를 띄우자 작업트리가 바뀌었다 — 백엔드가 쓰는 파일(데이터베이스, 로그)은 .gitignore 에 둔다"
    specs.note(run, "PC 프로그램이 떠서 상태 주소에 답했다" if "app" in plan else "백엔드가 화면 없이 떠서 상태 주소에 답했다")
    return ""
