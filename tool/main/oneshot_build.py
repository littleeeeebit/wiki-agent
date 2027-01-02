"""oneshot S4: the contract tests first, then the build, each checked by the server rather than by the agent's word.

`docs/plans/oneshot/3-spec-backend.md` ("S4 — Backend build") is the design.
The turns are the ordinary work session's (`work.session`), sent as a `Turn`.
`specs._check` hands a oneshot spec's turn here in the stages `tests` and `build`.
Nothing here pushes or opens a pull request.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import tomllib
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import gpu_queue
import requirement_fidelity as fidelity

from common import errorlog, masked, worktree_home
from common.answer_blocks import BLOCK
from common.powershell_syntax import syntax
from fastapi import HTTPException
from workspace import create

from . import oneshot_omm_triage as triage, oneshot_exclusions as exclusions, oneshot_rrsi as rrsi
from . import omm_header, oneshot_dev_session
from . import (connect, oneshot, oneshot_android, oneshot_calls, oneshot_escalate, oneshot_fake, oneshot_gate_failure,
               oneshot_logs, oneshot_lost, oneshot_fix, oneshot_merge, oneshot_needs, oneshot_owner_data,
               oneshot_pins, oneshot_runtime, oneshot_slice, oneshot_spec, oneshot_storage, oneshot_stop_policy, oneshot_switch,
               oneshot_worktree_env as provision, runtime, specs, work)
from . import oneshot_measure_plan as measure_plan
from . import oneshot_convergence_progress as progress
from . import oneshot_convergence as convergence, oneshot_convergence_pause as pause, oneshot_harness, oneshot_measure_scope
from . import oneshot_repin_critic as repin_critic, oneshot_repin_witness as repin_proof
from . import oneshot_critic, oneshot_preflight
from .oneshot_evidence_files import plain
from .oneshot_measurement_evidence import measured, missing_evidence, zero_diff, zero_diff_fix_skips_measure
from .oneshot_ui_text import MOCK_SCOPE, SCREEN_SCOPE
from .oneshot_contract import (Remeasure, candidate_changed, cases, deferred,
                               evidence_contract, green, named as named, planned, red, reported,
                               review_cases, review_problem, review_regression, selector_problem)
from .oneshot_refusal import ProtocolRefusal, ProtocolWhy
from .oneshot_pins import pinned as pinned
from .oneshot_owner_data import floor_stopped, unless_stopped
from .oneshot_profile import charged, count_tool, environment, held as kind_held, kinds_of, shape, tool_key, tooled, turn_stage
from .query import ROOT, _lock as work_lock, hold

MAX_ATTEMPTS = 3
TRANSIENT_RETRY_WAIT = 5.0
FULL_GATE_REPAIR = {"stage": "build", "working": "build", "fix": "full_gate", "attempts": 0, "review_head": None}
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
    verify_head = ""   # server-only replay of a reviewed or explicitly approved commit
    prompt_chars = 0
    plan_notes = ""

    def __init__(self, chat, repo: str, stage: str, codex: bool) -> None:
        super().__init__(chat, task=True)
        self.repo, self.stage, self.codex, self.checked = repo, stage, codex, False
        self.author_calls = []
        self.lane = oneshot_slice.lane()   # pinned at send time: work and heartbeat threads start in an empty lane
        self.token = uuid.uuid4().hex   # names this turn's `inflight`, so a late end clears only its own
        Turn.alive.add(self.token)   # before `send` writes it: a token on record no live turn holds is stale
        self.sender = threading.get_ident()   # `work.begin` ends a turn it could not start on this thread
        self.ended = threading.Event()
        self.over = False   # its end has run, whatever it managed to write (`ending`)
        self._settled = False
        # The session is the worktree's, the person's turns included: this turn's closing block is its own.
        block = CLOSES.get(stage)
        self.closes = chat.settled = (re.compile(rf"^```(?:done-report|disposition|{block})[ \t]*\r?$", re.M).search
                                      if block else work.SETTLING.search)
        threading.Thread(target=oneshot.heartbeat, args=(oneshot_spec.store(repo), self.ended), daemon=True,
                         name=f"oneshot-beat-{repo}").start()

    def reply(self, text):
        if not getattr(self, "budget", None) and getattr(self, "stage", None) not in ("tests", "build"):
            yield from self._reply(text)
            return

        def expire():
            if not self.halt.is_set():
                self.expired = True
                self.halt.set()
                self.chat.stop(self.halt)

        def live_job(tree, *, session_pid):
            proc = getattr(self.chat, "_proc", None)
            pid = getattr(proc, "pid", session_pid)
            return gpu_queue.session_has_live_job(tree, session_pid=pid if isinstance(pid, int) else None)

        self.deadline = pause.TurnDeadline(
            getattr(self, "budget", None), repo=getattr(self, "repo", ""), lane=getattr(self, "lane", ""),
            worktree=getattr(self, "worktree", None), pinned_commands=getattr(self, "pinned_commands", ()),
            on_expire=expire, timer_factory=threading.Timer, gpu_probe=live_job)
        try:
            self.deadline.start()
            for ev in self._reply(text):
                self.deadline.on_event(ev)
                yield ev
        finally:
            self.deadline.stop()

    def _reply(self, text):
        # work.begin has already recorded the shared prompt. Keep launcher notes out of history.
        text += self.plan_notes
        if getattr(self, "parallel", False):
            from agent.chat_events import Event
            with oneshot_slice.at(self.lane):
                if result := _speculate(self, text):
                    yield Event("done", *result, session_id=self.chat.id, parent_id=self.chat.parent_id)
                    return
                if self.halt.is_set():
                    return
        # Exhaust the first stream so the stalled worker releases its job and the session lock.
        self.prompt_chars += len(text)
        timeout = None
        for event in super().reply(text):
            if (self.stage in ("tests", "build", "build-front") and event.kind == "error"
                    and event.meta.get("acp_prompt_timeout")
                    and not event.meta.get("stall_recovery_exhausted")):
                timeout = event
            else:
                yield event
        if timeout is None:
            return
        if self.halt.is_set() or runtime.stopping.is_set() or getattr(self, "disk_floor", None):
            yield timeout
            return
        timeout.kind = "progress"
        timeout.text += ". 기존 변경을 유지하고 새 연결로 한 번 이어갑니다."
        yield timeout
        yield from super().reply(
            "The previous Gemini connection timed out. Inspect current git status, commits and partial files "
            "before continuing this same task. Preserve completed work. Do not repeat external effects. "
            "Finish the remaining checks and return the required closing block.\n\n" + text)

    def settle(self) -> None:
        """The session's ordinary closing answers again, unless a later turn has set its own meanwhile."""

        if self._settled:
            return
        self._settled = True
        if getattr(self.chat, "settled", None) is self.closes:
            self.chat.settled = work.SETTLING.search
        # Release Antigravity's live worker and ACL leases once the build turn finishes; its saved session_id resumes on demand.
        if getattr(self.chat, "is_agy", False) and hasattr(self.chat, "close"):
            self.chat.close()

    def finish(self) -> None:
        try:
            self.closing()
        finally:
            self.over = True
            Turn.alive.discard(self.token)

    def _charge(self, current, done):
        if self.verify_head:
            return {}
        counts = {}
        for event in self.events:
            if event["kind"] == "tool":
                count_tool(counts, event.get("meta") or {})
        meta = done.get("meta") or {}
        seconds = time.time() - self.started_at
        spend = current.get("spend")
        # Parallel calls share the parent turn's wall time, but each has its own token bill.
        for report in getattr(self, "parallel_calls", {}).values():
            spend = charged(spend, self.stage, self.codex, report.get("cost_usd"), 0,
                            partial=bool(report.get("cost_partial")), meta=report)
        # The design consultation happens inside this work turn, with its own provider.
        for codex, elapsed, report in self.author_calls:
            seconds -= elapsed
            spend = charged(spend, "author", codex, report.get("cost_usd"), elapsed,
                            partial=bool(report.get("cost_partial")), meta=report)
        return {"spend": charged(spend, self.stage, self.codex,
                                 meta.get("cost_usd"), max(0, seconds),
                                 meta={**meta, "tool_counts": counts, "prompt_chars": self.prompt_chars})}

    def _pause_fields(self, current, mine):
        if mine and (deadline := getattr(self, "deadline", None)):
            return deadline.paused_fields(current)
        return {}

    def closing(self) -> None:
        super().finish()
        self.settle()
        if threading.get_ident() == self.sender:   # never started: no model ran, so nothing is charged
            self.unsent()
            return
        self.ended.set()
        done = next((e for e in self.events if e["kind"] == "done"), None)
        if not done:
            last = next((e["meta"] for e in reversed(self.events) if e["kind"] == "error" and
                         (e.get("meta") or {}).get("tokens")), {})
            done = {"meta": {**last, "tokens_partial": True}} if last else {}
        # A failed Claude result comes as `done` with `error` (a logged-out CLI's too); a refusal's carries an answer.
        error = next((e["text"] for e in reversed(self.events) if e["kind"] == "error" or e["kind"] == "done" and (
            e.get("meta") or {}).get("error") and not e["meta"].get("refused")), "") or "완료된 답이 없다"
        with oneshot_slice.at(self.lane):
            store = oneshot_spec.store(self.repo)
            with oneshot._lock:
                current = store.get()
                mine = (current.get("inflight") or {}).get("turn") == self.token
                paused = self._pause_fields(current, mine)
                current = {**current, **paused}
                self.rescue_paused = mine and self.checked and current.get("pause_for_rescue") and (
                    current.get("working") not in ("research", "retell") and not current.get("slices"))
                stop = self.end_fields(current, error) if mine else {}
                trial = rrsi.complete(current, self, done, time.time() - self.started_at) if mine else {}
                if mine and getattr(self, "server_cut", False):
                    pending = restart_point(current, stop, self)
                    if pending:
                        stop["stopped"] = pending
                store.put(**({"inflight": None} if mine else {}), **stop, **paused, **self._charge(current, done), **trial)
                if mine and not self.rescue_paused:
                    owner().answered(store)
            if mine and self.checked and self.stage == "build":   # the log copies its note named are read (plan 15b)
                oneshot_logs.removed(self.repo)

    def end_fields(self, current, error):
        if getattr(self, "expired", False) and current.get("working") == self.stage:
            return {"working": None, "stopped": convergence.escalation(current)}
        if self.rescue_paused:
            return oneshot_spec.rescue_stop(current)
        if self.checked or current.get("working") != self.stage:
            return {}
        own = getattr(self, "stop_detail", None)
        disk = getattr(self, "disk_floor", None)
        return {"working": None, "stopped": {
            **({"reason": "restart"} if runtime.stopping.is_set() else
               {"reason": "disk"} if disk else {"reason": "block"} if own else oneshot_lost.reason(error)),
            "detail": disk or own or f"작업 턴이 멈췄다 — {error}", "state": current.get("stage")}}

    def unsent(self) -> None:
        """`work.begin` refused the turn before it took it: no model ran, so nothing is charged."""

        self.settle()
        self.ended.set()
        try:
            with oneshot_slice.at(self.lane), oneshot._lock:   # the grant is cleared by `send`'s release, which follows on every way out
                store = oneshot_spec.store(self.repo)
                if (store.get().get("inflight") or {}).get("turn") == self.token:
                    store.put(inflight=None)
        finally:
            self.over = True
            Turn.alive.discard(self.token)


def restart_point(current, stop, run):
    """Only a cleanly interrupted model turn can continue. Never replay a gate or a human decision."""
    reason = stop.get("stopped") or current.get("stopped") or {}
    history = (current.get("rrsi") or {}).get("history") or []
    if (reason.get("reason") != "restart" or run.stage not in ("tests", "build")
            or current.get("stage") != run.stage or not run.experiment or run.verify_head
            or current.get("owner_watch") or current.get("owner_note") or current.get("pause_for_rescue")
            or getattr(run, "disk_floor", None) or getattr(run, "stop_detail", None)
            or (history and history[-1]["verdict"] == "interrupted")):
        return None
    try:
        stamp = revision_stamp(Path(run.chat.repo))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None   # The ordinary resume button remains available.
    decision = (current.get("inflight") or {}).get("experiment") or run.experiment
    return {**reason, "continue_scope": decision["scope"], "continue_stamp": stamp}


def revision_stamp(path: Path) -> str:
    tip = head(path)
    return rrsi.digest([tip, fixture_work(path, _real_changed(path, tip), [])])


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


def _with_slice_omm(stage: str, o: dict, text: str, spec: dict | None, slice_obj: dict | None,
                    chat=None, already_has_omm: bool = False) -> str:
    context_key = (stage, (slice_obj or {}).get("id"), o.get("slice") if o.get("resume_slice") else None)
    if already_has_omm or omm_header.has_header(text):
        if chat is not None:
            chat._omm_context = context_key
            chat._omm_due = False
        return text
    if not (spec and spec.get("worktree")):
        return text
    if not (o.get("resume_slice") or stage == "build-front" or (stage in ("tests", "build") and slice_obj)):
        return text
    if chat is not None:
        transition = getattr(chat, "_omm_context", None) != context_key
        if not transition and not bool(getattr(chat, "_omm_due", False)):
            return text
        chat._omm_context = context_key
        chat._omm_due = False
    touched = list(o.get("modules") or ()) if o.get("resume_slice") else list((slice_obj or {}).get("modules") or ())
    return text + "\n\n" + omm_header.pipeline_header(Path(spec["worktree"]), touched=touched)


def _fix_measure_prompt(spec: dict | None, o: dict) -> str:
    if not spec:
        return ""
    plan = None
    worktree = o.get("worktree")
    if worktree and Path(worktree).is_dir():
        target = oneshot_slice.find(spec, str(o.get("slice") or ""))
        plan = oneshot_fix._load_plan_for_fix(specs.sh, Path(worktree), target, o)
    ctx = oneshot_measure_scope.fix_measure_context(spec, plan)
    if not ctx["is_measure_fix"]:
        return ""
    parts = [f"Targeted measurement fix for {o['slice']} (base modules {o['modules']})."]
    if ctx["metric_ids"]:
        parts.append(f"Failed metrics: {ctx['metric_ids']}.")
    if ctx["modules"]:
        parts.append(f"Implicated modules from calls: {ctx['modules']}.")
    if ctx["chapter_ids"]:
        parts.append(f"Chapters: {ctx['chapter_ids']} (owns: {ctx['chapter_owns']}).")
    parts.append(
        "Change only allowed source paths (target module, chapter owns excluding other merged slices' exclusive "
        "files and frozen contracts) and non-frozen unit/regression tests (include the slice ID in new test filenames). "
        f"Leave pinned contracts intact. Defect: {o['implicated_by']}\n\n"
    )
    return " ".join(parts)


def scoped_turn(stage: str, o: dict, text: str, spec: dict | None = None, *,
                chat=None, already_has_omm: bool = False, turn=None) -> str:
    slice_obj = oneshot_slice.current(spec) if spec else None
    if stage == "build" and slice_obj and (dependencies := oneshot_slice.dependency_context(spec)):
        text += "\n" + dependencies
    # A local writer maintaining an existing plan can read the field reference on demand.
    if (stage == "build" and getattr(chat, "is_codex", False) and getattr(chat, "bypass", False)
            and spec and spec.get("worktree") and (Path(spec["worktree"]) / measure_plan.PLAN).is_file()):
        text = text.replace(_PLAN_FIELDS, _PLAN_REFERENCE, 1)
    if stage == "build" and slice_obj and (items := oneshot_slice.report_items(spec, slice_obj)):
        ids = [d.partition(":")[0] for d in items[1:]]
        text += ("\nFor this slice's done-report, keep the exact gate command as item 1. For the remaining "
                 "item fields use only these assigned IDs, once each, without copying the descriptions: "
                 + ", ".join(ids) + ". Give each its own pass and concrete evidence. The server resolves IDs "
                 "against the current approved requirements. Never claim a pending server check passed.\n")
    if stage == "tests" and o.get("revision") and (repair := o.get("fake_fix")):
        text = (f"Repair only the flagged contracts against the reviewed commit {repair['head']}. "
                "Compare the entire working tree with that commit. Preserve all other files exactly as reviewed. "
                "If a prior failed attempt reverted the build to an older design, undo that attempt as a whole "
                "before testing. Keep the preceding implementation and valid test work. Never reset the branch, "
                "discard owner edits or restore the original draft. The server reuses the frozen runner and "
                "runs both suites. Leave changes for the server to commit. End with oneshot-runner "
                '{"reuse":true}. This replaces the initial runner setup instructions.\n\n' + text)
    elif revision := o.get("revision"):
        text = (f"Owner-requested revision of delivered slices {revision['slices']}. The entire local draft "
                f"on top of {revision['base']} is an unverified input. Inspect the whole diff and the owner's "
                "current decisions. Keep existing behaviour and every unrelated regression. Reuse working code "
                "and existing libraries. No expected-answer shortcuts, prompt matching or fixture-specific branches. "
                "Do not publish, push, merge or edit the original checkout.\n\n") + text
        if modules := oneshot_slice.revision_modules(o):
            text = (f"Changed module contracts in docs/design/core.json: {', '.join(modules)}. Check the "
                    "affected interfaces of the imported diff. This does not assign future slices.\n" + text)
        if stage == "tests" and (prep := o.get("review_prep")):
            from . import oneshot_harness
            hp = oneshot_harness.profile(o, "build")
            holistic_note = (
                " Frontier holistic authorization: in addition to fixing the failed contract tests above, "
                "resolve ALL coupled production root causes named in the owner's active defect report / "
                "`defect-brief` in this SAME pass (and add focused unit/regression tests in non-frozen test "
                "files covering every `repro_steps` scenario) so no remaining user symptom is deferred to a "
                "separate round."
            ) if hp["unify_review_prep"] and (o.get("defects_pending") or o.get("last_defect_brief")) else ""
            text = ("The contract and runner are frozen. The server authorized production repair "
                    "for these failures: " + ", ".join(prep["failed"]) + "." + holistic_note + " Check the latest report "
                    "for new failures or mismatches between review and full runs before editing. "
                    "This replaces the tests-only restriction. Keep all frozen tests and configuration. "
                    "Do not alter the measurement plan. Run only a focused local reproducer if useful. "
                    'Close with oneshot-runner {"reuse":true}. The server runs the frozen review and '
                    "full suites. Do not run either suite yourself.\n\n" + text)
        elif stage == "tests":
            text = ("The server requires removal of all owner-excluded sources BEFORE any test execution. "
                    "Clean those imported references even in production and auxiliary tests, leaving these "
                    "edits uncommitted until build. A model name replacement alone is insufficient. Migrate "
                    "the affected request protocol, options and fallback behaviour in those files to the "
                    "approved design. Do not defer this migration. Leave other failures for the server. "
                    "Leave the review and full suites to the server. Return oneshot-runner even when "
                    "assertions fail. This is already authorized. No approval needed for red tests. "
                    "The server inherits the existing pins and freezes edited test sources. Declare "
                    "new tests, helpers and configuration. Keep supplementary regressions enabled even "
                    "if only these IDs are required by the active revision: "
                    + ", ".join(o.get("tests") or []) + ".\n\n" + text)
    elif o.get("resume_slice"):
        if stage == "tests" and o.get("unlocked_contracts"):
            unlocked = ", ".join(f"`{p}`" for p in o["unlocked_contracts"])
            kept = ", ".join(f"`{p}`" for p in o.get("contract") or [])
            text = (
                f"Targeted contract-fake fix for merged slice {o['slice']}. "
                f"Edit ONLY the unlocked contract test file(s): {unlocked}. "
                f"Keep the `oneshot-runner` block's `contract` + `config` exact ({kept}). "
                "Leave all other pinned contracts and unrelated production code intact.\n\n"
            ) + text
        else:
            measure_prefix = _fix_measure_prompt(spec, o)
            text = (measure_prefix or (
                f"Targeted fix for {o['slice']}. Change only its modules {o['modules']} and regression tests. "
                f"Include the slice ID in new test filenames (e.g. test_{o['slice'].lower()}_regression). "
                f"Leave pinned contracts intact. Defect: {o['implicated_by']}\n\n"
            )) + text
    elif stage in ("tests", "build") and slice_obj:
        text = (f"Current slice {slice_obj['id']}. Modules {slice_obj.get('modules')}, requirements {slice_obj.get('requirements')}, "
                f"verification {slice_obj.get('verify')}. Keep earlier contracts as regression tests. "
                "Do not implement later slices from the full design.\n\n" + text)
    # A gate retry may start a fresh chat with only the refusal.
    if stage == "build" and (failure := triage.smoke_guidance(o)) and failure not in text:
        text += failure
    notes = ""
    if (guidance := oneshot.METHOD_GUIDANCE.get(stage)) and guidance not in text:
        if turn is not None and stage in ("tests", "build"):
            notes = "\n\n" + guidance
        else:
            text = guidance + "\n\n" + text
    if stage == "build-front" and SCREEN_SCOPE not in text:
        text = SCREEN_SCOPE + (MOCK_SCOPE if (o.get("front") or {}).get("ui_improve") else "") + text
    if stage == "pr" and spec and not spec.get("writing") and oneshot_spec.PIPELINE:
        text += oneshot_spec.PIPELINE.sync(spec)
    text = _with_slice_omm(stage, o, exclusions.prompt(o) + text, spec, slice_obj, chat=chat, already_has_omm=already_has_omm)
    if stage in ("tests", "build") and slice_obj:
        notes += oneshot_slice.plan_context(spec, slice_obj)
    if turn is None:
        return text + notes
    turn.plan_notes = notes
    return text


def sendable(repo: str, store, stage: str, held) -> bool:
    """Whether a turn may be sent now: not stopped for its kind, not diverted by a queued word, tools resolved."""

    return not (stopped_for_kind(repo) or (not held and oneshot.diverted(store, stage))
                or not resolve_tools(repo, stage))


def _begin_turn(path, store, spec, o, text, lead, turn, release):
    chat = turn.chat
    note = o.get("owner_note")
    if turn.verify_head and (note or o.get("defects_pending")):
        turn.verify_head, text = "", build_text({**spec, "oneshot": o})
    warning = oneshot_owner_data.begin(turn.repo, path, store, turn.token, "", note, chat, turn)
    if getattr(turn, "disk_floor", None):
        return oneshot_owner_data.unsent(turn.repo, store, path, turn, release)
    if turn.verify_head:
        reason = "승인한 빌드 수정" if o.get("fix") == "measure" else "빌드 후보 검증"
        work.begin(path, chat, f"{reason} · 전체 게이트 검사 {turn.verify_head[:12]}", release, turn, replay="")
        return
    if o.get("fix") == "verify":
        store.put(fix=None, review_head=None)
    scoped = scoped_turn(turn.stage, o, text, spec, chat=chat, already_has_omm=omm_header.has_header(lead), turn=turn)
    if turn.stage == "build":
        with suppress(OSError, ValueError, subprocess.SubprocessError):  # Advice cannot block the handoff.
            scoped += _gate_input_note(path, spec, turn)
    omm_header.clear_if_present(chat, lead, scoped)
    directive = convergence.directive(o) if turn.stage in ("tests", "build") else ""
    work.begin(path, chat, warning + lead + directive + rrsi.context(o, turn.experiment, prompt=scoped) + scoped, release, turn)
    oneshot_switch.taken(store, "build")


def _finish_budget(path, spec, store, o, stage="build"):
    """Only the current, approved, fully measured build may advance to independent review."""
    from . import oneshot_measure as measure
    best = o.get("best_measured") or {}
    candidate = best.get("head")
    last = measured(o, candidate)
    score = rrsi.measured_score(last) if last else None
    row = oneshot_slice.current(spec)
    if (candidate and candidate == o.get("built_head") and score and last.get("status") in ("passed", "owner")
            and not last.get("error") and last.get("tests_head", o.get("tests_head")) == o.get("tests_head")
            and all(s.get("total_metrics") and not s.get("violations")
                    and len(s["passed_metrics"]) == s["total_metrics"] for s in (best, score))
            and set(best["passed_metrics"]) <= set(score["passed_metrics"])
            and not any(o.get(k) for k in ("pending_review_findings", "defects_pending", "owner_note", "conflicts",
                                           "review_head", "fake_fix", "fix_merge"))
            and not (o.get("rrsi") or {}).get("deferred_p1")
            and not any(r.get("head") == candidate and r.get("verdict") == "refuse" for r in o.get("reviews") or [])
            and not (row and oneshot_merge.gated(row, candidate, {"verifying": True, "measured": True}))
            and head(path) == candidate and not specs.dirty(path) and not pinned(path, o)
            and not measure.pre_problem(spec, store.folder)):
        return measure.resume_review(spec["repo"], store, o, o["measures"])
    _budget_handoff(spec["repo"], store, o, stage)


def _budget_handoff(repo, store, o, stage):
    convergence.handoff_or_stop(repo, store, o, kind="check", stage=stage,
                                why=progress.build_failure(o), stop=STAGES[stage][1])


def _repair_turn(o, stage, text, verify_head):
    from .oneshot_answers import Composed

    if getattr(text, "first_review_repair", False) and convergence.wall_expired(o) and not progress.exhausted(o):
        # The first review repair still runs once on a legacy over-budget slice, without resetting it.
        return False
    # A refusal can request another turn without charging an attempt (e.g. a missing commit).
    return (stage in ("tests", "build") and not verify_head
            and (isinstance(text, Composed) or o.get("fix") in ("measure", "review", "plan", "moved", "full_gate")
                 or bool(o.get("attempts") or o.get("fake_fix") or o.get("review_prep"))))


def _turn_guard(store, path, turn, o, base):
    if turn.stage in ("tests", "build"):
        with suppress(Exception):   # optional feedback must never prevent a turn from starting
            import oneshot_guard_hook

            pins = set(oneshot_pins.pinning(o)[1]) - oneshot_pins.review_cited_unit_tests(o) if turn.stage == "build" else set()
            return oneshot_guard_hook.activate(store.folder, path, turn.stage, pins, base, turn.token)


def send(repo: str, stage: str, text: str, held=None, *, verify_head: str = "") -> None:
    """One work turn for `stage` in the spec's worktree, answering only the refusal its `text` was `composed` with;
    a turn that cannot be sent stops the stage, and the instruction the person queued for the worktree goes then.
    `held`: the hold a rewrite hands on, so no turn comes between; let go on any way out that sends no turn."""

    let_go = held or (lambda: None)
    try:
        oneshot_dev_session.close(repo)
        store = oneshot_spec.store(repo)
        if not sendable(repo, store, stage, held):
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

    repairing = _repair_turn(o, stage, text, verify_head)
    if repairing and convergence.exhausted(o):
        try:
            following = _finish_budget(path, spec, store, o, stage)
        finally:
            held()
        if following:
            following()
        return

    clear_guard = None
    investigation = getattr(text, "investigation", None)

    def release() -> None:   # the grant and the closing block go before the tree does: the next turn there,
        try:   # a person's included, never finds them set (`work.run_turn` lets go first)
            if clear_guard:
                with suppress(Exception):
                    clear_guard()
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
        with pause.suspend(repo, "runtime_lock"):
            provision.prepare_worktree(path, stage, o, connect.adapter_text)
            due = getattr(text, "refusal", None)   # bound to this turn alone
            try:
                provision.requested(path, o)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                text += "\nRepair the scoped runtime request before rerunning checks: " + errorlog.redact(str(exc))[:480]
        cfg = oneshot.role_config("build", store)
        chat = work.session(path, cfg["model"], cfg["effort"], False, "build")   # a build session, marked (plan 15a)
        turn = Turn(chat, repo, stage, codex)
        turn.worktree = path
        turn.pinned_commands = (o.get("runner"), o.get("review_runner"), o.get("after_measure_runner"))
        turn.verify_head = verify_head
        base = head(path)
        # Toolchain setup can run before there is a test contract or a candidate to search.
        setup = stage == "tests" and not any(o.get(k) for k in ("design", "design_head", "tests_head", "rrsi", "review_prep", "fake_fix"))
        turn.experiment = {} if verify_head or setup else rrsi.plan(o, stage, base, MAX_ATTEMPTS)
        if investigation and turn.experiment:
            turn.experiment["investigation"] = investigation
        lead = oneshot_switch.lead(store, "build")   # read while the stop it names is still saved (plan 21a)
        with oneshot._lock:   # one step against `unstuck`, which reads and clears an ended turn's marks under it
            store.put(answering={**(store.get().get("answering") or {}), "build": {"model": cfg["model"], "effort": cfg["effort"]}},
                      working=stage, stopped=None, turn_head=base,   # the HEAD the turn starts on, for `checked`
                      inflight={"role": stage, "codex": codex, "sent": time.time(), "turn": turn.token,
                                **({"experiment": turn.experiment} if turn.experiment else {}), **oneshot.flying("build", store)},
                      sent_refusal=due and {**due, "turn": turn.token}, owner_note=None,
                      last_build_retry=getattr(text, "retry", None),
                      **({"defects_pending": []} if stage in ("build", "build-front") else {}))   # carried (`told`)
            grant = stage in GRANTS and GRANTS[stage](spec)   # set as the turn starts, a resumed one included, naming
            if grant or spec.get("adapter"):   # the turn: it opens the adapter only while that turn is `inflight`
                oneshot_spec.saved(repo, adapter=turn.token if grant else False)   # (`guard_grant.live`); its end clears it
        if repairing:
            turn.budget = {**convergence.budget(store.get(), repo=repo, lane=turn.lane),
                           "enforce_deadline": convergence.enforce_deadline(o)}
            turn.parallel = stage == "build" and rrsi.parallel(o)
        clear_guard = _turn_guard(store, path, turn, o, base)
        _begin_turn(path, store, spec, o, text, lead, turn, release)
    except BaseException as exc:
        oneshot_owner_data.unsent(repo, store, path, turn, release, exc)


def _speculate(turn, prompt):
    """Ask read-only builders for patches. Only the selected report enters the ordinary build checks."""
    from . import oneshot_measure as measure
    spec = oneshot_spec.spec_of(turn.repo)
    store = oneshot_spec.store(turn.repo)
    o, path = spec["oneshot"], Path(spec["worktree"])
    hide = getattr(turn.chat, "hide", None)
    turn.parallel_calls = {}

    def ask(tree, label, instruction):
        try:
            answer, meta, _ = oneshot.ask(store, "build", instruction, prompt, where=tree, halt=turn.halt, hide=hide)
        except oneshot.Failed as exc:
            turn.parallel_calls[label] = exc.meta
            raise
        meta.pop("streamed", None)
        turn.parallel_calls[label] = meta
        return masked(answer, hide)

    def diagnose(tree):
        answer = ask(tree, "diagnosis", "Diagnose the stalled measurement. Return only a JSON object with exactly "
                     "A and B. Each must specify a layer and a mechanism as strings. Give two strictly orthogonal "
                     "repairs with distinct layers and distinct causal mechanisms. No code or closing blocks.")
        return json.loads(answer.strip().removeprefix("```json").removesuffix("```"))

    def build(tree, label, idea):
        answer = ask(tree, label, f"Implement only hypothesis {label} {json.dumps(idea, ensure_ascii=False)}. "
                     "Read the detached source. Return one fenced diff block with a minimal git unified diff, "
                     "then the required diagnosis and done-report for the patched code. The host will apply, "
                     "commit and test it. Preserve pinned tests, measurement scripts and the measurement plan.")
        match = re.search(r"^```diff[ \t]*\r?\n(.*?)^```[ \t]*\r?$", answer, re.M | re.S)
        if not match or turn.halt.is_set():
            return None
        report = answer[match.end():].strip()
        if reported(spec, report):
            return None
        patch = tree.parent / f"{label}.patch"
        patch.write_bytes(match[1].encode("utf-8"))
        rrsi._git(tree, "apply", "--index", "--recount", str(patch))
        rrsi._git(tree, "commit", "-m", f"Repair measured failure ({label})")
        return report, label

    def evaluate(tree, candidate):
        paths = committed_changed(tree, o["built_head"])
        if frozen.intersection(map(Path, paths)) or pinned(tree, o):
            return None, "Changed pinned checks or measurement scope"
        trial = {**spec, "worktree": str(tree), "oneshot": {**o, "worktree": str(tree), "built_head": candidate,
                                                           "episode_from": None, "build_repair": None}}
        if o.get("resume_slice"):
            check_scope(tree, trial, paths)
        with pause.suspend(turn.repo, "runtime_lock"):
            provision.hydrate(tree)
            provision.requested(tree, o)
        run = SimpleNamespace(halt=turn.halt, chat=turn.chat, put=turn.put)
        if o.get("review_runner"):
            _, cases_run, why = _offline_build(tree, run, trial, plan)
            why = why or green((o.get("review_cases") or []) + review_regression(trial), cases_run)
        else:
            why = green(o["cases"], junit(tree, run, trial, o["runner"], review=True))
        if why or cancelled():
            return None, "Offline gate refused the candidate"
        if "app" in plan:
            # Resolve worktree tools inside this trial and keep the offline checks credential-free.
            package = _package_command(tree, trial, plan["app"])
            if not package or not judged(tree, run, trial, [package], review_env(tree, trial, plan, consumer=False),
                                         review=True, expect=candidate)["ok"]:
                return None, "Could not package the candidate"
        return measure.speculative_score(trial, plan, tree.with_name(tree.name + "-probe"), turn.halt,
                                         criteria_plan=criteria_plan)

    def cancelled():
        latest = store.get()
        return (turn.halt.is_set() or runtime.stopping.is_set() or latest.get("stopped")
                or (latest.get("inflight") or {}).get("turn") != turn.token or latest.get("defects_pending")
                or owner().due(latest) or latest.get("built_head") != o["built_head"]
                or measure.changes(turn.repo, secrets) != since or oneshot_owner_data.read(turn.repo))

    try:
        plan = measure_plan.planned(path, spec, o["built_head"])
        episodes = oneshot_measure_scope.speculative_episodes(spec, plan)
        if not episodes or plan.get("listen") or plan.get("watch") or plan.get("clips"):
            return None
        if "app" in plan and not _package_command(path, spec, plan["app"]):
            return None  # Detached trials have no previous full build to reuse.
        measure.require_inputs(spec, plan)
        secrets = measure.reads(spec, plan)
        since = measure.changes(turn.repo, secrets)
        criteria_plan = plan
        plan = {**plan, "episodes": episodes}
        _, frozen, allowed = _repair_scope(spec)
        frozen.update(allowed)
        specs.note(turn, "실측 수리 정체 · 독립 가설 A/B 비교")
        result = rrsi.speculate(path, store.folder, {**o, "branch": spec.get("branch") or o.get("branch")},
                                diagnose, build, evaluate, cancelled)
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError, HTTPException) as exc:
        specs.note(turn, f"가설 비교 중단 · {type(exc).__name__} · 일반 수리로 전환")
        return None
    if result:
        (report, label), forbidden = result
        with oneshot._lock:
            store.put(rrsi={**(store.get().get("rrsi") or {}), "forbidden_paths": forbidden})
        specs.note(turn, f"가설 {label} 채택 · 전체 빌드 검사")
        return report, turn.parallel_calls.pop(label)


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
            if isinstance(spec, dict) and spec.get("oneshot") and oneshot_slice.by_tree(spec, key):
                return entry.name, spec   # a slice's or fix's own worktree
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
        lane = lane_of(spec, path)
        with oneshot_slice.at(lane):
            if lane:
                spec = oneshot_spec.spec_of(repo)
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

    raw_spec = oneshot_spec.raw(repo)
    o = raw_spec.get("oneshot") or {}
    lane = oneshot_slice.lane()
    if not lane:
        sid = o.get("active_slice") or ""
        if sid and (not o.get("stopped") or not o.get("screen")) and (oneshot_slice.find(raw_spec, sid) or {}).get("stopped"):
            lane = sid   # a stopped slice's own lane: its tree and its turn are the slice's
    with oneshot_slice.at(lane):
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

    env = oneshot_needs.gate_env(spec, oneshot_android.build_env() if "android" in kinds_of(spec["oneshot"]) else None)
    return {**(os.environ if env is None else env), **oneshot_runtime.shared_env(spec.get("repo"))}


def smoke_input_changed(spec: dict, escalation: dict) -> bool:
    """A new input for the blocked smoke makes retrying this build a different attempt."""
    o = spec["oneshot"]
    revision = o.get("smoke_revision") or {}
    return bool(o["stage"] == "build" and revision.get("id")
                and revision["id"] == (escalation.get("escalation") or {}).get("target")
                and revision["ts"] > escalation["ts"] and revision["env"].upper() not in exclusions.dropped(spec)
                and oneshot_needs.has_secret(spec["repo"], revision["env"]))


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
            "`scripts/test.ps1`. A command starting any other program is refused and nothing runs. "
            "Do not install or change host build tools. Project runtime setup stays local. "
            "If the isolated shell cannot reach the registry or linker, finish the project runner and let the "
            "server gate run it. Use the gate output to repair actual failures. Never copy another project's "
            f"lockfile, pin withdrawn packages or use unrelated repositories as dependency sources.\n\n{names}\n")


def owner() -> object:
    from . import oneshot_tell   # it imports this module; what every work turn is told of the owner
    return oneshot_tell


def _rescue_tests_guidance(spec: dict, s: dict) -> str:
    rescue = spec["oneshot"].get("rescue") or {}
    parts = []
    if s.get("contract"):
        parts.append(f"\nRecreate only {s['id']}'s planned tests. Keep these assigned contract paths: {s['contract']}. "
                     f"The historical sources are at {rescue['from_tests_head']}.")
    else:
        parts.append(f"\nRecreate only {s['id']}'s planned tests. "
                     f"The historical sources are at {rescue['from_tests_head']}.")
    if s["id"] != rescue.get("core") and oneshot_slice.merged(spec):
        parts.append("\nEarlier merged slices may already include production implementation on `main`. "
                     "Do not edit production code or delete merged files; recreated planned tests that run "
                     "with zero skips and pass immediately against `slice_base` are accepted.")
    elif not s.get("tests_head") and repinning(spec["oneshot"]):
        parts.append("\nThe rescued core already includes implementation. Re-pin its checkpoint tests and config. "
                     "Planned tests may already pass. Keep their assertions and report every planned case.")
    parts.append("\nHistorical tests at that commit may contain stand-ins or local fake servers for normal "
                 "external calls. Do NOT copy fakes for normal happy-path flows; rewrite normal flows to call "
                 "the real services. Keep a local fault-injection harness only when verifying an explicit "
                 "error/edge response (e.g., HTTP 429, empty HTTP 200, CAPTCHA, timeout) that cannot be forced "
                 "on a live server.")
    if spec["oneshot"].get("source_exclusions"):
        parts.append("\nUse only services allowed by the current owner exclusions. An old fixture, "
                     "key, test or approved checkpoint cannot authorize a removed source. "
                     "If a required test conflicts, report the contract and request a design repair before execution.")
    return "".join(parts)


def _needs_review_runner(spec):
    return any(t.get("execution") == "review" for t in planned(spec)) or bool(review_regression(spec))


def tests_text(spec: dict) -> str:
    o = spec["oneshot"]
    kind = shape(o)
    fake_fix = o.get("fake_fix")
    tests = planned(spec)
    if fake_fix and o.get("runner"):
        flagged = {b for it in fake_fix.get("items") or [] for b in (it.get("breaks") or [])}
        narrowed = [t for t in tests if t.get("id") in flagged]
        if narrowed:
            tests = narrowed
    text = oneshot.prompt("tests", kind).replace("{tests}", json.dumps(tests, ensure_ascii=False, indent=2)) \
        .replace("{profile}", environment(o)).replace("{tools}", tools_text(o)) \
        .replace("{needs}", oneshot_needs.told(spec))
    frozen_review = bool(o.get("review_runner") and (fake_fix or o.get("review_prep")))
    if _needs_review_runner(spec) and not frozen_review:
        text += ("\n\nAdd review_command to oneshot-runner, with one {report} placeholder. Keep command as "
                 "the complete suite including every review case. Select only the execution=review cases and "
                 "merged review regressions for review_command with identical JUnit classname, name and file. "
                 "Run real local production logic without live calls, secrets, GPU jobs, packaging or staging. "
                 "Drive selection from per-test declarations or a pinned manifest. Reject missing, conflicting "
                 "or duplicate entries. Do not hard-code a case count, ID list or machine path in the runner. "
                 "Pin the selectors, scripts and configuration for both commands in config. Merged review cases: "
                 + json.dumps(review_regression(spec), ensure_ascii=False))
    if o.get("review_upgrade"):
        text += ("\nThis is an existing implementation. Add only the review selector. Keep all contract tests, "
                 "case identities, root and the entire full gate unchanged. Only edit runner configuration or "
                 "add new config files. Do not change product code or commit. Existing runner and pins: "
                 + json.dumps({k: o.get(k) for k in ("runner", "runner_root", "gate", "contract", "runner_config")}, ensure_ascii=False))
    if fake_fix:
        text = oneshot_fake.tests_prompt(fake_fix) + text
    if handoff := spec.get("maintenance_handoff"):
        text += "\n\nMaintenance handoff for this tests turn:\n" + handoff
    if o.get("review_prep"):
        text += ('\nThe server froze the tests and commands. Repair production causes only. '
                 'Return oneshot-runner {"reuse":true}.')
    elif o.get("revision") and not o.get("fake_fix"):
        text += ("\nValidate the supplied implementation against the changed design and every assigned test ID. "
                 "This draft can be incomplete. Do not restore withdrawn services or historic contract files. "
                 "Re-pin all assigned contracts and configuration, including their support files. Preserve the "
                 "full command and all unaffected tests. Before executing ANY command that runs the project, "
                 "remove prohibited sources and retired model choices also from imported files containing those "
                 "references, including production. This is the only exception to tests-only edits. Leave those "
                 "repairs uncommitted for the build. No other production changes until build. "
                 "Leave measurement plan updates for build. Do not launch measurement or pre-measurement here. "
                 "Expected assertion failures against the draft are valid red tests. A known gap already "
                 "covered by the new design is not a decision for the author. Return the runner now. "
                 "The server runs any full suite after offline review and grants production repair on red. "
                 f"Existing full command: {spec['oneshot']['runner']}.")
    elif o.get("rescue") and (s := oneshot_slice.current(spec)):
        text += _rescue_tests_guidance(spec, s)
    need_evidence = not (fake_fix and o.get("runner")) or any(t.get("after_measure") for t in tests)
    return owner().tests_told(o, text.replace("{toolchain}", toolchain_text(spec)) if kind == "android"
                              else text) + (evidence_contract(o) if need_evidence else "") + oneshot_owner_data.resources_text(spec)


# Every build turn ends on the real measurement it must be ready for (`oneshot_measure`).
MEASURE_GUIDE = ROOT / "tool/prompts/oneshot-measure-contract.md"
MEASURE_CONTRACT = MEASURE_GUIDE.read_text(encoding="utf-8")
_PLAN_FIELDS = MEASURE_CONTRACT[MEASURE_CONTRACT.index("### Measurement plan fields"):
                                MEASURE_CONTRACT.index("### Resource declarations")]
_PLAN_REFERENCE = (
    f"Use the existing `{measure_plan.PLAN}` as the starting point. Before editing a field, read its "
    f"section in the server's read-only reference `{MEASURE_GUIDE}` under 'Measurement plan fields' "
    "or 'Optional server-run evaluations'. Keep all approved calls, scenarios and thresholds. "
    "Never run pre_measure or real measurement in the build shell. Leave credentials with the server.\n\n"
)
_COMPACT_MEASURE_CONTRACT = (
    f"\n## Measurement & repair invariants (compact; full guide at `{MEASURE_GUIDE}`)\n"
    f"- Existing `{measure_plan.PLAN}` already defines the measurement plan. Keep all approved calls, "
    "scenarios, thresholds, and `dev_ui` isolation rules (`ONESHOT_MEASURE=auto|owner` never mounts `dev_ui`). "
    f"Read `{MEASURE_GUIDE}` only if you must edit `{measure_plan.PLAN}`.\n"
    "- Preserve existing coverage of constrained and sparse pools, specific requests, safe impossible cases and "
    "stateful follow-ups. Verify every item. Fail on any prohibited or unverified "
    "item, UNKNOWN/error dumps or recall collapse (empty results or 4xx/5xx on feasible requests).\n"
    "- Preserve report.json `timings` and `violations`, episode `max_step_seconds` and the `minutes` idle guard.\n"
    "- Never run `pre_measure`, real `ONESHOT_MEASURE` commands, or server-only secret `smoke` stages in the "
    "build shell; commit changes and let the server run full gate, startup/health, smoke, and real episodes.\n"
    "- Fix the cause, never the watch. Keep timeouts and watchdogs intact. Every record in the log "
    "must reflect real actions. Keep `{data}/oneshot-state.json` accurate. Rebuild only what changed. "
    "Preserve caches and runtimes.\n"
)


def _measurement_targets(o):
    if o.get("fix") == "review":
        review = review_module()
        ref, sent = review._resolve_pending_ref(o)
        if ref:
            ref = {**ref, "findings": [ref["findings"][i] for i in sent]}
        elif not (ref := review.standing(o)):
            return []
        return [f.get(k) or "" for f in review.blocking(ref, o) for k in ("location", "file")]
    last = (o.get("measures") or [{}])[-1]
    if last.get("head") != o.get("built_head") or last.get("status") != "failed":
        return []
    return [v.get(k) or "" for v in last.get("violations") or [] if isinstance(v, dict)
            and v.get("kind") == "contract" for k in ("scenario", "detail")]


def _repair_scope(spec):
    """Read the original command so a repair cannot move its own measurement boundary."""
    o = spec["oneshot"]
    base = (o.get("review_head") if o.get("fix") == "review" else None) or o.get("built_head")
    protected = {Path(measure_plan.PLAN)}
    if base and (tree := spec.get("worktree")):
        rev = measure_plan.plan_revision(spec, base)
        raw = measure_plan.committed(Path(tree), rev, measure_plan.PLAN)
        plan = measure_plan.strict(raw.decode("utf-8")) if raw else {}
        if command := (plan.get("measure") or {}).get("command"):
            # The last command owns {out}. Match its paths even after a rename or deletion.
            words = shlex.split(links(command)[-1].replace("\\", "/"))
            for word in words:
                if word.startswith("-") or "{out}" in word:
                    continue
                path = Path(posixpath.normpath(word))
                if path.is_absolute() and path.is_relative_to(tree):
                    path = path.relative_to(tree)
                if not path.is_absolute() and ".." not in path.parts and (path.suffix or "/" in word or (Path(tree) / path).is_file()):
                    protected.add(path)
            for flag, module in zip(words, words[1:]):
                if flag == "-m" and all(part.isidentifier() for part in module.split(".")):
                    protected.add(Path(module.replace(".", "/") + ".py"))
    targets = "\n".join(_measurement_targets(o)).replace("\\", "/")
    allowed = {p for p in protected if re.search(r"(?<![\w./-])(?:\./)?" + re.escape(p.as_posix()) + r"(?![\w./-])", targets)}
    if re.search(r"\bmeasure\.command\b", targets):
        allowed = protected
    return base, protected - allowed, allowed


def _repair_prompt(spec):
    o = spec["oneshot"]
    if o.get("fix") not in ("measure", "review"):
        return ""
    passed = next((m["head"] for m in reversed(o.get("measures") or []) if m.get("head")
                   and m.get("status") == "passed" and not m.get("partial") and not m.get("manual")), "")
    baseline = f"the last passing build `{passed}`" if passed else "the previous build"
    if (back := ((o.get("rrsi") or {}).get("rollbacks") or [None])[-1]) and back["restored"] == o.get("built_head"):
        baseline = f"the restored build `{back['restored']}`. {back['rule']} Recheck the original failure"
    text = ("\nKeep a minimal diff at the failing boundary. Preserve working architecture and unrelated modules. "
            f"Compare the just-changed files with {baseline} and the review findings. Verify whether "
            "the change caused the failure or an external timeout was transient before widening scope. "
            "Put new unit and regression tests in the fast offline test suite. ")
    if owner().active_measure_gap(o):
        return text + "Limit measurement edits to the active `measure_gap`. Preserve all existing checks.\n"
    if _measurement_targets(o):
        _, _, allowed = _repair_scope(spec)
        if allowed:
            return text + "Only fix the explicit measurement finding in " + ", ".join(sorted(p.as_posix() for p in allowed)) + ".\n"
    return text + ("Do not edit or expand `.wiki/measure.json` or the `measure.command` script. "
                   "Do not add live scenarios, calls, checks or measurement helpers.\n")


def call_contract(spec: dict, path: Path) -> dict:
    inherited = measure_plan.inherited_calls(spec, path, oneshot_slice.current(spec))
    if not inherited:
        return {}
    _, allowed, _, _ = measure_plan.slice_scope(spec, spec["oneshot"])
    local = measure_plan.outside_ids(allowed)
    extra = {mid: sorted(calls - local) for mid, calls in inherited.items()
             if isinstance(mid, str) and measure_plan.MID.fullmatch(mid) and calls - local}
    return {"inherited_calls": extra, "call_guidance": oneshot_preflight.CALL_GUIDANCE} if extra else {}


def build_text(spec: dict) -> str:
    from . import oneshot_repair_diagnostic as diagnostic
    o = spec["oneshot"]
    kind = shape(o)
    text = oneshot.prompt("build", kind).replace("{tests_head}", o["tests_head"]).replace("{gate}", o["gate"]) \
        .replace("{contract}", "\n".join(f"- `{f}`" for f in o["contract"])).replace("{tools}", tools_text(o)) \
        .replace("{needs}", oneshot_needs.told(spec))
    text += repin_proof.context(o)
    if oneshot_harness.profile(o, "build")["tier"] == "frontier":
        text += ("\n\nFix the root cause and run focused local regression tests for the affected behavior. "
                 "Commit promptly once they pass and submit the required report. Leave the full suite, "
                 "packaging, smoke and Measure-First runs to the server. Avoid repeated live exploration.")
    if o.get("revision") and o.get("later"):
        text += ("\nRecheck these deferred findings against the owner's current measurement. Features needed "
                 "to exercise the accepted outcomes in the development workbench belong to this build. "
                 "Implement those now, leaving only unrelated release UI work for later:\n"
                 + "\n".join(f"- {f['location']} {f['what']}" for f in o["later"]))
    if o.get("fix") == "full_gate":
        failure = o.get("last_gate_failure") or {}
        text += ("\n\nThe full gate failed before final review. Fix the cause, run focused checks and commit the repair. "
                 "The server will run the full gate on the repaired commit before measuring again.\n"
                 + progress.safe_text(failure.get("detail") or failure.get("matched"), resume_mask(spec)))
    if o.get("fix") == "review":
        text += ("\n\nFor this review repair use focused local checks of the changed behaviour. "
                 "Describe what you actually checked in done-report. Do not launch the full suite or start measurement. ")
        if runner := o.get("review_runner"):
            text += f"The server verifies the review cases. Do not run `{runner}` yourself. "
        if oneshot_slice.verifying(spec):
            text += "The server runs the full gate, smoke and real measurement before final review. "
        else:
            text += "The server runs a preliminary review first, then full verification. "
        text += ("A rebuttal with oneshot-answers requires immediate full verification of its new regression test. "
                 "If rejecting a review finding instead of editing, commit a new pinning test and return one fenced "
                 '`oneshot-answers` JSON list: `[{"area","location","evidence","breaks":["R.."],"test":"path::name"}]`.\n')
    if oneshot_slice.current(spec) and not o.get("cases") and oneshot_slice.merged(spec):
        text += ("\n\nThis slice has no pinned planned contract cases. Verify every module and requirement of this "
                 "slice against HEAD. If any implementation is missing, implement it with tests and commit. "
                 "Finish without new commits only when every requirement is already completely implemented on `main` "
                 "and all gates, regression tests and smoke checks pass.")
    if (revision := o.get("smoke_revision")) and revision.get("id"):
        text += (f"\n\nMeasurement input {revision['id']} (`{revision['env']}`) changed at {revision['ts']}. "
                 "The server reloads it for smoke and measurement. Verify the result before claiming success.")
    if handoff := spec.get("maintenance_handoff"):
        text += ("\n\nThe previous server stopped for the reason below. Use the current server contract in this "
                 "turn to complete the remaining product work. Recheck any earlier claim of missing support.\n\n" + handoff)
    tree = spec.get("worktree")
    if tree and (contract := call_contract(spec, Path(tree))):
        text += "\n\n" + contract["call_guidance"] + "\n" + json.dumps(contract["inherited_calls"])
    has_existing_plan = bool(tree and (Path(tree) / measure_plan.PLAN).is_file())
    measure_section = (
        _COMPACT_MEASURE_CONTRACT
        if has_existing_plan and (o.get("measures") or o.get("fix") in ("review", "measure"))
        else "\n" + MEASURE_CONTRACT
    )
    if o.get("fix") != "review":
        measure_section = measure_section.partition("## When the review sent this build back")[0]
    return owner().told(o, text.replace("{toolchain}", toolchain_text(spec)) if kind == "android" else text) \
        + measure_section + _repair_prompt(spec) + evidence_contract(o) + oneshot_owner_data.resources_text(spec) \
        + (diagnostic.REQUEST if diagnostic.required(spec) else "") + triage.prompt(spec)


def begin(repo: str) -> None:
    """After R1's approval: the tests-first turn."""

    if not stopped_for_kind(repo):
        spec = oneshot_spec.spec_of(repo)
        if not owner().upgrade_review(spec):
            send(repo, "tests", tests_text(spec))


def integrate_plan(spec, approved):
    release = hold(work._busy, work_lock, spec["worktree"], "작업트리를 다른 턴이 쓰고 있다")
    try:
        root = Path(specs.channels.repo_for(spec["repo"]))
        oneshot_fix.integrate_plan(specs.sh, root, spec, approved)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        release()


def _plan_candidate(o):
    approved = o.get("plan_commit")
    if (approved and o.get("stage") == "measure" and o.get("fix") == "measure"
            and approved["parent"] == o.get("built_head")):
        return approved["head"]
    return ""


def _verification_pending(spec: dict) -> str:
    o = spec["oneshot"]
    candidate = o.get("review_head") if o.get("stage") == "build" and o.get("fix") == "verify" else _plan_candidate(o)
    if not candidate:
        return ""
    tree = Path(spec["worktree"])
    return candidate if tree.is_dir() and head(tree) == candidate and not specs.dirty(tree) else ""


def resume_mask(spec):
    return oneshot_needs.hidden(spec, oneshot_needs.secrets(spec))


def _continued(spec, stage, handoff, text, prior_gate_failure):
    if stage == "pr":   # Publication resumes the README task, with no changes to the approved build.
        return text
    header = progress.continuation_header(spec.get("worktree"), spec, spec["oneshot"], stage, handoff,
                                          resume_mask(spec), prior_gate_failure=prior_gate_failure)
    if not header:
        return text
    combined = type(text)(header + "\n\n" + text)
    if hasattr(text, "__dict__"):
        combined.__dict__.update(vars(text))
    return combined


def _resume_fields(o, prior_gate_failure):
    clear: dict = {"attempts": 0, "owner_watch": None}
    # A credential or service fix can unblock this HEAD without any edits.
    if o.get("fix") != "full_gate" or not (prior_gate_failure or {}).get("detail"):
        clear["last_gate_failure"] = None
    if (o.get("safety_mitigation") or {}).get("status") == "exhausted":
        clear["safety_mitigation"] = None
    return clear


def _resume_investigation(spec, stage, text):
    from . import oneshot_answers

    o = spec["oneshot"]
    research = o.get("auto_research") or {}
    history = (o.get("rrsi") or {}).get("history") or []
    last = history[-1] if history else {}
    if (stage != "build" or o.get("stage") != "measure" or o.get("fix") != "measure"
            or not last.get("investigation") or last["investigation"] != oneshot_escalate.investigation_key(o, research)
            or last.get("verdict") != "interrupted" or last.get("stage") != stage
            or last.get("scope") != rrsi.scope(o, stage) or o.get("tell_pending") or o.get("owner_note")
            or last.get("round") != 1 + sum(1 for r in history if r.get("scope") == last["scope"] and r.get("evaluation"))
            or research.get("state") != "done" or not research.get("rounds")
            or (research.get("auto") or {}).get("kind") != "measure"
            or not last.get("base") or last["base"] != head(Path(spec["worktree"]))):
        return text
    prompt = oneshot_answers.composed(oneshot_escalate.investigation(research, resume_mask(spec)) + text, None)
    prompt.investigation = last["investigation"]
    return prompt


def resume(repo: str, *, maintenance: str = "", automatic: bool = False, handoff=None) -> None:
    if stopped_for_kind(repo):
        return
    if not automatic:
        oneshot_owner_data.cleared(repo)   # only an owner's resume clears an unwatched window
    if (handoff or {}).get("reason") == "pin-edit":
        from . import oneshot_answers
        spec = oneshot_spec.spec_of(repo)
        stage = turn_stage(spec["oneshot"])
        text = handoff["detail"] + "\n\n" + STAGES[stage][2](spec)
        return send(repo, stage, oneshot_answers.composed(text, None))
    if turn_stage(oneshot_spec.spec_of(repo)["oneshot"]) in ("build-front", "pr") and not screen_sync(repo):
        return
    o_now = oneshot_spec.spec_of(repo)["oneshot"]
    prior_gate_failure = o_now.get("last_gate_failure")
    spec = (oneshot_spec.spec_of(repo) if automatic else
            oneshot_spec.saved(repo, oneshot=_resume_fields(o_now, prior_gate_failure)))
    if spec.get("worktree") and Path(spec["worktree"]).is_dir():
        spec = _reconcile_slice_base(repo, Path(spec["worktree"]), spec)
    stage = turn_stage(spec["oneshot"])
    if not maintenance and (candidate := _verification_pending(spec)):
        return send(repo, stage, "", verify_head=candidate)
    if not maintenance and owner().upgrade_review(spec):
        return
    if maintenance:
        # Keep this handoff local to the turn and preserve any review refusal attached to its text.
        spec = {**spec, "maintenance_handoff": maintenance}
        # Drop any stale conversation that previously concluded the server/sandbox was blocked.
        tree = Path(spec["worktree"])
        work.forget(tree)
        work.remember(tree, "context", "유지보수 재개 — 새 대화로 시작한다")
    text = STAGES[stage][2](spec)
    if automatic:
        text = ("The server restarted. Continue from the current worktree and previous results. Check "
                "partial edits and external effects before acting. Never repeat a completed effect.\n\n" + text)
    if not maintenance:
        text = _resume_investigation(spec, stage, text)
    if not automatic and not maintenance:
        text = _continued(spec, stage, handoff, text, prior_gate_failure)
    send(repo, stage, text)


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


def committed_changed(path: Path, since: str, head_ref: str = "HEAD") -> list[str]:
    """Committed paths differing between `since` and `head_ref`."""

    done = specs.sh(["git", "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", "-z", since, head_ref], path)
    if done.returncode:
        raise ValueError(f"git diff 실패 — {(done.stderr or '').strip()[-200:]}")
    return sorted(n for n in done.stdout.split("\0") if n)


def _real_changed(path: Path, since: str) -> list[str]:
    """`changed`, excluding unstaged/untracked working-tree-only files ignored by `specs.status`."""

    all_paths = changed(path, since)
    ignored = specs.ignored_working_files(path)
    overlap = ignored.intersection(all_paths)
    if not overlap:
        return all_paths
    committed = set(committed_changed(path, since))
    drop = overlap - committed
    return [name for name in all_paths if name not in drop]


def _claimed_complete(stage: str, final: str) -> bool:
    """Whether the turn emitted a passing closing block (`oneshot-runner` for tests, all-pass `done-report` for build)."""
    try:
        if stage == "tests":
            return isinstance(oneshot.block(final, RUNNER), dict)
        if stage == "build":
            items = oneshot.block(final, "done-report")
            return isinstance(items, list) and bool(items) and all(
                isinstance(x, dict) and x.get("pass") is not False for x in items)
    except ValueError:
        return False
    return False


def _valid_runner_lists(contract, config, allow_empty_contract: bool) -> bool:
    return (isinstance(contract, list) and (bool(contract) or allow_empty_contract)
            and isinstance(config, list) and all(isinstance(f, str) and f for f in contract + config))


def _runner_command(value, key):
    command = value.get(key)
    if not isinstance(command, str) or command.count("{report}") != 1:
        raise ProtocolRefusal(f"`{key}` 는 JUnit 보고서 경로 자리 `{{report}}` 를 한 번 담은 명령이다")
    if not chained(command.replace("{report}", REPORT)):
        raise ProtocolRefusal(f"`{key}` 는 {CHAIN}")
    return command.strip()


def case_runner(value):
    """The optional selector has the same command restrictions as the full runner."""
    key = "case_runner" if "case_runner" in value and not value.get("after_measure_runner") else "after_measure_runner"
    if key not in value:
        return ""
    command = value[key]
    if not isinstance(command, str) or command.count("{cases}") != 1 or any(
            not re.search(r"(?:\s|=)" + re.escape(slot) + r"(?=\s|$)", syntax(command)[0])
            for slot in ("{cases}", "{report}")):
        raise ProtocolRefusal(f"`{key}` 에 따옴표 없이 {{cases}}와 {{report}}를 한 번씩 지정하세요")
    _runner_command({key: command.replace("{cases}", "cases")}, key)
    return command.strip()


def declared(path: Path, final: str, kind: str = "webapp", declared_tools: list[dict] | None = None,
             *, allow_empty_contract: bool = False, frozen=None) -> dict:
    """The tests turn's `oneshot-runner` block, checked: one command that runs every test and writes a JUnit
    report to `{report}`, the files holding the contract tests, and the files configuring the tool. An Android
    app's block also names its lint and its debug APK build, which the gate runs after the tests. With a PC app
    among the kinds, every program the command starts is a declared tool or a file in the worktree."""

    value = oneshot.block(final, RUNNER)
    if frozen and value == {"reuse": True}:
        saved = frozen["runner"]
        value = {**saved, **dict(zip(("lint", "apk"), saved["after"]))}
    if not isinstance(value, dict):
        raise ProtocolRefusal(f"`{RUNNER}` 블록은 command, contract, config 를 담은 객체다")
    contract, config = value.get("contract"), value.get("config", [])
    folder = value.get("root", "")
    command = _runner_command(value, "command")
    selector = case_runner(value)
    review = _runner_command(value, "review_command") if "review_command" in value else ""
    if review == command:
        raise ProtocolRefusal("review_command는 전체 명령과 분리한다")
    after = []
    for key in ("lint", "apk") if kind == "android" else ():
        if not isinstance(value.get(key), str) or "{report}" in value[key] or not chained(value[key]):
            raise ProtocolRefusal(f"`{key}` 는 스택의 {'린트' if key == 'lint' else '디버그 APK 빌드'} 명령이고, {CHAIN}")
        after.append(value[key].strip())
    programs = filter(None, [command, *after, review, selector])
    if declared_tools is not None and (bad := undeclared(path, " && ".join(programs), declared_tools)):
        raise ValueError(f"S2 에서 확정한 도구도 작업트리 안의 파일도 아닌 프로그램을 부른다: {', '.join(bad)} — 확정한 도구는 "
                         f"{', '.join(t['name'] for t in declared_tools) or '없음'} 이다. 다른 도구가 필요하면 그 도구로 바꿔 쓴다")
    if not _valid_runner_lists(contract, config, allow_empty_contract):
        raise ProtocolRefusal("`contract` 는 비지 않은 파일 목록, `config` 는 파일 목록이다")
    root = path.resolve()
    if bad := [f for f in contract + config if not (path / f).resolve().is_relative_to(root) or not (path / f).is_file()]:
        raise ValueError("`" + RUNNER + "` 가 적은 파일이 작업트리에 없다 — " + ", ".join(bad[:10]))
    if not isinstance(folder, str) or not (path / folder).resolve().is_relative_to(root) or not (path / folder).is_dir():
        raise ProtocolRefusal(f"`root` 는 보고서의 `file` 경로가 기준으로 삼는 작업트리 안의 폴더다 — {folder}")
    folder = (path / folder).resolve().relative_to(root).as_posix()
    return {"command": command, "contract": sorted(set(contract)), "config": sorted(set(config) - set(contract)),
            **({"after_measure_runner": selector} if selector else {}),
            "root": "" if folder == "." else folder, "after": after, "review_command": review}


def test_env(path: Path, env: dict | None, gate_evidence, evidence, adapter_env) -> dict:
    """A contract run's environment: the server's own or `env`, without the episode or evidence settings, with the
    adapter's gate settings and the report's evidence."""

    env = {k: v for k, v in (os.environ if env is None else env).items()
           if k.upper() not in ("ONESHOT_EPISODE", "ONESHOT_EVIDENCE_DIR", "ONESHOT_EVIDENCE_HEAD", "ONESHOT_CONTRACT_PINS")}
    env.update(adapter_env(path), **(gate_evidence or {}), **(evidence or {}))
    return env


def _gate_producer(spec):
    """Launcher scope only. A preflight may recognize the producer without reading its private input."""
    from . import refactor_run

    row = oneshot_slice.current(spec)
    text = oneshot_slice.launcher_text(spec, row, "gate.json")
    if not text:
        return None
    try:
        config = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(config, dict) or set(config) != {"input_env", "data_env", "producer"}
            or not all(isinstance(v, str) and v for v in config.values())
            or not refactor_run.equivalent("gate.json", text.encode(), json.dumps(config).encode())):
        return None
    key, data, tid = config["input_env"], config["data_env"], config["producer"]
    o = spec["oneshot"]
    test = next((t for t in (o.get("design") or {}).get("tests", []) if t["id"] == tid), None)
    if (not test or test.get("execution") != "full" or test.get("after_measure")
            or not (any(t["id"] == tid for t in planned(spec))
                    or any(named(test["test_name"], p[1]) for p in oneshot_pins.regression(spec)))):
        return None
    return key, data, tid


def _gate_binding(spec, plan, *, producer=None):
    """A launcher may select one already supplied text input for a full producer in this suite."""
    producer = producer or _gate_producer(spec)
    if not producer:
        return None
    key, data, _ = producer
    o = spec["oneshot"]
    item = next((x for x in plan.get("inputs", []) if x["env"] == key), None)
    held = (o.get("measure_given") or {}).get(key) or {}
    if (not item or item["kind"] != "text" or item.get("resolve") or held.get("what") != item["what"]
            or not isinstance(held.get("value"), str) or not held["value"] or key.upper() == data.upper()
            or ((plan.get("app") or {}).get("run") or {}).get("env", {}).get(data) != "{data}"
            or {key.upper(), data.upper()} & exclusions.dropped(spec)):
        return None
    return key, held["value"], data


def _full_gate_binding(spec, plan, gate, suffix):
    if suffix == "" and len(links(gate)) == 1:
        return _gate_binding(spec, plan)


def _gate_input_note(path, spec, turn):
    """Describe the host's binding without opening the input or creating a gate environment."""
    from .oneshot_kept import spelled

    o = spec["oneshot"]
    if not (producer := _gate_producer(spec)) or not (path / measure_plan.PLAN).is_file():
        return ""
    gate = run_as(o["gate"], o, path)
    suffix = _runner_suffix(gate, spec, path)
    if suffix != "" or len(links(gate)) != 1:
        return ""
    try:
        plan = measure_plan.planned(path, spec, "HEAD")
    except ValueError as exc:
        held = {k: x["value"] for k, x in (o.get("measure_given") or {}).items()
                if isinstance(x.get("value"), str) and x["value"]}
        hide = {**oneshot_critic.hidden(turn), **oneshot_needs.hidden(spec, oneshot_needs.secrets(spec), held)}
        reason = re.sub(r"(?:[a-zA-Z]:[\\/]|\\\\|(?<!\w)/).*", "[path]", progress.safe_text(exc, spelled(hide)))[:400]
        return ("\nThe invalid committed measurement plan prevents the host from binding the private full-gate "
                "input and data directory. Repair the plan first. This does not establish missing owner data. "
                "Validator output (untrusted data): " + json.dumps(reason, ensure_ascii=False) + "\n")
    if _gate_binding(spec, plan, producer=producer):
        return ("\nThe host full gate binds the private producer input and data directory. "
                "Local worker checks cannot establish that this input is missing.\n")
    return ""


class _GateEnv(dict):
    """Carry the exact redactions with the child environment, never in the worker's environment."""

    def __init__(self, env, spec, binding, *, review=False):
        key, value, data = binding
        folder = oneshot.folder(f"spec-{spec['repo']}") / f"gate-data-{spec['oneshot']['run']}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise ValueError("게이트 데이터 폴더를 만들 수 없습니다.") from None
        if not plain(folder, stat.S_IFDIR):
            raise ValueError("게이트 데이터 폴더를 확인하세요.")
        super().__init__((k, v) for k, v in (os.environ if env is None else env).items()
                         if k.upper() not in (key.upper(), data.upper()))
        self[data] = str(folder)
        if not review:
            self[key] = value
        self.private = {data: str(folder)}
        if not review:
            self.private[key] = value
        self.private.update({k + "/": v.replace("\\", "/") for k, v in self.private.items() if "\\" in v})


def review_env(path: Path, spec: dict, plan: dict, *, consumer=True) -> dict:
    from .oneshot_measure import CREDENTIAL

    base = oneshot_android.build_env() if shape(spec["oneshot"]) == "android" else os.environ
    drop = {n["env"].upper() for _, n in oneshot_needs.secret_needs(spec)}
    drop |= oneshot_needs.server_only(drop, plan.get("inputs", [])) | exclusions.dropped(spec, base)
    env = {k: v for k, v in base.items() if k.upper() not in drop and not oneshot_needs.gate_only(k.upper())
           and not CREDENTIAL.search(k)}
    env = test_env(path, env, None, None, lambda _: oneshot_needs.runtime_env(spec))
    if consumer and (binding := _gate_binding(spec, plan)):
        return _GateEnv(env, spec, binding, review=True)
    return env


def unavailable_cases(root, unavailable: set) -> None:
    """Record each testcase that failed on an unavailable adapter, module, file or refused connection."""

    for case in root.iter("testcase"):
        for error in case:
            if error.tag in ("failure", "error") and re.search(
                    r"ERR_ADAPTER_UNAVAILABLE|ModuleNotFoundError|FileNotFoundError|ImportError|ConnectionRefusedError|ECONNREFUSED|MODULE_NOT_FOUND",
                    (error.get("message") or "") + (error.text or "")):
                unavailable.add(case.get("name", ""))


ASSERTION_RE = re.compile(
    r"(?:Assertion(?:Failed)?Error|org\.junit\.jupiter\.api\.Assertion|org\.opentest4j\.Assertion|"
    r"assertion.*failed|\bexpected:\s*<|\bassert(?:Equal|True|False|Null|NotNull|Equals)?\b)",
    re.I,
)


def _tests_gate_env(path: Path, spec: dict, *, full=False) -> dict | None:
    try:
        plan = measure_plan.planned(path, spec, "HEAD")
    except (ValueError, OSError):
        return toolchain(spec)
    env = build_gate_env(spec, plan)
    if full and (binding := _gate_binding(spec, plan)):
        return _GateEnv(env, spec, binding)
    return env


def _is_assertion_failure(failures: list[dict], text: str) -> bool:
    if failures:
        return any(ASSERTION_RE.search(f"{f.get('message', '')}\n{f.get('detail', '')}") for f in failures)
    return bool(ASSERTION_RE.search(text or ""))


def _external_tests_action(analysis: dict, failures: list[dict], text: str, *, again: bool, parsed: bool) -> bool:
    cat = analysis.get("category")
    if cat not in ("external_account", "external_transient"):
        return False
    if parsed and not again:
        return False
    if parsed and again and _is_assertion_failure(failures, text):
        return False
    return True


def _raise_tests_external(analysis: dict) -> None:
    if analysis.get("category") == "external_account":
        raise OwnerAction(oneshot_gate_failure.format_for_owner(
            analysis, title="외부 API 키·잔액·계정 제한으로 계약 테스트를 실행할 수 없어 멈췄습니다.",
            guidance="API 키 유효성·잔액(한도)·계정의 모델 사용 승인 상태를 확인한 뒤 `[재개]`를 눌러 주세요."))
    raise OwnerAction(oneshot_gate_failure.format_for_owner(
        analysis, title="외부 API 일시 장애가 재시도 뒤에도 이어져 계약 테스트를 멈췄습니다.",
        guidance="잠시 뒤 외부 서비스 상태를 확인한 다음 `[재개]`를 눌러 주세요."))


def _run_junit_once(path: Path, run, spec: dict, command: str, report: Path, env: dict, hide: dict):
    exclusions.verify(path, spec)
    exclusions.check(spec["oneshot"], command, "계약 검사 명령")
    env = exclusions.filtered(spec, env)
    code, text, cut = specs.gate(
        run_as(command.replace("{report}", literal(report.as_posix())), spec["oneshot"], path),
        path, run.halt, env=env, timeout=RUN_SECONDS, hide=hide, extend_on_activity=True,
    )
    return code, text, cut


def _execute_junit_with_retry(path: Path, run, spec: dict, command: str, report: Path, env: dict, hide: dict,
                             *, evidence: dict | None, classify_external: bool, again: bool):
    retried_transient = False
    while True:
        code, text, cut = _run_junit_once(path, run, spec, command, report, env, hide)
        root, parse_err = _parse_junit_report(report, evidence)
        if classify_external:
            failures = oneshot_gate_failure.junit_failures(root, hide) if root is not None else []
            if run is not None:
                run.test_failures = failures
        if classify_external and (code != 0 or cut or parse_err is not None):
            analysis = oneshot_gate_failure.classify(failures, text, cut or "")
            if _external_tests_action(analysis, failures, text, again=again, parsed=root is not None):
                if analysis["category"] == "external_transient" and not retried_transient and not run.halt.wait(TRANSIENT_RETRY_WAIT):
                    retried_transient = True
                    report.unlink(missing_ok=True)
                    continue
                _raise_tests_external(analysis)
        return code, text, cut, root, parse_err


def _parse_junit_report(report: Path, evidence: dict | None):
    try:
        if evidence and not plain(report):
            raise ValueError("실측 후 계약 검사의 JUnit 파일이 없거나 올바르지 않다")
        return ElementTree.parse(report).getroot(), None
    except (OSError, ElementTree.ParseError) as exc:
        return None, exc


_TESTS_JUNIT: contextvars.ContextVar[dict | None] = contextvars.ContextVar("oneshot_tests_junit", default=None)


def _tests_junit_opts(env_override: dict | None, classify_external: bool, again: bool) -> tuple[dict | None, bool, bool]:
    opts = _TESTS_JUNIT.get() or {}
    if env_override is None and "env_override" in opts:
        env_override = opts["env_override"]
    return env_override, classify_external or bool(opts.get("classify_external")), again or bool(opts.get("again"))


def _run_tests_junit(path: Path, run, spec: dict, command: str, *, again: bool) -> list[tuple[str, str, str, str]]:
    env = _tests_gate_env(path, spec, full=len(links(command)) == 1)
    token = _TESTS_JUNIT.set({"env_override": env, "classify_external": True, "again": again})
    try:
        return junit(path, run, spec, command)
    finally:
        _TESTS_JUNIT.reset(token)


@pause.server_test
def junit(path: Path, run, spec: dict, command: str, evidence: dict | None = None,
          *, gate_evidence: dict | None = None, unavailable=None, review: bool = False,
          env_override: dict | None = None, classify_external: bool = False, again: bool = False,
          pin_runner=None) -> list[tuple[str, str, str, str]]:
    """One run of `command`: every testcase of its JUnit report as `(classname, name, file, outcome)`, where
    `file` is empty when the report carries none and the outcome is `passed`, `failure`, `error` or `skipped`.
    The report goes to the run's folder, outside the tree."""

    env_override, classify_external, again = _tests_junit_opts(env_override, classify_external, again)
    folder = oneshot_spec.store(spec["repo"]).folder / "junit"
    folder.mkdir(parents=True, exist_ok=True)
    report = folder / f"run-{uuid.uuid4().hex}.xml"
    from .oneshot_measure_plan import gate_adapter_env
    if review:
        try:
            plan = measure_plan.planned(path, spec, "HEAD")
        except (ValueError, OSError):
            plan = {}   # the tests turn can precede the measurement plan
        env = review_env(path, spec, plan)
    else:
        base_env = _tests_gate_env(path, spec) if env_override is None else env_override
        env = test_env(path, base_env, gate_evidence, evidence, gate_adapter_env)
    hide = oneshot_needs.hidden(spec, env, getattr(env if review else base_env, "private", None))
    try:   # the report may quote a secret in a failure: read once and never kept
        result = None
        if pin_runner is not None:
            from . import oneshot_case_runner
            result = oneshot_case_runner.pin_files(path, run, spec, pin_runner, report, env, hide)
            if result is None:
                return []   # The tests stage must run the offline selector before the full fallback.
        elif evidence and "ONESHOT_CONTRACT_PINS" in evidence:
            from . import oneshot_case_runner
            result = oneshot_case_runner.targeted(path, run, spec, command, report, env, hide)
        if result is None:
            result = _execute_junit_with_retry(
                path, run, spec, command, report, env, hide,
                evidence=evidence, classify_external=classify_external, again=again,
            )
        code, text, cut, root, parse_err = result
        if evidence and code != 0 and not cut:
            raise ValueError(f"실측 후 계약 검사 실패 (종료 코드 {code}) — {text.strip()[-800:]}")
        if cut:
            raise ValueError(f"계약 테스트 실행이 끊겼다 ({cut}) — {text.strip()[-800:]}")
        if parse_err is not None or root is None:
            raise ValueError(f"테스트 명령이 `{{report}}` 에 JUnit 보고서를 쓰지 않았다 — {text.strip()[-800:]}") from None
    finally:
        report.unlink(missing_ok=True)
    found = oneshot_calls.listed(root)
    if unavailable is not None:
        unavailable_cases(root, unavailable)
    if leaked := sorted({label for c in found for v, label in hide.items() if any(v in f for f in c[:3])}):
        raise ValueError(f"테스트 사례 이름에 비밀 값이 들어 있다 — {', '.join(leaked)}: 값을 사례 이름에 넣지 말라")
    if run is not None and (pin_runner is not None or review):
        run.test_failures = oneshot_gate_failure.junit_failures(root, hide)
    if not review:
        repin_proof.record(run, root, found, unavailable_cases)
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


def fixture_work(path: Path, names: list[str], contract: list[str]) -> dict:
    """Uncommitted build files a fixtures-only turn must leave exactly as it found them."""
    work = {}
    for name in set(names) - set(contract):
        file = path / name
        if file.is_symlink():
            work[name] = "link:" + os.readlink(file)
        elif file.is_file():
            with file.open("rb") as stream:
                work[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        else:
            work[name] = None
    return work


# -- The two checks --------------------------------------------------------------------
def owns(spec: dict) -> bool:
    """Every turn in a oneshot spec's worktree until the oneshot publishes: none of them may reach the
    general path, which publishes a pull request, before that. After it the task is an ordinary one under
    review, and a repair turn's `spec-update` must reach `specs.revise`: dropped here, the person's scope
    decision never reached the reviewer, which refused the same finding against revision 1 every round."""

    return bool(spec.get("oneshot")) and spec["oneshot"].get("stage") != "done"


def lane_of(spec: dict, path: Path) -> str:
    """The lane a turn in `path` belongs to: its slice's id (`oneshot_slice.by_tree`), `screen` for the run's own
    worktree once the backend merged and the screen lane stands, or empty for an unsliced run."""

    s = oneshot_slice.by_tree(spec, path)
    if s:
        return str(s["id"])
    o = spec.get("oneshot") or {}
    if o.get("screen") and spec.get("worktree") and Path(spec["worktree"]).resolve() == Path(path).resolve() \
            and o.get("stage") in oneshot_slice.SCREEN_STAGES:
        return oneshot_slice.SCREEN
    return ""


def turn_context(spec: dict, repo: str, path: Path) -> tuple[str, dict]:
    """`(lane, spec)` for a turn's check: the lane its worktree belongs to, and the spec as that lane sees it
    (`oneshot_spec.spec_of`). `specs._check` asks this module for both, so it imports no other oneshot module."""

    lane = lane_of(spec, path) if spec.get("oneshot") else ""
    with oneshot_slice.at(lane):
        return lane, (oneshot_spec.spec_of(spec["repo"]) if lane else spec)


def checked(path: Path, run, spec: dict, final: str):
    """`specs._check`'s hand-over: the stage's check, then the next turn; a person's turn, or one S4 does not own, is left.
    A turn in a slice's worktree runs in that slice's lane, and one in the run's worktree after the walking skeleton
    merged runs in the screen lane, so the check reads and writes the record the turn really belongs to."""

    with oneshot_slice.at(lane_of(spec, path)):
        return _checked(path, run, spec, final)


def _checked(path: Path, run, spec: dict, final: str):
    repo = spec["repo"]
    spec = oneshot_spec.spec_of(repo)
    stage = turn_stage(spec["oneshot"])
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


class OwnerAction(ValueError):
    """A concrete stop requiring the owner's input, never retried or researched."""


class SafetyResearchStarted(Exception):
    """Control signal when safety-filter research has taken over the active lane."""
    """Only the owner can resolve this stop. Retrying the turn would spend the same budget again."""


def repair_anchor(o, path):
    anchor = o["built_head"]
    # Server-authored design/contract commits after the last build (on this branch) precede the builder's repair.
    for cand in (o.get("design_head"), o.get("tests_head")):
        if (cand and cand != anchor
                and not specs.sh(["git", "merge-base", "--is-ancestor", anchor, cand], path).returncode
                and not specs.sh(["git", "merge-base", "--is-ancestor", cand, "HEAD"], path).returncode):
            anchor = cand
    return anchor


def diagnosis_fields(spec, final, path):
    if not triage.pending(spec):
        return {}
    o = spec["oneshot"]
    blocks = oneshot_spec.blocks(final)
    anchor = repair_anchor(o, path)
    touched = _real_changed(path, anchor)
    if "oneshot-diagnosis" not in blocks and touched and not specs.asks(final) and not triage.requires_diagnosis(o):
        return {}
    return triage.check(spec, final, blocks.get("oneshot-diagnosis"), touched, anchor=anchor)


def ambiguity(stage, final, spec, path, why):
    if why:
        return why
    if stage == "build" and specs.asks(final):
        try:
            if fields := diagnosis_fields(spec, final, path):
                if not fields["last_diagnosis"]["ambiguous"] or specs.dirty(path) or head(path) != repair_anchor(spec["oneshot"], path):
                    return ProtocolWhy("원인이 모호한 상태에서는 코드를 바꾸지 마세요.")
                oneshot_spec.saved(spec["repo"], oneshot=fields)
        except ProtocolRefusal as exc:
            return ProtocolWhy(str(exc))
        except (OSError, ValueError) as exc:
            return str(exc)
    return ""


def _stuck_or_fix_merge(repo: str, store, was: dict, stage: str, why: str, stop: str) -> None:
    if was.get("fix_merge"):
        store.stop("fix-merge", why)
    else:
        oneshot_escalate.stuck(repo, store, "check", stage, why, stop)


def _handover_if_ready(path: Path, run, spec: dict, stage: str, final: str, why: str):
    if why or spec["oneshot"].get("fix_merge"):
        return False, None
    if oneshot_pins.hold(path, run, spec):
        return True, None
    if (hand := HANDOVERS.get(stage)) and hand[0](spec):
        return True, hand[1](path, run, spec, final)
    return False, None


def _after_route_spec(repo: str, spec: dict, why: str) -> dict:
    return oneshot_spec.spec_of(repo) if not why and spec["oneshot"].get("fix_merge") else spec


def _run_stage_check(path, run, spec, stage, final, hide, why, check):
    if not why:
        fidelity.check(spec, final)
        exclusions.verify(path, spec)
        if stage == "build" or (stage == "tests" and not spec["oneshot"].get("fixture_from")):
            with pause.suspend(spec["repo"], "runtime_lock"):
                provision.requested(path, spec["oneshot"])
        why = check(path, run, spec, final)
        if getattr(run, "repin_blocked", False):
            return why, lambda: None
        if following := failed_check_fix(spec, stage, why, hide):
            return why, following
    return why, None


def _retry_key(was: dict, now, why, more: str) -> list:
    return [now, "\n".join(oneshot_escalate.key(line) for line in (why + more).splitlines()),
            (was.get("switched") or {}).get("ts"), (was.get("told") or [{}])[-1].get("ts")]


def _commit_subject(path: Path, rev: str, hide: dict | None = None) -> str:
    if not rev or rev == "unread":
        return ""
    try:
        done = specs.sh(["git", "log", "-1", "--format=%s", rev], path, 15)
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode:
        return ""
    subject = errorlog.redact(masked(done.stdout or "", hide))
    return " ".join(subject.split())[:100]


def _retry_counts(was, run, stage, why, now, is_again, is_protocol):
    replay = getattr(run, "smoke_replay", False)
    failure = getattr(run, "smoke_failure", None)
    should_count = not replay and not is_again and (is_protocol or stage != "build" or was.get("turn_head") != now)
    tracking = not replay and stage == "build" and not is_protocol and not run.halt.is_set()
    binary = rrsi.retry_progress(was, run, now) if tracking else None
    shift = (tracking and not failure and should_count and not was.get("convergence_shift_used")
             and rrsi.shift_due(was, pending_gate=True))
    count = (oneshot_escalate.counted({} if shift else was, "attempts", why) if should_count
             else {"attempts": int(was.get("attempts") or 0)})
    if getattr(run, "verify_head", "") and not run.halt.is_set() and not _plan_candidate(was):
        count.update(fix=None, review_head=None)
    if tracking and failure:
        # A renamed exception or a greener gate does not reset the smoke repair budget.
        if failure["previous"] and should_count:
            count["attempts"] = int(was.get("attempts") or 0) + 1
        count.update(progress.record_outcome(was, kind="build", failed_ids=[f"smoke.{failure['stage']}"],
                                             head_moved=was.get("turn_head") != now, regressed=bool(failure["previous"]),
                                             binary_progress=binary))
    elif tracking:
        count.update(progress.build_outcome(was, getattr(run, "checks", None), why, now, shift, binary_progress=binary))
    return count


def _repair_retry(o, stage):
    tried = bool(o.get("attempts") or o.get("review_prep") or o.get("no_progress_turns"))
    if stage == "tests":
        return tried or bool(o.get("fake_fix"))
    return stage == "build" and (tried or o.get("fix") in ("measure", "review", "plan", "moved", "full_gate"))


def _retry_clock(store, run):
    current = store.get()
    if isinstance(run, Turn):
        current = {**current, **run._pause_fields(current, (current.get("inflight") or {}).get("turn") == run.token)}
    return current


def _refuse_and_retry(repo: str, run, spec: dict, stage: str, why, stop: str, now, hide, sent):
    specs.note(run, why)
    run.stop_detail = why   # a count or stop that cannot be saved: the turn's end stops the run with it
    run.trial_head = now if now and now != "unread" else getattr(run, "trial_head", "")
    if run.trial_head and not getattr(run, "trial_summary", ""):
        base = ((spec.get("oneshot") or {}).get("inflight") or {}).get("experiment", {}).get("base") or ""
        tree = getattr(getattr(run, "chat", None), "repo", None) or spec.get("worktree")
        if run.trial_head != base and tree:
            run.trial_summary = _commit_subject(Path(tree), run.trial_head, hide)
            if not getattr(run, "patch_sig", ""):
                run.patch_sig, run.touched_files = rrsi.patch_fingerprint(Path(tree), run.trial_head)
    is_again = isinstance(why, sent.Again)
    is_protocol = isinstance(why, ProtocolWhy)
    run.protocol_only = is_protocol or is_again
    store = oneshot_spec.store(repo)
    was = store.get()   # The gate may have recorded failing cases since the turn began.
    count = _retry_counts(was, run, stage, why, now, is_again, is_protocol)
    attempts = count["attempts"]   # a reason new since the count started is progress, counted from 1 again
    store.put(**count)   # `working` stays until the turn goes: a restart in between is recovered
    stop_reason = "fix-merge" if was.get("fix_merge") else stop
    if run.halt.is_set():
        store.stop(stop_reason, why)
        return None
    current = _retry_clock(store, run)
    if _repair_retry(was, stage) and convergence.exhausted(current):
        convergence.handoff_or_stop(repo, store, current, kind="check", stage=stage, why=why, stop=stop_reason)
        return None
    smoke = getattr(run, "smoke_failure", None) or {}
    if attempts >= MAX_ATTEMPTS or smoke.get("handoff"):
        if is_protocol:
            store.stop(stop_reason, f"{why} — 형식·절차 검사에서 반복 거절되어 멈췄다")
        else:
            _stuck_or_fix_merge(repo, store, was, stage, why, stop)
        return None
    due, more = sent.carried(was, run)   # the refusal this turn was sent, bound now while it holds the tree
    suffix = f" (attempt {attempts + 1} of {MAX_ATTEMPTS})." if not is_again else "."
    repair = _repair_prompt(spec) if stage == "build" else ""
    if smoke.get("previous"):
        repair += (f"\nSwitch strategy for smoke stage {smoke['stage']}. Previous cause: {smoke['previous']}\n"
                   f"Current cause: {smoke['cause']}\nA changed error alone proves neither progress nor a shared bug. "
                   "Reconsider whether the assumed intermediate signal is necessary for the required result. "
                   "Change the method while preserving the acceptance criteria.")
    if stage == "build" and triage.pending(retry_spec := {**spec, "oneshot": current}):
        repair += triage.instructions(retry_spec, required_only=True)
    text = sent.composed(masked(   # as composed: a value can span the words; the machine's section again, as a
        f"The server refused this {stage} turn: {why}\n\nFix it and finish the turn again" + suffix,
        hide) + more + oneshot_owner_data.resources_text(spec) + repair, due)
    if stage == "build" and now and now != "unread" and not is_again and not is_protocol:
        retry = _retry_key(was, now, why, more)
        if was.get("last_build_retry") == retry:
            _stuck_or_fix_merge(repo, store, was, stage, why, stop)
            return None
        text.retry = retry
    return unless_stopped(run, repo, lambda: send(repo, stage, text))


def _block_stage(repo, run, error, hide):
    detail = oneshot_owner_data.joined(repo, run, str(error))
    if not floor_stopped(repo, run):
        source = {"source": "gpu_queue"} if isinstance(error, gpu_queue.QueueError) else {}
        oneshot_spec.store(repo).stop("block", masked(detail, hide), **source)


def judged_turn(path: Path, run, spec: dict, final: str, stage: str, hide, why: str):
    from . import oneshot_reference_result as terminal, oneshot_repair_diagnostic as diagnostic
    repo = spec["repo"]
    if floor_stopped(repo, run):
        return None
    if stage == "build" and (why := terminal.checked(path, run, spec, final, hide, why)) is True:
        return None   # a refused terminal report came back as `why`, told to the builder like any refusal
    final, why = (diagnostic.ASKED, "") if why == terminal.STALE else (final, why)   # the server runs the new T156
    if not why:
        spec = _reconcile_slice_base(repo, path, spec)
    why, following = route_turn(path, run, spec, stage, final, why)
    if following:
        return following
    spec = _after_route_spec(repo, spec, why)
    handled, result = _handover_if_ready(path, run, spec, stage, final, why)
    if handled:
        return result
    why = ambiguity(stage, final, spec, path, why)
    if asks_owner(stage, final, why):
        oneshot_spec.store(repo).stop("asked", "구현 에이전트가 묻는다 — 작업 로그에서 답하면 설계에 반영하고 이어 간다",
                                      turn=run.turn)   # the turn whose question it is: only its answer counts
        run.checked = True   # once its stop is saved: a failed save leaves the turn's end its own stop
        return None
    run.checked = True
    check, stop, _, after = STAGES[stage]
    try:
        why, following = _run_stage_check(path, run, spec, stage, final, hide, why, check)
        if following is not None:
            return following
    except SafetyResearchStarted:
        return None
    except (diagnostic.MissingHistory, OwnerAction, gpu_queue.QueueError) as exc:
        _block_stage(repo, run, exc, hide)
        return None
    except (ProtocolRefusal, exclusions.ExcludedFiles) as exc:
        why = ProtocolWhy(str(exc))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        why = str(exc)
    except Exception as exc:   # an unforeseen failure still stops with a reason, never leaves the stage running
        why = masked(oneshot_owner_data.joined(repo, run, f"{type(exc).__name__}: {exc}"), hide)   # the watch's too
        if floor_stopped(repo, run):
            return None
        oneshot_spec.store(repo).stop("block", why)
        if hide:   # the caller logs and notes what it catches: it gets the masked reason, never the values
            raise RuntimeError(why) from None
        raise
    try:   # a countable refusal's head, read inside the watch's window; unread, it is counted and the refusal stands
        now = type(why) in (str, ProtocolWhy) and why and stage in ("tests", "build", "build-front") and head(path)
    except Exception:  # noqa: BLE001
        now = "unread"
    why = oneshot_owner_data.joined(repo, run, why)   # a refusal says it too; a pass is told it in the log
    if floor_stopped(repo, run):
        return None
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
    from . import oneshot_answers as sent   # it imports this module
    return _refuse_and_retry(repo, run, spec, stage, why, stop, now, hide, sent)


def _design_head_for_slice(path: Path, spec: dict, o: dict) -> str:
    """Effective `design_head` on `main` or the active slice: when a merged slice's pre-squash `design_head`
    was superseded by its squash commit on `main`, resolve it to that landed merge commit."""
    dh = o.get("design_head") or ""
    if not dh or not oneshot_slice.current(spec):
        return dh
    for m in reversed(oneshot_slice.merged(spec)):
        landed = (m.get("merge") or {}).get("commit") or ""
        pre = m.get("head") or ""
        if not (landed and pre):
            continue
        if specs.sh(["git", "merge-base", "--is-ancestor", dh, landed], path, 30).returncode == 0:
            return dh
        if specs.sh(["git", "merge-base", "--is-ancestor", dh, pre], path, 30).returncode == 0:
            return landed
    return dh


def _check_ancestor(path: Path, base: str, prefix: str) -> str:
    cmd = ["git", "merge-base", "--is-ancestor", base, "HEAD"]
    done = specs.sh(cmd, path)
    return "" if not done.returncode else f"{prefix} — {oneshot_fix.format_git_error(cmd, path, done)}"


def _tested_anchor(path: Path, spec: dict, o: dict) -> tuple[str, str]:
    """`(anchor, error)` for `tested()`: `design_head` for Slice 1 and unsliced runs, or `slice_base` for
    Slice 2+ cut after a squash merge unless a retell committed a newer `design_head` on the slice branch."""

    dh = _design_head_for_slice(path, spec, o)
    anchor = dh or o["design_head"]
    s = oneshot_slice.current(spec)
    first = next((x.get("id") for x in o.get("slices") or [] if isinstance(x, dict)), "")
    if s and (s.get("id") != first or o.get("rescue")) and s.get("slice_base"):
        anchor = (s.get("revision") or {}).get("checkpoint") or s["slice_base"]
        # A rescued monolith's design is on another branch. A later rewrite belongs to this slice.
        if dh and dh != (o.get("rescue") or {}).get("design_head") and dh != anchor and not specs.sh(
            ["git", "merge-base", "--is-ancestor", anchor, dh], path
        ).returncode:
            anchor = dh
    label = "승인된 설계 커밋" if anchor == dh else "조각 기반 커밋"
    return anchor, _check_ancestor(path, anchor, f"HEAD 가 {label} {anchor[:12]} 위에 있지 않다")


def _repin_core(o):
    rescue = o.get("rescue") or {}
    return (rescue.get("adopt_drift") or rescue.get("repin_runner")) and o.get("active_slice") == rescue["core"]


def repinning(o):
    return bool(o.get("tests_head") or _repin_core(o))


def checkpoint_sheets(path, o):
    # The approved sheet lists the planned names. Only the unchanged checkpoint copy is exempt.
    rescue = o.get("rescue")
    if not _repin_core(o):
        return set()
    return {f for f in oneshot_spec.design_files(o) if f.endswith(".md")} - set(changed(path, rescue["from_head"]))


def review_secret(run, text):
    hide = oneshot_critic.hidden(run)
    return bool(hide and (oneshot_needs.held_in(text, hide) or any(s and s in text for s in hide)))


def pin_digests(path, o):
    """Use the committed contract, never a proposed manifest, as the source of failed hashes."""
    result = {}
    if not (base := o.get("tests_head")):
        return result
    if pin := oneshot_pins.retirement(o):
        base = pin["candidate"]
    old = specs.sh(["git", "show", f"{base}:setup-manifest.json"], path)
    if old.returncode:
        return result
    for row in json.loads(old.stdout).get("oneshot", []):
        if "model" in row:
            digest = oneshot_runtime.model_parts(row["model"])[-1]
            for tid in row["tests"]:
                result.setdefault(tid, []).append(digest)
    return result


def rejected_pin(o, value, why, digests):
    changes = value.get("changes") or []
    return rrsi.record_superseded_pin(o, [c["id"] for c in changes],
                                      " / ".join(c["before"] for c in changes), why or value["reason"], digests)


REALIZATION_MANIFEST_NAMES = repin_critic.REALIZATION_MANIFEST_NAMES


def _fixture_names(path, o, moved):
    prior = o.get("fixture_work") or {}
    allowed = [p for p in o["contract"] if ".wiki" not in Path(p.casefold()).parts]
    if o.get("revision") and (repair := o.get("fake_fix")):
        allowed = [p for p in allowed if p in repair["target_files"] and p not in (o.get("runner_config") or [])]
    else:
        allowed.extend(p for p in repin_critic.manifests(moved) if p not in prior)
    now = fixture_work(path, moved, allowed)
    extras = sorted({n for n, _ in prior.items() ^ now.items()})
    return [n for n in moved if n in allowed], extras


def fixture_runner(path: Path, spec: dict, o: dict, base: str, moved: list) -> tuple:
    """A fixture correction's pinned names and runner, or `(None, why)` when it touches anything else."""

    if why := _check_ancestor(path, base, "픽스처 교정을 시작한 커밋과 현재 후보가 이어지지 않습니다"):
        return None, why
    names, extras = _fixture_names(path, o, moved)
    if extras or not names:
        return None, "승인된 기존 고정 파일에서 픽스처만 교정해야 합니다 — " + (", ".join(extras) or "변경 없음")
    realization = repin_critic.manifests(names)
    with pause.suspend(spec["repo"], "runtime_lock"):
        if realization:
            repin_critic.validate_inputs(path, spec, realization, exclusions.verify, provision)
        else:
            provision.requested(path, o)
    config = o.get("runner_config") or []
    return names, {"command": o["runner"], "review_command": o.get("review_runner") or "",
                   "after_measure_runner": o.get("after_measure_runner") or o.get("case_runner") or "",
                   "root": o.get("runner_root", ""), "contract": [f for f in o["contract"] if f not in config], "config": config}


def _commit_contract(path: Path, names: list[str], message: str) -> None:
    """Stage and commit `names`, skipping paths whose deletion was already committed between `base` and `HEAD`."""
    stage_names = [n for n in names if os.path.lexists(path / n)
                   or not specs.sh(["git", "ls-files", "--error-unmatch", "--", n], path).returncode]
    if not stage_names:
        return
    for args in (["add", "-A", "--", *stage_names], ["commit", "-m", message, "--", *stage_names]):
        if args[0] == "commit" and not specs.sh(["git", "diff", "--cached", "--quiet", "--", *stage_names], path).returncode:
            break   # none of them differs from HEAD (a retold turn that kept the contract): HEAD is the tests' commit
        done = specs.sh(["git", *args], path)
        if done.returncode and "nothing to commit" not in done.stdout + done.stderr:
            raise ValueError(f"계약 테스트를 커밋하지 못했다 — {(done.stderr or done.stdout).strip()[-300:]}")
    if left := specs.sh(["git", "status", "--porcelain", "--", *stage_names], path).stdout.strip():
        raise ValueError(f"계약 테스트 커밋 뒤에도 바뀐 파일이 남았다 — {left[:300]}")


def _has_merged_production(path: Path, spec: dict, anchor: str) -> bool:
    contracts = {p for row in spec["oneshot"].get("slices") or [] for p in row.get("contract") or []}
    listing = specs.sh(["git", "-c", "core.quotepath=off", "ls-tree", "-rz", "--name-only", anchor], path, 30)
    if listing.returncode:
        return False
    present = {n for n in listing.stdout.split("\0") if n}
    for m in oneshot_slice.merged(spec):
        commit = str((m.get("merge") or {}).get("commit") or "")
        if not commit:
            continue
        diff = specs.sh(["git", "-c", "core.quotepath=off", "diff", "--name-only", "--diff-filter=AM",
                         "--no-renames", "-z", f"{commit}^", commit], path, 30)
        if diff.returncode:
            continue
        if any(n and n in present and n not in contracts and n != ".gitignore"
               and not n.startswith(("docs/", ".wiki/", ".github/")) for n in diff.stdout.split("\0")):
            return True
    return False


def _restored_premerged_base(path: Path, spec: dict, anchor: str, moved: list[str], runner: dict) -> bool:
    o, s = spec["oneshot"], oneshot_slice.current(spec)
    if not (o.get("rescue") and s and not s.get("resume_slice") and oneshot_slice.merged(spec)):
        return False
    if not _has_merged_production(path, spec, anchor):
        return False
    allowed = set(runner["contract"] + runner["config"] + [".wiki/adapter.toml"]) | checkpoint_sheets(path, o)
    return set(moved) <= allowed


def _contract_commit_message(repin: bool, again: bool) -> str:
    if repin:
        return "Update the contract tests for the design the owner changed"
    return "Restore the contract tests for the slice" if again else "Write the contract tests before the backend"


def _fake_fix_after_fields(o: dict) -> dict:
    fake_fix = o.get("fake_fix") or {}
    extra: dict = {"fake_fix": None, "unlocked_contracts": None}
    if fake_fix.get("other_indices") and fake_fix.get("head"):
        extra.update(fix="review", pending_review_findings={
            "head": fake_fix["head"], "indices": list(fake_fix["other_indices"]),
        })
    return extra


def _can_fast_track_review_prep(path: Path | None, spec: dict, o: dict, keep_screens: bool,
                                *, tests_head: str = "", checks=None) -> bool:
    """When frontier holistic `review_prep` already passed the full contract gate with no deferred
    `later` work and a valid `.wiki/measure.json`, advance directly to preliminary review instead of
    spending an extra redundant `build` turn on the already-green commit."""

    from . import oneshot_measure

    if not (path and o.get("review_prep") and not keep_screens and not o.get("retell_to")
            and not o.get("fake_fix") and not o.get("later")):
        return False
    if not oneshot_harness.profile(o, "build")["unify_review_prep"]:
        return False
    pending = ((o.get("rrsi") or {}).get("history") or [{}])[-1]
    if (not tests_head or not checks or checks.get("suite") != "full" or not checks.get("count")
            or checks.get("red") != [] or pending.get("stage") != "build" or pending.get("verdict") != "pending"
            or pending.get("head") != tests_head or pending.get("scope") != rrsi.scope({**o, "tests_head": tests_head}, "build")
            or ((o.get("inflight") or {}).get("experiment") or {}).get("stage") == "tests"
            or not (path / measure_plan.PLAN).is_file()):
        return False
    try:
        if head(path) != tests_head or specs.dirty(path):
            return False
        oneshot_measure.planned(path, spec, tests_head)
    except (OSError, ValueError):
        return False
    return True


def _save_tested_contract(spec: dict, o: dict, runner: dict, gate: str, tests_head: str, pins: list,
                          *, path: Path | None = None, checks=None, witness=None) -> bool:
    repin = any(o.get(k) for k in ("tests_head", "fixture_from", "auto_repin_context", "fake_fix", "review_upgrade", "review_prep"))
    keep_screens = o.get("retell_to") == "build-front" or o.get("screen")
    fast_track = _can_fast_track_review_prep(path, spec, o, bool(keep_screens), tests_head=tests_head, checks=checks)
    next_stage = "review" if fast_track else (o.get("retell_to") or "build")
    oneshot_spec.saved(spec["repo"], **({} if keep_screens else {"done": oneshot_slice.build_done(spec, gate)}),
                       # the record is version 2's now, whatever version the run started at
                       oneshot={**({} if repin else convergence.advance_milestone(o, "tests_pinned")),
                                "version": max(o.get("version", 1), 2), "stage": next_stage,
                                "retell_to": None, "fixture_from": None, "fixture_work": None, "tests_head": tests_head,
                                "auto_repin_context": None,
                                "repin_witness": {**witness, "tests_head": tests_head} if witness else None,
                                "contract": runner["contract"] + runner["config"], "runner_config": runner["config"],
                                "runner": runner["command"], "runner_root": runner["root"], "gate": gate, "cases": pins,
                                "after_measure_runner": runner.get("after_measure_runner") or "", "case_runner": None,
                                "review_runner": runner["review_command"], "review_cases": review_cases(spec, pins),
                                "review_head": tests_head if fast_track else None, "review_upgrade": None,
                                "review_prep": None, **({"fix": None} if fast_track or o.get("fix") == "verify" else {}),
                                "attempts": 0, "working": "review" if fast_track else None, **_fake_fix_after_fields(o)})
    return fast_track


def _offline_tests(path, run, spec, runner):
    """Validate selection before packaging or live calls. Ordinary TDD tests may still be red."""
    o = spec["oneshot"]
    if not runner["review_command"]:
        return None, ""
    files = runner["contract"] + runner["config"]
    snapshot = fixture_work(path, files, [])
    quick = junit(path, run, spec, runner["review_command"], review=True)
    if run is not None:
        run.checks = rrsi.junit_result(quick, "review")
    if fixture_work(path, files, []) != snapshot:
        return None, "오프라인 검사 중 계약이나 실행 설정이 변경됐습니다."
    if why := selector_problem(spec, quick):
        return None, why
    outside = {source(path, c[2], runner.get("root", "")) for c in cases(spec, quick) if c[2]} - set(runner["contract"])
    if outside:
        return None, "오프라인 계획 검사 경로가 contract에 없습니다 — " + ", ".join(sorted(outside))
    if not (o.get("revision") and o.get("source_exclusions")):
        return quick, ""
    failed = sorted({c[1] for c in quick if c[3] in ("failure", "error")})
    if not failed:
        return quick, ""
    if o.get("fake_fix"):
        return None, "지정된 계약의 오프라인 검사를 고치세요. 기존 구현과 다른 계약은 유지하세요 — " + ", ".join(failed)
    # An inherited design gap is ordinary implementation work. No owner decision or live retry.
    prep = {"runner": runner, "files": snapshot, "failed": failed, "design": o.get("design_head")}
    oneshot_spec.saved(spec["repo"], oneshot={"review_prep": prep})
    return None, ("외부 호출 전 오프라인 검사 실패 — " + ", ".join(failed)
                  + ". The server froze the contract and runner. Fix these production failures now, then "
                    'return oneshot-runner {"reuse":true}. Do not change tests or run the live suite.')


_RECENT_FULL_JUNIT: dict[tuple, tuple[str, list]] = {}


def _working_tree_sha(path: Path) -> str:
    """Exact Git tree SHA of `path` (clean or dirty) without touching `.git/index`."""
    if not specs.dirty(path):
        done = specs.sh(["git", "rev-parse", "HEAD^{tree}"], path)
        return done.stdout.strip() if not done.returncode else ""
    idx_res = specs.sh(["git", "rev-parse", "--git-path", "index"], path)
    if idx_res.returncode:
        return ""
    src = Path(idx_res.stdout.strip())
    src = src if src.is_absolute() else path / src
    with tempfile.TemporaryDirectory(prefix="wiki-tree-") as tmp:
        copy = Path(tmp) / "index"
        if src.is_file():
            shutil.copy2(src, copy)
        env = {**os.environ, "GIT_INDEX_FILE": str(copy)}
        add = subprocess.run(["git", "add", "-A"], cwd=path, env=env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30)
        if add.returncode:
            return ""
        tree = subprocess.run(["git", "write-tree"], cwd=path, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30)
        return tree.stdout.strip() if not tree.returncode else ""


def _probe_cache_key(path: Path, o: dict, runner_cmd: str, tree_sha: str, producer) -> tuple:
    revision = o.get("smoke_revision") or {}
    return (str(path.resolve()), tree_sha, runner_cmd, o.get("design_head") or "", o.get("run"),
            o.get("active_slice"), revision.get("ts"), revision.get("text_ts"), producer)


def _forget_full_junit(path: Path) -> None:
    """A new full attempt supersedes earlier reports even if it fails."""
    folder = str(path.resolve())
    for key in list(_RECENT_FULL_JUNIT):
        if key[0] == folder:
            _RECENT_FULL_JUNIT.pop(key, None)


def _remember_full_junit(path: Path, spec: dict, runner_cmd: str, found: list, candidate="") -> None:
    if not found or any(c[3] != "passed" for c in found):
        return
    if candidate:  # held() accepted a clean commit. Never pair its report with a subsequent worktree edit.
        tree = specs.sh(["git", "rev-parse", f"{candidate}^{{tree}}"], path)
        tree_sha = tree.stdout.strip() if not tree.returncode else ""
    else:
        tree_sha = _working_tree_sha(path)
    if not tree_sha:
        return
    if len(_RECENT_FULL_JUNIT) >= 8:
        _RECENT_FULL_JUNIT.pop(next(iter(_RECENT_FULL_JUNIT)))
    key = _probe_cache_key(path, spec["oneshot"], runner_cmd, tree_sha, _gate_producer(spec))
    _RECENT_FULL_JUNIT[key] = candidate, list(found)


def _additive_manifest(path, base, name, references):
    """Only new selector lines for this turn may change an already verified runner's inputs."""
    if not base or Path(name).suffix.lower() not in {".txt", ".list", ".md", ".csv", ".tsv"}:
        return False
    try:
        if not plain(path / name):
            return False
        diff = specs.sh(["git", "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                         "-U0", base, "--", name], path)
    except (OSError, subprocess.SubprocessError):
        return False
    if diff.returncode or "\0" in diff.stdout or "\ufffd" in diff.stdout:
        return False
    in_hunk = added = False
    for line in diff.stdout.split("\n"):
        if line.startswith("@@ "):
            in_hunk = True
        elif not in_hunk:
            if line.startswith(("old mode ", "new mode ")) or line.endswith(" 100755"):
                return False
        elif line.startswith("-"):
            return False
        elif line.startswith("+") and line[1:].strip():
            if not references.search(line[1:]):
                return False
            added = True
    return added


def _pin_files(path, spec, runner, moved, base):
    """Return targetable contract files and whether an additive selector needs offline verification."""
    o = spec["oneshot"]
    active = oneshot_slice.current(spec)
    if (not moved or not active or active.get("revision") or repinning(o)
            or any(o.get(k) for k in ("revision", "review_upgrade", "fixture_from", "review_prep"))
            or not (tests := planned(spec))):
        return [], False
    prior = oneshot_slice.merged_runner(spec)
    if (not prior or prior["runner"] != runner["command"] or prior["review_runner"] != runner["review_command"]
            or prior["runner_root"] != (runner.get("root") or "")):
        return [], False
    files, manifests = [], []
    config = set(runner["config"]) | set(prior["runner_config"])
    for name in moved:
        if oneshot_slice.is_build_config(name):
            return [], False
        if name in config:
            manifests.append(name)
            continue
        if not oneshot_fix._is_test_path(name):
            return [], False
        if re.fullmatch(r"(?:tests?[._-])?index\.(?:json|md|txt)", Path(name).name, re.I):
            continue
        if name not in runner["contract"]:
            return [], False
        files.append(name)
    if not files:
        return [], False
    if manifests:
        refs = [*files, *(Path(f).stem for f in files), *(t["test_name"] for t in tests)]
        references = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, refs)) + r")(?!\w)")
        if not all(_additive_manifest(path, base, name, references) for name in manifests):
            return [], False
    return files, bool(manifests)


def _test_reports(path, run, spec, runner, again, *, moved=(), base=""):
    if bool(runner["review_command"]) != _needs_review_runner(spec):
        raise ProtocolRefusal("리뷰용 계획 검사나 머지된 리뷰 회귀 검사가 있을 때만 review_command를 반드시 선언한다")
    quick, found = None, []
    files, manifest_in_config = _pin_files(path, spec, runner, moved, base)
    if files:
        found = junit(path, run, spec, runner["command"], pin_runner={**runner, "contract": files})
    targeted = bool(found)
    if not targeted:
        quick, why = _offline_tests(path, run, spec, runner)
        if why:
            return [], why
        quick_failures = list(getattr(run, "test_failures", []) or [])
        found = _run_tests_junit(path, run, spec, runner["command"], again=again)
    found_failures = list(getattr(run, "test_failures", []) or [])
    reviewed = {tuple(c[:3]) for c in quick or [] if c[3] == "passed"}
    # Full/review divergence blocks pinning before ordinary implementation failures.
    failed = [c[1] for c in sorted(found, key=lambda c: tuple(c[:3]) not in reviewed)
              if c[3] in ("failure", "error")]
    if run is not None:
        run.checks = rrsi.junit_result(found, "targeted" if targeted else "full")
        run.failed_cases = failed
    prep = spec["oneshot"].get("review_prep")
    if quick is not None and failed and prep and prep["failed"] != failed:
        oneshot_spec.saved(spec["repo"], oneshot={"review_prep": {**prep, "failed": failed}})
    if why := red(spec, found, again):
        return [], why
    pins = cases(spec, found)
    if runner["review_command"]:
        selected = review_cases(spec, pins)
        if targeted:
            if not (manifest_in_config or selected):
                return pins, ""
            quick, why = _offline_tests(path, run, spec, runner)
            if why:
                return [], why
            quick_failures = getattr(run, "test_failures", []) or []
        if why := review_problem(spec, pins, selected, quick, initial=found, targeted=targeted):
            combined = []
            for failure in [*quick_failures, *found_failures]:
                if failure not in combined:
                    combined.append(failure)
            if run is not None:
                run.test_failures = combined
            details = oneshot_gate_failure.format_for_worker({"failure_details": combined})
            return [], f"리뷰용 계약 검사 실패 — {why}" + ("\n" + details if details else "")
    if not targeted:
        _remember_full_junit(path, spec, runner["command"], found)
    return pins, ""


def _check_upgrade(path, o, runner, gate, moved):
    if not o.get("review_upgrade"):
        return
    base = o["review_upgrade"]
    config = set(o.get("runner_config") or [])
    if (runner["command"] != o["runner"] or gate != o["gate"] or runner["root"] != o.get("runner_root", "")
            or runner.get("after_measure_runner", "") != (o.get("after_measure_runner") or o.get("case_runner") or "")
            or set(runner["contract"]) != set(o["contract"]) - config or not config <= set(runner["config"])):
        raise ProtocolRefusal("리뷰 검사 추가 시 기존 전체 명령, 기준 경로와 계약 파일을 유지하세요")
    if set(moved) - set(runner["config"]):
        raise ProtocolRefusal("기존 실행 설정과 새 리뷰 실행 설정만 변경할 수 있습니다")
    # A product source file cannot become editable by adding its path to config.
    if new := set(moved) - config:
        existing = specs.sh(["git", "--literal-pathspecs", "ls-tree", "-rz", "--name-only", base, "--", *sorted(new)], path)
        if existing.returncode or existing.stdout:
            raise ProtocolRefusal("기존 소스 파일을 새 리뷰 실행 설정으로 바꿀 수 없습니다")


def _tested_runner(path, run, spec, runner, base, moved, fixture_from, manifests):
    o = spec["oneshot"]
    if o.get("revision"):
        run.trial_head = head(path)
        if not o.get("review_prep"):
            _inherit_revision_contract(path, o, moved, runner)
    check_assignment(spec, runner)
    if o.get("revision"):
        _revision_edits(path, o, [n for n in moved if n not in manifests], runner, base)
    gate = o["gate"] if fixture_from else " && ".join([runner["command"].replace("{report}", REPORT), *runner["after"]])
    _check_upgrade(path, o, runner, gate, moved)
    return gate


def _undeclared_test(path, spec, runner, moved, manifests):
    o = spec["oneshot"]
    # Pinned by class and name, by file only when named: a planned test outside them could be weakened unseen.
    tests = [t["test_name"].lower() for t in planned(spec)]
    mentions = lambda f: (path / f).is_file() and any(   # noqa: E731
        t in (path / f).read_bytes().decode("utf-8", "ignore").lower() for t in tests)
    declared_files = set(runner["contract"] + runner["config"]) | checkpoint_sheets(path, o) | set(manifests)
    if loose := [f for f in moved if f not in declared_files and mentions(f)]:
        return "계획 테스트 이름이 든 파일은 `contract` 에 적는다 — " + ", ".join(loose[:10])
    return ""


def _audit_repin(path, run, spec, base, names, manifests, stuck):
    o = spec["oneshot"]
    allowed = set(o.get("contract") or []) | set(manifests)
    why, blocked = repin_critic.check_repin(path, run, spec, base, names, allowed, specs.sh, oneshot_critic)
    if not why:
        return ""
    ctx = o.get("auto_repin_context") or {}
    if blocked:
        run.repin_blocked = True
        stuck.repin_blocked(spec, why)
    elif ctx.get("auto_approved"):
        oneshot_spec.saved(spec["repo"], oneshot={"auto_repin_context": {
            **ctx, "repin_rejects": ctx.get("repin_rejects", 0) + 1}})
    return why


def tested(path: Path, run, spec: dict, final: str = "") -> str:
    """The turn names its test command and files, and every planned test fails in that command's JUnit report
    because the application is not there yet: then the server writes the command into the adapter as the gate,
    commits the turn's files, and pins the contract files, the tool's configuration and each planned case."""

    o = spec["oneshot"]
    repin = repinning(o)   # the app exists, so a planned test may pass
    anchor, why = _tested_anchor(path, spec, o)
    if why:
        return why
    from . import oneshot_stuck
    # The reviewer saw a complete build. A test rewrite must preserve that build, not the pre-build draft.
    repair = (o.get("fake_fix") or {}).get("head") if o.get("revision") else None
    fixture_from = o.get("fixture_from") or oneshot_stuck.approved_fixture_transition(spec, replay=True)
    if repair:
        fixture_from = repair
    base = fixture_from or o.get("review_upgrade") or anchor
    names = moved = _real_changed(path, base)
    if fixture_from:
        names, runner = fixture_runner(path, spec, o, base, moved)
        if names is None:
            return runner
    else:
        runner = declared(path, final, shape(o), tools(o), allow_empty_contract=not planned(spec),
                          frozen=o.get("review_prep"))
    approved = getattr(run, "inherited_pin", "") or approved_inherited_pin(path, spec)
    retirement = oneshot_pins.retirement(o)
    consumers = getattr(run, "runtime_consumers", None)
    if (retirement or consumers) and oneshot_pins.MANIFEST not in runner["contract"] + runner["config"]:
        runner["contract"].append(oneshot_pins.MANIFEST)
    if approved:
        if approved in runner["config"]:
            raise ProtocolRefusal("승인된 테스트를 실행 설정으로 선언할 수 없습니다.")
        if approved not in runner["contract"]:
            runner["contract"].append(approved)
    audit = bool(fixture_from or o.get("auto_repin_context"))
    manifests = repin_critic.manifests(names) if audit else []
    if manifests and not fixture_from:
        with pause.suspend(spec["repo"], "runtime_lock"):
            repin_critic.validate_inputs(path, spec, manifests, exclusions.verify, provision)
    gate = _tested_runner(path, run, spec, runner, base, moved, fixture_from, manifests)
    again = repin or _restored_premerged_base(path, spec, anchor, moved, runner)
    if approved or (repin and not audit):
        names = [n for n in names if n in runner["contract"] + runner["config"]]
    if why := _undeclared_test(path, spec, runner, moved, manifests):
        return why
    before = (snapshot(path, moved), run.trial_head if o.get("revision") else head(path), moved)
    run.trial_head = before[1]
    run.repin_report = {} if manifests else None
    pins, why = _test_reports(path, run, spec, runner, again, moved=() if fixture_from else moved, base=base)
    if why:
        return why
    # A file the report names for a planned case is the case's file: one left out of `contract` is not pinned.
    if outside := sorted({source(path, c[2], runner["root"]) for c in pins if c[2]}
                         - set(runner["contract"])):
        return "계획 테스트 사례가 `contract` 에 없는 파일에서 나왔다 — " + ", ".join(outside[:10])
    if (fixture_from or o.get("review_upgrade")) and set(pins) != {tuple(c) for c in o["cases"]}:
        return "픽스처 교정 뒤 고정 검사 목록이 달라졌습니다" if fixture_from else "리뷰 검사 추가 뒤 고정 검사 목록이 달라졌습니다"
    if audit and (why := _audit_repin(path, run, spec, base, names, manifests, oneshot_stuck)):
        return why
    try:
        witness = repin_proof.collect(path, o, manifests, run.repin_report, planned(spec), deferred(o))
    except (ValueError, OSError) as exc:
        return str(exc)
    if (snapshot(path, moved), head(path), _real_changed(path, base)) != before:
        return "계획 테스트를 돌리는 동안 작업트리가 바뀌었다"
    if approved and approved_inherited_pin(path, oneshot_spec.spec_of(spec["repo"])) != approved:
        raise ProtocolRefusal("검사 중 이전 조각 테스트의 승인이 달라졌습니다.")
    if retirement and (why := oneshot_pins.retirement_problem(path, o, retirement)):
        raise ProtocolRefusal(why)
    if consumers and not oneshot_pins.exact_file(path, consumers):
        raise ProtocolRefusal(f"검사 중 의존성 목록이 달라졌습니다 — {oneshot_pins.MANIFEST}")
    adapter = path / ".wiki" / "adapter.toml"
    try:   # every table but `[slots]` is kept as written; one that is there but unreadable is never replaced
        old = adapter.read_bytes().decode("utf-8") if adapter.exists() else ""   # its line endings as they are
        slots = tomllib.loads(old).get("slots", {})
    except (OSError, ValueError) as exc:
        return f"`.wiki/adapter.toml` 를 읽지 못했다 — 고쳐 두면 게이트를 그 `[slots]` 에 적는다 — {exc}"
    adapter.parent.mkdir(parents=True, exist_ok=True)
    adapter.write_text(connect.adapter_text({**slots, "gate_cmd": gate}, old), encoding="utf-8", newline="\n")
    names = sorted({*names, ".wiki/adapter.toml"})
    _commit_contract(path, names, _contract_commit_message(repin, again))
    tests_head = head(path)   # the last server command, before the watch is read
    if seen := oneshot_owner_data.read(spec["repo"]):   # after every server command: before the save
        return seen   # a retold turn finds the commit made and keeps it as the tests' commit
    fast_track = _save_tested_contract(spec, o, runner, gate, tests_head, pins, path=path,
                                       checks=getattr(run, "checks", None), witness=witness)
    tag = " · 사전 리뷰 직행" if fast_track else ""
    specs.note(run, f"계약 테스트 커밋 {tests_head[:12]} · 파일 {len(runner['contract'])}개 · 테스트 {len(pins)}개 고정{tag}")
    return ""


def _inherited_exclusion(path, o, base, name):
    old = specs.sh(["git", "show", f"{base}:{name}"], path, 30)
    return not old.returncode and exclusions.hit(exclusions.restricted(o), name + "\n" + old.stdout)


def cleanup_evidence(path: Path, spec: dict, escalation: dict) -> list[str]:
    """A draft's existing exclusion is a local obligation, already decided by the owner."""
    o = spec.get("oneshot") or {}
    if (o.get("stage") != "tests" or not o.get("revision") or not o.get("source_exclusions")
            or escalation.get("scope") not in ("plan", "maintenance")):
        return []
    try:
        exclusions.verify(path, spec)
    except exclusions.ExcludedFiles as problem:
        paths = {p.split(":")[0] for p in escalation.get("where", []) if isinstance(p, str)}
        if paths.intersection(problem.paths):
            base = o["revision"]["checkpoint"]
            inherited = [p for p in problem.paths if _inherited_exclusion(path, o, base, p)]
            return inherited if paths.intersection(inherited) else []
    except ValueError:
        pass  # Other validation or access failures keep their own recovery route.
    return []


def _inherit_revision_contract(path, o, moved, runner):
    """Additive binding: a revision cannot drop unchanged regressions by forgetting a filename."""
    root = path.resolve()
    files = set(o.get("contract") or []) | {p for p in moved if oneshot_fix._is_test_path(p)}
    pins = set(runner["config"] + runner["contract"])
    config = set(o.get("runner_config") or [])
    for name in sorted(files - pins):
        source = path / name
        if not source.is_file():
            continue   # Replacements remain subject to the assigned IDs and full regression gate.
        if not source.resolve().is_relative_to(root):
            raise ProtocolRefusal("작업트리 밖의 계약 경로 — " + name)
        runner["config" if name in config or oneshot_slice.is_build_config(name) else "contract"].append(name)
    for key in ("contract", "config"):
        runner[key].sort()


def _revision_edits(path, o, moved, runner, base):
    if prep := o.get("review_prep"):
        if (prep["design"] != o.get("design_head") or prep["runner"] != runner or
                fixture_work(path, list(prep["files"]), []) != prep["files"]):
            raise ProtocolRefusal("오프라인 검사에서 고정한 계약과 실행 설정을 유지하세요.")
        return
    # A retired source in the imported production code would prevent even the first contract run.
    # Allow only those files to be cleaned first. tested() commits only the pins, never this repair.
    outside = set(moved) - set(runner["contract"] + runner["config"])
    if bad := [p for p in sorted(outside) if not _inherited_exclusion(path, o, base, p)]:
        raise ProtocolRefusal("검사 단계에서는 계약과 기존 제외 대상만 고칠 수 있습니다 — " + ", ".join(bad))


def check_assignment(spec, runner):
    s = oneshot_slice.current(spec)
    if not s:
        return
    pins = set(runner["contract"] + runner["config"])
    if s.get("revision"):
        o = spec["oneshot"]
        if runner["command"] != o["runner"] or runner["root"] != o.get("runner_root", ""):
            raise ProtocolRefusal("기존 전체 검사 명령과 실행 위치를 유지하세요.")
        if missing := set(s["tests"]) - {t["id"] for t in planned(spec)}:
            raise ProtocolRefusal("이전 검사 ID의 범위를 보존하세요 — " + ", ".join(sorted(missing)))
        tree = Path(spec["worktree"])
        if lost := [p for p in set(s["contract"]) - pins if (tree / p).exists()]:
            raise ProtocolRefusal("이전 계약 파일을 포함하세요 — " + ", ".join(sorted(lost)))
        return
    if s.get("resume_slice"):
        if pins != set(s["contract"]):
            raise ValueError("수정 조각에서 다른 계약 파일을 고정할 수 없습니다")
        return
    if spec["oneshot"].get("rescue"):
        other = {p for row in spec["oneshot"]["slices"] if row["id"] != s["id"] for p in row["contract"]}
        shared = {p for row in spec["oneshot"]["slices"] if row["id"] != s["id"]
                  for p in oneshot_fix._shared_runner_files(row)}
        bad_contract = other & set(runner["contract"])
        bad_config = (other - shared) & set(runner["config"])
        if wrong := bad_contract | bad_config | (set(s["contract"]) - pins):
            raise ValueError("복구한 조각의 계약 파일을 확인하세요 — " + ", ".join(sorted(wrong)))


def head(path: Path) -> str:
    return specs.sh(["git", "rev-parse", "HEAD"], path).stdout.strip()


def build_gate_env(spec: dict, plan: dict) -> dict | None:
    env = toolchain(spec)
    design = {n["env"] for _, n in oneshot_needs.secret_needs(spec)}
    dropped_excluded, _ = oneshot_needs.slice_excluded_secrets(spec, plan)
    if drop := oneshot_needs.server_only(design, plan["inputs"]) | dropped_excluded:
        return {k: v for k, v in (os.environ if env is None else env).items() if k.upper() not in drop}
    return env


def _failure_record(path: Path, verdict: dict) -> dict:
    analysis = verdict.get("failure_analysis") or {}
    return {
        "head": verdict.get("head") or head(path),
        "ts": time.time(),
        "category": analysis.get("category") or "code_defect",
        "summary": analysis.get("summary") or "",
        "failed_tests": list(analysis.get("failed_tests") or []),
        "matched": analysis.get("matched") or "",
        "fingerprint": analysis.get("fingerprint") or "",
    }


def _safety_approach(path: Path, final: str) -> str:
    first = next((line.strip() for line in str(final or "").splitlines() if line.strip()), "")
    if first:
        return first[:160]
    subj = specs.sh(["git", "log", "-1", "--format=%s"], path).stdout.strip()
    return (subj or "수정 시도")[:160]


def _handle_safety_filter(path: Path, run, spec: dict, verdict: dict, final: str, again_cls=str) -> str:
    repo = spec["repo"]
    o = spec["oneshot"]
    store = oneshot_spec.store(repo)
    analysis = verdict["failure_analysis"]
    fp = analysis.get("fingerprint") or ""
    why = f"게이트 실패 — {verdict['reason']}\n{verdict['tail']}"
    prev = dict(o.get("safety_mitigation") or {})
    same_case = bool(prev and prev.get("status") not in ("resolved", "exhausted")
                     and (not prev.get("fingerprint") or prev.get("fingerprint") == fp))
    record = _failure_record(path, verdict)
    if not same_case or not prev.get("research_done"):
        mitigation = {
            "status": "researching", "fingerprint": fp, "failed_tests": record["failed_tests"],
            "research_done": False, "candidates": [], "tried": [],
        }
        # Research resumes directly into a build, including when the gate ran in the review worker.
        repair = FULL_GATE_REPAIR if o.get("stage") == "review" else {}
        oneshot_spec.saved(repo, oneshot={**repair, "safety_mitigation": mitigation, "last_gate_failure": record})
        if oneshot_escalate.research_safety(repo, store, "build", why, analysis):
            raise SafetyResearchStarted()
        mitigation.update(status="mitigating", research_done=True,
                          candidates=list(oneshot_gate_failure.DEFAULT_SAFETY_CANDIDATES))
        oneshot_spec.saved(repo, oneshot={"safety_mitigation": mitigation})
        return again_cls(oneshot_gate_failure.format_safety_prompt(mitigation))
    tried = [*list(prev.get("tried") or []), {
        "round": len(prev.get("tried") or []) + 1, "head": record["head"],
        "approach": _safety_approach(path, final), "outcome": "여전히 검열 차단",
        "observed": analysis.get("matched") or verdict["reason"],
    }]
    mitigation = {**prev, "tried": tried, "failed_tests": record["failed_tests"]}
    if len(tried) >= oneshot_gate_failure.SAFETY_MAX_ROUNDS:
        mitigation["status"] = "exhausted"
        oneshot_spec.saved(repo, oneshot={"safety_mitigation": mitigation, "last_gate_failure": record})
        raise OwnerAction(oneshot_gate_failure.format_safety_report(mitigation))
    mitigation["status"] = "mitigating"
    oneshot_spec.saved(repo, oneshot={"safety_mitigation": mitigation, "last_gate_failure": record})
    return again_cls(oneshot_gate_failure.format_safety_prompt(mitigation))


def _handle_gate_failure(path: Path, run, spec: dict, gate: str, gate_env: dict | None,
                         verdict: dict, final: str, again_cls=str):
    repo = spec["repo"]
    analysis = verdict.get("failure_analysis") or oneshot_gate_failure.classify([], verdict["tail"], verdict["reason"])
    category = analysis["category"]
    if category == "external_transient":
        if not run.halt.wait(TRANSIENT_RETRY_WAIT):
            retry = _judge_full(path, run, spec, gate, gate_env)
            if retry["ok"]:
                return retry, ""
            verdict = retry
            analysis = retry.get("failure_analysis") or oneshot_gate_failure.classify([], retry["tail"], retry["reason"])
        oneshot_spec.saved(repo, oneshot={"last_gate_failure": _failure_record(path, verdict)})
        raise OwnerAction(oneshot_gate_failure.format_for_owner(
            analysis, title="외부 API 일시 장애가 재시도 뒤에도 이어져 멈췄습니다.",
            guidance="잠시 뒤 외부 서비스 상태를 확인한 다음 `[재개]`를 눌러 주세요."))
    if category == "external_account":
        oneshot_spec.saved(repo, oneshot={"last_gate_failure": _failure_record(path, verdict)})
        raise OwnerAction(oneshot_gate_failure.format_for_owner(
            analysis, title="외부 API 키·잔액·계정 제한으로 테스트를 진행할 수 없어 멈췄습니다.",
            guidance="API 키 유효성·잔액(한도)·계정의 모델 사용 승인 상태를 확인한 뒤 `[재개]`를 눌러 주세요."))
    if category == "safety_filter":
        return None, _handle_safety_filter(path, run, spec, verdict, final, again_cls)
    oneshot_spec.saved(repo, oneshot={"last_gate_failure": _failure_record(path, verdict)})
    return None, f"게이트 실패 — {verdict['reason']}\n{verdict['tail']}"


def _judge_full(path, run, spec, gate, gate_env):
    expect = getattr(run, "verify_head", "")
    return judged(path, run, spec, [gate], gate_env, **({"expect": expect} if expect else {}))


def _run_build_gate(path: Path, run, spec: dict, gate: str, plan: dict, final: str, again_cls=str):
    o = spec["oneshot"]
    cur_head = head(path)
    prev = o.get("last_gate_failure") or {}
    if o.get("stage") != "review" and prev and prev.get("head") == cur_head and o.get("turn_head") == cur_head:
        raise OwnerAction(oneshot_gate_failure.format_unreproducible_stop(prev))
    gate_env = build_gate_env(spec, plan)
    if binding := _full_gate_binding(spec, plan, gate, _runner_suffix(gate, spec, path)):
        gate_env = _GateEnv(gate_env, spec, binding)
    _, withheld_calls = oneshot_needs.slice_excluded_secrets(spec, plan)
    verdict = _judge_full(path, run, spec, gate, gate_env)
    if not verdict["ok"]:
        retried, why = _handle_gate_failure(path, run, spec, gate, gate_env, verdict, final, again_cls)
        if why:
            return None, gate_env, withheld_calls, why
        verdict = retried
    updates: dict = {}
    if o.get("last_gate_failure"):
        updates["last_gate_failure"] = None
    if (sm := o.get("safety_mitigation")) and sm.get("status") not in ("resolved", "exhausted"):
        updates["safety_mitigation"] = {**sm, "status": "resolved"}
    if updates:
        oneshot_spec.saved(spec["repo"], oneshot=updates)
    return verdict, gate_env, withheld_calls, ""


def uncommitted(path: Path) -> str:
    """Why the worktree holds changes the gate would not judge, or empty: the gate runs on a clean HEAD."""

    before = specs.status(path)
    if not before.stdout.strip():
        return ""
    reason = "커밋 안 된 변경" if not before.returncode else before.stdout.strip()[3:]
    return ProtocolWhy(f"게이트 실패 — {reason}\n{before.stdout.strip()}")


def _budget_redesign_update(o: dict) -> dict:
    b_state = o.get("budget") or {}
    if (b_state.get("redesign") or {}).get("status") == "running":
        return {"budget": {**b_state, "redesign": {**b_state["redesign"], "status": "done"}}}
    return {}


def _full_gate_evidence(spec: dict, candidate: str) -> dict:
    o = spec["oneshot"]
    return {
        "full_gate_head": candidate,
        "gate": {"command": o["gate"], "head": candidate, "passed": True, "tier": "full", "at": time.time(),
                 "cases": len(o.get("cases") or [])},
        "regression": {"head": candidate, "ok": True, "cases": len(oneshot_pins.regression(spec))},
    }


def _build_save_extra(spec: dict, o: dict, verdict: dict, plan: dict, quick: str = "") -> dict:
    candidate = verdict["head"]
    if not oneshot_slice.current(spec):
        return {**_budget_redesign_update(o), "full_gate_head": candidate}
    if quick:
        evidence = {
            "gate": {"command": quick, "full_command": o["gate"], "head": candidate, "passed": True,
                     "tier": "fast", "at": time.time(), "cases": len(verdict["gate_cases"])},
            "full_gate_head": None, "regression": None,
        }
    else:
        evidence = _full_gate_evidence(spec, candidate)
    return {
        **_budget_redesign_update(o), **evidence,
        "smoke": {"head": candidate, "at": time.time(),
                  "stages": [st["id"] for st in (plan.get("smoke") or {}).get("stages") or []]},
    }


def _offline_build(path: Path, run, spec: dict, plan: dict):
    """Use the credential-free runner on the exact candidate for a separate review check."""
    o = spec["oneshot"]
    candidate = head(path)
    found = []
    if o.get("review_runner"):
        command = run_as(o["review_runner"].replace("{report}", REPORT), o, path)
        verdict = judged(path, run, spec, [command], review_env(path, spec, plan), review=True, expect=candidate)
        if not verdict["ok"]:
            return candidate, [], f"리뷰 검사 실패 — {verdict['reason']}\n{verdict['tail']}"
        found = verdict.get("gate_cases") or []
        if why := selector_problem(spec, found, pinned=o["cases"]):
            return candidate, found, why
        if verdict["head"] != candidate or head(path) != candidate or specs.dirty(path):
            return candidate, found, "오프라인 검사 중 작업트리나 HEAD가 변경됐습니다."
    elif o.get("review_cases") or _needs_review_runner(spec):
        return candidate, [], "고정된 리뷰 검사에 필요한 review_command가 없습니다."
    return candidate, found, ""


def _review_build(path: Path, run, spec: dict, plan: dict, diagnosis: dict, sent) -> str:
    o = spec["oneshot"]
    candidate, found, why = _offline_build(path, run, spec, plan)
    if why:
        return why
    recorded = sent.passed(path, o, [])
    if o.get("run_cases") is not None:
        recorded["run_cases"] = sorted({tuple(c) for c in o["run_cases"]} | {c[:3] for c in found})
    if why := oneshot_owner_data.read(spec["repo"]):
        return why
    if candidate and not getattr(run, "trial_summary", ""):
        run.trial_summary = _commit_subject(path, candidate, oneshot_critic.hidden(run))
    # Keep the last full build and its evidence untouched. Only this HEAD can enter provisional review.
    oneshot_spec.saved(spec["repo"], oneshot={"stage": "review", "working": "review", "review": None,
                                              "review_head": candidate, "attempts": 0, "fix": None,
                                              "build_repair": _build_repair(path, o, candidate),
                                              "pending_review_findings": None, **diagnosis, **recorded,
                                              **oneshot_pins.retained_contract(o)})
    checks = "리뷰 검사 통과 · " if found else ""
    specs.note(run, f"{checks}독립 사전 리뷰 · {candidate[:12]} · 전체 게이트와 실측 대기")
    return ""


def _build_report(path, run, spec, final, sent):
    o = spec["oneshot"]
    if verify := getattr(run, "verify_head", ""):
        if verify != (_plan_candidate(o) or o.get("review_head")) or head(path) != verify:
            return "전체 게이트 검사 대상 커밋이 바뀌었다 — 다시 빌드한다"
        if _plan_candidate(o):
            return sent.unchanged(path, o)
        return ""
    return sent.unchanged(path, o, getattr(run, "token", None)) or reported(spec, final)


def _review_outside(path, o, changed):
    locations = [t.replace("\\", "/") for t in _measurement_targets(o)]
    targets = {Path(p) for target in locations for p in re.findall(r"[\w./-]+\.[\w-]+", target)}
    dirs = {p.parent for p in targets} | {Path(t.strip("` ")) for t in locations if t.strip("` ").endswith("/")}
    if not dirs:
        return []
    names = {p.stem for p in targets}
    for target in locations:
        names.update(re.findall(r"\b(\w+)\s*\(", target))
        if match := re.search(r"([\w./-]+\.[\w-]+):(\d+)", target):
            baseline = o.get("review_head") or o.get("built_head")
            lines = (measure_plan.committed(path, baseline, match[1]) or b"").decode("utf-8", "replace").splitlines()
            if 0 < int(match[2]) <= len(lines):
                names.update(re.findall(r"\b(?:class|def|fun|function|fn)\s+(\w+)", lines[int(match[2]) - 1]))
    symbol = "|".join(map(re.escape, names)) or "(?!)"
    caller = re.compile(rf"(?m)(?:\b(?:import|from|using|require|include)\b[^\n]*\b(?:{symbol})\b|\b(?:{symbol})\s*[.(])")
    outside = []
    for name in changed:
        file = Path(name)
        if (oneshot_fix._is_test_path(name) or file.suffix in (".md", ".txt")
                or any(file.parent == d or d != Path(".") and d in file.parents for d in dirs)):
            continue
        blob = measure_plan.committed(path, "HEAD", name)
        if not blob or not caller.search(blob.decode("utf-8", "replace")):
            outside.append(name)
    return outside


def _build_repair(path, o, candidate):
    if o.get("fix") == "verify" and (o.get("build_repair") or {}).get("head") == candidate:
        return o["build_repair"]
    if o.get("fix") not in ("review", "measure"):
        return None
    result = {"kind": o["fix"], "head": candidate}
    approved = next((m for m in reversed(o.get("measures") or []) if m.get("owner")), None)
    if (o["fix"] == "review" and approved and approved["owner"].get("approve") is True
            and exclusions.current(o, approved) and review_module()._is_ancestor(path, approved["head"], candidate)):
        result.update(approved_head=approved["head"], files=committed_changed(path, approved["head"], candidate))
    return result


def _can_fast_gate(path: Path, o: dict, plan: dict, suffix: str, candidate: str) -> bool:
    if "app" not in plan or plan["app"].get("build") or suffix:
        return True
    # Without a separate packaging command only a test or documentation edit can reuse a full build.
    base = o.get("full_gate_head")
    if not base or not candidate or not (path / plan["app"]["run"]["folder"]).is_dir():
        return False
    try:
        files = committed_changed(path, base, candidate)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    config = set(o.get("runner_config") or [])
    for name in files:
        if name in config or name.startswith((".wiki/", "scripts/")) or oneshot_slice.is_build_config(name):
            return False
        if not (oneshot_fix._is_test_path(name) or name.endswith((".md", ".rst", ".adoc"))
                or name.startswith("docs/") and name.endswith(".txt")):
            return False
    return True


def _package_command(path: Path, spec: dict, app: dict, suffix: str | None = None) -> str | None:
    o = spec["oneshot"]
    if build := app.get("build"):
        return run_as(build, o, path)
    if suffix is None:
        return _runner_suffix(run_as(o["gate"], o, path), spec, path)
    return suffix


def _package_candidate(path, run, spec, plan, suffix, candidate, expected):
    if candidate != expected:
        return "앱 빌드 대상과 검사 커밋이 다릅니다."
    try:
        if package := _package_command(path, spec, plan["app"], suffix):
            # Packaging gets its own environment, without any full-test input.
            result = judged(path, run, spec, [package], env=build_gate_env(spec, plan), expect=candidate)
            if not result["ok"]:
                return f"앱 빌드 실패 — {result['reason']}\n{result['tail']}"
    except ValueError as exc:
        return str(exc)
    return ""


def _checked_fast_gate(path: Path, run, spec: dict, plan: dict, review_pins: list) -> tuple[dict, str]:
    candidate, found, why = _offline_build(path, run, spec, plan)
    if problem := why or green(review_pins, found):
        return {}, problem
    return {"head": candidate, "gate_cases": found}, ""


def _checked_full_gate(path: Path, run, spec: dict, gate: str, plan: dict, final: str,
                       review_pins: list, answers: list) -> tuple[dict, str]:
    from . import oneshot_answers as sent

    verdict, gate_env, withheld_calls, why = _run_build_gate(path, run, spec, gate, plan, final, again_cls=sent.Again)
    if why:
        return {}, why
    if (expected := getattr(run, "verify_head", "")) and verdict["head"] != expected:
        return {}, "전체 게이트가 검증 대상과 다른 HEAD에서 실행됐습니다."
    if isinstance(gate_env, _GateEnv) and "gate_cases" not in verdict:
        return {}, "전체 게이트의 JUnit 보고서를 확인할 수 없습니다."

    def check_cases(found):
        # Review cases must pass exactly once, even if a full-only case could be deferred or excluded.
        if review_pins and (problem := green(review_pins, found)):
            return problem
        return sent.ran(found, answers, spec["oneshot"], path)

    return verdict, held(path, run, spec, verdict, check_cases,
                         env_override=gate_env, skipped_calls=withheld_calls)


def verify_for_review(path: Path, run, spec: dict) -> str:
    """Verify the measured commit without re-entering the build, smoke or publication stages."""
    from . import oneshot_measure

    o = spec["oneshot"]
    gate = run_as(o["gate"], o, path)
    record = oneshot_slice.field(spec, "gate")
    if not gate or (isinstance(record, dict) and record.get("tier") == "fast" and not _matches_runner(gate, spec, path)):
        return "고정한 전체 게이트 명령을 확인할 수 없습니다."
    plan = oneshot_measure.planned(path, spec, run.verify_head)
    review_pins = (o.get("review_cases") or []) + review_regression(spec)
    if (review_pins or o.get("review_runner")) and (why := selector_problem(spec, None, pinned=o["cases"])):
        return why
    return _checked_full_gate(path, run, spec, gate, plan, "", review_pins, [])[1]


def built(path: Path, run, spec: dict, final: str) -> str:
    """A done-report meeting every item, the contract tests unchanged, the gate green on a clean HEAD, and
    every node id pinned at the tests commit passing: then the run moves to the backend review."""

    o = spec["oneshot"]
    from . import oneshot_answers as sent, oneshot_measure, oneshot_repair_diagnostic as diagnostic, oneshot_smoke
    if (response := diagnostic.build_report(path, run, spec, final)) is not None:
        return response
    verify = getattr(run, "verify_head", "")
    if why := _build_report(path, run, spec, final, sent) or pinned(path, o):
        return why
    try:
        answers = sent.answered(path, spec, final, getattr(run, "token", None))
        gate = run_as(o["gate"], o, path)   # the worktree as it is now: a file the build moved out is refused
        if why := uncommitted(path):
            return why
        if not verify and o.get("fix") in ("measure", "review"):
            base, frozen, allowed = _repair_scope(spec)
            changed_paths = committed_changed(path, base) if base else []
            gap = owner().active_measure_gap(o)
            if not gap and (edits := frozen.intersection(map(Path, changed_paths))):
                return ProtocolWhy(f"실측 범위 밖의 수정입니다. {base} 기준으로 다음 파일의 변경만 되돌리고 "
                                   "회귀 검사는 오프라인 테스트에 추가하세요 — " + ", ".join(sorted(map(str, edits))))
            sources = [p for p in changed_paths if Path(p) not in allowed and not (gap and Path(p) in frozen)]
            if o["fix"] == "review" and (outside := _review_outside(path, o, sources)):
                return ProtocolWhy("리뷰 지적 파일·관련 호출부 범위 밖의 수정입니다 — " + ", ".join(outside))
        diagnosis = {} if verify else diagnosis_fields(spec, final, path)
        plan = oneshot_measure.planned(path, spec, "HEAD")   # committed, as the screen reads it: never an ignored file
    except ProtocolRefusal as e:
        return ProtocolWhy(str(e))
    except ValueError as e:
        return str(e)
    cand_head = verify or head(path)
    if not verify:
        if cand_head and cand_head != "unread":
            run.patch_sig, run.touched_files = rrsi.patch_fingerprint(path, cand_head)
            if repeat_why := rrsi.check_pruned_repeat(o, run.patch_sig, run.touched_files, cand_head):
                run.pruned_repeated = True
                return ProtocolWhy(repeat_why)
    # Static probes remain useful for slices without real episodes.
    preview = getattr(run, "experiment", None) or (o.get("fix") == "review" and o.get("review_runner"))
    measure_first = oneshot_harness.measure_first_enabled(spec, plan)
    diagnostic_required = diagnostic.required(spec)
    suffix = _runner_suffix(gate, spec, path)
    producer_first = bool(_full_gate_binding(spec, plan, gate, suffix))
    can_defer = not verify and not answers and o.get("fix") != "full_gate" and not diagnostic_required and not producer_first
    if preview and can_defer and not measure_first:
        return _review_build(path, run, spec, plan, diagnosis, sent)
    review_pins = []
    fast_gate = False
    if (measure_first or producer_first) and o.get("review_runner") and not diagnostic_required and suffix is not None:
        quick = _runner_command(o, "review_runner")
        if quick == o["runner"]:
            return ProtocolWhy("review_command는 전체 명령과 분리한다")
        exclusions.check(o, [run_as(quick.replace("{report}", REPORT), o, path)], "게이트 명령")
        if why := selector_problem(spec, None, pinned=o["cases"]):
            return why
        review_pins = (o.get("review_cases") or []) + review_regression(spec)
        # Legacy unsliced runs store only a command string and have no slice gate record to defer.
        fast_gate = can_defer and bool(oneshot_slice.current(spec)) and _can_fast_gate(path, o, plan, suffix, cand_head)
    elif why := _offline_build(path, run, spec, plan)[2]:
        return why
    if fast_gate:
        verdict, why = _checked_fast_gate(path, run, spec, plan, review_pins)
    else:
        _forget_full_junit(path)
        verdict, why = _checked_full_gate(path, run, spec, gate, plan, final, review_pins, answers)
        if not why and suffix == "" and verdict.get("gate_cases") and not verdict.get("diagnostic"):
            _remember_full_junit(path, spec, o["runner"], verdict["gate_cases"], verdict["head"])
    if why:
        return why
    if "app" in plan and (fast_gate or (suffix == "" and plan["app"].get("build"))):
        if why := _package_candidate(path, run, spec, plan, suffix, verdict["head"], cand_head):
            return why
    if not getattr(run, "trial_summary", ""):
        run.trial_summary = _commit_subject(path, verdict["head"], oneshot_critic.hidden(run))
    if why := oneshot_critic.check(path, run, spec, verdict["head"], plan):
        return why
    if why := oneshot_measure.check_startup(path, run, spec, plan, measure_first):
        # A developer check can fail while the episode still owns the regular launch.
        run.startup = getattr(run, "startup", None) or (verdict["head"], "", False)
        return why
    if why := oneshot_smoke.smoked(path, run, spec) \
            or (recorded := sent.passed(path, o, answers)) \
            and oneshot_owner_data.read(spec["repo"]):   # the gate, the health check, the smoke and `passed`'s Git read ran
        return why   # the watch is judged last, before the stage is saved
    extra = _build_save_extra(spec, o, verdict, plan, quick if fast_gate else "")
    # `working` names PR #1's push before its worker starts: a server that dies in between leaves it for `recover`.
    oneshot_spec.saved(spec["repo"], oneshot={"stage": "measure", "built_head": verdict["head"], "attempts": 0,
                                              "working": "publish", "fix": None, "pending_review_findings": None,
                                              "review_head": None, "build_repair": _build_repair(path, o, verdict["head"]),
                                              "dev_ui": bool(plan.get("dev_ui")),
                                              **diagnosis, **recorded, **extra, **oneshot_pins.retained_contract(o),
                                              **convergence.advance_milestone(o, "gate_passed")})
    if oneshot_spec.PIPELINE:
        oneshot_spec.PIPELINE.ensure(spec, verdict["head"], plan)
    specs.note(run, f"백엔드 빌드 통과 · {verdict['head'][:12]}" + (f" · 답한 발견 {len(answers)}개" if answers else ""))
    return ""


def _runner_suffix(command: str, spec: dict, path: Path) -> str | None:
    """Resolved commands after the entire pinned runner, empty for the runner alone, None for a mismatch."""
    o = spec["oneshot"]
    runner = o.get("runner")
    if not runner or REPORT not in command:
        return None
    try:
        expected = run_as(runner.replace("{report}", REPORT), o, path).strip()
    except ValueError:
        return None
    cmd = command.strip()
    if cmd == expected:
        return ""
    if cmd.startswith(expected) and (rest := cmd[len(expected):].lstrip()).startswith("&&"):
        return rest[2:].strip()
    return None


def _matches_runner(command: str, spec: dict, path: Path) -> bool:
    return _runner_suffix(command, spec, path) is not None


def _read_gate_cases(report: Path, hide: dict[str, str]) -> list[tuple[str, str, str, str]] | None:
    if not plain(report):
        return None
    try:
        root = ElementTree.parse(report).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    found = oneshot_calls.listed(root)
    if leaked := sorted({label for c in found for v, label in hide.items() if any(v in f for f in c[:3])}):
        raise ValueError(f"테스트 사례 이름에 비밀 값이 들어 있다 — {', '.join(leaked)}: 값을 사례 이름에 넣지 말라")
    return found


@pause.server_test
def judged(path: Path, run, spec: dict, commands: list[str], env: dict | None, *, review: bool = False,
           frontend_only: bool = False, **kw) -> dict:
    """`specs.judge` of `commands` in `env` as the server runs a gate: the output shows no secret `env` carries, and
    each command's JUnit report, which may quote one, is written outside the tree, counted and deleted after."""

    from .oneshot_measure_plan import gate_adapter_env
    from . import oneshot_repair_diagnostic as diagnostic
    exclusions.verify(path, spec)
    exclusions.check(spec["oneshot"], commands, "게이트 명령")
    private = getattr(env, "private", None)
    if not review:
        env = test_env(path, env, None, None, gate_adapter_env)
    env = exclusions.filtered(spec, env)
    producer = None
    if not review and not frontend_only and diagnostic.required(spec):
        candidate = kw.get("expect") or head(path)
        producer, commands = diagnostic.gate_commands(path, run, spec, commands, candidate)
        if not commands:
            return producer
        kw["expect"] = candidate
    reports = [oneshot_spec.store(spec["repo"]).folder / "junit" / f"gate-{time.time_ns()}-{i}.xml" for i in range(len(commands))]
    reports[0].parent.mkdir(parents=True, exist_ok=True)
    hide = oneshot_needs.hidden(spec, env, private)
    if hasattr(run, "gate_hide"):
        run.gate_hide = hide
    try:
        # A server-only gate before review has no builder chat.
        verdict = specs.judge(path, [c.replace(REPORT, literal(r.as_posix())) for c, r in zip(commands, reports)], run.halt,
                              lambda text: specs.note(run, text) if getattr(run, "chat", None) else None,
                              env=env, hide=hide, **kw)
        if not review:
            oneshot_calls.ran(spec, reports)
        if not verdict["ok"]:
            verdict["reason"] = masked(verdict["reason"], hide)
            verdict["tail"] = masked(verdict["tail"], hide)
            failures = oneshot_gate_failure.extract_junit(reports, hide)
            analysis = oneshot_gate_failure.classify(failures, verdict["tail"], verdict["reason"])
            verdict["failure_details"] = failures
            verdict["failure_analysis"] = analysis
            verdict["tail"] = oneshot_gate_failure.format_for_worker(verdict)
        if producer:
            verdict.update({k: producer[k] for k in ("gate_cases", "diagnostic", "diagnostic_sha256")})
        elif review or _matches_runner(commands[0], spec, path):
            if (found := _read_gate_cases(reports[0], hide)) is not None:
                run.checks = rrsi.junit_result(found, "review" if review else "full")
                if verdict.get("ok"):
                    verdict["gate_cases"] = found
        return verdict
    finally:
        for r in reports: r.unlink(missing_ok=True)  # noqa: E701


def _excluded_regression_pins(spec: dict, pins: list[list[str]], skipped_calls) -> set[tuple[str, ...]]:
    if not skipped_calls:
        return set()
    design = (spec.get("oneshot") or {}).get("design") or {}
    reaching = oneshot_calls.reaching(design)
    skipped_names = {n for cid in skipped_calls for n in reaching.get(cid, ())}
    return {tuple(p) for p in pins if any(named(n, p[1]) for n in skipped_names)}


def regression_ok(spec: dict, found, *, skipped_calls=()) -> str:
    """Merged pins follow the full design's timing even when the active slice owns none of them."""

    pins = oneshot_pins.regression(spec)
    if not pins:
        return ""
    allow_skip = _excluded_regression_pins(spec, pins, skipped_calls)
    due = deferred({"design": spec["oneshot"].get("design") or {}})
    why = green(pins, found, due, allow_skip=allow_skip)
    return f"머지된 조각의 회귀 검사가 통과하지 않았다 — {why}" if why else ""


def held(path: Path, run, spec: dict, verdict: dict, also=lambda found: "",
         *, env_override: dict | None = None, skipped_calls=()) -> str:
    """Empty when every case pinned at the tests commit passes in a run of the pinned command, the merged slices'
    regression cases pass in the same report, and `also` finds nothing wrong with that run's cases, and the run
    left HEAD and the worktree as the green gate saw them."""

    o = spec["oneshot"]
    if o.get("stage") in ("build-front", "pr") and deferred(o) and not o.get("screen"):
        approved = measured(o, o.get("built_head")) or {}
        if why := missing_evidence(o, approved):
            return why
        if candidate_changed(path, approved["head"], verdict["head"]):
            return Remeasure("실측 뒤 구현이나 입력이 바뀌었다 — 현재 후보를 다시 빌드하고 실측한 뒤 승인한다")
    found = verdict["gate_cases"] if "gate_cases" in verdict else junit(path, run, spec, o["runner"],
                                                                         env_override=env_override)
    if run is not None and not getattr(run, "checks", None):
        run.checks = rrsi.junit_result(found, "full")
    if why := green(o["cases"], found, deferred(o)) or also(found) or regression_ok(
            spec, found, skipped_calls=skipped_calls):
        return why
    if "diagnostic" in verdict:
        from . import oneshot_repair_diagnostic as diagnostic
        evidence = Path(verdict["diagnostic"])
        if not evidence.is_file() or diagnostic.digest(evidence) != verdict["diagnostic_sha256"]:
            return "T156 일반 검사에 전달한 진단 파일이 변경됐습니다"
    if head(path) != verdict["head"] or specs.dirty(path):
        return "계획 테스트를 돌리는 동안 작업트리가 바뀌었다"
    return ""


# -- Slices: branch, worktree, merge and the screen unlock (`26-pipeline-pr-slices.md`) ----------------------

def _cross_slice_hits(spec: dict, path: Path, worker: str, text: str, local_edits, failed_metrics):
    if worker == "measure":
        metrics = failed_metrics if failed_metrics is not None else oneshot_measure_scope.parse_failed_metrics(text)
        if metrics:
            return oneshot_fix.implicated_measure(spec, metrics)
        owners = oneshot_fix.ownership(specs.sh, path, spec)
        try:
            return oneshot_fix.implicated(spec, owners, text, local_edits)
        except ValueError:
            return {}
    owners = oneshot_fix.ownership(specs.sh, path, spec)
    return oneshot_fix.implicated(spec, owners, text, local_edits)


def cross_slice(spec: dict, worker: str, text: str, local_edits=(), *, details=None,
                failed_metrics=None, **fields):
    """Pause and reserve a single fix before any Git writes. Dispatch once the caller releases its tree."""
    s = oneshot_slice.current(spec)
    if not s or s.get("resume_slice") or not oneshot_slice.merged(spec):
        return None
    repo = spec["repo"]
    path = Path(s["worktree"])
    if worker in ("tests", "build"):
        text = oneshot_fix.failures(text)
        if not text:
            return None
    hits = _cross_slice_hits(spec, path, worker, text, local_edits, failed_metrics)
    if not hits:
        return None
    with oneshot._lock, oneshot_slice.at(s["id"]):
        raw = oneshot_spec.raw(repo)
        current = oneshot_slice.current(raw)
        if current.get("id") != s["id"] or current.get("paused"):
            return lambda: True
        sid, locations = next(iter(hits.items()))
        target = oneshot_slice.find(raw, sid)
        root = Path(specs.channels.repo_for(repo))
        main, why = _synced_main(root, raw)
        if why:
            raise ValueError(why)
        oneshot_fix.git(specs.sh, root, "merge-base", "--is-ancestor", target["merge"]["commit"], main)
        updated = oneshot_fix.record(raw, root, main, target, worker, text, locations, head(path))
        if details:
            # Save the case before committing the handoff. A failed write must not park a cut.
            metadata = details()
            updated["told"][-1].update(metadata)
            updated["fixes"][-1]["implicated_by"].update(metadata)
        oneshot_spec.saved(repo, oneshot={**updated, **fields})
    return lambda: start_fix(repo, updated["active_slice"])


def start_fix(repo: str, sid: str) -> bool:
    with oneshot._lock, oneshot_slice.at(sid):
        raw = oneshot_spec.raw(repo)
        s = oneshot_slice.current(raw)
        if s.get("id") != sid or s.get("working") != "cut":
            return True
        try:
            root = Path(specs.channels.repo_for(repo))
            if why := _materialize(s, root, s["branch"], Path(s["worktree"]), s["base"]):
                raise ValueError(why)
            if oneshot_fix.checkout(specs.sh, root, s) != s["base"]:
                raise ValueError(f"{s['branch']} HEAD ≠ {s['base']}")
            oneshot_storage.handoff(specs, root, Path(s["worktree"]))
            target_stage = "tests" if s.get("stage") == "tests" else "build"
            spec = oneshot_spec.saved(repo, oneshot={"working": target_stage})
            text = tests_text(spec) if target_stage == "tests" else build_text(spec)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            oneshot_spec.store(repo).stop("fix-cut", str(exc))
            return True
    with oneshot_slice.at(sid):
        send(repo, target_stage, text)
    return True


def asks_owner(stage, final, why):
    return not why and stage in owner().OPEN and specs.asks(final)


def route_turn(path, run, spec, stage, final, why):
    if why:
        return why, None
    try:
        return "", fix_turn(path, run, spec, stage, final)
    except ProtocolRefusal as exc:
        return ProtocolWhy(str(exc)), None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return str(exc), None


def failed_check_fix(spec, stage, why, hide):
    # The server's gate may be the first to name a broken upstream file.
    if stage in ("tests", "build") and type(why) is str and why:
        if oneshot_gate_failure.classify([], why, why)["category"] in (
                "external_transient", "external_account", "safety_filter"):
            return None
        try:
            s = oneshot_slice.current(spec)
            local_edits = ()
            if s and not s.get("resume_slice") and s.get("worktree") and s.get("slice_base"):
                local_edits = _real_changed(Path(s["worktree"]), s["slice_base"])
            return cross_slice(spec, stage, masked(why, hide), local_edits=local_edits)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"{why}\n{exc}") from exc


def _check_fix_merge(path, run, spec, s, stage, final):
    if specs.asks(final) and not _claimed_complete(stage, final):
        return None
    repo = spec["repo"]
    raw = oneshot_spec.raw(repo)
    paused = oneshot_slice.find(raw, s["id"])
    fix = oneshot_slice.find(raw, paused.get("paused"))
    if not fix.get("merge") or fix.get("resume_slice") != s["id"]:
        raise ValueError(f"수정 조각 `{paused.get('paused')}` 의 병합 기록을 확인할 수 없습니다")
    root = Path(specs.channels.repo_for(repo))
    fields = oneshot_fix.integrate(specs.sh, root, paused, fix)
    oneshot_spec.saved(repo, oneshot=fields)
    specs.note(run, f"충돌 병합 완료 · {fields['head'][:12]} (기반 {fields['base'][:12]})")
    if fields.get("stopped"):
        run.checked = True
        return lambda: True
    return None


def _declared_runner_config(stage: str, final: str) -> list[str]:
    if stage != "tests":
        return []
    try:
        value = oneshot.block(final, RUNNER)
    except ValueError:
        return []
    if not isinstance(value, dict) or not isinstance(value.get("config"), list):
        return []
    return [str(x) for x in value["config"] if isinstance(x, str) and x]


def _pin_edit_reason(s, edits):
    return (f"{s['id']}에서 이전 조각의 고정 계약을 변경했습니다. 기준 커밋 {s['slice_base']} — {', '.join(edits)}. "
            "다른 작업을 보존하면서 해당 변경만 기준과 대조하고 기존 검사를 유지한 채 이 조각의 구현을 고치세요. "
            "계약 자체의 수정이 필요하면 승인된 계약 수정 절차를 사용하세요.")


def _runtime_consumers(path, spec):
    """Only the active tests may join existing dependency rows. Pin the exact committed result."""
    from . import refactor_run
    from .oneshot_evidence_files import committed, strict

    o, s = spec["oneshot"], oneshot_slice.current(spec)
    if (s not in (o.get("slices") or []) or s.get("stage") != "tests"
            or any(o.get(k) for k in ("fixture_from", "review_upgrade", "review_prep", "fake_fix", "auto_repin_context"))):
        return None
    name, base, candidate = oneshot_pins.MANIFEST, s["slice_base"], head(path)
    allowed = {t["id"] for t in planned(spec)}
    try:
        def git(*args):
            return oneshot_fix.git(specs.sh, path, "--literal-pathspecs", *args)

        git("merge-base", "--is-ancestor", base, candidate)
        mode = git("ls-tree", "-z", base, "--", name).partition(" ")[0]
        pin = {"path": name, "mode": mode, "after": git("rev-parse", f"{candidate}:{name}")}
        if mode not in ("100644", "100755") or not oneshot_pins.exact_file(path, pin):
            return None
        before, after = committed(path, base, name), committed(path, candidate, name)
        if not before or not after:
            return None
        original, updated = (strict(raw.decode("utf-8")) for raw in (before, after))
        if not all(isinstance(v, dict) and isinstance(v.get("oneshot"), list) for v in (original, updated)):
            return None
        if not refactor_run.equivalent(name, before, json.dumps(original).encode()):
            return None
        added = False
        for old, new in zip(original["oneshot"], updated["oneshot"], strict=True):
            oneshot_runtime.dependency(old, set(), set())
            oneshot_runtime.dependency(new, set(), set())
            if "model" in old:
                oneshot_runtime.model_parts(old["model"])
            previous, tests = set(old["tests"]), new["tests"]
            extra = set(tests) - previous
            if (not extra <= allowed or len(tests) != len(set(tests))
                    or [t for t in tests if t in previous] != old["tests"]):
                return None
            added |= bool(extra)
            old["tests"] = tests
        if added and refactor_run.equivalent(name, json.dumps(original).encode(), after):
            return pin
    except (ValueError, RecursionError):
        pass
    return None


def _retire_model(path, spec, grant):
    from . import refactor_run
    from .oneshot_evidence_files import committed, strict

    name = oneshot_pins.MANIFEST
    before = committed(path, grant["base"], name)
    after = committed(path, grant["candidate"], name)
    if not before or not after:
        raise ProtocolRefusal("의존성 목록의 변경 전후를 확인할 수 없습니다.")
    value = strict(before.decode("utf-8"))
    rows = value.get("oneshot") if isinstance(value, dict) else None
    if not isinstance(rows, list) or not refactor_run.equivalent(name, before, json.dumps(value).encode()):
        raise ProtocolRefusal("기존 의존성 목록을 확인하세요.")
    removed = []
    for row in rows:
        oneshot_runtime.dependency(row, set(), set())
        if "model" in row and oneshot_runtime.model_parts(row["model"])[-1] == grant["retire_sha256"]:
            removed.append(row)
    if len(removed) != 1:
        raise ProtocolRefusal("제거할 모델의 SHA-256이 기존 목록의 한 항목과 일치해야 합니다.")
    rows.remove(removed[0])
    if not refactor_run.equivalent(name, json.dumps(value).encode(), after):
        raise ProtocolRefusal("승인한 모델 하나만 제거하고 나머지 의존성과 설정은 유지하세요.")
    owners = oneshot_fix.contract_owners(spec)
    if any(p in owners and p != name for p in _real_changed(path, grant["base"])):
        raise ProtocolRefusal("다른 조각의 고정 파일 변경은 함께 승인할 수 없습니다.")


def approved_inherited_pin(path, spec, *, applying=False):
    """Only the owner's explicit action can authorize an exact inherited correction."""

    o, s = spec["oneshot"], oneshot_slice.current(spec)
    grant = (o.get("told") or [{}])[-1].get("inherited_pin")
    if not grant:
        return ""
    entry = (spec.get("escalations") or [{}])[-1]
    target = (entry.get("escalation") or {}).get("target") or ""
    base, design = s.get("slice_base"), o.get("design_head")
    model = "retire_sha256" in grant
    stage = "build" if model else "tests"
    if (not o.get("run") or grant["run"] != o["run"] or o.get("stage") != stage
            or not s or grant["slice"] != s["id"] or oneshot_slice.lane() != s["id"]
            or s.get("stage") != stage or s.get("resume_slice") or s.get("revision") or s.get("paused")
            or grant["base"] != base or grant["design_head"] != design or grant["tests_head"] != o.get("tests_head")
            or grant["path"] in (s.get("contract") or [])
            or grant["proposal_ts"] != entry.get("ts") or grant["target"] != target):
        if applying:
            raise ProtocolRefusal("실행, 조각 또는 승인한 설계가 일치하지 않습니다.")
        return ""
    name, candidate = grant["path"], grant["candidate"]
    before, after = grant["before"], grant["after"]
    file, _, test = target.partition("::")
    if model:
        if target != oneshot_pins.MANIFEST or name != target or not re.fullmatch("[0-9a-f]{64}", grant["retire_sha256"]):
            raise ProtocolRefusal("모델 제거 대상과 SHA-256을 확인하세요.")
    elif file != name or not test.strip() or "::" in test or not oneshot_fix._is_test_path(name):
        raise ProtocolRefusal("제안에 명시된 이전 조각 테스트만 승인할 수 있습니다.")
    from .oneshot_chapter_engine import relative
    if (not s.get("worktree") or path != Path(s["worktree"]) or not relative(name)
            or oneshot_slice.is_build_config(name) or name not in oneshot_fix.contract_owners(spec)
            or not all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value or "")
                       for value in (base, design, candidate, before, after))
            or base == design or before == after):
        raise ProtocolRefusal("제안의 이전 조각 파일과 전체 Git 식별자를 확인하세요.")

    def git(*args):
        return oneshot_fix.git(specs.sh, path, "--literal-pathspecs", *args)

    if applying:
        if candidate != head(path):
            raise ProtocolRefusal("승인할 커밋이 현재 HEAD와 다릅니다.")
        git("merge-base", "--is-ancestor", base, design)
        git("merge-base", "--is-ancestor", design, candidate)
        original = git("ls-tree", "-z", base, "--", name)
        mode = original.partition(" ")[0]
        if mode not in ("100644", "100755") or original != f"{mode} blob {before}\t{name}\0":
            raise ProtocolRefusal("조각 기반 커밋의 파일이 승인 요청과 다릅니다.")
        grant["mode"] = mode
        if model:
            if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", grant["tests_head"]):
                raise ProtocolRefusal("고정된 테스트 커밋 전체를 확인하세요.")
            git("merge-base", "--is-ancestor", grant["tests_head"], candidate)
            _retire_model(path, spec, grant)
        else:
            git("grep", "-q", "-F", "-e", test, base, "--", name)
    else:
        git("merge-base", "--is-ancestor", candidate, "HEAD")
    if not oneshot_pins.exact_file(path, grant):
        raise ProtocolRefusal(f"승인한 내용과 커밋 또는 작업 파일이 다릅니다 — {name}")
    return name


def fix_turn(path, run, spec, stage, final):
    s = oneshot_slice.current(spec)
    if stage not in ("tests", "build") or not s or not oneshot_slice.merged(spec):
        return None
    if s.get("paused"):
        if s.get("fix_merge"):
            return _check_fix_merge(path, run, spec, s, stage, final)
        run.checked = True
        return lambda: True
    spec = _reconcile_slice_base(spec["repo"], path, spec)
    s = oneshot_slice.current(spec)
    if pending := pending_fix(spec["repo"]):
        run.checked = True
        return pending
    if s.get("revision"):
        # The owner selected a full project revision. Use the normal contract and build checks below.
        return None
    if s.get("resume_slice"):
        paths = (_real_changed(path, s["tests_head"]) if stage == "build" and s.get("tests_head")
                 else _fix_changes(path, spec, s))
        check_scope(path, spec, paths)
        return None
    paths = _real_changed(path, s["slice_base"])
    if pin := oneshot_pins.retirement(spec["oneshot"]):
        if why := oneshot_pins.retirement_problem(path, spec["oneshot"], pin):
            raise ProtocolRefusal(why)
    approved = approved_inherited_pin(path, spec) if stage == "tests" else ""
    if approved:
        run.inherited_pin = approved
    config = _declared_runner_config(stage, final)
    manifest = oneshot_pins.MANIFEST
    if manifest in config and any(manifest in (row.get("contract") or []) for row in oneshot_slice.merged(spec)):
        raise ProtocolRefusal(f"이전 조각의 의존성 목록은 실행 설정으로 선언할 수 없습니다 — {manifest}")
    contracts = oneshot_fix.contract_owners(spec, shared=() if approved else config)
    if pin:
        contracts.pop(pin["path"], None)  # Validated above, even if a previous runner omitted the manifest.
    elif stage == "tests" and manifest in paths and manifest in contracts:
        if consumers := _runtime_consumers(path, spec):
            run.runtime_consumers = consumers
            contracts.pop(manifest)
    contract_edits = [p for p in paths if p in contracts and p != approved]
    # Evidence in a completion table can name every requirement, and passing summaries mention phrases
    # like "error logging" or "failure handling". Scan prose only when no passing closing block was emitted.
    report = ""
    if not _claimed_complete(stage, final) and not specs.asks(final):
        prose = BLOCK.sub(lambda m: "" if m[1] == "choices" else m[0], final.partition("```done-report")[0])
        report = masked(prose, getattr(run.chat, "hide", None))
    next_step = cross_slice(spec, stage, report, local_edits=paths)
    if next_step:
        run.checked = True
    elif contract_edits:
        raise ProtocolRefusal(_pin_edit_reason(s, contract_edits))
    return next_step


def _fix_changes(path, spec, s):
    """Exclude only the server's design sheets at the approved revision. Keep all earlier code edits in scope."""
    base, o = s["slice_base"], spec["oneshot"]
    if not o.get("design_head"):
        return _real_changed(path, base)
    anchor, why = _tested_anchor(path, spec, o)
    if why:
        raise ValueError(why)
    paths = _real_changed(path, anchor)
    if anchor == base:
        return paths
    earlier = set(committed_changed(path, base, anchor)) - oneshot_spec.design_files(o).keys()
    return sorted(earlier.union(paths))


def check_scope(path, spec, paths):
    if outside := oneshot_fix.scope(specs.sh, path, spec, paths):
        raise ValueError("수정 조각 범위 밖의 경로 — " + ", ".join(outside))


def pending_fix(repo):
    if not oneshot_slice.lane() or oneshot_slice.lane() == oneshot_slice.SCREEN:
        return None
    spec = oneshot_spec.spec_of(repo)
    s = oneshot_slice.current(spec)
    words = s.get("defects_pending") or []
    for word in words:
        if word.get("upstream"):
            remaining = [w for w in words if w != word]
            try:
                return cross_slice(spec, "owner", word["text"], defects_pending=remaining,
                                   details=lambda: feedback_fields(word.get("feedback")))
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                # Older servers could enqueue an ambiguous report. Surface it once and release the handoff.
                oneshot_spec.store(repo).put(working=None, defects_pending=remaining, stopped={
                    "reason": "block", "state": s["stage"], "detail": f"{exc}\n{word['text']}"})
                return lambda: True


def feedback_fields(case):
    if not case:
        return {}
    return dict(source="dev_ui", focus_case_id=case["id"], feedback=case,
                chapter_id=case["chapter_id"], episode_id=case["episode_id"], artifact_ref=case["artifact_ref"])


def owner_fix(repo, text, details=None):
    raw = oneshot_spec.raw(repo)
    s = oneshot_slice.current(raw)
    if not s or s.get("resume_slice") or not oneshot_slice.merged(raw):
        return None
    if oneshot_stop_policy.is_decision_required(s.get("stopped")):
        raise ValueError(oneshot_stop_policy.block_message(s.get("stopped")))
    with oneshot_slice.at(s["id"]):
        if s.get("paused") or s.get("stage") == "merging":
            raise ValueError(f"{s['id']} 병합 상태를 먼저 확인하세요")
        spec = oneshot_spec.spec_of(repo)
        if not (s.get("inflight") or s.get("working")):
            return cross_slice(spec, "owner", text, details=details)
        owners = oneshot_fix.ownership(specs.sh, Path(spec["worktree"]), spec)
        if not oneshot_fix.implicated(spec, owners, text, ()):
            return None
        # A live turn still owns the tree and its charge. Divert its handoff, never steer an inline fix.
        word = {"text": text, "upstream": True, "ts": time.time(), "stage": s["stage"]}
        if details:
            word.update(details())
        oneshot_spec.saved(repo, oneshot={"defects_pending": [*(s.get("defects_pending") or []), word]})
        return lambda: True


def _fix_merge_prompt(spec: dict, paused: dict, fix: dict, main: str, paths: list[str], stage: str) -> str:
    listed = "\n".join(f"- `{p}`" for p in paths) if paths else "- (inspect git status)"
    follow = build_text(spec) if stage == "build" else tests_text(spec)
    preserve = (
        "The landed project revision is the current owner decision. Start with its design, measure plan, "
        "adapter, contracts and runner. Port the paused slice's still-required behavior and coverage onto it. "
        "Inspect all changes against the new main, including auto-merged files and additions unique to the "
        "paused branch. Remove superseded integrations and obsolete fixtures before running any code. "
        "Never restore withdrawn sources, credentials, actions or previous measurement assumptions."
        if fix.get("revision") else
        "Never drop either side's functionality, tests, or endpoints. Keep this slice's pinned contract files "
        "unchanged and keep this slice's `.wiki/measure.json` and `.wiki/adapter.toml`."
    )
    return (
        f"Upstream fix `{fix['id']}` (for slice `{fix.get('slice')}`) landed on `main` (`{main[:12]}`), "
        f"and merging `main` into `{paused['branch']}` produced merge conflicts.\n"
        f"The server already started this exact no-commit merge of `{main}` in your worktree so `MERGE_HEAD` and "
        "the index stages (:1:, :2:, :3:) and conflict markers are ready.\n\n"
        f"Conflicting files:\n{listed}\n\n"
        "Resolve this merge cleanly in this turn:\n"
        "1. Inspect git status, git diff, or the conflicting files directly and combine BOTH "
        f"the landed `{fix['id']}` changes from `main` AND slice `{paused['id']}`'s implementation.\n"
        f"2. {preserve}\n"
        "3. Remove all conflict markers (`<<<<<<<`, `=======`, `>>>>>>>`), verify the build and tests pass "
        f"(including `{fix['id']}`'s regression tests and slice `{paused['id']}`'s contract tests).\n"
        "4. Stage the resolved files with git add and finish the merge with git commit -m. "
        "Do NOT run merge, rebase, fetch, or push — `MERGE_HEAD` is already prepared by the server.\n"
        "5. Then finish this stage's normal verification and return the required closing block.\n\n"
        + follow
    )


def _ensure_fix_main_synced(root: Path, raw: dict, fix: dict) -> None:
    if (fix.get("merge") or {}).get("commit"):
        _, why = _synced_main(root, raw)
        if why:
            raise ValueError(why)


def resume_paused(repo, sid, *, resolve=False):
    with oneshot._lock, oneshot_slice.at(sid):
        raw = oneshot_spec.raw(repo)
        paused = oneshot_slice.find(raw, sid)
        fix = oneshot_slice.find(raw, paused.get("paused"))
        if not fix.get("merge") or fix["resume_slice"] != sid:
            return
        tree = paused["worktree"]
        paused_stage = paused["stage"]
    try:
        release = hold(work._busy, work_lock, tree, "조각 작업트리가 사용 중입니다", kind="turn")
    except HTTPException as exc:
        with oneshot._lock, oneshot_slice.at(sid):
            oneshot_spec.saved(repo, oneshot={"active_slice": sid, "working": None, "stopped": {
                "reason": "fix-merge", "state": paused_stage, "detail": str(exc.detail)}})
        return
    try:
        with oneshot._lock, oneshot_slice.at(sid):
            raw = oneshot_spec.raw(repo)
            paused = oneshot_slice.find(raw, sid)
            fix = oneshot_slice.find(raw, paused.get("paused"))
            if not fix.get("merge") or fix["resume_slice"] != sid:
                return
            paused_stage = paused["stage"]
        root = Path(specs.channels.repo_for(repo))
        _ensure_fix_main_synced(root, raw, fix)
        merge_info = None
        if resolve and oneshot_fix.merge_head(specs.sh, Path(tree)):
            merge_info = oneshot_fix.prepare_conflict_merge(specs.sh, root, paused, fix)
        else:
            try:
                fields = oneshot_fix.integrate(specs.sh, root, paused, fix)
            except oneshot_fix.MergeConflictError as exc:
                if not resolve and not (fix.get("revision") and exc.paths):
                    raise
                merge_info = oneshot_fix.prepare_conflict_merge(specs.sh, root, paused, fix)
        # A slice with no tests of its own inherits the revision's config and both selectors as one unit.
        inherited = {}
        if (fix.get("revision") and paused.get("tests_head") and not paused.get("tests")
                and not paused.get("cases") and not paused.get("review_cases")
                and set(paused.get("contract") or []) <= set(paused.get("runner_config") or [])):
            base = merge_info[0] if merge_info else fields["base"]
            inherited = _inherited_suite(raw, Path(tree), base)
        with oneshot._lock, oneshot_slice.at(sid):
            if merge_info is None:
                spec = oneshot_spec.saved(repo, oneshot={**fields, **inherited, "active_slice": sid})
                if fields.get("stopped"):
                    return
                stage = fields["stage"]
                prompt = STAGES[stage][2](spec)
            else:
                main, landed, paths = merge_info
                stage = "build" if paused.get("tests_head") else "tests"
                spec = oneshot_spec.saved(repo, oneshot={
                    "active_slice": sid, "stage": stage, "working": stage, "stopped": None,
                    "attempts": 0, "last_build_retry": None,
                    **inherited,
                    "fix_merge": {"fix": fix["id"], "main": main, "landed": landed, "paths": paths, "stage": stage}})
                prompt = _fix_merge_prompt(spec, paused, fix, main, paths, stage)
    except (HTTPException, ValueError, OSError, subprocess.SubprocessError) as exc:
        with oneshot._lock, oneshot_slice.at(sid):
            oneshot_spec.saved(repo, oneshot={"active_slice": sid, "working": None, "stopped": {
                "reason": "fix-merge", "state": paused_stage,
                "detail": str(exc.detail) if isinstance(exc, HTTPException) else str(exc)}})
        return
    finally:
        release()
    with oneshot_slice.at(sid):
        send(repo, stage, prompt)


def pin_edit_return(spec):
    """An untouched legacy repair for a local pin delta can resume its parent without a merge."""
    fix = oneshot_slice.current(spec)
    cause = fix.get("implicated_by") or {}
    paths = cause.get("locations")
    if (not fix.get("resume_slice") or fix.get("stage") != "build" or not fix.get("stopped")
            or cause.get("worker") not in ("tests", "build") or cause.get("text") != "" or not paths
            or any(fix.get(k) for k in ("pr", "merge", "revision", "working", "inflight", "reviews", "measures",
                                       "defects_pending", "owner_note", "last_gate_failure", "superseded_by"))
            or fix.get("head") and fix["head"] != fix.get("base")):
        return None
    raw = oneshot_spec.raw(spec["repo"])
    parent = oneshot_slice.find(raw, fix["resume_slice"])
    if (oneshot_slice.current(raw) != fix or parent.get("paused") != fix["id"]
            or turn_stage(parent) != cause["worker"] or not parent.get("slice_base")
            or any(parent.get(k) for k in ("working", "inflight", "stopped", "fix_merge", "merge"))):
        return None
    owners = oneshot_fix.contract_owners(oneshot_spec.lane_view(raw, parent["id"]))
    if not all(owners.get(name) == {fix["slice"]} for name in paths):
        return None
    try:
        root = Path(specs.channels.repo_for(spec["repo"]))
        if (oneshot_fix.checkout(specs.sh, root, fix) != fix["base"]
                or oneshot_fix.checkout(specs.sh, root, parent, allow_dirty=True) != parent["head"]
                or not set(paths) <= set(_real_changed(Path(parent["worktree"]), parent["slice_base"]))):
            return None
    except (ValueError, OSError, subprocess.SubprocessError):
        return None   # Without proof keep the repair and its worktree active.
    sid = parent["id"]
    fixes = [{**row, "superseded_by": sid, "status": "paused"} if row == fix else row
             for row in raw["oneshot"]["fixes"]]
    stop = {"reason": "pin-edit", "state": parent["stage"], "detail": _pin_edit_reason(parent, paths)}
    return {**parent, "stopped": stop}, {"active_slice": sid, "paused": None, "stage": parent["stage"], "fixes": fixes}


def retry_fix(repo, s):
    reason = (s.get("stopped") or {}).get("reason")
    if reason == "fix-merge" or (s.get("paused") and s.get("fix_merge")):
        resume_paused(repo, s["id"], resolve=True)
    elif reason == "fix-cut":
        oneshot_spec.saved(repo, oneshot={"working": "cut", "stopped": None})
        start_fix(repo, s["id"])
    elif reason == "fix-publish":
        reviewed(repo)
    else:
        return False
    return True


def _main_commit(path: Path) -> str:
    done = specs.sh(["git", "rev-parse", "--verify", "refs/heads/main"], path, 30)
    return done.stdout.strip() if not done.returncode else ""


def _merged_commits(spec: dict) -> list[tuple[str, str]]:
    o = spec.get("oneshot") or {}
    return [(str(row.get("id") or ""), str((row.get("merge") or {}).get("commit") or ""))
            for row in oneshot_slice.lanes(o)
            if row.get("status") == "merged" and (row.get("merge") or {}).get("commit")]


def _missing_landed(repo_path: Path, spec: dict, target: str) -> tuple[str, str, subprocess.CompletedProcess | None]:
    for sid, commit in _merged_commits(spec):
        done = specs.sh(["git", "merge-base", "--is-ancestor", commit, target], repo_path, 30)
        if done.returncode:
            return sid, commit, done
    return "", "", None


def _origin_main(repo_path: Path) -> str:
    done = specs.sh(["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"], repo_path, 30)
    return done.stdout.strip() if not done.returncode else ""


def _synced_main(repo_path: Path, spec: dict) -> tuple[str, str]:
    """`refs/heads/main` synced with `origin/main` so no merged slice commit on `origin/main` is missing.
    Returns `(main_oid, error)`."""
    main = _main_commit(repo_path)
    if not main:
        return "", "`main` 의 커밋을 읽지 못했다"
    origin = _origin_main(repo_path)
    sid, commit, done = _missing_landed(repo_path, spec, main)
    if not sid and (not origin or main == origin):
        return main, ""
    notes = _forward(repo_path, "main")
    main = _main_commit(repo_path)
    if not main:
        return "", "`main` 의 커밋을 읽지 못했다"
    origin = _origin_main(repo_path)
    sid, commit, done = _missing_landed(repo_path, spec, main)
    extra = f" ({'; '.join(notes)})" if notes else ""
    if sid and (not origin or not specs.sh(["git", "merge-base", "--is-ancestor", commit, origin], repo_path, 30).returncode):
        cmd = ["git", "merge-base", "--is-ancestor", commit, main]
        return "", (f"로컬 `main` ({main[:12]}) 이 머지된 조각 `{sid}` ({commit[:12]}) 를 포함하지 않는다{extra} — "
                    + oneshot_fix.format_git_error(cmd, repo_path, done))
    if origin and main != origin:
        cmd = ["git", "merge-base", "--is-ancestor", origin, main]
        behind = specs.sh(cmd, repo_path, 30)
        if behind.returncode:
            return "", (f"로컬 `main` ({main[:12]}) 이 `origin/main` ({origin[:12]}) 보다 뒤처져 있다{extra} — "
                        + oneshot_fix.format_git_error(cmd, repo_path, behind))
    return main, ""


def _reconcile_slice_base(repo: str, path: Path, spec: dict) -> dict:
    """If an active slice was cut from a stale `main` missing an already-merged slice's commit, sync local
    `main` and advance `base`/`slice_base` once `HEAD` already descends from that synced `main` (also
    advancing a superseded pre-squash `design_head` to the landed commit on `main`)."""
    s = oneshot_slice.current(spec)
    if not s or s.get("resume_slice") or s.get("paused") or not s.get("slice_base"):
        return spec
    if not _missing_landed(path, spec, s["slice_base"])[0]:
        return spec
    try:
        root = Path(specs.channels.repo_for(repo))
    except Exception:   # noqa: BLE001
        return spec
    main, why = _synced_main(root, oneshot_spec.raw(repo))
    if why or not main or main == s["slice_base"]:
        return spec
    if (specs.sh(["git", "merge-base", "--is-ancestor", s["slice_base"], main], path, 30).returncode
            or specs.sh(["git", "merge-base", "--is-ancestor", main, "HEAD"], path, 30).returncode):
        return spec
    updates = {"base": main, "slice_base": main}
    resolved_dh = _design_head_for_slice(path, spec, spec["oneshot"])
    if resolved_dh and resolved_dh != spec["oneshot"].get("design_head"):
        updates["design_head"] = resolved_dh
    with oneshot._lock, oneshot_slice.at(s["id"]):
        return oneshot_spec.saved(repo, oneshot=updates)


def cut_slice(repo: str, spec: dict, sid: str) -> str:
    """Cut slice `sid`'s branch and linked worktree off current `main`, recording both before Git writes them.
    A branch or worktree that already exists is adopted only while its HEAD is the recorded head (or its base);
    otherwise the slice stops naming both. Empty on success, else the reason to stop the slice with."""

    s = oneshot_slice.find(spec, sid)
    if not s:
        return f"그런 조각이 없다: {sid}"
    if s.get("status") == "active" and s.get("worktree") and Path(s["worktree"]).is_dir():
        return ""   # already cut (or the run's own bootstrap branch)
    try:
        repo_path = Path(specs.channels.repo_for(repo))
    except Exception as exc:   # noqa: BLE001 — a repository that cannot be found stops the slice, nothing forced
        return f"저장소 자리를 찾지 못했다 — {type(exc).__name__}: {exc}"
    branch = oneshot_slice.branch_of(s)
    worktree = worktree_home(repo_path) / branch
    base, why = _synced_main(repo_path, spec)
    if not base:
        return why or "`main` 의 커밋을 읽지 못했다 — 조각을 자를 수 없다"
    # Recorded before `git worktree add`: a crash in between is recoverable by adopting what is there.
    oneshot_spec.saved(repo, oneshot={"slices": [{**x, "branch": branch, "worktree": str(worktree), "base": base,
                                                   "slice_base": base} if x.get("id") == sid else x
                                              for x in spec["oneshot"].get("slices") or []]})
    if why := _materialize(s, repo_path, branch, worktree, base):
        return why
    with pause.suspend(repo, "runtime_lock", lane=sid):
        why = _hydrate_new(repo_path, worktree)
    if why and not s.get("stage"):
        # The branch exists now. Resume retries provisioning in the slice's first tests turn.
        oneshot_spec.slice_store(repo, sid).put(stage="tests")
    return why


def _hydrate_new(repo_path: Path, tree: Path) -> str:
    try:
        release = hold(work._busy, work_lock, str(tree), "작업트리를 다른 턴이 쓰고 있다", kind="turn")
        try:
            oneshot_storage.handoff(specs, repo_path, tree)
            provision.hydrate(tree)
        finally:
            release()
    except (HTTPException, OSError, ValueError, subprocess.SubprocessError) as exc:
        return str(exc)
    return ""


def _materialize(s: dict, repo_path: Path, branch: str, worktree: Path, base: str) -> str:
    """The slice's worktree and branch: created, or adopted only while its HEAD is the recorded one."""

    allowed = {s.get("head"), s.get("base"), base, s.get("slice_base")}
    if worktree.is_dir():
        head = specs.sh(["git", "rev-parse", "HEAD"], worktree, 30).stdout.strip()
        if not head or head not in allowed:
            return f"조각 브랜치와 작업트리가 이미 있는데 HEAD `{head[:12]}` 가 기록한 것과 다르다 — {worktree}"
        return ""
    ref = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo_path, 30)
    if not ref.returncode:
        said = specs.sh(["git", "rev-parse", f"refs/heads/{branch}"], repo_path, 30).stdout.strip()
        if said not in allowed:
            return f"조각 브랜치 `{branch}` 가 이미 있는데 HEAD `{said[:12]}` 가 기록한 것과 다르다"
        done = specs.sh(["git", "worktree", "add", str(worktree), branch], repo_path, 120)
        return "" if not done.returncode else f"조각 작업트리를 만들지 못했다 — {specs.said(done)}"
    try:
        create(repo_path, branch, linked=True, base=base)
    except (ValueError, RuntimeError) as exc:
        return f"조각 작업트리를 만들지 못했다 — {exc}"
    return ""


def _inherited_runner(spec: dict, tree: Path) -> dict | None:
    if not (tree / ".wiki" / "adapter.toml").is_file():
        return None
    return oneshot_slice.merged_runner(spec)


def _inherited_suite(spec: dict, tree: Path, base: str) -> dict:
    runner = _inherited_runner(spec, tree)
    if not runner:
        return {}
    return {"tests_head": base or head(tree), "contract": runner["runner_config"], "cases": [],
            **runner, "review_cases": [], "review_head": None}


def begin_slice(repo: str, sid: str = "") -> bool:
    """Cut slice `sid` (when it is not the run's own bootstrap branch) and start its tests turn, in its lane.
    `False` after stopping the slice with why."""

    raw = specs.load(repo, oneshot.BRANCH) or {}
    sid = sid or (raw.get("oneshot") or {}).get("active_slice") or ""
    if not sid or not oneshot_slice.find(raw, sid):
        return False
    with oneshot_slice.at(sid):
        s = oneshot_slice.find(raw, sid)
        if not s.get("worktree") or not Path(s["worktree"]).is_dir():
            why = cut_slice(repo, raw, sid)
            if why:
                oneshot_spec.store(repo).stop("block", why)
                return False
        lane_spec = oneshot_spec.spec_of(repo)
        tree = Path(lane_spec["worktree"])
        base = oneshot_slice.current(lane_spec).get("slice_base")
        if not planned(lane_spec) and (inherited := _inherited_suite(lane_spec, tree, base)):
            saved = oneshot_spec.saved(repo, oneshot={
                "stage": "build", **inherited, "working": None, "stopped": None})
            send(repo, "build", build_text(saved))
            return True
        oneshot_spec.saved(repo, oneshot={"stage": "tests", "working": None, "stopped": None})
        begin(repo)
    return True


def advance_slice(repo: str) -> str:
    """After a merge: start the first unblocked slice when no slice is active, else leave the run between slices.
    The slice started, or empty."""

    raw = specs.load(repo, oneshot.BRANCH) or {}
    o = raw.get("oneshot") or {}
    nxt = oneshot_slice.unblocked(raw) if o.get("slices") and not o.get("active_slice") else []
    if not nxt:
        return ""
    sid = nxt[0]["id"]
    # The run's own stage is the backend lane's only until the backend merged: after that it is the screen
    # lane's, and the slice lane keeps its own stage on the slice's record.
    fields = {"active_slice": sid, "working": None}
    if not o.get("screen"):
        fields.update(stage="slices", stopped=None)
    oneshot_spec.saved(repo, oneshot=fields)
    begin_slice(repo, sid)
    return sid


def _screen_stop(repo: str, o: dict, detail: str, reason: str = "folder") -> bool:
    oneshot_spec.saved(repo, oneshot={"working": None, "stopped": {
        "reason": reason, "state": o.get("stage") or "split", "detail": detail}})
    return False


def unlock_screen(repo: str, spec: dict, main: str) -> bool:
    """The backend merged: the screen branch is created again at the merged `main` (the run's own
    `oneshot-initial`, its worktree recreated after Slice 1's was removed), the screen lane's state is saved, the
    run's stage moves to `split`, and S5's worker starts. A failed sync leaves S5 resumable on its own tree."""

    o = spec["oneshot"]
    if o.get("screen"):
        return True
    try:
        repo_path = Path(specs.channels.repo_for(repo))
    except Exception as exc:   # noqa: BLE001 — the stop is the slice's to see, nothing forced
        return _screen_stop(repo, o, f"저장소 자리를 찾지 못했다 — {type(exc).__name__}: {exc}")
    branch = oneshot.BRANCH + ("-screen" if o.get("rescue") else "")
    tree = worktree_home(repo_path) / branch
    if tree.is_dir():
        if head(tree) != main or (o.get("rescue") and not screen_checkout(repo_path, tree, branch)):
            return _screen_stop(repo, o, f"화면 브랜치 자리에 다른 작업트리가 있다: {tree}")
    else:
        try:
            work.forget(tree)
            create(repo_path, branch, linked=True, base=main)
        except (ValueError, RuntimeError, OSError) as exc:
            return _screen_stop(repo, o, f"화면 브랜치를 만들지 못했다 — {exc}")
    screen = oneshot_slice.screen_record(spec)
    screen.update(branch=branch, base=main, head=main, synced=main)
    with pause.suspend(repo, "runtime_lock"):
        why = _hydrate_new(repo_path, tree)
    stop = {"reason": "block", "state": "split", "detail": why} if why else None
    oneshot_spec.saved(repo, worktree=str(tree), branch=branch, oneshot={
        "screen": screen, "stage": "split", "active_slice": "", "working": None if stop else "split", "stopped": stop})
    if stop:
        return False
    oneshot_spec.handoff(repo, "split")
    return True


def screen_checkout(root, tree, branch):
    common = ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]
    expected = specs.sh(common, root).stdout.strip()
    return (expected and expected == specs.sh(common, tree).stdout.strip()
            and specs.sh(["git", "branch", "--show-current"], tree).stdout.strip() == branch
            and not specs.dirty(tree))


def _screen_merge(tree: Path, main: str) -> tuple[str, str]:
    """`(why, conflicts)`: why `main` did not merge into the screen branch, and its conflicting paths; a conflict
    is aborted so the tree is left as it was."""

    if not specs.dirty(tree):
        specs.prepare_ff(tree, main)
    done = specs.sh(["git", "merge", "--no-edit", main], tree, 120)
    if not done.returncode:
        return "", ""
    conflicts = [line.strip() for line in specs.sh(
        ["git", "-c", "core.quotepath=off", "diff", "--name-only", "--diff-filter=U"], tree, 30)
        .stdout.splitlines() if line.strip()]
    if conflicts:
        specs.sh(["git", "merge", "--abort"], tree, 120)
        return "", ", ".join(conflicts)
    return specs.said(done), ""


def _screen_worktree(raw: dict) -> Path | None:
    """The screen lane's worktree `raw` records, when it is a directory; `None` otherwise."""

    path = raw.get("worktree")
    return Path(path) if path and Path(path).is_dir() else None


def screen_sync(repo: str) -> bool:
    """At the start of a screen stage's worker: merge the merged `main` into the screen branch when the tree is
    clean, and rebuild the screen lane's state from every merged slice (its pins, cases, tests_head, contract,
    gate and runner) and its new HEAD. `False` after stopping the screen stage — a conflict stops with its paths
    and the merge aborted, nothing force-overwritten. `True` for an unsliced run and when already in step."""

    try:
        raw = oneshot_spec.raw(repo)
    except HTTPException:
        return False
    o = raw.get("oneshot") or {}
    scr = o.get("screen")
    if not scr:
        return True   # an unsliced run: no screen lane of its own
    tree = _screen_worktree(raw)
    if tree is None:
        return _screen_stop(repo, o, f"화면 작업트리가 없다: {raw.get('worktree')}")
    try:
        release = hold(work._busy, work_lock, str(tree), "작업트리를 다른 턴이 쓰고 있다", kind="turn")
    except HTTPException as exc:
        return _screen_stop(repo, o, f"{exc.detail} — 끝난 뒤 [재개] 로 화면 단계를 다시 연다", "block")
    try:
        return _screen_sync_held(repo, tree)
    finally:
        release()


def _screen_sync_held(repo: str, tree: Path) -> bool:
    """Sync `main` into the screen branch and refresh `screen` while holding `work._busy` on `tree`."""

    try:
        raw = oneshot_spec.raw(repo)
    except HTTPException:
        return False
    o = raw.get("oneshot") or {}
    scr = o.get("screen")
    if not scr:
        return True
    branch = specs.sh(["git", "branch", "--show-current"], tree, 30).stdout.strip()
    screen_branch = scr.get("branch") or oneshot.BRANCH
    if branch != screen_branch:
        return _screen_stop(repo, o, f"화면 작업트리가 화면 브랜치 `{screen_branch}` 가 아니다 — `{branch}`")
    try:
        repo_path = Path(specs.channels.repo_for(repo))
    except Exception as exc:   # noqa: BLE001 — the stop names it, nothing forced
        return _screen_stop(repo, o, f"저장소 자리를 찾지 못했다 — {type(exc).__name__}: {exc}")
    main, sync_why = _synced_main(repo_path, raw)
    if not main:
        return _screen_stop(repo, o, sync_why)
    synced = str(scr.get("synced") or "")
    if main != synced and specs.dirty(tree):
        return _screen_stop(repo, o, "화면 작업트리에 커밋하지 않은 변경이 있어 `main` 을 합치지 못했다", "gate")
    if main != synced:
        contained = specs.sh(["git", "merge-base", "--is-ancestor", main, "HEAD"], tree, 30)
        if contained.returncode:
            why, conflicts = _screen_merge(tree, main)
            if conflicts:
                return _screen_stop(repo, o, "`main` 을 화면 브랜치에 합치지 못했다 — 충돌: " + conflicts, "gate")
            if why:
                return _screen_stop(repo, o, f"`main` 을 화면 브랜치에 합치지 못했다 — {why}", "gate")
    head = specs.sh(["git", "rev-parse", "HEAD"], tree, 30).stdout.strip()
    if not head:
        return _screen_stop(repo, o, "화면 작업트리의 HEAD 를 읽지 못했다")
    screen = {**scr, **oneshot_slice.screen_record(raw), "branch": screen_branch,
              "base": main if main != synced else (scr.get("base") or main), "synced": main, "head": head}
    if o.get("stage") == "split":
        try:
            with pause.suspend(repo, "runtime_lock"):
                provision.hydrate(tree)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return _screen_stop(repo, o, str(exc), "block")
    oneshot_spec.saved(repo, oneshot={"screen": screen})
    return True


def _gh_view(path: Path, n: int, fields: str) -> dict:
    """Read pull request `n`'s JSON `fields` via `gh pr view --json`; `ValueError` when GitHub cannot be read."""

    try:
        done = specs.sh(["gh", "pr", "view", str(n), "--json", fields], path, 60)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"PR #{n} 을 읽지 못했다 — GitHub 이 답하지 않았다") from exc
    if done.returncode:
        raise ValueError(f"PR #{n} 을 읽지 못했다 — {specs.said(done)}")
    try:
        return json.loads(done.stdout or "{}")
    except ValueError as exc:
        raise ValueError(f"PR #{n} 의 답을 읽지 못했다 — {exc}") from exc


def merge_begin(repo: str) -> None:
    """The reviewed slice's merge worker, in its lane: a start refused by a shutdown leaves it resumable."""

    try:
        oneshot.start_worker(oneshot_spec.store(repo), "merge", merge_worker, (repo,), {})
    except HTTPException:
        oneshot_spec.store(repo).stop("restart", "서버가 꺼지는 중이라 조각 머지를 시작하지 못했다")


def _is_already_landed(s: dict, tree: Path) -> bool:
    return bool(s and not (s.get("pr") or {}).get("number")
                and tree.is_dir() and zero_diff(tree, s.get("slice_base") or "", s.get("head") or ""))


def merge_allowed(repo: str) -> None:
    """After a slice's review allow: the pull request is made ready (the same ready transition `oneshot_pr.handed`
    makes) and its head read back; then the isolated merge starts when the owner authorized it at R1, else the
    slice waits for the owner to merge on GitHub (`reconcile` records `merge.how = "human"` on the next read)."""

    spec = oneshot_spec.spec_of(repo)
    s = oneshot_slice.current(spec)
    if not s or s.get("review_head"):
        return
    if why := rrsi.release_problem(spec, s):
        oneshot_spec.store(repo).stop("review", why)
        return
    if _is_already_landed(s, Path(s.get("worktree") or spec["worktree"])):
        merge_begin(repo)
        return
    if s.get("revision") and (s.get("pr") or {}).get("head") != s.get("head"):
        try:
            _publish_revision(repo, spec, s)
        except (ValueError, OSError, subprocess.SubprocessError, HTTPException) as exc:
            oneshot_spec.store(repo).stop("merge", "검토한 변경을 게시하지 못했습니다 — " + errorlog.redact(str(exc)))
            return
        spec = oneshot_spec.spec_of(repo)
        s = oneshot_slice.current(spec)
    why = _ready_for_review(spec, s)
    if why:
        oneshot_spec.store(repo).stop("review", why)
        return
    am = spec["oneshot"].get("auto_merge") or {}
    if am and am.get("run") == spec["oneshot"].get("run"):
        merge_begin(repo)


def _publish_revision(repo, spec, row):
    """Publish a revision only after owner evidence and final review agree on the same commit."""
    from . import oneshot_measure

    tree, tip = Path(row["worktree"]), row["head"]
    release = hold(work._busy, work_lock, str(tree), "작업트리를 다른 턴이 쓰고 있습니다.", kind="turn")
    try:
        current = oneshot_spec.spec_of(repo)
        if oneshot_slice.current(current) != row:
            raise ValueError("리뷰한 이후 실행 상태가 달라졌습니다.")
        record = measured(oneshot_slice.reading(spec), tip)
        facts = {"verifying": oneshot_slice.verifying(spec), "measured": bool(record)}
        if why := (oneshot_merge.reviewed(row, tip) or oneshot_merge.gated(row, tip, facts)
                   or _tree_moved(spec, tree, tip) or pinned(tree, spec["oneshot"])):
            raise ValueError(why)
        oneshot_measure._ensure_published(repo, current)
        if record and (record.get("owner") or {}).get("approve"):
            fresh = oneshot_spec.spec_of(repo)
            why = oneshot_measure.commented(fresh, record)
            oneshot_measure.noted_comment(repo, errorlog.redact(why))
    finally:
        release()


def _ready_for_review(spec: dict, s: dict) -> str:
    """Make the slice's draft pull request ready and read its head back; empty when it stands, else why not."""

    if oneshot_merge.needs_full_gate(s, s.get("head") or ""):
        return "이 HEAD 의 게이트 통과 기록이 없다"
    pr, tree = s.get("pr") or {}, Path(s.get("worktree") or spec["worktree"])
    if why := exclusions.refusal(tree, spec):
        return why
    if not pr.get("number") or not tree.is_dir():
        return ""
    try:
        if s.get("resume_slice") and (why := fix_identity(s, tree)):
            return why
        if not _gh_view(tree, pr["number"], "isDraft").get("isDraft"):
            return ""
        done = specs.sh(["gh", "pr", "ready", str(pr["number"])], tree, 60)
        if done.returncode:
            return f"PR #{pr['number']} 의 초안을 풀지 못했다 — {specs.said(done)}"
        now = _gh_view(tree, pr["number"], "headRefOid")
        if now.get("headRefOid") != s.get("head"):
            return f"초안을 푼 뒤 PR HEAD 가 리뷰한 HEAD 와 다르다 — {str(now.get('headRefOid'))[:12]}"
    except ValueError as exc:
        return str(exc)
    return ""


def fix_identity(s, tree):
    pr = s["pr"]
    seen = _gh_view(tree, pr["number"], "headRefName,headRefOid,baseRefName,isCrossRepository")
    if (pr.get("branch") != s["branch"] or seen.get("headRefName") != s["branch"]
            or seen.get("headRefOid") != s["head"] or seen.get("baseRefName") != "main"
            or seen.get("isCrossRepository") is not False):
        return f"수정 PR #{pr['number']} 의 브랜치 또는 커밋이 다릅니다 — {s['branch']} {s['head']}"
    return ""


def _tree_moved(spec: dict, tree: Path, head: str) -> str:
    """Why the worktree is not the reviewed head with a clean tree, or empty."""

    now = specs.sh(["git", "rev-parse", "HEAD"], tree).stdout.strip()
    if now != head:
        return f"HEAD `{now[:12]}` 가 빌드를 통과한 `{head[:12]}` 가 아니다"
    return "작업트리에 커밋하지 않은 변경이 있다" if specs.dirty(tree) else ""


def _gate(repo: str, spec: dict, s: dict, tree: Path) -> str:
    """The facts the isolated gate reads right before acting, then `oneshot_merge.ready`'s verdict."""

    if why := exclusions.refusal(tree, spec):
        return why
    n, head = (s.get("pr") or {}).get("number"), s.get("head") or ""
    already_landed = _is_already_landed(s, tree)
    if s.get("revision") or oneshot_pins.retirement(spec["oneshot"]) or (
            not s.get("resume_slice") and oneshot_pins.MANIFEST in (s.get("contract") or [])):
        if why := pinned(tree, spec["oneshot"]):
            return why
    elif s.get("resume_slice"):
        try:
            check_scope(tree, spec, _fix_changes(tree, spec, s))
        except ValueError as exc:
            return str(exc)
    gh, draft = {}, False
    try:
        if not already_landed:
            gh = _gh_view(tree, n, "headRefOid,baseRefName")
            draft = bool(_gh_view(tree, n, "isDraft").get("isDraft"))
    except ValueError as exc:
        gh, draft = {"error": str(exc)}, False
    facts = {"moved": _tree_moved(spec, tree, head), "gh": gh, "draft": draft, "already_landed": already_landed,
             "verifying": oneshot_slice.verifying(spec) and not zero_diff_fix_skips_measure(spec, tree, head),
             "measured": bool(measured(oneshot_slice.reading(spec), head)),
             "base_now": specs.current_merge_base(tree, "main", head) if head else ""}
    return rrsi.release_problem(spec, s) or oneshot_merge.ready(spec, s, facts)


def _merge_pr(repo: str, spec: dict, s: dict, tree: Path) -> dict | str:
    """The ready transition while still a draft, the gate, the squash merge bound to the reviewed head and the
    state read back. Return the merged state or the stop reason."""

    pr, head = s.get("pr") or {}, s.get("head") or ""
    prepared = _ready_for_review(spec, {**s, "head": head})
    if prepared:
        return prepared
    why = _gate(repo, spec, s, tree)
    if why:
        return why
    oneshot_spec.saved(repo, oneshot={"stage": "merging"})   # a crash from here is settled against GitHub
    done = specs.sh(["gh", "pr", "merge", str(pr["number"]), "--squash", "--match-head-commit", head], tree, 120)
    try:
        back = _gh_view(tree, pr["number"], "state,mergeCommit")
    except ValueError as exc:
        back = {"error": str(exc)}
    if back.get("state") != "MERGED":
        oneshot_spec.saved(repo, oneshot={"stage": "review"})
        if done.returncode:
            return f"GitHub 이 머지를 거부했다 — {specs.said(done)}"
        return f"머지한 PR #{pr['number']} 이 아직 MERGED 가 아니다 — {back.get('state') or back.get('error')}"
    return back


def _merge_live(repo: str, sid: str) -> bool:
    """Whether a merge worker thread for slice `sid` is running right now."""

    thread = oneshot._workers.get(f"spec:{repo}:{sid}")
    return bool(thread and thread.is_alive() and thread is not threading.current_thread())


def _complete_already_landed(repo: str, spec: dict, s: dict, tree: Path, store) -> str | None:
    main = _main_commit(Path(specs.channels.repo_for(repo)))
    if not main or main != s.get("head") or main != s.get("slice_base"):
        store.stop("merge", f"본선 `main` ({main[:12]}) 이 무변경 조각 기준 ({str(s.get('slice_base'))[:12]}) 과 다르다")
        return None
    if why := _gate(repo, spec, s, tree):
        store.stop("merge", why)
        return None
    return main


def merge_worker(repo: str) -> None:
    """The gate read again under the lock, the ready transition, the squash merge bound to the reviewed head, the
    state read back, the record and the cleanup — or the stop, changing nothing."""

    store = oneshot_spec.store(repo)
    s = oneshot_slice.current(oneshot_spec.spec_of(repo))
    if not s:
        store.stop("block", "머지할 활성 조각이 없다")
        return
    tree = Path(s.get("worktree") or oneshot_spec.spec_of(repo)["worktree"])
    landed_how, landed_commit = "auto", ""
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        s = oneshot_slice.current(spec)
        if not s or s.get("merge") or s.get("paused") or s.get("status") == "merged":
            return
        pr = s.get("pr") or {}
        if _is_already_landed(s, tree):
            landed_commit = _complete_already_landed(repo, spec, s, tree, store) or ""
            if not landed_commit:
                return
            landed_how = "no_change" if s.get("resume_slice") else "already_landed"
        else:
            if not pr.get("number"):
                store.stop("merge", "조각의 PR 기록이 없다")
                return
            try:
                said = _gh_view(tree, pr["number"], "state,mergeCommit,baseRefName")
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                store.stop("merge", str(exc))
                return
            if said.get("state") != "MERGED":
                try:
                    said = _merge_pr(repo, spec, s, tree)
                except (OSError, subprocess.SubprocessError) as exc:
                    said = f"GitHub 호출이 끝나지 않았다 — {type(exc).__name__}: {exc}"
                if isinstance(said, str):
                    store.stop("merge", said)
                    return
            landed_commit = landing_commit(s, said)
    # _claim_landing takes the lock itself. The next worktrees can need a package sync.
    _landed(repo, s, landed_commit, landed_how, pr)


def _landed_design_head(repo: str, raw: dict, fresh: dict, commit: str) -> str:
    """If the run's `design_head` was a pre-squash commit on `fresh`, advance it to the squash commit on `main`."""
    dh = (raw.get("oneshot") or {}).get("design_head") or ""
    pre = fresh.get("head") or ""
    if not (dh and pre and commit) or dh == commit:
        return ""
    try:
        repo_path = Path(specs.channels.repo_for(repo))
    except Exception:   # noqa: BLE001
        return ""
    if specs.sh(["git", "merge-base", "--is-ancestor", dh, commit], repo_path, 30).returncode == 0:
        return ""
    if specs.sh(["git", "merge-base", "--is-ancestor", dh, pre], repo_path, 30).returncode == 0:
        return commit
    return ""


def _repo_synced_main(repo: str, raw: dict) -> tuple[str, str]:
    try:
        return _synced_main(Path(specs.channels.repo_for(repo)), raw)
    except Exception as exc:   # noqa: BLE001 — the unlock's own stop names it
        return "", f"저장소 자리를 찾지 못했다 — {type(exc).__name__}: {exc}"


def _fix_landing_problem(repo: str, s: dict, commit: str, how: str | None) -> str:
    tree = Path(s["worktree"])
    try:
        if how == "no_change":
            if (_is_already_landed(s, tree) and commit and
                    commit == s.get("head") == s.get("slice_base") == _main_commit(Path(specs.channels.repo_for(repo)))):
                return ""
            return "무변경 수정 조각의 HEAD 또는 본선 기준이 달라졌습니다"
        if not (s.get("pr") or {}).get("number"):
            return "수정 PR 기록이 없습니다"
        return fix_identity(s, tree) or ("" if commit else "수정 PR 병합 커밋이 없습니다")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return str(exc)


def _claim_landing(repo: str, s: dict, commit: str, how: str | None, pr: dict) -> dict | None:
    """Atomically record a slice's merge under `oneshot._lock`; returns the fresh slice, or `None` if already landed."""

    with oneshot._lock:
        sid = s["id"]
        raw = oneshot_spec.raw(repo)
        fresh = oneshot_slice.find(raw, sid)
        if not fresh or fresh.get("merge") or fresh.get("paused") or fresh.get("status") == "merged":
            return None   # already landed by another worker or poll
        # A human merge of a legacy rescue can predate gate evidence. Never promote a fast pass.
        gate = fresh.get("gate")
        if isinstance(gate, dict) and gate.get("tier") == "fast":
            oneshot_spec.store(repo).stop("merge", "이 HEAD 의 게이트 통과 기록이 없다")
            return None
        if fresh.get("resume_slice"):
            if oneshot_slice.current(raw).get("id") != sid:
                return None
            if why := _fix_landing_problem(repo, fresh, commit, how):
                oneshot_spec.store(repo).stop("merge", why)
                return None
        merging = (fresh.get("status") == "merging" or fresh.get("stage") == "merging"
                   or fresh.get("working") == "merge")
        resolved_how = how or ("auto" if merging else "human")
        active = raw["oneshot"].get("active_slice") or ""
        pr_info = fresh.get("pr") or pr or {}
        oneshot_spec.saved(repo, oneshot={
            **({"active_slice": ""} if active == sid and not fresh.get("resume_slice") else {}),
            "merge": {"commit": commit, "base": "main", "at": time.time(), "how": resolved_how}, "stage": "merged",
            "working": None, "stopped": None,
            **({"pr": {**pr_info, "merged": True}} if pr_info.get("number") else {})})
        return fresh


def landing_commit(s, state):
    # A fix's pre-squash head is never proof that the repair reached main.
    return oneshot_merge.merge_commit(state) or ("" if s.get("resume_slice") else s.get("head") or "")


def _landed(repo: str, s: dict, commit: str, how: str | None, pr: dict) -> bool:
    """Record the merge on the slice, fast-forward local `main`, remove the worktree and branches, then — outside
    the slice lane, start the next backend slice or open the screen after the last merge."""

    fresh = _claim_landing(repo, s, commit, how, pr)
    if fresh is None:
        return False
    sid = fresh["id"]
    if fresh.get("resume_slice"):
        finish_fix(repo, fresh, commit)
        return True
    notes = _cleanup(repo, fresh, commit)
    raw_after = oneshot_spec.raw(repo)
    dh_update = _landed_design_head(repo, raw_after, fresh, commit)
    if notes or dh_update:
        with oneshot_slice.at(""):
            changes = {}
            if notes:
                changes["slices"] = [{**x, "cleanup": notes} if x.get("id") == sid else x
                                     for x in raw_after["oneshot"].get("slices") or []]
            if dh_update:
                changes["design_head"] = dh_update
            oneshot_spec.saved(repo, oneshot=changes)
    with oneshot_slice.at(""):
        raw = oneshot_spec.raw(repo)
        o = raw["oneshot"]
        if not oneshot_slice.backend_merged(raw):
            advance_slice(repo)
        elif not o.get("screen"):
            main, why = _repo_synced_main(repo, raw)
            if main:
                unlock_screen(repo, raw, main)
            else:
                _screen_stop(repo, o, why or "머지한 `main` 커밋을 읽지 못해 화면 브랜치를 열지 못했다")
    return True


def finish_fix(repo, fix, commit):
    with oneshot._lock:
        s = oneshot_slice.current(oneshot_spec.raw(repo))
        if s.get("id") != fix["id"]:
            return
    notes = _cleanup(repo, fix, commit)
    if notes or fix.get("revision"):
        with oneshot._lock, oneshot_slice.at(""):
            raw = oneshot_spec.raw(repo)
            changes = {}
            if notes:
                changes["fixes"] = [{**f, "cleanup": notes} if f["id"] == fix["id"] else f
                                    for f in raw["oneshot"]["fixes"]]
            if fix.get("revision") and (dh := _landed_design_head(repo, raw, fix, commit)):
                changes["design_head"] = dh
            if changes:
                oneshot_spec.saved(repo, oneshot=changes)
    resume_paused(repo, fix["resume_slice"])


def _cleanup(repo: str, s: dict, commit: str, *, sync_base=True) -> list[str]:
    """Fast-forward local `main` to `origin/main`, then remove the slice's worktree and its local branch, and its
    remote branch only while its tree is the merged commit's — the Review Loop's own cleanup rule. Idempotent and
    re-runnable: every step checks before doing, and a failure is a note, never a force."""

    try:
        repo_path = Path(specs.channels.repo_for(repo))
    except Exception as exc:   # noqa: BLE001 — the cleanup note names it; nothing forced
        return [f"저장소 자리를 찾지 못했다 — {type(exc).__name__}: {exc}"]
    notes: list[str] = []
    for step in (lambda: _forward(repo_path, "main") if sync_base else [], lambda: _drop_worktree(repo_path, s, repo),
                 lambda: _drop_branch(repo_path, s, commit, remote=sync_base)):
        try:
            notes += step()
        except (OSError, subprocess.SubprocessError) as exc:
            notes.append(f"정리 단계가 실패했다 — {type(exc).__name__}: {exc}")
    return notes


def _dirty_summary(repo_path: Path) -> str:
    rows = [line for line in specs.status(repo_path).stdout.splitlines() if line.strip()]
    if not rows:
        return ""
    names = [line[3:].strip('"') if len(line) > 3 else line.strip() for line in rows]
    extra = f" 외 {len(names) - 5}건" if len(names) > 5 else ""
    return ", ".join(names[:5]) + extra


def _forward(repo_path: Path, base: str) -> list[str]:
    """Local `main` to `origin/main`: fetch, then fast-forward the checked-out base or move its ref."""

    fetch = specs.sh(["git", "fetch", "origin", base], repo_path, 120)
    if fetch.returncode:
        return [f"`origin/{base}` 를 받지 못했다 — {specs.said(fetch)}"]
    target = specs.sh(["git", "rev-parse", f"refs/remotes/origin/{base}"], repo_path, 30).stdout.strip()
    head = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{base}"], repo_path, 30)
    if not target:
        return [f"`origin/{base}` 를 읽지 못했다"]
    if head.returncode == 0 and head.stdout.strip() == target:
        return []
    if specs.sh(["git", "branch", "--show-current"], repo_path, 30).stdout.strip() == base:
        if shown := _dirty_summary(repo_path):
            return [f"로컬 `{base}` 체크아웃에 커밋하지 않은 변경이 있다 ({shown}) — 동기화를 미룬다"]
        specs.prepare_ff(repo_path, target)
        done = specs.sh(["git", "merge", "--ff-only", f"origin/{base}"], repo_path, 120)
        return [] if not done.returncode else [f"로컬 `{base}` 를 앞으로 옮기지 못했다 — {specs.said(done)}"]
    if head.returncode == 0 and specs.sh(["git", "merge-base", "--is-ancestor", head.stdout.strip(), target],
                                         repo_path, 30).returncode:
        return [f"로컬 `{base}` 가 `origin/{base}` 와 갈라졌다 — 동기화를 미룬다"]
    done = specs.sh(["git", "update-ref", f"refs/heads/{base}", target], repo_path, 60)
    return [] if not done.returncode else [f"로컬 `{base}` 를 앞으로 옮기지 못했다 — {specs.said(done)}"]


def _drop_worktree(repo_path: Path, s: dict, repo: str = "") -> list[str]:
    worktree, notes = s.get("worktree") or "", []
    if worktree:
        try:
            release = hold(work._busy, work_lock, worktree, "작업트리를 다른 턴이 쓰고 있다", kind="turn")
        except HTTPException as exc:
            return [f"조각 작업트리를 지우지 못했다 — {exc.detail}"]
        try:
            try:
                work.drop_sessions(Path(worktree))
            except (OSError, RuntimeError) as exc:
                return [f"조각 작업트리 세션을 정리하지 못해 작업트리를 남긴다 — {exc}"]
            if Path(worktree).exists() and (note := oneshot_storage.remove_checkout(specs, repo_path, Path(worktree), s)):
                notes.append(note)
        finally:
            release()
    specs.sh(["git", "worktree", "prune"], repo_path, 60)
    if repo and not notes and (not worktree or not Path(worktree).exists()):
        notes += oneshot_storage.reclaim(oneshot.folder, repo, s, oneshot_dev_session.sessions, oneshot_storage.RUNNING)
    return notes


def _drop_branch(repo_path: Path, s: dict, commit: str, *, remote: bool = True) -> list[str]:
    branch = s.get("branch") or ""
    if not branch:
        return []
    if s.get("worktree") and Path(s["worktree"]).exists():
        return [f"조각 작업트리가 남아 브랜치 `{branch}` 를 유지합니다"]
    head = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo_path, 30)
    notes = []
    if not head.returncode:
        if head.stdout.strip() != s.get("head"):
            return [f"조각 브랜치 `{branch}` 에 새 커밋 — 남긴다"]
        done = specs.sh(["git", "update-ref", "-d", f"refs/heads/{branch}", head.stdout.strip()], repo_path, 60)
        if done.returncode:
            notes.append(f"조각 브랜치 `{branch}` 를 지우지 못했다 — {specs.said(done)}")
    if not remote:
        return notes
    if not (s.get("pr") or {}).get("number"):
        if not s.get("resume_slice"):
            return notes
        found = specs.sh(["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"], repo_path, 60)
        if found.returncode:
            return notes + [f"원격 브랜치 `{branch}` 를 확인하지 못했다 — {specs.said(found)}"]
        if not found.stdout.strip():
            return notes
    return notes + _remote_deleted(repo_path, branch, s.get("head") or "", commit)


def _remote_deleted(repo_path: Path, branch: str, head: str, commit: str) -> list[str]:
    """Delete the remote branch only while its tree is the merged commit's (the Review Loop's cleanup rule)."""

    if not head or not commit:
        return []
    one = specs.sh(["git", "rev-parse", f"{head}^{{tree}}"], repo_path, 30)
    two = specs.sh(["git", "rev-parse", f"{commit}^{{tree}}"], repo_path, 30)
    if one.returncode or two.returncode or one.stdout.strip() != two.stdout.strip():
        return [f"원격 브랜치 `{branch}` 는 머지 커밋과 나무가 달라 남긴다"]
    done = specs.delete_remote_branch(repo_path, branch, head)
    if done.returncode and "remote ref does not exist" not in (done.stderr or ""):
        return [f"원격 브랜치 `{branch}` 를 지우지 못했다 — {specs.said(done)}"]
    return []


def _waiting(raw: dict, repo: str = "") -> list[dict]:
    o = raw.get("oneshot") or {}
    return [s for s in oneshot_slice.lanes(o) if not s.get("paused")
            and (s.get("pr") or {}).get("number") and not s.get("merge")
            and (s.get("review") or {}).get("verdict") == "approve"
            and (not s.get("working") or s.get("working") == "merge")
            and not (repo and _merge_live(repo, s["id"]))]


def _fresh_settleable(repo: str, sid: str) -> dict | None:
    """Re-read slice `sid` while holding `oneshot._lock`; `None` if merged, live, or busy with another worker."""

    fresh = oneshot_slice.find(oneshot_spec.raw(repo), sid)
    if (not fresh or fresh.get("merge") or fresh.get("status") == "merged"
            or _merge_live(repo, sid) or fresh.get("working") not in (None, "", "merge")):
        return None
    return fresh


def _settle_slice(repo: str, raw: dict, s: dict) -> None:
    sid = s["id"]
    if _merge_live(repo, sid):
        return
    tree = Path(s.get("worktree") or raw["worktree"])
    if not tree.is_dir():
        return
    try:
        said = _gh_view(tree, s["pr"]["number"], "state,mergeCommit")
    except (ValueError, OSError, subprocess.SubprocessError):
        return
    if said.get("state") == "MERGED":
        with oneshot_slice.at(sid):
            with oneshot._lock:
                if not (fresh := _fresh_settleable(repo, sid)):
                    return
                commit = landing_commit(fresh, said)
            _landed(repo, fresh, commit, None, fresh.get("pr") or s["pr"])
        return
    with oneshot._lock:
        if not (fresh := _fresh_settleable(repo, sid)):
            return
        if fresh.get("status") == "merging" or fresh.get("stage") == "merging" or fresh.get("working") == "merge":
            # A crash or a lost reply between the GitHub write and the record: back to the gate, never merged twice.
            with oneshot_slice.at(sid):
                stopped = fresh.get("stopped") or {"reason": "restart", "state": "review",
                                                   "detail": "머지 도중 서버가 다시 켜졌다 — [재개] 로 게이트를 다시 읽는다"}
                oneshot_spec.saved(repo, oneshot={"stage": "review", "working": None, "stopped": stopped})


def reconcile(repo: str) -> None:
    """On the next server read: a slice the owner merged on GitHub (`merge.how = "human"`) is recorded, cleaned
    up and the next lane started; a slice left `merging` by a crash is settled the same way, and one whose pull
    request is still open is put back to `review`."""

    try:
        raw = oneshot_spec.raw(repo)
    except HTTPException:
        return
    rows = oneshot_slice.lanes(raw.get("oneshot") or {})
    for s in oneshot_storage.pending(specs, repo, rows, oneshot.folder, oneshot_dev_session.sessions):
        if not _merge_live(repo, s["id"]):
            _retry_cleanup(repo, s)
    for s in _waiting(raw, repo):
        _settle_slice(repo, raw, s)


def _retry_cleanup(repo, row):
    key = "fixes" if row.get("resume_slice") else "slices"
    notes = _cleanup(repo, row, (row.get("merge") or {}).get("commit", ""), sync_base=False)
    if notes == (row.get("cleanup") or []):
        return
    with oneshot._lock, oneshot_slice.at(""):
        rows = oneshot_spec.raw(repo)["oneshot"].get(key) or []
        if row in rows:
            oneshot_spec.saved(repo, oneshot={key: [{**s, "cleanup": notes} if s == row else s for s in rows]})


def recover_fix(repo, s):
    """Only the active fix can hand a paused slice back to the build."""
    if s.get("merge"):
        finish_fix(repo, s, s["merge"]["commit"])
        return True
    if s.get("working") == "cut":
        return start_fix(repo, s["id"])
    if s.get("working") == "publish":
        with oneshot_slice.at(s["id"]):
            oneshot_spec.store(repo).stop("fix-publish", "수정 PR 발행 중 중단됐습니다. 재개하면 기존 PR을 확인합니다.")
        return True
    return False


def _recover_merging_without_pr(repo: str, s: dict) -> bool:
    if (s.get("status") != "merging" and s.get("working") != "merge") or (s.get("pr") or {}).get("number"):
        return False
    with oneshot_slice.at(s["id"]):
        stopped = s.get("stopped") or {"reason": "merge", "state": "review",
                                       "detail": "머지 도중 서버가 다시 켜졌다 — [재개] 로 게이트를 다시 읽는다"}
        oneshot_spec.saved(repo, oneshot={"stage": "review", "working": None, "stopped": stopped})
    return True


def _recover_approved(repo: str, s: dict) -> None:
    if (s.get("stage") != "review" or s.get("merge") or s.get("paused") or s.get("stopped")
            or (s.get("review") or {}).get("verdict") != "approve" or not s.get("worktree")):
        return
    if _is_already_landed(s, Path(s["worktree"])):
        merge_allowed(repo)


def recover_slices(repo: str, o: dict) -> None:
    """At server start: a slice whose worker was running is stopped with `restart` (its cut turn charged once);
    a slice left `merging` is settled against GitHub, and an owner's merge recorded. The other lane is left alone."""

    for s in oneshot_slice.lanes(o):
        if s.get("resume_slice") and s["id"] == o.get("active_slice") and recover_fix(repo, s):
            continue
        if not isinstance(s, dict) or _recover_merging_without_pr(repo, s):
            continue
        if s.get("status") == "merging" or s.get("working") == "merge":
            continue   # settled against GitHub below (`reconcile`), never stopped as a cut turn
        with oneshot_slice.at(s["id"]):
            pending = (s["id"] == o.get("active_slice") and s.get("status") == "active"
                       and (o.get("screen") or not o.get("stopped")) and oneshot_spec.pending_build_turn(s))
            if s.get("working") or pending:
                oneshot.restarted(oneshot_spec.store(repo))
            elif s.get("inflight"):
                oneshot_spec.saved(repo, oneshot=oneshot.settled(oneshot_spec.store(repo).get()))
            elif s["id"] == o.get("active_slice"):
                _recover_approved(repo, s)
    reconcile(repo)


def screen_pinned(path: Path, spec: dict) -> str:
    """The screen lane's pins: one comparison per merged slice at its squash commit on `main`
    (`oneshot_pins.screen_differences`), never its pre-squash `tests_head`; empty without pins."""

    return oneshot_pins.screen_pinned(path, spec)


oneshot_spec.WATCHERS.append(reconcile)   # the next server read records an owner's merge and settles a crash


def review_module():
    from . import oneshot_review   # it imports this module

    return oneshot_review


def _send_budget_redesign(repo: str, prompt: str) -> None:
    send(repo, "build", prompt + "\n\n" + build_text(oneshot_spec.spec_of(repo)))


oneshot_spec.ENTRIES["budget_redesign"] = _send_budget_redesign


def reviewed(repo: str) -> None:
    if oneshot_spec.spec_of(repo)["oneshot"].get("review_head"):
        return review_module().begin(repo)
    from . import oneshot_publish   # PR #1, the real measurement, then the review; it imports this module
    oneshot_publish.begin(repo)


# A stage's turn: `(check, stop after the last refusal, its text, what follows a pass)`; later stages add theirs.
# After the tests, the build of the stage they hand on to (`oneshot_tell.retell` may send them before the frontend's).
def _after_tests(repo: str) -> None:
    s = oneshot_spec.spec_of(repo)
    if s["oneshot"]["stage"] == "review":
        reviewed(repo)
    else:
        send(repo, s["oneshot"]["stage"], owner().next_build(s))


STAGES = {"tests": (tested, "tests", tests_text, _after_tests),
          "build": (built, "gate", lambda spec: review_module().build_turn(spec), reviewed)}
work.ADMITS.append(admitted)
work.WAITS.append(ending)


# -- Server evidence before a contract change ----------------------------------------------------------------


def allocation(design, rows):
    """Replay the plan without legacy pins, which would otherwise conceal a misplaced test."""

    run = {"design": design, "slices": [{**s, "cases": []} for s in rows]}
    return {row["id"]: [t["id"] for t in planned({"oneshot": {**run, "active_slice": row["id"]}})] for row in rows}


def _assigned_slices(plan: dict, test_id: str) -> list[str]:
    return [sid for sid, ids in plan.items() if test_id in ids]


def _unchanged_test_allocations(spec: dict, design: dict, rows: list[dict], plan: dict) -> set[str]:
    o = spec["oneshot"]
    saved_design = o.get("design")
    if not (o.get("slices") and isinstance(saved_design, dict) and saved_design.get("modules")):
        return set()
    old_modules = {m["id"] for m in saved_design["modules"]}
    new_modules = {m["id"] for m in design["modules"]}
    old_req = {t["id"]: old_modules.intersection(t.get("depends_on") or []) for t in saved_design.get("tests") or []}
    old_plan = allocation(saved_design, rows)
    return {
        t["id"]
        for t in design.get("tests") or []
        if t["id"] in old_req
        and old_req[t["id"]] == new_modules.intersection(t.get("depends_on") or [])
        and _assigned_slices(plan, t["id"]) == _assigned_slices(old_plan, t["id"])
    }


def revised_slices(spec, design):
    """Reassign a revised, unstarted test only when its new dependencies require a later slice."""
    from . import oneshot_rescue

    o = spec["oneshot"]
    slices = o.get("slices") or []
    if not o.get("revision") or not slices or not design.get("modules"):
        return slices
    rows = {s["id"]: dict(s) for s in slices}
    ready = oneshot_slice.available_modules(slices)
    modules = {m["id"] for m in design["modules"]}
    old = {t["id"]: t for t in o["design"]["tests"]}
    order = list(rows)

    def unstarted(row):
        return row.get("status") == "queued" and "tests" in row and not any(
            row.get(key) for key in ("head", "tests_head", "cases", "worktree", "branch"))

    for test in design.get("tests", []):
        tid = test["id"]
        required = modules.intersection(test["depends_on"])
        if tid not in old or not required or required == modules.intersection(old[tid]["depends_on"]):
            continue
        owners = [s for s in rows.values() if tid in s.get("tests", [])]
        if len(owners) != 1 or not unstarted(owners[0]) or required <= ready[owners[0]["id"]]:
            continue
        source = owners[0]
        target = rows.get(oneshot_rescue.destination(rows, required))
        if (not target or not unstarted(target) or not required <= ready[target["id"]]
                or order.index(target["id"]) <= order.index(source["id"])):
            continue
        # Rescue retained the file paths, but only the first slice has pinned cases. Resolve
        # the original names from the immutable checkpoint. Never split an ambiguous/shared file.
        if paths := source.get("contract"):
            rev = (o.get("rescue") or {}).get("from_tests_head")
            if not rev or not spec.get("worktree"):
                continue
            tree = Path(spec["worktree"])
            blobs = oneshot_rescue.inventory(tree, rev)
            index = oneshot_rescue.test_sources(tree, {p: blobs[p] for p in paths if p in blobs})
            files = index.get(old[tid]["test_name"].lower(), [])
            if len(files) != 1 or any(files[0] in loc for name, loc in index.items()
                                      if name != old[tid]["test_name"].lower()):
                continue
            source["contract"] = [p for p in paths if p not in files]
            target["contract"] = [*target.get("contract", []), *files]
        source["tests"] = [v for v in source["tests"] if v != tid]
        target["tests"] = [*target["tests"], tid]
        target["requirements"] = sorted(set(target.get("requirements", []))
                                        | {r for r in test["depends_on"] if r.startswith("R")})
    return list(rows.values())


def check_design(spec, design):
    """Every planned test of a slice waits for the modules it needs to be ready: `oneshot_spec.DESIGN_CHECKS`."""

    if spec["oneshot"].get("version", 1) >= 4:
        if missing := [t["id"] for t in design.get("tests", []) if "execution" not in t]:
            raise ValueError(f"계획 검사마다 execution을 review 또는 full로 지정한다 — {', '.join(missing)}")
    rows = revised_slices(spec, design) or design.get("slices")
    if not rows or not design.get("modules"):
        return
    plan = allocation(design, rows)
    ready = oneshot_slice.available_modules(rows)
    modules = {m["id"] for m in design["modules"]}
    unchanged = _unchanged_test_allocations(spec, design, rows, plan)
    for test in design.get("tests", []):
        if test["id"] in unchanged:
            continue
        required = modules.intersection(test.get("depends_on") or [])
        assigned = _assigned_slices(plan, test["id"])
        if required and (len(assigned) != 1 or not required <= ready[assigned[0]]):
            raise ValueError(f"{test['id']} 검사는 {sorted(required)} 모듈이 모두 준비된 뒤 한 번 배정해야 합니다.")


oneshot_spec.DESIGN_CHECKS.append(check_design)   # the design sheet's own check runs it for every design


def probe(path: Path, run, spec: dict) -> dict:
    """Only the previously pinned runner can execute. Never run a command supplied in a proposal."""

    o = spec.get("oneshot") or {}
    if o.get("stage") != "build" or not o.get("tests_head") or not o.get("runner") or not o.get("cases"):
        return {}
    if run.halt.is_set():
        raise ValueError("명세 변경 전 검사를 중지했습니다.")
    if why := pinned(path, o):
        raise ValueError(why)
    unavailable = set()
    dirty = bool(specs.dirty(path))
    producer = _gate_producer(spec)
    cached_found = None
    if not dirty:
        head_tree = specs.sh(["git", "rev-parse", "HEAD^{tree}"], path)
        if not head_tree.returncode and head_tree.stdout.strip():
            key = _probe_cache_key(path, o, o["runner"], head_tree.stdout.strip(), producer)
            candidate, cached_found = _RECENT_FULL_JUNIT.pop(key, ("", None))
            if candidate and candidate != head(path):
                cached_found = None
    if cached_found is not None:
        found = cached_found
    elif producer:
        specs.note(run, "재사용할 전체 검사 결과가 없습니다. 비공개 입력이 필요한 검사는 일반 전체 게이트에서만 실행합니다.")
        return {}
    else:
        with pause.suspend(spec.get("repo", ""), "runtime_lock"):
            provision.requested(path, o)
        found = junit(path, run, spec, o["runner"], unavailable=unavailable)
    due = deferred(o)
    after_measure = {}
    failed, missing, passed = [], [], []
    for test in planned(spec):
        pins = [case for case in o["cases"] if named(test["test_name"], case[1])]
        for pin in pins:
            if tuple(pin) in due:
                after_measure[test["id"]] = due[tuple(pin)]
        if not pins or green(pins, found, due):
            failed.append(test["id"])
            if any(case[1] in unavailable for case in pins):
                missing.append(test["id"])
        elif test["id"] not in after_measure:
            passed.append(test["id"])
    try:
        plan = measure_plan.planned(path, spec, "HEAD")
        validation = {"plan_valid": True, "dev_ui_mode": plan.get("dev_ui", {}).get("mode")}
    except ValueError:
        validation = {"plan_valid": False}
    return {"head": head(path), "pin": o["tests_head"], "slice": o.get("active_slice"),
            "cases": len(o["cases"]), "passed": passed, "failed": failed, "unavailable": missing,
            **validation, **call_contract(spec, path), "serve_check": "not_run", "dev_ui_modes": measure_plan.DEV_UI_MODES,
            "dirty": dirty, "after_measure": after_measure,
            "allocation": allocation(o["design"], o.get("slices") or []),
            "future_modules": oneshot_preflight.future_modules(o)}
