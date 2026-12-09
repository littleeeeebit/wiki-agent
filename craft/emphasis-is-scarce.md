---
scope: craft
severity: landmine
repeat: rule
triggers: ["마크다운", "markdown", "애스터리스크", "강조", "굵게", "\\*\\*", "문서를? (쓰|만들|생성)", "\\.md 문서"]
slots: []
enforce:
  pretooluse: markdown_emphasis.py
sources: []
sources_withheld: true
links: [comments-carry-why, screen-follows-the-purpose]
---

# Emphasis only works while it is scarce

Rule. One or two bolds per Markdown document, used only where the text reads
wrong without them. Never on a paragraph label, a command, a path, an
identifier or a status name — labels stay plain, the rest take backticks.

When it is broken. Emphasis turns into noise. Bold claims that a phrase
outranks the ones around it, and when that claim appears everywhere the reader
stops seeing emphasis at all.

Enforced mechanically by `tool/markdown_emphasis.py` (PreToolUse) and
`lint.loud_emphasis` / `repo_lint` (file-level): two or more bolds in one
paragraph, a bold run holding a line break, a bolded paragraph label, and over
15% of prose lines (when a document has at least four bolds and eight prose
lines). Outside fences, tables and front matter.

What neither check judges is taste — whether a phrase deserves emphasis. Reach
for headings, tables, backticks, or a rewritten sentence instead
(`skills/write-markdown`). Emphasis in code comments belongs to
[[comments-carry-why]], and visual hierarchy on screen to
[[screen-follows-the-purpose]].
