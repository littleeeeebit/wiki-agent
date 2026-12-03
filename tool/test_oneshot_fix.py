"""A refused spec or design answer resumed: only its refused blocks are rewritten, over the saved answer (PR #508)."""
# ruff: noqa: F811 -- pytest injects the imported fixture by name

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import oneshot
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot import MODULES, scripted, two_blocks, world  # noqa: F401 — `world` is a fixture

REFUSED = MODULES + "```oneshot-api\n{\"a\": 1}\n```\n"
LIMIT = object()   # put after a reply: the turn hits a usage limit after it


def needs_m(answer, attempt):
    """`two_blocks`, refusing every `oneshot-modules` but `{"m": 2}`."""

    modules, api = two_blocks(answer, attempt)
    if modules.get("m") != 2:
        raise ValueError("M1 을 고쳐라")
    return modules, api


def optional_m(answer, attempt):
    """A changes-only check, as `by_change` is: `oneshot-modules` may be left out, but never `bad`."""

    found = {m.group(1) for m in oneshot.BLOCK.finditer(answer)}
    modules = oneshot.block(answer, "oneshot-modules") if "oneshot-modules" in found else None
    if modules and modules.get("bad"):
        raise ValueError("M1 을 고쳐라")
    return modules, oneshot.block(answer, "oneshot-api")


@pytest.fixture
def turns(world):
    """`(say, asked, rid)`: `say(check, *replies)` runs one design `turned` on those replies, in order."""

    queue, asked = [], []

    def script(text):
        asked.append(text)
        reply = queue.pop(0)
        yield SimpleNamespace(kind="delta", text=reply, meta={})
        if queue[:1] == [LIMIT]:
            queue.pop(0)
            yield SimpleNamespace(kind="error", text="You've hit your 5-hour limit", meta={})
        else:
            yield SimpleNamespace(kind="done", text=reply, meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)

    def say(check, *replies):
        queue.extend(replies)
        with patch.object(oneshot, "ChatSession", Chat):
            return oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", check)
    return say, asked, rid


def test_a_refused_design_on_resume_has_only_the_refused_block_rewritten_over_the_saved_answer(turns):
    """vtuber-ko-dub, 2026-12-03: a rewrite was refused for one test's `depends_on`. Asking the whole design turn
    again would make the same slip; `[재개]` checks the saved answer, then has the model fix only that block."""

    say, asked, rid = turns
    assert say(needs_m, REFUSED) is None
    assert "걸린 블록만 고쳐 받는다" in oneshot.load(rid)["stopped"]["detail"] and len(asked) == 1
    # The fix is refused too: kept whole, the saved blocks with the fixed one over them.
    assert say(needs_m, "```oneshot-modules\n{\"m\": 3}\n```\n") is None
    kept = oneshot.whole(Path(oneshot.load(rid)["pending_answer"]["streamed"]).read_text(encoding="utf-8"))
    assert oneshot.block(kept, "oneshot-modules") == {"m": 3} and oneshot.block(kept, "oneshot-api") == {"a": 1}
    assert say(needs_m, "```oneshot-modules\n{\"m\": 2}\n```\n") == ({"m": 2}, {"a": 1}) and len(asked) == 3
    assert "M1 을 고쳐라" in asked[1] and "Do not write it again whole" in asked[1] and oneshot.whole(REFUSED) in asked[1]
    assert "{\"m\": 3}" in asked[2]   # the next fix starts from the last kept answer
    assert len(oneshot.load(rid)["answers_saved"]) == 2 and not oneshot.load(rid).get("pending_answer")


def test_a_fix_cut_by_a_usage_limit_keeps_the_saved_blocks_and_is_continued_over_them(turns):
    # PR #508 round 1: the broken fix's copy holds the saved answer's blocks too, so its continuation keeps `oneshot-api`.
    say, asked, rid = turns
    assert say(needs_m, REFUSED) is None
    assert say(needs_m, "```oneshot-modules\n", LIMIT) is None and oneshot.load(rid)["pending_answer"]["partial"]
    assert say(needs_m, "{\"m\": 2}\n```\n") == ({"m": 2}, {"a": 1}) and "Do not start over" in asked[2]


def test_a_continuation_is_read_only_joined_to_the_saved_part_even_when_it_would_pass_alone(turns):
    # PR #508 round 2: a changes-only check takes an answer with blocks left out, so a cut block written again whole
    # passed alone and dropped the saved part's other blocks.
    say, asked, _ = turns
    assert say(optional_m, MODULES + "```oneshot-api\n", LIMIT) is None
    assert say(optional_m, "```oneshot-api\n{\"a\": 2}\n```\n") == ({"m": 1}, {"a": 2}) and len(asked) == 2


def test_a_cut_inside_the_first_block_name_is_continued_as_written(turns):
    # PR #508 round 4: with no block name written yet, nothing was left open, and the cut fence was dropped.
    say, _, _ = turns
    assert say(two_blocks, "```oneshot-", LIMIT) is None
    assert say(two_blocks, "modules\n{\"m\": 2}\n```\n```oneshot-api\n{\"a\": 1}\n```\n") == ({"m": 2}, {"a": 1})


def test_a_refused_continuation_is_kept_joined_so_the_next_resume_never_reads_its_last_message_alone(turns):
    # PR #508 round 3: the kept `final` was the reply alone, so the next `[재개]` passed it and dropped the saved part.
    say, asked, rid = turns
    assert say(optional_m, "```oneshot-modules\n{\"m\": 1, \"bad\": true}\n```\n```oneshot-api\n", LIMIT) is None
    assert say(optional_m, "```oneshot-api\n{\"a\": 2}\n```\n") is None   # joined, so the bad module is read
    assert "oneshot-modules" in Path(oneshot.load(rid)["pending_answer"]["final"]).read_text(encoding="utf-8")
    assert say(optional_m, "```oneshot-modules\n{\"m\": 2}\n```\n") == ({"m": 2}, {"a": 2}) and len(asked) == 3
    assert "Do not write it again whole" in asked[2]


