"""oneshot S7's build: one work turn builds the approved screens, the server checks it and shoots it.

`docs/plans/oneshot/4-frontend.md` ("S7 — Build") is the design. The turn runs as the backend's did
(`oneshot_build.send`), and only while it runs may it write the worktree's `.wiki/adapter.toml`: it fills
`live_cmd` and widens the gate. The check reads the committed adapter back, runs the gate, keeps the
contract tests pinned and passing, then starts the app and shoots it (`oneshot_look`). A high finding
goes back to the turn. A pass leaves the run at `critique`, where the critic takes it on.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from wiki import slots_for

from . import frontend_design_skills, oneshot_dev_lock
from . import oneshot, oneshot_build, oneshot_desktop, oneshot_desktop_look, oneshot_device, oneshot_look, \
    oneshot_needs, oneshot_owner_data, oneshot_screens as screens, oneshot_slice, oneshot_spec, oneshot_ui_text, runtime, specs
from .oneshot_profile import DEVICES, environment, kinds_of, schema, shape
from .oneshot_sheet import KIND_NAMES

STAGE = "build-front"
UI_ROOTS = ("android/", "desktop/", "web/src/", "frontend/", "ui/", "docs/design/")
# By repository, the round of the last look and what its web app's secrets show as (`oneshot_needs.hidden`). Kept
# in memory only, never with the values written down: a server started since has none, and that look is taken again.
MASKS: dict[str, tuple[int, dict[str, str]]] = {}
# The several-kinds prompt keeps a kind's parts only when the owner picked it, and takes the PC app's conventions,
# block and freeze from the PC app's own prompt, so the two never drift apart.
SECTION = re.compile(r"<!-- kind:(\w+) -->\n(.*?)<!-- /kind -->\n", re.S)
SHARED = re.compile(r"<!-- shared:(\w+) -->\n?(.*?)\n?<!-- /shared -->", re.S)
WHO = {"webapp": "a web app", "android": "an Android app", "desktop": "a PC app (a Windows program)"}
BLOCKS = {"webapp": ("`live_cmd` is filled", None),
          "android": ("the `oneshot-device` block names each APK", "the `oneshot-device` block"),
          "desktop": ("the `oneshot-desktop` block has the shape above", "the `oneshot-desktop` block")}


def listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def for_kinds(text: str, kinds: list[str]) -> str:
    """The several-kinds prompt for the owner's kinds: each kind's parts, the PC app's from its own prompt."""

    text = SECTION.sub(lambda m: m.group(2) if m.group(1) in kinds else "", text)
    pc = {name: part for name, part in SHARED.findall(oneshot.prompt(STAGE, "desktop"))}
    ends = [end for k in kinds if (end := BLOCKS[k][1])]
    return text.replace("{kinds}", listed([WHO[k] for k in kinds])) \
        .replace("{checked_blocks}", listed([BLOCKS[k][0] for k in kinds])) \
        .replace("{end_blocks}", f" and {listed(ends)}" if ends else "") \
        .replace("{desktop_conventions}", pc["conventions"]).replace("{desktop_block}", pc["block"]) \
        .replace("{desktop_freeze}", pc["freeze"]) \
        .replace("{desktop_look}", (pc["look"][0].lower() + pc["look"][1:]).replace("\n   ", "\n     "))   # a bullet


views = screens.views


def as_kind(spec: dict, kind: str) -> dict:
    """The run as a run of `kind` alone would hold it: that kind's screens, the features and requirements that
    apply to it, its card's fields and its first screen. Each kind's S7 checks read only this (plan 9c)."""

    o, front = spec["oneshot"], spec["oneshot"]["front"]
    mine = [{k: v for k, v in s.items() if k != "kind"} for s in front["screens"] if s.get("kind") == kind]
    ids, feats = {s["id"] for s in mine}, [f for f in o["features"] if kind in f.get("kinds", [kind])]
    front_mocks = front.get("mocks") or {}
    one = {"screens": mine, "states": {i: st for i, st in front["states"].items() if i in ids},
           "mocks": {i: m for i, m in front_mocks.items() if i in ids}, "tokens": front["tokens"],
           **({"ui_improve": front["ui_improve"]} if front.get("ui_improve") else {}),
           "shots": front.get("shots"),
           **({"preview": p} if (p := screens.previews(front, "").get(kind)) else {})}
    ops = [f"{p['method'].upper()} {p['path']}" for p in o["design"].get("api", [])]   # the web app's served API
    return {**spec, "requirements": [r for r in spec.get("requirements") or [] if kind in r.get("kinds", [kind])],
            "oneshot": {**o, "intent": {**o["intent"], "kind": kind, "kinds": [kind]}, "front": one, "features": feats,
                        "frequency": {f["id"]: o["frequency"][f["id"]] for f in feats},
                        "profile": {k: v for k, v in o["profile"].items() if k in schema(kind)},
                        "first_screen": o["first_screen"][kind], **({"inventory": ops} if kind == "webapp" else {})}}


def designed(o: dict, palette: dict) -> dict:
    """What the build turn builds: the shared tokens, then each kind's screens, states, features and map."""

    front = o["front"]
    shared = {"type": front["tokens"]["type"], "spacing": front["tokens"]["spacing"], "palette": palette}
    if shape(o) != "kinds":
        return {"screens": front["screens"], "states": front["states"], **shared, "features": o["features"],
                "frequency": o["frequency"]}
    return {**shared, **{k: {"screens": one["front"]["screens"], "states": one["front"]["states"],
                             "features": one["features"], "frequency": one["frequency"]}
                         for k in kinds_of(o) for one in [as_kind({"oneshot": o}, k)["oneshot"]]}}


def build_front_text(spec: dict) -> str:
    """The frontend build's turn, then what the backend review left to the kinds' own builds (`later`)."""

    from . import oneshot_review   # it imports this module's neighbours
    text = front_text(spec)
    if handoff := spec.get("maintenance_handoff"):
        text += "\n\nMaintenance handoff for this build:\n" + handoff
    return oneshot_build.owner().told(spec["oneshot"], text + oneshot_review.later_text(
        spec["oneshot"], kinds_of(spec["oneshot"]))) + oneshot_owner_data.resources_text(spec)


def _fill_contract(text: str, o: dict) -> str:
    return text.replace("{tests_head}", o.get("tests_head") or "").replace("{gate}", o.get("gate") or "") \
        .replace("{contract}", "\n".join(f"- `{f}`" for f in o["contract"]))


def front_text(spec: dict) -> str:
    orig_spec = spec
    o = spec["oneshot"]
    palette = next(p for p in o["front"]["tokens"]["palettes"] if p["id"] == o["r2"]["palette"])
    text = oneshot_ui_text.SCREEN_SCOPE + SHARED.sub(lambda m: m.group(2), oneshot.prompt(STAGE, shape(o)))
    if shape(o) == "kinds":
        text = for_kinds(text, kinds_of(o))
    text = _fill_contract(text, o).replace("{design}", json.dumps(designed(o, palette), ensure_ascii=False, indent=2))
    if "{viewports}" in text:   # a web app's, alone or among the kinds
        text = text.replace("{viewports}", ", ".join(views(o["profile"], "webapp" if shape(o) == "kinds" else "")))
    text = text.replace("{profile}", environment(o)).replace("{tools}", oneshot_build.tools_text(o)) \
        .replace("{window}", o["profile"].get("window", ""))
    # The review's checks go in last, as written: no later substitution may rewrite what the builder copies.
    pc_owed = "\n".join(f"- `{x['id']}` ({x['requirement']}, `{x['location']}`): {x['check']} — {x['reason']} · act "
                        f"`{json.dumps(x['act'], ensure_ascii=False)}` · expect `{json.dumps(x['expect'], ensure_ascii=False)}`"
                        for x in oneshot_desktop.looked_for(o))
    pc_owed = "\n".join(filter(None, [pc_owed, *(
        f"- `{x['id']}` ({x['requirement']}, `{x['location']}`, the owner's desktop round): {x['check']} — {x['reason']}"
        f" · act `{json.dumps(x['act'], ensure_ascii=False)}` · observe `{json.dumps(x['observe'], ensure_ascii=False)}`"
        for x in oneshot_desktop.owner_scripted(o))])) or "- (none)"
    out = text
    if "android" in kinds_of(o):
        if shape(o) == "kinds":   # the Android parts read only what applies to the Android app
            spec, o = (one := as_kind(spec, "android")), one["oneshot"]
        size = DEVICES[o["profile"]["device"]]
        out = out.replace("{toolchain}", oneshot_build.toolchain_text(spec)) \
            .replace("{device}", f"{size['width']}×{size['height']} px at {size['dpi']} dpi") \
            .replace("{scenarios}", "\n".join(f"- `{r}`" for r in oneshot_device.scenarios(spec)) or "- (none)") \
            .replace("{owed}", "\n".join(f"- `{x['id']}` ({x['requirement']}, `{x['location']}`): {x['check']} — {x['reason']}"
                                         for x in oneshot_device.owed(spec)) or "- (none)") \
            .replace("{permissions}", ", ".join(f"`{p}`" for p in oneshot_device.grants(spec)) or "none") \
            .replace("{suffix}", oneshot_device.suffix(o)) \
            .replace("{fixture}", "yes" if oneshot_device.reads_screen(spec) else "no")
    out = out.replace("{desktop_owed}", pc_owed)
    if orig_spec["oneshot"]["front"].get("ui_improve"):
        out = oneshot_ui_text.build_front_prompt(orig_spec, out)
    if not frontend_design_skills.has_context(out):
        try:
            tree = oneshot_spec.own_tree(orig_spec) if orig_spec.get("worktree") else None
        except (OSError, ValueError, KeyError):
            tree = None
        out += "\n\n" + frontend_design_skills.design_context(kinds_of(orig_spec["oneshot"]), path=tree)
    return out


def sync(repo: str) -> bool:
    """The screen branch merged with `main` when clean, before a screen stage's worker starts."""

    return oneshot_build.screen_sync(repo)


def begin(repo: str) -> None:
    """After R2's approval, which made the screens the spec's `done`: the build turn."""

    if not oneshot_build.screen_sync(repo):
        return
    oneshot_build.send(repo, STAGE, build_front_text(oneshot_spec.spec_of(repo)))


def _pinned(path: Path, spec: dict, o: dict) -> str:
    """The pins the front build checks: a sliced record's one comparison per merged slice at its squash commit on
    `main` (`screen.pins`), else an unsliced run's single comparison against its own tests commit."""

    return oneshot_build.screen_pinned(path, spec) if o.get("pins") else oneshot_build.pinned(path, o)


def _protected_changes(o: dict, changed: list[str]) -> bool:
    protected = set(o.get("contract") or [])
    for part in o.get("slices") or []:
        protected.update(part.get("files") or [])
    return any(f in protected or oneshot_slice.is_build_config(f) or "\ufffd" in f
               or f.startswith(("core/", "backend/", "server/", "api/")) for f in changed)


def _ui_only_changes(path: Path, o: dict, prev: str, head: str) -> tuple[bool, bool]:
    """Defer and reuse only for isolated UI changes since the last actual backend pass."""
    screen = o.get("screen") or {}
    base = screen.get("base") if screen or o.get("slices") else o.get("front_head")
    if not prev or not head or not base or not o.get("looks"):
        return False, False
    try:
        if any(specs.sh(["git", "merge-base", "--is-ancestor", a, b], path).returncode
               for a, b in ((base, prev), (prev, head))):
            return False, False
        changed = oneshot_build.committed_changed(path, prev, head)
        if not changed or _protected_changes(o, changed):
            return False, False
        # A single successful lookup distinguishes new screen code from pre-existing shared files.
        old = specs.sh(["git", "--literal-pathspecs", "ls-tree", "-z", "--name-only", base, "--", *changed], path)
        isolated = not old.returncode and all(f.startswith(UI_ROOTS) for f in old.stdout.split("\0") if f)
        return isolated, isolated
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, False


def redesign_backend_gate(path: Path | None, o: dict, *, retry_head: str | None = None) -> dict | None:
    """Carry a backend pass across redesign, checking the new base and a nonempty diff again before reuse."""
    screen = o.get("screen") or {}
    tests_head = screen.get("tests_head") or o.get("tests_head") or ""
    gate = o.get("gate") or ""
    if not (prev := o.get("front_backend_gate_head")):
        saved = o.get("redesign_backend_gate")
        if not isinstance(saved, dict) or saved.get("gate") != gate or saved.get("tests_head") != tests_head:
            return None
        prev = saved.get("head")
    if not path or not gate or not isinstance(prev, str) or not prev:
        return None
    try:
        if retry_head is None:
            head = oneshot_build.head(path)
        else:
            head = retry_head
            base = screen.get("base") if screen or o.get("slices") else o.get("front_head")
            if not tests_head or not base or specs.sh(["git", "merge-base", "--is-ancestor", base, prev], path).returncode:
                return None
        if not head or specs.sh(["git", "merge-base", "--is-ancestor", prev, head], path).returncode:
            return None
        changed = oneshot_build.committed_changed(path, prev, head) if head != prev else []
        if retry_head is not None and not changed:
            return None
        if _protected_changes(o, changed) or not all(f.startswith(UI_ROOTS) for f in changed):
            return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return {"head": prev, "gate": gate, "tests_head": tests_head}


def _ui_retry_head(path: Path, o: dict) -> str:
    prev = o.get("front_backend_gate_head")
    if not prev and not o.get("redesign_backend_gate"):
        return ""
    try:
        head = oneshot_build.head(path)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    if not prev:
        return head if redesign_backend_gate(path, o, retry_head=head) else ""
    defer, reuse = _ui_only_changes(path, o, prev, head)
    return head if defer and reuse else ""


def _front_gate(path: Path, run, spec: dict, backend: str, tail: str = "", expect: str = "") -> tuple[dict, str]:
    try:
        commands = [oneshot_build.run_as(c, spec["oneshot"], path) for c in (backend, tail) if c]
    except ValueError as exc:
        return {}, str(exc)
    verdict = oneshot_build.judged(path, run, spec, commands, oneshot_build.built_env(spec),
                                   frontend_only=not backend, expect=expect or None)
    if not verdict["ok"]:
        return verdict, f"게이트 실패 — {verdict['reason']}\n{verdict['tail']}"
    if expect and verdict["head"] != expect:
        return verdict, "게이트가 검사한 커밋이 화면 빌드와 다르다"
    if backend and (why := oneshot_build.held(path, run, spec, verdict) or oneshot_owner_data.read(spec["repo"])):
        return verdict, why
    return verdict, ""


def _look_failure(findings: list[dict]) -> str:
    high = [f for f in findings if f["severity"] == "high"]
    if not high:
        return ""
    return "화면 검사에서 고칠 것이 나왔다 — " + " / ".join(
        (f"{KIND_NAMES[f['kind']]} " if "kind" in f else "") + f"{f['screen']} {f['viewport']} {f['state']}: {f['what']}"
        for f in high[:12])


def _desktop_shots(o: dict) -> list[str]:
    return [f"{s['id']}-window-{state}.png" for s in o["front"]["screens"] if s.get("kind") == "desktop"
            for state in oneshot_device.STATES]


def _reusable_desktop(path: Path, o: dict, head: str) -> tuple[dict, list[str], Path] | None:
    """An Android-only fix can retain the last accepted Windows freeze and its reviewed shots."""
    from . import oneshot_critique as critique

    prev, build, looks = o.get("front_built_head"), o.get("desktop_build"), o.get("looks")
    if (shape(o) != "kinds" or not {"android", "desktop"}.issubset(kinds_of(o))
            or not prev or not head or not build or not looks or not build.get("folder") or not build.get("freeze")):
        return None
    last = looks[-1]
    if (last.get("head") != prev or build.get("head") != prev or last.get("freeze") != build["freeze"]
            or last.get("build") != build.get("identity") or critique.brief.failed(last) or critique.stale(o)):
        return None
    mine = critique.counted(o, o.get("critiques") or [], "desktop")
    if not critique.passed(mine, last.get("desktop_critique_head", prev), build["freeze"]):
        return None
    try:
        if specs.sh(["git", "merge-base", "--is-ancestor", prev, head], path).returncode:
            return None
        changed = oneshot_build.committed_changed(path, prev, head)
        if not changed or not all(f.startswith("android/") and "\ufffd" not in f for f in changed):
            return None
        # froze() stages the app at <store>/desktop/build-<id>/app.
        app = Path(build["folder"])
        source = oneshot_spec.within(app.parent.parent.parent, "build", f"r{last['round']}")
        names = _desktop_shots(o)
        if not source or not names or not all((p := oneshot_spec.within(source, name)) and p.is_file() for name in names):
            return None
        if not app.is_dir() or oneshot_desktop.altered(build):
            return None
        return build, last.get("proven") or [], source
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def built_front(path: Path, run, spec: dict, final: str) -> str:
    """The report met, the contract pinned, the adapter filled and still running the backend's tests, the gate
    green on a clean HEAD, every planned test passing, and the app shot with no high finding."""

    o = spec["oneshot"]
    debug_placement(spec, o)
    if why := oneshot_build.reported(spec, final) or _pinned(path, spec, o):
        return why
    slots = slots_for(None, path)
    gate, live, backend = slots.get("gate_cmd", "").strip(), slots.get("live_cmd", "").strip(), o["gate"]
    if why := oneshot_build.published(gate, backend):
        return why
    kinds = kinds_of(o)
    android, several = "android" in kinds, shape(o) == "kinds"
    # Several kinds' gate adds each kind's tests and build to the core's: at least one command for each kind.
    # Counted where the gate's check cuts it (`chained`): on Windows a `&&` inside a quoted argument is no command.
    tail_cmds = oneshot_build.commands(gate)[len(oneshot_build.commands(backend)):]
    if several and len(tail_cmds) < len(kinds):
        return (f"여러 종류의 `gate_cmd` 는 핵심 테스트 `{backend}` 뒤에 종류마다의 테스트와 빌드 명령을 ` && ` 로 "
                f"더한다 ({', '.join(KIND_NAMES[k] for k in kinds)}) — `{gate}`")
    if android:   # an app on a phone has no `live_cmd`: its block names the APKs the emulator installs
        phone = as_kind(spec, "android") if several else spec
        device = oneshot_device.declared(path, final, oneshot_device.reads_screen(phone), oneshot_device.suffix(o))
    # A PC app's block names the program its look starts, apart from the installer S8 attaches.
    # Its `checks` script each `look` check the backend review left for it, as a driver scenario.
    desktop = oneshot_desktop.declared(path, final) if "desktop" in kinds else None
    if desktop is not None and (why := oneshot_desktop.scripted(desktop["checks"], spec)):
        return why
    if "webapp" in kinds and not live:
        return "어댑터의 `live_cmd` 가 비었다 — 백엔드와 화면을 함께 띄우는 명령을 적는다"
    tail = " && ".join(c.strip() for c in tail_cmds if c.strip())
    retry = tail and _ui_retry_head(path, o)
    verdict, why = _front_gate(path, run, spec, "" if retry else backend, tail, retry)
    if why:
        return why
    if not retry or not o.get("front_backend_gate_head"):
        anchor = o["redesign_backend_gate"]["head"] if retry else verdict["head"]
        oneshot_spec.saved(spec["repo"], oneshot={"front_backend_gate_head": anchor, "redesign_backend_gate": None})
    if android and (why := oneshot_device.built(path, device)):
        return why
    store = oneshot_spec.store(spec["repo"])
    n = len(o.get("looks") or []) + 1
    stopped = lambda: run.halt.is_set() or runtime.stopping.is_set()   # noqa: E731
    shots = store.folder / "build" / f"r{n}"
    shutil.rmtree(shots, ignore_errors=True)
    findings, apks, proven = [], {}, []
    build = reuse = None
    if desktop is not None:
        reuse = _reusable_desktop(path, o, verdict["head"])
        if reuse:
            build, prior_checks, source = reuse
            launch = {k: v for k, v in desktop["run"].items() if k != "folder"}
            if (source.parent != shots.parent or desktop["checks"] != build.get("checks")
                    or desktop["installer"] != build.get("installer") or launch != build.get("launch")):
                reuse = None
        if reuse:
            try:
                shots.mkdir(parents=True, exist_ok=True)
                for name in _desktop_shots(o):
                    shutil.copyfile(source / name, shots / name)
            except OSError:
                reuse = None
        if not reuse:
            build, why = froze(path, spec, desktop, verdict["head"], run)
            if why:
                return why
    # The web app's environment, read once: the critic's words about these shots are masked with what it carried.
    env = oneshot_needs.gate_env(spec, None)
    MASKS[spec["repo"]] = (n, oneshot_needs.hidden(spec, env))
    for k in kinds:   # in the owner's order; a kind that fails sends the build back before the next is looked at
        if k == "desktop" and reuse:
            specs.note(run, f"PC 앱 빌드와 검증한 화면을 재사용한다 · {n}회차")
            proven = prior_checks
            findings.extend(f for f in o["looks"][-1]["findings"] if f.get("kind") == k)
            continue
        one = as_kind(spec, k) if several else spec
        specs.note(run, f"{'에뮬레이터에 앱을 설치해' if k == 'android' else '앱을 띄워'} 화면을 찍는다 · {n}회차"
                   + (f" · {KIND_NAMES[k]}" if several else ""))
        try:
            found = looked(path, k, one, live, device if k == "android" else None, shots / k if several else shots,
                           stopped, apks, build, env=env)
        except OSError as exc:
            if k != "android":
                raise
            return f"게이트 뒤의 APK 를 복사하지 못했다 — {exc}"
        if several:   # each kind shot apart, then side by side: screen ids are unique across kinds
            for picture in (shots / k).glob("*.png"):
                picture.replace(shots / picture.name)
            shutil.rmtree(shots / k, ignore_errors=True)
            found = [{**f, "kind": k} for f in found]
        findings += found
        if stopped() or any(f["severity"] == "high" for f in found):
            break
        if k == "desktop":   # its look passed: it ran every `look` owed check, each failure a high finding
            proven = [x["id"] for x in oneshot_desktop.looked_for(o)]
    if stopped():   # a look cut short passes nothing: the stage stays `build-front`, resumable
        return "화면 검사 중에 멈췄다 — [재개] 로 빌드부터 다시 검사한다"
    # The app ran the tree's code, `live_cmd` may build: what was shot must still be the HEAD the gate passed.
    if (now := oneshot_build.head(path)) != verdict["head"] or specs.dirty(path):
        return (f"앱을 띄워 찍는 동안 작업트리가 바뀌었다 — HEAD `{now[:12]}`, 게이트는 `{verdict['head'][:12]}`. "
                "`live_cmd` 와 앱은 추적하는 파일을 바꾸지 않는다")
    if seen := oneshot_owner_data.read(spec["repo"]):   # the build and the looks ran: judged before any save
        return seen
    # The critic reads which owed checks the PC app's passed look ran; a look that failed or never got there, none.
    looks = [*(o.get("looks") or []), {"round": n, "head": verdict["head"], "findings": findings,
                                       **({"build": build["identity"], "freeze": build["freeze"], "proven": proven,
                                           "proof": oneshot_desktop_look.PROOF} if build else {})}]
    if why := _look_failure(findings):
        oneshot_spec.saved(spec["repo"], oneshot={"looks": looks})
        return why
    # `working` names the critique before its worker starts: a server that dies in between leaves it for `recover`.
    # The fixes this turn was sent with are built now: a resumed build no longer carries them. A run this version
    # holds at the critique is saved stopped in the same write, so no poll sees it resumable.
    # `front_build` names this accepted build: a device round's pass counts only for the build it ran, so a rebuild
    # clears every earlier one, even of the same HEAD and the same APK digests.
    passed = {"stage": "critique", "front_built_head": verdict["head"],
              "front_build": uuid.uuid4().hex, "looks": looks,
              "attempts": 0, "working": "critique", "fix": None, **({"device": device, "apks": apks} if android else {})}
    if reuse:
        # The freeze stands on the new tree. Keep the critic's original HEAD as provenance.
        passed["desktop_build"] = dict(build, head=verdict["head"])
        looks[-1]["desktop_critique_head"] = o["looks"][-1].get("desktop_critique_head", o["front_built_head"])
    if oneshot_spec.held({**o, "stage": "critique"}):
        passed.update(working=None, stopped=oneshot_spec.kind_stop("critique"))
    oneshot_spec.saved(spec["repo"], oneshot=passed)
    specs.note(run, f"화면 빌드 통과 · {verdict['head'][:12]}")
    return ""


def froze(path: Path, spec: dict, desktop: dict, head: str, run) -> tuple[dict | None, str]:
    """The PC app's program, checked as the gate left it and frozen into staging the run owns: its identity is
    what every look launches. The build saved, or why there is none. An earlier frozen build is removed once
    this one is saved."""

    if why := oneshot_desktop.built(path, desktop):
        return None, why
    staging = oneshot_spec.store(spec["repo"]).folder / "desktop"
    into = staging / f"build-{time.time_ns()}"
    try:
        build = {**oneshot_desktop.frozen(path, desktop, into), "head": head, "checks": desktop["checks"],
                 "freeze": uuid.uuid4().hex}   # this freeze, even of the same files: clean critiques count from it
    except BaseException:
        shutil.rmtree(into, ignore_errors=True)
        raise
    if oneshot_build.head(path) != head or specs.dirty(path):
        shutil.rmtree(into, ignore_errors=True)
        return None, f"PC 앱 빌드를 얼리는 동안 작업트리가 바뀌었다 — 게이트는 `{head[:12]}` 를 통과했다"
    try:
        oneshot_spec.saved(spec["repo"], oneshot={"desktop_build": build})
    except BaseException:   # a save may fail after it wrote: the record, read back, says whether the copy is kept
        try:
            kept = (oneshot_spec.spec_of(spec["repo"])["oneshot"].get("desktop_build") or {}).get("folder")
        except Exception:
            kept = build["folder"]   # unread: kept, for the next frozen build to remove
        if kept != build["folder"]:
            shutil.rmtree(into, ignore_errors=True)
        raise
    for old in staging.iterdir():
        if old != into:
            shutil.rmtree(old, ignore_errors=True)
    specs.note(run, f"PC 앱 빌드 통과 · {head[:12]} · 빌드 {build['identity'][:12]} · 파일 {build['files']}개")
    return build, ""


def looked(path: Path, kind: str, spec: dict, live: str, device: dict | None, shots: Path, stopped,
           apks: dict, build: dict | None = None, *, env: dict | None = None) -> list[dict]:
    """One kind's look at the HEAD the gate passed, shot into `shots`: the web app served and shot in a browser,
    the Android app's APKs copied and installed on the run's emulator (`apks` gets the copies' digests), or the
    PC app's frozen `build` started on a private desktop."""

    o, store = spec["oneshot"], oneshot_spec.store(spec["repo"])
    # Each app runs with the owner's secrets (`env`, a `gate_env`), and its text the look keeps shows `[N1]`.
    hide = oneshot_needs.hidden(spec, env)
    if kind == "desktop":
        return oneshot_desktop_look.look(spec, build, shots, stopped, env=env, hide=hide)
    if kind != "android":
        return oneshot_look.look(path, live, o["front"], o["frequency"], o["inventory"], views(o["profile"]), shots,
                                 stopped, env=env, hide=hide)
    # The emulator installs copies, and their digests are what the phone round must install again.
    copies = store.folder / "apks" / f"look-{time.time_ns()}"
    try:
        apks.update(oneshot_device.frozen(path, device, copies))
        return oneshot_device.look(copies, device, spec, store.folder / "device", shots, stopped,
                                   given=oneshot_needs.given_in(spec, env), hide=hide)
    finally:
        shutil.rmtree(copies, ignore_errors=True)


oneshot_build.STAGES[STAGE] = (built_front, "gate", build_front_text, lambda repo: None)   # the critic follows (4c)
oneshot_build.GRANTS[STAGE] = lambda spec: True
oneshot_spec.TURNS.add(STAGE)


def generation(repo: str, o: dict) -> None:
    """A build an earlier version accepted, saved without a `front_build`, gets one at start-up, before the device
    rounds' own repairs read it: no earlier pass names it, so each due device round runs again, and its pass names
    this build."""

    if o.get("front_built_head") and not o.get("front_build"):
        oneshot_spec.saved(repo, oneshot={"front_build": uuid.uuid4().hex})


oneshot_spec.RECOVERS.insert(0, generation)   # first, whichever device module loaded before this one


def debug_placement(spec, o):
    if oneshot_dev_lock.has_dev_ui(spec):
        try:
            screens.debug_screen(o["front"]["screens"], o["frequency"])
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise oneshot_build.OwnerAction("승인한 화면에서 개발자 디버그 배치를 확인할 수 없습니다. "
                                           "화면 설계에서 설정 / 고급 화면에 배치한 뒤 다시 승인하세요.") from exc
