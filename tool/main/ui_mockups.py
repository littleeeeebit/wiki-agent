"""Offline HTML candidate generation, localized patches and two-viewport snapshots."""

from __future__ import annotations

import contextlib
import json
import re
import tempfile
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, Response

from common import worktree_home as worktree_home
from . import refactor, ui_actions, ui_capture, ui_consistency, ui_fonts, ui_improve, ui_mockup_audit, ui_refine, ui_roles, ui_visual, work
from .query import current_repo

LEGACY_BUILDER = ("Improve the existing app source in this candidate's worktree. Use read and edit tools without "
                  "shell commands; the server commits, launches and checks it. Preserve real content, data/API "
                  "wiring, routes, test ids, queried selectors and terms/consent. Do not edit tests, manifests or "
                  "lockfiles, add dependencies or edit outside this worktree. Follow the requested depth and "
                  "composition and return ui-candidate metadata. Write in English.\n\n" + ui_improve.GUIDES)


def mockup_blocks(said: str, target_names: list[str], previous: dict[str, str] | None = None,
                  *, partial: bool = False) -> dict[str, str]:
    out = {}
    for kind, raw_name, body in re.findall(r"```(ui-mockup|ui-patch)(?::([^\r\n]*))?\s*\r?\n(.*?)```", said, re.S):
        name = raw_name.strip() or (target_names[0] if len(target_names) == 1 else "")
        if name not in target_names or name in out:
            raise ValueError(f"Unknown or repeated mockup screen: {name!r}")
        html = body.strip()
        if kind == "ui-patch":
            if previous is None or name not in previous:
                raise ValueError(f"No previous HTML for patch: {name}")
            try:
                patches = json.loads(body)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid ui-patch JSON for {name}: {exc}") from exc
            if not isinstance(patches, list) or not patches:
                raise ValueError("ui-patch must be a non-empty JSON array")
            html = apply_patch(previous[name], patches, name)
        if not re.search(r"<(?:html\b|!doctype\b|body\b)", html, re.I):
            raise ValueError(f"Missing HTML document for {name}")
        out[name] = html
    if partial:
        if not out:
            raise ValueError("Missing ui-mockup blocks: " + ", ".join(target_names))
    elif set(out) != set(target_names):
        raise ValueError("Missing ui-mockup blocks: " + ", ".join(n for n in target_names if n not in out))
    return out


def apply_patch(html: str, patches: list, name: str) -> str:
    for index, patch in enumerate(patches, 1):
        if not isinstance(patch, dict) or not isinstance(patch.get("target"), str) or not patch["target"] \
                or not isinstance(patch.get("replacement"), str):
            raise ValueError("Each patch needs a non-empty target and a string replacement")
        target, replacement = patch["target"], patch["replacement"]
        if target == replacement:
            continue
        count = html.count(target)
        if count == 1:
            html = html.replace(target, replacement, 1)
            continue
        if count == 0 and target.strip():
            lines = html.splitlines(keepends=True)
            wanted = [line.rstrip() for line in target.splitlines()]
            matches = [i for i in range(len(lines) - len(wanted) + 1)
                       if [line.rstrip() for line in lines[i:i + len(wanted)]] == wanted]
            if len(matches) == 1:
                start = sum(map(len, lines[:matches[0]]))
                end = start + sum(map(len, lines[matches[0]:matches[0] + len(wanted)]))
                ending = lines[matches[0] + len(wanted) - 1]
                if ending.endswith("\n") and not target.endswith(("\n", "\r")):
                    end -= 2 if ending.endswith("\r\n") else 1
                html = html[:start] + replacement + html[end:]
                continue
        raise ValueError(f"Patch target must occur exactly once in {name} "
                         f"(patch {index}, found {count}, starts with {target[:80]!r}). "
                         "Use a shorter unique excerpt copied from the source or return a complete ui-mockup.")
    return html


def bare_checkout(repo: Path, path: Path, base: str) -> Path:
    if not path.exists():
        refactor.git(repo, "worktree", "add", "--detach", str(path), base)
    return path


def mockup_paths(item: dict) -> dict[str, str]:
    paths = {n: v["mockup"] for n, v in (item.get("views") or {}).items() if v.get("mockup")}
    return paths | (item.get("mockups") or {})


def read_mockups(item: dict) -> dict[str, str]:
    return {name: Path(path).read_text(encoding="utf-8") for name, path in mockup_paths(item).items()}


def source_text(repo: Path, run: dict, item: dict, screens: list[str] | None = None) -> str:
    if html := read_mockups(item):
        if screens is not None:
            wanted = set(screens)
            html = {name: text for name, text in html.items() if name in wanted}
        return "\n\n".join(f"Screen {name}:\n```html\n{text[:ui_refine.DIFF]}\n```" for name, text in html.items())
    return refactor.git(repo, "diff", run["base"], item["commit"])[:ui_refine.DIFF] if item.get("commit") else ""


def selected(screens: list[dict], item: dict) -> list[dict]:
    request = item.get("request") or {}
    if request.get("scope") == "all" or not screens:
        return screens
    valid = {s["name"] for s in screens}
    default_screen = request.get("screen") if request.get("screen") in valid else screens[0]["name"]
    points = [*request.get("pins", []), *request.get("targets", [])]
    take = request.get("take")
    if take is not None:
        take_screen = take.get("screen") or request.get("screen") or ""
        if take_screen not in valid:
            return screens
        names = {p.get("screen") or default_screen for p in points} | {take_screen}
        return [s for s in screens if s["name"] in names] or screens
    if points:
        names = {p.get("screen") or default_screen for p in points}
        return [s for s in screens if s["name"] in names] or screens
    if request.get("screen") in valid:
        return [s for s in screens if s["name"] == request["screen"]]
    return screens


PATCH = ("Each patch is {\"target\": \"exact unique old HTML\", \"replacement\": "
         "\"new HTML\"}. Preserve everything outside the request. Do not edit repository files. "
         "Then return the `ui-candidate` metadata block.\n")


def revision_request(item: dict) -> dict:
    return (item.get("variants") if item.get("state") == "variants" else item.get("request")) or {}


def revised(text: str, screens: list[dict], item: dict) -> str:
    html = read_mockups(item)
    request = revision_request(item)
    layout = ""
    if item.get("state") == "revise":
        notes = [request.get("text", ""), *(p.get("note", "") for p in request.get("pins", [])),
                 *(t.get("note", "") for t in request.get("targets", []))]
        editable = {s["name"] for s in screens}
        for name, source in html.items():
            if name not in editable and any(name.casefold() in note.casefold() for note in notes):
                text += f"\n\nRead-only reference screen `{name}` (never patch):\n```html\n{source}\n```"
        views = item.get("views") or {}
        layout = ui_refine.pin_layout(request, views) + ui_refine.matching_layout(request, views, editable)[0]
        if len(html) > 1:
            layout += ("\n\nWhen asked to match another screen, reuse its markup and CSS. Match the measured outer "
                       "block and inner elements. Adjust parent grid columns, padding, gaps and responsive rules "
                       "where needed. Changing only inner tags is insufficient. Keep the reference unchanged.")
    instruction = ("Return either ui-patch or ui-mockup fences for the requested screens. " if request.get("deep") or request.get("take") else
                   "Return ONLY localized ui-patch:<ScreenName> JSON arrays with minimal changed hunks; "
                   "do not reprint full HTML unless over 50% of its structure changes. ")
    if len(screens) > 1:
        instruction += "Return fences only for screens that actually change, and omit unchanged screens. "
    return text + "\n\n" + "\n\n".join(
        f"Current screen `{s['name']}`:\n```html\n{html[s['name']]}\n```" for s in screens) + layout + "\n\n" + instruction + PATCH


def generated(w, run: dict, item: dict, screens: list[dict], task: str, path: Path, images=(), tools="", *, phase="") -> dict:
    from . import ui_candidates as c, ui_sessions

    names = [s["name"] for s in screens]
    previous = read_mockups(item) or None
    request = revision_request(item)
    check_size = item.get("state") == "revise" and ui_refine.matching_layout(request, item.get("views", {}), set(names))[1]
    findings = c.counted(c.screens_of(run))
    if run.get("oneshot") and not findings:
        task += '\nThere are no diagnosis findings. Use "answers": [] in the ui-candidate block.\n'
    marks = run["candidates"].get("marks")
    if marks is not None:
        ids = {str(a["id"]) for screen in screens for a in ui_actions.of(screen)}
        marks = {key: mark for key, mark in marks.items() if key in ids}
    def shape(said):
        nonlocal check_size
        try:
            html = mockup_blocks(said, names, previous, partial=previous is not None)
            if previous and item.get("state") == "revise":
                html = {name: body for name, body in html.items() if body != previous[name]}
                if not html:
                    raise ValueError("The revision changed no HTML. Apply the requested change to the current source.")
        except ValueError as exc:
            raise refactor.Stop("format", str(exc)) from exc
        value = refactor.fenced("ui-candidate", said)
        meta = c.candidate_shape(value, findings, marks)
        if check_size:
            check_size = False  # One measured correction. The final capture reports any remaining difference.
            with tempfile.TemporaryDirectory(dir=path) as temp:
                folder = Path(temp)
                trial = {**item, "mockups": write_mockups(run, {**previous, **html}, folder)}
                result = shoot_mockups(w, run, trial, folder, screens)
                layout, differences = ui_refine.matching_layout(request, result["views"], set(names))
                if differences:
                    raise ValueError("The browser measured the proposed patch. The requested sizes still differ. "
                                     "Rework the parent layout in the original source and return the entire patch."
                                     + layout)
        return {"html": html, **meta}

    # asked normally shapes one JSON fence; HTML and metadata must be validated together on the repair turn too.
    try:
        if phase == "compose" and (reply := _prior_composition(path, task)):
            with contextlib.suppress(refactor.Stop, ValueError):
                return shape(reply)
        opts = {"git_check": False, "isolate": True} if phase or item.get("mockups") else {}
        if item.get("mockups") and not phase:
            deep, take = request.get("deep", False), bool(request.get("take"))
            stage = "variants" if item.get("state") == "variants" else "revise"
            slot = ui_roles.slot_for(stage, deep=deep, take=take, targets=len(screens))
            _, role = ui_roles.resolve(run, slot)
            effort = ui_sessions.refine_effort(role, deep=deep, multi_screen=len(screens) > 1, take=take)
            opts.update(slot=slot, effort=effort, session_key=(w.repo.name, w.rid, item["id"]))
        return ui_improve.asked(w, run, phase or f"build {item['id']}", task, "ui-candidate", shape, images,
                                where=path, system=c.BUILDER, write=False, tools=tools, whole=True, **opts)
    finally:
        if parent := getattr(w, "_parent", None):
            parent.absorb(w)


def _prior_composition(path: Path, task: str) -> str:
    """Only reuse a completed turn for the same screen, round and source on resume."""
    rows = work.recall(path, limit=2)
    if len(rows) == 2:
        request, reply = rows
        prompt = request.get("text", "")
        if (request.get("role") == "user" and reply.get("role") == "assistant" and not reply.get("error")
                and (prompt == task or prompt.startswith(task + "\n\nYour previous output was invalid: "))):
            return reply["text"]
    return ""


OFFLINE_FONT_ORIGIN = "http://ui-fonts.local"


def _offline(route):
    url = route.request.url
    if not url.startswith(OFFLINE_FONT_ORIGIN + "/"):
        return route.abort()
    font = ui_fonts.font_response(url.removeprefix(OFFLINE_FONT_ORIGIN + "/"))
    if not font:
        return route.fulfill(status=404)
    data, mime = font
    route.fulfill(status=200, body=data, content_type=mime, headers={"Access-Control-Allow-Origin": "*"})


def _baseline(w):
    path = ui_improve.folder_of(w.repo.name, w.rid) / "kept.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _scheme(run, screen, baseline):
    from . import ui_candidates

    if ui_candidates.depth_of((run.get("candidates") or {}).get("depth") or "") == "fresh":
        return None
    return screen.get("theme") or baseline.get(screen["name"], {}).get(str(ui_improve.KEPT_AT), {}).get("theme")


@contextlib.contextmanager
def _loaded(browser, screen, html_file, vw, vh, *, color_scheme: str | None = None):
    page = browser.new_page()
    try:
        if color_scheme in ("dark", "light"):
            page.emulate_media(color_scheme=color_scheme)
        page.set_viewport_size({"width": vw, "height": vh})
        page._ui_errors = []
        page.on("pageerror", lambda error: page._ui_errors.append(str(error)))
        page.route(re.compile(r"^https?://"), _offline)
        def load():
            page._ui_errors.clear()
            page.goto(html_file.resolve().as_uri(), wait_until="load", timeout=5000)
            if css := ui_fonts.offline_css(OFFLINE_FONT_ORIGIN):
                page.add_style_tag(content=css)
            page.evaluate("() => Promise.race([document.fonts.ready.then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))), new Promise(r => setTimeout(r, 1000))])")
        load()
        # Host-populated mockups already carry their state; only call a host function when present.
        ready = screen.get("ready", "")
        functions = re.findall(r"window\.([\w$]+)\s*\(", ready)
        if functions and all(page.evaluate("k => typeof window[k] === 'function'", f) for f in functions):
            with contextlib.suppress(Exception):
                page.evaluate("() => {" + ui_capture.HELPERS + "return (async () => {\n" + ready + "\n})(); }")
        yield page, load
    finally:
        page.close()


def measure_reference(w, run, screen, path, widths):
    from . import ui_browser

    scheme = _scheme(run, screen, _baseline(w))
    html = path.read_text(encoding="utf-8")
    def measure(browser):
        fingerprints = {}
        for width in widths:
            if w.halt.is_set():
                raise refactor.Stop("cancelled")
            with _loaded(browser, screen, path, *ui_improve.viewport(screen, width), color_scheme=scheme) as (page, _):
                fingerprints[str(width)] = ui_consistency.fingerprint(page, html)
        return {"fingerprint": fingerprints}
    return ui_browser.run(measure)


def _screenshots(page, picture, long_page, view, width, review):
    # Stitched pages displace fixed controls and hide the first viewport's hierarchy.
    if review:
        first = picture.with_name(f"first-{width}.png") if long_page else picture
        if long_page:
            page.screenshot(path=str(first))
        view.setdefault("first_shots", {})[str(width)] = str(first)
    page.screenshot(path=str(picture), full_page=long_page)


def shoot_mockups(w, run: dict, item: dict, folder: Path, screens: list[dict] | None = None,
                  reference_view: dict | None = None, *, draft: str = "", audit: bool = False,
                  review_all: bool = False) -> dict:
    from . import ui_browser, ui_candidates as c

    all_screens = c.screens_of(run)
    review = audit and not draft and item.get("visual_review")
    screens = all_screens if screens is None else screens
    baseline = _baseline(w)
    each = dict(item.get("views") or {})
    if not draft and len(all_screens) > 1 and any(not each.get(s["name"], {}).get("fingerprint") for s in all_screens if s not in screens):
        screens = all_screens
    def capture(browser):
            for screen in screens:
                name = screen["name"]
                scheme = _scheme(run, screen, baseline)
                records_before = baseline.get(name, {})
                before = {str(k): records_before.get(str(k), records_before.get("1440", {}) if k == 1920 else {})
                          for k in ui_improve.SEEN}
                index = next(n for n, s in enumerate(all_screens, 1) if s["name"] == name)
                sub = folder if draft or index == 1 else folder / f"screen-{index}"
                sub.mkdir(parents=True, exist_ok=True)
                html_file = Path(item["mockups"][name])
                shots, records, findings, fingerprints = {}, {}, [], {}
                view = {}
                ids = {a["id"] for a in ui_actions.of(screen)}
                openers = [f["opener"] for f in item.get("folded") or [] if f["action"] in ids]
                audits = {}
                html = html_file.read_text(encoding="utf-8")
                for width in (ui_improve.SEEN[:1] if screen.get("size") else ui_improve.SEEN):
                    if w.halt.is_set():
                        raise refactor.Stop("cancelled")
                    w.phase = f"mockup shoot {item['id']} {name} {width}"
                    vw, vh = ui_improve.viewport(screen, width)
                    with _loaded(browser, screen, html_file, vw, vh, color_scheme=scheme) as (page, load):
                        record = page.evaluate(ui_improve.KEPT)
                        scroll_h = page.evaluate("document.documentElement.scrollHeight")
                        wide = page.evaluate("document.documentElement.scrollWidth") > vw
                        picture = sub / f"{draft}{width}.png"
                        _screenshots(page, picture, not screen.get("size") and scroll_h > vh, view, width, review)
                        fingerprints[str(width)] = ui_consistency.fingerprint(page, html)
                        if audit:
                            result = ui_mockup_audit.audit_page(page, screen, width, html=html, page_errors=page._ui_errors)
                            audits[str(width)] = result
                        if not draft:
                            ui_refine.boxed(page, picture)
                            if audit:
                                ui_mockup_audit.probe_widths(page, screen, width, result, records_before,
                                                             run["candidates"].get("marks"))
                        if openers:
                            record["reached"] = ui_actions.reacher(openers, ui_improve.KEPT,
                                                                  lambda p: p.wait_for_timeout(50))(page, load)
                        records[str(width)], shots[str(width)] = record, str(picture)
                        if audit:
                            ui_mockup_audit.check_actions(result, screen, width, run["candidates"].get("marks"),
                                                         {**record, "folded": item.get("folded", [])},
                                                         before[str(width)])
                            findings.extend(result["floor"])
                            findings.extend(result["craft"])
                            findings.extend(result.get("responsive", []))
                        elif wide:
                            findings.append({"source": "page", "tier": "floor", "what": "가로로 넘친다", "widths": [width]})
                if screen.get("size"):
                    records["375"], shots["375"] = records["1920"], shots["1920"]
                view.update(fingerprint=fingerprints, mockup=str(html_file), shots=shots, findings=findings,
                            kept=ui_improve.counts(records["1920"]))
                if audit:
                    view.update(audits=audits, findings=ui_improve.merged(findings))
                if "marks" in run["candidates"]:
                    view["fates"] = ui_refine.fates(ui_actions.of(screen), item.get("folded") or [], before, records)
                each[name] = view
    ui_browser.run(capture)
    if draft:
        return each[screens[0]["name"]]
    if review:
        child = w.child(run)
        try:
            ui_visual.review(child, run, item, all_screens if review_all else screens, each, folder)
        finally:
            w.collect(child)
    top = each[all_screens[0]["name"]]
    anchor = item.get("sync_anchor") or (item.get("consistency") or {}).get("anchor")
    return {"consistency": ui_consistency.audit(all_screens, each, anchor, reference_view,
                                                folder=ui_improve.folder_of(w.repo.name, w.rid)),
            "mockups": item["mockups"], "views": each, "shots": top["shots"], "findings": top["findings"],
            "kept": top["kept"], "files": [], "structural": []}


def write_mockups(run: dict, html: dict[str, str], folder: Path) -> dict[str, str]:
    from . import ui_candidates as c

    (folder / "screens").mkdir(parents=True, exist_ok=True)
    paths = {}
    for idx, screen in enumerate(c.screens_of(run), 1):
        path = folder / "screens" / f"{idx}.html"
        path.write_bytes(html[screen["name"]].encode("utf-8"))
        paths[screen["name"]] = str(path)
    return paths


def blocking(finding):
    return finding["tier"] == "floor" or finding.get("rule") == "stretched-commands"


def remaining_problems(done):
    problems = [f"{name} · {f.get('rule', 'floor')} · {f['what']}" for name, view in done["views"].items()
                for f in view["findings"] if blocking(f)]
    problems.extend(f"{i['screen']} · {i['kind']} · {i['detail']}" for i in done["consistency"]["issues"]
                    if i["severity"] == "critical")
    return problems


def captured_round(w, run: dict, item: dict, folder: Path, targets: list[dict] | None = None,
                   reference_view: dict | None = None) -> tuple[dict, dict]:
    done = shoot_mockups(w, run, item, folder, targets, reference_view, audit=True)
    done["problems"] = remaining_problems(done)
    if targets and item.get("request"):
        _, differences = ui_refine.matching_layout(item["request"], done["views"], {s["name"] for s in targets})
        done["problems"].extend(differences)
    # Untouched screens retain their screenshots and boxes; HTML is snapshotted for every round.
    for name, view in done["views"].items():
        done["views"][name] = {**view, "mockup": item["mockups"][name]}
    one = {k: item.get(k) for k in ("summary", "label", "answers", "folded", "request", "composition")}
    one.update(n=len(item.get("rounds", [])), **done)
    return done, one


def save_round(w, run: dict, item: dict, html: dict[str, str], targets: list[dict] | None = None) -> tuple[dict, dict]:
    from . import ui_candidates as c

    folder = ui_improve.folder_of(w.repo.name, w.rid) / "candidates" / str(item["id"]) / str(len(item.get("rounds", [])))
    item = {**item, "mockups": write_mockups(run, html, folder)}
    if run["phase"] == "build" and run["state"] != "done":
        run, item = c.put(w, run, item, state="built", mockup_screens=[s["name"] for s in targets] if targets is not None else None)
    done, one = captured_round(w, run, item, folder, targets)
    return c.put(w, run, item, state="done", rounds=[*item.get("rounds", []), one], mockup_screens=None, **done)


def built(w, run: dict) -> dict:
    from . import ui_candidates as c, ui_compose, ui_variants

    pending = [i for i in run["candidates"]["items"] if i["state"] not in ("done", "dropped")]
    if not pending:
        return w.note(phase="done", state="done")

    def resume_capture(child, latest, item):
        names = item.get("mockup_screens") or item["mockups"]
        targets = [s for s in c.screens_of(latest) if s["name"] in names]
        save_round(child, latest, item, read_mockups(item), targets)
        if (item.get("request") or {}).get("element"):
            ui_variants.clear_mockup_variants(w.repo, w.rid, item["id"])

    def build(item):
        if item["state"] == "sync_system":
            return ui_compose.build_sync_system(w, run, item)
        if item.get("preset") == "compose" and not item.get("mockups"):
            return ui_compose.build_compose(w, run, item)
        child = w.child(run)
        path = ui_improve.folder_of(w.repo.name, w.rid) / "candidates" / str(item["id"])
        try:
            latest = ui_improve.load(w.repo.name, w.rid)
            if item["state"] == "built" and item.get("mockups"):
                resume_capture(child, latest, item)
                return
            path.mkdir(parents=True, exist_ok=True)
            if item["state"] == "variants":
                ui_variants.varied(child, latest, item, path)
                return
            screens = c.screens_of(latest)
            targets = selected(screens, item)
            baseline = _baseline(child)
            kept = {s["name"]: baseline.get(s["name"], {}).get(str(ui_improve.KEPT_AT), {}) for s in targets}
            request = item.get("request") or {}
            if request.get("pins") and not request.get("drawn"):
                folder = ui_improve.folder_of(w.repo.name, w.rid) / "candidates" / str(item["id"]) / str(len(item.get("rounds", [])))
                folder.mkdir(parents=True, exist_ok=True)
                latest, item = c.put(child, latest, item, request={**request, "drawn": c.drawn(child, screens, item, folder)})
                request = item["request"]
            images, manifest = ui_refine.revision_images(request)
            task = manifest + c.revise_text(latest, targets, item, kept)
            value = generated(child, latest, item, targets, task, path, images)
            changed_html = value.pop("html")
            changed_targets = [s for s in targets if s["name"] in changed_html]
            html = {**read_mockups(item), **changed_html}
            if len(changed_targets) < len(screens):
                ids = {a["id"] for screen in changed_targets for a in ui_actions.of(screen)}
                value["folded"] = [f for f in item.get("folded") or [] if f["action"] not in ids] + [
                    f for f in value.get("folded", []) if f["action"] in ids]
                value["answers"] = sorted(set(item.get("answers") or []) | set(value["answers"]))
            save_round(child, latest, {**item, **value}, html, changed_targets)
        finally:
            w.collect(child)
            w.note()

    queued = [i for i in pending if i["state"] == "queued" and not mockup_paths(i) and i.get("preset") != "compose"]
    if queued:
        from . import ui_mockup_studio
        ui_mockup_studio.build_queued(w, run, queued)
    for item in pending:
        if item not in queued:
            build(item)
    return ui_improve.load(w.repo.name, w.rid)


@ui_improve.router.get("/api/ui/fonts/{slug}")
def font(slug: str) -> Response:
    if not (entry := ui_fonts.font_response(slug)):
        raise HTTPException(404, "폰트가 없다")
    data, mime = entry
    return Response(data, media_type=mime, headers={"Cache-Control": "public, max-age=3600",
                                                   "Access-Control-Allow-Origin": "*"})


@ui_improve.router.get("/api/ui/pick.js")
def picker() -> Response:
    return Response(ui_refine.PICK.read_bytes(), media_type="text/javascript", headers={"Cache-Control": "no-store"})


@ui_improve.router.get("/api/ui/runs/{rid}/candidates/{cid}/mockup")
def mockup(rid: str, cid: int, repo: str | None = None, screen: str = "", round: int | None = None,
           variant: int | None = None, pick: bool = False) -> HTMLResponse:
    from . import channels, ui_candidates as c

    base = (work.known(repo) if Path(repo).is_absolute() else channels.repo_for(repo)) if repo else current_repo()
    if base is None:
        raise HTTPException(404, "알 수 없는 저장소다")
    run = ui_improve.mine(base, rid)
    item = next((i for i in (run.get("candidates") or {}).get("items", []) if i["id"] == cid), None)
    if item is None:
        raise HTTPException(404, "그런 후보가 없다")
    name = screen or c.screens_of(run)[0]["name"]
    chosen = item
    if variant is not None:
        chosen = next((v for v in (item.get("variants") or {}).get("items", []) if v["k"] == variant), {})
    elif round is not None:
        chosen = next((r for r in item.get("rounds", []) if r["n"] == round), {})
    raw = ((chosen.get("mockups") or {}).get(name) or (chosen.get("views") or {}).get(name, {}).get("mockup")
           or (chosen.get("mockup") if variant is not None and name == (item.get("variants") or {}).get("screen") else None))
    if not raw:
        raise HTTPException(404, "목업이 없다")
    path = Path(raw).resolve()
    if not path.is_relative_to(ui_improve.folder_of(base.name, rid).resolve()) or path.suffix != ".html" or not path.is_file():
        raise HTTPException(404, "이 실행의 목업이 아니다")
    html = path.read_text(encoding="utf-8")
    css = ui_fonts.offline_css("/api/ui/fonts")
    script = '<style id="ui-offline-fonts">' + css + '</style>' if css else ""
    if pick:
        script += '<script src="/api/ui/pick.js"></script>'
    if script:
        html = re.sub(r"</head\s*>", lambda m: script + m[0], html, count=1, flags=re.I) if re.search(
            r"</head\s*>", html, re.I) else script + html
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "Content-Security-Policy":
                        "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' 'self'; "
                        "style-src 'unsafe-inline'; img-src data:; font-src 'self' data:; connect-src 'none'; form-action 'none'"})
