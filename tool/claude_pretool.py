"""Claude PreToolUse: every wiki check in one process, answering as the separate hooks did together.

Claude used to start one interpreter per check, seven per tool call, and the
starts were most of the time. Here they run in turn in one. The answer is
what Claude made of the separate answers: any `deny` denies, and the
`systemMessage` and `additionalContext` of every check are all kept. Which
denial's reason Claude showed depended on which process finished first; here
it is the first in `MEMBERS`, the order `codex_pretool` already uses.

After them, on a call none of them denied, `gpu_job` adds the machine's load and refuses or queues a GPU job;
a queued call goes back as `updatedInput` in the background.

Before them `command_repair` fixes what it can (`powershell`, a pytest run
piped into a filter); the checks judge the fixed command and it goes back
as `updatedInput`.

`--without a.py,b.py` leaves checks out: `deny.py` where `permissions.deny`
does its job (a per-project install), and whatever a checkout's own old
install still runs (`hook.legacy`).
"""

# First, so the wait on the other imports and on stdin is already being watched, and a credential session's
# deny goes out before the host's limit whatever stalls (`hook_deadline.PRETOOL`).
import hook_deadline
import hook_diagnostics  # noqa: F401
import json
from pathlib import Path
import sys

MEMBERS = ("host_boundary.py", "deny.py", "guard.py", "owner_data.py", "measure_self.py", "oneshot_guard_hook.py",
           "edit_as_diff.py", "memory_words.py",
           "markdown_emphasis.py", "english_progress.py", "background_left.py", "wide_tests.py")


def check(name: str, payload: dict) -> dict | None:
    import importlib

    module = importlib.import_module(name.removesuffix(".py"))
    if name == "edit_as_diff.py":
        return module.verdict(payload, Path(str(payload.get("cwd") or Path.cwd())))
    return module.verdict(payload)


def answers_for(payload, without):
    for name in MEMBERS:
        if name in without:
            continue
        try:
            answer = check(name, payload)
        except Exception as error:  # noqa: BLE001 -- each check passed on its own failure, `craft/hooks-fail-open`
            if name == "oneshot_guard_hook.py":
                continue
            # In a credential session a failed safety check still denies.
            answer = __import__("secrets_held").held_closed(f"`{name}` 검사가 실패했다 ({type(error).__name__})")
        if answer:
            yield answer


def verdict(payload: dict, without: frozenset = frozenset()) -> dict | None:
    from command_repair import refusal, repair

    # The checks judge the command that will run. A repair goes back as `updatedInput` with no
    # decision: Claude still asks, or not, by its own rules for the new command.
    given = payload
    try:
        payload, notes = repair(payload)
    except Exception:  # noqa: BLE001 -- `craft/hooks-fail-open`
        notes = []
    if denied := refusal(payload):
        return denied
    answers = list(answers_for(payload, without))
    denied = [a for a in answers if (a.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"]
    queued = None
    if not denied:
        answers += [{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": n}} for n in notes]
        # Last, on the call every check let through: the load line, and a GPU job refused or queued (`gpu_job`).
        import gpu_job

        if gpu := gpu_job.verdict(payload, "claude"):
            if gpu["hookSpecificOutput"].get("permissionDecision") == "deny":
                return gpu
            queued = gpu["hookSpecificOutput"].pop("updatedInput", None)
            answers.append(gpu)
    if not answers:
        return None
    out = json.loads(json.dumps(denied[0] if denied else {}))
    messages = [a["systemMessage"] for a in answers if a.get("systemMessage")]
    if messages:
        out["systemMessage"] = "\n".join(messages)
    contexts = [c for a in answers if (c := (a.get("hookSpecificOutput") or {}).get("additionalContext"))]
    if contexts:
        out.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})["additionalContext"] = "\n\n".join(contexts)
    if queued is not None:   # a rewrite with no context to carry (the load line unread) still needs its object
        out.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})["updatedInput"] = queued
    elif payload is not given and not denied:
        out["hookSpecificOutput"]["updatedInput"] = payload["tool_input"]
    return out


if __name__ == "__main__":
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        args = sys.argv[1:]
        without = frozenset(n for i, a in enumerate(args[:-1]) if a == "--without" for n in args[i + 1].split(","))
        payload = json.load(sys.stdin)
        answer = verdict(payload, without) if isinstance(payload, dict) else None
        if answer:
            hook_deadline.send(answer)   # once: the deadline's answer never follows it, nor it the deadline's
    except Exception as error:
        print(type(error).__name__, file=sys.stderr)
        __import__("secrets_held").closed_out(error)   # a session carrying a oneshot's secrets runs nothing unchecked
