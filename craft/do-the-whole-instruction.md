---
scope: craft
severity: contract
repeat: rule
triggers:
  - "머지했다"
  - "머지 완료"
  - "merge 완료"
  - "브랜치.{0,6}정리"
  - "브랜치를 (모두|전부)?\\s*지워"
  - "복귀하고"
  - "잔여물"
  - '(그리고|또한|그 ?다음|아울러)[ ,]{0,2}[^\n?!]{0,80}(\?|해라|해줘|하라|알려줘|어떻게 생각)'
slots: []
sources: []
sources_withheld: true
links: [after-merge-cleanup, declared-continuation, comments-carry-why]
---

# Do the whole instruction — do not make them ask for the rest

Rule. When an instruction has several items, do all of them. If one is
blocked, finish the others and name what was blocked and why. Never narrow the
scope quietly. A sentence that opens a second thing with `그리고`, `또한` or
`그 다음` is several items too; a task and a question in one utterance are both
finished in that turn, the answer in one line first when the task is long.
Stopping is right only for a judgement the user owns, an action that is hard
to reverse or goes outward (push, merge, deploy, delete), or a place where any
assumption is unsafe; anything else continues, saying what was assumed. If
there is something to ask, ask it in that turn, as options — never write that
you will ask and then not ask.

What goes wrong. Stopping halfway or replacing progress with a report doubles
round trips and forces the user to inspect what got left out.

Only three boundaries justify stopping: a user-owned judgement
([[ask-with-arrow-key-options]]), an irreversible or outward action (push,
merge, deploy, delete), or an unsafe assumption. Running gates, reading logs,
and updating comments ([[comments-carry-why]]) are yours to finish. Enforced on
empty-tool promise turns by `tool/declared_continuation.py`.
