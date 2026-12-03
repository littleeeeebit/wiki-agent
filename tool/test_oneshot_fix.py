"""A refused spec or design answer resumed: only its refused blocks are rewritten, over the saved answer (PR #508)."""
# ruff: noqa: F811 -- pytest injects the imported fixture by name

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from main import oneshot
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot import MODULES, scripted, two_blocks, world  # noqa: F401 — `world` is a fixture


def needs_m(answer, attempt):
    """`two_blocks`, refusing every `oneshot-modules` but `{"m": 2}`."""

    modules, api = two_blocks(answer, attempt)
    if modules.get("m") != 2:
        raise ValueError("M1 을 고쳐라")
    return modules, api


REFUSED = MODULES + "```oneshot-api\n{\"a\": 1}\n```\n"


def test_a_refused_design_on_resume_has_only_the_refused_block_rewritten_over_the_saved_answer(world):
    """vtuber-ko-dub, 2026-12-03: a rewrite was refused for one test's `depends_on`. Asking the whole design turn
    again would make the same slip; `[재개]` checks the saved answer, then has the model fix only that block."""

    fixes = ["```oneshot-modules\n{\"m\": 3}\n```\n", "```oneshot-modules\n{\"m\": 2}\n```\n"]
    asked = []

    def script(text):
        asked.append(text)
        reply = REFUSED if len(asked) == 1 else fixes[len(asked) - 2]
        yield SimpleNamespace(kind="delta", text=reply, meta={})
        yield SimpleNamespace(kind="done", text=reply, meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", needs_m) is None
        assert "걸린 블록만 고쳐 받는다" in oneshot.load(rid)["stopped"]["detail"] and len(asked) == 1
        # The fix is refused too: kept whole, the saved blocks with the fixed one over them.
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", needs_m) is None
        kept = Path(oneshot.load(rid)["pending_answer"]["streamed"]).read_text(encoding="utf-8")
        assert oneshot.block(oneshot.whole(kept), "oneshot-modules") == {"m": 3}
        assert oneshot.block(oneshot.whole(kept), "oneshot-api") == {"a": 1}
        got = oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", needs_m)
    assert got == ({"m": 2}, {"a": 1}) and len(asked) == 3
    assert "M1 을 고쳐라" in asked[1] and "Do not write it again whole" in asked[1] and oneshot.whole(REFUSED) in asked[1]
    assert "{\"m\": 3}" in asked[2]   # the next fix starts from the last kept answer
    assert len(oneshot.load(rid)["answers_saved"]) == 2 and not oneshot.load(rid).get("pending_answer")


def test_a_fix_cut_by_a_usage_limit_keeps_the_saved_blocks_and_is_continued_over_them(world):
    # PR #508 round 1: the broken fix's copy holds the saved answer's blocks too, so its continuation keeps `oneshot-api`.
    asked = []

    def script(text):
        asked.append(text)
        if len(asked) == 1:
            yield SimpleNamespace(kind="delta", text=REFUSED, meta={})
            yield SimpleNamespace(kind="done", text=REFUSED, meta={"cost_usd": 1.0})
        elif len(asked) == 2:
            yield SimpleNamespace(kind="delta", text="```oneshot-modules\n", meta={})
            yield SimpleNamespace(kind="error", text="You've hit your 5-hour limit", meta={})
        else:
            yield SimpleNamespace(kind="delta", text="{\"m\": 2}\n```\n", meta={})
            yield SimpleNamespace(kind="done", text="{\"m\": 2}\n```\n", meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", needs_m) is None
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", needs_m) is None
        assert oneshot.load(rid)["pending_answer"]["partial"]
        got = oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", needs_m)
    assert got == ({"m": 2}, {"a": 1}) and len(asked) == 3 and "Do not start over" in asked[2]


def test_a_continuation_is_read_only_joined_to_the_saved_part_even_when_it_would_pass_alone(world):
    # PR #508 round 2: a changes-only check takes an answer with blocks left out, so a cut block written again whole
    # passed alone and dropped the saved part's other blocks.
    def lenient(answer, attempt):
        found = {m.group(1) for m in oneshot.BLOCK.finditer(answer)}
        modules = oneshot.block(answer, "oneshot-modules") if "oneshot-modules" in found else None
        return modules, oneshot.block(answer, "oneshot-api")

    asked = []

    def script(text):
        asked.append(text)
        reply = MODULES + "```oneshot-api\n" if len(asked) == 1 else "```oneshot-api\n{\"a\": 2}\n```\n"
        yield SimpleNamespace(kind="delta", text=reply, meta={})
        if len(asked) == 1:
            yield SimpleNamespace(kind="error", text="You've hit your 5-hour limit", meta={})
        else:
            yield SimpleNamespace(kind="done", text=reply, meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", lenient) is None
        got = oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", lenient)
    assert got == ({"m": 1}, {"a": 2}) and len(asked) == 2


def test_a_refused_continuation_is_kept_joined_so_the_next_resume_never_reads_its_last_message_alone(world):
    # PR #508 round 3: the kept `final` was the reply alone, so the next `[재개]` passed it and dropped the saved part.
    def strict(answer, attempt):
        found = {m.group(1) for m in oneshot.BLOCK.finditer(answer)}
        modules = oneshot.block(answer, "oneshot-modules") if "oneshot-modules" in found else None
        if modules not in (None, {"m": 2}):
            raise ValueError("M1 을 고쳐라")
        return modules, oneshot.block(answer, "oneshot-api")

    replies = [MODULES + "```oneshot-api\n", "```oneshot-api\n{\"a\": 2}\n```\n", "```oneshot-modules\n{\"m\": 2}\n```\n"]
    asked = []

    def script(text):
        asked.append(text)
        yield SimpleNamespace(kind="delta", text=replies[len(asked) - 1], meta={})
        if len(asked) == 1:
            yield SimpleNamespace(kind="error", text="You've hit your 5-hour limit", meta={})
        else:
            yield SimpleNamespace(kind="done", text=replies[len(asked) - 1], meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", strict) is None
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", strict) is None   # joined: M1
        kept = oneshot.load(rid)["pending_answer"]
        assert "oneshot-modules" in Path(kept["final"]).read_text(encoding="utf-8")
        got = oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", strict)
    assert got == ({"m": 2}, {"a": 2}) and len(asked) == 3 and "Do not write it again whole" in asked[2]


