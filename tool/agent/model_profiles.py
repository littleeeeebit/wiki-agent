"""Static behavioral guidance selected by the model actually running the turn."""

from dataclasses import dataclass
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import tomllib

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
