"""An answer's top-level fenced blocks, read as Markdown reads them (plan 15b).

A fence inside another fence is that fence's text: an example of a block quoted in a four-backtick fence opens
nothing. The trial's request and a build turn's closing check read blocks through this one reader.
"""

from __future__ import annotations

import re

# A fence line at the start of a line, as `specs.blocks` reads a named block: three or more backticks with an info
# string free of backticks, or three or more tildes with any. An indented fence (under a list item, or an
# indented code block) is never a top-level one.
FENCE = re.compile(r"^(`{3,})[ \t]*([^`\s]*)[^`\n]*?\r?$|^(~{3,})[ \t]*(\S*).*?\r?$")


def blocks(text: str) -> list[tuple[str, bool]]:
    """Each top-level fenced block's info word and whether its closing fence came. A named block is one
    `specs.blocks` would read: opened by exactly three backticks and its name, closed by exactly three."""

    found: list[list] = []
    inside = ""
    for line in (text or "").split("\n"):
        m = FENCE.match(line)
        fence = m and (m.group(1) or m.group(3))
        if not inside:
            if m:
                inside = fence
                found.append([(m.group(2) or m.group(4)) if fence == "```" else "", False])
        # It closes on the same character, at least as long, with nothing after it; a named block on `` ``` ``.
        elif fence and fence[0] == inside[0] and len(fence) >= len(inside) and not line.rstrip()[len(fence):] and (
                not found[-1][0] or fence == "```"):
            inside = ""
            found[-1][1] = True
    return [(name, closed) for name, closed in found]


def closed(text: str, name: str) -> bool:
    """`text` has a top-level `name` block that its closing fence ends."""

    return any(info == name and done for info, done in blocks(text))


def ends(text: str, names: set[str]) -> bool:
    """`text` has a whole top-level block named one of `names`: the turn's closing answer, read as the stage
    reads it (an opener with no closing fence closes nothing)."""

    return any(info in names and done for info, done in blocks(text))


if __name__ == "__main__":
    assert closed("x\n```measure-request\n\n```\n", "measure-request")
    assert closed("```measure-request\r\n\r\n```\r\n", "measure-request")
    assert not closed("````md\n```measure-request\n```\n````\n", "measure-request")
    assert not closed("~~~ ```md\n```measure-request\n```\n~~~\n", "measure-request")   # backticks in its info
    assert not closed("- send:\n  ```measure-request\n  ```\n", "measure-request")   # under a list item
    assert not ends("  ```done-report\n  {}\n  ```\n", {"done-report"})   # `specs.blocks` reads no indented one
    assert not ends("```done-report\n{", {"done-report"})   # never closed
    assert ends("```done-report\n{}\n```", {"done-report"})
