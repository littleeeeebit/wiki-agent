"""App launch and per-screen capture contract."""

import re
from pathlib import PureWindowsPath

MAX_ROUTES = 12
PROFILE_LIMITS = {"command": 800, "name": 80, "path": 200, "ready": 4000, "setup": 8000}
READY = PROFILE_LIMITS["ready"]
SETUP = PROFILE_LIMITS["setup"]
WIDTH = (160, 3840)
HEIGHT = (32, 2160)
SIZE_RANGE = f"[{WIDTH[0]}..{WIDTH[1]}, {HEIGHT[0]}..{HEIGHT[1]}]"


def profile_shape(value) -> dict:
    if not isinstance(value, dict):
        raise ValueError("화면 프로필은 객체다")
    errors: list[str] = []

    def field(obj, key, prefix="", optional=False):
        raw = obj.get(key, "")
        if optional and raw is None:
            return ""
        if not isinstance(raw, str):
            errors.append(f"{prefix}`{key}` 는 문자열이어야 한다")
            return ""
        limit = PROFILE_LIMITS[key]
        if len(raw) > limit:
            errors.append(f"{prefix}`{key}` 는 {len(raw)}자다 ({limit}자 이하로 줄여라)")
        if not optional and not raw.strip():
            errors.append(f"{prefix}`{key}` 는 비울 수 없다")
        if key == "command" and re.search(r"[\r\n]", raw):
            errors.append("`command` 는 개행 없는 한 줄이어야 한다")
        return raw.strip()

    command = field(value, "command")
    setup = field(value, "setup", optional=True)
    routes = value.get("routes")
    if not isinstance(routes, list) or not 1 <= len(routes) <= MAX_ROUTES:
        errors.append(f"`routes` 는 화면 1~{MAX_ROUTES}개의 목록이다")
    out, seen = [], set()
    for n, r in enumerate(routes if isinstance(routes, list) else [], 1):
        if not isinstance(r, dict):
            errors.append(f"{n}번째 화면은 `name` 과 `path` 를 가진 객체다")
            continue
        name = field(r, "name", f"{n}번째 화면의 ")
        label = " ".join(name[:PROFILE_LIMITS["name"]].splitlines())
        prefix = f"{n}번째 화면(`{label}`)의 " if label else f"{n}번째 화면의 "
        path = field(r, "path", prefix)
        if path and (not path.startswith("/") or path.startswith("//") or re.search(r"\s", path)):
            errors.append(f"{prefix}`path` 는 공백 없이 `/` 로 시작하는 앱 안의 경로다")
        ready = field(r, "ready", prefix, optional=True)
        if name and name in seen:
            errors.append(f"{prefix}`name` 이 두 번 나온다")
        if path and (path, ready) in seen:
            errors.append(f"{prefix}`path` 와 `ready` 조합이 두 번 나온다")
        seen |= {name, (path, ready)}
        size = r.get("size")
        if size is not None and not (isinstance(size, list) and len(size) == 2 and all(
                type(v) is int for v in size) and WIDTH[0] <= size[0] <= WIDTH[1] and HEIGHT[0] <= size[1] <= HEIGHT[1]):
            errors.append(f"{prefix}`size` 는 {SIZE_RANGE} 범위의 정수 두 개다")
        out.append({"name": name, "path": path, **({"ready": ready} if ready else {}), **({"size": size} if size else {})})
    seed = value.get("seed") or ""
    if not isinstance(seed, str) or seed and (not seed.endswith(".json") or PureWindowsPath(seed).anchor
                                              or ".." in PureWindowsPath(seed).parts or re.search(r"\s", seed)):
        # `\x.json` and `C:x.json` are not absolute to `Path`, yet each leaves the worktree once joined to it
        errors.append("`seed` 는 저장소 안의 `.json` 파일 경로이거나 비어 있다")
    if errors:
        raise ValueError("\n".join(errors))
    note = value.get("note")
    return {"command": command, "seed": seed, "routes": out, **({"setup": setup} if setup else {}),
            "note": note.strip() if isinstance(note, str) else ""}


PROFILE_PROMPT = (
    "Propose how this repository's web frontend is started for screenshots, and which screens it has. Read the "
    "package manifests, the dev or preview scripts, the router and the README; do not run anything.\n\n"
    f"Use a single line without newlines for `command` (maximum {PROFILE_LIMITS['command']} characters). "
    "The server runs `command` from the repository root in PowerShell on Windows. It must start the app so that it "
    "binds to 127.0.0.1 on the port given in the environment variable `PORT` (`$env:PORT`) and answers `GET /` with 200, "
    "for example Vite's dev script given the flags --host 127.0.0.1 --port $env:PORT --strictPort. Install steps do not belong in "
    "it: the worktree takes the checkout's installed node_modules.\n\n"
    "The screens are judged as a person sees them in use, so they are shot with data. The app starts on an empty "
    "data folder (`$env:APP_DATA_DIR`). Prefer the command that serves the app's real API, with the project's own "
    "stand-ins for outside services when it has them, over a frontend dev server whose API calls answer nothing. "
    "When the repository keeps a JSON list of `{\"method\", \"path\", \"body\"}` requests that fill the app (an e2e "
    "seed, for instance), name its repository path in `seed`: it is sent to the app after every start. Otherwise "
    "leave `seed` empty. When provided, use a relative .json path without whitespace or parent traversal.\n\n"
    f"Optional `setup` (up to {SETUP} characters) is an async JavaScript function body run once per app start "
    "after seed on / in a separate page. Create missing data (sample uploads, entities, keys) here through the "
    "app API or forms using real test fixtures. Await persistence on the server. Browser storage is isolated. "
    "Never duplicate this work in `ready`. Both scripts have $ui.sleep(ms), $ui.waitFor(fn, ms=15000, step=100) "
    "for sync or async polling until truthy, $ui.json(url, opts) for fetch, $ui.byText(selector, text) for exact "
    "trimmed text, $ui.clickText(selector, text, ms=15000) and $ui.setValue(el, value).\n\n"
    f"List 1 to {MAX_ROUTES} routes. Use unique nonempty names and unique (path, ready) pairs. "
    f"Character limits: `name` {PROFILE_LIMITS['name']}, `path` {PROFILE_LIMITS['path']} (start with /, "
    f"no leading // or whitespace), `ready` {READY}. Optional `size` is two integers {SIZE_RANGE}. "
    "Give each screen a person actually uses a short plain `name` and the "
    "`path` it is served at on that port (`/`, `/settings`, `/other.html` for another page of the build). A route "
    "that needs an id takes one the seed or setup makes, or one that the app shows with no data of its own. A screen a path "
    "alone does not open is still listed: a panel or dialog opened by a button, or a window its host fills by "
    "calling a function on the page (a companion or overlay window, which the host feeds through something like "
    "`window.report(...)`). Give it `ready`: the body of an async JavaScript function the shooter runs in the page "
    "after it loads, which clicks or calls what a person or the host would, using the page's own labels, test ids "
    "or the function the host calls, with sample values taken from the repository's tests. A page that talks to a "
    "desktop host usually falls back to HTTP in a browser: read its client before leaving it out. Leave a screen out "
    "only when no script can bring it up, and say why in `note`.\n\n"
    "Even a direct route needs `ready` if it loads data asynchronously. Await the visible, usable controls "
    "or populated content that confirms loading finished, not a timer or network silence.\n\n"
    "Each shot opens a fresh page in any order. Keep `ready` short and repeatable, only navigating, opening "
    "panels, supplying host state and waiting for content. "
    "A window whose host gives it "
    "a fixed size (a subtitle band, a popup) takes `size`, `[width, height]` in CSS pixels as the host sets it, read "
    "from the host's code or the test sample; any other screen leaves it out and is shot at several widths.\n\n"
    "Before the person picks, the server starts the app with your command, seed and setup and shoots every screen once with "
    "its script, showing each picture or the error it met. So `note` does not repeat that nothing was run: it says "
    "only what is still unsettled for a person (a screen left out and why), in at most three short sentences.\n\n"
    "End with a fenced block labelled `ui-profile`:\n\n"
    '```ui-profile\n{"command": "...", "seed": "path/to/seed.json or empty", "setup": "", "routes": [{"name": "...", "path": '
    '"/"}, {"name": "...", "path": "/", "ready": "document.querySelector(\'[aria-label=Summary]\').click()"}, '
    '{"name": "...", "path": "/band.html", "ready": "window.report({...})", "size": [800, 64]}], '
    '"note": "what is still unsettled, or empty"}\n```'
)
