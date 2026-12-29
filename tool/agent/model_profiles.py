"""Instruction frames and per-turn write checks selected by the active profile."""

from dataclasses import dataclass
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

from common.process import background_options

DIRECTORY = Path(__file__).resolve().parents[1] / "prompts" / "models"


@dataclass(frozen=True)
class Profile:
    id: str
    patterns: tuple[str, ...]

    @property
    def text(self) -> str:
        return self.freeze().text

    def freeze(self) -> "Treatment":
        """Read the selected frame once so paired turns share the same guidance."""
        if not self.id:
            return Treatment("", "")
        body = (DIRECTORY / f"{self.id}.md").read_text(encoding="utf-8").strip()
        return Treatment(self.id, body)


def wrapped(profile_id: str, body: str) -> str:
    return f"<!-- wiki:model-profile:{profile_id} -->\n{body}\n<!-- /wiki:model-profile -->"


PROFILES = (
    Profile("gemini4-helium-high", ("agy:gemini-helium-high",)),
    Profile("codex-gpt62-sol", ("codex:gpt-6.2-sol",)),
    Profile("codex-gpt61-terra", ("codex:gpt-6.1-terra",)),
    Profile("codex-gpt6-luna", ("codex:gpt-6-luna",)),
    Profile("codex-gpt6", ("codex:gpt-6.*", "codex:gpt-6-luna")),
    Profile("codex-gpt56", ("codex:gpt-5.6-*",)),
    Profile("gemini4-deep", ("agy:gemini-4-neon*", "agy:gemini-4-carbon*", "agy:gemini-4-argon*")),
    Profile("gemini4-hydrogen", ("agy:gemini-4-hydrogen*", "gemini:gemini-4-hydrogen*")),
    Profile("claude", ("claude:default", "opus", "fable", "sonnet", "haiku", "claude-*")),
    Profile("deepseek-flash", ("deepseek-flash",)),
)
NEUTRAL = Profile("", ())
CODEX_GUARD = {"codex-gpt62-sol", "codex-gpt61-terra", "codex-gpt6-luna", "codex-gpt6"}
GEMINI_CHECK = {"gemini4-deep", "gemini4-helium-high"}


def scope(repo, request):
    """Only explicit file lists constrain edits. Other paths may just be references."""
    repo = repo.resolve()
    matches = re.findall(r"(?im)^Files in scope:[ \t]*(.+)$", request)
    paths = set()
    for name in matches[-1].split(",") if matches else ():
        try:
            path = (repo / name.strip(" `\t\r")).resolve()
            if path.is_relative_to(repo) and path != repo:
                paths.add(path)
        except (OSError, ValueError):
            continue
    return paths


def stamps(paths):
    result = {}
    for path in paths:
        try:
            result[path] = path.lstat().st_mtime_ns
        except OSError:
            result[path] = None
    return result


class CodexGuard:
    """One advisory of each kind per write turn. Never change tool permissions."""

    def __init__(self, repo, request):
        self.repo = repo.resolve()
        self.paths = scope(repo, request)
        self.outside = self._outside() if self.paths else None
        self.passed = {}
        self.warned = set()

    def _outside(self):
        """Snapshot dirty paths outside the file list, or all dirty paths for an unscoped turn."""
        try:
            raw = subprocess.check_output(
                ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z",
                 "--no-renames", "--ignore-submodules=all", "--untracked-files=all"],
                cwd=self.repo, stderr=subprocess.DEVNULL, timeout=2, **background_options())
        except (OSError, subprocess.SubprocessError):
            return None
        dirty = {self.repo / os.fsdecode(entry[3:]) for entry in raw.split(b"\0") if entry}
        return stamps(dirty - self.paths)

    def budget(self):
        if not self.paths:
            return ""
        return (f"\nScope budget for this request is {len(self.paths)} named file(s). "
                "Before each write check its target against that list. Reuse each unchanged passing check.")

    def edit(self, changes):
        self.passed.clear()
        for change in changes if self.paths else ():
            name = change.get("path") if isinstance(change, dict) else None
            if isinstance(name, str) and Path(os.path.abspath(self.repo / name)) not in self.paths:
                return self._drift()

    def _drift(self):
        return self._once("scope", "An edit left the declared file list. Inspect your diff, correct only "
                          "your own scope drift and preserve all pre-existing work.")

    def check(self, meta):
        key = meta["check"]
        watch_scope = self.paths and "scope" not in self.warned
        if not watch_scope and ("repeat" in self.warned or not (key or self.passed)):
            return
        outside = self._outside()
        if outside is None:
            self.passed.clear()
            return
        changed = self.outside is not None and outside != self.outside
        self.outside = outside
        if changed:
            self.passed.clear()
            if watch_scope:
                return self._drift()
        if key and meta["passed"]:
            current = stamps(self.paths)
            previous = self.passed.get(key)
            self.passed[key] = current
            if previous == current:
                return self._once("repeat", "That identical check already passed without an intervening edit. "
                                  "Reuse the result and address only uncovered requirements.")
        elif key:
            self.passed.pop(key, None)

    def _once(self, kind, advice):
        if kind not in self.warned:
            self.warned.add(kind)
            return kind, advice


_NUMBERED = re.compile(r"(?m)^[ \t]*(?:[-*] )?(?:\*\*)?(\d+)[.):][ \t]*(.+)$")
_EVIDENCE = re.compile(r"\b(?:passed|verified|tested|observed|asserted|\d+ tests?|exit 0)\b|\w+\.\w{1,8}\b", re.I)
_CLAIM = re.compile(r"(?im)^\s*(?:done[.!]?|completed[.!]?)\s*$|\b(?:implemented|fixed|completed|updated)\b|"
                    r"```done-report")


def _verified_report(text):
    try:
        rows = json.loads(text.split("```done-report", 1)[1].split("```", 1)[0])
    except ValueError:
        return False
    return isinstance(rows, list) and bool(rows) and all(
        isinstance(row, dict) and row.get("pass") is True and isinstance(row.get("evidence"), str)
        and row["evidence"].strip() for row in rows)


class GeminiCheck:
    """Compare the opening checklist with the final answer before closing the ACP turn."""

    def __init__(self, repo, request):
        self.before = stamps(scope(repo, request))
        self.items = set()
        self.text = ""
        self.edited = False
        self.verified = None

    def record_check(self, meta):
        if meta["check"]:
            self.verified = stamps(self.before) if meta["passed"] else False

    def record_edit(self):
        self.edited = True
        if self.verified is not None:
            self.verified = False

    def observe(self, update):
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if isinstance(content, dict) and content.get("type") == "text":
                self.text += str(content.get("text") or "")
        elif kind == "tool_call":
            if not self.items:
                self.items.update(n for n, _ in _NUMBERED.findall(self.text))
            self.text = ""
            if update.get("kind") in ("edit", "delete", "move"):
                self.record_edit()

    def missing(self):
        if not _CLAIM.search(self.text) or re.search(
                r"(?im)^\s*(?:INCOMPLETE|```(?:choices|escalation|spec-update))|\b(?:not completed|blocked)\b", self.text):
            return False
        current = stamps(self.before)
        if self.before and self.before == current:
            return True
        if self.verified is not None and self.verified != current:
            return True
        if not self.before and not self.edited and re.search(r"\b(?:implemented|fixed|updated)\b", self.text, re.I):
            return True
        if "```done-report" in self.text:
            return not _verified_report(self.text)
        if re.search(r"\b(?:unverified|untested|not (?:run|verified|tested)|pending)\b", self.text, re.I):
            return True
        if lines := _NUMBERED.findall(self.text):
            return not self.items <= {n for n, _ in lines} or any(not _EVIDENCE.search(line) for _, line in lines)
        # A verified edit can be reported in prose. Do not spend a turn just to renumber it.
        return not (self.verified == current and (self.before or self.edited) and _EVIDENCE.search(self.text))


def candidate(name: str) -> Profile:
    """Identify the first registered profile for a normalized model ID."""
    for profile in PROFILES:
        if any(fnmatchcase(name, pattern) for pattern in profile.patterns):
            return profile
    return NEUTRAL


def resolve(model: str | None) -> Profile:
    return candidate((model or "").strip().removesuffix("[1m]"))


@dataclass(frozen=True)
class Treatment:
    """One isolated comparison arm. An explicit empty arm always suppresses the live default."""
    id: str
    body: str

    @property
    def text(self) -> str:
        if self.id == self.body == "":
            return ""
        if not self.id or not self.body.strip() or neutral(self.body) != self.body:
            raise ValueError("Invalid isolated treatment")
        return wrapped(self.id, self.body.strip())

    def instructions(self, model: str) -> str:
        name = (model or "").strip().removesuffix("[1m]")
        if self.id and not any(p.id == self.id and any(fnmatchcase(name, pat) for pat in p.patterns) for p in PROFILES):
            raise ValueError("Treatment does not match this model")
        return self.text


def frame(system: str, overlay: str, asking: str) -> str:
    """Rebuild from the workflow on every start, including a provider switch."""
    return "\n\n".join(filter(None, (neutral(system).strip(), overlay))) + asking


def qualified(host: str | None, model: str) -> str:
    """Native events and saved replies may omit the provider prefix or the Claude default."""
    if not model and host == "claude":
        return "claude:default"
    if model and ":" not in model and host in ("codex", "agy", "gemini"):
        return f"{host}:{model}"
    return model


def hook_model(host: str | None, payload: dict) -> str:
    selected = os.environ.get("WIKI_AGENT_MODEL", "")
    if os.environ.get("WIKI_AGENT_MANAGED") == "1" and selected:
        return selected
    model = payload.get("model") or selected
    if not model and host == "codex":
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        try:
            model = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")).get("model")
        except (OSError, ValueError):
            return ""
    return qualified(host, model.strip()) if isinstance(model, str) else ""


_BLOCK = re.compile(r"<!--\s*wiki:model-profile:[^>]*-->.*?<!--\s*/wiki:model-profile(?::[^>]*)?\s*-->", re.S)
_MARKER = re.compile(r"<!--\s*/?wiki:model-profile(?::[^>]*)?\s*-->")


def neutral(text: str) -> str:
    """Drop echoed profiles before clipping any history or handoff."""
    if "wiki:model-profile" not in text:
        return text
    return _MARKER.sub("", _BLOCK.sub("", text))
