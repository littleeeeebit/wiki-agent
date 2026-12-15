"""`.wiki/adapter.toml` as its writers make it: `[slots]` written, every other table kept as it was."""

from __future__ import annotations

import json
import tomllib


def adapter_text(slots: dict[str, str], old: str = "") -> str:
    """The adapter with `slots` as its `[slots]`. Given the file it replaces (`old`), only that table's lines
    change: every other table, `[release]` among them, stays as it was written. Refused when it would not."""

    # A JSON string is a TOML basic string, escapes and all.
    rows = [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in slots.items()]
    if not old.strip():
        return "\n".join(['agents = ["claude", "codex"]', "", "[slots]", *rows]) + "\n"
    # Every line keeps its own ending; the new ones take the file's first.
    lines = old.splitlines(keepends=True)
    bare = [line.rstrip("\r\n") for line in lines]
    nl = next((line[len(b):] for line, b in zip(lines, bare) if line != b), "\n")
    start = next((i for i, b in enumerate(bare) if b.strip() == "[slots]"), len(lines))
    end = next((i for i in range(start + 1, len(lines)) if bare[i].lstrip().startswith("[")), len(lines))
    # Only the table's assignments go. Its comments and blank lines stay, after the new rows, so a comment that
    # heads the next table stays above it.
    kept = [lines[i] for i in range(start + 1, end) if not bare[i].strip() or bare[i].lstrip().startswith("#")]
    head = lines[:start]
    if start == len(lines) and head:   # a file with no `[slots]` gets one at its end, a blank line before it
        head[-1] += "" if head[-1] != bare[-1] else nl
        head += [nl] if bare[-1].strip() else []
    text = "".join(head + [f"[slots]{nl}", *(row + nl for row in rows), *kept, *lines[end:]])
    if end == len(lines) and not old.endswith("\n") and text.endswith(nl):   # no last newline before, none after
        text = text[:-len(nl)]
    before, after = tomllib.loads(old), tomllib.loads(text)
    if after.pop("slots", None) != slots or {k: v for k, v in before.items() if k != "slots"} != after:
        raise ValueError("`.wiki/adapter.toml` 의 `[slots]` 만 바꾸지 못했다 — 다른 표가 함께 바뀐다")
    return text


def kept_outside_release(base_text: str, current_text: str) -> dict:
    base, current = tomllib.loads(base_text), tomllib.loads(current_text)
    base.pop("release", None)
    rest = {k: v for k, v in current.items() if k != "release"}

    def same(a, b):
        if type(a) is not type(b):  # Python equality alone equates TOML true, 1 and 1.0.
            return False
        if isinstance(a, dict):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        if isinstance(a, list):
            return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
        return repr(a) == repr(b)

    if not same(base, rest):
        raise ValueError("`.wiki/adapter.toml` 의 `[release]` 밖이 바뀌었다 — 그 표만 더하고 나머지는 그대로 둔다")
    return current


def kept(path, base, head, tree=False):
    from . import release

    name = ".wiki/adapter.toml"
    try:
        before = release.git(path, "show", f"{base}:{name}")
        current = (path / name).read_bytes().decode("utf-8") if tree else None
        after = release.git(path, "show", f"{head}:{name}")
    except (OSError, ValueError) as exc:
        raise ValueError(f"`{name}` 를 읽지 못했다 — {exc}") from exc
    try:
        if current is not None:
            kept_outside_release(before, current)
        return kept_outside_release(before, after)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"`{name}` 를 읽지 못했다 — {exc}") from exc
