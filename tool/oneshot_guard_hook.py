"""Turn-scoped OneShot feedback. Host safety checks and the server's gates remain independent."""

from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time

import edit_as_diff
import guard
from common import read_record, write_record
from common.file_lock import locked
from common.paths import ONESHOT_WORK, RAW
from common.source_paths import CODE, is_test_path

INDEX = (ONESHOT_WORK or RAW / "oneshot") / "guard"
MAX_BLOCKS = 2


def _index(root: Path) -> Path:
    key = hashlib.sha256(os.path.normcase(root).encode("utf-8")).hexdigest()
    return INDEX / f"{key}.json"


def _relative(root: Path, path: Path) -> str:
    target = path.resolve()
    return target.relative_to(root).as_posix() if target.is_relative_to(root) else ""


def activate(folder: Path, path: Path, stage: str, pins, head: str, token: str):
    """Publish last, withdraw first. Only the server names the lane's record."""
    root = path.resolve()
    file = folder.resolve() / "guard-policy.json"
    index = _index(root)
    if file.is_relative_to(root) or index.resolve().is_relative_to(root):
        return None
    names = {_relative(root, root / p.replace("\\", "/")) for p in pins} if stage == "build" else set()
    file.parent.mkdir(parents=True, exist_ok=True)
    index.parent.mkdir(parents=True, exist_ok=True)
    link = dict(policy=str(file), turn=token)
    with locked(file.with_suffix(".lock")):
        write_record(file, dict(worktree=str(root), stage=stage, pinned_contracts=sorted(names - {""}), turn_head=head,
                                max_stop_blocks=MAX_BLOCKS, stop_block_count=0, turn=token))
        try:
            write_record(index, link)
        except Exception:
            file.unlink(missing_ok=True)
            raise

    def clear():
        if read_record(index) == link:
            index.unlink(missing_ok=True)
            file.unlink(missing_ok=True)

    return clear


def _policy(root, link):
    file = Path(link["policy"])
    if file.name != "guard-policy.json" or not file.is_absolute() or file.resolve().is_relative_to(root):
        return None
    policy = read_record(file)
    if not policy or policy["turn"] != link["turn"] or Path(policy["worktree"]) != root:
        return None
    pins, count, limit = policy["pinned_contracts"], policy["stop_block_count"], policy["max_stop_blocks"]
    if (policy["stage"] in ("tests", "build") and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", policy["turn_head"])
            and isinstance(pins, list) and all(isinstance(p, str) for p in pins)
            and type(count) is int and count >= 0 and type(limit) is int and 0 <= limit <= MAX_BLOCKS):
        return file, policy
    return None


def _active(payload):
    if not payload.get("cwd") or not INDEX.is_dir():
        return None
    cwd = Path(payload["cwd"]).resolve()
    for root in (cwd, *cwd.parents):
        if link := read_record(_index(root)):
            return _policy(root, link)
        if (root / ".git").exists():
            break
    return None


DISABLE = re.compile(
    r"^\s*(?:@(?:Disabled|Ignore|pytest\.mark\.skip|unittest\.skip)\b|"
    r"(?:pytest\.skip|unittest\.skip|it\.skip|test\.skip|describe\.skip|t\.Skip)\s*\()"
)
PINNED = "Pinned contract file is read-only during build; fix production code instead"


def _patch(text):
    headers = list(guard.PATCH.finditer(text))
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        lines = text[header.end():end].splitlines()
        yield (header[2] or header[3]).strip(), [s[1:] for s in lines if s.startswith("+")], ""


def _literal_output(words, command):
    name = words[0].lower()
    if name in ("echo", "write-output"):
        return " ".join(words[1:])
    if name == "printf":
        return "\n".join(words[1:])
    if name in ("set-content", "add-content", "out-file"):
        if isinstance(command, str) and (pipe := re.fullmatch(r"""\s*(['"])(.*?)\1\s*\|[^|;]+""", command, re.S)):
            return pipe[2]
        for i, arg in enumerate(words[:-1]):
            if arg.lower() in ("-value", "-inputobject"):
                return words[i + 1]
        return words[-1]
    if name in ("cat", "tee") and isinstance(command, str) and edit_as_diff.HEREDOC.search(command):
        return "\n".join(command.splitlines()[1:-1])
    return ""


def _shell(payload, cwd):
    _, command, dialect = guard.shell_command(payload)
    start = guard.run_dir(cwd, payload["tool_input"])
    if not start:
        return
    programs = []
    ctx = guard.Ctx(dialect, frozenset({start}), Path.home().as_posix(), "", os.name == "nt", programs=programs)
    effects = guard.derive(command, dialect, ctx)
    writes = {p for kind, p in effects if kind in ("write", "delete")}
    if isinstance(command, str) and any(words[0] == "sed" for words, _ in programs):
        writes.update(Path(start) / p for p in edit_as_diff.in_place(command, Path(start)))
    # shortcut: only attribute literal output with a single producer and target until the shell model tracks data flow.
    text = _literal_output(programs[0][0], command) if len(writes) == len(programs) == 1 else ""
    for target in writes:
        yield target, text.splitlines(), ""


def _edits(tool, given, payload, cwd):
    if tool == "apply_patch":
        yield from _patch(given if isinstance(given, str) else given.get("input") or given.get("patch") or given.get("command", ""))
    elif tool == "Write":
        yield given["file_path"], given.get("content", "").splitlines(), None
    elif tool in ("Edit", "MultiEdit"):
        for edit in given["edits"] if tool == "MultiEdit" else [given]:
            yield given["file_path"], edit.get("new_string", "").splitlines(), edit.get("old_string", "")
    else:
        yield from _shell(payload, cwd)


def _reason(payload):
    tool = payload.get("tool_name", "").removeprefix("functions.")
    if tool not in ("apply_patch", "Edit", "MultiEdit", "Write") and tool not in guard.SHELL_TOOLS:
        return None
    if not (active := _active(payload)):
        return None
    _, policy = active
    root, cwd = Path(policy["worktree"]), Path(payload["cwd"])
    pins = {Path(p) for p in policy["pinned_contracts"]} if policy["stage"] == "build" else set()
    for target, lines, before in _edits(tool, payload["tool_input"], payload, cwd):
        name = _relative(root, cwd / target)
        if not name:
            continue
        if Path(name) in pins:
            return PINNED
        if Path(name).suffix.lower() not in CODE or not is_test_path(name):
            continue
        disabled = [s.strip() for s in lines if DISABLE.match(s)]
        if not disabled:
            continue
        if before is None:
            file = root / name
            before = file.read_text(encoding="utf-8") if file.exists() else ""
        if Counter(disabled) - Counter(s.strip() for s in before.splitlines()):
            return f"{name}: Do not disable tests. Fix the failure instead."
    return None


def verdict(payload: dict) -> dict | None:
    try:
        if reason := _reason(payload):
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": reason}}
    except Exception:
        return None


TEST = re.compile(r"^\s*(?:@Test\b|(?:async\s+)?def\s+test_\w*\s*\()")
EMPTY = re.compile(
    # A same-line try must start in code. Quoted examples and comments are common in tests.
    r"""(?m)^(?:(?:[^'"`/#\n]*\btry[ \t]*\{[^\n]*|[ \t]*)})?"""
    r"[ \t]*catch\b\s*(?:\([^(){}\n]*\)\s*)?\{\s*}"
    r"|^(?P<indent>[ \t]*)except\b[^:\n]*:\s*(?:pass|\.\.\.)[ \t]*(?:#.*)?$(?!\n(?P=indent)[ \t]+\S)"
)
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _diff_reason(diff):
    removed, replacements = [], 0
    for patch in re.split(r"(?m)^diff --git .*\n", diff)[1:]:
        header, *hunks = re.split(r"(?m)(?=^@@ -\d)", patch)
        path = re.search(r"(?m)^(?:--- a/|\+\+\+ b/)([^\t\n]+)", header)
        if not path or Path(name := path[1]).suffix.lower() not in CODE:
            continue
        for hunk in hunks:
            first, *lines = hunk.splitlines()
            old, new = map(int, HUNK.match(first).groups())
            additions = []
            for line in lines:
                if line.startswith("-"):
                    if TEST.match(line[1:]):
                        removed.append(f"{name}:{old}")
                    old += 1
                elif line.startswith("+"):
                    additions.append(line[1:])
                    replacements += bool(TEST.match(line[1:]))
            text = "\n".join(additions)
            if empty := EMPTY.search(text):
                number = new + text.count("\n", 0, empty.start())
                return f"{name}:{number}: Handle the exception instead of silently swallowing it."
    if len(removed) > replacements:
        return f"{removed[0]}: Restore the removed test or provide a replacement."
    return None


def _stop_reason(policy):
    from common.process import background_options

    deadline = time.monotonic() + 3

    def git(*args):
        return subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.quotepath=false", "-c", "core.fsmonitor=false", *args],
            cwd=policy["worktree"], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
            check=True, timeout=deadline - time.monotonic(), **background_options(),
        ).stdout

    status = git("status", "--porcelain", "-z", "-uno", "--no-renames")
    if any(Path(entry[3:]).suffix.lower() in CODE for entry in status.split("\0") if entry):
        return "Commit tracked code and test changes cleanly before ending this turn."
    return _diff_reason(git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                            "--src-prefix=a/", "--dst-prefix=b/", "-U0", policy["turn_head"], "--"))


def stop_verdict(payload: dict) -> dict | None:
    try:
        if payload.get("hook_event_name", "Stop") != "Stop" or not (active := _active(payload)):
            return None
        file, policy = active
        if policy["stage"] != "build" or policy.get("stop_guard_cap_hit"):
            return None
        capped = policy["stop_block_count"] >= policy["max_stop_blocks"]
        if not capped and not (reason := _stop_reason(policy)):
            return None
        # A competing Stop, a release or a new turn wins. Never block without charging this turn.
        with locked(file.with_suffix(".lock")):
            if read_record(file) != policy:
                return None
            if capped:
                write_record(file, {**policy, "stop_guard_cap_hit": True})
                return None
            policy["stop_block_count"] += 1
            write_record(file, policy)
        return {"decision": "block", "reason": reason}
    except Exception:
        return None
