"""Top-level bridge connecting oneshot Feature Boards to the `[화면 개선]` (`ui_improve`) pipeline.

Imports both `oneshot_*` and `ui_*` at the top level and registers hooks on `oneshot_front` / `oneshot_spec`
so neither side creates an import cycle.
"""

from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import improvement
from common import errorlog, is_junction

from . import (
    channels,
    oneshot,
    oneshot_build,
    oneshot_critique,
    oneshot_device,
    oneshot_front,
    oneshot_front_build,
    oneshot_review,
    oneshot_screens as screens,
    oneshot_slice,
    oneshot_spec,
    oneshot_ui_text,
    refactor_api,
    ui_adopt,
    specs,
    ui_candidates,
    ui_improve,
    ui_sessions,
    ui_visual,
)
from .oneshot_profile import kinds_of, shape

router = APIRouter()


class DesignRun(BaseModel):
    rid: str


class AdoptUi(DesignRun):
    cid: int


def repo_path_of(repo: str, spec: dict | None = None) -> Path:
    if path := channels.repo_for(repo):
        return path
    if spec and spec.get("worktree"):
        return Path(spec["worktree"])
    raise ValueError(f"저장소 `{repo}` 를 찾을 수 없다")


def role_for(o: dict) -> dict:
    """Pick the ui_improve model role from the oneshot run's configured models."""

    models = o.get("models") or {}
    for key in ("spec", "build", "critic"):
        entry = models.get(key)
        if isinstance(entry, dict) and str(entry.get("model") or "").strip():
            raw = refactor_api.Role(model=str(entry["model"]).strip(), effort=str(entry.get("effort") or "").strip())
            try:
                return refactor_api.runnable("화면 설계", raw).model_dump()
            except Exception:
                return {"model": raw.model, "effort": raw.effort}
    return {"model": "claude:default", "effort": ""}


def payload(spec: dict, frequency: dict[str, str], first_screen: str | dict[str, str]) -> dict:
    o = spec["oneshot"]
    target, kinds = shape(o), kinds_of(o)
    inventory = list(o.get("inventory") or [])
    profile = o.get("profile") or {}
    api_ops = inventory if target == "webapp" else []
    if target == "kinds" and "webapp" in kinds:
        api_ops = [f"{p['method'].upper()} {p['path']}" for p in (o.get("design") or {}).get("api") or []]
    return {
        "repo": spec["repo"],
        "branch": (o.get("screen") or {}).get("branch") or spec.get("branch") or oneshot.BRANCH,
        "worktree": spec.get("worktree") or "",
        "sentence": o.get("sentence") or "",
        "intent": o.get("intent") or {},
        "shape": target,
        "kinds": kinds,
        **({"android_permissions": oneshot_device.grants(spec)} if "android" in kinds else {}),
        "stack": list(o.get("stack") or []),
        "profile": profile,
        **{k: profile[k] for k in ("device", "window") if k in profile},
        "first_screen": first_screen,
        "features": o.get("features") or [],
        "frequency": dict(frequency),
        "api_ops": api_ops,
        "core_parts": inventory if target != "webapp" else [],
        "requirements": [{"id": r["id"], "text": r["text"]} for r in spec.get("requirements") or []
                         if isinstance(r, dict) and r.get("id") and r.get("text")],
        "glossary": list(o.get("glossary") or []),
    }


def cancel_run(repo_name: str, rid: str | None) -> None:
    if not rid:
        return
    try:
        repo = repo_path_of(repo_name, oneshot_spec.spec_of(repo_name))
    except ValueError:
        return
    with ui_improve._lock:
        w = ui_improve._workers.get((repo.name, rid))
    if w:
        w.cancel()
    run = ui_improve.load(repo.name, rid)
    if run and run.get("state") in ("running", "waiting"):
        ui_improve.update(repo.name, rid, state="stopped",
                          stopped={"reason": "cancelled", "ts": time.time(), "detail": "기능 보드를 다시 열었다"})
    ui_improve.removed(repo, rid)


def prepare_run(repo_name: str, spec: dict, frequency: dict[str, str],
                first_screen: str | dict[str, str], *, direct=False) -> tuple[Path, dict]:
    """Create a greenfield `ui_improve` run record starting straight at `identity` (`depth: fresh`)."""

    repo = repo_path_of(repo_name, spec)
    o = spec["oneshot"]
    if old := o.get("ui_run"):
        cancel_run(repo_name, old)
    tree = Path(spec["worktree"])
    base = oneshot_build.head(tree)
    rid = uuid.uuid4().hex[:16]
    now = time.time()
    meta = payload(spec, frequency, first_screen)
    run = {
        "id": rid,
        "repo": repo.name,
        "created": now,
        "updated": now,
        "base": base,
        "branch": meta["branch"],
        "oneshot": meta,
        "state": "stopped",
        "phase": "identity",
        "at": {"identity": now},
        "role": role_for(o),
        "screens": [],
        "candidates": {"screens": [], "depth": "fresh", "identity": "", "items": [], "oneshot": True,
                       **({"direct": True} if direct else {})},
        "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
    }
    folder = ui_improve.folder_of(repo.name, rid)
    folder.mkdir(parents=True, exist_ok=True)
    improvement.atomic(folder / "kept.json", {})
    improvement.atomic(ui_improve.file_of(repo.name, rid), run)
    return repo, run


def live_run(repo_name: str, spec: dict) -> dict | None:
    rid = (spec.get("oneshot") or {}).get("ui_run")
    if not rid:
        return None
    try:
        repo = repo_path_of(repo_name, spec)
    except ValueError:
        return None
    run = ui_improve.load(repo.name, rid)
    return ui_improve.live(repo, run) if run and run.get("oneshot") else None


def start_webapp_board(repo: str, spec: dict, frequency: dict[str, str], first_screen: str | dict[str, str], *, direct=False):
    """Hook for `oneshot_front.submit_board`: save `r2` with a greenfield `ui_run`, return its launcher."""

    repo_path, ui_run = prepare_run(repo, spec, frequency, first_screen, direct=direct)
    oneshot_spec.saved(repo, oneshot={
        "stage": "r2", "working": None, "stopped": None, "frequency": frequency, "first_screen": first_screen,
        "front": None, "r2": None, "ui_run": ui_run["id"],
    })
    return lambda: ui_improve.launch(repo_path, ui_run)


def _front_screens(picked: list[dict], purposes: dict[str, str], meta=None) -> list[dict]:
    multi = (meta or {}).get("shape") == "kinds"
    out = []
    for idx, s in enumerate(picked, 1):
        actions = (s.get("composition") or {}).get("actions") or []
        fids = list(s.get("features") or [a["feature_id"] for a in actions if a.get("feature_id")])
        primary = bool(s.get("primary") or s.get("path") == "/")
        out.append({
            "id": f"S{idx}",
            "name": s["name"],
            **({"kind": s["kind"]} if multi else {}),
            **({"surface": s["native_surface"]} if "native_surface" in s else {"route": s["path"]}),
            "purpose": purposes.get(s["name"]) or (s.get("composition") or {}).get("label") or s["name"],
            "features": fids,
            "primary": primary,
            "reached": "start" if primary else "one-click",
        })
    return out


def _front_record(run: dict, item: dict, front_screens: list[dict], artifacts: list[str]) -> dict:
    concept = item.get("concept") or {"name": ui_candidates.took(item)}
    meta = run["oneshot"]
    target = meta.get("shape", "webapp")
    return {
        "screens": front_screens,
        "mocks": {},
        "states": {
            s["id"]: {
                "empty": "데이터가 없을 때의 빈 상태 안내와 첫 행동 버튼",
                "loading": "API 응답을 기다리는 동안의 로딩 표시" if s.get("route") else "처리 중인 단계와 진행 표시",
                "error": "API 오류(500 등) 시 오류 메시지와 다시 시도 안내" if s.get("route") else "작업 실패 이유와 다시 시도 안내",
                "full": "실제 데이터가 채워진 정상 화면",
            }
            for s in front_screens
        },
        "tokens": {
            "palettes": [{"id": "C1", "name": concept.get("name") or "채택 시안", "colors": {}}],
            "type": [],
            "spacing": [],
        },
        "ui_improve": {
            "adopted_at": time.time(),
            "shape": target,
            "kinds": meta.get("kinds", [target]),
            "run_id": run["id"],
            "repo": run["repo"],
            "candidate_id": item["id"],
            "concept": concept,
            "summary": item.get("summary", ""),
            "artifacts": artifacts,
            "design_system": "docs/design/design-system.json",
            "marks": (run.get("candidates") or {}).get("marks") or {},
        },
        "shots": 1,
    }


def _design_copies(spec: dict, item: dict, front: dict, picked: list[dict],
                   view_map: dict, design_system: Path) -> dict[str, Path | str]:
    design = "frontend" if shape(spec["oneshot"]) == "webapp" else "screens"
    copies: dict[str, Path | str] = {
        f"docs/design/{design}.md": oneshot_ui_text.frontend_markdown(spec, item, front, screens.CLASS_NAMES),
        "docs/design/design-system.json": design_system,
    }
    for s, orig in zip(front["screens"], picked):
        view = view_map[orig["name"]]
        html_path = Path((item.get("mockups") or {}).get(orig["name"]) or view["mockup"])
        copies[f"docs/design/mock/{s['id']}.html"] = html_path
        for w in oneshot_ui_text.shot_widths(orig.get("oneshot_kind", "webapp")):
            copies[f"docs/design/shots/{s['id']}-{w}.png"] = Path(view["shots"][str(w)])
    return copies


def _write_copies(tree: Path, store, copies: dict[str, Path | str]) -> bool:
    root = tree.resolve()
    for name in copies:
        parts = Path(name).parts
        steps = [tree.joinpath(*parts[:i]) for i in range(1, len(parts) + 1)]
        if any(p.is_symlink() or is_junction(p) for p in steps) or not (tree / name).resolve().is_relative_to(root):
            store.stop("folder", f"설계 문서 자리가 작업트리 밖을 가리킨다: {name}")
            return False
    for name, src in copies.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(src, str):
            (tree / name).write_text(src, encoding="utf-8", newline="\n")
        else:
            shutil.copyfile(src, tree / name)
    return True


def record_ui(repo: str, store, spec: dict, tree: Path, repo_path: Path, run: dict, item: dict) -> bool:
    """Commit the adopted `[화면 개선]` HTML mockups, screenshots and design-system.json, then move to `build-front`."""

    o = spec["oneshot"]
    picked = ui_candidates.screens_of(run)
    purposes = {p["screen"]: p["purpose"] for p in (run.get("candidates") or {}).get("purposes") or []}
    front_screens = _front_screens(picked, purposes, run.get("oneshot"))
    try:
        features, frequency = o.get("features") or [], o.get("frequency") or {}
        if shape(o) == "kinds":
            for kind in kinds_of(o):
                if any(f["id"] == "dev-debug" and kind in f.get("kinds", [kind]) for f in features):
                    screens.debug_screen([s for s in front_screens if s["kind"] == kind], frequency)
        else:
            screens.check_debug_screen(front_screens, features, frequency)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    view_map = ui_candidates.views(item, picked)
    artifacts = ui_adopt.adopted_mockups(repo_path, run, item)
    front = _front_record(run, item, front_screens, artifacts)
    copies = _design_copies(spec, item, front, picked, view_map, Path(artifacts[-1]))
    if not _write_copies(tree, store, copies):
        return False
    head = oneshot_spec.commit(repo, tree, list(copies),
                               f"Record the approved frontend design (ui-improve candidate {item['id']})")
    if not head:
        return False
    ui_improve.update(repo_path.name, run["id"], candidates={
        **run["candidates"], "adopted": {"id": item["id"], "task": oneshot.BRANCH},
    })
    try:
        ui_sessions.invalidate(repo_path.name, run["id"])
    except Exception as exc:
        errorlog.record("ui-adopt-invalidate", exc, repo=repo, run=run["id"])
    held = oneshot_spec.held({**o, "stage": "build-front", "desktop_build": None})
    implementation = "백엔드" if shape(o) == "webapp" else "핵심 기능"
    oneshot_spec.saved(repo, done=[f"{s['id']} {screens.place(s)}: 채택한 mock/{s['id']}.html의 화면과 조작을 "
                                   f"실제 데이터와 {implementation}로 구현하고 검증한다." for s in front["screens"]],
                       oneshot={"stage": "build-front", "front": front,
                                "r2": {"round": 1, "decisions": {}, "marks": {}, "palette": "C1"},
                                "front_head": head, "attempts": 0, "desktop_build": None,
                                **({"redesign_head": None} if o.get("redesign_head") else {}),
                                **({"working": None, "stopped": oneshot_spec.kind_stop("build-front")} if held
                                   else {"working": "build-front"})})
    return not held


def extra(spec: dict) -> dict:
    ui_run = live_run(spec["repo"], spec)
    return {"ui_run": ui_run} if ui_run else {}


def summarize(spec: dict, out: dict) -> dict:
    o = spec["oneshot"]
    if o.get("stage") == "r2" and o.get("ui_run") and not out.get("working") and not out.get("stopped"):
        ui_run = live_run(spec["repo"], spec)
        if ui_run and ui_run.get("state") == "running":
            return {**out, "working": "ui", "waits": False}
    return out


def adopted_shot(repo: str, run_id: str, name: str) -> Path | None:
    return oneshot_spec.within(ui_improve.RUNS, repo, run_id, "adopted", name)


oneshot_critique.ADOPTED_SHOT = adopted_shot
oneshot_front.WEBAPP_BOARD = start_webapp_board
oneshot_spec.VIEWS.append(extra)
oneshot_spec.SUMMARIES.append(summarize)


def _redesign_head(spec: dict, tree: Path | None) -> str | None:
    """Keep R2 on the screen lineage, including clean retry commits that have not yet passed the build."""

    o = spec["oneshot"]
    anchor = o.get("front_built_head") or o.get("front_head") or o.get("redesign_head")
    backend = oneshot_slice.screen_head(spec) or o.get("built_head")
    base = anchor or backend
    if base and tree:
        cur = oneshot_build.head(tree)
        if cur and cur != backend and not specs.sh(["git", "merge-base", "--is-ancestor", base, cur], tree).returncode:
            return cur
    return anchor


@router.post("/api/oneshot/spec/{repo}/ui/redesign")
def redesign(repo: str) -> dict:
    """Restart screen design on the existing feature board, keeping the merged backend and its contract."""

    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if o.get("working"):
            raise HTTPException(409, "진행 중인 작업이 끝난 뒤에 화면을 다시 설계할 수 있습니다.")
        if o.get("stage") not in ("r2", "build-front", "critique", "phone", "pc", "r3") or not o.get("features"):
            raise HTTPException(409, "현재 단계에서는 기능 보드로 돌아갈 수 없습니다.")
        tree = oneshot_spec.own_tree(spec) if spec.get("worktree") else None
        if tree and specs.dirty(tree):
            raise HTTPException(409, "작업트리에 커밋되지 않은 변경이 남아 있어 화면을 다시 설계할 수 없습니다. 변경을 정리한 뒤 다시 시도하세요.")
        prior = _redesign_head(spec, tree)
        backend_gate = oneshot_front_build.redesign_backend_gate(tree, o)
        cancel_run(repo, o.get("ui_run"))
        saved = oneshot_spec.saved(repo, oneshot={
            **({"redesign_head": prior} if prior else {}),
            "stage": "board", "working": None, "stopped": None, "front": None, "r2": None, "ui_run": None,
            "front_head": None, "front_built_head": None, "front_backend_gate_head": None, "front_build": None,
            "redesign_backend_gate": backend_gate,
            "looks": [], "critiques": [], "critique_base": 0, "critique_bases": {}, "r3": None, "fix": None,
            "attempts": 0, "device": None, "apks": None, "phone": None, "phones": [],
            "desktop_build": None, "pc": None, "pcs": [],
        })
        return oneshot_spec.view(saved)


@router.post("/api/oneshot/spec/{repo}/ui/reopen-board")
def reopen_board_ui(repo: str, body: DesignRun) -> dict:
    """Allow a board correction only before the owner starts making candidates."""

    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.idle(o, "r2")
        if not body.rid or o.get("ui_run") != body.rid:
            raise HTTPException(409, "현재 원샷의 화면 설계가 바뀌었습니다. 다시 확인하세요.")
        path = repo_path_of(repo, spec)
        with ui_improve._files:  # Serialise with candidates.confirmed, including requests from another window.
            run = ui_improve.load(path.name, body.rid)
            if (not run or not run.get("oneshot") or run["phase"] != "presets" or run["state"] != "waiting"
                    or (run.get("candidates") or {}).get("items")):
                raise HTTPException(409, "시안 제작을 시작한 뒤에는 기능 보드로 돌아갈 수 없습니다.")
            ui_improve.update(path.name, body.rid, state="stopped", phase="done",
                              stopped={"reason": "cancelled", "ts": time.time(), "detail": "기능 보드를 다시 열었다"})
        ui_improve.removed(path, body.rid)
        return oneshot_spec.view(oneshot_spec.saved(
            repo, oneshot={"stage": "board", "front": None, "r2": None, "ui_run": None}))


@router.post("/api/oneshot/spec/{repo}/ui/adopt")
def adopt_ui(repo: str, body: AdoptUi) -> dict:
    """Adopt a finished HTML mockup candidate from `[화면 개선]` and start the oneshot frontend build."""

    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.idle(o, "r2")
        rid = o.get("ui_run")
        if not rid or rid != body.rid:
            raise HTTPException(409, "현재 원샷의 화면 설계가 바뀌었습니다. 다시 확인하세요.")
        repo_path = repo_path_of(repo, spec)
        run = ui_improve.load(repo_path.name, rid)
        if not run or not run.get("oneshot") or run.get("state") != "done":
            raise HTTPException(409, "후보 제작이 끝난 뒤에 채택할 수 있다")
        item = next((i for i in (run.get("candidates") or {}).get("items", []) if i["id"] == body.cid), None)
        if item is None or item.get("state") != "done":
            raise HTTPException(409, "다 만들어진 후보만 채택할 수 있다")
        if item.get("variants"):
            raise HTTPException(409, "변형 하나를 채택하거나 그만둔 뒤에 적용한다")
        ui_visual.require_review(item, ui_candidates.screens_of(run))
        redesigning = bool(o.get("redesign_head"))
        oneshot_review.approval(
            repo, "R2 승인", lambda store, sp, tree: record_ui(repo, store, sp, tree, repo_path, run, item),
            passed="redesign_head" if redesigning else "screen_head",
            again=oneshot_review.screen_again if redesigning else oneshot_review.again_for(spec))
    after = oneshot_spec.spec_of(repo)["oneshot"]
    if after["stage"] == "build-front" and not after.get("stopped"):
        oneshot_front_build.begin(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))
