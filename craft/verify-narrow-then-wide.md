---
scope: craft
severity: landmine
repeat: rule
triggers: ["테스트를? (돌|실행)", "pytest", "전체를? 돌리", "다 돌리", "라이브를? (돌|실행)", "회차를? (돌|실행)", "게이트", "검증", "확인해 ?보", "리뷰\\s*루프", "review\\s*loop", "머지\\s*허용"]
slots: []
enforce:
  pretooluse: wide_tests.py
sources: []
sources_withheld: true
links: [diagnose-from-what-ran, pick-up-async-results, do-the-whole-instruction, codex-review-loop, results-stay-off-git]
---

# Measure narrow, go wide once at the end — not everything on every repair

Rule. During implementation and review repairs, run only checks that answer
the changed behavior. One owner runs final verification after `머지 허용`
and before merge; outside a review loop, on the final candidate. A repository
with configured, available hosted CI delegates the full suite there. Private
repositories and repositories without CI use one bounded local final run.
Do not add a local full run to CI, or start CI because a local run failed.
An unknown failure requires diagnosis and a stated reason to widen checks;
it does not authorize a surprise local full suite. Reuse passing evidence for
the same code and conditions. A live scenario stops when it has its answer.

| When | What |
| --- | --- |
| Fixing one judgement | That one test file |
| Closing out a domain | That domain's directory |
| A review round, commit, or push | Only what the change and its shared consumers touch |
| After `머지 허용`, before merge | One final owner: hosted CI or bounded local work |
| CI already requested | Wait or diagnose; never duplicate locally |
| Live-evidence change | Shortest path to the measurement; stop once answered |

What goes wrong. Running the whole gate on every repair wastes hours without
catching anything new. Do not re-run unchanged checks, do not re-run while
waiting for review ([[pick-up-async-results]]), and keep failed/timed-out
attempts recorded rather than erasing them with a retry. Enforced on direct
pytest calls by `tool/wide_tests.py`.
