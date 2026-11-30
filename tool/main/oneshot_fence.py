"""An answer's top-level fenced blocks, read as Markdown reads them (plan 15b).

A fence inside another fence is that fence's text: an example of a block quoted in a four-backtick fence opens
nothing. The trial's request and a build turn's closing check read blocks through this one reader.
"""

from __future__ import annotations

import re

# An opening or closing fence line: up to three spaces, three or more backticks or tildes, an info word.
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*([^`\s]*)[^`\n]*?\r?$")


def blocks(text: str) -> list[tuple[str, bool]]:
    """Each top-level fenced block's info word and whether its closing fence came."""

    found: list[list] = []
    inside = ""
    for line in (text or "").split("\n"):
        m = FENCE.match(line)
        if not inside:
            if m:
                inside = m.group(1)
                found.append([m.group(2), False])
        # It closes on the same character, at least as long, with nothing after it.
        elif m and m.group(1)[0] == inside[0] and len(m.group(1)) >= len(inside) and not line.strip()[len(
                m.group(1)):]:
            inside = ""
            found[-1][1] = True
    return [(name, closed) for name, closed in found]


def closed(text: str, name: str) -> bool:
    """`text` has a top-level `name` block that its closing fence ends."""

    return any(info == name and done for info, done in blocks(text))


def opens(text: str, names: set[str]) -> bool:
    """`text` opens a top-level block named one of `names`, closed yet or not."""

    return any(info in names for info, _ in blocks(text))


if __name__ == "__main__":
    assert closed("x\n```measure-request\n\n```\n", "measure-request")
    assert closed("```measure-request\r\n\r\n```\r\n", "measure-request")
    assert not closed("````md\n```measure-request\n```\n````\n", "measure-request")
    assert not opens("````\n```done-report\n````", {"done-report"})
    assert opens("```done-report\n{", {"done-report"})
