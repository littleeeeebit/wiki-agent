"""The build's startup and workbench checks stay off the user's desktop."""

import os
import secrets
import shutil
import stat
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

import gate_resources
import gpu_profile
from common import masked

from . import oneshot_convergence_pause as pause
from . import oneshot_dev_lock, oneshot_state
from .oneshot_evidence_files import plain

SKELETON_WAIT = 30.0


def private_desktop(root: Path, name: str):
    import desktop_session

    return desktop_session.look(root, name, disposable=True, own=True)


def dev_url(plan):
    ui = plan.get("dev_ui") or {}
    if "app" in plan and ui.get("mode") != "route":
        return None
    launch = plan.get("app") or plan.get("serve")
    if not launch:
        return None
    origin = urlsplit(launch["health"])
    return f"{origin.scheme}://{origin.netloc}" + ui.get("route", "/")


def hidden_route(url, opener):
    try:
        with opener.open(url, timeout=5):
            pass
    except HTTPError as exc:
        with exc:
            if exc.code == 404:
                return
    except OSError as exc:
        raise ValueError("일반 실행에서 개발자 화면의 차단 여부를 확인하지 못했습니다.") from exc
    raise ValueError("일반 실행에서 dev_ui.route는 404로 응답해야 합니다.")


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


def skeleton(plan, halt, opener=None, *, locked=False):
    if not (ui := plan.get("dev_ui")):
        return
    required = {"lock": "dev-ui:lock"} if locked else ui["skeleton"]
    if ui["mode"] == "embedded":
        missing = desktop_skeleton(halt, required)
    elif "serve" in plan and opener and static_page(dev_url(plan), required, opener):
        return
    else:
        from playwright.sync_api import Error, sync_playwright
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(service_workers="block" if "app" in plan else "allow")
                url = dev_url(plan)
                if "app" in plan:
                    origin = urlsplit(url)[:2]
                    page.route("**/*", lambda r: r.continue_() if urlsplit(r.request.url)[:2] == origin else r.abort())
                response = page.goto(url, timeout=15000)
                if not response or response.status != 200 or route(page.url) != route(url):
                    raise ValueError("개발자 화면 경로가 200으로 응답하지 않았습니다.")
                visible = """ids => ids.filter(id => !Array.from(document.querySelectorAll('[data-dev-ui],[id]'))
                    .some(el => (el.id === id || el.dataset.devUi === id) && el.getClientRects().length
                        && getComputedStyle(el).visibility !== 'hidden' && !el.disabled))"""
                deadline = time.monotonic() + 5
                while (missing := page.evaluate(visible, list(required.values()))) and time.monotonic() < deadline:
                    time.sleep(.1)
                if locked and page.evaluate("""ids => Array.from(document.querySelectorAll('[data-dev-ui],[id]'))
                        .some(el => ids.includes(el.id) || ids.includes(el.dataset.devUi))""", list(ui["skeleton"].values())):
                    raise ValueError("PIN 잠금을 해제하기 전에 개발자 화면이 마운트됐습니다.")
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
                product, specs, run, quiet=False, check=None, probe_hash=None, candidate=None):
    data_dir = product.folder(spec) / "data" if "app" in plan and spec.get("repo") else None
    keys = gate_resources.plan_keys(plan, data_dir=data_dir, desktop=False)
    req = gpu_profile.request(resources, spec.get("repo", ""), phase, fingerprint, keys=keys)
    extra = {"quiet": True} if quiet else {}
    if probe_hash:
        extra["probe_hash"] = probe_hash
    with pause.launched(spec.get("repo", ""), "serve_check", halt, say=lambda line: specs.note(run, line), request=req) as holder, \
            gpu_profile.watch(spec.get("repo", ""), phase, fingerprint, holder=holder, resources=resources) as prof:
        launch = product.started(spec, plan, path, env, halt, log, hide, mode, holder=holder,
                                 desktop=private_desktop, **extra)
        if candidate:
            halt.startup_head = candidate
        with launch:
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


def verify_auto(plan, halt, product, again=False):
    oneshot_state.settled(halt, again)
    if "app" in plan and (plan.get("dev_ui") or {}).get("mode") == "route":
        hidden_route(dev_url(plan), product.NO_REDIRECT)


def serving(path, run, spec, plan, env, hide, halt, *, product, specs, measure_boot=False) -> str:
    """At the build's gate: the backend starts and answers its health address, or why not."""

    try:
        if measure_boot:
            # The gate built the binary. Validate and freeze it before smoke even when measurement owns startup.
            product.desktop_build(path, plan["app"], product.folder(spec), "auto", None)
            if not plan.get("dev_ui"):
                return ""
        blocked = product.DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"}
        auto_env = {k: v for k, v in env.items() if k.upper() not in blocked}
        log = Path(tempfile.mkdtemp(prefix="oneshot-serve-")) / "serve.log"
        resources = (plan.get("serve") or plan.get("app") or {}).get("resources") or {}
        candidate = head_of(specs, path, spec)
        fingerprint = gpu_profile.product(plan, candidate, tree=str(path), env={**auto_env, product.MODE: "auto"},
                                          tools=gpu_profile.tools(spec.get("oneshot")))
        try:   # a server launch: its GPU place and lease first, the floor too, before its deadline starts
            pc_route = "app" in plan and (plan.get("dev_ui") or {}).get("mode") == "route"

            for again in (() if measure_boot else (False, True)):
                _check_mode(spec, plan, path, {**auto_env, product.MODE: "auto"}, halt, log, hide, "auto",
                            phase="serve", resources=resources, fingerprint=fingerprint, product=product, specs=specs,
                            run=run, candidate=candidate, check=lambda again=again: verify_auto(plan, halt, product, again))
                if not getattr(halt, "members", None):
                    break   # a backend keeps no setup to do again
            # WebView caches written by the workbench must never count as repeated setup.
            if plan.get("dev_ui"):
                dev_env = {**auto_env, product.MODE: "dev", "ONESHOT_DEV_UI": "1"}

                def verify_dev(locked):
                    if "app" in plan and not isinstance(getattr(halt, "data", None), Path):
                        raise ValueError("개발자 화면의 상태 폴더가 없습니다.")
                    oneshot_state.settled(halt, False)
                    skeleton(plan, halt, getattr(product, "NO_REDIRECT", None), locked=locked)

                for locked in ((False, True) if pc_route else (False,)):
                    if "app" in plan:
                        reset_desktop_state(halt)
                    # Exercise the release format without reading or forwarding anyone's PIN.
                    probe = oneshot_dev_lock.encoded(secrets.token_hex(), secrets.token_bytes(16)) if locked else None
                    _check_mode(spec, plan, path, dev_env, halt, log, {**hide, probe: "[PIN hash]"} if probe else hide,
                                "dev", phase="serve.dev", resources=resources, fingerprint=fingerprint, product=product,
                                specs=specs, run=run, quiet=True, probe_hash=probe, check=lambda locked=locked: verify_dev(locked))
        finally:
            _clean_serve_log(log)
    except ValueError as exc:
        return masked(str(exc), hide)
    if specs.dirty(path):   # the HEAD the build passed is the one measured, so the tree stays as committed
        halt.startup_head = ""
        return "백엔드를 띄우자 작업트리가 바뀌었다 — 백엔드가 쓰는 파일(데이터베이스, 로그)은 .gitignore 에 둔다"
    if not measure_boot:
        specs.note(run, "PC 프로그램이 떠서 상태 주소에 답했다" if "app" in plan else "백엔드가 화면 없이 떠서 상태 주소에 답했다")
    return ""
