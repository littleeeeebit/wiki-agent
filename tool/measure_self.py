"""A build session's own measurement, refused (plan 15b, "The build's own measurement is refused").

In a build session (`WIKI_AGENT_ROLE=build`), on Claude and on Codex, a shell call is refused when its text sets
`ONESHOT_MEASURE` (a `VAR=` prefix, `set`, `export`, `setx`, a PowerShell `$env:` assignment or
`SetEnvironmentVariable`, in any case), or when one of its commands is the contract's measuring command: the one
command of `.wiki/measure.json`'s `measure.command` chain that holds `{out}` (`oneshot_measure_plan` keeps it the
last). Both sides are cut into commands and words as `guard` reads them. A program word is compared by its canonical
executable: the recorded tool path for a declared tool, else the file `PATH` or the explicit path resolves to, links
resolved, case ignored. Every other word matches literally, except the one holding `{out}`: it matches any word with
the same text around a non-empty value in its place. The chain's other commands, a build or a setup step, pass.

A command that reaches the script through another runner is not seen; the request (`measure-request`) is the path
the build prompt names, and this catches the direct call."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

VARIABLE = re.compile(
    r"(?:^|[^\w$:])ONESHOT_MEASURE\s*="
    r"|\b(?:set|export|setx)\b[^\n;&|]*?\bONESHOT_MEASURE\b"
    r"|\$env:ONESHOT_MEASURE\s*="
    r"|SetEnvironmentVariable\s*\(\s*['\"]ONESHOT_MEASURE\b", re.I)
SLOT = "wikioutslot7f3a"   # `{out}` while the contract is read as shell words: one plain word, never a real name
REFUSED = ("빌드 세션은 스스로 실측하지 않는다 — {what}. 실측은 서버가 돌린다: 답의 끝에 `measure-request` 블록을 "
           "두면 서버가 이 커밋으로 시험 실측을 돌리고 결과와 로그를 다음 빌드 턴으로 돌려준다.")


def key(name: str) -> str:
    """As `oneshot_profile.tool_key`: `node`, `node.exe` and `NODE.EXE` are one program."""

    return re.sub(r"\.(exe|cmd|bat|ps1|com)$", "", name.lower())


def canonical(word: str, cwd: str, recorded: dict[str, str]) -> str:
    """The executable `word` runs, case folded; `""` when it resolves to nothing."""

    import gpu_job

    if not re.search(r"[\\/]", word):
        found = {key(n): p for n, p in recorded.items() if p}
        if key(word) in found:
            return os.path.normcase(str(Path(found[key(word)]).resolve()))
    path = gpu_job.resolved(word, cwd)
    return os.path.normcase(str(path)) if path else ""


def commands(command: str, dialect: str, cwd: str) -> list[list[str]]:
    """Each command's words in `command`, read as `guard` reads a call."""

    import gpu_job

    payload = {"tool_name": "PowerShell" if dialect == "ps" else "Bash", "tool_input": {"command": command}, "cwd": cwd}
    return [words for words, _ in gpu_job.programs(payload, "claude")[0]]


def same(theirs: list[str], mine: list[str], cwd: str, top: str, recorded: dict[str, str]) -> bool:
    """`mine` (the agent's command) is the contract's measuring command `theirs`."""

    import gpu_job

    mine = gpu_job.unwrapped(mine)
    if len(mine) != len(theirs) or not mine:
        return False
    program = canonical(theirs[0], top, recorded)
    if not program or canonical(mine[0], cwd, recorded) != program:
        return False
    for want, got in zip(theirs[1:], mine[1:]):
        if SLOT in want:
            before, after = want.split(SLOT, 1)
            if not (got.startswith(before) and got.endswith(after) and len(got) > len(before) + len(after)):
                return False
        elif want != got:
            return False
    return True


def measuring(contract: str, top: str, dialect: str) -> list[str] | None:
    """The contract chain's one command that receives `{out}`, as words."""

    return next((w for w in commands(contract.replace("{out}", SLOT), dialect, top) if any(SLOT in x for x in w)),
                None)


def judged(payload: dict, host: str, contract: str | None, top: str, recorded: dict[str, str]) -> str:
    """Why this call is the build's own measurement; `""` when it is not."""

    import guard

    tool, command, dialect = guard.shell_command(payload, host)
    if tool not in guard.SHELL_TOOLS:
        return ""
    text = " ".join(map(str, command)) if isinstance(command, list) else str(command)
    if VARIABLE.search(text):
        return "`ONESHOT_MEASURE` 는 서버가 실측에만 정하는 값이다"
    if not contract or not (theirs := measuring(contract, top, dialect)):
        return ""
    import gpu_job

    for words, dirs in gpu_job.programs(payload, host)[0]:
        if same(theirs, words, dirs[0], top, recorded):
            return "이 명령은 실측 계획(`.wiki/measure.json`)의 실측 명령이다"
    return ""


def verdict(payload: dict, host: str = "claude") -> dict | None:
    """In a build session: a refusal for a call that measures; else `None`."""

    if os.environ.get("WIKI_AGENT_ROLE") != "build":
        return None
    from common import layout
    from guard_grant import task_spec

    found = layout(Path(str(payload.get("cwd") or os.getcwd())).resolve())
    if found is None:
        return None
    top, gitdir, _common, main = found
    try:
        plan = json.loads((top / ".wiki/measure.json").read_text(encoding="utf-8"))
        contract = plan["measure"]["command"] if isinstance(plan.get("measure", {}).get("command"), str) else None
    except (OSError, ValueError, KeyError, AttributeError):
        contract = None
    o = task_spec(top, gitdir, main).get("oneshot") or {}
    recorded = ((o.get("toolpaths") or {}).get("paths") or {}) if isinstance(o, dict) else {}
    why = judged(payload, host, contract, str(top), recorded)
    if not why:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": REFUSED.format(what=why)}}
