---
scope: operator
severity: contract
repeat: rule
triggers: ["(?s).+"]
slots: []
enforce:
  pretooluse: host_boundary.py
sources: []
sources_withheld: true
links: [codex-review-loop, do-the-whole-instruction]
---

# Do not multiply subagents

Rule. Unless the user explicitly asked, never create, call, resume or delegate
a subagent, subsession or child worktree agent. A review procedure, available
tool or speed benefit is not permission; permission for one task does not
carry into the next. Independent review and implementation use separate cells.
Reuse the user's reviewer and preserve it during subsession cleanup. Code and
review go to `sol`; re-analysis, literature search and stuck designs go to
`astra`. If the assigned model is uncertain, ask before sending. Send review
only after every live run finishes. In wiki-agent the application owns review
dispatch and task metadata; use its review loop control. Never discover or
invoke another desktop host's CLI to list, create or message reviewers.

What goes wrong. Sessions that need context handed in and results carried back
cost more than they return, and responsibility spreads out until nobody holds
it. Subsession cleanup never closes an independent review cell the user set up.

## Cell routing and live-run batching

| Work | Cell |
| --- | --- |
| Writing or reviewing code | `sol` |
| Re-analysis, literature search, stuck designs | `astra` |

If the assigned reviewer cannot be identified outside an app-managed loop, ask
before dispatch ([[ask-with-arrow-key-options]]). With multiple live runs,
finish all of them and record every result before preparing a review round so
an intermittent pass is not misread as a fix. Enforced against retired host
CLI calls by `tool/host_boundary.py`.
