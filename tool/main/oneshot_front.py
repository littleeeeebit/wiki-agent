"""oneshot S5–R2: the feature split read from the approved API, the owner's board, the frontend design
shot as screenshots, and the R2 sheet's decisions.

`docs/plans/oneshot/4-frontend.md` ("S5", "S6", "R2") is the design; `oneshot_screens` holds its checks.
The stages run on the spec's store, after the backend review approved:
`split → board → frontend → r2 → build-front`. `build-front` is where the frontend build begins.
Both model turns are read-only; the server writes and shoots the mock pages in the run's folder.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import uuid
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from common import is_junction, shell

from . import omm_header, oneshot_dev_lock
from . import oneshot, oneshot_android, oneshot_brief as brief, oneshot_build, oneshot_front_build, \
    oneshot_screens as screens, oneshot_sheet as sheet, oneshot_spec, runtime, specs
from .oneshot_profile import DEVICES, kinds_of, shape
from .oneshot_ui_text import SCREEN_SCOPE

SHOT_SECONDS = 15_000   # Playwright's milliseconds per page
PREVIEW_SECONDS = 1800   # an Android preview's first run downloads its Gradle dependencies
SHOT_NAME = re.compile(r"S[1-9]\d*-(desktop|phone|window)\.png")
WINDOW_FILL = 0.9   # a PC preview's picture spans at least this much of each side of the card's window

router = APIRouter()
WEBAPP_BOARD = None   # set by `oneshot_ui` to hand webapp boards to the `[화면 개선]` pipeline


# -- S5 the feature split ---------------------------------------------------------------------

def served(spec: dict) -> list[str]:
    """Every operation of the API the owner approved at R1, which the contract tests exercise: the server's
    own copy of the design, never a file the build could have edited, and no framework of its own."""

    return screens.operations(json.loads(sheet.openapi(spec)))


def inventory(spec: dict) -> list[str]:
    return core_inventory(spec) + (["dev-debug"] if oneshot_dev_lock.has_dev_ui(spec) else [])


def core_inventory(spec: dict) -> list[str]:
    """What the features are read from: the served API, or an approved core — every module in the server's own
    copy of the design, a web app's endpoints when several kinds share it, and every requirement with a
    platform capability."""

    if shape(spec["oneshot"]) == "webapp":
        return served(spec)
    design = spec["oneshot"]["design"]
    return [m["id"] for m in design["modules"]] + [p["id"] for p in design.get("api", [])] + \
        [r["id"] for r in spec.get("requirements") or [] if r.get("capability")]


def part_kinds(spec: dict) -> dict[str, list[str]]:
    """Each core part with the kinds that use it, in the order the owner picked them: a module or endpoint
    by `sheet.reach`, a capability by its requirement's kinds."""

    o, reqs = spec["oneshot"], spec.get("requirements") or []
    kinds = kinds_of(o)
    reached = {k: sheet.reach(o["design"], reqs, k) for k in kinds}
    out = {i: [k for k in kinds if i in reached[k]] for i in inventory(spec)}
    if "dev-debug" in out:
        out["dev-debug"] = kinds
    return out | {r["id"]: [k for k in kinds if k in (r.get("kinds") or kinds)] for r in reqs if r.get("capability")}


def with_kinds(found: list[dict], parts: dict[str, list[str]]) -> list[dict]:
    """Each feature's `kinds`: those every one of its parts applies to. A feature whose parts share none is
    refused, so the split turn groups again."""

    out = []
    for f in found:
        kinds = [k for k in parts[f["parts"][0]] if all(k in parts[p] for p in f["parts"])]
        if not kinds:
            raise ValueError(f"기능 `{f['id']}` 의 부분이 함께 걸린 종류가 없다 — " + ", ".join(
                f"{p}({'·'.join(sheet.KIND_NAMES[k] for k in parts[p]) or '없음'})" for p in f["parts"]))
        out.append({**f, "kinds": kinds})
    return out


def listed(spec: dict, ops: list[str]) -> str:
    if shape(spec["oneshot"]) == "webapp":
        return "Every operation of the approved API, which the built backend serves:\n\n" + \
            "\n".join(f"- `{op}`" for op in ops) + "\n"
    design = spec["oneshot"]["design"]
    said = {m["id"]: f"{m['name']} — {m['contract']}" for m in design["modules"]}
    said |= {p["id"]: f"`{p['method']} {p['path']}` — {p['does']}" for p in design.get("api", [])}
    said |= {r["id"]: f"`{r['capability']['permission']}` — {r['text']}" for r in spec.get("requirements") or []
             if r.get("capability")}
    said["dev-debug"] = "Developer workbench under advanced settings, rarely"
    used = part_kinds(spec) if shape(spec["oneshot"]) == "kinds" else {}
    return "Every part of the approved core, its modules and its platform capabilities:\n\n" + \
        "\n".join(f"- `{i}` {said[i]}" + (f" (used by: {', '.join(used[i]) or 'none'})" if used else "")
                  for i in ops) + "\n"


def split(repo: str) -> None:
    """One read-only turn: each served operation named in the owner's words, grouped, and given a class.
    It holds the worktree from reading the app until the features are saved (`oneshot_review.holding`), on the
    screen lane's HEAD (`screen_head`) and never bounced back to the backend `build`."""

    if not oneshot_build.screen_sync(repo):
        return
    review().holding(repo, "기능 나누기", lambda store, spec, tree: split_turn(repo, store, spec),
                     passed="screen_head", again=review().again_for(oneshot_spec.spec_of(repo)))


def split_turn(repo: str, store, spec: dict):
    o = spec["oneshot"]
    try:
        ops = inventory(spec)
    except (RuntimeError, ValueError, OSError) as exc:
        store.stop("block", str(exc))
        return None
    kind = shape(o)
    text = (f"The owner's sentence:\n\n{o['sentence']}\n\nThe confirmed restatement:\n\n"
            f"{json.dumps(o['intent'], ensure_ascii=False)}\n\nThe requirements:\n\n"
            f"{json.dumps(spec.get('requirements') or [], ensure_ascii=False)}\n\nThe glossary:\n\n"
            f"{json.dumps(o.get('glossary') or [], ensure_ascii=False)}\n\n" + listed(spec, ops))
    key = "endpoints" if kind == "webapp" else "parts"
    parts = part_kinds(spec) if kind == "kinds" else None
    found = oneshot.turned(store, "split", oneshot.prompt("split", kind), text, "oneshot-features",
                           lambda value: (lambda f: with_kinds(f, parts) if parts else f)(screens.features(value, ops, key)),
                           Path(spec["worktree"]))
    if found is None:
        return None
    first = o.get("first_screen") or o["intent"]["first_screen"]
    if kind == "kinds" and isinstance(first, str):   # one line for each kind, each the restatement's to start
        first = {k: first for k in kinds_of(o)}
    # A kind held at the board (a PC app was, in 9e2c) keeps its features and stops there with `kind`, in the same
    # save, so no read between the two ever finds an idle board.
    held = oneshot_spec.held({**o, "stage": "board"})
    return lambda: oneshot_spec.saved(repo, oneshot={
        # a design and R2 decisions left from an earlier split were placed on features that are gone
        "stage": "board", "working": None, "inventory": ops, "features": found, "frequency": None,
        "front": None, "r2": None, "ui_run": None, "first_screen": first,
        **({"stopped": oneshot_spec.kind_stop("board")} if held else {})})


def review():
    from . import oneshot_review   # it imports this module

    return oneshot_review


# -- S6 the frontend design -------------------------------------------------------------------

views = screens.views


def shoot(mocks: dict[str, str], folder: Path, viewports: list[str], clear: bool = True) -> dict[str, list[str]]:
    """Each mock written into `folder` and shot at each viewport, offline: a request leaving the page is
    aborted and counted. `{screen: [console errors, page errors, outside requests]}`, empty when clean.
    `clear` empties the folder first; several kinds keep the Android pictures already in it."""

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright 가 없어 목업을 찍지 못했다 — `pip install playwright` 와 "
                           "`playwright install chromium` 이 필요하다") from exc
    if clear:
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    errors: dict[str, list[str]] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="chromium")
        try:
            for sid, html in mocks.items():
                page_file = folder / f"{sid}.html"
                page_file.write_text(html, encoding="utf-8", newline="\n")
                for view in viewports:
                    found = errors.setdefault(sid, [])
                    shot_one(browser, page_file, view, found)
        finally:
            browser.close()
    return {sid: found for sid, found in errors.items() if found}


def shot_one(browser, page_file: Path, view: str, found: list[str]) -> None:
    width, height = screens.VIEWPORTS[view]
    # The routes sit on the context, so a popup's first request is filtered too; a WebSocket is never opened.
    context = browser.new_context(viewport={"width": width, "height": height})
    own = unquote(page_file.as_uri())

    def routed(route) -> None:   # the mock itself and inline data; any other file is as outside as the network
        url = route.request.url
        if url.startswith("data:") or unquote(url) == own:
            route.continue_()
        else:
            found.append(f"{'로컬 파일' if url.startswith('file:') else '외부'} 요청 {url[:120]}")
            route.abort()

    def socket(ws) -> None:   # a routed socket never reaches its server; closing it here blocks the shot
        found.append(f"WebSocket 요청 {ws.url[:120]}")

    try:
        context.route("**/*", routed)
        context.route_web_socket(re.compile(".*"), socket)
        page = context.new_page()
        context.on("page", lambda popup: found.append(f"새 창 {popup.url[:120]}"))
        page.on("console", lambda m: m.type == "error" and found.append(f"콘솔 오류 {m.text[:200]}"))
        page.on("pageerror", lambda e: found.append(f"페이지 오류 {str(e)[:200]}"))
        page.goto(page_file.as_uri(), wait_until="load", timeout=SHOT_SECONDS)
        page.screenshot(path=str(page_file.with_name(f"{page_file.stem}-{view}.png")), full_page=True)
    finally:
        context.close()


def unpacked(tree: Path, into: Path, rev: str = "HEAD", *, include=None) -> None:
    """Copy a committed revision without .git or links leading out of it."""

    done = subprocess.run(["git", "archive", "--format=tar", rev], cwd=tree, capture_output=True, timeout=300)
    if done.returncode:
        raise ValueError(f"git archive 실패 — {done.stderr.decode(errors='replace').strip()[-300:]}")
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
        members = (m for m in tar if m.isfile() and include(Path(m.name))) if include else None
        tar.extractall(into, members=members, filter="data")


def shared(preview: dict) -> dict:
    """What no R2 item holds: the preview's files other than the screens' own, its command and its folder."""

    own = set(preview["screens"].values())
    return {"files": {p: t for p, t in preview["files"].items() if p not in own},
            "command": preview["command"], "shots": preview["shots"]}


def frame(o: dict, kind: str) -> tuple[str, tuple[int, int], object, str, str]:
    """What a native kind's pictures are checked against: (the shot's view, the largest picture taken, whether
    a size fits, what the refusal calls the frame, and its size). An Android app's is its reference phone, within 3%; a PC
    app's is the card's window, no larger and at least 90% of each side, since its frame is the stack's."""

    if kind == "android":
        device = DEVICES[o["profile"]["device"]]
        return ("phone", screens.largest(device), lambda size: screens.sized(size, device),
                "기준 폰", f"{device['width']}×{device['height']}px")
    width, height = map(int, o["profile"]["window"].split("x"))
    return ("window", (width, height), lambda size: size[0] >= width * WINDOW_FILL and size[1] >= height * WINDOW_FILL,
            "창", f"{width}×{height}px")


def _android_command(command: str, root: Path) -> str:
    """Invoke local preview wrappers explicitly and leave PATH tools to the Android environment."""

    parts = oneshot_build.commands(command)
    for i, part in enumerate(parts):
        word, rest = oneshot_build.word_of(part)
        if not word or Path(word).is_absolute():
            continue
        program = (root / word).resolve()
        if not program.is_relative_to(root):
            raise ValueError(f"미리보기 명령이 프로젝트 밖을 가리킨다: {word}")
        if program.is_file() and (os.name == "nt" or "/" not in word):
            lead = part[:len(part) - len(part.lstrip())]
            call = "& " + oneshot_build.literal(str(program)) if os.name == "nt" else shlex.quote("./" + word)
            parts[i] = lead + call + rest
    return "&&".join(parts)


def photographed(spec: dict, kind: str, preview: dict, folder: Path) -> None:
    """A native kind's mocks drawn by the stack's own preview tool: the reviewed HEAD unpacked into a folder of
    that kind's own, so two kinds' sources never share a path, the mock files added and the preview command run
    there. Only the pictures stay, `<folder>/<screen>-<view>.png`, each at its kind's size (`frame`). An Android
    app's command runs on the card's toolchain with no emulator. A PC preview opens real windows on a private desktop.

    The command is model-written code run with the server's rights, as S4's contract tests and gate are; the
    scratch folder is not a sandbox (`docs/plans/oneshot/7-android.md`, "How 7c builds it")."""

    if not oneshot_build.chained(preview["command"]):
        raise ValueError(f"`oneshot-mocks` 의 command 는 {oneshot_build.CHAIN}")
    o = spec["oneshot"]
    view, largest, fits, named, size = frame(o, kind)
    env = None
    if kind == "android":
        try:   # a missing toolchain refuses before anything is unpacked
            env = oneshot_android.build_env()
        except OSError as exc:
            raise ValueError(f"Android 도구를 읽지 못했다 — {exc}") from exc
    project = folder / f"project-{kind}"
    shutil.rmtree(project, ignore_errors=True)
    project.mkdir(parents=True)
    try:
        unpacked(Path(spec["worktree"]), project)
        root = project.resolve()
        for name, text in preview["files"].items():
            target = project / name
            if not target.resolve().is_relative_to(root):
                raise ValueError(f"목업 파일 자리가 프로젝트 밖을 가리킨다: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        if kind == "android":   # a first run can download quietly for long: only the deadline cuts it
            command = _android_command(preview["command"], root)
            code, out, cut = specs.gate(command, project, runtime.stopping, env=env,
                                        timeout=PREVIEW_SECONDS, idle=PREVIEW_SECONDS)
        else:
            code, out, cut = on_desktop(spec, oneshot_build.run_as(preview["command"], o, project), project)
        if cut or code:
            raise ValueError(f"화면 사진 명령이 {f'끊겼다 ({cut})' if cut else f'{code} 로 끝났다'} — {out.strip()[-800:]}")
        problems = []
        for sid in preview["screens"]:
            picture = project / preview["shots"] / f"{sid}.png"
            data = picture.read_bytes() if picture.is_file() else b""
            found = screens.picture(data, largest)
            if not found or not fits(found[0]):
                problems.append(f"{sid}: `{preview['shots']}/{sid}.png` 가 " + (
                    f"{found[0][0]}×{found[0][1]}px 다" if found else f"{named}보다 크지 않은 온전한 PNG 로 없다"))
            else:   # the picture as checked: no chunk the checks did not read
                (folder / f"{sid}-{view}.png").write_bytes(found[1])
        if problems:
            raise ValueError(f"화면 사진이 {named} {size} 로 찍히지 않았다 — " + " / ".join(problems) +
                             f" — 명령 출력: {out.strip()[-400:]}")
    finally:
        shutil.rmtree(project, ignore_errors=True)


def on_desktop(spec: dict, command: str, project: Path) -> tuple[int | None, str, str]:
    """A PC preview's command run in a look of its own: a job on a private desktop, its data in the look's
    disposable folders, and everything it started ended and proven gone when it returns. A look that refuses,
    or whose cleanup is not proven, is no fault of the answer: it stops the stage instead of asking again, and
    the next look refuses while the earlier one is held."""

    import desktop_session   # Windows only, as a PC app is

    argv, _ = shell.launch("gate", command=command)
    looks = oneshot_spec.store(spec["repo"]).folder / "looks"
    looks.mkdir(parents=True, exist_ok=True)
    try:
        with desktop_session.look(looks, f"preview-{uuid.uuid4().hex[:12]}", own=True) as look:
            code, out, cut = look.run("preview", argv, project, PREVIEW_SECONDS, runtime.stopping)
            if not cut and not code and not look.shown.get("preview"):
                raise ValueError("화면 사진 명령이 검사 데스크톱에 창을 하나도 띄우지 않았다 — 화면마다 보이는 창에 띄워 찍는다 "
                                 "(headless 브라우저나 창 없는 렌더링은 받지 않는다)")
            return code, out, cut
    except desktop_session.Refused as exc:
        raise RuntimeError(f"PC 앱 미리보기를 띄운 데스크톱을 정리하지 못했다 — {exc}") from exc


def front_turn(final: str, attempt: int, spec: dict, reach: set[str] | None = None) -> tuple[dict, list[str]]:
    """The four S6 blocks checked against the owner's map, outside an edit's reach unchanged, then shot."""

    o = spec["oneshot"]
    kinds = kinds_of(o) if shape(o) == "kinds" else []
    if kinds:
        front = screens.design_kinds(oneshot_spec.blocks(final), o["features"], o["frequency"], kinds, [
            f"{p['method'].upper()} {p['path']}" for p in o["design"].get("api", [])])
    else:
        front = screens.design(oneshot_spec.blocks(final), o["features"], o["frequency"], shape(o))
    natives = screens.previews(front, shape(o))
    if reach is not None:   # an approval outside the reach survives, so nothing outside it may move
        old, new = screens.every(o["front"]), screens.every(front)
        if moved := sorted(i for i in old if i not in reach and old[i] != new.get(i)):
            raise ValueError(f"고치라고 한 범위 밖 항목을 바꾸거나 지웠다: {', '.join(moved)} — 그대로 두어라")
        if front["tokens"] != o["front"]["tokens"]:   # no item holds them: the owner's palette stands as chosen
            raise ValueError("화면을 고치는 턴이 색 배합·글자 크기·간격(`tokens`)을 바꿨다 — 그대로 두어라")
        before = screens.previews(o["front"], shape(o))
        if any(k not in before or shared(p) != shared(before[k]) for k, p in natives.items()):
            raise ValueError("화면을 고치는 턴이 화면 밖의 미리보기 파일·명령·사진 폴더를 바꿨다 — 그대로 두어라")
    warnings = screens.soft(front)
    if warnings and attempt == 0:
        raise ValueError("다음을 고쳐 다시 내라 — " + " / ".join(warnings[:12]))
    n = int(o.get("shots") or 0) + 1
    if natives:   # first: the folder is emptied once, then each native kind and the web mocks shoot into it
        shutil.rmtree(shots(spec["repo"], n), ignore_errors=True)
        for k in kinds or [shape(o)]:   # in the owner's order
            if k in natives:
                photographed(spec, k, natives[k], shots(spec["repo"], n))
    web = {s["id"]: front["mocks"][s["id"]] for s in front["screens"] if s.get("kind", "webapp") == "webapp"} \
        if not natives or kinds else {}
    if web and (broken := shoot(web, shots(spec["repo"], n), views(o["profile"], "webapp" if kinds else ""),
                                clear=not natives)):
        raise ValueError("목업이 깨끗하게 열리지 않는다 (외부 자원 없이 한 파일로 써라) — " +
                         " / ".join(f"{sid}: {'; '.join(found[:3])}" for sid, found in broken.items()))
    return {**front, "shots": n}, warnings


def shots(repo: str, n: int) -> Path:
    return oneshot_spec.store(repo).folder / "front" / f"r{n}"


def front_text(spec: dict) -> str:
    o = spec["oneshot"]
    picked = kinds_of(o)
    if shape(o) != "webapp":
        designed, parts = "core", "core parts" + (" and the kinds it applies to" if shape(o) == "kinds" else "")
        shot = f"The web viewports shot: {', '.join(views(o['profile'], 'webapp'))}\n\n" if "webapp" in picked else ""
        if "android" in picked:
            device = DEVICES[o["profile"]["device"]]
            shot += (f"The reference phone each Android screen is shot at: {device['label']}, "
                     f"{device['width']}×{device['height']} px at {device['dpi']} dpi.\n\nThe toolchain the Android "
                     f"preview command runs on:\n\n{oneshot_build.toolchain_text(spec)}\n\n")
        if "desktop" in picked:
            shot += (f"The window each PC screen is shot at: {o['profile']['window']} physical pixels, its frame "
                     f"included.\n\n{oneshot_build.tools_text(o)}\n")
    else:
        designed, parts, shot = "backend", "served endpoints", f"Viewports shot: {', '.join(views(o['profile']))}\n"
    return (SCREEN_SCOPE + oneshot_spec.design_text(spec) + f"\nThe {designed} design:\n\n{json.dumps(o['design'], ensure_ascii=False)}"
            f"\n\nThe features, each with its {parts}:\n\n{json.dumps(o['features'], ensure_ascii=False)}"
            f"\n\nThe owner's frequency map:\n\n{json.dumps(o['frequency'], ensure_ascii=False)}"
            f"\n\nThe first screen is for: " + (json.dumps(o["first_screen"], ensure_ascii=False)   # one line per kind
                                                if isinstance(o["first_screen"], dict) else o["first_screen"]) + "\n\n" + shot)


def frontend(repo: str) -> None:
    """One S6 turn in the worktree, read-only; the server checks the blocks, shoots the mocks and shows R2. A
    PC app's declared tools are found first, so its preview runs the program checked."""

    if not oneshot_build.screen_sync(repo) or not oneshot_build.resolve_tools(repo, "frontend"):
        return

    def body(store, spec, tree):
        text = front_text(spec)
        if tree and not omm_header.has_header(text):
            text = text + "\n\n" + omm_header.pipeline_header(tree)
        found = oneshot.turned(store, "frontend", oneshot.prompt("frontend", shape(spec["oneshot"])), text,
                               screens.BLOCKS, lambda final, attempt: front_turn(final, attempt, spec), tree)
        if found is None:
            return None
        front, warnings = found
        return lambda: oneshot_spec.briefing(repo, "r2", {
            "front": front, "shots": front["shots"], "stage": "r2",
            "r2": {"round": 1, "decisions": {}, "marks": {}, "warnings": warnings, "palette": ""}})

    review().holding(repo, "화면 설계", body, passed="screen_head",
                     again=review().again_for(oneshot_spec.spec_of(repo)))


def refront(repo: str, comments: dict[str, str], reach: list[str]) -> None:
    """The owner's edits and what depends on them, regenerated in one turn and checked whole."""

    if not oneshot_build.screen_sync(repo) or not oneshot_build.resolve_tools(repo, "refront"):
        return
    review().holding(repo, "화면 수정", lambda store, spec, tree: refront_turn(repo, store, spec, tree, comments, reach),
                     passed="screen_head", again=review().again_for(oneshot_spec.spec_of(repo)))


def refront_turn(repo: str, store, spec: dict, tree: Path, comments: dict[str, str], reach: list[str]):
    o = spec["oneshot"]
    # A native design's per-screen sources are its preview's files, so they are sent once; several kinds keep
    # the web screens' pages, which nothing else holds.
    current = {k: v for k, v in o["front"].items() if k != "shots"}
    if screens.previews(current, shape(o)):
        web = {s["id"]: current["mocks"][s["id"]] for s in current["screens"] if s.get("kind") == "webapp"}
        current = {**current, "mocks": {"webapp": web}} if web else {k: v for k, v in current.items() if k != "mocks"}
    text = (front_text(spec) + f"\nThe current frontend design:\n\n"
            f"{json.dumps(current, ensure_ascii=False)}"
            f"\n\nThe owner edited these items, with these comments:\n\n{json.dumps(comments, ensure_ascii=False)}"
            f"\n\nReplace every item in this set and keep the rest as it is: {', '.join(reach)}. "
            "Return all four blocks in full.\n")
    found = oneshot.turned(store, "frontend", oneshot.prompt("frontend", shape(o)), text, screens.BLOCKS,
                           lambda final, attempt: front_turn(final, attempt, spec, set(reach)), tree)
    if found is None:
        return None
    front, warnings = found
    r2 = o["r2"]
    marks, decisions = oneshot_spec.marked(screens.decidable(front), comments, reach, screens.every(o["front"]),
                                           screens.every(front), r2["decisions"])
    palette = r2["palette"] if r2["palette"] in {p["id"] for p in front["tokens"]["palettes"]} else ""
    return lambda: oneshot_spec.briefing(repo, "r2", {
        "front": front, "shots": front["shots"],
        "r2": {"round": r2["round"] + 1, "decisions": decisions, "marks": marks, "warnings": warnings,
               "palette": palette}})


# -- R2 approved ------------------------------------------------------------------------------

def approved(repo: str) -> None:
    """Every item approved and a palette chosen: the frontend design, its mocks and shots committed.
    The commit writes the worktree, so it holds it as a turn does, on the HEAD the build passed: a tree
    another turn holds refuses the approval (409, the decisions kept), and a moved one goes back to the
    build's checks before anything is written. The build turn that follows sends the queued instruction
    when it ends."""

    review().approval(repo, "R2 승인", lambda store, spec, tree: record(repo, store, spec, tree),
                      passed="screen_head", again=review().again_for(oneshot_spec.spec_of(repo)))


def record(repo: str, store, spec: dict, tree: Path) -> bool:
    o = spec["oneshot"]
    front, source = o["front"], shots(repo, o["front"]["shots"])
    # A native app's mocks are its preview's source files, written as they were shot; a web screen's is its page.
    # Several kinds keep each kind's under its own folder, so two previews' files, or a preview's and a web
    # page, never land on one place.
    several = any("kind" in s for s in front["screens"])
    natives = screens.previews(front, shape(o))
    mocks = {f"docs/design/mock/{k + '/' if several else ''}{p}": text
             for k, preview in natives.items() for p, text in preview["files"].items()}
    mocks |= {f"docs/design/mock/{'webapp/' if several else ''}{s['id']}.html": source / f"{s['id']}.html"
              for s in front["screens"] if s.get("kind", "webapp") == "webapp" and "route" in s}
    copies = {f"docs/design/{'screens' if natives else 'frontend'}.md": None, **mocks,
              **{f"docs/design/shots/{s['id']}-{v}.png": source / f"{s['id']}-{v}.png"
                 for s in front["screens"] for v in views(o["profile"], s.get("kind", ""))}}
    root = tree.resolve()
    for name in copies:   # a link or a junction on the way, or a place that resolves outside the tree
        parts = Path(name).parts
        steps = [tree.joinpath(*parts[:i]) for i in range(1, len(parts) + 1)]
        if any(p.is_symlink() or is_junction(p) for p in steps) or not (tree / name).resolve().is_relative_to(root):
            store.stop("folder", f"설계 문서 자리가 작업트리 밖을 가리킨다: {name}")
            return False
    for name, src in copies.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        if src is None or isinstance(src, str):
            text = screens.sheet(spec, lambda sid, v: f"shots/{sid}-{v}.png") if src is None else src
            (tree / name).write_text(text, encoding="utf-8", newline="\n")
        else:
            shutil.copyfile(src, tree / name)
    head = oneshot_spec.commit(repo, tree, list(copies), f"Record the approved frontend design (R2 round {o['r2']['round']})")
    if not head:
        return False
    # `working` names the build before its turn is sent: a server that dies in between leaves it for `recover`,
    # and the screens are already the spec's `done` that the resumed turn reports against. A run this version
    # holds at the build is saved stopped in the same write, so no poll sees it resumable.
    held = oneshot_spec.held({**o, "stage": "build-front", "desktop_build": None})   # a new build, nothing frozen
    oneshot_spec.saved(repo, done=[f"{s['id']} {screens.place(s)}: {s['purpose']}" for s in front["screens"]],
                       oneshot={"stage": "build-front", "front_head": head, "attempts": 0, "desktop_build": None,
                                **({"working": None, "stopped": oneshot_spec.kind_stop("build-front")} if held
                                   else {"working": "build-front"})})
    return not held   # a held run sends no build, so the approval sends the worktree's queued instruction itself


oneshot_spec.WORKERS.update(split=split, frontend=frontend, refront=refront)
oneshot_spec.RUNNING.update(split="split", frontend="frontend", r2="refront")
oneshot_spec.SHEETS.add("r2")


# -- HTTP ---------------------------------------------------------------------------------------

class Board(BaseModel):
    direct: bool = False
    frequency: dict[str, str]
    first_screen: str | dict[str, str]   # one line for each kind when several share the run


class R2(BaseModel):
    decisions: dict[str, dict] = {}
    palette: str = ""
    reopen: bool = False
    reading: dict = {}
    source: str = ""   # as on R1 (`oneshot_spec.Decisions`)
    lines: dict[str, dict] = {}
    rest: bool = False


def extra(spec: dict, *, summary: bool = False) -> dict:
    o, out = spec["oneshot"], {}
    if o.get("features"):
        out["board"] = {"features": o["features"], "first_screen": o.get("first_screen"),
                        "frequency": o.get("frequency") or {f["id"]: f["class"] for f in o["features"]},
                        **({"interactive": True} if shape(o) == "webapp" and WEBAPP_BOARD else {}),
                        **({"kinds": [{"id": k, "name": sheet.KIND_NAMES[k]} for k in kinds_of(o)]}
                           if shape(o) == "kinds" else {})}
    if o.get("front") and not o["front"].get("ui_improve"):
        n = o["front"]["shots"]
        shot = lambda sid, v: f"/api/oneshot/spec/{spec['repo']}/shot/{n}/{sid}-{v}.png"   # noqa: E731
        out["front_sheet"] = screens.sheet(spec, shot)
        if summary:
            return out
        out["front_items"] = screens.decidable(o["front"])
        # The brief's pictures sit with each screen's confirmation line.
        out["front_brief"] = {**brief.shown(spec, "r2"),
                              "pictures": {s["id"]: [shot(s["id"], v) for v in views(o["profile"], s.get("kind", ""))]
                                           for s in o["front"]["screens"]}}
    return out


oneshot_spec.VIEWS.append(extra)
oneshot_spec.SCREEN_FIELDS = lambda spec: extra(spec, summary=True)


@router.post("/api/oneshot/spec/{repo}/board")
def submit_board(repo: str, body: Board) -> dict:
    """The owner's classes and first-screen line; web apps enter the `[화면 개선]` pipeline from scratch, while
    native kinds run their own preview design turn."""

    launch_cb = None
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.idle(o, "board")
        try:
            frequency, first = screens.board(o["features"], body.frequency, body.first_screen,
                                             kinds_of(o) if shape(o) == "kinds" else ())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if shape(o) == "webapp" and WEBAPP_BOARD is not None:
            launch_cb = WEBAPP_BOARD(repo, spec, frequency, first, direct=body.direct)
        else:
            oneshot_spec.start(repo, "frontend", stage="frontend", frequency=frequency, first_screen=first,
                               front=None, r2=None, ui_run=None)
    if launch_cb is not None:
        launch_cb()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/r2")
def decide(repo: str, body: R2) -> dict:
    """Every item decided at once and a palette picked; or the board reopened, which discards the design."""

    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.idle(o, "r2")
        if o.get("ui_run"):
            raise HTTPException(409, "현재 원샷의 화면 설계에서 시안을 선택하세요.")
        items = screens.decidable(o["front"])
        given, briefed = oneshot_spec.on_brief(spec, "r2", items, body)   # a stale tab reopens nothing either
        if body.reopen:   # the placement was wrong, not the screen: every S6 result and R2 decision goes
            return oneshot_spec.view(oneshot_spec.saved(repo, oneshot={"stage": "board", "front": None, "r2": None}))
        decisions, comments = oneshot_spec.decided(items, o["r2"]["decisions"], given)
        palette = body.palette or o["r2"]["palette"]
        if palette and palette not in {p["id"] for p in o["front"]["tokens"]["palettes"]}:
            raise HTTPException(400, f"없는 색 배합이다: {palette}")
        r2 = {**o["r2"], "decisions": decisions, "palette": palette}
        reading = oneshot_spec.read(o, "r2", body.reading, comments, briefed)
        if comments:
            reach = sorted(screens.dependents(set(comments)))
            oneshot_spec.start(repo, "refront", comments, reach, r2=r2, reading=reading)
            return oneshot_spec.view(oneshot_spec.spec_of(repo))
        if not palette:
            raise HTTPException(400, "색 배합을 하나 골라라")
        oneshot_spec.saved(repo, oneshot={"r2": r2, "reading": reading})
        approved(repo)
    after = oneshot_spec.spec_of(repo)["oneshot"]
    if after["stage"] == "build-front" and not after.get("stopped"):   # outside the lock: the turn takes the worktree's hold
        oneshot_front_build.begin(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.get("/api/oneshot/spec/{repo}/shot/{n}/{name}")
def shot(repo: str, n: int, name: str) -> FileResponse:
    oneshot_spec.spec_of(repo)   # a repository with a oneshot spec, never a path
    path = SHOT_NAME.fullmatch(name) and oneshot_spec.within(oneshot_spec.store(repo).folder, "front", f"r{n}", name)
    if not path or not path.is_file():   # a link or a junction on the way never serves a file outside the run
        raise HTTPException(404, "그런 화면 사진이 없다")
    return FileResponse(path, media_type="image/png")
