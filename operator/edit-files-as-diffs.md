---
scope: operator
severity: contract
repeat: rule
triggers: ["edit\\s*(만|diff)", "diff\\s*(로|형태|방식)", "ran\\s*(형식|으로)\\s*(수정|하지|작성)", "스크립트로\\s*(수정|고쳐|바꾸)", "sed\\s+-i", "here-?string"]
slots: []
enforce:
  deny:
    - "Bash(perl -pi*)"
    - "Bash(perl -i*)"
    - "Bash(perl -0pi*)"
    - "Bash(dos2unix*)"
    - "Bash(unix2dos*)"
  pretooluse: edit_as_diff.py
sources: []
sources_withheld: true
links: [destructive-git-guards, command-guide]
---

# Edit files as diffs — do not rewrite them with a script

Rule. A file git tracks is changed by pairing the text to replace with what
replaces it. Writing the whole thing is for a new file only. No shell
redirection, no here-strings, no `sed -i` on one or two files, and no one-line
script that reads a file, substitutes and writes it back. One `sed -i` that
applies the same substitution to three or more files is the batch Edit cannot
do, and is fine. A file git does not track — a log, a generated file, an
ignored path, scratch, memory — has no diff to lose and is written however is
convenient.

What goes wrong. Rewriting a whole file hides what changed in the diff, flips
encoding and line endings silently, and succeeds quietly even when the target
text did not match.

Enforced at layer 1 (`enforce.deny` for `perl -i`, `dos2unix`, `unix2dos`) and
layer 4 (`tool/edit_as_diff.py` on existing tracked targets). Prose still holds
indirect script rewrites that the hook lets through to avoid false positives.
For irreversible git rollbacks, see [[destructive-git-guards]].
