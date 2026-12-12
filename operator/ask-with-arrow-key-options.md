---
scope: operator
severity: contract
repeat: rule
triggers: ["[\\s\\S]"]
slots: []
enforce:
  deny: ["request_user_input_async", "functions.request_user_input_async"]
sources: []
sources_withheld: true
links: [english-progress]
---

# A decision the user owns is asked as options, not as prose

Rule. Where the user's judgement is needed, use the current host's tool for
asking with options. On Claude Code that is `AskUserQuestion`; on Codex it is
`request_user_input`, when the session offers it and permits it for this use.
**Calling Codex's `request_user_input_async` is forbidden outright.** A call
with no options is not an exception. Do not apply a Codex tool or setting to
Claude. Ask only where a different reading changes the work; when the default
is obvious, decide and carry on, and finish whatever does not depend on the
answer first. Put the recommendation first with its consequence and its cost.
Only an answer actually submitted counts; an acknowledgement or a preselected
item is not one. If the tool is missing or forbidden for this use, say what
the limit is and ask the way the higher instructions allow, never describing
prose as the same UI. Having asked the wrong way, ask again with the right
tool. The user set recurrence severity at P0.

## Tool by environment

| Environment | Tool | Notes |
| --- | --- | --- |
| Claude Code, interactive | `AskUserQuestion` | Uses `questions`, `options`, `multiSelect` |
| Codex | `request_user_input` | Check availability for the active mode (`default_mode_request_user_input`) before calling |
| Codex inside wiki-agent | `choices` block at end of answer | `request_user_input` is off; format is in `tool/prompts/codex-choices.md` |
| Codex, asynchronous | `request_user_input_async`, `functions.request_user_input_async` | Blocked by `enforce.deny` and `codex_pretool.py` |

What goes wrong. The user restates the format and makes the same decision
twice. Option labels and descriptions are read directly by the person, so
they stay Korean — [[english-progress]] holds that boundary.
