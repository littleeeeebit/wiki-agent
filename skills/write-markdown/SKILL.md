---
name: write-markdown
description: >-
  Write or revise a Markdown document so its formatting carries meaning instead
  of decorating it — emphasis used sparingly, structure doing the work, code
  spans for anything literal. Use before creating or rewriting any `.md` file,
  and when the user says "마크다운", "강조", "애스터리스크", "굵게", "문서 다듬어",
  or says a document reads strangely.
---

# Writing a Markdown document

Mechanical constraints (paragraph bold counts, line breaks in bold, bolded
labels, >15% ratio) are enforced by `craft/emphasis-is-scarce`
(`tool/markdown_emphasis.py`, `lint.loud_emphasis`). This skill covers the
formatting judgement.

## Before writing

| Kind | Structure |
| --- | --- |
| Rule or decision | Rule sentence first, then why, then what breaks |
| Procedure | Numbered steps, one action each |
| Reference | Tables and lists; prose only where a table would lie |
| Explanation | Connected paragraphs; resist bulleting an argument |

## While writing

Reach for structure before emphasis:

- Use headings instead of bolded lead-ins, and tables instead of bolded field
  names.
- Use backticks for literals (`--ff-only`, paths, identifiers, status values),
  not bold.
- Rewrite a weak sentence rather than bolding a clause to make it land.
- Keep italics for a term being introduced or a word used as a word, not as a
  weaker bold.

## Before saving

1. Count the bolds: cut until each survivor would make the sentence read wrong
   if plain.
2. Verify every literal is in backticks and the headings alone read as an
   outline.
