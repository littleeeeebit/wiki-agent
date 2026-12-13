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

Apply the same rule to a queued GPU job. Choose when to collect a command
you deliberately started with `run_in_background`.
