---
scope: craft
severity: landmine
repeat: rule
triggers: ["이어서 (하|진행)", "계속 (하|진행)", "이어서 하고 있는가", "진행중인가", "돌고 있는가", "하겠습니다", "Stop 훅", "stop hook"]
slots: []
sources: []
sources_withheld: true
links: [do-the-whole-instruction, hooks-fail-open, pick-up-async-results]
---

# Having written that it will continue, continue in that response

Rule. A turn that says it will do something right now, in this response, does
not end without a tool call. If user input is genuinely needed, ask in one
line what is needed and end there. Do not leave the promise and stop.

What goes wrong. **Work believed to be running is worse than work not run.**
The user ends up making that judgement, and the automation is worth nothing.

Enforced by `tool/declared_continuation.py` (Stop hook) for narrow promises
with no tool call and no trailing question; keep-alive `ok` replies pass
([[compact-before-idle]]). A turn that waits must state what it is waiting on,
how long it takes, and what happens when it lands (`pick-up-async-results`).
