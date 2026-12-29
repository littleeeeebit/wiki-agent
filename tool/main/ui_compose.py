"""Compose selected screen layouts against a shared mockup system."""

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, StrictInt

from . import refactor, ui_actions, ui_candidates as c, ui_consistency, ui_improve, ui_mockups, ui_sessions
from .query import current_repo


class ComposeRequest(BaseModel):
    screens: dict[str, StrictInt]
    phones: dict[str, StrictInt] = {}
    system: StrictInt
    notes: dict[str, str] = {}


class SyncSystemRequest(BaseModel):
    anchor_screen: str


def _require(item, names):
    if not item or item["state"] != "done" or not names.issubset(ui_mockups.mockup_paths(item)):
        raise HTTPException(409, "목업 기반 후보에서만 화면별 조합과 일관성 정합을 지원한다")


def _carry_moves(item, screens, items):
    choices = item["composition"]["screens"]
    phones = item["composition"]["phones"]
    # Only carry a move when both ends agree across the chosen desktop and phone sources.
    for screen in screens:
        origin = screen["name"]
        for action in ui_actions.of(screen):
            key = str(action["id"])
            dest = items[choices[origin]].get("action_destinations", {}).get(key)
            if dest in choices and all(items[cid].get("action_destinations", {}).get(key) == dest
                                     for cid in (choices[dest], phones.get(origin), phones.get(dest)) if cid):
                item.setdefault("action_destinations", {})[key] = dest


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/compose")
def compose(rid: str, body: ComposeRequest) -> dict:
    repo = current_repo()
    with ui_improve._files:
        run = c.ready(repo, rid)
        names = set(ui_improve.picked(run))
        if not names or names != body.screens.keys() or not names.issuperset(body.notes):
            raise HTTPException(400, "선택한 모든 화면에 후보를 지정해 주세요")
        candidates = run["candidates"]
        items = {i["id"]: i for i in candidates["items"]}
        screens = c.screens_of(run)
        responsive = {s["name"] for s in screens if not s.get("size")}
        if not responsive.issuperset(body.phones):
            raise HTTPException(400, "휴대폰 조합은 선택한 가변 크기 화면에만 지정할 수 있습니다")
        phones = {n: cid for n, cid in body.phones.items() if cid != body.screens[n]}
        ids = {body.system, *body.screens.values(), *phones.values()}
        for cid in ids:
            _require(items.get(cid), names)
        notes = {n: v.strip() for n, v in body.notes.items() if v.strip()}
        if any(len(v) > 600 for v in notes.values()):
            raise HTTPException(400, "화면별 메모는 600자 이내로 적어 주세요")
        if len(ids) == 1 and not notes:
            raise HTTPException(400, "단일 후보는 조합 대신 바로 선택해 다듬는다")
        brief = f"System from candidate {body.system}. Layouts: " + ", ".join(
            f"{name} (PC {cid}, phone {phones[name]})" if name in phones else f"{name} ({cid})"
            for name, cid in body.screens.items())
        item = dict(id=len(items) + 1, preset="compose", state="queued", repairs=0, auto_focus=True, visual_review=True,
                    composition=dict(screens=body.screens, phones=phones, system=body.system, notes=notes), brief=brief, aim=brief)
        _carry_moves(item, screens, items)
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,
                                candidates={**candidates, "focus": None, "items": [*items.values(), item]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/sync-system")
def sync_system(rid: str, cid: int, body: SyncSystemRequest) -> dict:
    repo = current_repo()
    with ui_improve._files:
        run, item = c.finished(repo, rid, cid)
        names = set(ui_improve.picked(run))
        anchor = body.anchor_screen
        _require(item, names)
        if item.get("variants"):
            raise HTTPException(409, "변형을 먼저 확정하거나 취소해 주세요")
        if len(names) < 2 or anchor not in names:
            raise HTTPException(400, "두 화면 이상에서 기준 화면을 선택해 주세요")
        regular = [s["name"] for s in c.screens_of(run) if ui_consistency.shared_shell(s)]
        if regular and anchor not in regular:
            raise HTTPException(400, "공통 탐색 메뉴를 쓰는 앱 화면을 기준으로 선택해 주세요")
        item.update(state="sync_system", sync_anchor=anchor, problems=[],
                    request=dict(text=f"{anchor} 화면의 스타일·셸을 나머지 화면에 맞춘다", pins=[], sync_anchor=anchor))
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None, candidates=run["candidates"])
    ui_sessions.invalidate(repo.name, rid, cid)
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


def build_compose(w, run: dict, item: dict):
    comp = item["composition"]
    items = {i["id"]: i for i in run["candidates"]["items"]}
    system = items[comp["system"]]
    sources = {name: items[cid] for name, cid in comp["screens"].items()}
    regular = [s["name"] for s in c.screens_of(run) if ui_consistency.shared_shell(s)]
    anchor = next((n for n in regular if sources[n] is system), (regular or ui_improve.picked(run))[0])
    targets = [n for n, source in sources.items()
               if source is not system or n in comp["notes"] or n in comp.get("phones", {})]
    _build(w, run, item, system, anchor, sources, targets, comp["notes"])


def build_sync_system(w, run: dict, item: dict):
    sources = dict.fromkeys(ui_improve.picked(run), item)
    anchor = item["sync_anchor"]
    _build(w, run, item, item, anchor, sources, [n for n in sources if n != anchor], {})


def _build(w, run, item, system, anchor, sources, targets, notes):
    try:
        _render(w, run, item.copy(), system, anchor, sources, targets, notes)
    except Exception as exc:
        if w.halt.is_set() or (isinstance(exc, refactor.Stop) and exc.reason == "cancelled"):
            raise refactor.Stop("cancelled") from exc
        raise refactor.Stop("compose", getattr(exc, "detail", None) or str(exc)) from exc


def _navigation(screen, modes):
    if screen.get("size"):
        return "Fixed window: never add an app shell. Align only tokens, colors, typography and surfaces.\n"
    if not ui_consistency.shared_shell(screen):
        return "Apply the visual language to this independent surface without the shared shell.\n"
    if not modes:
        return "Use the shared shell and navigation, preserving this page's active state.\n"
    menus = {width: sorted(labels) for width, labels in modes.items()}
    return ("Use the shared shell layout and styling. This mode has separate navigation. "
            "Keep its own destinations and active state. Do not import the anchor's destinations. "
            f"Original menus by width: {json.dumps(menus, ensure_ascii=False)}\n")


def _repairs(done, targets, syncing):
    issues = list(done["consistency"]["issues"])
    for name in targets:
        issues.extend(dict(f, screen=name, severity="critical") for f in done["views"][name]["findings"]
                      if f.get("rule") in ("duplicate-action", "passive-controls", "unexpected-navigation",
                                           "missing-keep-actions", "horizontal-overflow", "visual-review",
                                           "stretched-commands"))
    targets = sorted({i["screen"] for i in issues
                      if (i["severity"] == "critical" or i["kind"] == "nav_items")
                      and (syncing or i.get("kind") not in ("state_layout", "state_type"))})
    return issues, targets


def _render(w, run, item, system, anchor, sources, targets, notes):
    ordered = c.screens_of(run, item)
    screens = {s["name"]: s for s in ordered}
    candidates = run["candidates"]
    root = ui_improve.folder_of(w.repo.name, w.rid)
    modes = ui_consistency.navigation_modes(ordered, anchor, root)
    folder = root / "candidates" / str(item["id"]) / str(len(item.get("rounds", [])))
    folder.mkdir(parents=True, exist_ok=True)
    baseline = json.loads((root / "kept.json").read_text(encoding="utf-8")) if "marks" not in candidates else {}
    anchor_path = Path(ui_mockups.mockup_paths(system)[anchor])
    contract = ui_consistency.extract_system_contract(anchor_path.read_text(encoding="utf-8"))
    reference = None
    if anchor in targets:
        reference = c.views(system, ordered)[anchor]
        widths = ui_improve.SEEN[:1] if screens[anchor].get("size") else ui_improve.SEEN
        if not all((reference.get("fingerprint") or {}).get(str(width)) for width in widths):
            reference = ui_mockups.measure_reference(w, run, screens[anchor], anchor_path, widths)
    html = {n: Path(ui_mockups.mockup_paths(i)[n]).read_bytes().decode("utf-8") for n, i in sources.items()}
    meta = sources.copy()
    item["sync_anchor"] = anchor

    def turn(name, issues):
        screen = screens[name]
        source = item if issues else sources[name]
        refs = [(system, anchor), (source, name)]
        layout = ""
        if item["state"] != "sync_system" and (cid := item.get("composition", {}).get("phones", {}).get(name)):
            phone = next(i for i in candidates["items"] if i["id"] == cid)
            refs.extend([(sources[name], name), (phone, name)])
            layout = (f"Combine the PC layout of candidate {sources[name]['id']} at 1920×1080 and the phone "
                      f"layout of candidate {cid} at 375×812 in one responsive page. Preserve both through repairs. "
                      "Use the shared system for styling, not to replace either selected layout. "
                      "Only patch the Source HTML below. Phone layout reference HTML:\n"
                      + Path(ui_mockups.mockup_paths(phone)[name]).read_text(encoding="utf-8") + "\n")
        kept = {name: baseline.get(name, {}).get(str(ui_improve.KEPT_AT), {})} if baseline else {}
        phase = "compose:consistency-repair" if issues else "compose"
        shared = contract if ui_consistency.shared_shell(screen) else {"tokens": contract["tokens"]}
        goal = "preserve the selected layout and content"
        if item["state"] == "sync_system":
            goal = "align typography, icons, spacing and shared controls. Preserve the content"
            base = screen.get("state_of")
            if screens[anchor].get("state_of") == name:
                base = anchor
            if base in html:
                layout = (f"Match unchanged regions to {base} exactly, including search and toolbar positions. "
                          f"Preserve this state's own changes. Base HTML:\n{html[base]}\n")
        task = (f"{phase}: {goal} of {name}. Match the shared design system "
                f"from {anchor} at PC and phone widths. Identity: {candidates['identity']}. Depth: {candidates['depth']}.\n"
                + _navigation(screen, modes.get(name))
                + c.held_each(kept, run, [screen]) + "\n" + c.numbered(list(screens.values()))
                + "\nSystem contract: " + json.dumps(shared, ensure_ascii=False)
                + "\nIssues to fix: " + json.dumps(issues, ensure_ascii=False)
                + f"\nPrioritize the person's note: {notes.get(name, '')}\n{layout}Source HTML:\n{html[name]}\n"
                + f"Return ui-mockup:{name} or ui-patch:{name}. " + ui_mockups.PATCH + c.BLOCK)
        shots = (c.views(i, ordered)[n]["shots"] for i, n in refs)
        images = tuple(dict.fromkeys(Path(pair[str(width)]) for pair in shots for width in ui_improve.SEEN))[:ui_improve.MAX_IMAGES]
        path = folder / f"turn-{list(screens).index(name) + 1}"
        path.mkdir(exist_ok=True)
        child = w.child(run)
        try:
            return ui_mockups.generated(child, run, {"id": item["id"], "mockups": {name: ui_mockups.mockup_paths(source)[name]}},
                                        [screen], task, path, images, phase=phase)
        finally:
            w.collect(child)

    def render_group(names):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(turn, n, [i for i in issues if i["screen"] == n]): n for n in names}
            try:
                for future in as_completed(futures):
                    name = futures[future]
                    meta[name] = future.result()
                    html[name] = meta[name]["html"][name]
            except Exception:
                for pending in futures:
                    pending.cancel()
                raise

    issues = []
    for attempt in range(2):
        render_group([n for n in targets if not screens[n].get("state_of")])
        render_group([n for n in targets if screens[n].get("state_of")])
        item.update(mockups=ui_mockups.write_mockups(run, html, folder),
                    answers=sorted({a for m in meta.values() for a in m.get("answers", [])}),
                    folded=[f for n, m in meta.items() for f in m.get("folded") or []
                            if f["action"] in {a["id"] for a in ui_actions.of(screens[n])}],
                    label=f"{anchor} 스타일·셸 동기화" if item["state"] == "sync_system" else item["aim"],
                    summary=" ".join(dict.fromkeys(m["summary"] for m in meta.values() if m.get("summary")))[:1200])
        done, one = ui_mockups.captured_round(w, run, item, folder, reference_view=reference)
        item.update(done)
        if attempt:
            item["consistency"]["repaired"] = True
        issues, targets = _repairs(done, targets, item["state"] == "sync_system")
        if not targets:
            break
    item.pop("sync_anchor")
    focus = item.pop("auto_focus", False)
    item.update(state="done", rounds=[*item.get("rounds", []), one])
    with ui_improve._files:
        latest = ui_improve.load(w.repo.name, w.rid)["candidates"]
        if focus:
            latest["focus"] = item["id"]
        latest["items"] = [item if i["id"] == item["id"] else i for i in latest["items"]]
        w.note(candidates=latest)
