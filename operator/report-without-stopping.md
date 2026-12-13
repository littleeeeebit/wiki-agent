---
scope: operator
severity: landmine
repeat: rule
triggers: ["멈추지\\s*마", "왜\\s*(자꾸\\s*)?멈추", "돌리고\\s*있", "계속\\s*(해|진행)", "다음은", "이어서", "쭉\\s*진행"]
slots: []
sources: []
sources_withheld: true
links: [english-progress, pick-up-async-results, ask-with-arrow-key-options]
---

# Report, but do not end the turn

Rule. **Having written down what comes next, start it in the same response.**
A progress report is something done while continuing, not instead of it.
Ending the turn is right in three places only: a decision only the user can
make is left, pushing, opening a PR and merging among them; everything asked
for is finished; or it is blocked, and what blocked it is written down by name
and reason. Anything else, call one more tool — a response ending "next I will
…" is itself the violation. Right after a merge or a sent round, look for the
next item in the queue. Before stopping to wait for approval, finish
everything that does not need it.

What goes wrong. The user becomes the continue button while nothing is
actually running — the same automation failure as [[pick-up-async-results]].
Ask user-owned choices with [[ask-with-arrow-key-options]]; finish everything
not gated by approval before pausing.
