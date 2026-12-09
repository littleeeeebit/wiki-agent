---
scope: operator
severity: contract
repeat: rule
triggers: ["라이브 (확인|테스트|회차)", "화면(에서|에|을)? ?(확인|봐|보이|나오)", "재빌드", "새로고침", "(또|아직도) (실패|안 ?[되돼]|그렇게)", "직접 (확인|눌러|해 ?봐)", "이렇게 나(온|왔)"]
slots: []
sources: []
links: [run-inside-this-session, diagnose-from-what-ran, verify-narrow-then-wide]
---

# Handing over a screen starts with naming the build

Rule. **Before** asking the user to check something, write one line giving the
branch and commit of the build that is up. If the frontend is served
separately, name that bundle too. The request only works if the user can read
that line and decide for themselves that this is the thing they meant to look
at. Attach the same line to the failure report that comes back, so the run is
recorded against a build. Read that line off the server after starting it —
never from memory, and never from a `git` query, which is not guaranteed to be
what the server serves. Write `launcher_worktree` too; `unknown` means the
launcher did not say, not that the worktree is clean.

What goes wrong. **A run the user paid for gets thrown away.** Without the
serving commit and `launcher_worktree` read off the live server, manual
evidence cannot be tied to code — the [[diagnose-from-what-ran]] failure on
the most expensive step. How the server starts lives in
[[run-inside-this-session]].
