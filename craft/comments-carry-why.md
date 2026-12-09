---
scope: craft
severity: contract
repeat: rule
triggers: ["주석", "docstring", "독스트링", "line ?length", "줄 ?길이", "리팩터|리팩토링"]
slots: []
sources: []
sources_withheld: true
links: [diagnose-from-what-ran, do-the-whole-instruction]
---

# Comments carry the why, not the history

Rule. Comments and docstrings hold only what cannot be learned by reading the
code — why this structure, what was deliberately not done, which external
constraint forced this shape. What the code already says is fixed with a name
and a structure, not with a comment. Dates, PR numbers, branch names and
worklogs go to `.wiki/decisions/` and to commits. A test inverts this: its
comment says what broke, how, and how the test holds that ground. Fixing the
code and its comment is one change, and a cause goes into a comment only once
it is confirmed. And lines break at meaning — at a sentence, clause or phrase
boundary, never leaving `the`, `of`, `and`, `to` or `is` stranded at a line's
end. A length limit exists to make reading easier; it is not a number to hit.

What goes wrong. Removing why leads someone to undo the decision; keeping
worklogs leaves stale comments after the code moves.

## What stays and what goes

| Keep | Remove or move |
| --- | --- |
| Design intent and counter-intuitive constraints | Sentences restating the code |
| External system behaviour and `ponytail:` deferrals | Dates, PR numbers, branch names, worklogs |
| In tests: what broke, how, and what this pins | Unconfirmed guesses ([[diagnose-from-what-ran]]) |

Break lines at phrase boundaries (do not pad a line to wrap), use a blank
comment line between points, and update comments in the same change as code
([[do-the-whole-instruction]]). Span breaks (`broken_wraps`) are checked by
`tool/lint.py`; whether a comment restates code stays judgment, just as
emphasis taste sits beside mechanical checks in [[emphasis-is-scarce]].
