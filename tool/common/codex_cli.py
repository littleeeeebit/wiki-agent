"""Build Codex options from the installed CLI's feature catalogue and exec help."""

from dataclasses import dataclass, replace
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

from .host import environment
from .process import background_options


def feature_catalogue(output: str) -> dict[str, tuple[str, bool]]:
    catalogue = {}
    for line in output.splitlines():
        if line.strip():
            match = re.fullmatch(r"\s*([\w.-]+)\s+(.+?)\s+(true|false)\s*", line)
            if not match:
                raise ValueError("Codex 기능 목록을 읽지 못했다")
            catalogue[match[1]] = (match[2], match[3] == "true")
    if not catalogue:
        raise ValueError("Codex 기능 목록이 비어 있다")
    return catalogue


# An always-on boundary tool cannot be isolated by omitting a rejected flag.
_REQUIRED = {"apps", "plugins", "computer_use", "browser_use", "browser_use_external", "browser_use_full_cdp_access",
             "in_app_browser", "request_permissions_tool", "view_image", "hooks", "shell_tool", "unified_exec"}


@dataclass(frozen=True)
class Capabilities:
    catalogue: dict[str, tuple[str, bool]]
    flags: frozenset[str]
    cached: bool = False

    def features(self, action: str, *names: str) -> list[str]:
        args = []
        for name in names:
            stage, enabled = self.catalogue.get(name, ("removed", False))
            if stage != "removed":
                args += [action, name]
            elif action == "--disable" and enabled and name in _REQUIRED:
                raise ValueError(f"Codex 기능을 끌 수 없다: {name}")
        return args

    def disable(self, name: str, legacy: str) -> list[str]:
        if name not in self.catalogue:
            return ["-c", legacy + "=false"]
        return self.features("--disable", name)

    def restricted_tools(self) -> list[str]:
        if not {"shell_tool", "unified_exec"}.intersection(self.catalogue):
            raise ValueError("Codex 셸 차단 기능을 확인할 수 없다")
        return (self.features("--disable", "shell_tool", "unified_exec", "computer_use", "request_permissions_tool",
                              "browser_use", "browser_use_external", "browser_use_full_cdp_access", "in_app_browser",
                              "image_generation", "sleep_tool", "goals")
                + self.disable("view_image", "tools.view_image"))

    def exec_options(self, effort: str, tier: str = "") -> list[str]:
        args = self.features("--disable", "multi_agent", "multi_agent_v2", "memories")
        args += [flag for flag in ("--no-subagents", "--no-read-memories") if flag in self.flags]
        for flag, key, value in (("--web-search", "web_search", "disabled"),
                                 ("--effort", "model_reasoning_effort", effort),
                                 ("--service-tier", "service_tier", tier)):
            if value:
                args += [flag, value] if flag in self.flags else ["-c", key + "=" + json.dumps(value)]
        return args


_cache = {}
_lock = Lock()


def capabilities(command: list[str]) -> Capabilities:
    # A Windows npm shim resolves to [node, script]. Track the entry point, not node.
    path = Path(command[-1]).resolve(strict=True)
    stat = path.stat()
    key = (tuple(command), path, stat.st_mtime_ns, stat.st_size)
    with _lock:
        if key in _cache:
            return _cache[key]
        profile = _discover(command)
        if len(_cache) >= 8:
            del _cache[next(iter(_cache))]
        _cache[key] = replace(profile, cached=True)
        return profile


def _read(command, env, *args):
    result = subprocess.run([*command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=15,
                            env=env, **background_options())
    if result.returncode:
        raise ValueError(f"Codex {' '.join(args)} 실패: {result.stderr[-400:]}")
    return result.stdout


def feature_stages(output: str) -> dict[str, str]:
    return {name: stage for name, (stage, _) in feature_catalogue(output).items()}


def supports_hooks(command: list[str]) -> bool:
    with TemporaryDirectory() as home:
        output = _read(command, environment({"CODEX_HOME": home}), "features", "list")
    return feature_stages(output).get("hooks") not in {None, "removed", "deprecated"}


def _discover(command) -> Capabilities:
    with TemporaryDirectory() as home:
        env = environment({"CODEX_HOME": home})
        catalogue = feature_catalogue(_read(command, env, "features", "list"))
        help_text = _read(command, env, "exec", "--help")
    flags = re.findall(r"^\s*(?:-\w,\s+)?(--[\w-]+)(?=\s|=|$)", help_text, re.M)
    return Capabilities(catalogue, frozenset(flags))


def is_option_error(detail: str) -> bool:
    return bool(re.search(r"^\s*(?:error:\s*)?(?:unknown configuration field|unknown feature flag|"
                          r"unexpected argument|unrecognized (?:option|argument)|unknown (?:option|argument)|"
                          r"invalid value\s+(?:['\x60][^'\x60\n]*['\x60]\s+)?for\s+['\x60]--)", detail, re.I | re.M))


def invalidate():
    with _lock:
        _cache.clear()
