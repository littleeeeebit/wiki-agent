---
scope: operator
severity: landmine
repeat: rule
triggers: ["리뷰\\s*루프", "review\\s*loop", "codex.{0,12}(리뷰|보내|돌려)", "라운드\\s*\\d+\\s*(를|을)?\\s*(보내|전송)"]
slots: [live_cmd]
sources: []
sources_withheld: true
links: [pick-up-async-results, ask-with-arrow-key-options, agent-delegation, gate-the-exit-not-the-callers, measure-after-the-last-change, verify-narrow-then-wide, cloud-local-review]
---

# The Codex review loop — the application owns dispatch

Rule. The person starts Review Loop explicitly once per PR through the app.
Publishing a PR or reporting completion never authorizes review. The app
associates the PR, dispatches independent review and records results. Never
edit raw state or contact an external terminal. Review does not authorize
another implementer ([[agent-delegation]]). Check repairs with focused tests
and actual `{live_cmd}` evidence. Follow [[verify-narrow-then-wide]] for
final verification.

The server advances each round after the repair and publication finish.
It resumes interrupted loops on restart. For a stopped task read the recorded
reason. Never prescribe another click per round or save that as a standing
instruction.

Cloud implementations also follow [[cloud-local-review]] for local evidence
and the return of findings to the cloud worker.
