"""Wrap Claude's live process and Codex's explicit resume as one conversation.

The two hosts keep a conversation in different ways and the screen must not
have to know which. What reaches the screen is read by a person, so those
strings stay Korean.

A session reads by default. `write=True` opens one in a repository checkout;
implementation sessions use full access, while explicitly non-bypass callers
can still route writes through `approval` and `answer`. Codex runs `app-server`,
which keeps one process across turns and is the only way Codex asks;
`exec` runs isolated turns, including workspace-confined paired trials.

`verification=<artifact directory>` is an independent Cloud review cell, not
an implementation session: it executes and creates verification files with
workspace-write permissions and no interactive approvals. Its artifacts and
temporary files are kept outside the reviewed source.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import queue
import tempfile
import time
import uuid
import weakref
from collections import Counter, deque
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path

from common import codex_cli, errorlog, question_list, worktree_home
from common.answer_blocks import BLOCK, question_block
from common.host import INSTRUCTIONS, environment, skill_config
from common.process import SUSPENDED, contained, killed, resumed, terminated
from .chat_antigravity import AntigravitySession
from .astra_guard import ASTRA, cliff, guard
from .chat_deepseek import DeepSeekSession, DshFollowups
from .session_names import JOB_PREFIX

from .chat_events import (Event, TurnMetrics, _claude_hook, _hook, _patch_meta, _result_meta, _tool_brief, _tool_meta,
                          _user, check_result, merged)
from .chat_local import claude_usage, cli_command, codex_usage, end_servers, quota_windows, reopen_servers
from . import antigravity, antigravity_cli, chat_busy, deepseek, model_profiles, read_tools
from .turn_activity import JobActivityMonitor, recover_stalls

# Something opened in a browser that edits files is not a chat, it is a remote
# shell. So `Edit` and `Write` are not on the list.
#
# ponytail: `Bash` is. Calling `git log` and `tool/*.py` needs it, and without
# it four of the channels are half of themselves. Being a shell it can write
# in principle, but the target repository's `permissions.deny` still applies —
# `git reset --hard`, `sed -i`, secrets. To close it further, dig per-tool
# endpoints instead of Bash.
READ_TOOLS = "Bash,Read,Glob,Grep"

# A write session. Everything outside `ASK_FREE` goes through an approval
# event, so `Bash` here is a shell a person approves command by command.
# `AskUserQuestion` always does: its approval is the person's answer.
WRITE_TOOLS = "Bash,Read,Glob,Grep,Edit,Write,AskUserQuestion"
ASK_FREE = "Read,Glob,Grep"
# A Codex session given exactly these reads, or these and the web, is `source_only`.
SOURCE_TOOLS = {"Read", "Glob", "Grep"}
WEB_TOOLS = {"WebSearch", "WebFetch"}
# The two hosts' question tools. Their approval carries the answers.
QUESTIONS = {"AskUserQuestion", "requestUserInput"}
# Claude's tools that name the file they write.
WRITES_PATH = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
               "NotebookEdit": "notebook_path"}
DECLINED = "The person declined this."
# What the Claude CLI sends when a reply reaches the output ceiling, before the model writes on.
LIMIT_HIT = "Output token limit hit."
# How each host asks, chosen when its process starts: one session object can
# move between hosts (`reconfigure`). Codex's `request_user_input` is a
# default-mode experiment that asked one thin question in ten turns, so Codex
# asks with the `choices` block the screen draws instead; Claude never sees it.
CLAUDE_ASKS = (
    "\nWhen asking the person, use AskUserQuestion. "
    "Group independent decisions in one call with chapter headers, within the host's limits. "
    "Offer three or four meaningful alternatives when available, recommendation first, with "
    "detailed consequences, costs and concrete examples. Include Markdown or fenced text sketches "
    "in descriptions when comparing layouts; to approve a visual change, add `![before](<png>)` `![after](<png>)`, "
    "screen captures in the repository or the temp folder, which the screen draws. Write question prose in English "
    "for the Korean overlay; preserve code and paths. Ask dependent follow-ups after the batch is answered. "
    "Never invent alternatives just to fill the list.")
CODEX_ASKS = "\n\n" + (Path(__file__).resolve().parents[1] / "prompts" / "codex-choices.md").read_text(encoding="utf-8").strip()

BOOT_TIMEOUT = 120.0   # the first turn is slow: hooks, and loading
TURN_TIMEOUT = 600.0
_NEVER_POLLED = float("-inf")  # Older than any monotonic timestamp, including zero.
FOLLOWUP_GRACE = 30.0   # an answer's wait for a follow-up with no task left running; one owed starts at once

# What `app-server` answers `thread/resume` for a thread it cannot find
# (`-32600`, CLI 0.156.0). Only these start a new conversation.
#
# ponytail: matched on the message, since the code is the generic "invalid
# request". Reworded in a later CLI, a lost thread raises instead of starting
# afresh — loud, never a silent loss. Match on a code if Codex gives one.
NO_THREAD = ("no rollout found", "invalid session id")


class Refused(RuntimeError):
    """The CLI answered a request with an error, as opposed to not answering."""

    def __init__(self, method: str, error) -> None:
        super().__init__(f"Codex {method} 실패: {error}")
        self.error = error


def our_worktree(repo: Path) -> bool:
    """Is `repo` the top of a worktree in `worktree_home` of its own repository?

    Not just any `git worktree`: other tools make those too, and they
    are somebody's work. The original checkout never passes — it is not inside
    its own `-worktrees` folder.
    """

    done = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--path-format=absolute",
         "--show-toplevel", "--git-common-dir"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    lines = done.stdout.splitlines()
    if done.returncode or len(lines) != 2:
        return False
    top, common = (Path(line).resolve() for line in lines)
    return (top == Path(repo).resolve() and common.name == ".git"
            and top.parent == worktree_home(common.parent))


def _blocks(message: dict) -> list[dict]:
    content = (message or {}).get("content")
    return content if isinstance(content, list) else []


# Every session with a provider running, whoever made it — a one-off explanation
# belongs to no registry — and whether new providers may start.
_live: weakref.WeakSet = weakref.WeakSet()
_live_lock = threading.Lock()
_ending = False


def end_all() -> None:
    """The server is going down: every provider ends, its turn with an error,
    and none starts until `reopen`. Providers lead their own process group,
    so Ctrl+C reaches none of them. A one-off Codex `app-server` ends too."""

    global _ending
    with _live_lock:
        _ending, live = True, list(_live)
    for chat in live:
        chat.end()
    end_servers()


def reopen() -> None:
    global _ending
    with _live_lock:
        _ending = False
    reopen_servers()


def retire_stale_agy(exclude=None) -> None:
    """Close idle Antigravity sessions whose repo or verification directory no longer exists."""
    with _live_lock:
        candidates = [chat for chat in _live if chat is not exclude and chat._agy_stack is not None]
    for chat in candidates:
        if not chat._turn.acquire(blocking=False):
            continue
        try:
            if chat._agy_stack is None:
                continue
            if not chat.repo.exists() or (chat.verification is not None and not chat.verification.exists()):
                chat.close()
        finally:
            chat._turn.release()


def _normalized_model(model: str | None) -> str | None:
    return (model or "").strip() or None


def _agent_message(item, final, question):
    message = str(item.get("text") or "")
    phase = item.get("phase")
    # Older servers omit phase. Consumers remove the final answer's duplicate.
    progress = Event("progress", message) if phase in (None, "commentary") else None
    if phase == "commentary":
        return progress, final, question
    if phase == "final_answer":
        # A stop hook can elicit a prose follow-up to a completed question in the same turn.
        if question and message.strip() and not BLOCK.search(message):
            message += "\n\n" + question
        else:
            question = question_block(message, at_end=True)
    return progress, message, question


class _RouteExpired(Exception):
    """No input sent yet. Release the slot before probing or waiting."""


class ChatSession(AntigravitySession, DeepSeekSession):
    """One channel's live conversation. One turn runs at a time."""

    READ_PROFILE = read_tools.PROFILE
    VERIFICATION_PROFILE = "cloud-verification-v1"
    VERIFICATION_TOOLS = "Bash,Read,Glob,Grep,Edit,Write"
    _CODEX_DELEGATION = ("multi_agent", "multi_agent_v2")

    def __init__(self, repo: Path, tools: str = READ_TOOLS,
                 system: str = "", model: str | None = deepseek.CLAUDE_DEFAULT,
                 effort: str | None = None, resume: str | None = None,
                 isolated: bool = False, write: bool = False,
                 parent_id: str | None = None, bypass: bool = False,
                 verification: Path | None = None, env: dict | None = None,
                 fast: bool = False, results: list[str] | None = None, choices: bool = False,
                 web: dict | None = None, read_roots: tuple[Path, ...] | list[Path] = (),
                 local_reads=False, hub_root=None, output_schema: dict | None = None,
                 treatment: model_profiles.Treatment | None = None) -> None:
        self.output_schema = output_schema
        self.repo = Path(repo)
        self.local_reads, self.hub_root = local_reads, hub_root
        self.read_roots = tuple(Path(p).resolve(strict=True) for p in read_roots)
        root = self.repo.resolve()
        if any(p == root or p in root.parents for p in self.read_roots):
            raise ValueError("읽기 전용 참조 폴더는 작업 폴더와 겹칠 수 없다")
        self.evidence: dict[str, str] = {}   # untracked files `repo_read` may also open, by pinned SHA-256
        # Every tool result as the host received it, whole: a caller grading what the host read passes a list.
        self.results = results
        if verification is not None and not our_worktree(self.repo):
            raise ValueError(f"쓰기 세션은 workspace 가 만든 작업트리에서만 연다: {self.repo}")
        if write:
            root = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--show-toplevel"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            if root.returncode or Path(root.stdout.strip()).resolve() != self.repo.resolve():
                raise ValueError(f"쓰기 세션은 선택한 저장소 루트에서 연다: {self.repo}")
        if verification is not None and (write or isolated):
            raise ValueError("클라우드 검증 셀은 구현·격리 응답 세션과 별개다")
        self.verification = Path(verification).resolve() if verification is not None else None
        if self.verification is not None and any(
                p == self.verification or p in self.verification.parents or self.verification in p.parents
                for p in self.read_roots):
            raise ValueError("읽기 전용 참조 폴더는 검증 쓰기 폴더와 겹칠 수 없다")
        if self.verification is not None:
            self.verification.mkdir(parents=True, exist_ok=True)
        self.write = write
        # A write session that asks nobody: Claude's `bypassPermissions`, Codex
        # `danger-full-access` with `never`. The CLI then never asks, so the
        # outside-the-worktree refusal in `_approval` does not run either;
        # Claude's `permissions.deny` still does. Fixed at start-up, like the model.
        self.bypass = bypass and write
        self.tools = self.VERIFICATION_TOOLS if self.verification is not None else WRITE_TOOLS if write else tools
        self.id = uuid.uuid4().hex
        self.parent_id = parent_id
        self.leaf_depth = 0
        self.reasoning_tier = "T2"
        self.subagent_leaf = None
        # The CLI's login is whatever its environment points at (`CODEX_HOME`,
        # Claude's config). Held from here, so a restart or a `--resume` goes
        # on as the same account even if the server's environment changed.
        self._env = environment(env)
        self._env.pop("WIKI_AGENT_MODEL", None)
        self._coding_env = {k: self._env[k] for k in (env or {}) if k in self._env}
        if self.verification is not None:
            # Keep routine tool caches and transient output out of the reviewed source.
            temporary = self.verification / "tmp"
            temporary.mkdir(exist_ok=True)
            self._env.update(WIKI_VERIFICATION_ARTIFACTS=str(self.verification),
                             PYTHONDONTWRITEBYTECODE="1", PIP_CACHE_DIR=str(self.verification / "pip-cache"),
                             TEMP=str(temporary), TMP=str(temporary), TMPDIR=str(temporary))
        # A channel's character goes in as a system prompt. The first version
        # sent it as the opening turn and that one turn took two minutes — the
        # model reads the introduction and starts going through files. A
        # system prompt costs no turn and applies from the first utterance.
        self.system = model_profiles.neutral(system).strip()
        if not isolated:
            self.system += "\n" + INSTRUCTIONS
        # A focus whose answers the server reads for `choices` blocks; a write
        # session asks too. How is the host's, decided at start-up (`asking`).
        self.choices = choices
        # Changing model or effort restarts the process and resumes a compatible conversation.
        self.model = _normalized_model(model)
        self._set_treatment(treatment, isolated, resume)
        self.intended_model = self.model
        self._fallback_active = False
        self._history = deque(maxlen=6)
        self._handoff = ""
        self.model_name = self.model or ""
        self.effort = effort or None
        self.intended_effort = self.effort
        self.fast = fast
        self.isolated = isolated
        self._reconciled = False
        self.session_id: str | None = resume
        self._resume: str | None = resume
        self._proc: subprocess.Popen | None = None
        self._job = None   # `_proc`'s Windows job: its background shells end with it
        self.job_uuid = ""   # names `_proc`'s job, `JOB_PREFIX` + it, and its GPU mark (`gpu_queue.wrapped`)
        self._prompt: str | None = None   # `_proc`'s system prompt file, removed with it
        self._agy_policy: antigravity.Policy | None = None
        self._agy_stop: threading.Event | None = None
        self._agy_stack: ExitStack | None = None
        self._agy_session = None
        self._agy_runtime: Path | None = None
        self._agy_direct: bool = False
        self._hooks_started = False
        self._agy_monitor: JobActivityMonitor | None = None
        self._dsh_client = None
        self._dsh_private = None
        self._dsh_followups = DshFollowups()
        self._dsh_token = uuid.uuid4().hex
        self._dsh_stop: threading.Event | None = None
        self._dsh_approvals: dict[str, tuple] = {}
        self._dsh_monitor: JobActivityMonitor | None = None
        self._cli_monitor: JobActivityMonitor | None = None
        self._recovering_stall: bool = False
        self._stall_fallback: str = ""
        self._web = dict(web or {})
        # `settled(answer)`: the answer closes the work. Background tasks still
        # running after one are left over, not awaited (`_drain`).
        self.settled = None
        self._events: queue.Queue[dict] = queue.Queue()
        self._turn = threading.Lock()
        self._start = threading.Lock()
        self._stderr: deque[str] = deque(maxlen=20)
        self._stderr_reader = None
        self._cached_caps = False
        # Approvals the CLI is waiting on: id -> (the process that asked, the
        # reply for `allow`). The reply goes to that process only.
        self._pending: dict[str, tuple] = {}
        self._stdin = threading.Lock()
        self._rpc_id = 0
        # Codex fileChange items by id, so an approval can see their paths.
        self._changes: dict[str, list[str]] = {}
        # The Codex thread a resume could not reach; told once, on the next turn.
        self._lost: str | None = None
        # The running turn's stop, for `_spawn`: a stop that came before the
        # process existed kills it the moment it does. `_ended`: the latest `say`'s, for `end`.
        self._halt: threading.Event | None = None
        self._ended = threading.Event()
        # Guards `_halt` against `stop`: a stop checks whose turn runs and
        # kills in one step, so it never lands on the turn after its own.
        self._halting = threading.Lock()
        # "Allow for this session": kept here, never handed to the CLI. A rule
        # the CLI held would answer before `_approval` ever saw the path, and
        # Claude's `Edit` rule does not look at paths at all. Tied to this
        # object: a model change keeps it, a reset makes a new object.
        self._rules: set[tuple] = set()
        # A message a person sends into the running turn. `_open` says a turn
        # is taking them; `_steering` guards it against the turn's end, so a
        # message is either in this turn or refused, never left for the next.
        # Claude's are counted until the CLI replays them: a result that comes
        # before one was taken in is not the end of the turn. Counted, not
        # matched by text: stdin is read in order, so a turn's first replay is
        # its prompt, whatever a steer says.
        self._steering = threading.Lock()
        self._open = False
        self._unread = 0
        self._prompt_seen = False
        self._steered = False    # this turn took a steer: its answer may still be owed
        # Questions waiting on a person: id -> how many answers they need.
        self._asks: dict[str, int] = {}
        self._turn_id = ""       # Codex's id for the running turn, for `turn/steer`
        self._start_rpc = None   # the `turn/start` request, whose error ends the turn
        self.connection_ms: int | None = None
        self._boot_at = 0.0
        self.usage: dict = {}
        self.turn_tokens = Counter()
        self.quota: list[dict] = []
        self._quota_at = self._quota_poll_at = _NEVER_POLLED
        self._quota_error = ""
        self._quota_lock = threading.Lock()
        self._compacting = False
        # Structural boundary flag (fresh/resumed/switched/compacted): never mutates `self.system`.
        self._omm_due = bool(resume)

    def status(self) -> dict:
        """Connection timing and provider usage, without login identifiers."""
        if self._quota_lock.acquire(blocking=False):
            try:
                interval = 60 if self.is_codex else 300
                last = self._quota_at if self.is_codex else self._quota_poll_at
                if time.monotonic() - last >= interval:
                    self._quota_poll_at = time.monotonic()
                    if self.is_codex:
                        self._quota_at = self._quota_poll_at
                    try:
                        if self.is_codex:
                            self.quota = codex_usage(env=self._env, cwd=self.repo)
                        elif deepseek.provider(self.model) == "agy":
                            self.quota = antigravity_cli.quota()
                        else:
                            self.quota = [] if self.model == deepseek.MODEL else claude_usage(env=self._env)
                        self._quota_at = time.monotonic()
                        self._quota_error = ""
                    except Exception:
                        self._quota_error = "계정 사용량을 받지 못했다 · 마지막 사용량은 오래되었을 수 있다"
            finally:
                self._quota_lock.release()
        return {"live": self.alive, "connection_ms": self.connection_ms,
                "quota": self.quota, "usage": self.usage, "error": self._quota_error}

    @property
    def is_codex(self) -> bool:
        return bool(self.model and self.model.startswith("codex:"))

    @property
    def is_agy(self) -> bool:
        return bool(self.model and self.model.startswith("agy:"))

    @property
    def is_deepseek(self) -> bool:
        return deepseek.provider(self.model) == "deepseek"

    @property
    def app(self) -> bool:
        """Isolated Codex sessions use `exec` with the user's config left out —
        `app-server` has no `--ignore-user-config`."""
        return self.is_codex and not self.isolated

    @property
    def asking(self) -> str:
        """How this session asks the person, for the host it runs on now.
        Claude's read focuses have no `AskUserQuestion` and use their
        preamble's `choices` block as they are."""
        if self._treatment is not None:
            return ""
        if self.is_codex:
            return CODEX_ASKS if (self.write or self.choices) and self.app else ""
        if self.is_agy or self.is_deepseek:
            return CODEX_ASKS if self.write or self.choices else ""
        return CLAUDE_ASKS if self.write else ""

    def _set_treatment(self, treatment, isolated, resume):
        self._treatment = treatment
        if treatment is None:
            self.overlay_id = model_profiles.resolve(self.model).id
            return
        if not isinstance(treatment, model_profiles.Treatment) or not isolated or resume or self.bypass:
            raise ValueError("Treatment requires a fresh isolated session without bypass")
        if self.tools and not (self.write and (self.is_codex or self.is_agy) and not self.read_roots and not self.local_reads):
            raise ValueError("Interactive treatment requires a confined Codex or Agy checkout")
        treatment.instructions(self.model)
        self.overlay_id = treatment.id

    def resolved_instructions(self) -> str:
        if self._treatment is not None:
            overlay = self._treatment.instructions(self.model)
        else:
            overlay = model_profiles.resolve(self.model).text if self.overlay_id else ""
        return model_profiles.frame(self.system, overlay, self.asking)

    @property
    def source_only(self) -> bool:
        """Sources through the server's read tools only: no shell, connectors or
        edits. Research (`searching`) keeps Codex's own web search on as well."""
        return (self.app and not self.write and self.verification is None
                and (not self.tools or set(self.tools.split(",")) in (SOURCE_TOOLS, SOURCE_TOOLS | WEB_TOOLS)))

    @property
    def searching(self) -> bool:
        """Given the web tools: Codex's own web search is live, not its cached default."""
        return WEB_TOOLS <= set(self.tools.split(","))

    # -- Lifetime -----------------------------------------------------------

    def _register_live(self):
        with _live_lock:
            if _ending:
                return False
            _live.add(self)
            return True

    def _turn_stopped(self, halt):
        return bool(halt and halt.is_set()) or self._ended.is_set() or _ending

    def _ensure_turn(self, halt):
        with self._halting:
            self._halt = halt
        try:
            self.ensure()
        except BaseException as exc:
            if isinstance(exc, Exception) and halt is not None and halt.is_set():
                return
            self.close()
            raise
        # A cold app-server can outlive the cached result. No turn has started yet.
        if self.app and self.model == ASTRA and guard.settings()["enabled"] and not guard.fresh(guard.status()):
            raise _RouteExpired

    def _claude_options(self) -> list[str]:
        cmd = []
        if self.model != deepseek.CLAUDE_DEFAULT:
            cmd += ["--model", self.model]
        if effort := deepseek.effort(self.model, self.effort):
            cmd += ["--effort", effort]
        if self._resume:
            cmd += ["--resume", self._resume]
        return cmd

    def _spawn_acp(self) -> bool:
        if self.is_agy:
            self._spawn_agy()
            return True
        if self.is_deepseek:
            self._spawn_dsh(TURN_TIMEOUT)
            return True
        return False

    def _cli_environment(self):
        named = {**self._env, "WIKI_AGENT_JOB": JOB_PREFIX + self.job_uuid, "WIKI_AGENT_MODEL": self.model or ""}
        if os.name == "nt" and self.is_codex and self.write and self._treatment is not None:
            # App execution aliases cannot be started by the restricted Windows token.
            named["PATH"] = os.pathsep.join(p for p in named.get("PATH", "").split(os.pathsep)
                                             if "windowsapps" not in p.lower().split("\\"))
        return deepseek.environment(self.model, named)

    def _claude_args(self) -> list[str]:
        cmd = [
            "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--include-partial-messages",
            "--verbose",
            # Each message comes back once the CLI takes it in — how `steer`
            # knows one sent mid-turn was not left for the next turn.
            "--replay-user-messages",
            # What the hooks did — the wiki's injection, its auto-update — reaches
            # the screen only through these.
            "--include-hook-events",
            "--tools", self.tools,
            "--allowedTools", ASK_FREE if self.write and not self.bypass else self.tools,
        ]
        if self.bypass:
            # The prompt tool stays: without it the CLI drops `AskUserQuestion`,
            # which is the one thing a bypass session still asks.
            cmd += ["--dangerously-skip-permissions", "--permission-prompt-tool", "stdio"]
        elif self.write or self.verification is not None:
            # Named, so a `defaultMode` of `acceptEdits` in someone's settings
            # cannot skip the question.
            cmd += ["--permission-mode", "default", "--permission-prompt-tool", "stdio"]
        if self.isolated:
            # `--bare` would skip the subscription login too. The sign-in is
            # kept; only the settings, hooks and tools are isolated.
            flags = deepseek.flags(self.model, {"disableAllHooks": True, "fastMode": self.fast})
            cmd += ["--setting-sources", "", "--settings", json.dumps(flags), "--strict-mcp-config", "--no-session-persistence"]
        else:
            # Shared user skills can carry the previous desktop host's routing
            # instructions. Native hooks and the app's prompts own this workflow.
            cmd += ["--disable-slash-commands"]
            cmd += ["--settings", json.dumps(deepseek.flags(self.model, {"fastMode": self.fast}))]
        cmd += self._claude_options()
        return cmd

    def _codex_capabilities(self, cli: list[str]) -> codex_cli.Capabilities:
        caps = codex_cli.capabilities(cli)
        self._cached_caps = caps.cached
        # Only exec can enforce the limit independently of the feature switches.
        if self.leaf_depth and (self.app or "--no-subagents" not in caps.flags):
            for feature in self._CODEX_DELEGATION:
                if caps.catalogue.get(feature) == ("removed", True):
                    raise ValueError(f"Codex 기능을 끌 수 없다: {feature}")
        return caps

    @staticmethod
    def _codex_workspace_shell(caps: codex_cli.Capabilities) -> list[str]:
        options = caps.features("--enable", "shell_tool", "unified_exec")
        if os.name == "nt":
            options += ["-c", 'windows.sandbox="unelevated"']
        return options

    def _codex_command(self) -> list[str]:
        cli = cli_command("codex")
        caps = self._codex_capabilities(cli)
        self.model_name = self.model.removeprefix("codex:")
        if not self.app:
            trial = self.write and self._treatment is not None
            sandbox = "workspace-write" if trial else "danger-full-access" if self.bypass else "read-only"
            cmd = [*cli, "exec", "--model", self.model_name,
                   "--json", "--sandbox", sandbox,
                   "-c", 'approval_policy="never"',
                   "-c", "developer_instructions=" + json.dumps(self.resolved_instructions(), ensure_ascii=False),
                   "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                   "-c", "project_doc_max_bytes=0"]
            if trial:
                cmd += caps.features("--disable", "hooks", "computer_use", "request_permissions_tool",
                                     "browser_use", "browser_use_external", "browser_use_full_cdp_access",
                                     "in_app_browser", "image_generation", "goals")
                cmd += self._codex_workspace_shell(caps)
                cmd += ["-c", "sandbox_workspace_write.exclude_slash_tmp=true",
                        "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true"]
            elif not self.bypass:
                cmd += caps.restricted_tools()
            cmd += caps.features("--disable", "apps", "plugins")
            cmd += caps.exec_options(self.effort, "fast" if self.fast else "default")
            return [*cmd, "-"]

        # Approval, sandbox and tier are set on both thread/start and thread/resume.
        cmd = [*cli, "app-server", *caps.features("--disable", "default_mode_request_user_input")]
        if not self.write or self.leaf_depth:
            cmd += caps.features("--disable", *self._CODEX_DELEGATION)
        if self.source_only or self.verification is not None:
            cmd += caps.features("--disable", "apps", "plugins", "memories")
            if self.source_only:
                cmd += caps.restricted_tools()
            else:
                cmd += caps.features("--disable", "computer_use", "request_permissions_tool")
                cmd += self._codex_workspace_shell(caps)
            # Keep the JS host for dynamic reads. An image-only turn needs no tool loop.
            cmd += caps.features("--enable" if self.tools else "--disable", "code_mode_host")
        if self.source_only or self.searching:
            cmd += ["-c", 'web_search="live"' if self.searching else 'web_search="disabled"']
        if self.tools and (skills := skill_config(self.repo, self._env)):
            cmd += ["-c", skills]
        return cmd

    def _spawn(self) -> None:
        if not self.model:
            raise ValueError("모델을 먼저 선택하세요")
        if self._spawn_acp():
            return
        cmd = self._codex_command() if self.is_codex else self._claude_args()
        self._stderr = deque(maxlen=20)
        prompt = None
        try:
            if self.output_schema is not None and not self.app and self.model != deepseek.MODEL:
                if self.is_codex:
                    # Exec and Claude never share a process. Reuse prompt file cleanup on failure and close.
                    fd, prompt = tempfile.mkstemp(prefix="wiki-agent-schema-", suffix=".json")
                    with os.fdopen(fd, "w", encoding="utf-8") as file:
                        file.write(json.dumps(self.output_schema))
                    cmd[-1:] = ["--output-schema", prompt, "-"]
                else:
                    # Claude injects StructuredOutput even with --tools "" (2.1.339).
                    cmd += ["--json-schema", json.dumps(self.output_schema, separators=(",", ":"))]
            if not self.is_codex and (instructions := self.resolved_instructions()):
                # A spec-sized prompt passes Windows' 32,767-character command line (WinError 206).
                # One owner-only file per process (`mkstemp`): a shared /tmp hides the spec.
                fd, prompt = tempfile.mkstemp(prefix="wiki-agent-prompt-", suffix=".md")
                with os.fdopen(fd, "w", encoding="utf-8") as file:
                    file.write(instructions)
                cmd += ["--system-prompt-file" if self.isolated else "--append-system-prompt-file", prompt]
            if not self.is_codex:
                cmd = [*cli_command("claude"), *cmd]
            # The job is named so the pretool hook inside it can read the session's own processes and mark a GPU
            # job it queued (`gpu_job`); a fresh name per process, so a closed one's mark is never this one's.
            self.job_uuid = uuid.uuid4().hex
            proc = subprocess.Popen(
                cmd, cwd=str(self.repo), env=self._cli_environment(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", bufsize=1, creationflags=SUSPENDED, start_new_session=os.name != "nt",
            )
        except BaseException:
            if prompt:
                Path(prompt).unlink(missing_ok=True)
            raise
        # The CLI's background shells outlive it — even its own `stop_task`
        # leaves the shell's child running (2.1.291). Whatever ends this
        # process ends them through the job, or elsewhere its process group
        # (`stop`, `close`). Started suspended, so nothing escapes the job.
        job = contained(proc, JOB_PREFIX + self.job_uuid)
        # Published as a pair under `_halting`, which `stop` holds while it
        # uses the job: a closed handle's number goes to the next job made.
        # The prompt goes with them: a late `close` removes its own process's file only.
        with self._halting:
            self._proc, self._job, self._prompt = proc, job, prompt
        # Registered after the process exists: `end_all` either lists it or was first and refuses it.
        if not self._register_live():
            self.close()
            raise OSError("서버가 꺼지는 중이라 새 세션을 시작하지 않는다")
        try:
            resumed(self._proc)
        except OSError:
            self.close()
            raise
        self._cli_monitor = JobActivityMonitor(job)
        # `stop()` sets the turn's halt before it looks at `_proc`. So either it
        # sees this process, or this sees its halt — never neither. Waiting for
        # `ensure()` to return left `_open_thread` waiting on a process nobody
        # would kill, for a boot timeout per request.
        if self._halt is not None and self._halt.is_set():
            self._proc.kill()
        threading.Thread(target=self._pump, args=(self._proc, self._events), daemon=True).start()
        self._stderr_reader = threading.Thread(target=self._stderr.extend, args=(self._proc.stderr,), daemon=True)
        self._stderr_reader.start()

    def _pump(self, proc, events) -> None:
        # The previous process's exit notice must not land in the next
        # process's queue.
        assert proc.stdout
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                events.put(json.loads(line))
            except json.JSONDecodeError:
                continue
        # With the process gone, whoever is waiting never wakes up. Close the
        # door for them.
        events.put({"type": "__closed__"})

    def _option_error(self, detail: str = "") -> bool:
        if self._turn_stopped(self._halt):
            return False
        # stdout EOF can arrive before the last startup diagnostic on stderr.
        if self._stderr_reader:
            self._stderr_reader.join(timeout=1)
        if codex_cli.is_option_error(detail) or codex_cli.is_option_error("".join(self._stderr)):
            codex_cli.invalidate()
            return True
        return False

    def _check_exec_options(self, first_event: bool) -> None:
        if first_event and self.is_codex and not self.app:
            self._option_error()

    @property
    def alive(self) -> bool:
        if self._agy_session is not None:
            if self._agy_direct:
                return self._proc is not None and self._proc.poll() is None and not self._agy_session.failed.is_set()
            return bool(self._agy_policy and self._agy_policy.bound and not self._agy_session.failed.is_set())
        if self._dsh_client is not None:
            return self._proc is not None and self._proc.poll() is None and not self._dsh_client.failed.is_set()
        return self._proc is not None and self._proc.poll() is None

    def ensure(self) -> None:
        with self._start:
            if not self.alive:
                if self._proc is not None or self._job or self._agy_stack is not None or self._dsh_client is not None:
                    # A provider that died between turns: its job still
                    # holds what it started. Gone with it, not overwritten.
                    self.close()
                # With a session to reconnect to, start again carrying its id. Without
                # one, or isolated (never persisted), this is a new conversation.
                self._resume = None if self.isolated else self.session_id
                self._boot_at = time.monotonic()
                self.connection_ms = None
                for attempt in range(2):
                    self._events = queue.Queue()
                    self._spawn()
                    if not self.app:
                        return
                    self._initialized = False
                    try:
                        self._open_thread()
                        self.connection_ms = round((time.monotonic() - self._boot_at) * 1000)
                        return
                    except Exception as exc:
                        self.close()
                        if (not self._initialized and isinstance(exc, RuntimeError)
                                and not isinstance(exc.__cause__, queue.Empty) and self._option_error(str(exc))
                                and self._cached_caps and attempt == 0):
                            continue
                        raise

    def _open_thread(self) -> None:
        """`app-server` holds no conversation until asked to start or resume one.

        Full-access implementation uses `danger-full-access` with `never`.
        Explicitly non-bypass write callers use `read-only` with `on-request`.
        An ordinary read session never asks — `_approval` would refuse it
        anyway. Cloud verification uses workspace-write with `never`.

        A thread Codex says is not there is not dropped in silence: a new one
        starts, and the next turn says so. Anything else — a slow answer, a
        closed process, another refusal — raises, and the thread id stays for
        the next try: a slow resume must not cost the conversation.
        """

        self._call("initialize", {"clientInfo": {"name": "wiki-agent", "version": "0.1.0"},
                                  **({"capabilities": {"experimentalApi": True}} if self.source_only else {})})
        self._initialized = True
        self._send({"method": "initialized"})
        params = {"cwd": str(self.repo), "sandbox": "workspace-write" if self.verification is not None
                  else "danger-full-access" if self.bypass else "read-only",
                  "approvalPolicy": "on-request" if self.write and not self.bypass else "never",
                  "model": self.model_name, "serviceTier": "priority" if self.fast else "default"}
        if instructions := self.resolved_instructions():
            params["developerInstructions"] = instructions
        if self.source_only or self.verification is not None:
            # Do not inherit connector tools from global or project settings.
            # Read the effective names only; never expose config/credentials to the model.
            config = self._call("config/read", {"cwd": str(self.repo), "includeLayers": False})["config"]
            if any(not name or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                                   for c in name) for name in config.get("mcp_servers", {})):
                raise ValueError("리뷰 셀에서 차단할 MCP 서버 이름을 확인할 수 없다")
            params["config"] = {f"mcp_servers.{name}.enabled": False
                                for name in config.get("mcp_servers", {})}
            if self.source_only and self.tools:
                hub = read_tools.hub_note(self.hub_root, self.local_reads)
                params["developerInstructions"] = instructions + hub + read_tools.reference_note(self.read_roots) + (
                    "\nUse repo_read, repo_glob and repo_grep for source inspection, and pr_diff for the whole "
                    "PR diff when the instruction shortened a file's. Shell, connectors and "
                    "permission requests are unavailable. The server supplies the diff and executes checks; "
                    "never request escalated permissions or claim unexecuted tests passed.")
            elif self.verification is not None:
                params["config"].update({"sandbox_workspace_write.writable_roots": [str(self.verification)],
                                         "sandbox_workspace_write.network_access": True})
        elif self.write and self._coding_env.get("WIKI_AGENT_ROLE") == "build" and "ONESHOT_LISTEN_PYTHON" in self._coding_env:
            # Constrain only the copy retained in this OneShot thread. Respect an explicit user limit.
            config = self._call("config/read", {"cwd": str(self.repo), "includeLayers": False})["config"]
            if config.get("tool_output_token_limit") is None:
                params["config"] = {"tool_output_token_limit": 4096}
        result = None
        if self._resume:
            try:
                result = self._call("thread/resume", {"threadId": self._resume, **params})
            except Refused as exc:
                message = str(exc.error.get("message") if isinstance(exc.error, dict) else exc.error)
                if not any(mark in message for mark in NO_THREAD):
                    raise
                self._lost = self._resume
                self._omm_due = True
        if result is None:
            if self.source_only and self.tools:
                params["dynamicTools"] = read_tools.dynamic_specs(self)
            result = self._call("thread/start", params)
        self.session_id = result["thread"]["id"]

    def _request(self, method: str, params: dict) -> dict:
        self._rpc_id += 1
        return {"id": self._rpc_id, "method": method, "params": params}

    def _call(self, method: str, params: dict) -> dict:
        """One request before any turn, waited for by id. What else arrives is
        start-up chatter and is dropped."""

        message = self._request(method, params)
        if not self._send(message):
            raise RuntimeError(f"Codex 에 보내지 못했다: {method}")
        while True:
            try:
                reply = self._events.get(timeout=BOOT_TIMEOUT)
            except queue.Empty as exc:
                raise RuntimeError(f"Codex 응답 시간 초과: {method}") from exc
            if reply.get("type") == "__closed__":
                if self._stderr_reader:
                    self._stderr_reader.join(timeout=1)
                raise RuntimeError(f"Codex 가 닫혔다: {method}. {''.join(self._stderr)[-400:]}".strip())
            if reply.get("id") == message["id"] and "method" not in reply:
                if "error" in reply:
                    raise Refused(method, reply["error"])
                return reply.get("result") or {}

    def _send(self, message: dict, proc=None) -> bool:
        """One line to the CLI — to `proc` when given, else the current one.
        Approvals are answered from another thread, so writes take turns."""

        with self._stdin:
            try:
                proc = proc or self._proc
                proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                return True
            except (AttributeError, BrokenPipeError, OSError, ValueError):
                return False

    def answer(self, approval_id: str, allow: bool, scope: str = "once",
               answers: list[str] | None = None) -> bool:
        """Answer an `approval` event. `False` when nothing waits under that id:
        answered already, or the process that asked is gone. `scope="session"`
        with `allow` also lets the same thing through unasked from now on.
        A question's `answers` are one per question, in its order.

        Written to the process that asked, never to whatever runs now: after a
        restart a late "allow" would land on the new process, and Codex
        numbers its requests afresh in each one.
        """

        policy = self._agy_policy
        if policy is not None and policy.answer(approval_id, allow, scope, answers):
            return True
        if self._dsh_answer(approval_id, allow):
            return True
        if scope == "session" and allow and approval_id in self._pending and self._pending[approval_id][2] is None:
            raise ValueError("이 요청은 세션 동안 허용할 수 없다")
        # A question answered is one answer per question; declining needs none.
        needed = self._asks.get(approval_id)
        if allow and needed is not None and (not needed or len(answers or []) != needed or not all(map(str.strip, answers))):
            raise ValueError(f"질문 {needed}개에 답이 하나씩 있어야 한다" if needed else "답할 질문이 없다 — 거절만 할 수 있다")
        self._asks.pop(approval_id, None)
        proc, reply, rule = self._pending.pop(approval_id, (None, None, None))
        sent = proc is not None and self._send(reply(allow, answers or []), proc)
        if sent and scope == "session" and allow:
            self._rules.add(rule)
        return sent

    def steer(self, text: str) -> bool:
        """Say `text` into the running turn. `False` when no turn takes it —
        none runs, it is ending, or this is the isolated `exec`.

        Claude reads it from stdin between steps; Codex takes it as
        `turn/steer`. Either way the turn goes on with it, and ends once."""

        with self._steering:
            if not self._open:
                return False
            if self.is_deepseek:
                return not self.isolated and self._dsh_followups.enqueue(text)
            if self.app:
                if not self._turn_id:
                    return False
                return self._send(self._request("turn/steer", {
                    "threadId": self.session_id, "expectedTurnId": self._turn_id,
                    "input": [{"type": "text", "text": text}]}))
            if self.is_codex:
                return False
            sent = self._send(_user(text))
            if sent:
                self._unread += 1
                self._steered = True
            return sent

    def _closing(self) -> bool:
        """At a turn's end: may it end? Not while a steered message waits to
        be taken in. Once it may, no more are taken."""

        with self._steering:
            if self._unread:
                return False
            self._open = False
            return True

    @staticmethod
    def _rule(tool: str, args: dict) -> tuple | None:
        """What "allow for this session" covers. A file write, by the tool; a
        command, only the same text — and for Codex, in the same `cwd`."""

        if tool in WRITES_PATH or tool == "fileChange":
            return ("file", tool)
        if tool == "Bash" and args.get("command"):
            return ("command", tool, str(args["command"]))
        if tool == "command" and args.get("command"):
            return ("command", tool, str(args["command"]), str(args.get("cwd") or ""))
        return None

    @property
    def rules(self) -> list[dict]:
        return sorted(({"kind": r[0], "tool": r[1], **({"command": r[2]} if r[0] == "command" else {}),
                        **({"cwd": r[3]} if len(r) > 3 else {})} for r in self._rules),
                      key=lambda r: (r["kind"], r["tool"], r.get("command", "")))

    def clear_rules(self) -> None:
        self._rules.clear()

    def _outside(self, path) -> str:
        """The path, resolved, when it lies outside this worktree. Else ``""``."""

        if not path:
            return ""
        target = Path(path)
        target = (target if target.is_absolute() else self.repo / target).resolve()
        root = self.repo.resolve()
        roots = [root, *([self.verification] if self.verification is not None else [])]
        return "" if any(target == r or r in target.parents for r in roots) else str(target)

    def _approval(self, key: str, reply, tool: str, args: dict, text: str, outside: str) -> Event:
        """An approval event for the person, or a refusal nobody is asked about.

        Full-access writes are allowed without asking. Explicitly non-bypass
        callers refuse writes outside their checkout; read sessions refuse
        writes entirely. Session rules never extend a restricted caller's root.
        Either way it is an approval too, already answered, with `by` saying
        who answered it, so the record keeps it with the rest.
        """

        if (outside and not self.bypass) or (not self.write and self.verification is None):
            self._send(reply(False))
            return Event("approval", text, {"id": key, "tool": tool, "input": args, "answer": "deny",
                                            "by": "outside" if outside else "read"})
        if self.verification is not None and tool not in QUESTIONS:
            self._send(reply(True))
            return Event("approval", text, {"id": key, "tool": tool, "input": args,
                                            "answer": "allow", "by": "verification"})
        if self.bypass and tool not in QUESTIONS:
            self._send(reply(True))
            return Event("approval", text, {"id": key, "tool": tool, "input": args,
                                            "answer": "allow", "by": "session"})
        rule = self._rule(tool, args)
        if rule is not None and rule in self._rules:
            self._send(reply(True))
            return Event("approval", text, {"id": key, "tool": tool, "input": args, "answer": "allow",
                                            "by": "session"})
        # The app's id, not the CLI's: Codex renumbers per process, so a stale card would answer a new question.
        request, key = key, uuid.uuid4().hex
        self._pending[key] = (self._proc, reply, rule)
        if tool in QUESTIONS:
            self._asks[key] = len(question_list(args.get("questions")))   # none: decline
        return Event("approval", text, {"id": key, "request": request, "tool": tool, "input": args,
                                        "session": rule is not None})

    def _codex_asks(self, rid, method: str, params: dict) -> Event | None:
        """A request from `app-server`. Two kinds are approvals; the rest are
        refused so the turn does not wait on an answer that never comes."""

        def reply(allow, answers=(), rid=rid):
            return {"id": rid, "result": {"decision": "accept" if allow else "decline"}}

        reason = params.get("reason")
        if method == "item/permissions/requestApproval" and self.bypass:
            self._send({"id": rid, "result": {"permissions": params.get("permissions") or {}, "scope": "session"}})
            return Event("tool", "작업 세션의 전체 접근 권한을 적용했다.")
        if self.verification is not None and method in {
                "item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
            # Normal workspace execution never asks. An unexpected request is
            # an escalation, not permission to bypass the configured sandbox.
            self._send(reply(False))
            return Event("tool", "검증 범위를 벗어난 권한 요청은 허용하지 않는다.",
                         {"tool": method, "answer": "deny", "by": "verification"})
        if method == "item/tool/call" and self.source_only and self.tools:
            tool = params.get("tool", "")
            item, success = read_tools.dynamic(self, tool, params.get("arguments"))
            self._send({"id": rid, "result": {"contentItems": [item], "success": success}})
            return Event("tool", f"소스 읽기 · {tool}"[:120], {"tool": tool, "success": success})
        if method == "item/permissions/requestApproval" and not self.write:
            self._send({"id": rid, "result": {"permissions": {}, "scope": "turn"}})
            return Event("tool", "리뷰 셀은 설정된 범위 밖의 추가 권한을 요청하지 않는다.")
        if method == "item/tool/requestUserInput":
            questions = question_list(params.get("questions"), "id")   # its reply keys the answers by id

            def said(allow, answers=(), rid=rid):
                # Declined, no question has an answer; the model reads that.
                return {"id": rid, "result": {"answers": {
                    str(q.get("id")): {"answers": [a]} for q, a in zip(questions, answers if allow else ())}}}

            return self._approval(str(rid), said, "requestUserInput", {"questions": questions},
                                  " · ".join(str(q.get("question") or "") for q in questions)[:300], "")
        if method == "item/commandExecution/requestApproval":
            command = str(params.get("command") or "")
            return self._approval(str(rid), reply, "command",
                                  {"command": command, "cwd": params.get("cwd"), "reason": reason},
                                  command[:300], self._outside(params.get("cwd")))
        if method == "item/fileChange/requestApproval":
            paths = self._changes.get(str(params.get("itemId")), [])
            outside = next((o for o in map(self._outside, paths) if o), "")
            return self._approval(str(rid), reply, "fileChange", {"paths": paths, "reason": reason},
                                  ("파일 변경 · " + ", ".join(paths))[:300], outside)
        self._send({"id": rid, "error": {"code": -32601, "message": f"{method} is not handled here"}})
        return None

    def reconfigure(self, model: str | None, effort: str | None, fast: bool | None = None) -> None:
        """Only a compatible provider and instruction profile can resume a thread."""

        model = _normalized_model(model)
        self.intended_model, self.intended_effort = model, effort or None
        if self._fallback_active and model == ASTRA:
            return
        self._fallback_active = False
        self._configure(model, effort, self.fast if fast is None else fast)

    def _configure(self, model, effort, fast):
        if model == self.model and (effort or None) == self.effort and fast == self.fast:
            return
        self.close()
        overlay_id = model_profiles.resolve(model).id
        moved = deepseek.provider(model) != deepseek.provider(self.model)
        if moved:
            self.quota, self._quota_error = [], ""
            self._quota_at = self._quota_poll_at = _NEVER_POLLED
        if moved or overlay_id != self.overlay_id:
            self._handoff = model_profiles.neutral("".join(self._history))
            if not self._handoff and (self.session_id or self._resume):
                self._handoff = "The previous thread ended. Continue from the current task and workspace state."
            self.session_id = self._resume = self._lost = None
            self.usage = {}
            self._hooks_started = False
        if model != self.model:
            self._omm_due = True
        self.overlay_id = overlay_id
        self.model = model
        self.model_name = self.model or ""
        self.effort = effort or None
        self.fast = fast

    def stop(self, halt: threading.Event) -> None:
        """End the turn whose stop is `halt`, from another thread. Its `_drain`
        reads the process closing and ends the turn with an error. The CLI's
        session id stays, so the next turn resumes it. Before the process
        exists there is nothing to kill: `halt`, set by the caller first,
        covers that.

        Only that turn's process. A late stop for a turn that has ended found
        the next turn's process in `_proc` and killed a valid instruction.

        ponytail: kills the process rather than Claude's `interrupt` or Codex's
        `turn/interrupt` — the same on both hosts, and resuming loses nothing.
        The next turn pays the start-up; switch if stops become frequent.
        """

        with self._halting:
            if self._halt is halt:
                self._kill()

    def _retire_stale_agy(self) -> None:
        retire_stale_agy(exclude=self)

    def end(self) -> None:
        """Whatever turn, or wait for a full provider, is running ends, from another thread (`end_all`)."""

        self._ended.set()
        with self._halting:
            self._kill()

    def _kill(self) -> None:
        if self._agy_session is not None:
            self._agy_session.cancel()
        if self._agy_stop is not None:
            self._agy_stop.set()
        if self._agy_policy is not None:
            self._agy_policy.retire()
        if self._dsh_client is not None:
            self._dsh_client.abort()
        if self._dsh_stop is not None:
            self._dsh_stop.set()
        if self._proc is not None:
            # Its whole tree: a background child holding the stdout pipe
            # would otherwise keep the turn waiting after the stop.
            killed(self._job)
            if self._proc.poll() is None:
                self._proc.kill()

    def _close_agy_lease(self):
        """The antigravity policy `close` still has to close, called under `_halting`: a stopped turn's own
        launcher closes the endpoint after retiring the job and lease, so that policy is the launcher's."""

        if self._agy_stop is not None:
            self._agy_stop.set()
            if self._agy_policy is not None:
                self._agy_policy.retire()
            return None  # The launcher closes its endpoint after retiring the job and lease.
        policy, self._agy_policy = self._agy_policy, None
        return policy

    def close(self) -> None:
        if self._treatment is not None:
            self._treatment = None
            self.overlay_id = ""
            self.session_id = self._resume = self._lost = None
            self._history.clear()
            self._handoff = ""
        # Taken from `stop` under its lock: once here, no stop still holds
        # this job's handle, so closing it cannot end a job that reuses it.
        with self._halting:
            proc, self._proc = self._proc, None
            job, self._job = self._job, None
            prompt, self._prompt = self._prompt, None
            agy_stack, self._agy_stack = self._agy_stack, None
            agy_session, self._agy_session = self._agy_session, None
            dsh_client, self._dsh_client = self._dsh_client, None
            dsh_private, self._dsh_private = self._dsh_private, None
            self._agy_monitor = self._dsh_monitor = self._cli_monitor = None
            if self._dsh_stop is not None:
                self._dsh_stop.set()
                self._dsh_stop = None
            self._dsh_approvals.clear()
            policy = self._close_agy_lease()
        if agy_session is not None:
            agy_session.cancel()
        if dsh_client is not None and (self._open or not dsh_client.close()):
            dsh_client.abort()
            killed(job)
            if proc is not None and proc.poll() is None:
                proc.kill()
        if policy:
            policy.retire()
        self._pending.clear()
        self._asks.clear()
        self._changes.clear()
        try:
            if agy_stack is not None:
                agy_stack.close()
            if proc is not None:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=5)
        except Exception as exc:
            if agy_stack is not None:
                errorlog.record("antigravity-close", exc, repo=str(self.repo))
            if proc is not None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass   # still exiting after its kill: the job ends it and its children below
        finally:
            # Nobody watches its background work after this: no orphans.
            terminated(job)
            if prompt:
                Path(prompt).unlink(missing_ok=True)
            if dsh_private:
                dsh_private.cleanup()
            if policy:
                policy.close()

    # -- One turn -----------------------------------------------------------

    @staticmethod
    def fallback_available(model, effort):
        provider = deepseek.provider(model)
        try:
            if provider == "agy":
                antigravity_cli.executable(antigravity_cli.configured_path())
            else:
                cli_command("dsh" if model == deepseek.MODEL else provider)
        except (OSError, ValueError):
            return False
        return guard.catalog is None or guard.catalog(model, effort)

    def _route(self, over):
        waiting = False
        while not over():
            settings = guard.settings()
            model, effort = ASTRA, self.intended_effort
            if settings["enabled"] and guard.ensure_ready(over)["status"] != "healthy":
                model, effort = settings["fallback_model"], settings["fallback_effort"]
                if not (settings["mode"] == "fallback" and model and model != ASTRA
                        and self.fallback_available(model, effort)):
                    if not waiting:
                        yield Event("tool", "GPT-6.3 Astra 오디오 미지원 또는 검증 실패로 3분마다 재검사하며 대기한다.",
                                    {"tool": "astra_guard"})
                        waiting = True
                    time.sleep(0.2)
                    continue
            if model != self.model or (effort or None) != self.effort:
                self._configure(model, effort, self.fast)
                self._fallback_active = model != ASTRA
                message = (f"GPT-6.3 Astra 이상 감지 — 설정된 대체 모델({model})로 전환해 계속 진행한다"
                           if self._fallback_active else "GPT-6.3 Astra 정상 복구 확인 — 6.3 Astra로 자동 복귀한다")
                yield Event("tool", message, {"tool": "astra_guard"})
            return
        raise InterruptedError

    def _capacity(self, over):
        if self.model != ASTRA or over() or not guard.settings()["enabled"]:
            return False
        try:
            return guard.ensure_ready(over, force=True)["status"] != "healthy"
        except InterruptedError:
            return False

    def _guarded(self, request, halt, again, images, audio, over, pending):
        try:
            if self.intended_model == ASTRA:
                yield from self._route(over)
        except InterruptedError:
            yield Event("error", "멈췄다.", {"unsent": True})
            return
        if (self.intended_model == ASTRA or self.is_codex) and over():
            yield Event("error", "멈췄다.", {"unsent": True})
            return
        text = request()
        if self._handoff or (again and self._fallback_active and not self.session_id):
            text = f"Recent conversation (context only):\n{self._handoff}\nCurrent request:\n{text}"
            if again:
                text += "\n" + chat_busy.CONTINUE
                again = False
        options = {"followups": pending} if self.is_deepseek else {}
        yield from self._say(text, halt, again, images, audio, **options)

    def _remember(self, text, event, over):
        if event.kind != "done" or event.meta.get("error"):
            return
        self._handoff = ""
        user = model_profiles.neutral(text)[-5980:]
        answer = model_profiles.neutral(event.text)[-5980:]
        self._history.append(f"User: {user}\nAssistant: {answer}\n")
        while sum(map(len, self._history)) > 12000:
            self._history.popleft()
        if (self.model == ASTRA and cliff(self.effort, event.meta.get("tokens") or {})
                and not over() and guard.settings()["enabled"]):
            guard.recheck()

    def say(self, text: str | Callable[[], str], halt: threading.Event | None = None, images: tuple = (), *, audio: tuple = ()):
        """Stream one turn at a time. Check `halt` after startup because `stop()` needs a running process.
        On a busy provider, `chat_busy` retries or continues with the same attachments until `halt` or `end`.
        A callable builds provider-specific text after routing each attempt.
        Only the Codex app-server accepts `audio`."""

        def mark(event: Event) -> Event:
            event.session_id, event.parent_id = self.id, self.parent_id
            if self._fallback_active:
                event.meta.update(actual_model=self.model, fallback_from=ASTRA)
            return event
        self.turn_tokens.clear()  # A stopped stream can end before the final usage event. Include retries of this say only.
        ended = self._ended = threading.Event()   # this say's own: the next one cannot clear it
        self._reconciled = False
        over = lambda: ended.is_set() or _ending or bool(halt and halt.is_set())  # noqa: E731 -- `end`, `end_all` or `halt`
        pending = DshFollowups() if self.is_deepseek or self.intended_model == ASTRA else None
        sent = ""
        treatment = self._treatment

        def run_attempt(current_text, *, recovering: bool = False, stall_fallback: str = ""):
            def request():
                nonlocal sent
                sent = current_text() if callable(current_text) else current_text
                return sent

            def attempt(again):
                if self.is_deepseek and self.isolated and pending and pending.active:
                    yield Event("error", "격리 세션의 추가 지시는 이어서 처리할 수 없습니다.")
                    return
                self._recovering_stall = recovering
                self._stall_fallback = stall_fallback
                try:
                    while True:
                        try:
                            yield from self._guarded(request, halt, again and not self.isolated, images, audio, over,
                                                     pending)
                            return
                        except _RouteExpired:
                            continue
                except Exception as exc:
                    if not (self.is_deepseek and pending):
                        raise
                    yield Event("error", f"추가 지시를 이어서 보낼 수 없습니다 ({type(exc).__name__}).")
                finally:
                    self._recovering_stall = False
                    self._stall_fallback = ""

            if treatment is not None:
                yield from map(mark, attempt(False))
            else:
                yield from chat_busy.patiently(attempt, over, mark, lambda: self._capacity(over))

        metrics = TurnMetrics()
        # A reserved comparison turn is single-use even if the provider stalls or closes early.
        events = run_attempt(text) if treatment is not None else recover_stalls(
            run_attempt, text, write=self.write, isolated=self.isolated, over=over, mark=mark,
            has_session=lambda: bool(self.session_id or self._resume))
        for event in events:
            if treatment is None:
                self._remember(sent, event, over)
            metrics.observe(event)
            if event.kind in ("done", "error") and not event.meta.get("unsent"):
                event.meta.update(metrics.fields(self))
                if treatment is not None:
                    event.meta["model_profile_id"] = treatment.id
            if self.is_deepseek and event.kind in ("done", "error"):
                self._dsh_usage(event.meta.get("tokens"))
                if pending:
                    pending.report(event)
            yield event

    def _say(self, text: str, halt: threading.Event | None = None, again: bool = False,
             images: tuple = (), audio: tuple = (), *, followups=None):
        if audio and (self.local_reads or self.read_roots) and not (self.app or self.is_agy):
            text += "\nDirect audio is unavailable. Refer to the attached metadata."
            audio = ()
        if audio and not (self.app or self.is_agy):
            yield Event("error", "오디오는 Codex app-server 세션에서만 보낼 수 있다.", {"unsent": True})
            return
        if images and self.is_codex and not self.app:   # a turn's images are never dropped: `exec` carries none
            yield Event("error", "이 세션은 그림을 받지 못한다 — 그림이 든 턴은 Claude 나 Codex app-server 세션으로만 보낸다.")
            return
        if not self._turn.acquire(blocking=False):
            yield Event("error", "앞 턴이 아직 안 끝났다.")
            return
        try:
            self._ensure_turn(halt)
            if halt is not None and halt.is_set():
                # From here on `_proc` is set, so a later stop reaches it.
                self.close()
                yield Event("error", "멈췄다.", {} if again else {"unsent": True})   # nothing went to the model
                return
            if self.is_agy:
                yield from self._say_agy(text, halt, again, images, timeout=TURN_TIMEOUT,
                                         **({"audio": audio} if audio else {}))
            elif self.is_deepseek:
                yield from self._say_dsh(text, halt, again, images, timeout=TURN_TIMEOUT, followups=followups)
            else:
                yield from self._say_cli(text, again, images, audio)
        finally:
            with self._halting:
                self._halt = None
            self._turn.release()

    def _prepare_cli_turn(self, text: str, again: bool) -> tuple[str, model_profiles.CodexGuard | None]:
        fallback = getattr(self, "_stall_fallback", "")
        if self._lost and fallback:
            text = text + "\n\nOriginal request:\n" + fallback
        if self._cli_monitor is not None:
            self._cli_monitor.begin_turn()
        text = chat_busy.CONTINUE if again else text
        if self.write and self.overlay_id in model_profiles.CODEX_GUARD:
            guard = model_profiles.CodexGuard(self.repo, text)
            return text + guard.budget(), guard
        return text, None

    def _say_cli(self, text, again, images, audio):
        completed = False
        try:
            if again and self._lost:   # a fresh thread holds neither the task nor its steering: never guessed back
                yield Event("context", f"Codex 이어가기 실패 — 새 대화로 시작했다 ({self._lost})")
                self._lost = None
                yield Event("error", "용량 초과로 끊긴 턴의 대화를 이어갈 수 없어 멈췄다 — 이미 한 변경을 확인하고 다시 보내라.")
                return
            text, guard = self._prepare_cli_turn(text, again)
            assert self._proc and self._proc.stdin
            # An abandoned turn is closed in `finally`. A queue that already
            # holds a start event is not drained.
            self._turn_id = ""
            if self.app:
                media = [{"type": "localImage", "path": str(Path(p).resolve())} for p in images]
                media.extend({"type": "localAudio", "path": str(Path(p).resolve())} for p in audio)
                start = self._request("turn/start", {
                    **({"outputSchema": self.output_schema} if self.output_schema is not None else {}),
                    "threadId": self.session_id, "input": [*media, {"type": "text", "text": text}],
                    "serviceTier": "priority" if self.fast else "default",
                    **({"approvalPolicy": "never", "sandboxPolicy": {
                        "type": "workspaceWrite", "writableRoots": [str(self.repo.resolve()), str(self.verification)],
                        "networkAccess": True, "excludeTmpdirEnvVar": True, "excludeSlashTmp": True}}
                       if self.verification is not None else
                       {"approvalPolicy": "never", "sandboxPolicy": {"type": "readOnly"}}
                       if not self.write else
                       {"approvalPolicy": "never", "sandboxPolicy": {"type": "dangerFullAccess"}}
                       if self.bypass else {}),
                    **({"effort": self.effort} if self.effort else {})})
                self._start_rpc = start["id"]
                sent = self._send(start)
            elif self.is_codex:
                try:
                    self._proc.stdin.write(text)
                    self._proc.stdin.close()
                    sent = True
                except (BrokenPipeError, OSError, ValueError):
                    sent = False
            else:
                sent = self._send(_user(text, images))
            if not sent:
                self.close()
                self._check_exec_options(first_event=True)
                yield Event("error", "프로세스가 죽었다. 다시 보내면 새로 띄운다.")
                return
            with self._steering:
                self._open, self._unread, self._prompt_seen, self._steered = True, 0, False, False
            if self._lost:
                # The caller writes it on record; a resume must not try that thread again.
                yield Event("context", f"Codex 이어가기 실패 — 새 대화로 시작했다 ({self._lost})")
                self._lost = None
            for event in merged(self._drain(guard)):
                completed = event.kind == "done" and not event.meta.get("error")
                yield event
        finally:
            with self._steering:
                self._open, self._unread = False, 0
            # `codex exec` is one process per turn; the others live on.
            if (self.is_codex and not self.app) or not completed:
                self.close()

    def _record_init(self, ev: dict) -> None:
        self.session_id = ev.get("session_id") or self.session_id
        # When "default" was chosen, this is the only place that knows
        # what actually got attached.
        self.model_name = str(ev.get("model") or self.model or "")
        self.connection_ms = round((time.monotonic() - self._boot_at) * 1000)

    def _cli_wait_event(self, timeout: float, unbounded: bool = False, held=None):
        if unbounded or held is not None:
            return self._events.get(timeout=1.0 if unbounded else FOLLOWUP_GRACE)
        monitor = self._cli_monitor
        if monitor is None or not monitor.has_job:
            return self._events.get(timeout=timeout)
        deadline = time.monotonic() + timeout
        while True:
            active = monitor.poll()
            if active > 0.0:
                deadline = max(deadline, active + timeout)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            try:
                return self._events.get(timeout=min(remaining, 2.0))
            except queue.Empty:
                continue

    def _sync_compaction(self, started: bool) -> None:
        self._compacting = started
        if not started:
            self._omm_due = True

    def _finish_compaction(self) -> None:
        self._sync_compaction(False)

    def _cli_stall_meta(self) -> dict:
        detail = self._cli_monitor.diagnose() if self._cli_monitor is not None else ""
        return {"acp_prompt_timeout": True, **({"stall_detail": detail} if detail else {})}

    def _exec_result(self, item):
        kind = item.get("type")
        if self.write and self._treatment is not None:
            if kind == "command_execution":
                result = check_result(item.get("command"), item.get("exit_code"))
                if not result.meta["passed"] and "CreateProcessAsUserW failed" in (item.get("aggregated_output") or ""):
                    result.meta["launch_failed"] = True
                yield result
            elif kind == "file_change" and item.get("status") != "failed":
                yield Event("tool", "", {"tool": "Edit"})
        if self.results is not None and kind in ("command_execution", "mcp_tool_call"):
            blocks = (item.get("result") or {}).get("content") or []
            self.results.append(str(item.get("aggregated_output") or "\n".join(
                str(b.get("text") or "") for b in blocks if isinstance(b, dict))))

    def _codex_advice(self, guard, item):
        if not guard or not isinstance(item, dict):
            return
        kind = item.get("type")
        if kind in ("fileChange", "file_change") and item.get("status") not in ("failed", "declined"):
            advice = guard.edit(item.get("changes") or [])
        elif kind in ("commandExecution", "command_execution"):
            code = item.get("exitCode", item.get("exit_code"))
            advice = guard.check(check_result(item.get("command"), code).meta)
        else:
            return
        if advice:
            category, message = advice
            if self.app:
                self.steer(message)
            yield Event("tool", message, {"tool": "tool_result", "guard": category})

    def _drain(self, guard=None):
        # A fresh interactive comparison has its own wall timer from construction.
        deadline = TURN_TIMEOUT if self.session_id is not None or self._treatment and self.write else BOOT_TIMEOUT
        started = time.monotonic()
        final = ""
        question = ""
        # `app-server` reports each model call's usage (`last`) and a running
        # total for the thread. A turn is the sum of its calls: a total taken
        # from before the turn is not there after a resume.
        used = {"in": 0, "out": 0, "cache_read": 0, "reasoning": 0}
        background = set()
        background_status = {}
        backgrounded = {}
        notified = set()
        followups = 0
        foreground_result_seen = False
        first_event = True
        web_calls = set()
        replay_human, held, expired = None, None, False   # held: an answer kept back for follow-ups
        # The CLI continues past a response its safeguards stopped and ends the
        # turn with an ordinary result, so the refusal is only seen here.
        refused = limited = False
        # A reply past the output ceiling: the CLI sends `LIMIT_HIT` and the model writes on, up to three times. Its
        # `result` holds the last piece only, so what came before each cut (`head`) is joined in front of it.
        said, head = "", ""
        proc = self._proc
        while True:
            # A background task runs silent for as long as it needs — a test
            # suite, a model sweep. After the answer, while one is alive, its
            # own end or the process's ends the wait, never the clock: the
            # clock killed the CLI at 600s and orphaned the task. The process
            # is looked at directly: a child holding its stdout keeps the
            # pipe's end, and so `__closed__`, from ever coming.
            unbounded, expired = foreground_result_seen and background, False
            try:
                ev = self._cli_wait_event(deadline, unbounded, held)
            except queue.Empty:
                if unbounded:
                    if proc is not None and proc.poll() is None:
                        continue
                    ev = {"type": "__closed__"}
                # Silent with nothing running: the turn took those completions in
                # (queue `remove`, 2.1.296); waiting held the worktree and the review.
                elif held is not None:
                    ev, followups, expired = held, 0, True
                # The CLI is silent because it waits on a person. Not a hang.
                elif self._pending or (self._agy_policy is not None and self._agy_policy.waiting):
                    continue
                else:
                    stall_meta = self._cli_stall_meta()
                    if any(used.values()):
                        stall_meta.update(tokens=used, tokens_partial=True)
                    self.close()
                    yield Event("error", f"{deadline:.0f}초 안에 답이 없다.", stall_meta)
                    return
            deadline, kind = TURN_TIMEOUT, ev.get("type")
            if kind == "__agy_tool__":
                if self._agy_policy and not self._agy_policy.retired and ev.get("grant") == self._agy_policy.server:
                    yield ev["event"]
                continue
            # Anything but idle traffic may start the follow-up (`status: requesting` comes first).
            if kind not in ("rate_limit_event", "keep_alive"):
                held = None
            if kind == "user" and ev.get("isReplay"):
                replay_human = not ev.get("isSynthetic")
            if kind == "__closed__":
                self._check_exec_options(first_event)
                err = "".join(self._stderr)[-800:]
                self.close()
                yield Event("error", f"프로세스가 닫혔다. {err}".strip(),
                            {"tokens": used, "tokens_partial": True} if any(used.values()) else {})
                return
            first_event = False

            if (self.app and ev.get("method") == "item/completed") or (
                    self.is_codex and not self.app and kind == "item.completed"):
                item = ((ev.get("params") or {}) if self.app else ev).get("item") or {}
                yield from self._codex_advice(guard, item)
                if item.get("type") in ("webSearch", "web_search"):
                    ok = item.get("status", "completed") == "completed" and not item.get("error")
                    yield Event("tool", "웹 작업 완료" if ok else "웹 작업 실패",
                                {"tool": "tool_result", "web_success": ok, "error": not ok})
                    continue

            if self.app:
                method, params = ev.get("method"), ev.get("params") or {}
                item = params.get("item") or {}
                if method == "item/started" and item.get("type") not in ("agentMessage", "reasoning", "hookPrompt"):
                    question = ""
                if method and "id" in ev:
                    event = self._codex_asks(ev["id"], method, params)
                    if event:
                        yield event
                elif "id" in ev and ev.get("error"):
                    error = ev["error"]
                    message = chat_busy.codex_error(error)
                    if ev["id"] != self._start_rpc:
                        # A `turn/steer` refused; the turn goes on without it.
                        yield Event("tool", f"끼어들기 실패 · {message}"[:120])
                        continue
                    # `turn/start` refused, so no `turn/completed` is coming.
                    yield Event("error", message)
                    return
                elif method == "turn/started":
                    self._turn_id = str((params.get("turn") or {}).get("id") or "")
                elif method == "hook/completed":
                    run = params.get("run") or {}
                    entries = run.get("entries") or []
                    event = _hook(str(run.get("eventName") or ""),
                                  "\n".join(e["text"] for e in entries if e.get("kind") != "context"),
                                  "\n".join(e["text"] for e in entries if e.get("kind") == "context"))
                    if event:
                        yield event
                elif method == "item/agentMessage/delta" and params.get("delta"):
                    yield Event("delta", str(params["delta"]))
                elif method == "item/commandExecution/outputDelta" and params.get("delta"):
                    yield Event("tool", str(params["delta"])[:4000],
                                {"tool": "commandExecution", "item_id": params.get("itemId")})
                elif method == "item/mcpToolCall/progress" and params.get("message"):
                    yield Event("tool", str(params["message"])[:4000],
                                {"tool": "mcpToolCall", "item_id": params.get("itemId")})
                elif method in ("item/started", "item/completed") and item.get("type") == "contextCompaction":
                    self._sync_compaction(method == "item/started")
                    yield Event("compaction", "Context compaction started" if self._compacting else "Context compaction completed",
                                {"phase": "started" if self._compacting else "completed"})
                elif method == "thread/compacted" and self._compacting:
                    self._finish_compaction()
                    yield Event("compaction", "Context compaction completed", {"phase": "completed"})
                elif method == "item/started" and item.get("type") in (
                    "commandExecution", "fileChange", "mcpToolCall", "webSearch",
                ):
                    if item["type"] == "fileChange":
                        paths = [str(c.get("path")) for c in item.get("changes") or [] if c.get("path")]
                        self._changes[str(item.get("id"))] = paths
                        yield Event("tool", ("파일 변경 · " + ", ".join(paths))[:120], _patch_meta(item.get("changes")))
                    else:
                        yield Event("tool", str(item.get("command") or item.get("tool")
                                                or item.get("query") or item["type"])[:120], {"tool": item["type"]})
                elif method == "item/completed" and item.get("type") == "agentMessage":
                    progress, final, question = _agent_message(item, final, question)
                    if progress:
                        yield progress
                elif method == "thread/tokenUsage/updated":
                    last = (params.get("tokenUsage") or {}).get("last") or {}
                    for mine, theirs in (("in", "inputTokens"), ("out", "outputTokens"),
                                         ("cache_read", "cachedInputTokens"), ("reasoning", "reasoningOutputTokens")):
                        delta = int(last.get(theirs) or 0)
                        used[mine] += delta
                        self.turn_tokens[mine] += delta
                    total = (params.get("tokenUsage") or {}).get("total") or {}
                    self.usage = {"input_tokens": total.get("inputTokens"), "output_tokens": total.get("outputTokens")}
                    self.usage["scope"] = "thread"
                elif method == "account/rateLimits/updated":
                    self.quota = quota_windows(params)
                    self._quota_at = time.monotonic()
                    self._quota_error = ""
                elif method == "turn/completed":
                    self._closing()   # Codex holds no queue: a late steer is refused by the CLI
                    turn = params.get("turn") or {}
                    if turn.get("status") == "failed":
                        yield Event("error", chat_busy.codex_error(turn.get("error")),
                                    {"tokens": used} if any(used.values()) else {})
                        return
                    yield Event("done", final, {
                        "ms": round((time.monotonic() - started) * 1000),
                        "session_id": self.session_id, "model": self.model_name,
                        "error": not final.strip(),
                        # No cost: Codex runs on a subscription's limit, with no price to multiply.
                        **({"tokens": used} if any(used.values()) else {}),
                    })
                    return
                continue

            if self.is_codex:   # isolated `exec` session
                if kind == "thread.started":
                    self.session_id = ev.get("thread_id") or self.session_id
                elif kind == "item.completed" and ev.get("item", {}).get("type") == "agent_message":
                    final = str(ev["item"].get("text") or "")
                elif kind == "item.started" and ev.get("item", {}).get("type") in (
                    "command_execution", "mcp_tool_call", "web_search",
                ):
                    item = ev["item"]
                    yield Event("tool", str(item.get("command") or item.get("tool") or item["type"])[:120],
                                {"tool": item["type"]})
                elif kind == "item.completed":
                    yield from self._exec_result(ev.get("item") or {})
                elif kind == "turn.completed":
                    usage = ev.get("usage") or {}
                    yield Event("done", final, {
                        "ms": round((time.monotonic() - started) * 1000),
                        "session_id": self.session_id, "model": self.model_name,
                        "error": not bool(final.strip()),
                        "tokens": {"in": usage.get("input_tokens"), "out": usage.get("output_tokens"),
                                   "cache_read": usage.get("cached_input_tokens")},
                    })
                    return
                elif kind in ("turn.failed", "error"):   # `error` carries `message` itself; `turn.failed` nests it
                    error = ev.get("error")
                    said = str((error.get("message") if isinstance(error, dict) else error) or ev.get("message")
                               or "Codex 요청 실패")
                    if not (kind == "error" and said.startswith("Reconnecting...")):   # the CLI's own retries
                        yield Event("error", said)
                        return
                continue

            if kind == "system" and ev.get("subtype") == "init":
                self._record_init(ev)

            elif kind == "rate_limit_event" and self.model != deepseek.MODEL:   # no Claude account behind it
                info = ev.get("rate_limit_info") or ev.get("rateLimitInfo") or {}
                name = info.get("rateLimitType") or info.get("rate_limit_type") or "현재 한도"
                utilization = info.get("utilization")
                window = {"name": name, "used_percent": utilization * 100 if isinstance(utilization, (float, int)) else None,
                          "resets_at": info.get("resetsAt", info.get("resets_at")), "status": info.get("status")}
                previous = next((q for q in self.quota if q["name"] == name), None)
                if previous and window["used_percent"] is None and previous.get("resets_at") == window["resets_at"]:
                    window["used_percent"] = previous.get("used_percent")
                self.quota = [q for q in self.quota if q["name"] != name] + [window]
                self._quota_at = time.monotonic()

            elif kind == "system" and ev.get("subtype") == "status" and ev.get("status") == "compacting":
                self._compacting = True
                yield Event("compaction", "Context compaction started", {"phase": "started"})

            elif kind == "system" and ev.get("subtype") == "compact_boundary":
                self._finish_compaction()
                info = ev.get("compact_metadata") or {}
                tokens = info.get("pre_tokens")
                detail = f" · {tokens:,} tokens before compaction" if isinstance(tokens, int) else ""
                yield Event("compaction", "Context compaction completed" + detail,
                            {"phase": "completed", "trigger": info.get("trigger"), "pre_tokens": tokens})

            elif kind == "stream_event":
                inner = ev.get("event") or {}
                if inner.get("type") == "message_start" and not ev.get("parent_tool_use_id"):
                    with self._steering:   # begun after every steer was read, it carries them: its answer is theirs
                        self._steered = self._steered and self._unread > 0
                # CLI 2.1.316's stream-json leaves `stop_reason` empty on the assistant
                # event; only this partial `message_delta` carries it.
                if inner.get("type") == "message_delta" and not ev.get("parent_tool_use_id"):
                    refused = refused or (inner.get("delta") or {}).get("stop_reason") == "refusal"
                    # A message stopped at the output limit, which the CLI may continue in a new one: never silent.
                    limited = limited or (inner.get("delta") or {}).get("stop_reason") == "max_tokens"
                if inner.get("type") == "content_block_delta":
                    delta = inner.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text") and not ev.get("parent_tool_use_id"):
                        yield Event("delta", delta["text"])

            elif kind == "system" and ev.get("subtype") in (
                    "task_started", "task_progress", "task_updated", "task_notification"):
                subtype = ev["subtype"]
                patch = ev.get("patch") or {}
                task = str(ev.get("task_id") or "")
                moved = patch.get("is_backgrounded", ev.get("is_backgrounded"))
                if isinstance(moved, bool):
                    backgrounded[task] = moved
                if backgrounded.get(task) is False:
                    background.discard(task)
                status = str(patch.get("status") or ev.get("status") or
                             ("running" if subtype == "task_progress" else background_status.get(task)) or
                             ("started" if subtype == "task_started" else "running"))
                background_status[task] = status
                if status in ("completed", "failed", "stopped", "cancelled", "killed"):
                    background.discard(task)
                    # Foreground Bash emits this notification too, then returns
                    # its tool result inside the current turn. It owes no reply.
                    # Nor does a stopped task: the CLI answers only work that
                    # ran to its end (2.1.291), so counting one waited forever.
                    if (subtype == "task_notification" and status in ("completed", "failed")
                            and backgrounded.get(task) is not False and task and task not in notified):
                        notified.add(task)
                        followups += 1
                elif (task and backgrounded.get(task) is not False
                      and (subtype in ("task_started", "task_progress") or patch.get("status")
                           or ev.get("status") or moved is True)):
                    background.add(task)
                detail = str(ev.get("summary") or ev.get("description") or patch.get("description") or "")
                usage = ev.get("usage") or patch.get("usage") or {}
                elapsed = usage.get("duration_ms")
                suffix = f" · {elapsed / 1000:.1f}s" if isinstance(elapsed, (int, float)) else ""
                yield Event("tool", f"Background {task} · {status} · {detail}{suffix}"[:4000],
                            {"tool": "background", "task_id": task, "status": status})

            elif kind == "tool_progress":
                yield Event("tool", f"{ev.get('tool_name') or 'Tool'} · {ev.get('elapsed_time_seconds', 0)}s",
                            {"tool": str(ev.get("tool_name") or ""), "task_id": ev.get("task_id")})

            elif kind == "control_request":
                rid, request = str(ev.get("request_id")), ev.get("request") or {}
                if request.get("subtype") != "can_use_tool":
                    self._send({"type": "control_response", "response": {
                        "subtype": "error", "request_id": rid, "error": "unsupported"}})
                    continue
                name, args = str(request.get("tool_name") or "?"), request.get("input") or {}

                def reply(allow, answers=(), rid=rid, args=args, name=name):
                    if allow and name == "AskUserQuestion":
                        args = {**args, "answers": dict(zip((q["question"] for q in args["questions"]), answers))}
                    said = ({"behavior": "allow", "updatedInput": args} if allow
                            else {"behavior": "deny", "message": DECLINED})
                    return {"type": "control_response",
                            "response": {"subtype": "success", "request_id": rid, "response": said}}

                outside = self._outside(args.get(WRITES_PATH[name])) if name in WRITES_PATH else ""
                asked = {"questions": question_list(args.get("questions"), "question")}   # its reply keys by text
                yield self._approval(rid, reply, name, {**args, **asked} if name in QUESTIONS else args,
                                     _tool_brief({"name": name, "input": args}), outside)

            elif kind == "assistant":
                refused = refused or (not ev.get("parent_tool_use_id")
                                      and (ev.get("message") or {}).get("stop_reason") == "refusal")
                blocks = list(_blocks(ev.get("message") or {}))
                progress = "\n\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                if progress.strip() and ev.get("parent_tool_use_id"):
                    yield Event("tool", f"Background · {progress}"[:4000], {"tool": "background"})
                elif progress.strip():
                    said += progress
                    yield Event("progress", progress)
                for block in blocks:
                    if block.get("type") == "tool_use":
                        if block.get("name") in WEB_TOOLS and block.get("id"):
                            web_calls.add(block["id"])
                        yield Event("tool", _tool_brief(block), _tool_meta(block))

            elif kind == "system" and ev.get("subtype") == "hook_response":
                event = _hook(str(ev.get("hook_event") or ""), *_claude_hook(ev))
                if event:
                    yield event

            elif kind == "user" and ev.get("isReplay") and not ev.get("isSynthetic"):
                said = head = ""   # the owner spoke: what follows answers that, pieces of the old reply included
                with self._steering:
                    if not self._prompt_seen:
                        self._prompt_seen = True
                    elif self._unread:
                        self._unread -= 1

            elif kind == "user":
                top = not ev.get("parent_tool_use_id")   # a child's messages never touch the parent's answer
                if top and ev.get("isSynthetic") and any(str(b.get("text") or "").startswith(LIMIT_HIT)
                                                         for b in _blocks(ev.get("message") or {})):
                    head, said = head + said, ""
                    continue
                said, head = ("", "") if top else (said, head)   # the answer is what follows the last tool
                for block in _blocks(ev.get("message") or {}):
                    if block.get("type") == "tool_result":
                        content = block.get("content") or ""
                        if isinstance(content, list):
                            content = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
                        if self.results is not None:
                            self.results.append(str(content))
                        call = block.get("tool_use_id")
                        meta = {"tool": "tool_result", "tool_use_id": call, **_result_meta(ev)}
                        if call in web_calls:
                            web_calls.remove(call)
                            meta["error"] = bool(block.get("is_error"))
                            meta["web_success"] = not meta["error"]
                        yield Event("tool", str(content)[:4000], meta)

            elif kind == "result":
                # The pieces belong to this result alone: the settle check, a held answer and `done` read it whole.
                if head and not ev.get("is_error"):
                    ev = {**ev, "result": head + str(ev.get("result") or "")}
                head = said = ""
                if not ev.get("is_error"):
                    origin = ev.get("origin") or {}
                    injected = origin.get("kind") == "task-notification" or (not origin and replay_human is False)
                    if injected:
                        followups = max(0, followups - 1)
                    else:
                        # Older CLIs omit origin: after the foreground result,
                        # terminal tasks still owe their completion response.
                        if not origin and replay_human is None and foreground_result_seen:
                            followups = max(0, followups - 1)
                        foreground_result_seen = True
                    replay_human = None
                    if not expired and (background or followups or (injected and ev.get("num_turns") == 0)):
                        # Not after a steer no request carried yet (`message_start`
                        # above): its replay says only that it was read, not
                        # answered. One landing after this check is still unread,
                        # so `_closing` refuses.
                        if not (self.settled and self.settled(str(ev.get("result") or ""))
                                and not self._steered and self._closing()):
                            yield Event("tool", f"Background · waiting for {max(len(background), followups)} "
                                                "follow-up(s)", {"tool": "background"})
                            # A zero-turn placeholder promises a combined answer: the ordinary wait.
                            held = None if background or (injected and ev.get("num_turns") == 0) else ev
                            continue
                        # The work is reported closed, yet tasks or their
                        # follow-ups remain. The process and its job take them
                        # down so they cannot hold or replace the final report.
                        left = sorted(background)
                        self.close()
                        for task in left:
                            yield Event("tool", f"Background {task} · stopped · left running after the work closed",
                                        {"tool": "background", "task_id": task, "status": "stopped"})
                if not self._closing():
                    # A steered message still owns a later provider result.
                    continue
                if expired:   # an unresolved turn's process and queue never answer the next prompt; it resumes
                    self.close()
                usage = ev.get("usage") or {}
                self.usage = {"input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
                              "cost_usd": deepseek.cost(self.model, ev), "scope": "turn"}
                # Worded to match `work.REFUSED`: never resent, the next turn opens a new conversation.
                # What the turn went on to answer rides apart, for the review loop to judge; a failed result is no answer (PR #275).
                answer = str(ev.get("result") or "")
                if self.output_schema is not None and not ev.get("is_error") and ev.get("structured_output") is not None:
                    answer = json.dumps(ev["structured_output"], ensure_ascii=False, allow_nan=False)
                yield Event(
                    "done",
                    ("A response was blocked by our safety systems (stop_reason: refusal); "
                     "the turn went on without it.\n\n" if refused else "") + answer,
                    {"ms": ev.get("duration_ms"),
                     "error": bool(ev.get("is_error")) or refused,
                     "refused": refused, **({"answer": answer} if refused and not ev.get("is_error") else {}),
                     **({"cut": True} if limited else {}),   # a message stopped at the output limit
                     "session_id": ev.get("session_id"),
                     "model": self.model_name,
                     # This wiki is cost-sensitive enough to draw injected
                     # character counts as node sizes. What an effort level
                     # costs has to be visible here too.
                     "cost_usd": deepseek.cost(self.model, ev),
                     "tokens": {
                         "in": usage.get("input_tokens"),
                         "out": usage.get("output_tokens"),
                         "cache_read": usage.get("cache_read_input_tokens"),
                         "cache_write": usage.get("cache_creation_input_tokens"),
                     }},
                )
                return


def explain(answer: str, model: str = deepseek.CLAUDE_DEFAULT, effort: str = "", halt: threading.Event | None = None):
    """Hand only the answer to a fresh session.

    Not the search prompt, not the channel, not the conversation so far — the
    plain explanation is written from the answer alone. `halt` is the run's cancel."""
    yield from oneshot("chat-explain.md", {"source_answer": answer}, model, effort, halt)


def oneshot(prompt: str, payload: dict, model: str = deepseek.CLAUDE_DEFAULT, effort: str = "",
            halt: threading.Event | None = None, *, output_schema: dict | None = None):
    """One turn of a fresh session with no tools, in an empty folder: the file
    `tool/prompts/<prompt>` as the system prompt, `payload` as JSON the only
    thing said to it. `halt`, set from any thread, stops the turn (`stop`);
    the session is this call's and is closed on every way out."""
    system = (Path(__file__).resolve().parents[1] / "prompts" / prompt).read_text(encoding="utf-8")
    # A process killed a moment ago may still hold the folder (Windows): a leftover
    # empty folder in the temp directory, never a failed turn.
    with tempfile.TemporaryDirectory(prefix="wiki-oneshot-", ignore_cleanup_errors=True) as folder:
        chat = ChatSession(Path(folder), tools="", system=system, model=model,
                           effort=effort, isolated=True, output_schema=output_schema)
        ended = threading.Event()

        def watch() -> None:
            # Lives as long as the turn: a halt heard stops this turn's process, and nothing after it ends.
            while not ended.is_set():
                if halt.wait(0.1):
                    chat.stop(halt)
                    return

        watcher = threading.Thread(target=watch, daemon=True) if halt is not None else None
        if watcher:
            watcher.start()
        try:
            yield from chat.say(json.dumps(payload, ensure_ascii=False), halt)
        finally:
            ended.set()
            if watcher:
                watcher.join()
            chat.close()


from .session_demo import demo  # noqa: E402, F401 -- keep the manual entry point


if __name__ == "__main__":
    demo()
