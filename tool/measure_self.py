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

# Where the shell itself assigns, read on the statement's code alone (`code`: quoted text and comments blanked), so
# a search for the name (`grep "ONESHOT_MEASURE=" x`), an argument (`echo ONESHOT_MEASURE=1`) or a comment is no
# assignment: a `NAME=` prefix at a command's start, a PowerShell `$env:` assignment, the .NET setter called in code.
# A setter program's own argument (`export`, `set`, `setx`, `env`, …) is read off the parsed words; a nested shell's
# command text again.
ASSIGN = re.compile(r"(?:^|[;&|(){}\n`]|\b(?:then|do|else|elif|if|while|until|time)\s|!\s)\s*"
                    r"(?:[A-Za-z_]\w*=\S*\s+)*ONESHOT_MEASURE="
                    # PowerShell: `$env:` and `${env:}` with every assignment operator
                    r"|\$(?:env:ONESHOT_MEASURE\b|\{env:ONESHOT_MEASURE\})\s*(?:[-+*/%]|\?\?)?=(?!=)", re.I)
# The `env:` drive's item cmdlets, judged on their parsed words: a quoted path is still the path, and a command
# that only prints the words (`Write-Output Set-Item env:…`) is not the cmdlet.
ITEMS = {"set-item", "new-item", "set-content", "add-content", "clear-item", "remove-item", "copy-item",
         "move-item", "rename-item", "si", "ni", "sc", "ac", "cli", "ri", "del", "erase", "rm", "rd", "cpi",
         "copy", "cp", "mi", "move", "mv", "rni", "ren"}
DRIVE = re.compile(r"env:[\\/]?ONESHOT_MEASURE", re.I)
ROOT = re.compile(r"env:[\\/]?", re.I)
TARGETS = ("-path", "-literalpath", "-pspath", "-destination")   # where an item cmdlet writes
# The item cmdlets' parameters that take a value; any other is a switch (`-Force`, `-WhatIf`, `-Verbose`, …).
VALUED = (*TARGETS, "-lp", "-name", "-value", "-itemtype", "-type", "-newname", "-filter", "-include", "-exclude",
          "-credential", "-encoding", "-stream", "-delimiter", "-erroraction", "-ea", "-warningaction", "-wa",
          "-informationaction", "-infa", "-errorvariable", "-ev", "-warningvariable", "-wv", "-informationvariable",
          "-iv", "-outvariable", "-ov", "-outbuffer", "-ob", "-pipelinevariable", "-pv")


def bound(param: str) -> str:
    """The value-taking parameter `param` names, by its full name, alias or unique prefix; `""` for a switch."""

    if param in VALUED:
        return "-literalpath" if param == "-lp" else param
    hits = {p for p in VALUED if p.startswith(param)}
    return hits.pop() if len(hits) == 1 else ""


ARG = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"`]|`.)*\"|,|[^\s,'\"]+", re.S)


def arguments(statement: str) -> list[dict]:
    """One PowerShell statement's words as its parser binds them, read off the source so each token keeps its own
    quoting: each argument's elements, split only at its unquoted commas (`a, 'b,c'` is two elements, the second
    one name), and whether it is an unquoted `-parameter`."""

    args: list[dict] = []
    last, joining = None, False
    for m in ARG.finditer(statement):
        tok, apart = m.group(), last is None or m.start() > last
        last = m.end()
        if tok == ",":
            if args:
                args[-1]["items"].append("")
                joining = True
            continue
        text = tok[1:-1] if tok[0] in "'\"" else tok
        if args and (joining or not apart):
            args[-1]["items"][-1] += text
        else:
            args.append({"items": [text], "param": tok.startswith("-") and len(tok) > 1})
        joining = False
    return args


def targets(args: list[dict]) -> tuple[list[str], list[str]]:
    """An item cmdlet's bound target paths and `-Name` values: the named paths, or else its first positional
    argument (`Set-Item env:X v`); a positional after a named path binds to the value, never the path."""

    named, positional, names, i = [], [], [], 0
    while i < len(args):
        a = args[i]
        if a["param"]:
            param, colon, attached = a["items"][0].partition(":")
            if not (full := bound(param.lower())):
                i += 1   # a switch, `-Force:$true` included
                continue
            value = [attached, *a["items"][1:]] if colon else (args[i + 1]["items"] if i + 1 < len(args) else [])
            i += 1 if colon else 2
            if full in TARGETS:
                named += value
            elif full == "-name":
                names += value
            continue
        positional.append(a["items"])
        i += 1
    return (named or (positional[0] if positional else [])), names


def statements(text: str) -> list[str]:
    """`text`'s statements, split at its unquoted `;`, `|`, `&`, line ends and the edges of a script block or a
    subexpression (`{ … }`, `$( … )`), comments left out."""

    plain = TOKENS.sub(lambda m: m.group() if m.group(2) else " " * len(m.group()), text)
    shown, parts, start = code(text), [], 0
    for i, ch in enumerate(shown):
        if ch in ";|&\n{}()":
            parts.append(plain[start:i])
            start = i + 1
    return [*parts, plain[start:]]


def writes_drive(text: str) -> bool:
    """A statement of `text` runs an item cmdlet that writes `env:ONESHOT_MEASURE`: as one of its bound paths, or
    as a `-Name` under the `env:` drive."""

    for statement in statements(text):
        if not (args := arguments(statement)) or args[0]["param"] or len(args[0]["items"]) != 1:
            continue
        if args[0]["items"][0].lower().rsplit("\\", 1)[-1] not in ITEMS:
            continue
        paths, names = targets(args[1:])
        if any(DRIVE.fullmatch(p) for p in paths) or (
                "ONESHOT_MEASURE" in {n.upper() for n in names} and any(ROOT.fullmatch(p) for p in paths)):
            return True
    return False


SETTER = re.compile(r"SetEnvironmentVariable\s*\(\s*['\"]ONESHOT_MEASURE['\"]", re.I)
# Read left to right, so a quote inside a comment or a `#` inside a quote is what the shell takes it for: a
# PowerShell block comment, a quoted text, or a line comment.
TOKENS = re.compile(r"(<#.*?#>)|('[^']*'|\"(?:[^\"\\`]|[\\`].)*\")|((?:^|(?<=\s))#[^\n]*)", re.S)
SETS = {"export", "set", "setx", "env", "declare", "typeset", "readonly", "local"}
SHELLS = {"bash", "sh", "zsh", "dash", "pwsh", "powershell", "cmd"}
NAMED = re.compile(r"ONESHOT_MEASURE(?:=|$)", re.I)
SLOT = "wikioutslot7f3a"   # `{out}` while the contract is read as shell words: one plain word, never a real name
REFUSED = ("빌드 세션은 스스로 실측하지 않는다 — {what}. 실측은 서버가 돌린다: 답의 끝에 `measure-request` 블록을 "
           "두면 서버가 이 커밋으로 시험 실측을 돌리고 결과와 로그를 다음 빌드 턴으로 돌려준다.")


def key(name: str) -> str:
    """As `oneshot_profile.tool_key`: `node`, `node.exe` and `NODE.EXE` are one program."""

    return re.sub(r"\.(exe|cmd|bat|ps1|com)$", "", name.lower())


def canonical(word: str, cwd: str, recorded: dict[str, str], tree: str | None = None) -> str:
    """The executable `word` runs, case folded; `""` when it resolves to nothing. With `tree`, as the server
    renders the contract (`oneshot_build.run_as`): a declared tool's recorded path, else a file inside the worktree,
    else what `PATH` finds. Without it, as the shell starts the agent's word: its own path, or `PATH`."""

    import gpu_job

    if not re.search(r"[\\/]", word):
        found = {key(n): p for n, p in recorded.items() if p}
        if key(word) in found:
            return os.path.normcase(str(Path(found[key(word)]).resolve()))
    if tree is not None and word:
        file = (Path(tree) / word).resolve()
        if file.is_relative_to(Path(tree).resolve()) and file.is_file():
            return os.path.normcase(str(file))
    path = gpu_job.resolved(word, cwd)
    return os.path.normcase(str(path)) if path else ""


def code(text: str) -> str:
    """`text` at its own length with quoted text turned to `\\1` and comments to `\\0`: what the shell runs as
    code keeps its place."""

    return TOKENS.sub(lambda m: ("\1" if m.group(2) else "\0") * len(m.group()), text)


def assigns(text: str) -> bool:
    """`text`, one shell's command text, assigns `ONESHOT_MEASURE` in its own code."""

    shown = code(text)
    return bool(ASSIGN.search(shown)) or any(shown[m.start()] not in "\0\1" for m in SETTER.finditer(text))


def sets(text: str, found: list[list[str]]) -> bool:
    """The call assigns `ONESHOT_MEASURE`, at a place the shell or a setter program assigns it."""

    import gpu_job

    if assigns(text) or writes_drive(text):   # an item cmdlet is read off the source, each token's quoting kept
        return True
    for words in found:
        name = gpu_job.name(words[0])
        if name in SETS and any(NAMED.match(w) for w in words[1:]):
            return True
        if name in SHELLS and any(assigns(w) or writes_drive(w) for w in words[1:]):
            return True
    return False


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
    program = canonical(theirs[0], top, recorded, tree=top)   # as the server renders it; the agent's as its shell
    if not program or canonical(mine[0], cwd, {}) != program:   # starts it: its own path, or `PATH`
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
    import gpu_job

    text = " ".join(map(str, command)) if isinstance(command, list) else str(command)
    found = gpu_job.programs(payload, host)[0]
    if sets(text, [words for words, _ in found]):
        return "`ONESHOT_MEASURE` 는 서버가 실측에만 정하는 값이다"
    # The contract is read as the server's gate runs it: PowerShell on Windows (`specs.gate`), whatever the caller's.
    if not contract or not (theirs := measuring(contract, top, "ps" if os.name == "nt" else dialect)):
        return ""
    for words, dirs in found:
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
