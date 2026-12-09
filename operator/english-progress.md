---
scope: operator
severity: landmine
repeat: rule
triggers: ["[\\s\\S]"]
slots: []
enforce:
  pretooluse: english_progress.py
sources: []
sources_withheld: true
links: [ask-with-arrow-key-options, hooks-fail-open]
---

# What the agent writes is English. What the person reads is mirrored

Rule. Tool descriptions, progress reports and chat replies are written in
English, and so is everything else the agent writes for the agent: comments,
docstrings, test names, commit messages, and every document — wiki pages,
`docs/`, plans; only `triggers` keep the person's language, and the person
reads documents through the translation overlay. What a person reads as it
is stays Korean — a hook's refusal, `systemMessage`, UI labels, a pull
request (its prose is the worker's `pr-summary`, written in Korean from the
diff; never a translated spec). Korean
survives in English text only where it names a Korean thing — the glossary
holds that list, and a word the translator refuses to render is exactly a word
this rule may not deny. A host with no mirror is the exception: in an Orca
terminal (`ORCA_TERMINAL_HANDLE` is set) the person reads chat replies,
progress lines and the options of a question exactly as written, so those
are Korean there. Tool descriptions stay English, as the hook holds them.

What goes wrong. Thinking in one language and writing in another costs the
agent accuracy on every turn, and Korean docs are missed by English retrieval.

## The reader boundary

| Reader | Language | Examples |
| --- | --- | --- |
| Agent / mirrored UI | English | Tool descriptions, replies, comments, docstrings, test names, commit messages, `docs/`, wiki pages |
| Person directly (unmirrored) | Korean | Hook refusals, `systemMessage`, UI labels, `pr-summary`, question options in Orca |

Enforced by `tool/english_progress.py` on `Bash`/`Agent`/`Task` descriptions
and `tool/lint.py::korean_prose` on `tool/*.py` comments and docstrings.
Rides on every utterance for the same reason as [[ask-with-arrow-key-options]].
