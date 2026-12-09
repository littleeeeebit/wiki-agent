---
scope: operator
severity: landmine
repeat: rule
triggers: ["백그라운드", "고아", "background", "orphan", "TaskStop"]
slots: []
enforce:
  pretooluse: background_left.py
sources: []
sources_withheld: true
links: [hooks-fail-open, report-without-stopping]
---

# A command its timeout moved to the background is waited on or stopped

Rule. When a command outlives its timeout and the host moves it to the
background, the next step decides it. If its result is still needed, wait for
it or read its output. If it is not, stop it. Never go on to other work and
leave it running unread.

When it is broken. Nobody reads the command, and it keeps the machine busy for
as long as it runs. On 2026-11-25 a build turn's `du` over a uv cache moved to
the background and kept the disk busy unread while the turn continued.

Enforced by `tool/background_left.py` (PreToolUse): while any timeout-moved
command or queued GPU job (`tool/gpu_job.py`) still holds its output open, only
waiting (`Yield`, `Monitor`), reading (`TaskOutput`, `Read`), or stopping
(`TaskStop`) calls are allowed. Commands explicitly started by the agent with
`run_in_background` are left to the agent's judgment.
