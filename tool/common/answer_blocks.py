"""Named answer blocks shared by the stop hook, host sessions and task screens."""

import json
import re

# A named block at the end of an answer: a fenced block whose info string is
# its name. A block cut off before its closing fence is not one.
BLOCK = re.compile(r"^```(candidates|choices|spec|spec-update|done-report|test-cleanup|pr-summary|escalation|guidance|pre-gate-diagnostic|terminal-report)[ \t]*\r?\n(.*?)^```[ \t]*$\n?", re.M | re.S)


def blocks(text: str) -> tuple[str, list[dict]]:
    """The answer without its blocks, and each block as `{name, value}` or
    `{name, error}`. Taken out so the overlay never translates JSON."""

    found = []
    for m in BLOCK.finditer(text):
        try:
            found.append({"name": m.group(1), "value": json.loads(m.group(2))})
        except ValueError as exc:
            found.append({"name": m.group(1), "error": f"JSON 이 아니다 — {exc}"})
    return BLOCK.sub("", text).rstrip(), found


def shape(name: str, value) -> None:
    """`ValueError` when a `candidates` or `choices` block lacks a field."""

    if name == "candidates":
        if not isinstance(value, list) or not value:
            raise ValueError("`candidates` 는 비지 않은 목록이어야 한다")
        for c in value:
            if not isinstance(c, dict) or not isinstance(c.get("title"), str) or not c["title"].strip():
                raise ValueError("후보마다 `title` 이 있어야 한다")
    elif name == "choices":
        if not isinstance(value, dict):
            raise ValueError("`choices` 는 질문 또는 질문 목록이어야 한다")
        if "questions" in value:
            if not isinstance(value["questions"], list) or not value["questions"]:
                raise ValueError("`choices.questions` 는 비지 않은 목록이어야 한다")
            for question in value["questions"]:
                if not isinstance(question, dict) or "questions" in question:
                    raise ValueError("챕터마다 하나의 질문이 있어야 한다")
                _question(question)
            return
        _question(value)


def _question(value: dict) -> None:
    if not isinstance(value.get("question"), str) or not value["question"].strip():
        raise ValueError("`choices` 에 `question` 이 없다")
    options = value.get("options")
    if not isinstance(options, list) or not options or not all(
            isinstance(o, dict) and isinstance(o.get("label"), str) and o["label"].strip() for o in options):
        raise ValueError("`choices` 의 `options` 마다 `label` 이 있어야 한다")
    for option in options:
        for key in ("note", "preview"):
            if key in option and not isinstance(option[key], str):
                raise ValueError(f"`choices.options.{key}` 는 문자열이어야 한다")
    if "header" in value and not isinstance(value["header"], str):
        raise ValueError("`choices.header` 는 문자열이어야 한다")
    if "multi" in value and not isinstance(value["multi"], bool):
        raise ValueError("`choices.multi` 는 참·거짓이어야 한다")


def question_block(text: str, *, at_end: bool = False) -> str:
    """The original fence of a question the screen can actually display."""
    for match in BLOCK.finditer(text):
        if match[1] != "choices" or (at_end and text[match.end():].strip()):
            continue
        try:
            shape("choices", json.loads(match[2]))
        except ValueError:
            continue
        return match[0]
    return ""


def asks(text: str) -> bool:
    return bool(question_block(text))
