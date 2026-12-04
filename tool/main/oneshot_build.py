"""oneshot S4: the contract tests first, then the build, each checked by the server rather than by the agent's word.

`docs/plans/oneshot/3-spec-backend.md` ("S4 — Backend build") is the design.
The turns are the ordinary work session's (`work.session`), sent as a `Turn`.
`specs._check` hands a oneshot spec's turn here in the stages `tests` and `build`.
Nothing here pushes or opens a pull request.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import shutil
import threading
import time
import tomllib
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

from common import errorlog, masked
from common.powershell_syntax import syntax
from fastapi import HTTPException

from . import (connect, oneshot, oneshot_android, oneshot_calls, oneshot_escalate, oneshot_logs, oneshot_lost,
               oneshot_needs, oneshot_owner_data, oneshot_pins, oneshot_spec, oneshot_switch, runtime, specs, work)
from .oneshot_contract import (Remeasure, candidate_changed, cases, deferred, evidence_contract, green, missing_evidence,
                               named as named, planned, red)
from .oneshot_pins import pinned as pinned
from .oneshot_profile import charged, environment, held as kind_held, kinds_of, shape, tool_key, tooled, turn_stage
from .query import ROOT, _lock as work_lock, hold

MAX_ATTEMPTS = 3
# A stage whose turn may write the worktree's adapter, only while it runs, by whether its spec's turn may.
GRANTS: dict[str, Callable[[dict], bool]] = {}
# A stage's turn another module checks while its condition on the spec holds: `(applies, check)`.
HANDOVERS: dict[str, tuple] = {}
RUN_SECONDS = 900
RUNNER = "oneshot-runner"   # the tests turn's block: the project's own test command and its files
REPORT = "artifacts/junit.xml"   # where the adapter's gate writes the report; the server's runs write elsewhere
# The block a stage's turn closes with besides a `done-report`: the tests turn's runner, the PR body's
# summary. Only that turn reads it as closing, so a background wait it left does not hold it for good.
CLOSES = {"tests": RUNNER, "pr": "pr-summary", "build": "terminal-report|pre-gate-diagnostic"}


class Turn(work.Run):
    """A work turn the oneshot sent: charged to the run's ledger when it ends,
    and a turn that ended without reaching its check stops the stage with the reason."""

    alive: set[str] = set()   # the tokens of turns whose end has not run yet, whatever their conversation does

    def __init__(self, chat, repo: str, stage: str, codex: bool) -> None:
        super().__init__(chat, task=True)
        self.repo, self.stage, self.codex, self.checked = repo, stage, codex, False
        self.token = uuid.uuid4().hex   # names this turn's `inflight`, so a late end clears only its own
        Turn.alive.add(self.token)   # before `send` writes it: a token on record no live turn holds is stale
        self.sender = threading.get_ident()   # `work.begin` ends a turn it could not start on this thread
        self.ended = threading.Event()
        self.over = False   # its end has run, whatever it managed to write (`ending`)
        # The session is the worktree's, the person's turns included: this turn's closing block is its own.
        block = CLOSES.get(stage)
        self.closes = chat.settled = (re.compile(rf"^```(?:done-report|disposition|{block})[ \t]*\r?$", re.M).search
                                      if block else work.SETTLING.search)
        threading.Thread(target=oneshot.heartbeat, args=(oneshot_spec.store(repo), self.ended), daemon=True,
                         name=f"oneshot-beat-{repo}").start()

    def settle(self) -> None:
        """The session's ordinary closing answers again, unless a later turn has set its own meanwhile."""

        if getattr(self.chat, "settled", None) is self.closes:
            self.chat.settled = work.SETTLING.search

    def finish(self) -> None:
        try:
            self.closing()
        finally:
            self.over = True
            Turn.alive.discard(self.token)

    def closing(self) -> None:
        super().finish()
        self.settle()
        if threading.get_ident() == self.sender:   # never started: no model ran, so nothing is charged
            self.unsent()
            return
        self.ended.set()
        done = next((e for e in self.events if e["kind"] == "done"), None) or {}
        # A failed Claude result comes as `done` with `error` (a logged-out CLI's too); a refusal's carries an answer.
        error = next((e["text"] for e in reversed(self.events) if e["kind"] == "error" or e["kind"] == "done" and (
            e.get("meta") or {}).get("error") and not e["meta"].get("refused")), "") or "완료된 답이 없다"
        store = oneshot_spec.store(self.repo)
        with oneshot._lock:
            current = store.get()
            mine = (current.get("inflight") or {}).get("turn") == self.token
            own = getattr(self, "stop_detail", None)   # a check's own; else the turn's failure, a lost provider's too
            stop = {"working": None, "stopped": {   # in the same save as its charge: never one without the other
                **({"reason": "restart"} if runtime.stopping.is_set() else
                   {"reason": "block"} if own else oneshot_lost.reason(error)),
                "detail": own or f"작업 턴이 멈췄다 — {error}",
                "state": current.get("stage")}} if not self.checked and mine and current.get("working") == self.stage else {}
            store.put(**({"inflight": None} if mine else {}), **stop,
                      spend=charged(current.get("spend"), self.stage, self.codex,
                                    (done.get("meta") or {}).get("cost_usd"), time.time() - self.started_at))
            if mine:   # the owner answered the turn's question as it ended: the answer goes in now
                owner().answered(store)
        if mine and self.checked and self.stage == "build":   # the log copies its note named are read (plan 15b)
            oneshot_logs.removed(self.repo)

    def unsent(self) -> None:
        """`work.begin` refused the turn before it took it: no model ran, so nothing is charged."""

        self.settle()
        self.ended.set()
        store = oneshot_spec.store(self.repo)
        try:
            with oneshot._lock:   # the grant is cleared by `send`'s release, which follows on every way out
                if (store.get().get("inflight") or {}).get("turn") == self.token:
                    store.put(inflight=None)
        finally:
            self.over = True
            Turn.alive.discard(self.token)


def stopped_for_kind(repo: str) -> bool:
    """A run at or past its kind's stop, however it got here (an older version's `working` included): its stop
    is put back and nothing is sent. Checked before any stage text is built: a held kind may have no prompt."""

    o = oneshot_spec.spec_of(repo)["oneshot"]
    if kind_held(o):
        oneshot_spec.waiting(repo, oneshot_spec.saved(repo, oneshot={"working": None})["oneshot"])
    return kind_held(o)


def tools(o: dict) -> list[dict] | None:
    """A PC app's confirmed build tools, the only host programs its commands may start (plan 9e, "The
    toolchain, declared once"), or `None` for a run without one."""

    kinds = kinds_of(o)
    if "desktop" not in kinds:
        return None
    return next((s.get("tools") or [] for s in o.get("stack") or [] if tooled(s["part"], kinds)), [])


# A word ends at whitespace or the end: a quote right after it (`'a.cmd''/x'`, an escaped apostrophe to
# PowerShell) would join the emitted path to an unchecked suffix, so it reads as no word and is refused.
WORD = re.compile(r"\s*(\"[^\"]*\"|'[^']*'|[^\s\"']+)(?=\s|$)")


def word_of(part: str) -> tuple[str, str]:
    """A chain part's program word, unquoted, and the rest after it exactly as written, starting at whitespace.
    The check and the launch both read the program through this, so they cannot read two different words."""

    if not (m := WORD.match(part)):
        return "", part
    word = m[1][1:-1] if m[1][0] in "'\"" else m[1]   # only the outer pair: a quote inside is the name's own
    return word, part[m.end():]


def links(command: str) -> list[str]:
    """`command`'s chain parts, cut at each `&&` outside quoted text (a quoted label or report path may hold one)."""

    bare, cuts, start = syntax(command)[0], [], 0
    for m in re.finditer("&&", bare):
        cuts.append(command[start:m.start()])
        start = m.end()
    return [*cuts, command[start:]]


def target(path: Path, word: str, declared_tools: list[dict]) -> tuple[str, str] | None:
    """What `word` starts, or `None` for anything else.
    A declared tool named bare gives `("tool", its declared name)`.
    An existing file inside the worktree gives `("file", its absolute path)`."""

    names = {tool_key(t["name"]): t["name"] for t in declared_tools}
    if word and not re.search(r"[\\/]", word) and tool_key(word) in names:
        return "tool", names[tool_key(word)]
    file = (path / word).resolve()
    if word and file.is_relative_to(path.resolve()) and file.is_file():
        return "file", str(file)
    return None


def undeclared(path: Path, command: str, declared_tools: list[dict]) -> list[str]:
    """The programs in `command`'s chain that are neither a declared tool nor a file inside the worktree."""

    words = [word_of(part)[0] or part.strip() for part in links(command)]
    return [w for w in words if target(path, w, declared_tools) is None]


def resolve_tools(repo: str, stage: str) -> bool:
    """A PC app's declared tools, each found on `PATH` once for `stage` before its first command runs: saved,
    so the gates run the program checked. A tool not found stops the run with `toolchain`; nothing installs it."""

    o = oneshot_spec.spec_of(repo)["oneshot"]
    if (declared_tools := tools(o)) is None:
        return True
    # As S2 declared it, found from the server's folder, saved absolute: a relative one misses in the worktree.
    found = {t["name"]: (at := shutil.which(t["name"])) and os.path.abspath(at) for t in declared_tools}
    if missing := [name for name, at in found.items() if not at]:
        oneshot_spec.store(repo).stop("toolchain", f"PC 앱을 만드는 데 쓰기로 한 도구를 이 PC 에서 찾지 못했다: "
                                                   f"{', '.join(missing)} — 설치하고 [재개]를 누르면 다시 찾는다")
        return False
    oneshot_spec.saved(repo, oneshot={"toolpaths": {"stage": stage, "paths": found}})
    return True


def run_as(command: str, o: dict, path: Path) -> str:
    """`command` with every program it starts given as an explicit path: a declared tool's, found for this stage
    (`resolve_tools`), or a worktree file's, read again now, so the shell looks nothing up and the program checked
    is the program run. A program with neither is refused before anything runs; without a PC app, it runs as is."""

    if (declared_tools := tools(o)) is None:
        return command
    paths, parts = (o.get("toolpaths") or {}).get("paths") or {}, []
    for part in links(command):
        word, rest = word_of(part)
        kind, name = target(path, word, declared_tools) or ("", "")
        if not (program := paths.get(name) if kind == "tool" else name):
            raise ValueError(f"`{word or part.strip()}` 는 확정한 도구도 작업트리 안의 파일도 아니거나, 이 단계에서 "
                             "찾은 경로가 없다 — 아무것도 실행하지 않았다")
        lead = part[:len(part) - len(part.lstrip())]   # PowerShell runs a quoted path only through `&`
        parts.append(lead + ("& " if os.name == "nt" else "") + literal(program) + rest)
    return "&&".join(parts)


def send(repo: str, stage: str, text: str, held=None) -> None:
    """One work turn for `stage` in the spec's worktree, answering only the refusal its `text` was `composed` with;
    a turn that cannot be sent stops the stage, and the instruction the person queued for the worktree goes then.
    `held`: the hold a rewrite hands on, so no turn comes between; let go on any way out that sends no turn."""

    let_go = held or (lambda: None)
    try:
        store = oneshot_spec.store(repo)
        if stopped_for_kind(repo) or (not held and oneshot.diverted(store, stage)) or not resolve_tools(repo, stage):
            return let_go()
        spec = oneshot_spec.spec_of(repo)
        path, codex = Path(spec["worktree"]), oneshot.codex_role("build", store)
    except BaseException:
        let_go()
        raise
    try:
        held = held or hold(work._busy, work_lock, str(path), "작업트리를 다른 턴이 쓰고 있다", kind="turn")
    except HTTPException as exc:   # whoever holds it sends the queued instruction when it lets go
        store.stop("block", str(exc.detail))
        return
    with oneshot._lock:   # held now, a tell only queues (`oneshot_tell`): words said by now, or a rewrite, go first
        try:
            o = store.get()
        except BaseException:   # an unreadable run: the hold goes with it, never left without a turn
            held()
            raise
        if o.get("working") == "retell" or owner().due(o):
            owner().start(store, held)   # the hold goes on to the rewrite, or back when one already runs
            return
        if oneshot_owner_data.leftover(repo, o):   # a server stopped mid-turn: that window was never watched
            held()
            store.stop("block", oneshot_owner_data.LEFTOVER)
            return
        note = o.get("owner_note")

    def release() -> None:   # the grant and the closing block go before the tree does: the next turn there,
        try:   # a person's included, never finds them set (`work.run_turn` lets go first)
            if turn is not None:
                turn.settle()
            if stage in GRANTS:
                oneshot_spec.saved(repo, adapter=False)
        except Exception as exc:   # the tree still goes and the turn still ends; a grant it could not clear names
            errorlog.record("oneshot-grant", exc, repo=repo)   # this turn, and opens nothing once it is gone
        finally:
            held()

    release.held = held.held
    turn = None
    try:
        due = getattr(text, "refusal", None)   # bound to this turn alone
        cfg = oneshot.role_config("build", store)
        chat = work.session(path, cfg["model"], cfg["effort"], False, "build")   # a build session, marked (plan 15a)
        turn = Turn(chat, repo, stage, codex)
        lead = oneshot_switch.lead(store, "build")   # read while the stop it names is still saved (plan 21a)
        with oneshot._lock:   # one step against `unstuck`, which reads and clears an ended turn's marks under it
            store.put(answering={**(store.get().get("answering") or {}), "build": {"model": cfg["model"], "effort": cfg["effort"]}},
                      working=stage, stopped=None, turn_head=head(path),   # the HEAD the turn starts on, for `checked`
                      inflight={"role": stage, "codex": codex, "sent": time.time(), "turn": turn.token},
                      sent_refusal=due and {**due, "turn": turn.token}, owner_note=None,
                      last_build_retry=getattr(text, "retry", None),
                      **({"defects_pending": []} if stage in ("build", "build-front") else {}))   # carried (`told`)
            grant = stage in GRANTS and GRANTS[stage](spec)   # set as the turn starts, a resumed one included, naming
            if grant or spec.get("adapter"):   # the turn: it opens the adapter only while that turn is `inflight`
                oneshot_spec.saved(repo, adapter=turn.token if grant else False)   # (`guard_grant.live`); its end clears it
        text = oneshot_owner_data.begin(repo, path, store, turn.token, text, note, chat)   # watched from the send on
        work.begin(path, chat, lead + text, release, turn)
        oneshot_switch.taken(store, "build")   # the session keeps it from here
    except BaseException as exc:
        try:
            if turn is not None:
                turn.unsent()
                oneshot_owner_data.close(repo, store, turn.token)   # nothing ran in that window
        finally:
            release()
        store.stop("restart" if runtime.stopping.is_set() else "block",
                   f"작업 턴을 보내지 못했다 — {getattr(exc, 'detail', exc)}")
        idle(path)


def ending(path: Path) -> bool:
    """`work.WAITS`: a build turn let this tree go and has not ended yet. Its end, which clears its marks,
    dispatches the queued instruction. Read in memory, so there is nothing to fail to read."""

    turn = work._runs.get(str(path))
    return isinstance(turn, Turn) and not turn.over


def record(path: Path) -> tuple[str, dict] | None:
    """The oneshot run whose worktree is `path`, read now. Raises when the folder or a record cannot be read: a
    refused read is never "no run" (`specs.load` and `glob` both hide one). An empty or zeroed record (a power
    loss, realtime-screen-translator 11-22) refuses only its own tree; it once refused every turn everywhere."""

    key = path.resolve()
    with specs._files:
        try:
            entries = [e for e in os.scandir(specs.SPECS) if e.is_dir()]
        except FileNotFoundError:
            return None
        for entry in entries:
            try:
                text = (Path(entry.path) / f"{oneshot.BRANCH}.json").read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            if not text.strip("\0 \t\r\n"):   # lost: only its own tree stays closed, by layout or by checkout
                if lost_tree(key, entry.name):
                    raise HTTPException(409, f"`{entry.name}` 의 원샷 실행 기록이 비어 있다 — 되살리기 전에는 이 작업트리에서 턴을 열지 않는다")
                continue
            spec = json.loads(text)
            if isinstance(spec, dict) and spec.get("worktree") and Path(spec["worktree"]).resolve() == key:
                return entry.name, spec
    return None


def lost_tree(key: Path, repo: str) -> bool:
    """Whether `key` may be `repo`'s oneshot tree, its record lost: `specs.owner`'s layout in the volume's case
    rules, or a checkout of that repository on the oneshot branch wherever it lives (PR #455 round 2)."""

    same = os.path.normcase
    if same(f"{key.parent.name}/{key.name}") == same(f"{repo}-worktrees/{oneshot.BRANCH}"):
        return True
    from workspace import checkout
    _, main, branch = checkout(key)
    return branch == oneshot.BRANCH and bool(main) and same(Path(main).name) == same(repo)


def reclaimed(path: Path, run=None, gone: str | None = None) -> None:
    """Clear the marks a build turn's end failed to clear, once that turn is gone.

    Revoke its grant and, on a run nothing works on, charge the turn once as cut, in one save, under the lock
    `send` writes a new turn's marks under. Only a turn whose end has run (not in `Turn.alive`) is charged
    here: one still closing, its conversation reset or not, charges itself. With `gone`, only that turn's
    marks. Raise when the record cannot be read or saved: nothing is opened on a guess."""

    if gone is None and ending(path) and work._runs.get(str(path)) is not run:   # its end dispatches the queue
        raise HTTPException(409, "앞선 빌드 턴이 아직 끝나는 중이다 — 끝나면 기다리던 지시가 이어 간다")
    mine = getattr(run, "token", None)
    with oneshot._lock:   # `Turn.finish` writes its marks under it
        if not (found := record(path)):
            return
        repo, spec = found
        o, grant = spec.get("oneshot") or {}, spec.get("adapter")
        flight = o.get("inflight") or {}

        def stale(token) -> bool:
            return bool(token) and token != mine and gone in (None, token)

        import guard_grant   # the guard's own rule for what is open; a grant goes once its turn let the tree go
        fields = {"adapter": False} if isinstance(grant, str) and stale(grant) and guard_grant.live(spec) else {}
        ended = stale(token := flight.get("turn")) and token not in Turn.alive
        if ended and not o.get("working"):
            fields["oneshot"] = oneshot.settled(o)
        elif ended and o["working"] == flight.get("role"):
            fields["oneshot"] = {**oneshot.settled(o), "working": None, "stopped": {   # its end failed before its stop
                "reason": "block", "detail": "작업 턴이 끝났지만 그 끝을 기록하지 못했다 — [재개]로 다시 보낸다",
                "state": o.get("stage")}}
        if fields:
            oneshot_spec.saved(repo, **fields)


def admitted(path: Path, run) -> None:
    """`work.ADMITS`: no other turn starts in a tree whose build turn's marks are not cleared."""

    try:
        reclaimed(path, run)
    except HTTPException:
        raise
    except Exception as exc:
        errorlog.record("oneshot-grant", exc, path=str(path))
        raise HTTPException(409, "실행 기록을 읽거나 고치지 못했다 — 잠시 뒤 다시 보낸다") from exc


def unstuck(repo: str) -> None:
    """For `[재개]` and the owner's answer: clear the marks a build turn left that could not clear them.

    A token on record that no live turn holds (`Turn.alive`: its end has run, or its turn never got one) is
    cleared, by that token alone, under the lock a new turn writes its own under. No hold is taken, so a run's
    follow-up never finds its tree taken, and a turn still closing, its conversation reset or not, is left to
    charge itself."""

    spec = oneshot_spec.spec_of(repo)
    tree, token = Path(spec["worktree"]), (spec["oneshot"].get("inflight") or {}).get("turn")
    if not token or token in Turn.alive:
        return
    try:
        reclaimed(tree, gone=token)
    except Exception as exc:
        errorlog.record("oneshot-grant", exc, repo=repo)


def idle(path: Path) -> None:
    """No turn was sent: the instruction queued for the worktree goes now, unless the server is stopping."""

    work.dispatch(path, SimpleNamespace(halt=runtime.stopping, turn=""))


TOOLCHAIN = ("JAVA_HOME", "ANDROID_HOME", "ANDROID_USER_HOME", "GRADLE_USER_HOME")


def toolchain(spec: dict) -> dict | None:
    """An Android run's tests and gate environment, or `None` for the server's; either with the owner's secrets."""

    return oneshot_needs.gate_env(spec, oneshot_android.build_env() if shape(spec["oneshot"]) == "android" else None)


def built_env(spec: dict) -> dict | None:
    """The environment a gate that builds the app runs in (S7, S8): an Android app's, alone or among several
    kinds, since several kinds' gate builds the Android app on the core; else the server's own. Either has the
    owner's secrets for the outside calls."""

    return oneshot_needs.gate_env(spec, oneshot_android.build_env() if "android" in kinds_of(spec["oneshot"]) else None)


def toolchain_text(spec: dict) -> str:
    """The variables a turn sets for its own Android builds, as the server's runs set them."""

    try:
        env = oneshot_android.build_env()
    except (ValueError, OSError) as exc:
        return f"(the toolchain is not ready: {exc})"
    return "\n".join(f"- `{k}={env[k]}`" for k in TOOLCHAIN)


def tools_text(o: dict) -> str:
    """The rule a PC app's commands follow, with its declared tools, or empty for a run without a PC app."""

    if (declared_tools := tools(o)) is None:
        return ""
    names = "\n".join(f"- `{t['name']}`" for t in declared_tools)
    return ("The PC app's build declared these host programs, and they are the only ones its commands may start. "
            "Every command you give the server (`command`, and any after it) names its program first: one of "
            "these, or a file inside this worktree that the project holds or builds, such as `gradlew.bat` or "
            "`scripts/test.ps1`. A command starting any other program is refused and nothing runs. Install "
            f"nothing; if a tool is missing, say so in your answer.\n\n{names}\n")


def owner() -> object:
    from . import oneshot_tell   # it imports this module; what every work turn is told of the owner
    return oneshot_tell


def tests_text(spec: dict) -> str:
    kind = shape(spec["oneshot"])
    text = oneshot.prompt("tests", kind).replace("{tests}", json.dumps(planned(spec), ensure_ascii=False, indent=2)) \
        .replace("{profile}", environment(spec["oneshot"])).replace("{tools}", tools_text(spec["oneshot"])) \
        .replace("{needs}", oneshot_needs.told(spec))
    return owner().tests_told(spec["oneshot"], text.replace("{toolchain}", toolchain_text(spec)) if kind == "android"
                              else text) + evidence_contract(spec["oneshot"]) + oneshot_owner_data.resources_text(spec)


# Every build turn ends on the real measurement it must be ready for (`oneshot_measure`).
MEASURE_CONTRACT = (ROOT / "tool/prompts/oneshot-measure-contract.md").read_text(encoding="utf-8")


def build_text(spec: dict) -> str:
    from . import oneshot_repair_diagnostic as diagnostic
    o = spec["oneshot"]
    kind = shape(o)
    text = oneshot.prompt("build", kind).replace("{tests_head}", o["tests_head"]).replace("{gate}", o["gate"]) \
        .replace("{contract}", "\n".join(f"- `{f}`" for f in o["contract"])).replace("{tools}", tools_text(o)) \
        .replace("{needs}", oneshot_needs.told(spec))
    return owner().told(o, text.replace("{toolchain}", toolchain_text(spec)) if kind == "android" else text) \
        + "\n" + MEASURE_CONTRACT + evidence_contract(o) + oneshot_owner_data.resources_text(spec) \
        + (diagnostic.REQUEST if diagnostic.required(spec) else "")


def begin(repo: str) -> None:
    """After R1's approval: the tests-first turn."""

    if not stopped_for_kind(repo):
        send(repo, "tests", tests_text(oneshot_spec.spec_of(repo)))


def resume(repo: str) -> None:
    if stopped_for_kind(repo):
        return
    oneshot_owner_data.cleared(repo)   # an unwatched window is the owner's to judge: their resume clears it
    spec = oneshot_spec.saved(repo, oneshot={"attempts": 0, "owner_watch": None})   # the attempts start afresh
    stage = turn_stage(spec["oneshot"])
    send(repo, stage, STAGES[stage][2](spec))


# -- What the server checks ------------------------------------------------------------

def changed(path: Path, since: str) -> list[str]:
    """Paths differing from `since` in the worktree, committed or not, untracked included."""

    names = set()
    for args in (["diff", "--name-only", "--no-renames", "-z", since], ["ls-files", "--others", "--exclude-standard", "-z"]):
        done = specs.sh(["git", "-c", "core.quotepath=off", *args], path)
        if done.returncode:
            raise ValueError(f"git {args[0]} 실패 — {(done.stderr or '').strip()[-200:]}")
        names.update(n for n in done.stdout.split("\0") if n)
    return sorted(names)


def declared(path: Path, final: str, kind: str = "webapp", declared_tools: list[dict] | None = None) -> dict:
    """The tests turn's `oneshot-runner` block, checked: one command that runs every test and writes a JUnit
    report to `{report}`, the files holding the contract tests, and the files configuring the tool. An Android
    app's block also names its lint and its debug APK build, which the gate runs after the tests. With a PC app
    among the kinds, every program the command starts is a declared tool or a file in the worktree."""

    value = oneshot.block(final, RUNNER)
    if not isinstance(value, dict):
        raise ValueError(f"`{RUNNER}` 블록은 command, contract, config 를 담은 객체다")
    command, contract, config = value.get("command"), value.get("contract"), value.get("config", [])
    folder = value.get("root", "")
    if not isinstance(command, str) or command.count("{report}") != 1:
        raise ValueError("`command` 는 JUnit 보고서 경로 자리 `{report}` 를 한 번 담은 명령이다")
    # The published gate appends ` && …` to this command: anything that ends the shell here would skip the rest.
    if not chained(command.replace("{report}", REPORT)):
        raise ValueError(f"`command` 는 {CHAIN}")
    after = []
    for key in ("lint", "apk") if kind == "android" else ():
        if not isinstance(value.get(key), str) or "{report}" in value[key] or not chained(value[key]):
            raise ValueError(f"`{key}` 는 스택의 {'린트' if key == 'lint' else '디버그 APK 빌드'} 명령이고, {CHAIN}")
        after.append(value[key].strip())
    if declared_tools is not None and (bad := undeclared(path, " && ".join([command, *after]), declared_tools)):
        raise ValueError(f"S2 에서 확정한 도구도 작업트리 안의 파일도 아닌 프로그램을 부른다: {', '.join(bad)} — 확정한 도구는 "
                         f"{', '.join(t['name'] for t in declared_tools) or '없음'} 이다. 다른 도구가 필요하면 그 도구로 바꿔 쓴다")
    if not (isinstance(contract, list) and contract and isinstance(config, list)
            and all(isinstance(f, str) and f for f in contract + config)):
        raise ValueError("`contract` 는 비지 않은 파일 목록, `config` 는 파일 목록이다")
    root = path.resolve()
    if bad := [f for f in contract + config if not (path / f).resolve().is_relative_to(root) or not (path / f).is_file()]:
        raise ValueError("`" + RUNNER + "` 가 적은 파일이 작업트리에 없다 — " + ", ".join(bad[:10]))
    if not isinstance(folder, str) or not (path / folder).resolve().is_relative_to(root) or not (path / folder).is_dir():
        raise ValueError(f"`root` 는 보고서의 `file` 경로가 기준으로 삼는 작업트리 안의 폴더다 — {folder}")
    folder = (path / folder).resolve().relative_to(root).as_posix()
    return {"command": command.strip(), "contract": sorted(set(contract)), "config": sorted(set(config) - set(contract)),
            "root": "" if folder == "." else folder, "after": after}


def junit(path: Path, run, spec: dict, command: str, evidence: dict | None = None,
          *, gate_evidence: dict | None = None) -> list[tuple[str, str, str, str]]:
    """One run of `command`: every testcase of its JUnit report as `(classname, name, file, outcome)`, where
    `file` is empty when the report carries none and the outcome is `passed`, `failure`, `error` or `skipped`.
    The report goes to the run's folder, outside the tree."""

    folder = oneshot_spec.store(spec["repo"]).folder / "junit"
    folder.mkdir(parents=True, exist_ok=True)
    report, env = folder / f"run-{time.time_ns()}.xml", toolchain(spec)
    from .oneshot_listening import adapter_env
    env = {k: v for k, v in (os.environ if env is None else env).items()
           if k.upper() not in ("ONESHOT_EPISODE", "ONESHOT_EVIDENCE_DIR", "ONESHOT_EVIDENCE_HEAD")}
    env.update(adapter_env(), **(gate_evidence or {}), **(evidence or {}))
    hide = oneshot_needs.hidden(spec, env)
    try:   # the report may quote a secret in a failure: read once and never kept
        code, text, cut = specs.gate(run_as(command.replace("{report}", literal(report.as_posix())), spec["oneshot"], path),
                                  path, run.halt, env=env, timeout=RUN_SECONDS, hide=hide)
        if evidence and code != 0 and not cut:
            raise ValueError(f"실측 후 계약 검사 실패 (종료 코드 {code}) — {text.strip()[-800:]}")
        if cut:
            raise ValueError(f"계약 테스트 실행이 끊겼다 ({cut}) — {text.strip()[-800:]}")
        try:
            if evidence:
                from .oneshot_kept import plain
                if not plain(report):
                    raise ValueError("실측 후 계약 검사의 JUnit 파일이 없거나 올바르지 않다")
            root = ElementTree.parse(report).getroot()
        except (OSError, ElementTree.ParseError):
            raise ValueError(f"테스트 명령이 `{{report}}` 에 JUnit 보고서를 쓰지 않았다 — {text.strip()[-800:]}") from None
    finally:
        report.unlink(missing_ok=True)
    found = oneshot_calls.listed(root)
    if leaked := sorted({label for c in found for v, label in hide.items() if any(v in f for f in c[:3])}):
        raise ValueError(f"테스트 사례 이름에 비밀 값이 들어 있다 — {', '.join(leaked)}: 값을 사례 이름에 넣지 말라")
    oneshot_calls.reached(spec, found)
    return found


QUOTES = "'‘’‚‛"   # every character PowerShell reads as a single quote


def literal(text: str) -> str:
    """`text` as one word the gate's shell expands nothing in: single quotes, in PowerShell on Windows and in
    bash elsewhere (`shell.launch`), each escaping a quote its own way. PowerShell doubles any quote it knows."""

    if os.name == "nt":
        return "'" + "".join(c * 2 if c in QUOTES else c for c in text) + "'"
    return "'" + text.replace("'", "'\\''") + "'"


# What lets a command end, hide or outlive the chain it is in, in PowerShell or bash: separators, pipes,
# comments, escapes, substitutions, groups and blocks, a lone `&`, and the words that leave or replace the shell.
CONTROL = re.compile(r"[\r\n;|#`(){}]|\$\(|&&&|(?<!&)&(?!&)")
LEAVE = {"exit", "exec", "return", "break", "continue", "eval", "source", ".", "iex", "invoke-expression",
         "trap", "logout", "kill", "stop-process", "set", "command", "builtin", "time", "enable", "shopt",
         "sal", "set-alias", "nal", "new-alias", "exsn", "exit-pssession"}
SMART_QUOTES = re.compile("[‘’‚‛“”„]")   # quotes to PowerShell, not to `links`
# PowerShell's two quote families: a typographic quote closes a string its ASCII sibling opened.
FAMILY = {"'": re.compile("[‘’‚‛]"), '"': re.compile("[“”„]")}


def quote_safe(command: str) -> bool:
    """PowerShell and the masker read the same strings: no stop-parsing `--%`, after which PowerShell reads quotes
    as text; no typographic quote outside ASCII-quoted text; and none inside a string of its own family, which it
    could close (`'a’ && b` is two commands to PowerShell)."""

    if "--%" in command:   # after it PowerShell reads quotes as text, which the masker would take as strings
        return False
    bare, spans = syntax(command)
    if SMART_QUOTES.search(bare):
        return False
    for start, end in spans:
        opener = command[start + 1] if command[start] == "@" else command[start]   # a here-string's `@'` or `@"`
        if (family := FAMILY.get(opener)) and family.search(command, start, end):
            return False
    return True
CHAIN = ("평범한 명령을 ` && ` 로만 잇는다 — `;`, `|`, `#`, `` ` ``, `$(`, 괄호·중괄호, 홑 `&`, 둥근 따옴표, 줄바꿈 없이, "
         "어느 명령도 `exit`·`exec`·`eval`·`iex` 같은 셸 제어어로 시작하지 않는다")


def leaves(word: str) -> bool:
    """`word`, as the shell would find it, is one that leaves or replaces the shell: its quotes, folder or
    module and `.exe` set aside. An environment assignment in front (`CI=1 exec …`) counts as one too."""

    if "=" in word:
        return True
    name = re.split(r"[\\/]", word.strip("'\""))[-1].lower().removesuffix(".exe")
    return name in LEAVE


def commands(command: str) -> list[str]:
    """`command`'s chain parts as the shell that runs the gate cuts them, at an unquoted `&&`: on Windows `links`
    (the masker reads PowerShell); elsewhere as the POSIX shell quotes, a backslash escaping the next character
    outside single quotes. A quote left open raises ValueError."""

    if os.name == "nt":
        return links(command)
    parts, start, quote, i = [], 0, "", 0
    while i < len(command):
        c = command[i]
        if c == "\\" and quote != "'":
            i += 1
        elif quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif command.startswith("&&", i):
            parts.append(command[start:i])
            start, i = i + 2, i + 1
        i += 1
    if quote:
        raise ValueError("a quote left open")
    return [*parts, command[start:]]


def chained(command: str) -> bool:
    """`command` is plain commands joined by `&&` and nothing else: each runs only after the one before it
    passed, and none starts with a word that ends the shell early, so the chain's status is its first failure.
    On Windows, where the gate runs in PowerShell, the parts are those `links` cuts, at an unquoted `&&`, so a
    quoted argument holding `&&` stays one command, and a typographic quote that PowerShell could read as a
    delimiter and `links` does not (`quote_safe`) is refused, so the two readings cannot differ. Elsewhere the POSIX
    shell runs it, and the parts are cut at the `&&` it reads unquoted; a quote left open is refused.
    ponytail: by character and first word, not shell syntax: it stops a command that ends the chain by
    mistake, not one written to get past it; a quoted `;` or `(` is refused too, and a project script takes it."""

    if CONTROL.search(command):   # the cheap refusal first: the masker below never reads what it refuses
        return False
    windows = os.name == "nt"
    try:
        parts = commands(command)
        safe = not windows or quote_safe(command)
        words = [p.split() if windows else shlex.split(p) for p in parts]   # the word the POSIX shell runs
    except (RecursionError, ValueError):   # nesting deeper than the masker reads, a quote left open: unreadable
        return False
    return safe and all(w and not leaves(w[0]) for w in words)


def published(gate: str, backend: str) -> str:
    """Why the adapter's gate, which CI and the next session run, would not run the contract's command and
    fail with it, or empty: it is that command, or that command and then more after `&&`, all one chain."""

    gate = gate.strip()
    rest = gate[len(backend):] if gate.startswith(backend) else None
    if rest is None or rest and not rest.lstrip().startswith("&&") or not chained(gate) or not chained(backend):
        return f"어댑터의 `gate_cmd` 는 계약 테스트 `{backend}` 로 시작하고, 그 뒤로 {CHAIN} — `{gate}`"
    return ""


def source(path: Path, file: str, root: str) -> str:
    """A report's `file`, as a worktree path. An absolute one is made relative; a relative one is read from
    `root`, the folder the runner block says its tool names files from (`web` for `cd web && …`)."""

    p = Path(file.replace("\\", "/"))
    if not p.is_absolute():
        return posixpath.normpath(posixpath.join(root, p.as_posix()))
    try:
        return p.resolve().relative_to(path.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def snapshot(path: Path, names: list[str]) -> dict[str, bytes | None]:
    return {n: (path / n).read_bytes() if (path / n).is_file() else None for n in names}


# -- The two checks --------------------------------------------------------------------
def owns(spec: dict) -> bool:
    """Every turn in a oneshot spec's worktree until the oneshot publishes: none of them may reach the
    general path, which publishes a pull request, before that. After it the task is an ordinary one under
    review, and a repair turn's `spec-update` must reach `specs.revise`: dropped here, the person's scope
    decision never reached the reviewer, which refused the same finding against revision 1 every round."""

    return bool(spec.get("oneshot")) and spec["oneshot"].get("stage") != "done"


def checked(path: Path, run, spec: dict, final: str):
    """`specs._check`'s hand-over: the stage's check, then the next turn; a person's turn, or one S4 does not own, is left."""
    repo, stage = spec["repo"], turn_stage(spec["oneshot"])
    if getattr(run, "person", False) or stage not in STAGES:   # scanned at the turn's end (`oneshot_needs.settle`)
        return None
    oneshot_owner_data.gpu_boundary(run.chat)   # before any check runs a server command
    hide = getattr(run.chat, "hide", None)
    why = oneshot_needs.leaked(path, spec, hide, final)   # before any check reads it; again at the turn's end
    why = why or oneshot_owner_data.read(repo)   # the build session's own window, before any check runs or saves
    try:
        return judged_turn(path, run, spec, final, stage, hide, why)
    except BaseException:   # an outcome write that raised: the turn's end saves its stop (`stop_detail`, if any)
        run.checked = False
        raise
    finally:   # a way out that did not judge the watch (a hand-over, a question, a raise): closed and told
        oneshot_owner_data.joined(repo, run)


def judged_turn(path: Path, run, spec: dict, final: str, stage: str, hide, why: str):
    from . import oneshot_reference_result as terminal, oneshot_repair_diagnostic as diagnostic
    repo = spec["repo"]
    if stage == "build":
        blocks = specs.blocks(final)[1]
        stopped = (spec["oneshot"].get("stopped") or {}).get("reason") == terminal.OUTCOME
        if stopped or any(b["name"] == "terminal-report" for b in blocks):
            try:
                if why or len(blocks) != 1 or blocks[0]["name"] != "terminal-report" or not isinstance(blocks[0].get("value"), dict):
                    raise ValueError(why or "거부된 실행은 단독 terminal-report 로만 보고할 수 있습니다")
                result = terminal.report(path, spec, blocks[0]["value"])
                if problem := oneshot_owner_data.close(repo, oneshot_spec.store(repo), getattr(run, "token", None)):
                    raise ValueError(problem)
                terminal.close(repo, result)
            except (ValueError, OSError) as exc:
                specs.note(run, masked(str(exc), hide))
                if not stopped:
                    oneshot_spec.store(repo).stop("block", masked(str(exc), hide))
            run.checked = True
            return None
    if not why and oneshot_pins.hold(path, run, spec):
        return None
    if not why and (hand := HANDOVERS.get(stage)) and hand[0](spec):
        return hand[1](path, run, spec, final)
    if not why and stage in owner().OPEN and specs.asks(final):   # the owner answers it in the work log (`oneshot_tell`)
        oneshot_spec.store(repo).stop("asked", "구현 에이전트가 묻는다 — 작업 로그에서 답하면 설계에 반영하고 이어 간다",
                                      turn=run.turn)   # the turn whose question it is: only its answer counts
        run.checked = True   # once its stop is saved: a failed save leaves the turn's end its own stop
        return None
    run.checked = True
    check, stop, _, after = STAGES[stage]
    try:
        why = why or check(path, run, spec, final)
    except diagnostic.MissingHistory as exc:
        detail = oneshot_owner_data.joined(repo, run, str(exc))
        oneshot_spec.store(repo).stop("block", masked(detail, hide))
        return None
    except (ValueError, OSError) as exc:
        why = str(exc)
    except Exception as exc:   # an unforeseen failure still stops with a reason, never leaves the stage running
        why = masked(oneshot_owner_data.joined(repo, run, f"{type(exc).__name__}: {exc}"), hide)   # the watch's too
        oneshot_spec.store(repo).stop("block", why)
        if hide:   # the caller logs and notes what it catches: it gets the masked reason, never the values
            raise RuntimeError(why) from None
        raise
    try:   # a countable refusal's head, read inside the watch's window; unread, it is counted and the refusal stands
        now = type(why) is str and why and stage == "build" and head(path)
    except Exception:  # noqa: BLE001
        now = "unread"
    why = oneshot_owner_data.joined(repo, run, why)   # a refusal says it too; a pass is told it in the log
    why = why and type(why)(masked(why, hide))   # a check's reason can quote what the turn wrote; an `Again` stays one
    if isinstance(why, Remeasure):
        specs.note(run, why)
        oneshot_spec.saved(repo, oneshot={"stage": "build", "working": "build", "fix": None, "attempts": 0,
                                         "evidence_return": {"stage": stage, "head": head(path)}})
        return unless_stopped(run, repo, lambda: send(repo, "build", build_text(oneshot_spec.spec_of(repo))))
    if not why:
        run.passed = True   # what follows moves the run on: the turn's end scan (`oneshot_needs.settle`) gates it
        held = kind_held(oneshot_spec.spec_of(repo)["oneshot"])   # the pass left the run at its kind's stop: no next
        return None if held else unless_stopped(run, repo, lambda: after(repo))
    specs.note(run, why)
    run.stop_detail = why   # a count or stop that cannot be saved: the turn's end stops the run with it
    was, store = spec["oneshot"], oneshot_spec.store(repo)   # a backend build turn without a commit is not counted
    count = oneshot_escalate.counted(was, "attempts", why) if type(why) is str and (
        stage != "build" or was.get("turn_head") != now) else {"attempts": int(was.get("attempts") or 0)}
    attempts = count["attempts"]   # a reason new since the count started is progress, counted from 1 again
    store.put(**count)   # `working` stays until the turn goes: a restart in between is recovered
    if run.halt.is_set():
        store.stop(stop, why)
        return None
    if attempts >= MAX_ATTEMPTS:   # the same reason: its cause researched and the build sent on, never parked
        oneshot_escalate.stuck(repo, store, "check", stage, why, stop)
        return None
    from . import oneshot_answers as sent   # it imports this module
    due, more = sent.carried(was, run)   # the refusal this turn was sent, bound now while it holds the tree
    text = sent.composed(masked(   # as composed: a value can span the words; the machine's section again, as a
        f"The server refused this {stage} turn: {why}\n\nFix it and finish the turn again"   # resend can open a
        + (f" (attempt {attempts + 1} of {MAX_ATTEMPTS})." if type(why) is str else "."), hide) + more + oneshot_owner_data.resources_text(spec), due)   # noqa: E501 — new chat
    if stage == "build" and now and now != "unread" and type(why) is str:
        retry = [now, "\n".join(oneshot_escalate.key(line) for line in (why + more).splitlines()),
                 (was.get("switched") or {}).get("ts"), (was.get("told") or [{}])[-1].get("ts")]
        if was.get("last_build_retry") == retry:
            oneshot_escalate.stuck(repo, store, "check", stage, why, stop)
            return None
        text.retry = retry
    return unless_stopped(run, repo, lambda: send(repo, stage, text))


def unless_stopped(run, repo: str, then):
    """The next turn, sent only if no stop arrived by the time `work.run_turn` sends it: a stop pressed
    after the check, while the turn was being recorded, leaves the stage resumable instead."""

    def next_turn():
        if run.halt.is_set() or runtime.stopping.is_set():
            oneshot_spec.store(repo).stop("restart" if runtime.stopping.is_set() else "block",
                                          "다음 턴을 보내기 전에 멈췄다 — [재개] 로 이어 간다")
            return
        then()

    return next_turn


def tested(path: Path, run, spec: dict, final: str = "") -> str:
    """The turn names its test command and files, and every planned test fails in that command's JUnit report
    because the application is not there yet: then the server writes the command into the adapter as the gate,
    commits the turn's files, and pins the contract files, the tool's configuration and each planned case."""

    o = spec["oneshot"]
    again = bool(o.get("tests_head"))   # the design changed mid-build: the code exists, so a planned test may pass
    if specs.sh(["git", "merge-base", "--is-ancestor", o["design_head"], "HEAD"], path).returncode:
        return f"HEAD 가 승인된 설계 커밋 {o['design_head'][:12]} 위에 있지 않다"
    from . import oneshot_stuck
    fixture_from = o.get("fixture_from") or oneshot_stuck.approved_fixture_transition(spec, replay=True)
    base = fixture_from or o["design_head"]
    names = moved = changed(path, base)
    if fixture_from:
        if specs.sh(["git", "merge-base", "--is-ancestor", base, "HEAD"], path).returncode:
            return "픽스처 교정을 시작한 커밋과 현재 후보가 이어지지 않습니다"
        if not moved or (extras := sorted(set(moved) - set(o["contract"]))):
            return "승인된 기존 고정 파일에서 픽스처만 교정해야 합니다 — " + (", ".join(extras) if moved else "변경 없음")
        runner = {"command": o["runner"], "root": o.get("runner_root", ""), "contract": o["contract"], "config": []}
    else:
        runner = declared(path, final, shape(o), tools(o))
    if again:   # only the contract is committed here: the build's own changes stay for the build turn after
        names = [n for n in names if n in runner["contract"] + runner["config"]]
    # Pinned by class and name, by file only when named: a planned test outside them could be weakened unseen.
    tests = [t["test_name"].lower() for t in planned(spec)]
    mentions = lambda f: (path / f).is_file() and any(   # noqa: E731
        t in (path / f).read_bytes().decode("utf-8", "ignore").lower() for t in tests)
    if loose := [f for f in moved if f not in runner["contract"] + runner["config"] and mentions(f)]:
        return "계획 테스트 이름이 든 파일은 `contract` 에 적는다 — " + ", ".join(loose[:10])
    before = (snapshot(path, moved), head(path), moved)
    found = junit(path, run, spec, runner["command"])
    if why := red(spec, found, again):
        return why
    # A file the report names for a planned case is the case's file: one left out of `contract` is not pinned.
    if outside := sorted({source(path, c[2], runner["root"]) for c in found
                          if c[2] and any(named(t, c[1]) for t in tests)}
                         - set(runner["contract"])):
        return "계획 테스트 사례가 `contract` 에 없는 파일에서 나왔다 — " + ", ".join(outside[:10])
    if fixture_from and {tuple(c) for c in cases(spec, found)} != {tuple(c) for c in o["cases"]}:
        return "픽스처 교정 뒤 고정 검사 목록이 달라졌습니다"
    if (snapshot(path, moved), head(path), changed(path, base)) != before:
        return "계획 테스트를 돌리는 동안 작업트리가 바뀌었다"
    gate = o["gate"] if fixture_from else " && ".join([runner["command"].replace("{report}", REPORT), *runner["after"]])
    adapter = path / ".wiki" / "adapter.toml"
    try:   # every table but `[slots]` is kept as written; one that is there but unreadable is never replaced
        old = adapter.read_bytes().decode("utf-8") if adapter.exists() else ""   # its line endings as they are
        slots = tomllib.loads(old).get("slots", {})
    except (OSError, ValueError) as exc:
        return f"`.wiki/adapter.toml` 를 읽지 못했다 — 고쳐 두면 게이트를 그 `[slots]` 에 적는다 — {exc}"
    adapter.parent.mkdir(parents=True, exist_ok=True)
    adapter.write_text(connect.adapter_text({**slots, "gate_cmd": gate}, old), encoding="utf-8", newline="\n")
    names = sorted({*names, ".wiki/adapter.toml"})
    message = "Update the contract tests for the design the owner changed" if again else \
        "Write the contract tests before the backend"
    for args in (["add", "-A", "--", *names], ["commit", "-m", message, "--", *names]):
        if args[0] == "commit" and not specs.sh(["git", "diff", "--cached", "--quiet", "--", *names], path).returncode:
            break   # none of them differs from HEAD (a retold turn that kept the contract): HEAD is the tests' commit
        done = specs.sh(["git", *args], path)
        if done.returncode and "nothing to commit" not in done.stdout + done.stderr:
            raise ValueError(f"계약 테스트를 커밋하지 못했다 — {(done.stderr or done.stdout).strip()[-300:]}")
    if left := specs.sh(["git", "status", "--porcelain", "--", *names], path).stdout.strip():
        raise ValueError(f"계약 테스트 커밋 뒤에도 바뀐 파일이 남았다 — {left[:300]}")
    tests_head, pins = head(path), cases(spec, found)   # the last server command, before the watch is read
    if seen := oneshot_owner_data.read(spec["repo"]):   # after every server command: before the save
        return seen   # a retold turn finds the commit made and keeps it as the tests' commit
    scenarios = [f"{r['id']}: {r['text']}" for r in spec.get("requirements") or [] if r.get("postconditions")]
    oneshot_spec.saved(spec["repo"], done=spec.get("done") if o.get("retell_to") == "build-front" else [gate, *scenarios],   # R2's screens stay
                       # the record is version 2's now, whatever version the run started at
                       oneshot={"version": max(o.get("version", 1), 2), "stage": o.get("retell_to") or "build",
                                "retell_to": None, "fixture_from": None, "tests_head": tests_head, "contract": runner["contract"] + runner["config"],
                                "runner": runner["command"], "runner_root": runner["root"], "gate": gate, "cases": pins, "attempts": 0, "working": None})
    specs.note(run, f"계약 테스트 커밋 {tests_head[:12]} · 파일 {len(runner['contract'])}개 · 테스트 {len(pins)}개 고정")
    return ""


def head(path: Path) -> str:
    return specs.sh(["git", "rev-parse", "HEAD"], path).stdout.strip()


def built(path: Path, run, spec: dict, final: str) -> str:
    """A done-report meeting every item, the contract tests unchanged, the gate green on a clean HEAD, and
    every node id pinned at the tests commit passing: then the run moves to the backend review."""

    o = spec["oneshot"]
    from . import oneshot_answers as sent, oneshot_measure, oneshot_repair_diagnostic as diagnostic, oneshot_smoke
    terminal = o.get("terminal_result")
    if terminal and terminal["build_id"] == diagnostic.build_id(path):
        return "이 빌드는 등록 거부로 종료되었습니다. 동일한 근거로 재실행하거나 완료 처리할 수 없습니다."
    if diagnostic.requested(spec, final):
        if why := sent.unchanged(path, o, getattr(run, "token", None)) or pinned(path, o):
            return why
        verdict = diagnostic.prepare(path, run, spec, head(path))
        if not verdict["ok"]:
            return f"T156 사전 진단·일반 검사 실패 — {verdict['reason']}\n{verdict['tail']}"
        if why := held(path, run, spec, verdict):
            return why
        return sent.Again(f"일반 검사 완료 · {verdict['diagnostic']} · 완료 보고를 제출하세요")
    if why := sent.unchanged(path, o, getattr(run, "token", None)) or reported(spec, final) or pinned(path, o):
        return why
    try:
        answers = sent.answered(path, spec, final, getattr(run, "token", None))
        gate = run_as(o["gate"], o, path)   # the worktree as it is now: a file the build moved out is refused
        oneshot_measure.planned(path, spec, "HEAD")   # committed, as the screen reads it: never an ignored file
    except ValueError as e:
        return str(e)
    verdict = judged(path, run, spec, [gate], toolchain(spec))
    if not verdict["ok"]:
        return f"게이트 실패 — {verdict['reason']}\n{verdict['tail']}"
    if why := held(path, run, spec, verdict, lambda found: sent.ran(found, answers, o, path)) \
            or oneshot_measure.serve_check(path, run, spec) or oneshot_smoke.smoked(path, run, spec) \
            or (recorded := sent.passed(path, o, answers)) \
            and oneshot_owner_data.read(spec["repo"]):   # the gate, the health check, the smoke and `passed`'s Git read ran
        return why   # the watch is judged last, before the stage is saved
    # `working` names PR #1's push before its worker starts: a server that dies in between leaves it for `recover`.
    oneshot_spec.saved(spec["repo"], oneshot={"stage": "measure", "built_head": verdict["head"], "attempts": 0,
                                              "working": "publish", "fix": None, **recorded})
    specs.note(run, f"백엔드 빌드 통과 · {verdict['head'][:12]}" + (f" · 답한 발견 {len(answers)}개" if answers else ""))
    return ""


def judged(path: Path, run, spec: dict, commands: list[str], env: dict | None, **kw) -> dict:
    """`specs.judge` of `commands` in `env` as the server runs a gate: the output shows no secret `env` carries, and
    each command's JUnit report, which may quote one, is written outside the tree, counted and deleted after."""

    from .oneshot_listening import adapter_env
    from . import oneshot_repair_diagnostic as diagnostic
    env = {**(os.environ if env is None else env), **adapter_env()}
    producer = None
    if diagnostic.required(spec):
        candidate = kw.get("expect") or head(path)
        backend = run_as(spec["oneshot"]["gate"], spec["oneshot"], path)
        if not commands or commands[0] != backend:
            raise ValueError("T156 생산자와 요청된 일반 검사 명령이 다릅니다")
        producer = diagnostic.prepare(path, run, spec, candidate)
        if not producer["ok"] or len(commands) == 1:
            return producer
        suffixes = []
        for command in commands[1:]:
            if command == backend:
                continue
            prefix = command.removeprefix(backend).lstrip()
            if prefix == command.lstrip() or not prefix.startswith("&&"):
                raise ValueError("T156 이후 어댑터 검사에 고정된 일반 검사 접두사가 없습니다")
            suffixes.append(prefix[2:].lstrip())
        if not suffixes:
            return producer
        commands = suffixes
        kw["expect"] = candidate
    reports = [oneshot_spec.store(spec["repo"]).folder / "junit" / f"gate-{time.time_ns()}-{i}.xml" for i in range(len(commands))]
    reports[0].parent.mkdir(parents=True, exist_ok=True)
    try:
        verdict = specs.judge(path, [c.replace(REPORT, literal(r.as_posix())) for c, r in zip(commands, reports)], run.halt,
                              lambda text: specs.note(run, text), env=env, hide=oneshot_needs.hidden(spec, env), **kw)
        oneshot_calls.ran(spec, reports)
        if producer:
            verdict.update({k: producer[k] for k in ("gate_cases", "diagnostic", "diagnostic_sha256")})
        return verdict
    finally:
        for r in reports: r.unlink(missing_ok=True)  # noqa: E701


def held(path: Path, run, spec: dict, verdict: dict, also=lambda found: "") -> str:
    """Empty when every case pinned at the tests commit passes in a run of the pinned command, and `also` finds
    nothing wrong with that run's cases, and the run left HEAD and the worktree as the green gate saw them."""

    o = spec["oneshot"]
    if o.get("stage") in ("build-front", "pr") and deferred(o):
        approved = next((m for m in reversed(o.get("measures") or []) if m.get("head") == o.get("built_head")
                         and (m.get("owner") or {}).get("approve")), {})
        if why := missing_evidence(o, approved):
            return why
        if candidate_changed(path, approved["head"], verdict["head"]):
            return Remeasure("실측 뒤 구현이나 입력이 바뀌었다 — 현재 후보를 다시 빌드하고 실측한 뒤 승인한다")
    found = verdict["gate_cases"] if "gate_cases" in verdict else junit(path, run, spec, o["runner"])
    if why := green(o["cases"], found, deferred(o)) or also(found):
        return why
    if "diagnostic" in verdict:
        from . import oneshot_repair_diagnostic as diagnostic
        evidence = Path(verdict["diagnostic"])
        if not evidence.is_file() or diagnostic.digest(evidence) != verdict["diagnostic_sha256"]:
            return "T156 일반 검사에 전달한 진단 파일이 변경됐습니다"
    if head(path) != verdict["head"] or specs.dirty(path):
        return "계획 테스트를 돌리는 동안 작업트리가 바뀌었다"
    return ""


def reported(spec: dict, final: str) -> str:
    """Empty when the answer's `done-report` meets every item of the spec's `done`, or why not."""

    report = next((b for b in specs.blocks(final)[1] if b["name"] == "done-report"), None)
    if report is None or "error" in report or not specs.valid(report.get("value")):
        return "완료 보고(`done-report`)가 없거나 형식이 틀렸다 — 항목마다 item 과 pass 를 적는다"
    return specs.shortfall(report["value"], spec) or ""


def review_module():
    from . import oneshot_review   # it imports this module

    return oneshot_review


def reviewed(repo: str) -> None:
    from . import oneshot_publish   # PR #1, the real measurement, then the review; it imports this module
    oneshot_publish.begin(repo)


# A stage's turn: `(check, stop after the last refusal, its text, what follows a pass)`; later stages add theirs.
# After the tests, the build of the stage they hand on to (`oneshot_tell.retell` may send them before the frontend's).
STAGES = {"tests": (tested, "tests", tests_text, lambda repo: send(repo, (s := oneshot_spec.spec_of(repo))["oneshot"]["stage"],
                                                                  owner().next_build(s))),
          "build": (built, "gate", lambda spec: review_module().build_turn(spec), reviewed)}
work.ADMITS.append(admitted)
work.WAITS.append(ending)
