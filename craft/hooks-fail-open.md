---
scope: craft
severity: landmine
repeat: rule
triggers: ["훅", "hook", "cp949", "UnicodeEncodeError", "UnicodeDecodeError", "인코딩", "settings\\.json", "주입", "안 (뜨|붙|실)"]
slots: []
sources: []
sources_withheld: true
links: [english-progress, diagnose-from-what-ran, memory-stays-neutral]
---

# A hook never stops the session, whatever happens

Rule. A hook script turns every exception into a pass at its entry point, and
pins the encoding of `stdin` and `stdout` to UTF-8 itself. Whatever the
environment hands it, a hook failing must not make that session unusable.
Pinning the encoding covers every `tool/*.py` with a pipe on stdout, not only
hooks; the entry-point guard is for hooks alone — a CLI lets the traceback
out. The guard writes the exception's type name to stderr and nothing else,
and returns 0. Reading a child's output takes
`encoding="utf-8", errors="replace"`. After updating the hub, run
`apply --check` for both agents in that repository — and a green wiring check
is not evidence the host ran the event, so a direct invocation and a real
event are confirmed and recorded as different things.

What goes wrong. A hook that fails or dies on cp949 disappears quietly. Worse
than automation not running is
**it not running while everyone believes it did** — the same failure as
[[diagnose-from-what-ran]].

## Key boundaries

- Write only the exception type name to stderr (never localized text that could
  itself hit `UnicodeEncodeError`) and exit 0; with `stdin` unpinned, a hook
  silently fails to match triggers without even a traceback.
- `subprocess.run(..., capture_output=True, text=True)` without
  `encoding="utf-8", errors="replace"` kills the reader thread on cp949 and
  surfaces later as `run.stdout` being `None`.
- Enforced by `tool/lint.py` (`fragile_tools`, `fragile_io`,
  `missing_hook_guards`, `wiring_drift`). `apply --check` confirms settings
  wiring; real host event delivery and Codex `/hooks` trust must still be
  confirmed separately (`trajectory.jsonl` and `hook_diagnostics.py` do not
  prove an event fired).
