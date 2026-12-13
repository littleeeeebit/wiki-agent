---
scope: craft
severity: landmine
repeat: rule
triggers: ["원인", "왜 (깨|실패|안 되|안 돌)", "진단", "디버깅|디버그", "회귀|regression", "갑자기", "되던 게", "이상하다"]
slots: []
sources: []
sources_withheld: true
links: [hooks-fail-open, run-inside-this-session, ask-with-arrow-key-options, verify-narrow-then-wide, error-names-the-symptom-site]
---

# Ask what actually ran, first

Rule. When something breaks, query what actually executed before guessing at
the cause. Which image came up, which setting was read, which process
answered. Without that query, do not form a hypothesis. Having formed one, do
not state it as a conclusion or act on it until it is confirmed.

What goes wrong. **The hypothesis drives an action, and the action does damage.**
Timing coincidence and pre-warned risks look like evidence but are not; writing
a guess as a conclusion drives destructive next steps (such as `wsl --shutdown`
stopping every container on the machine).

## Read-only queries to run first

| Suspected | Instead of guessing |
| --- | --- |
| Which image or container came up | `docker events` · `docker inspect` (check `com.docker.compose.project.working_dir` label) · `docker ps -a` |
| Which setting was read | Print **the value the process read**, not the config file |
| Which process holds that port | `CommandLine`, not the process name ([[run-inside-this-session]]) |
| Which code ran | Log once at that spot and revert it |
| What failed | Save the **whole output** to a file, never a truncated summary |

Deciding the cause of a red without confirming it is the same failure as
trusting a green without confirming it ([[hooks-fail-open]]). The trigger fires
only when the user says something broke; the real habit starts the moment a
hypothesis forms ([[ask-with-arrow-key-options]]), and an `X_missing` name is a
symptom site, not a cause ([[error-names-the-symptom-site]]).
