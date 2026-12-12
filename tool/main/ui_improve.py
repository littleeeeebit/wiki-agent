"""Read-only real-app diagnosis and resumable UI improvement workers; records live under raw/ui/runs."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import improvement
from common import errorlog, process, worktree_home
from common.paths import RAW

from . import oneshot_look, refactor, refactor_api, refactor_survey, specs, ui_scan
from . import runtime as runtime
from .query import ROOT, _lock, current_repo
from .ui_scan import settled as settled
from .ui_verification import Shots as Shots
from .ui_worker import Worker as Worker

RUNS = RAW / "ui" / "runs"
CARGO = RAW / "ui" / "cargo"   # one Cargo build folder per project and workspace, shared by its worktrees
REQUEST = refactor.REQUEST
WIDTHS = (320, 375, 414, 768, 1024, 1280, 1440, 1920)   # Hallmark's `sloplint-render.mjs`
HEIGHT = 1080
PHONE_HEIGHT = 812
SEEN = (1920, 375)   # the widths the critic sees: a desktop page and a phone
KEPT_AT = 1280       # the width whose record the screen counts
MAX_IMAGES = 24
MAX_ROUTES = 12
READY = 2000   # a route's `ready` script: a few clicks or one call, never a test of its own
READY_MS = oneshot_look.PAGE_MS   # and how long it may take
DRAWN = {"image": "그림", "stylesheet": "스타일", "script": "스크립트", "font": "글꼴"}   # what a page needs to look right
TIERS = ("floor", "reflex", "finish")
IMPECCABLE = "impeccable@4.13.1"   # pinned: a new rule set would move every finding between two runs
DETECT_SECONDS = 180
# A person reads a `label`; the agent reads the long text beside it. One plain line, shown on the card, translated.
LABEL = 90
LABELLED = ("`label` is for the person: one plain line of at most 12 words saying what changes or what is wrong, "
            "no file names, no jargon. The longer fields are for the agent that builds it.")
# Detector rules that are Hallmark's Floor whatever their severity: contrast, a page that does not render,
# content that cannot be read where it sits.
FLOOR = frozenset({"script-error", "content-hidden-at-rest", "low-contrast", "gray-on-color", "text-occlusion",
                   "text-overflow", "broken-image"})
ROLE = {"model": "opus", "effort": "high"}   # the oneshot critic's default
GUIDES = "\n\n".join((ROOT / f"tool/prompts/ui-guide-{k}.md").read_text(encoding="utf-8") for k in ("pc", "phone"))
SYSTEM = (ROOT / "tool/prompts/ui-critic.md").read_text(encoding="utf-8") + "\n\n" + GUIDES

router = APIRouter()
_files = refactor._files   # the lock `update` writes under: a check-then-create holds it too
_workers: dict[tuple[str, str], "Worker"] = {}


# -- The record ----------------------------------------------------------------

# The refactoring survey's records, in this folder; read at each call, so a test's folder is the one used.

def file_of(repo: str, rid: str) -> Path:
    return refactor.file_of(repo, rid, RUNS)


def folder_of(repo: str, rid: str) -> Path:
    return RUNS / repo / rid


def _preview_status(run):
    # Older captures marked HTTP error documents done. Expose them through the usual retry path.
    for card in ((run or {}).get("previews") or {}).get("screens", []):
        for part in card.get("parts", {}).values():
            errors = part.get("errors", [])
            for error in [*errors, *(f["what"] for f in part.get("findings", []) if f.get("source") == "page")]:
                if error.startswith("화면 주소가 응답하지 않았다 ("):
                    part.pop("done", None)
                    part["fault"] = card["fault"] = diagnostic(error)
        if not card.get("fault"):
            for error in card.get("errors", []):
                if error.startswith("화면 주소가 응답하지 않았다 ("):
                    card["fault"] = diagnostic(error)
                    for part in card.get("parts", {}).values():
                        part.pop("done", None)
    return run


def load(repo: str, rid: str) -> dict | None:
    return _preview_status(refactor.load(repo, rid, RUNS))


def update(repo: str, rid: str, **fields) -> dict:
    """`refactor.update`; a new phase also records when it began in `at`, for the card's elapsed times."""

    with _files:
        if "phase" in fields and (run := load(repo, rid)) and fields["phase"] != run.get("phase"):
            fields.setdefault("at", {**run.get("at", {}), fields["phase"]: time.time()})
        return refactor.update(repo, rid, runs=RUNS, **fields)


def listing(repo: str) -> list[dict]:
    return [_preview_status(run) for run in refactor.listing(repo, RUNS)]


# -- Shapes --------------------------------------------------------------------

def _text(value, what: str, limit: int = 400) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"`{what}` 는 {limit}자 이하의 비지 않은 글이다")
    return value.strip()


def profile_shape(value) -> dict:
    """How to start the app, the seed file filling it, and which screens it serves. A route is a path on the app's
    own origin and, for a screen a path alone does not open (a panel, a window fed by its host), the `ready`
    script run in the page before it is shot."""

    if not isinstance(value, dict):
        raise ValueError("화면 프로필은 객체다")
    command = _text(value.get("command"), "command")
    if "\n" in command:
        raise ValueError("`command` 는 한 줄이다")
    routes = value.get("routes")
    if not isinstance(routes, list) or not 1 <= len(routes) <= MAX_ROUTES:
        raise ValueError(f"`routes` 는 화면 1~{MAX_ROUTES}개의 목록이다")
    out, seen = [], set()
    for n, r in enumerate(routes, 1):
        if not isinstance(r, dict):
            raise ValueError(f"{n}번째 화면은 `name` 과 `path` 를 가진 객체다")
        name, path = _text(r.get("name"), f"routes[{n}].name", 80), _text(r.get("path"), f"routes[{n}].path", 200)
        if not path.startswith("/") or path.startswith("//") or re.search(r"\s", path):
            raise ValueError(f"{n}번째 화면의 `path` 는 공백 없이 `/` 로 시작하는 앱 안의 경로다")
        ready = r.get("ready") or ""
        if not isinstance(ready, str) or len(ready) > READY:
            raise ValueError(f"{n}번째 화면의 `ready` 는 {READY}자 이하의 스크립트다")
        ready = ready.strip()
        if name in seen or (path, ready) in seen:   # a name keys the critic's findings; one page shot once
            raise ValueError(f"`{name if name in seen else path}` 가 두 번 나온다")
        seen |= {name, (path, ready)}
        size = r.get("size")
        if size is not None and not (isinstance(size, list) and len(size) == 2 and all(
                type(v) is int for v in size) and 160 <= size[0] <= 3840 and 32 <= size[1] <= 2160):
            raise ValueError(f"{n}번째 화면의 `size` 는 호스트가 주는 창 크기 `[폭, 높이]` 다")
        out.append({"name": name, "path": path, **({"ready": ready} if ready else {}), **({"size": size} if size else {})})
    seed = value.get("seed") or ""
    if not isinstance(seed, str) or seed and (not seed.endswith(".json") or PureWindowsPath(seed).anchor
                                              or ".." in PureWindowsPath(seed).parts or re.search(r"\s", seed)):
        # `\x.json` and `C:x.json` are not absolute to `Path`, yet each leaves the worktree once joined to it
        raise ValueError("`seed` 는 저장소 안의 `.json` 파일 경로이거나 비어 있다")
    note = value.get("note")
    return {"command": command, "seed": seed, "routes": out,
            "note": note.strip() if isinstance(note, str) else ""}


def tier(rule: str, severity: str) -> str:
    return "floor" if severity == "error" or rule in FLOOR else "finish" if severity == "advisory" else "reflex"


def merged(found: list[dict]) -> list[dict]:
    """One finding for what several widths share, with every width it showed at, Floor first."""

    by: dict[tuple, dict] = {}
    for f in found:
        key = (f["source"], f.get("rule", ""), f["what"], f.get("where", ""))
        if key in by:
            by[key]["widths"] = sorted({*by[key]["widths"], *f["widths"]})
        else:
            by[key] = dict(f)
    return sorted(by.values(), key=lambda f: (TIERS.index(f["tier"]), f["source"], f["what"]))


# -- The page ------------------------------------------------------------------

# What a candidate must keep (plan: "Kept check"): every element a script or a test reads, as `[key, filled]`.
# The key is what finds it — an href, a name, an id, a test id, else its place among its kind — and `filled` is
# whether its value or text is there. Wording may change; an element gone, or emptied, is lost. Hidden elements
# count too: a menu folded on a phone is still the page's. `text` is the visible lines, counted, never compared.
ATTRS = {"testid": "data-testid", "name": "name", "href": "href", "label": "aria-label", "id": "id",
         "title": "title", "placeholder": "placeholder"}   # a control's keys besides its text
KEPT = """() => {
  const all = s => [...document.querySelectorAll(s)];
  const said = e => (e.getAttribute('aria-label') || e.value || e.textContent || '').replace(/\\s+/g, ' ').trim();
  const key = (e, i, ...own) => own.find(Boolean) || e.id || '#' + (i + 1);
  const lines = (document.body ? document.body.innerText : '').split('\\n').map(l => l.trim()).filter(Boolean);
  return {
    links: all('a[href]').map(a => [a.getAttribute('href'), !!said(a)]),
    fields: all('input, select, textarea').map((e, i) => [key(e, i, e.name), !!e.value]),
    buttons: all('button, [role=button], input[type=submit]').map((e, i) =>
      [key(e, i, e.getAttribute('data-testid'), e.name), !!said(e)]),
    testids: all('[data-testid]').map(e => [e.getAttribute('data-testid'), !!said(e)]),
    headings: all('h1, h2, h3, h4, h5, h6').map((e, i) => [key(e, i), !!said(e)]),
    text: [...new Set(lines)].slice(0, 2000),
    elements: all(CONTROLS).map(e => [[...ATTRS.map(([k, a]) => [k, e.getAttribute(a)]),
        ['text', (e.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80)]].filter(([, v]) => v)
        .map(([k, v]) => k + ':' + v), !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'])
      .filter(([keys]) => keys.length),
  };
}""".replace("CONTROLS", repr("a[href], button, [role=button], [role=link], [role=tab], [role=menuitem], "
                              "[role=switch], [role=checkbox], input, select, textarea, summary, [data-testid]")) \
    .replace("ATTRS", repr([list(pair) for pair in ATTRS.items()]))
# `elements`: each control's keys, never its place (`ui_actions`), and whether it shows.
KINDS = {"links": "링크", "fields": "입력칸", "buttons": "버튼", "testids": "테스트 id", "headings": "제목"}


def counts(record: dict) -> dict[str, int]:
    """What the card shows of a kept record: how many of each kind, and of the visible lines."""

    return {k: len(record.get(k, [])) for k in (*KINDS, "text")}


def lost(before: dict, after: dict) -> list[str]:
    """What `after` lost of `before`'s kept record: an element gone, or one whose value or text went empty."""

    out = []
    for kind, label in KINDS.items():
        had, has = Counter(k for k, _ in before.get(kind, [])), Counter(k for k, _ in after.get(kind, []))
        full = Counter(k for k, f in before.get(kind, []) if f)
        still = Counter(k for k, f in after.get(kind, []) if f)
        out += [f"{label} `{k}` 이(가) 사라졌다" for k in had if has[k] < had[k]]
        out += [f"{label} `{k}` 이(가) 비었다" for k in full if has[k] >= had[k] and still[k] < full[k]]
    return out


def diagnostic(text: str) -> str:
    """Keep paths and statuses even when the page echoes a credentialed URL."""
    text = re.sub(r"(//)[^/\s?#]*@", r"\1", text)
    text = re.sub(r"""\?[^\s<>]*""", "", text)
    text = re.sub(r"(?i)(\bBasic\s+)[a-z0-9+/]+=*", r"\1[redacted]", text)
    text = re.sub(r"""(?i)(\btoken["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,}]+)""", r"\1[redacted]", text)
    return errorlog.redact(text)


def readied(page, route: dict, errors=(), start: int = 0, pending=None, failures=(), halt=None) -> None:
    """Keep the deadline outside the page so even a script that never yields can be stopped."""

    from playwright.sync_api import TimeoutError as Late

    def failed(why: str) -> refactor.Stop:
        if halt is not None and halt.is_set():
            return refactor.Stop("cancelled")
        # Read the live list here: ready scripts can emit errors while their completion is awaited.
        if failures:
            why = f"{failures[-1]} · {why}"
        details = [*failures[:-1], *errors[start:]]
        context = "\n".join(oneshot_look.excerpt(diagnostic(e), 400) for e in list(dict.fromkeys(details))[:5])
        message = f"화면 `{diagnostic(route['name'])}` 의 준비 단계가 실패했다 — {diagnostic(why)[:300]}"
        return refactor.Stop("ready", message + ("\n" + context if context else ""))

    try:
        page.evaluate(f"""() => {{ window.__uiReady = null; setTimeout(() => (async () => {{\n{route['ready']}\n}})()
            .then(() => {{ window.__uiReady = true }}, (e) => {{ window.__uiReady = String(e && e.message || e) }}),
            0) }}""")
        # Only an outstanding data request earns more time. Never wait for network silence.
        began = time.monotonic()
        limit = READY_MS
        while True:
            if halt is not None and halt.is_set():
                raise refactor.Stop("cancelled")
            remaining = limit - (time.monotonic() - began) * 1000
            if remaining <= 0:
                if pending and limit == READY_MS:
                    limit = 3 * READY_MS
                    continue
                waiting = f" · 응답 대기 {next(iter(pending.values()))}" if pending else ""
                raise failed(f"{limit // 1000}초 안에 끝나지 않았다{waiting}")
            try:
                # An optional API can return 404. Only surface it early with a visible screen error.
                check = "() => window.__uiReady !== null"
                if failures:
                    check += """ || [...document.querySelectorAll('[role=alert]')].some(el => {
                        if (!el.getClientRects().length || !el.innerText.trim()) return false;
                        window.__uiReady = el.innerText.trim().slice(0, 240);
                        return true;
                    })"""
                page.wait_for_function(check, timeout=min(1000, remaining))
                break
            except Late:
                continue
        if halt is not None and halt.is_set():
            raise refactor.Stop("cancelled")
        outcome = page.evaluate("() => window.__uiReady")
    except refactor.Stop:
        raise
    except Exception as exc:   # noqa: BLE001 — Playwright raises its own Error, a script that does not parse too
        raise failed(str(exc).partition("\n")[0]) from None
    if outcome is not True:   # an error's message is a string, whatever it says
        raise failed(str(outcome))


def picked(run: dict) -> list[str]:
    """The screens picked to improve, in the order picked; a run from before several could be picked has `screen`."""

    c = run.get("candidates") or {}
    return list(c.get("screens") or ([c["screen"]] if c.get("screen") else []))


def viewport(route: dict, width: int) -> tuple[int, int]:
    """Host window dimensions, or the PC/phone viewport for this width."""

    return tuple(route["size"]) if route.get("size") else (width, PHONE_HEIGHT if width < 768 else HEIGHT)


@contextlib.contextmanager
def captured(browser, url: str, route: dict, width: int, picture: Path | None, reach=None, *, halt=None):
    """One page at one width as launched, after its `ready` script: its picture, its kept record, its uncaught
    errors, whether it overflows sideways. A script that throws stops the run: the screen would be shot as
    something else. `reach(page, load)` (`ui_actions.reacher`) adds the record's `reached`, after the shot."""

    errors: list[str] = []
    # The PC and phone shots, and a host-sized window's one shot, keep their element boxes for a right-click.
    seen = width in SEEN or bool(route.get("size"))
    width, height = viewport(route, width)
    page = browser.new_page(viewport={"width": width, "height": height})
    try:
        pending: dict = {}
        failures: list[str] = []

        def requested(request):
            if request.resource_type in ("fetch", "xhr") and request.url.startswith(url.rstrip("/") + "/"):
                pending[request] = f"{request.method} {urlsplit(request.url).path[:160]}"

        def finished(request, failure=""):
            target = pending.pop(request, None)
            if target and failure:
                failures.append(f"API 요청 실패 · {target} ({failure})")
                del failures[:-5]

        def responded(response):
            if response.status >= 400:
                finished(response.request, response.status)
            elif response.request in pending and response.headers.get("content-type", "").startswith("text/event-stream"):
                finished(response.request)

        page.on("request", requested)
        page.on("requestfinished", finished)
        page.on("response", responded)
        page.on("requestfailed", lambda r: finished(r, r.failure))
        # The browser echoes every 4xx as a console error with no address, an API's "none yet" 404 included; what
        # the page could not draw is recorded from the response instead, with its address.
        page.on("console", lambda m: m.type == "error" and not m.text.startswith("Failed to load resource")
                and errors.append(f"콘솔 오류 {diagnostic(m.text)[:200]}"))
        page.on("response", lambda r: r.status >= 400 and r.request.resource_type in DRAWN
                and errors.append(f"{DRAWN[r.request.resource_type]}을 불러오지 못했다 ({r.status}) {diagnostic(r.url)[:200]}"))
        # One that got no answer at all (a refused connection, a name that does not resolve) has no response.
        page.on("requestfailed", lambda r: r.resource_type in DRAWN
                and errors.append(f"{DRAWN[r.resource_type]}을 불러오지 못했다 ({diagnostic(r.failure)}) {diagnostic(r.url)[:200]}"))
        page.on("pageerror", lambda e: errors.append(f"페이지 오류 {diagnostic(str(e))[:200]}"))
        def load() -> None:
            start = len(errors)
            pending.clear()
            failures.clear()
            opened = page.goto(url + route["path"], wait_until="domcontentloaded", timeout=oneshot_look.PAGE_MS)
            if opened is not None and opened.status >= 400:   # the screen itself: `goto` does not throw on a 404
                raise refactor.Stop("ready", f"화면 주소가 응답하지 않았다 ({opened.status}) {diagnostic(opened.url)[:200]}")
            if route.get("ready"):
                readied(page, route, errors, start, pending, failures, halt)
            else:
                page.wait_for_timeout(800)   # A loading placeholder can be stable for several frames.
            settled(page)

        load()
        if picture is not None:
            page.screenshot(path=str(picture), full_page=not route.get("size"))   # a host's window does not scroll
        kept = page.evaluate(KEPT)
        wide = page.evaluate("document.documentElement.scrollWidth") > width
        yield kept, errors, wide
        if seen and picture is not None:
            from . import ui_refine

            ui_refine.boxed(page, picture)
        if reach:
            kept["reached"] = reach(page, load)
    finally:
        page.close()


def shoot(browser, url: str, route: dict, width: int, picture: Path | None, reach=None) -> tuple[dict, list[str], bool]:
    with captured(browser, url, route, width, picture, reach) as result:
        kept, errors, wide = result
    return kept, list(dict.fromkeys(errors)), wide


def detected(where: Path, port: int, width: int,
             halt: threading.Event | None = None) -> list[dict]:
    """`impeccable detect` on the rendered page at `width`, run from the base worktree so the project's own
    DESIGN.md and detector ignores apply. Exit 2 means findings; anything else but 0 is a scan that failed."""

    if halt is not None and halt.is_set():
        raise refactor.Stop("cancelled")
    argv = [*ui_scan.engine(IMPECCABLE), "detect", "--json", "--cdp", str(port)]
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out, \
         tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err:
        proc = subprocess.Popen(argv, cwd=where, env={**os.environ, "DO_NOT_TRACK": "1"}, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, start_new_session=os.name != "nt",
                                **{**process.background_options(), "creationflags":
                                   process.background_options().get("creationflags", 0) | process.SUSPENDED})
        job = None
        try:
            job = process.contained(proc)
            if not job:
                raise refactor.Stop("detect", "Impeccable 검사의 프로세스 트리를 맡지 못해 실행하지 않았다")
            if halt is not None and halt.is_set():
                raise refactor.Stop("cancelled")
            process.resumed(proc)
            deadline = time.monotonic() + DETECT_SECONDS
            while True:
                if halt is not None and halt.is_set():
                    raise refactor.Stop("cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise refactor.Stop("detect", f"Impeccable 검사가 {DETECT_SECONDS}초 안에 끝나지 않았다 — {width}px")
                try:
                    proc.wait(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    pass
            if halt is not None and halt.is_set():
                raise refactor.Stop("cancelled")
            out.seek(0)
            err.seek(0)
            done = subprocess.CompletedProcess(argv, proc.returncode, out.read(), err.read())
        finally:
            process.terminated(job)
            if job:
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
            else:
                with contextlib.suppress(OSError):
                    proc.kill()
            proc.wait()
    try:
        found = json.loads(done.stdout) if done.returncode in (0, 2) else None
    except ValueError:
        found = None
    if not isinstance(found, list) or (done.returncode == 2 and not found) or not all(isinstance(f, dict) for f in found):
        raise refactor.Stop("detect", f"Impeccable 검사가 실패했다 ({done.returncode}) — {diagnostic(done.stderr or done.stdout)[-400:]}")
    return [{"source": "detect", "tier": tier(f.get("antipattern", ""), f.get("severity", "")),
             "rule": f.get("antipattern", ""), "name": f.get("name", ""), "what": diagnostic(f.get("description") or ""),
             "where": diagnostic(f.get("snippet") or ""), "widths": [width]} for f in found]


# -- The phases ----------------------------------------------------------------

def place(repo: Path, rid: str) -> Path:
    return worktree_home(repo) / f"ui-survey-{rid}"


def checkout(w: Worker, run: dict) -> Path:
    """The detached linked worktree of the base commit every phase reads and the app runs from."""

    path = refactor.ensure_worktree(w.repo, place(w.repo, w.rid), run["base"], label="진단")
    installed(w.repo, path)
    return path


def installed(repo: Path, path: Path) -> None:
    """The checkout's installed `node_modules` beside each tracked `package.json`, copied into the worktree `path`:
    its app starts on what is installed, never on a fresh install. A link let the app write into the checkout: on
    2026-12-03 the diagnosis of ai-generation rewrote its `node_modules/.vite/deps`. A copy of 295 MB took 17 s."""

    listed = specs.sh(["git", "ls-files", "--", "package.json", "*/package.json"], path, 60).stdout.splitlines()
    for parent in {Path(p).parent for p in listed}:
        src, dst = repo / parent / "node_modules", path / parent / "node_modules"
        if src.is_dir() and not dst.exists():
            shutil.copytree(src, dst, symlinks=False)
    for target, kept in targets(repo, path):
        if not target.exists():
            with contextlib.suppress(OSError):   # absent, or another worktree holds it: this one builds from scratch
                kept.rename(target)


def targets(repo: Path, path: Path) -> list[tuple[Path, Path]]:
    """`(target, kept)`: the Cargo build folder beside each tracked `Cargo.lock` of the worktree `path`, and where it
    waits under `CARGO` between worktrees. A worktree takes it by a rename as it is made (`installed`) and gives it
    back as it goes (`dropped`), so only the first compiles the dependencies, and one worktree at a time owns it: no
    two builds or apps share a binary. On 2026-12-06 a candidate of video-translate-overlay-2 compiled its whole crate
    from an empty `target` past `oneshot_look.READY_SECONDS`. Not `CARGO_TARGET_DIR`: its `scripts/live.mjs` runs
    `target/debug/vto-web.exe`. A list that cannot be read is empty: the folder is then only rebuilt."""

    return [(path / p / "target", CARGO / repo.name / ("--".join(p.parts) or "root")) for p in cargo_roots(path)]


def cargo_roots(path: Path) -> list[Path]:
    """The folders of the worktree `path`, relative to it, that hold a tracked `Cargo.lock`; none when the list cannot
    be read."""

    listed = specs.sh(["git", "ls-files", "-z", "--", "Cargo.lock", "*/Cargo.lock"], path, 60)
    return [Path(p).parent for p in listed.stdout.split("\0") if p] if listed.returncode == 0 else []


def kept_out(root: Path) -> str:
    """The exclude pathspec for the Cargo build folder handed on under `root`. Git refuses an `add` whose pathspec
    names an ignored folder by its literal start, an exclude included, and most projects ignore `target`
    (video-translate-overlay-2, 2026-12-06): `[t]arget` starts it with a class instead, and the root's own glob
    characters are made literal (a backslash, a POSIX name may hold one, quotes the next character to git)."""

    # A class for `[ * ?` (Git for Windows reads a backslash in a pathspec as a separator), a doubled backslash for one.
    prefix = re.sub(r"[\[*?\\]", lambda m: "\\\\" if m[0] == "\\" else f"[{m[0]}]",
                    (root / "target").as_posix()[:-len("target")])
    return f":(exclude,glob){prefix}[t]arget/**"


def dropped(repo: Path, path: Path) -> None:
    """The worktree `path` removed, each Cargo build folder given back first (`targets`)."""

    if not path.exists() and not path.is_symlink():
        return
    owned = refactor.valid_worktree(repo, path)
    try:
        # Moving a linked Cargo target first would hide it from the teardown guard.
        if owned and not refactor._remnants(path, files=True):
            return
    except (OSError, UnicodeError):
        return
    for target, kept in targets(repo, path) if owned else []:
        if target.is_dir() and not target.is_symlink() and not kept.exists():
            kept.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):   # a file still held, or another drive: it goes with the worktree
                target.rename(kept)
    refactor.remove_worktree(repo, path)


def removed(repo: Path, rid: str) -> None:
    """The run's worktrees, the base commit's and any candidate's; a candidate's branch stays."""

    from . import ui_live, ui_sessions   # it reads this module's records

    ui_sessions.invalidate(repo.name, rid)
    ui_live.stop(rid)
    for path in [place(repo, rid), *worktree_home(repo).glob(f"ui-cand-{rid}-*"),
                 *worktree_home(repo).glob(f"ui-mock-{rid}-*")]:
        dropped(repo, path)


def asked(w: Worker, run: dict, phase: str, text: str, tag: str, shape, images: tuple = (), where: Path | None = None,
          system: str = SYSTEM, whole: bool = False, **write):
    """One turn and its block, shaped; a refused block goes back once with the reason. Read-only in the base
    worktree, unless `where` and `write` (`refactor.turn`'s) name a candidate's."""

    path = where or checkout(w, run)
    w.phase = phase
    said = refactor.turn(w, run, text, system, path, images, **write)
    try:
        return shape(said if whole else refactor.fenced(tag, said))
    except ValueError as exc:
        if whole:
            again = text + f"\n\nYour previous output was invalid: {exc}. Return all HTML/patch fences and metadata.\n" + (said[:1000] + "\n...\n" + said[-1000:] if len(said) > 4000 else said)
        else:
            again = refactor_survey.REPAIR.format(tag=tag, reason=exc, block=refactor.block(tag, said))
    w.phase = f"{phase}:repair"
    if "effort" in write:
        from .ui_sessions import refine_effort
        write["effort"] = refine_effort(run["role"])
    said = refactor.turn(w, run, again, system, path, images, **write)
    return shape(said if whole else refactor.fenced(tag, said))


PROFILE_PROMPT = (
    "Propose how this repository's web frontend is started for screenshots, and which screens it has. Read the "
    "package manifests, the dev or preview scripts, the router and the README; do not run anything.\n\n"
    "The server runs `command` from the repository root in PowerShell on Windows. It must start the app so that it "
    "listens on the port given in the environment variable `PORT` (`$env:PORT`) and answers `GET /` with 200, "
    "for example Vite's dev script given the flags --port $env:PORT --strictPort. Install steps do not belong in "
    "it: the worktree takes the checkout's installed node_modules.\n\n"
    "The screens are judged as a person sees them in use, so they are shot with data. The app starts on an empty "
    "data folder (`$env:APP_DATA_DIR`). Prefer the command that serves the app's real API, with the project's own "
    "stand-ins for outside services when it has them, over a frontend dev server whose API calls answer nothing. "
    "When the repository keeps a JSON list of `{\"method\", \"path\", \"body\"}` requests that fill the app (an e2e "
    "seed, for instance), name its repository path in `seed`: it is sent to the app after every start. Otherwise "
    "leave `seed` empty and say in `note` how the screens could be filled.\n\n"
    "List up to " + str(MAX_ROUTES) + " screens a person actually uses, each as a short plain `name` and the "
    "`path` it is served at on that port (`/`, `/settings`, `/other.html` for another page of the build). A route "
    "that needs an id takes one the seed makes, or one that the app shows with no data of its own. A screen a path "
    "alone does not open is still listed: a panel or dialog opened by a button, or a window its host fills by "
    "calling a function on the page (a companion or overlay window, which the host feeds through something like "
    "`window.report(...)`). Give it `ready`: the body of an async JavaScript function the shooter runs in the page "
    "after it loads, which clicks or calls what a person or the host would, using the page's own labels, test ids "
    "or the function the host calls, with sample values taken from the repository's tests. A page that talks to a "
    "desktop host usually falls back to HTTP in a browser: read its client before leaving it out. Leave a screen out "
    "only when no script can bring it up, and say why in `note`.\n\n"
    "Even a direct route needs `ready` if it loads data asynchronously. Await the visible, usable controls "
    "or populated content that confirms loading finished, not a timer or network silence.\n\n"
    "Each screen is shot on its own, in any order, on a freshly seeded app: a `ready` script must bring up "
    "everything its screen shows by itself, never rely on another screen's script having run, and must not create "
    "the same thing twice when it runs again. Data the seed lacks (a playlist, a summary, a key) is made by the "
    "script through the app's own API or form with values from the repository's tests; an outside id (a video, an "
    "image) is one the seed or the tests already use, never made up, since a made-up one draws a broken picture. "
    "A window whose host gives it "
    "a fixed size (a subtitle band, a popup) takes `size`, `[width, height]` in CSS pixels as the host sets it, read "
    "from the host's code or the test sample; any other screen leaves it out and is shot at several widths.\n\n"
    "Before the person picks, the server starts the app with your command and seed and shoots every screen once with "
    "its script, showing each picture or the error it met. So `note` does not repeat that nothing was run: it says "
    "only what is still unsettled for a person (a screen left out and why), in at most three short sentences.\n\n"
    "End with a fenced block labelled `ui-profile`:\n\n"
    '```ui-profile\n{"command": "...", "seed": "path/to/seed.json or empty", "routes": [{"name": "...", "path": '
    '"/"}, {"name": "...", "path": "/", "ready": "document.querySelector(\'[aria-label=Summary]\').click()"}, '
    '{"name": "...", "path": "/band.html", "ready": "window.report({...})", "size": [800, 64]}], '
    '"note": "what is still unsettled, or empty"}\n```'
)


def based(w: Worker, run: dict) -> dict:
    if not run.get("base"):
        run = w.note(base=refactor.git(w.repo, "rev-parse", "HEAD"),
                     branch=refactor.git(w.repo, "branch", "--show-current"))
    checkout(w, run)
    return w.note(phase="profile")


def profiled(w: Worker, run: dict) -> dict:
    # A command is executable. Never borrow it from another checkout with the same basename or a different base.
    if not run.get("rediscover"):
        for old in listing(w.repo.name):
            if (old["id"] == w.rid or old.get("origin") != str(w.repo.resolve())
                    or old.get("preview_base") != run["base"]):
                continue
            previews = old.get("previews") or {}
            cards = previews.get("screens", [])
            if previews.get("fault") or not cards or any(s.get("fault") or not s.get("pictures") for s in cards):
                continue
            try:
                profile = profile_shape(old.get("proposed"))
            except ValueError:
                continue
            return w.note(proposed=profile, reused_profile=old["id"], phase="preview")
    value = asked(w, run, "profile", PROFILE_PROMPT, "ui-profile", profile_shape)
    return w.note(proposed=value, phase="preview")


@contextlib.contextmanager
def opened(w: Worker, path: Path, profile: dict):
    """`launched`, yielding `take(route, picture, reach=None)`, which shoots one route at every width."""

    with launched(w, path, profile) as (browser, url):
        yield Shots(w, browser, url, path)


@contextlib.contextmanager
def launched(w: Worker, path: Path, profile: dict):
    """The app of the worktree `path` started by the profile's command and filled from its seed file, and a browser
    on the owner's screen, as the oneshot look is; yields `(browser, url)`."""

    from playwright.sync_api import sync_playwright

    try:
        with tempfile.TemporaryDirectory() as data, sync_playwright() as p:
            browser = ui_scan.browser(p.chromium)
            try:
                with ui_scan.served(w, path, profile["command"], Path(data)) as url:
                    if profile.get("seed"):   # every launch starts on an empty data folder
                        oneshot_look.seeded(path, url, profile["seed"])
                    yield browser, url
            finally:
                browser.close()
    except ValueError as exc:   # the harness refused to start or keep the app, or saw the halt
        cancelled = w.halt.is_set()
        raise refactor.Stop("cancelled" if cancelled else "app", diagnostic(str(exc)),
                            "" if cancelled else getattr(exc, "kind", "")) from None


def page_findings(errors, wide, width):
    problems = list(dict.fromkeys(errors))
    if wide:
        problems.append("가로로 넘친다 (scrollWidth 가 화면 폭보다 크다)")
    return [{"source": "page", "tier": "floor", "what": e, "widths": [width]} for e in problems]


class MissingEvidence(Exception):
    """A checkpoint needs a running app to replace it."""


def taken(w: Worker, browser, url: str, path: Path, route: dict, picture, reach=None, *,
          scan: bool = True, progress=None) -> tuple[dict, list[dict], dict]:
    """One route at every width: `(shots, findings, kept)`, the shots at `picture(width)`, the kept record by width,
    the page's own findings and `impeccable detect`'s."""

    shots, found, kept = {}, [], {}
    parts = progress.setdefault(route["name"], {}) if progress is not None else {}
    for width in WIDTHS:
        if w.halt.is_set():
            raise refactor.Stop("cancelled")
        if route.get("size") and shots:   # one size at every width: the first shot stands for each
            shots[str(width)], kept[str(width)] = shots[str(WIDTHS[0])], kept[str(WIDTHS[0])]
            continue
        key, image = str(width), picture(width)
        part = parts.get(key, {})
        if isinstance(part, dict) and part.get("done") and part.get("picture") == str(image):
            try:
                evidence = image.with_suffix(".json")
                if (improvement.file_hash(image) == part["image_hash"]
                        and improvement.file_hash(evidence) == part["evidence_hash"]):
                    saved = json.loads(evidence.read_text(encoding="utf-8"))
                    shots[key], kept[key] = str(image), saved["kept"]
                    found.extend(saved["findings"])
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                pass  # A lost or incomplete pair must be measured again.
        if browser is None:
            raise MissingEvidence
        w.phase = f"shoot {route['name']} {width}"
        part = parts[key] = {}
        if progress is not None:
            w.note(diagnosis=progress)
        try:
            with captured(browser, url, route, width, image, reach, halt=w.halt) as (record, errors, wide):
                part["picture"] = str(image)
                if progress is not None:
                    w.note(diagnosis=progress)
                findings = []
                if scan:
                    w.phase = f"detect {route['name']} {width}"
                    findings = detected(path, ui_scan.port(browser), viewport(route, width)[0], halt=w.halt)
            findings += page_findings(errors, wide, width)
            if progress is not None:
                evidence = image.with_suffix(".json")
                improvement.atomic(evidence, {"kept": record, "findings": findings})
                part.update(done=True, image_hash=improvement.file_hash(image),
                            evidence_hash=improvement.file_hash(evidence))
                w.note(diagnosis=progress)
        except Exception as exc:
            if w.halt.is_set():
                raise refactor.Stop("cancelled") from None
            if not isinstance(exc, refactor.Stop):
                exc = refactor.Stop("broken", diagnostic(f"{type(exc).__name__}: {exc}")[:400])
            if progress is not None:
                part["fault"] = exc.detail
                w.note(diagnosis=progress)
            raise exc from None
        shots[key], kept[key] = str(image), record
        found += findings
    return shots, merged(found), kept


def _diagnosis(w: Worker, run: dict, path: Path, take=None) -> tuple[list, dict]:
    """With no live session, replay only verified checkpoints or signal that a launch is needed."""
    profile = run["profile"]
    folder = folder_of(w.repo.name, w.rid)
    (folder / "shots").mkdir(parents=True, exist_ok=True)
    screens, kept = [], {}
    focus = picked(run)   # the screens picked at the profile: only they are shot
    inputs = [str(w.repo.resolve()), run["base"], profile, focus, WIDTHS, HEIGHT, PHONE_HEIGHT, IMPECCABLE]
    inputs.append(ui_scan.build_stamp(path, profile["command"]))
    stamp = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    progress = (run.get("diagnosis") or {}) if run.get("diagnosis_base") == stamp else {}
    if take is None:
        take = Shots(w, None, "", path)
    else:
        w.note(diagnosis_base=stamp, diagnosis=progress)
    for n, route in enumerate(profile["routes"], 1):
        if focus and route["name"] not in focus:
            continue
        shots, found, kept[route["name"]] = take(
            route, lambda width, n=n: folder / "shots" / f"{n}-{width}.png", progress=progress)
        at = kept[route["name"]][str(KEPT_AT)]
        screens.append({**route, "shots": shots, "findings": found, "kept": counts(at)})
    return screens, kept


def shot(w: Worker, run: dict) -> dict:
    """Bind reuse to the build that actually started, including any rebuild during launch."""
    path, profile = checkout(w, run), run["profile"]
    with opened(w, path, profile) as take:
        screens, kept = _diagnosis(w, run, path, take)
    improvement.atomic(folder_of(w.repo.name, w.rid) / "kept.json", kept)
    return w.note(screens=screens, phase="critique")


def critique_evidence(w: Worker, run: dict) -> tuple[list, dict]:
    aggregate = folder_of(w.repo.name, w.rid) / "kept.json"
    for attempt in range(2):
        try:
            if "diagnosis_base" not in run and not run.get("diagnosis"):
                # Before checkpoints, only the aggregate and the original shots existed.
                kept = json.loads(aggregate.read_text(encoding="utf-8"))
                for screen in run["screens"]:
                    if not set(map(str, SEEN)) <= screen["shots"].keys():
                        raise MissingEvidence
                    for width, image in screen["shots"].items():
                        if (not isinstance(kept[screen["name"]][width], dict)
                                or not Path(image).is_file() or not Path(image).stat().st_size):
                            raise MissingEvidence
                return run["screens"], kept
            path = place(w.repo, w.rid)
            screens, kept = _diagnosis(w, run, path)
        except (MissingEvidence, OSError, ValueError, KeyError, TypeError):
            if attempt:
                raise refactor.Stop("broken", "진단 사진과 검사 기록을 확인할 수 없다. 다시 촬영해 주세요.") from None
            run = shot(w, w.note(phase="shoot"))
        else:
            improvement.atomic(aggregate, kept)
            return screens, kept


PHASES = {"base": based, "profile": profiled, "shoot": shot}   # `ui_steps`, `ui_critic` and the rest add theirs
ASKED = {"depth": "깊이를 고르기", "presets": "후보 방향을 확인하기"}   # phases that wait on the person, no worker


def launch(repo: Path, run: dict) -> None:
    refactor.launch(repo, run, Worker)


def close_all(wait: bool = True) -> list[threading.Thread]:
    from . import ui_browser, ui_sessions

    workers = refactor.closed(_workers, wait)
    ui_sessions.close_all()
    browser = ui_browser.close(wait)
    if not wait and browser:
        workers.append(browser)
    return workers


def recover() -> None:
    """At start: a run left running is stopped, for `[재개]`."""

    for folder in RUNS.glob("*"):
        for run in listing(folder.name):
            if run["state"] == "running":
                update(folder.name, run["id"], state="stopped",
                       stopped={"reason": "restart", "detail": "서버가 다시 시작됐다 — [재개] 로 잇는다", "ts": time.time()})


# -- The routes ----------------------------------------------------------------

class Start(BaseModel):
    request_id: str
    rediscover: bool = False
    role: refactor_api.Role | None = None   # every turn of the run; none is `ROLE`, as before the card chose one


class Profile(BaseModel):
    command: str
    seed: str = ""
    routes: list[dict]
    note: str = ""
    screens: list[str] = []   # the routes to improve: only they are shot and judged; each candidate changes them all
    screen: str = ""   # one route, as a card from before several could be picked sends it


def mine(repo: Path, rid: str) -> dict:
    run = load(repo.name, rid) if REQUEST.fullmatch(rid) else None
    if run is None:
        raise HTTPException(404, "그런 화면 진단이 없다")
    return run


def live(repo: Path, run: dict) -> dict:
    """The run as listed: its worker's live phase, and the state of the task its adopted candidate became."""

    adopted = (run.get("candidates") or {}).get("adopted") or {}
    if task := adopted.get("task"):
        spec = specs.load(repo.name, task) or {}
        # The states it passed through, for the apply stage's timeline, and its pull request once opened; once its
        # merge is being reverted, the revert task's state too.
        run = {**run, "task": spec.get("state", "지워짐"), "worktree": spec.get("worktree", ""),
               "history": [{"ts": h["ts"], "state": h["state"]} for h in spec.get("history", []) if "state" in h],
               "pr": (spec.get("pr") or {}).get("number"),
               **({"reverting": (specs.load(repo.name, adopted["revert"]) or {}).get("state", "지워짐")}
                  if adopted.get("revert") else {})}
    with _lock:
        w = _workers.get((repo.name, run["id"]))
    return {**run, "live": w.live() or {"phase": w.phase}} if w else run


@router.get("/api/ui/runs")
def runs() -> dict:
    repo = current_repo()
    return {"repo": repo.name, "widths": list(WIDTHS), "runs": [live(repo, r) for r in listing(repo.name)]}


@router.post("/api/ui/runs")
def start(body: Start) -> dict:
    """A new diagnosis; the same request twice is one run. One open run a repository: a second waits for it."""

    repo = current_repo()
    if not REQUEST.fullmatch(body.request_id):
        raise HTTPException(400, "요청 id 가 올바르지 않다")
    role = refactor_api.runnable("진단", body.role).model_dump() if body.role else dict(ROLE)
    with _files:
        if run := load(repo.name, body.request_id):
            return run
        if any(r["state"] in ("running", "waiting") for r in listing(repo.name)):
            raise HTTPException(409, "이 저장소에는 끝나지 않은 화면 진단이 있다 — 그것을 끝내거나 멈춰라")
        run = {"id": body.request_id, "repo": repo.name, "created": time.time(), "updated": time.time(),
               "rediscover": body.rediscover,
               "state": "stopped", "phase": "base", "at": {"base": time.time()}, "role": role,
               "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False}}
        improvement.atomic(file_of(repo.name, run["id"]), run)
    launch(repo, run)
    return load(repo.name, run["id"])


@router.put("/api/ui/runs/{rid}/profile")
def confirm(rid: str, body: Profile) -> dict:
    """The person's profile, the proposal as they left it; the shots start from it."""

    repo = current_repo()
    with _files:
        run = mine(repo, rid)
        if run["phase"] != "confirm" or run["state"] != "waiting":
            raise HTTPException(409, "프로필을 확인할 단계가 아니다")
        try:
            profile = profile_shape(body.model_dump(exclude={"screens", "screen"}))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        names = body.screens or [body.screen]
        if not names or len(set(names)) != len(names) or not set(names) <= {r["name"] for r in profile["routes"]}:
            raise HTTPException(400, "고칠 화면을 하나 이상 골라라")
        previews = run.get("previews") or {}
        if (profile != run.get("proposed") or run.get("preview_base") != run.get("base")
                or previews.get("fault")):
            raise HTTPException(409, "현재 명령과 화면 목록으로 미리보기를 다시 찍어 주세요.")
        cards = {s["name"]: s for s in previews.get("screens", [])}
        for n, route in enumerate(profile["routes"], 1):
            if route["name"] not in names:
                continue
            card = cards.get(route["name"], {})
            for width in SEEN[:1] if route.get("size") else SEEN:
                part = card.get("parts", {}).get(str(width), {})
                image = folder_of(repo.name, rid) / "previews" / f"{n}-{width}.png"
                if (card.get("fault") or part.get("fault") or not part.get("done")
                        or part.get("picture") != str(image) or not image.is_file()):
                    raise HTTPException(409, f"‘{route['name']}’ 미리보기를 다시 검사하거나 선택에서 빼 주세요.")
        # The depth is asked after the diagnosis (`ui_candidates.deepened`), with the critic's verdict in view.
        run = update(repo.name, rid, profile=profile, phase="shoot", state="stopped", diagnosis=None,
                     candidates={"screens": names, "depth": "", "identity": "", "items": []})
    launch(repo, run)
    return load(repo.name, rid)


@router.post("/api/ui/runs/{rid}/resume")
def resume(rid: str) -> dict:
    repo = current_repo()
    with _files:   # read and write as one: a late duplicate must not undo the answer given or a stop since
        run = mine(repo, rid)
        if run["state"] == "stopped" and run["phase"] in ASKED:   # no worker: the question again
            return update(repo.name, rid, state="waiting", stopped=None)
    if run["state"] != "stopped" or run["phase"] not in PHASES:
        raise HTTPException(409, "멈춘 진단만 잇는다")
    launch(repo, run)
    return load(repo.name, rid)


@router.post("/api/ui/runs/{rid}/cancel")
def cancel(rid: str) -> dict:
    """Stops a running run where it is, or ends one waiting on its profile; the worktree goes either way."""

    repo = current_repo()
    from . import ui_sessions
    run = mine(repo, rid)
    with _lock:
        w = _workers.get((repo.name, rid))
    if w:
        w.cancel()   # its worker removes the worktree once the turn or the app has let go of it
        ui_sessions.invalidate(repo.name, rid)
        return run
    ui_sessions.invalidate(repo.name, rid)
    if run["state"] == "waiting":
        update(repo.name, rid, state="stopped",
               stopped={"reason": "cancelled", "ts": time.time(), "detail": ASKED.get(run["phase"], "프로필 확인") + " 전에 멈췄다"})
    removed(repo, rid)
    return load(repo.name, rid)


from . import ui_critic  # noqa: E402,F401 — last: its phase joins `PHASES`, and it reads this module whole
