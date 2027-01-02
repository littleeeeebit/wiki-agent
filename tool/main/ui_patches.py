"""Parse HTML replies and replay exact edits for both rendering and session reuse."""

import json
import os
import re


class PatchConflict(ValueError):
    def __init__(self, reason, source, index):
        super().__init__(reason)
        self.source, self.index = source, index


def _patches(body, name, localized):
    try:
        patches = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid ui-patch JSON for {name}: {exc}") from exc
    if not isinstance(patches, list) or not patches:
        raise ValueError("ui-patch must be a non-empty JSON array")
    if localized and any(re.search(r"<(?:!doctype|/?(?:html|body|head))\b", str(p.get(key, "")), re.I)
                         for p in patches if isinstance(p, dict) for key in ("target", "replacement")):
        raise ValueError("Keep the document shell intact. Patch only the selected element and scoped styles.")
    return patches


def _patched(said, name, body, previous, localized, batch, correct):
    if previous is None or name not in previous:
        raise ValueError(f"No previous HTML for patch: {name}")
    patches = _patches(body, name, localized or batch)
    try:
        expected = {i for i, t in enumerate(batch or [], 1) if t["screen"] == name}
        return apply_patch(previous[name], patches, name, expected=expected, batch_size=len(batch or []))
    except PatchConflict as exc:
        if correct and (correction := correct(exc, said, body, patches)):
            raise correction from exc
        raise


def mockup_blocks(said: str, target_names: list[str], previous: dict[str, str] | None = None,
                  *, partial: bool = False, localized: bool = False, batch: list[dict] | None = None,
                  correct=None) -> dict[str, str]:
    out = {}
    for kind, raw_name, body in re.findall(r"```(ui-mockup|ui-patch)(?::([^\r\n]*))?\s*\r?\n(.*?)```", said, re.S):
        name = raw_name.strip() or (target_names[0] if len(target_names) == 1 else "")
        if name not in target_names or name in out:
            raise ValueError(f"Unknown or repeated mockup screen: {name!r}")
        html = body.strip()
        if (localized or batch) and kind != "ui-patch":
            raise ValueError("Use a localized ui-patch for the selected element, not a full replacement.")
        if kind == "ui-patch":
            html = _patched(said, name, body, previous, localized, batch, correct)
        if not re.search(r"<(?:html\b|!doctype\b|body\b)", html, re.I):
            raise ValueError(f"Missing HTML document for {name}")
        out[name] = html
    if partial and not batch:
        if not out:
            raise ValueError("Missing ui-mockup blocks: " + ", ".join(target_names))
    elif set(out) != set(target_names):
        raise ValueError("Missing ui-mockup blocks: " + ", ".join(n for n in target_names if n not in out))
    return out


def _span(html, target, name, index):
    count = html.count(target)
    start = html.find(target) if count == 1 else -1
    end = start + len(target)
    if count == 0 and target.strip():
        lines = html.splitlines(keepends=True)
        wanted = [line.rstrip() for line in target.splitlines()]
        matches = [i for i in range(len(lines) - len(wanted) + 1)
                   if [line.rstrip() for line in lines[i:i + len(wanted)]] == wanted]
        if len(matches) == 1:
            start = sum(map(len, lines[:matches[0]]))
            end = start + sum(map(len, lines[matches[0]:matches[0] + len(wanted)]))
            ending = lines[matches[0] + len(wanted) - 1]
            if ending.endswith("\n") and not target.endswith(("\n", "\r")):
                end -= 2 if ending.endswith("\r\n") else 1
    if start < 0:
        raise PatchConflict(f"Patch target must occur exactly once in {name} "
                            f"(patch {index}, found {count}, starts with {target[:80]!r}). "
                            "Use a shorter unique excerpt copied from the source.", html, index - 1)
    return start, end


def _batch_edit(old, replacement, start, end, index):
    # Discard unchanged context before testing overlap against the original round.
    prefix = len(os.path.commonprefix([old, replacement]))
    suffix = len(os.path.commonprefix([old[prefix:][::-1], replacement[prefix:][::-1]]))
    return start + prefix, end - suffix, replacement[prefix:len(replacement) - suffix], index


def _request_numbers(patch, expected, batch_size, name):
    ids = patch.get("requests")
    # A move may cite both ends. Each patch must still implement a request local to this screen.
    if (not isinstance(ids, list) or any(type(n) is not int or n not in expected and not 1 <= n <= batch_size for n in ids)
            or expected.isdisjoint(ids)):
        raise ValueError(f"Each {name} patch needs a requests array of its request numbers from {sorted(expected)}.")
    return ids


def apply_patch(html: str, patches: list, name: str, *, expected: set[int] | None = None, batch_size=0) -> str:
    edits, addressed = [], set()
    for index, patch in enumerate(patches, 1):
        if not isinstance(patch, dict) or not isinstance(patch.get("target"), str) or not patch["target"] \
                or not isinstance(patch.get("replacement"), str):
            raise ValueError("Each patch needs a non-empty target and a string replacement")
        target, replacement = patch["target"], patch["replacement"]
        if target == replacement:
            continue
        start, end = _span(html, target, name, index)
        if not expected:
            html = html[:start] + replacement + html[end:]
            continue
        ids = _request_numbers(patch, expected, batch_size, name)
        old = html[start:end]
        if old == replacement:
            continue
        edits.append(_batch_edit(old, replacement, start, end, index))
        addressed.update(ids)
    if expected and (missing := expected - addressed):
        raise ValueError(f"Missing changes for {name} requests {sorted(missing)}. Combine nested requests in one patch.")
    last = None
    for start, end, replacement, index in sorted(edits, reverse=True):
        if last and (end > last[0] or start == last[0]):
            raise ValueError(f"Overlapping {name} patches {index} and {last[1]}. Merge their changes and request "
                             "numbers into one replacement against the original HTML.")
        html = html[:start] + replacement + html[end:]
        last = start, index
    return html
