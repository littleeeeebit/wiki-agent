"""Choose representative screens and validate an expansion against the current rendered round."""

from collections import Counter
from pathlib import Path

from fastapi import HTTPException

from . import ui_consistency
from .ui_evidence import actions_of


def select_keystone(screens):
    pool = [s for s in screens if ui_consistency.shared_shell(s)] or screens
    bases = [s for s in pool if not s.get("state_of")] or pool
    states = Counter(s["state_of"] for s in pool if s.get("state_of"))
    return max(bases, key=lambda s: (bool(s.get("primary")), states[s.get("name")], s.get("surface") != "passive",
                                     len(actions_of(s)) if s.get("kept") else 0, s.get("path") == "/",
                                     len(s.get("findings") or []) + len(actions_of(s))))


def representatives(screens):
    """Start with the entry experience and a distinct core workflow, never a list of every state."""
    names = {s["name"] for s in screens}
    bases = [s for s in screens if s.get("state_of") not in names and s.get("surface") != "passive"]
    if not bases:
        return [select_keystone(screens)]
    entry = next((s for s in bases if s.get("primary")), None) or next(
        (s for s in bases if s.get("path") == "/"), bases[0])
    if len(bases) == 1:
        return [entry]
    others = [s for s in screens if s != entry and s.get("state_of") != entry["name"] and s.get("surface") != "passive"]
    core = select_keystone(others)
    return [entry, core if core in bases else next(s for s in bases if s != entry)]


def extension(screens, item, screen, *, repair=False):
    by_name = {s["name"]: s for s in screens}
    paths = dict(item["mockups"])
    if not paths.keys() <= by_name.keys() or any(not Path(p).is_file() for p in paths.values()):
        raise HTTPException(409, "현재 회차의 HTML을 찾을 수 없습니다.")
    missing = by_name.keys() - paths.keys()
    targets = set(paths)
    if repair:
        request = dict(text="문제 있는 화면만 보정", pins=[], scope="problems")
    elif not missing or (screen is not None and screen not in missing):
        raise HTTPException(400, "아직 만들지 않은 화면을 선택하세요.")
    elif screen is None:
        targets.update(missing)
        request = dict(text="나머지 화면 만들기", pins=[], expand=True)
    else:
        request = dict(text=f"{screen} 만들기", pins=[], expand=True)
        name = screen
        while name in by_name and name not in targets:
            targets.add(name)
            name = by_name[name].get("state_of")
    # A revision may have changed the anchor. Always expand from the visible round, never the first draft.
    studio = item.get("studio") or {}
    anchor = studio.get("keystone")
    if anchor not in paths or not item.get("views", {}).get(anchor, {}).get("shots"):
        raise HTTPException(409, "대표 화면을 확인할 수 없습니다.")
    html = Path(paths[anchor]).read_text(encoding="utf-8")
    meta = dict(label=item.get("label", ""), summary=item.get("summary", ""), folded=item.get("folded") or [],
                answers=item.get("answers") or [])
    new = dict(stage="fanout", keystone=anchor, direction=studio.get("direction") or meta["summary"], polished=True,
               keystone_html=paths[anchor], keystone_shots=item["views"][anchor]["shots"], keystone_meta=meta,
               contract=ui_consistency.extract_system_contract(html), completed_screens=paths,
               screen_meta=dict.fromkeys(paths, meta), screens_done=len(paths), screens_total=len(targets),
               batch=[s for s in by_name if s in targets])
    return dict(studio=new, state="queued", request=request)
