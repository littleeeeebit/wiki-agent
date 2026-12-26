"""connect — attaching a repository to the wiki, and knowing whether it is.

A repository is connected when its `.wiki/adapter.toml` has its required slot,
the hosts' user-level hooks call this hub, no per-project install of the old
kind is left beside them, Codex trusts the hooks, and a real session of each
host got the injection. The cheap items are read on every listing; the
expensive two — the sessions and Codex's trust — are read from the record the
last `[연결]` or `[다시 시험]` left in `raw/connect/<repo>.json`. A repository
outside the workspace is one `[폴더 찾기]` picked; its record keeps the `path`.

`[연결]` moves the installed hosts' wiring to this hub first when it is elsewhere
(asked, with every line shown), writes the adapter into the original checkout
— one of the two writes the server makes there — takes the old per-project
hooks out, and tests the installed hosts declared by the adapter. With a
survey chosen in its confirmation, `survey` goes on from there. After the survey's pull request merges, `handover` takes the original's
uncommitted adapter out of the way of the fast-forward that brings the merged
one.

What reaches the screen is read by a person and stays Korean.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import apply
import setup_agents
from agent import cli_command, pin_servers, server_epoch, servers_retired
from common import codex_cli, indexes, process, shell, swap
from common.paths import PACKAGED, RAW
from common.host import conda_exe, environment, skill_config
from workspace import base_branch

from . import channels, powershell, release_detect, runtime, specs, update, work
from .adapter_file import adapter_text  # noqa: F401 — its callers name it `connect.adapter_text`

RECORDS = RAW / "connect"
PROBES = RECORDS / "probe"
HOSTS = ("claude", "codex")
LABEL = {"claude": "Claude", "codex": "Codex"}
ADAPTER = ".wiki/adapter.toml"
OPTIONAL = specs.SLOTS[1:]     # every slot `[연결]` writes but the gate
PROBE_SECONDS = 240
RETRY = 60.0     # seconds between two handovers of one repository, from the listing

# What the hooks themselves write into a target's `.wiki/` — `sync`, the
# trajectory, the team installer. Not the server's writes, and not a person's
# uncommitted work a handover must stop for.
GENERATED = {*indexes.HOOK_FILES, ".wiki/trajectory.jsonl", ".wiki/installed-agents.json"}

router = APIRouter()
_records = threading.RLock()
_moving = threading.Lock()     # one hub move at a time
_probing: set[str] = set()


# -- The record ---------------------------------------------------------------

def record(name: str) -> dict:
    try:
        saved = json.loads((RECORDS / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def keep(name: str, replace: bool = False, **fields) -> dict:
    """Merged into the record (or, with `replace`, the whole of it) and swapped
    in whole. Every change is told to the screens: a test that ends in the
    background changes a row."""

    with _records:
        now = fields if replace else {**record(name), **fields}
        file = RECORDS / f"{name}.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        temporary.write_text(json.dumps(now, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        swap(temporary, file)
    work.feed.put({"kind": "connect", "repo": name})
    return now


ID = "wiki-agent-id"   # in the checkout's own Git directory: it moves with the repository, not its folder


def identity(path: Path, make: bool = False) -> str:
    """The token `[폴더 찾기]` left in `path`'s Git directory; with `make`, one is left if none is."""

    where = indexes.git_dir(path)
    if where is None:
        return ""
    try:
        return (where / ID).read_text(encoding="utf-8").strip()
    except OSError:
        if not make:
            return ""
    token = secrets.token_hex(16)
    (where / ID).write_text(token + "\n", encoding="utf-8")
    return token


def added(name: str) -> Path | None:
    """The folder `[폴더 찾기]` picked for `name`, while the repository there is the one picked
    (its `identity`). A moved or replaced one names nothing until it is picked again."""

    saved, token = record(name).get("path"), record(name).get("id")
    path = Path(saved) if isinstance(saved, str) and saved else None
    return path if path and token and path.name == name and identity(path) == token else None


def added_names() -> list[str]:
    return [file.stem for file in RECORDS.glob("*.json") if added(file.stem)]


def registered(name: str) -> bool:
    return bool(record(name).get("id"))


# The OS's own folder dialog, in a process of its own: Tk opens windows only on a main thread (macOS).
TK = """import sys
try:
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
except Exception:
    sys.exit(3)
root.withdraw()
root.attributes("-topmost", True)
print(filedialog.askdirectory(parent=root, title=sys.argv[1], mustexist=True) or "")
"""
CLOSED = "\0"   # the dialog opened and the person closed it


def pick_folder(title: str = "연결할 저장소 폴더") -> str | None:
    """A folder the person picked on this machine, `CLOSED`, or None where no dialog opens."""

    if sys.platform == "win32":
        title = title.replace("'", "''")
        argv = [*shell.terminal(), "-STA", "-NoProfile", "-Command",
                shell.resolve("folder-dialog", form="ps5", title=title)]
    elif sys.platform == "darwin":
        argv = ["osascript", "-e", f'POSIX path of (choose folder with prompt "{title}")']
    elif sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return None
    elif sys.platform.startswith("linux") and shutil.which("zenity"):
        argv = ["zenity", "--file-selection", "--directory", f"--title={title}"]
    else:
        argv = [sys.executable, "-c", TK, title]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=15 * 60,
                              **process.background_options())
    except (OSError, subprocess.TimeoutExpired):
        return None
    if not done.returncode:
        return done.stdout.strip() or CLOSED   # Tk prints nothing when closed
    # Closed is osascript's -128 and zenity's 1; any other ending never showed a dialog.
    closed = "(-128)" in done.stderr if argv[0] == "osascript" else \
        argv[0] == "zenity" and done.returncode == 1 and "display" not in done.stderr
    return CLOSED if closed else None


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- The state ------------------------------------------------------------------

def adapter_of(path: Path) -> tuple[dict | None, str]:
    """The adapter's table, `None` when there is none, and why it cannot be read."""

    file = path / ADAPTER
    if not file.is_file():
        return None, ""
    try:
        return tomllib.loads(file.read_text(encoding="utf-8")), ""
    except (OSError, ValueError) as exc:
        return {}, f"adapter 를 못 읽는다 — {exc}"


def tracked(path: Path, rel: str = ADAPTER) -> bool:
    return specs.sh(["git", "ls-files", "--error-unmatch", "--", rel], path).returncode == 0


def leftover(path: Path, host: str) -> list[str]:
    """What `apply.unwire` would take out of this checkout's own settings."""

    return apply.unwire(apply.read_json(path / setup_agents.SETTINGS[host]))


def users() -> dict[str, bool]:
    """Does each host's user level call this hub's `hook.py`? Read once per listing."""

    return {host: apply.user_wired(host) for host in HOSTS}


def hosts(data: dict | None = None) -> list[str]:
    """The adapter's hosts available on this PC, or all installed hosts."""
    declared = (data or {}).get("agents", list(HOSTS))
    if not isinstance(declared, list):
        declared = list(HOSTS)
    return apply.available_agents([host for host in HOSTS if host in declared])


def status(path: Path, wired: dict[str, bool] | None = None) -> dict:
    """`{state, missing, notes}`. `일부` names every item that is missing; a
    note is something to see that does not make it partial."""

    data, broken = adapter_of(path)
    powershell = shell.status()
    if data is None:
        return {"state": "미연결", "missing": [], "notes": [], "probing": path.name in _probing,
                "powershell": powershell}
    wired = users() if wired is None else wired
    rec = record(path.name)
    table = data.get("slots", {})
    if not isinstance(table, dict):   # a `slots` of another shape: this checkout's finding, never the listing's stop
        broken, table = broken or "adapter 의 slots 가 표가 아니다", {}
    slots = {k: str(v).strip() for k, v in table.items()}
    agents = hosts(data)
    missing, notes = [], release_detect.notes(path)
    if broken:
        missing.append(broken)
    elif not slots.get("gate_cmd"):
        missing.append("gate_cmd 빈 칸")
    empty = [k for k in OPTIONAL if not slots.get(k)]
    if empty:
        notes.append("채워야 함 — " + ", ".join(empty))
    if not agents:
        missing.append("이 프로젝트에 사용할 Claude Code 또는 Codex CLI를 PATH에서 찾지 못했다")
    for host in agents:
        if not wired.get(host):
            missing.append(f"사용자 단위 hook 없음 ({LABEL[host]})")
        try:   # hooks of another shape (an array of them, a string) are as unreadable as broken JSON
            old = leftover(path, host)
        except (OSError, ValueError, AttributeError, TypeError):
            old = ["읽지 못함"]
        if old:
            missing.append(f"옛 hook 남음 ({LABEL[host]})")
        tried = (rec.get("probe") or {}).get(host)
        if not tried:
            missing.append(f"{LABEL[host]} 시험 안 함")
        elif not tried.get("ok"):
            missing.append(f"{LABEL[host]} 시험 실패")
    if "codex" in agents and rec.get("trust") is not True:
        missing.append("Codex 신뢰 대기" if rec.get("trust") is False else "Codex 신뢰 미확인")
    handed = rec.get("handover") or {}
    if handed.get("state") == "대기":
        missing.append(f"adapter 반영 대기 — {handed.get('reason', '')}")
    elif not rec.get("survey") and not tracked(path) \
            and git(path, "check-ignore", "-q", "--", ADAPTER).returncode:   # an ignored one is local by choice
        notes.append("adapter 커밋 안 됨")
    return {"state": "일부" if missing else "연결 완료", "missing": missing, "notes": notes,
            "probing": path.name in _probing, "survey": rec.get("survey"), "powershell": powershell}


# -- The session test ---------------------------------------------------------

def spawn(args: list[str], cwd: Path, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """The one place a host CLI is started for a test. A test stands in here."""

    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)


def cheapest() -> str:
    """The Codex model a one-word test runs on.

    ponytail: by name — a `mini` model, else Codex's default. The model list
    carries no price; read one if it ever does."""

    models = channels.codex_models()
    chosen = next((m for m in models if "mini" in m["id"]), None) \
        or next((m for m in models if m.get("is_default")), models[0])
    return chosen["id"].removeprefix("codex:")


def command(host: str) -> list[str]:
    if host == "claude":
        return [*cli_command("claude"), "-p", "--model", "haiku", "--disable-slash-commands", "Reply OK"]
    cli = cli_command("codex")
    return [*cli, "exec", "--model", cheapest(), *codex_cli.capabilities(cli).exec_options("low"), "Reply OK"]


def _probe_failure(host: str, done: subprocess.CompletedProcess) -> str:
    detail = specs.said(done)
    if host == "codex" and codex_cli.is_option_error(f"{done.stderr or ''}\n{done.stdout or ''}"):
        codex_cli.invalidate()
    return detail


def probe(path: Path, host: str) -> dict:
    """One real session of `host` in `path`, one turn. It passes when the
    session's own SessionStart hook injected: `hook.py`, started by the CLI
    and inheriting `WIKI_PROBE`, leaves a line saying so in this hub."""

    nonce = secrets.token_hex(8)
    trail = PROBES / f"{nonce}.jsonl"
    detail = ""
    try:
        env = environment({"WIKI_PROBE": nonce, "WIKI_PROBE_ROOT": str(PROBES.resolve())})
        args = command(host)
        if host == "codex":
            skills = skill_config(path, env)
            if skills:
                args = [*args[:-1], "-c", skills, args[-1]]
        # Preparing the command may take long (the model list, the skills): a shutdown meanwhile, or a lifespan
        # ended under a background test, starts no CLI, which no shutdown would end.
        if runtime.stopping.is_set() or servers_retired():
            raise RuntimeError("서버가 꺼지는 중이라 시험을 시작하지 않는다")
        done = spawn(args, path, env, PROBE_SECONDS)
        if done.returncode:
            detail = _probe_failure(host, done)
    except Exception as exc:  # noqa: BLE001 — a CLI that would not start is a failed test
        detail = f"{type(exc).__name__}: {exc}"
    try:
        lines = [json.loads(line) for line in trail.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        lines = []
    trail.unlink(missing_ok=True)
    start = [line for line in lines if line.get("event") == "SessionStart"]
    ok = any(line.get("injected") for line in start)
    if not ok and not detail:
        detail = "SessionStart 가 주입하지 않았다" if start else "위키 hook 이 불리지 않았다"
    return {"ok": ok, "ts": time.time(), "detail": detail,
            "chars": max((line.get("chars", 0) for line in start), default=0)}


def trusted(python: str) -> bool:
    """Does every Codex home trust every hook this install writes? `ValueError` when one did not answer:
    unanswered is not untrusted, and read so it asked the owner to move wiring that needed nothing."""

    try:
        for file in apply.user_files("codex"):
            if not setup_agents.codex_trusted(setup_agents.codex_hooks(file.parent, False, python), python):
                return False
        return True
    except Exception as exc:  # noqa: BLE001 — whatever stopped Codex from answering is the reason shown
        raise ValueError(f"Codex 신뢰를 확인하지 못했다 — {exc}") from exc


def examine(path: Path, then=None, wait: bool = False) -> bool:
    """Available hosts' tests and Codex's trust, on their own thread or, with `wait`, on
    this one; `False` when one already runs for this repository. `then` runs after, on success or not."""

    name = path.name
    with _records:
        if name in _probing:
            return False
        _probing.add(name)

    epoch = server_epoch()
    # A shutdown meanwhile retires these tests, from the moment it sets the stop flag (it waits on installers
    # before the epoch moves): nothing further starts — no next host, no trust check, no `then`, which may
    # prepare a survey — and what they found is not kept.
    gone = lambda: runtime.stopping.is_set() or server_epoch() != epoch  # noqa: E731

    def run() -> None:
        try:
            data, _ = adapter_of(path)
            agents, results = hosts(data), {}
            for host in agents:
                if gone():
                    return
                results[host] = probe(path, host)
            if gone():
                return
            try:
                trust = trusted(interpreter(data)) if "codex" in agents else None
            except ValueError:   # unanswered trust shows as missing; the next probe asks again
                trust = False
            if gone():
                return
            keep(name, probe=results, trust=trust)
        finally:
            with _records:
                _probing.discard(name)
            work.feed.put({"kind": "connect", "repo": name})
        if then and not gone():
            then()

    def kept() -> None:   # outside every shutdown join: kept to this lifespan, it starts no Codex after it
        with pin_servers(epoch):
            run()

    if wait:
        run()
        return True
    try:
        threading.Thread(target=kept, daemon=True).start()
    except BaseException:   # a worker that never started must not hold the repository's slot for good
        with _records:
            _probing.discard(name)
        raise
    return True


# -- Moving the machine to this hub -------------------------------------------

def interpreter(data: dict | None = None) -> str:
    """The hooks' interpreter as installed: the one the user-level commands
    already name, so a server started under another Python does not read as
    a hub that has to move."""

    if PACKAGED:
        return sys.executable
    for host in hosts(data):
        for file in apply.user_files(host):
            try:
                groups = (apply.read_json(file).get("hooks") or {}).values()
            except (OSError, ValueError):
                continue
            for group in (g for gs in groups for g in gs):
                for hook in group.get("hooks", []):
                    command_text = str(hook.get("command", ""))
                    found = re.match(r'(?:&\s*)?"([^"]+)"', command_text)
                    if apply.dispatches(command_text) and found and Path(found[1]).is_file():
                        return found[1]
    return sys.executable


def _snapshot(data: dict | None = None) -> tuple[dict, list, list, str]:
    """`hub()`'s answer with the plan, links and interpreter it was read
    from, so `move` writes the very thing whose digest it checked."""

    python = interpreter(data)
    agents = hosts(data)
    try:
        if not agents:
            raise ValueError("Claude Code 또는 Codex CLI를 설치하고 새 터미널에서 앱을 실행하세요.")
        plan = setup_agents.plan_global("both" if len(agents) == 2 else agents[0], [], python)
        found = setup_agents.skill_links() if "claude" in agents else []
        lines = [{"file": str(path), "change": change} for path, _s, changes in plan for change in changes]
        codex = any(Path(line["file"]).name == "hooks.json" for line in lines)
        trust = "codex" in agents and (codex or not trusted(python))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return ({"needed": True, "refused": str(exc), "agents": agents,
                 "lines": [], "links": [], "trust": False, "homes": [], "python": python, "digest": ""},
                [], [], python)
    links = [{"link": str(link), "from": str(old), "to": str(new) if new else None} for link, old, new in found]
    # The Codex homes the trust is recorded in, read once: `move` writes to this list, never to a second read.
    homes = [str(file.parent) for file in apply.user_files("codex")] if trust else []
    shown = {"agents": agents, "lines": lines, "links": links, "trust": trust, "homes": homes, "python": python}
    # The digest binds what is written, not only its labels: a line names a hook, never its command, and the same
    # labels under another interpreter write other commands. So it also covers each file's whole new content.
    files = [[str(path), settings] for path, settings, changes in plan if changes]
    sealed = json.dumps({**shown, "files": files}, sort_keys=True, ensure_ascii=False, default=str).encode()
    return ({"needed": bool(lines or any(link["to"] for link in links) or trust), "refused": "", **shown,
             "digest": digest(sealed)}, plan, found, python)


def hub(data: dict | None = None) -> dict:
    """What moving the machine's wiring to this hub changes, every line of
    it, and a digest of exactly that list. `needed` is false when nothing."""

    return _snapshot(data)[0]


def move(confirmed: str, data: dict | None = None, done: list[str] | None = None) -> dict:
    """Write what `hub()` showed, only if it is still exactly that. Every
    repository's test was of the old wiring, so the records drop them.
    `done` collects each step as it lands, so a failure partway says how far."""

    done = [] if done is None else done
    with _moving:
        now, plan, found, python = _snapshot(data)
        if now["refused"]:
            raise HTTPException(409, f"허브를 옮길 수 없다 — {now['refused']}")
        if now["digest"] != confirmed:
            raise HTTPException(409, "확인한 뒤에 바뀔 줄이 달라졌다. 다시 확인한다")
        if runtime.stopping.is_set():   # the snapshot may have taken minutes: a server going down writes nothing
            raise HTTPException(409, "서버가 꺼지는 중이라 배선을 쓰지 않는다")
        stopped = runtime.stopping.is_set

        def halt():   # a server going down starts no further write
            if stopped():
                raise RuntimeError("서버가 꺼지는 중이라 남은 배선 쓰기를 멈췄다")

        try:
            for step in plan:
                halt()
                setup_agents.write_plan([step], stopped)
                done += [str(step[0])] if step[2] else []
            for link, old, new in (found_link for found_link in found if found_link[2]):
                halt()
                setup_agents.relink(link, new, old)   # only the link the owner saw: one pointing elsewhere is refused
                done.append(f"{link} → {new}")
            for home in now["homes"]:
                halt()
                hooks = setup_agents.codex_hooks(Path(home), True, python, stopped)
                # Trust is confirmed only by Codex listing every wiki hook trusted. Anything less (hooks switched
                # off, a home Codex does not read) is a refusal, never a move that is done.
                if not setup_agents.codex_trusted(hooks, python):
                    raise ValueError(f"{home}: Codex 가 이 허브의 위키 훅을 모두 신뢰로 보여 주지 않았다 "
                                     f"(신뢰 {sum(h['trustStatus'] == 'trusted' for h in hooks)}개 / "
                                     f"필요 {len(setup_agents.codex_mine(python))}개)")
                done.append(f"{home}: Codex 신뢰 확인")
        except BaseException as exc:   # a move cut partway changed the wiring too: its error stays the one raised
            for note in _forget_old_wiring():
                exc.add_note(note)
            raise
        _forget_old_wiring()   # ponytail: a record that will not clear after a whole move is skipped, not reported
        return now


def _forget_old_wiring() -> list[str]:
    """Drop the routine read's last check and every repository's test of the wiring. Each record is tried on its
    own, so one that cannot be cleared stops none of the others; it comes back named instead of raising."""

    from . import wiring
    wiring.forget_hub()
    kept = []
    for file in RECORDS.glob("*.json"):
        try:
            keep(file.stem, probe={}, trust=None)
        except (OSError, ValueError) as exc:   # a locked or broken record
            kept.append(f"{file.stem} 의 옛 배선 시험 결과를 지우지 못했다 — {exc}")
    return kept


# -- Connecting ----------------------------------------------------------------------

def conda_python(path: Path) -> str:
    """`python` in the conda environment the README activates, when this machine
    has it. A bare `python` is the server's own, without the project's packages:
    ai-companion-voice-agent's final gate ended 4 on 88 collection errors."""

    try:
        named = re.search(r"conda activate ([\w.-]+)", (path / "README.md").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""
    conda = conda_exe()
    if not named or not conda or not (Path(conda).parents[1] / "envs" / named[1]).is_dir():
        return ""
    return f'"{conda}" run --no-capture-output -n {named[1]} python'


def guess(path: Path) -> dict[str, str]:
    """The slots, as far as the repository's files say. The first match wins."""

    gate = ""
    if any((path / name).is_file() for name in ("pyproject.toml", "setup.cfg", "pytest.ini")):
        gate = f"{conda_python(path) or 'python'} -m pytest"
    else:
        try:
            scripts = json.loads((path / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
        except (OSError, ValueError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict) and scripts.get("test"):
            gate = "npm test"
        elif (path / "Cargo.toml").is_file():
            gate = "cargo test"
        elif (path / "go.mod").is_file():
            gate = "go test ./..."
    return {"gate_cmd": gate, "review_dir": "artifacts/review", "scratch_dirs": "artifacts/",
            "live_cmd": "", "server_stop": ""}


def write_adapter(path: Path) -> bool:
    """The adapter, into the original checkout, unless one is there. Its
    hash goes in the record: that is how a handover later tells the copy it
    wrote from one a person changed."""

    file = path / ADAPTER
    if file.exists():
        return False
    text = adapter_text(guess(path))
    file.parent.mkdir(exist_ok=True)
    with open(file, "x", encoding="utf-8", newline="\n") as fh:   # never over one made meanwhile
        fh.write(text)
    keep(path.name, hash=digest(text.encode("utf-8")), adapter=text, written=time.time(), handover=None)
    return True


def unwire(path: Path, write: bool = True) -> list[str]:
    """The old per-project hooks out, the deny rules kept where the host
    enforces them — what `setup_agents --global --project` does."""

    plan = pending(path)
    for file, settings, changes in plan:
        if changes and write:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(settled(settings), encoding="utf-8", newline="\n")
    return [f"{file}: {change}" for file, _settings, changes in plan for change in changes]


def pending(path: Path) -> list[tuple[Path, dict, list[str]]]:
    """Each host's project settings with what `unwire` changes in them, all read before any is written."""

    plan = []
    for host in hosts(adapter_of(path)[0]):
        file = path / setup_agents.SETTINGS[host]
        if file.exists() or host == "claude":
            settings = apply.read_json(file)
            plan.append((file, settings, rewired(settings, host)))
    return plan


def rewired(settings: dict, host: str) -> list[str]:
    """What `unwire` changes in one host's settings, in place."""
    return apply.unwire(settings) + (apply.keep_denies(settings) if host == "claude" else [])


def settled(settings: dict) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def repo_of(name: str) -> Path:
    path = channels.repo_for(name)
    if path is None:
        raise HTTPException(404, "그런 저장소가 없다")
    return path


# -- Handover ---------------------------------------------------------------------

def git(path: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return specs.sh(["git", *args], path, timeout)


def same_repository(remote: str, pr_url: str) -> bool:
    """`owner/name` of a remote URL against the one a pull request's URL names."""

    def name(url: str) -> str:
        found = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?(?:/pull/\d+)?/?$", url.strip())
        return f"{found[1]}/{found[2]}".lower() if found else ""

    return bool(name(remote)) and name(remote) == name(pr_url)


def handover(repo: Path, n: int, due=None) -> dict:
    """`_handover`, one at a time per repository: a listing's retry and merge cleanup may walk it together, and
    the second would move an adapter the first already moved. The busy one stops as one waiting, without a record
    (`skipped`). `due`, read under the claim, gives the PR to hand over, or `None` when there is none any more."""

    with _handing_lock:
        if repo.name in _handing:
            return {"ok": False, "reason": "다른 요청이 이 저장소의 adapter 를 넘기는 중이다", "skipped": True}
        _handing.add(repo.name)
    try:
        if due is not None and (n := due()) is None:
            return {"ok": False, "reason": "넘길 것이 남지 않았다", "skipped": True}
        return _handover(repo, n)
    finally:
        with _handing_lock:
            _handing.discard(repo.name)


_handing: set[str] = set()
_handing_lock = threading.Lock()


def _handover(repo: Path, n: int) -> dict:
    """The original's uncommitted adapter, handed over to the merged one.

    The six steps of the plan. The copy checked is the copy moved — moved,
    not copied, into `.git/wiki-connect/` — and it stays there until the
    merged adapter is in place. Any step that does not hold stops, restores
    the copy only into an empty place, and leaves the repository waiting on
    the handover, which the listing retries. `{ok, reason}`; `ok` is false
    when it stopped."""

    rec = record(repo.name)
    file = repo / ADAPTER
    moved: Path | None = None

    def wait(reason: str) -> dict:
        left = ""
        if moved is not None:
            if not file.exists():
                os.replace(moved, file)
            else:
                left = str(moved)
                reason += f" — 옮긴 사본: {left}"
        keep(repo.name, handover={"pr": n, "state": "대기", "reason": reason, "left": left, "ts": time.time()})
        return {"ok": False, "reason": reason}

    try:
        view = json.loads(specs.sh(["gh", "pr", "view", str(n), "--json", "baseRefName,mergeCommit,url"],
                                   repo, 60).stdout)
        base, url = view["baseRefName"], view["url"]
    except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired):
        return wait("PR 을 읽지 못했다")
    # 1. Where the original stands.
    on = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if on not in {base, base_branch(repo, base)}:
        return wait(f"원본이 `{base}` 가 아니라 `{on}` 에 있다")
    upstream = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", f"{on}@{{upstream}}").stdout.strip()
    remote = upstream.split("/", 1)[0] if "/" in upstream else ""
    address = git(repo, "config", "--get", f"remote.{remote}.url").stdout.strip() if remote else ""
    if upstream.removeprefix(remote + "/") != base or not same_repository(address, url):
        return wait(f"`{base}` 의 upstream 이 PR 이 머지된 저장소가 아니다")
    dirty = specs.status(repo, "--untracked-files=all")
    others = [line for line in dirty.stdout.splitlines() if line[3:].strip('"') not in {ADAPTER, *GENERATED}]
    if others:
        return wait("adapter 말고도 커밋 안 된 변경이 있다")
    # 2. A copy an earlier handover left is not walked over.
    box = Path(git(repo, "rev-parse", "--absolute-git-dir").stdout.strip()) / "wiki-connect"
    left = sorted(box.iterdir()) if box.is_dir() else []
    if left:
        return wait(f"앞선 넘기기의 사본이 남음 — {left[0]}")
    if file.exists() and not tracked(repo):
        box.mkdir(parents=True, exist_ok=True)
        moved = box / f"{time.time_ns()}-adapter.toml"
        os.replace(file, moved)
        # 3. The copy moved is the copy `[연결]` wrote, or a person's.
        if digest(moved.read_bytes()) != rec.get("hash"):
            diff = "\n".join(difflib.unified_diff((rec.get("adapter") or "").splitlines(),
                                                  moved.read_text(encoding="utf-8").splitlines(),
                                                  "연결이 쓴 것", "원본의 사본", lineterm=""))
            return wait(f"원본의 adapter 가 연결 뒤에 바뀌었다\n{diff}")
    # 4. The merge has reached the remote's base.
    fetched = git(repo, "fetch", remote, f"+refs/heads/{base}:refs/remotes/{remote}/{base}", timeout=120)
    commit = (view.get("mergeCommit") or {}).get("oid") or ""
    if not commit:
        return wait("머지 커밋을 아직 모른다")
    if fetched.returncode or git(repo, "merge-base", "--is-ancestor", commit, f"{remote}/{base}").returncode:
        return wait("머지가 아직 원격에 닿지 않았다")
    # 5. Only a fast-forward; git refuses to overwrite an untracked file. The maintenance clone goes only as far
    # as the main app came up on (`update.capped`): until that holds the merge, the handover waits.
    try:   # after the move: any failure here must still put the adapter back (`wait`)
        target = update.capped(repo, f"{remote}/{base}")
        short = target is not None and (not target or git(repo, "merge-base", "--is-ancestor", commit, target).returncode)
    except Exception as exc:   # noqa: BLE001 -- a bad record or a git timeout alike
        return wait(f"메인 앱이 뜬 main 을 읽지 못했다 — {exc}")
    if short:
        return wait("메인 앱이 이 머지를 담은 main 으로 아직 뜨지 않았다")
    ff_target = target or f"{remote}/{base}"
    specs.prepare_ff(repo, ff_target)
    forward = git(repo, "merge", "--ff-only", ff_target)
    if forward.returncode:
        return wait(f"fast-forward 하지 못했다 — {specs.said(forward)}")
    # 6. What came is the merged adapter.
    shown = git(repo, "show", f"{commit}:{ADAPTER}")
    if git(repo, "merge-base", "--is-ancestor", commit, "HEAD").returncode or not tracked(repo) \
            or shown.returncode or file.read_text(encoding="utf-8") != shown.stdout:
        return wait("넘긴 뒤의 adapter 가 머지된 것과 다르다")
    if moved is not None:
        moved.unlink()
    keep(repo.name, handover={"pr": n, "state": "완료", "reason": "", "left": "", "ts": time.time()})
    return {"ok": True, "reason": f"adapter 를 넘기고 원본을 `{remote}/{base}` 로 앞으로 옮겼다"}


def retried(path: Path) -> bool:
    """A handover left waiting is walked again from its first step when the
    list is read, once a minute at most. Whether it was."""

    def due() -> int | None:   # the waiting record's PR, read again under the claim: cleanup may have finished it
        handed = record(path.name).get("handover") or {}
        return handed["pr"] if handed.get("state") == "대기" and time.time() - handed.get("ts", 0) >= RETRY else None

    return due() is not None and not handover(path, 0, due).get("skipped")


# -- The screen ---------------------------------------------------------------------

def rows() -> list[dict]:
    found = channels.projects()
    again = [retried(Path(row["path"])) for row in found if row["state"] != "미연결"]
    return channels.projects() if any(again) else found


class Connect(BaseModel):
    hub: str = ""        # the digest of the hub move the person confirmed
    survey: bool = False # the person saw the estimate and said yes


class SurveySettings(BaseModel):
    survey: bool
    survey_tokens: int
    survey_minutes: int
    survey_model: str = "opus"
    survey_effort: str = ""


@router.get("/api/connect")
def listing() -> dict:
    from . import survey, wiring

    now = wiring.hub_seen()   # never a wait on Codex
    # The settings modal's hub line: whether this machine's wiring points here yet.
    return {"rows": rows(), "settings": survey.settings(), "powershell": powershell.status(),
            "hub": {"name": channels.WIKI.name, "needed": now["needed"], "refused": now["refused"],
                    "checking": bool(now.get("checking")), "branch": wiring.hub_branch()}}


class Folder(BaseModel):
    path: str


# Under `/api/folders`, not `/api/connect/…`: a repository may be named `browse` or `folder`.
@router.post("/api/folders/browse")
def browse() -> dict:
    """`[폴더 찾기]` on this machine: the picked path, empty when closed. 501 where no dialog
    opens, and the screen asks for the path instead."""

    picked = pick_folder()
    if picked is None:
        raise HTTPException(501, "이 환경에서는 폴더 창을 열 수 없다 — 경로를 입력하라")
    return {"path": "" if picked == CLOSED else picked}


@router.post("/api/folders")
def add(body: Folder) -> dict:
    """A repository anywhere on this machine, known from now on by its folder's name. `[연결]` follows."""

    path = Path(body.path.strip()).expanduser()
    if not body.path.strip() or not path.is_absolute() or indexes.git_dir(path) is None:
        raise HTTPException(400, f"Git 저장소 폴더가 아니다: {body.path}")
    path, name = path.resolve(), path.resolve().name
    if registered(name):
        # The repository picked under this name, moved: it follows. Any other keeps out of its records.
        if identity(path) != record(name)["id"]:
            raise HTTPException(409, f"같은 이름의 다른 저장소가 이미 연결돼 있다: {record(name).get('path')}")
        keep(name, path=str(path))
        return {"name": name}
    known = channels.repo_for(name)
    if known is not None and known.resolve() != path:
        raise HTTPException(409, f"같은 이름의 저장소가 이미 있다: {known}")
    if known is None:
        try:
            token = identity(path, make=True)
        except OSError as exc:
            raise HTTPException(400, f"저장소의 Git 폴더에 식별 표시를 쓰지 못했다: {exc}") from exc
        # Replaced, not merged: what a vanished workspace folder of this name left is not this one's.
        keep(name, replace=True, path=str(path), id=token)
    return {"name": name}


@router.get("/api/connect/settings")
def get_settings() -> dict:
    from . import survey

    return survey.settings()


@router.post("/api/connect/settings")
def set_settings(body: SurveySettings) -> dict:
    from . import loop, survey

    if not 10_000 <= body.survey_tokens <= 50_000_000 or not 1 <= body.survey_minutes <= 24 * 60:
        raise HTTPException(400, "토큰 한도는 1만–5천만, 시간 한도는 1–1440분")
    model = body.survey_model.strip()
    if model and not channels.checked_agy(model, body.survey_effort) and not model.startswith("codex:") and not channels.CLAUDE_MODEL.fullmatch(model):
        raise HTTPException(400, "그런 모델 이름은 받지 않는다")
    try:
        allowed = channels.efforts_of(model)
    except Exception as exc:
        raise HTTPException(503, f"Codex 모델 목록 확인 실패: {exc}") from exc
    if body.survey_effort not in allowed:
        raise HTTPException(400, "이 모델이 지원하지 않는 추론 강도")
    loop.store(survey=body.survey, survey_tokens=body.survey_tokens, survey_minutes=body.survey_minutes,
               survey_model=model, survey_effort=body.survey_effort)
    return survey.settings()


@router.get("/api/connect/{name}/plan")
def plan(name: str) -> dict:
    """What `[연결]` will do, for the confirmation: the hub move when one is
    needed, the adapter, the hooks it takes out, and the survey's estimate."""

    from . import survey

    path = repo_of(name)
    exists = (path / ADAPTER).exists()
    data, _ = adapter_of(path)
    return {"hub": hub(data), "agents": hosts(data),
            "adapter": None if exists else guess(path), "unwire": unwire(path, write=False),
            "survey": survey.estimate(path)}   # the confirmation asks whether to survey, every time


@router.post("/api/connect/{name}")
def connect(name: str, body: Connect) -> dict:
    from . import survey

    path = repo_of(name)
    data, _ = adapter_of(path)
    if not hosts(data):
        raise HTTPException(409, "이 프로젝트에 사용할 Claude Code 또는 Codex CLI를 PATH에서 찾지 못했다")
    if (now := hub(data))["refused"]:   # a check that could not be made is not a move to confirm
        raise HTTPException(409, f"이 기계의 배선을 확인하지 못했다 — {now['refused']}")
    if now["needed"]:
        if not body.hub:
            raise HTTPException(409, "허브 이전을 먼저 확인받아야 한다")
        move(body.hub, data)
    write_adapter(path)
    unwire(path)
    go_on = None
    if body.survey:
        go_on = lambda: survey.start(path)  # noqa: E731
    if not examine(path, go_on):
        raise HTTPException(409, "이 저장소의 시험이 아직 돌고 있다")
    return {"ok": True, "row": {"id": name, "path": str(path), **status(path)}}


@router.post("/api/connect/{name}/probe")
def reprobe(name: str) -> dict:
    path = repo_of(name)
    if not (path / ADAPTER).exists():
        raise HTTPException(409, "연결 먼저 — adapter 가 없다")
    if not examine(path):
        raise HTTPException(409, "이 저장소의 시험이 아직 돌고 있다")
    return {"ok": True}
