"""Capture one prepared page and record its controls and rendering failures."""

import contextlib
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from .ui_profile import diagnostic
from .ui_scan import IMAGE_WAIT
from . import oneshot_look, refactor, ui_mocks, ui_page_audit

DRAWN = {"image": "그림", "stylesheet": "스타일", "script": "스크립트", "font": "글꼴"}   # what a page needs to look right

# What a candidate must keep (plan: "Kept check"): every element a script or a test reads, as `[key, filled]`.
# The key is what finds it — an href, a name, an id, a test id, else its place among its kind — and `filled` is
# whether its value or text is there. Wording may change; an element gone, or emptied, is lost. Hidden elements
# count too: a menu folded on a phone is still the page's. `text` is the visible lines, counted, never compared.
ATTRS = {"testid": "data-testid", "feature": "data-feature", "name": "name", "href": "href", "label": "aria-label",
         "id": "id", "title": "title", "placeholder": "placeholder",
         "controls": "aria-controls", "part": "data-ui-part"}   # a control's keys besides its text
KEPT = """() => {
  const all = s => [...document.querySelectorAll(s)];
  const said = e => (e.getAttribute('aria-label') || e.value || e.textContent || '').replace(/\\s+/g, ' ').trim();
  const key = (e, i, ...own) => own.find(Boolean) || e.id || '#' + (i + 1);
  const lines = (document.body ? document.body.innerText : '').split('\\n').map(l => l.trim()).filter(Boolean);
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  const paint = color => {
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, 1, 1);
  };
  const layers = [document.documentElement, document.body].filter(Boolean).map(el => getComputedStyle(el));
  const dark = layers.some(({colorScheme}) => colorScheme.includes('dark') &&
    (!colorScheme.includes('light') || matchMedia('(prefers-color-scheme: dark)').matches));
  for (const layer of layers) paint(layer.backgroundColor);
  if (document.body && !ctx.getImageData(0, 0, 1, 1).data[3]) {
    for (const el of document.body.children) {
      const rect = el.getBoundingClientRect();
      if (Math.min(rect.right, innerWidth) - Math.max(rect.left, 0) < innerWidth * 0.8 ||
          Math.min(rect.bottom, innerHeight) - Math.max(rect.top, 0) < innerHeight * 0.8) continue;
      const style = getComputedStyle(el);
      if (style.visibility !== 'visible') continue;
      ctx.globalAlpha = Number(style.opacity);
      paint(style.backgroundColor);
    }
  }
  // Paint the browser backdrop last so the wrapper check sees the combined page alpha.
  ctx.globalAlpha = 1;
  ctx.globalCompositeOperation = 'destination-over';
  paint(dark ? '#121212' : '#ffffff');
  const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
  const theme = 0.2126*r + 0.7152*g + 0.0722*b < 128 ? 'dark' : 'light';
  const controls = all(CONTROLS).map(e => {
    const keys = [...ATTRS.map(([k, a]) => [k, e.getAttribute(a)]),
      ['text', (e.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 80)]].filter(([, v]) => v)
      .map(([k, v]) => k + ':' + v);
    const r = e.getBoundingClientRect();
    const shown = r.width > 0 && r.height > 0 && e.checkVisibility({opacityProperty:true,visibilityProperty:true});
    const box = shown
      ? [r.left + scrollX, r.top + scrollY, r.width, r.height].map(Math.round) : null;
    return {keys, shown, box};
  }).filter(({keys}) => keys.length);
  return {
    theme,
    links: all('a[href]').map(a => [a.getAttribute('href'), !!said(a)]),
    nav_links: all('a[href]').filter(a => a.closest(
      'nav,[role=navigation],[role=menu],[role=menubar],[data-ui-shell="nav"],[data-ui-shell="bottom-nav"]'))
      .map(a => a.getAttribute('href')),
    fields: all('input, select, textarea').map((e, i) => [key(e, i, e.name), !!e.value]),
    buttons: all('button, [role=button], input[type=submit]').map((e, i) =>
      [key(e, i, e.getAttribute('data-testid'), e.name), !!said(e)]),
    testids: all('[data-testid]').map(e => [e.getAttribute('data-testid'), !!said(e)]),
    headings: all('h1, h2, h3, h4, h5, h6').map((e, i) => [key(e, i), !!said(e)]),
    text: [...new Set(lines)].slice(0, 2000),
    elements: controls.map(({keys, shown}) => [keys, shown]),
    element_boxes: controls.map(({box}) => box),
  };
}""".replace("CONTROLS", repr("a[href], button, [role=button], [role=link], [role=tab], [role=menuitem], "
                              "[role=switch], [role=checkbox], input, select, textarea, summary, [data-testid], [data-feature]")) \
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


def _is_blank(page, *, waiting=False):
    try:
        return page.evaluate("""waiting => (!waiting || window.__uiReady === null)
            && (document.body?.innerText || '').trim().length < 5""", waiting)
    except Exception:  # A navigation can discard the execution context while collecting diagnostics.
        return False


def _boot_failed(page, scripts, pending):
    if not scripts or pending or time.monotonic() - scripts[0][0] < 2.5:
        return False
    return _is_blank(page, waiting=True) and not pending


SETUP_MS = 60_000
HELPERS = """const guardedReady = (() => {""" + IMAGE_WAIT + """
// Separate injections in one frame must share the outermost patch.
const guard = Symbol.for('ui.capture.decode');
function install(proto) {
  const orig = proto.decode;
  const controllers = new Set();
  function decode() {
    if (!controllers.size || this.loading !== 'lazy' || this.complete || !this.isConnected || !hasSource(this))
      return orig.call(this);
    const current = [...controllers].at(-1);
    return loaded(this, current.signal).then(() => orig.call(this));
  }
  decode[guard] = {orig, controllers};
  proto.decode = decode;
  return decode[guard];
}

globalThis.$ui = Object.freeze({
  fixture: path => fetch('/__ui_fixture__/' + encodeURIComponent(path === '..' || path === '.' ? '' : path)),
  sleep: ms => new Promise(resolve => setTimeout(resolve, ms)),
  async waitFor(fn, ms = 15000, step = 100) {
    const end = performance.now() + ms;
    const timeout = new Error('$ui.waitFor timed out after ' + ms + ' ms');
    let timer;
    try {
      const deadline = new Promise((_, reject) => { timer = setTimeout(() => reject(timeout), ms); });
      while (performance.now() < end) {
        const result = await Promise.race([Promise.resolve().then(fn).catch(() => null), deadline]);
        if (result) return result;
        await Promise.race([$ui.sleep(step), deadline]);
      }
      throw timeout;
    } finally { clearTimeout(timer); }
  },
  async imagesReady(selector = 'img', ms = 15000) {
    const images = [...document.querySelectorAll(selector)].filter(i =>
      i instanceof HTMLImageElement && hasSource(i) && (i.loading !== 'lazy' || inViewport(i)));
    const controller = new AbortController();
    let timer;
    try {
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('$ui.imagesReady timed out after ' + ms + ' ms')), ms);
      });
      await Promise.race([deadline, Promise.all(images.map(async img => {
        await loaded(img, controller.signal);
        if (!img.isConnected || controller.signal.aborted) return;
        if (!img.naturalWidth)
          throw new Error('Image failed to load: ' + (img.getAttribute('src') || img.currentSrc || selector));
        await img.decode();
      }))]);
    } finally {
      clearTimeout(timer);
      controller.abort();
    }
  },
  async json(url, opts) {
    const response = await fetch(url, opts);
    if (!response.ok) throw new Error(response.status + ' ' + await response.text());
    const text = await response.text();
    return text ? JSON.parse(text) : null;
  },
  byText: (selector, text) => [...document.querySelectorAll(selector)].find(el => (el.textContent || '').trim() === text),
  async clickText(selector, text, ms = 15000) {
    (await $ui.waitFor(() => $ui.byText(selector, text), ms)).click();
  },
  setValue(el, value) {
    const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype :
      el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
    for (const type of ['input', 'change']) el.dispatchEvent(new Event(type, {bubbles: true}));
  }
});

return async (run, ms) => {
  const proto = HTMLImageElement.prototype;
  const {orig, controllers} = proto.decode[guard] || install(proto);
  const controller = new AbortController();
  controllers.add(controller);
  let timer;
  try {
    if (ms === undefined) return await run();
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('ready timed out')), ms);
    });
    return await Promise.race([run(), deadline]);
  } finally {
    clearTimeout(timer);
    controllers.delete(controller);
    if (!controllers.size) proto.decode = orig;
    controller.abort();
  }
};
})();
"""


def _watch(page, url, errors, api_url=None, scripts=None):
    origins = (url.rstrip("/") + "/",)
    if api_url:
        api_url = api_url.rstrip("/")
        origins += (api_url + "/", api_url.replace("127.0.0.1", "localhost") + "/")
    pending: dict = {}
    failures: list[str] = []

    def requested(request):
        if request.resource_type in ("fetch", "xhr", "script") and request.url.startswith(origins):
            pending[request] = f"{request.method} {urlsplit(request.url).path[:160]}"

    def finished(request, failure=""):
        target = pending.pop(request, None)
        if target and scripts is not None and request.resource_type == "script" and (
                isinstance(failure, int) and failure >= 500 or str(failure).startswith((
                    "net::ERR_CONNECTION_", "net::ERR_NAME_NOT_RESOLVED", "net::ERR_TIMED_OUT"))):
            scripts.append((time.monotonic(), f"{diagnostic(urlsplit(request.url).path)[:160]} ({failure})"))
        if target and failure and request.resource_type != "script":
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
    return pending, failures


def setup_app(browser, url: str, script: str, halt=None):
    """Persist shared data once, before shooting any route in its own browser context."""
    from playwright.sync_api import Error

    if halt is not None and halt.is_set():
        raise refactor.Stop("cancelled")
    try:
        page = browser.new_page()
        try:
            errors = []
            scripts = []
            api = ui_mocks.install(page, url, fixture=ui_mocks.uses_fixture(script))
            pending, failures = _watch(page, url, errors, api, scripts)
            opened = page.goto(url.rstrip("/") + "/", wait_until="domcontentloaded", timeout=oneshot_look.PAGE_MS)
            if opened is not None and opened.status >= 400:
                raise oneshot_look.LaunchFailed("setup", f"앱 초기화 주소가 응답하지 않았다 ({opened.status})")
            readied(page, {"name": "setup", "ready": script}, errors, 0, pending, failures, halt,
                    timeout=SETUP_MS, early_alert=False, scripts=scripts)
        finally:
            page.close()
    except refactor.Stop as exc:
        if exc.reason != "ready":
            raise
        raise oneshot_look.LaunchFailed("setup", exc.detail) from exc
    except Error as exc:
        raise oneshot_look.LaunchFailed("setup", diagnostic(str(exc))) from exc


def _pending_data(pending):
    return any(request.resource_type in ("fetch", "xhr") for request in pending or ())


def _unfinished_images(page):
    # A non-yielding ready script can also block evaluate. Keep this probe bounded.
    try:
        images = page.wait_for_function("""() => {""" + IMAGE_WAIT + """
          return [...document.images].filter(i => hasSource(i) && (!i.complete || !i.naturalWidth)).map(i => {
            const pos = !i.getClientRects().length ? 'hidden' : inViewport(i) ? 'in-view' : 'offscreen';
            const rank = (pos === 'in-view' ? 0 : 2) + (i.complete ? 0 : 1);
            const src = i.getAttribute('src') || i.currentSrc || i.getAttribute('srcset');
            return {rank, data: [src, i.loading, String(i.complete), i.naturalWidth, i.naturalHeight, pos]};
          }).sort((a, b) => a.rank - b.rank).slice(0, 3).map(item => item.data);
        }""", timeout=500).json_value()
        return [f"이미지 미완료 · {diagnostic(src)[:160]} (loading={loading}, complete={complete}, {nw}x{nh}, {pos})"
                for src, loading, complete, nw, nh, pos in images]
    except Exception:  # Navigation can destroy the execution context.
        return []


def _release_ready(page, outcome):
    # The driver can stop waiting before the script settles. Release the guard on a live page.
    if outcome is not True and not page.is_closed():
        with contextlib.suppress(Exception):
            page.wait_for_function("() => { window.__uiStopReady?.(); return true }", timeout=300)


def readied(page, route: dict, errors=(), start: int = 0, pending=None, failures=(), halt=None, *,
            timeout=None, early_alert: bool = True, scripts=()) -> None:
    """Keep the deadline outside the page so even a script that never yields can be stopped."""

    from playwright.sync_api import TimeoutError as Late

    from .ui_improve import READY_MS

    def failed(why: str, *, boot=False) -> refactor.Stop:
        if halt is not None and halt.is_set():
            return refactor.Stop("cancelled")
        # Read the live list here: ready scripts can emit errors while their completion is awaited.
        if failures:
            why = f"{failures[-1]} · {why}"
        details = [*failures[:-1], *errors[start:]]
        details = list(dict.fromkeys(details))[:5] + _unfinished_images(page)
        context = "\n".join(oneshot_look.excerpt(diagnostic(e), 400) for e in dict.fromkeys(details))
        message = f"화면 `{diagnostic(route['name'])}` 의 준비 단계가 실패했다 — {diagnostic(why)[:300]}"
        exc = refactor.Stop("ready", message + ("\n" + context if context else ""))
        if boot and scripts:
            exc.fatal_scripts = list(dict.fromkeys(path for _, path in scripts))[:5]
        return exc

    outcome = None
    try:
        page.evaluate(f"""() => {{ window.__uiReady = null; {HELPERS}
          (run => {{
            const stopped = new Promise(resolve => {{ window.__uiStopReady = resolve }});
            setTimeout(() => guardedReady(() => Promise.race([stopped, run()]))
              .then(() => {{ window.__uiReady = true }}, e => {{ window.__uiReady = String(e && e.message || e) }})
              .finally(() => {{ delete window.__uiStopReady }}), 0);
          }})(async () => {{\n{route['ready']}\n}});
        }}""")
        # Only an outstanding data request earns more time. Never wait for network silence.
        began = time.monotonic()
        limit = timeout or READY_MS
        while True:
            if halt is not None and halt.is_set():
                raise refactor.Stop("cancelled")
            remaining = limit - (time.monotonic() - began) * 1000
            if remaining <= 0:
                if timeout is None and limit == READY_MS and _pending_data(pending):
                    limit = 3 * READY_MS
                    continue
                waiting = f" · 응답 대기 {next(iter(pending.values()))}" if pending else ""
                raise failed(f"{limit // 1000}초 안에 끝나지 않았다{waiting}", boot=True)
            try:
                # An optional API can return 404. Only surface it early with a visible screen error.
                check = "() => window.__uiReady !== null"
                if early_alert and failures:
                    check += """ || [...document.querySelectorAll('[role=alert]')].some(el => {
                        if (!el.getClientRects().length || !el.innerText.trim()) return false;
                        window.__uiReady = el.innerText.trim().slice(0, 240);
                        return true;
                    })"""
                page.wait_for_function(check, timeout=min(1000, remaining))
                break
            except Late:
                if _boot_failed(page, scripts, pending):
                    raise failed(f"스크립트를 불러오지 못했다 · {scripts[0][1]}", boot=True)
        if halt is not None and halt.is_set():
            raise refactor.Stop("cancelled")
        outcome = page.evaluate("() => window.__uiReady")
    except refactor.Stop:
        raise
    except Exception as exc:   # noqa: BLE001 — Playwright raises its own Error, a script that does not parse too
        raise failed(str(exc).partition("\n")[0]) from None
    finally:
        _release_ready(page, outcome)
    if outcome is not True:   # an error's message is a string, whatever it says
        raise failed(str(outcome), boot=bool(scripts and _is_blank(page)))


class CaptureRecord(dict):
    """Transient evidence stays outside the serialized kept keys."""


@contextlib.contextmanager
def captured(browser, url: str, route: dict, width: int, picture: Path | None, reach=None, *, halt=None):
    """One page at one width as launched, after its `ready` script: its picture, its kept record, its uncaught
    errors, whether it overflows sideways. A script that throws stops the run: the screen would be shot as
    something else. `reach(page, load)` (`ui_actions.reacher`) adds the record's `reached`, after the shot."""

    from .ui_improve import SEEN, settled, viewport

    errors: list[str] = []
    # The PC and phone shots, and a host-sized window's one shot, keep their element boxes for a right-click.
    seen = width in SEEN or bool(route.get("size"))
    width, height = viewport(route, width)
    page = browser.new_page(viewport={"width": width, "height": height})
    try:
        trace = []
        api = ui_mocks.install(page, url, route.get("mocks", ()), trace=trace,
                               fixture=ui_mocks.uses_fixture(route.get("ready")))
        scripts = []
        pending, failures = _watch(page, url, errors, api, scripts)

        def load() -> None:
            start = len(errors)
            pending.clear()
            failures.clear()
            scripts.clear()
            opened = page.goto(url + route["path"], wait_until="domcontentloaded", timeout=oneshot_look.PAGE_MS)
            if opened is not None and opened.status >= 400:   # the screen itself: `goto` does not throw on a 404
                raise refactor.Stop("ready", f"화면 주소가 응답하지 않았다 ({opened.status}) {diagnostic(opened.url)[:200]}")
            if route.get("ready"):
                readied(page, route, errors, start, pending, failures, halt, scripts=scripts)
            else:
                page.wait_for_timeout(800)   # A loading placeholder can be stable for several frames.
            settled(page)

        load()
        if picture is not None:
            page.screenshot(path=str(picture), full_page=not route.get("size"))   # a host's window does not scroll
        kept = CaptureRecord(page.evaluate(KEPT))
        if picture is not None:
            kept.audit = ui_page_audit.audit_page(page, route, width)
            kept.empty_mocks = trace.copy()
        wide = page.evaluate("document.documentElement.scrollWidth") > width
        yield kept, errors, wide
        if seen and picture is not None:
            from . import ui_refine

            ui_refine.boxed(page, picture)
        if reach:
            kept["reached"] = reach(page, load)
    finally:
        page.close()
