"""A turn refused because the provider is full is sent again, not failed.

rfg_rag #70's review loop stopped on "Selected model is at capacity. Please
try a different model." after one immediate retry. Every model turn goes
through `ChatSession.say`, so the wait lives there once: review, repair,
planning, refactoring and the chat focuses alike. Astra can request a
fresh routing decision before the next attempt.
"""

from __future__ import annotations

import itertools
import re
import time

from .chat_events import Event

# A provider that is full or throttling, in the words Codex and Claude use.
BUSY = re.compile(r"at capacity|overloaded|rate.?limit|too many requests|temporarily unavailable"
                  r"|try again later|\b(?:429|503|529)\b", re.I)
WAITS = (30, 60, 120, 240, 480, 600)   # seconds; the last repeats
# What a turn cut off after it began working is sent instead of its request: the
# session keeps what it did, so it goes on rather than starting over.
CONTINUE = ("The provider stopped your previous turn at capacity before it finished. Continue the same task "
            "from where you stopped; do not redo steps that already completed.")

def codex_error(error):
    if not isinstance(error, dict):
        return str(error or "Codex 요청 실패")
    text = str(error.get("message") or "Codex 요청 실패")
    if "overloaded" in str(error).lower() and not BUSY.search(text):
        return f"server_overloaded · {text}"
    return text


def refused(event: Event) -> bool:
    """Codex says it with an `error`; Claude with a `done` whose result is an error.
    A safety refusal is never capacity, whatever its answer says about a 429:
    sent again, it is refused again (PR #273 R1)."""
    failed = event.kind == "error" or (event.kind == "done" and event.meta.get("error"))
    if event.meta.get("quota_exhausted") or event.meta.get("refused"):
        return False
    return bool(failed) and bool(BUSY.search(event.text))


def charged(meta: dict, carried: dict | None, cost: float | None) -> dict:
    """A taken turn's usage plus that of the refused attempts before it. One
    that worked and left no count (`None`) makes that total unknown — never
    zero, since planning and refactoring charge their allowance from it. A
    count only a refused attempt reported is kept; `in` and `out` the taken
    turn did not report stay unknown."""
    out = dict(meta)
    if carried != {}:
        tokens = dict(meta.get("tokens") or {})
        if carried is None:
            tokens.update({"in": None, "out": None})
        for key, n in (carried or {}).items():
            if key not in ("in", "out") or type(tokens.get(key)) is int:
                tokens[key] = None if n is None or tokens.get(key, 0) is None else tokens.get(key, 0) + n
        out["tokens"] = tokens
    if isinstance(meta.get("cost_usd"), (int, float)):
        out["cost_usd"] = None if cost is None else meta["cost_usd"] + cost
    return out


def _carry_tokens(carried, busy, worked):
    tokens = busy.meta.get("tokens") or {}
    if carried is None or busy.meta.get("usage_unknown"):
        return None
    if type(tokens.get("in")) is not int or type(tokens.get("out")) is not int:
        return None if worked else carried
    for key, n in tokens.items():
        if n is None or type(n) is int:
            carried[key] = None if n is None or carried.get(key, 0) is None else carried.get(key, 0) + n
    return carried


def _error_usage(meta, carried, *, sent):
    if carried is None or meta.get("usage_unknown"):
        meta.pop("tokens", None)
        meta["usage_unknown"] = True
    elif carried:
        # A cancelled wait or unsent retry incurred no additional tokens.
        if not sent:
            meta["tokens"] = dict(carried)
        else:
            meta = charged(meta, carried, 0.0)
    return meta


def _wait(attempt, again, busy, over, mark):
    delay = WAITS[min(attempt, len(WAITS) - 1)]
    what = "이어서 하라고" if again else "같은 요청을"
    yield mark(Event("tool", f"모델 용량 초과 — {delay}초 뒤 {what} 다시 보낸다: {busy.text}"[:300], {"tool": "busy"}))
    ends = time.monotonic() + delay
    while not over() and time.monotonic() < ends:
        time.sleep(0.25)


def patiently(once, over, mark, reroute=lambda: False):
    """The events of `once(again)` — one turn — sent again while the provider
    refuses it as full, the longest wait repeating, until it is taken or
    `over()` — a stop, the session's end, the server's — says to give up.
    Refused before any work, the same request goes again; refused after work
    began, `again` is true and the session is asked to continue (`CONTINUE`),
    never to redo it: a Codex coding turn in ai-coding-wiki was cut off twice
    in one task, thousands of steps in (2026-10-23). Any other error passes
    through as it came. `mark` stamps each event with the session."""

    again, carried, cost = False, {}, 0.0   # each None once a refused attempt's spend is unknown
    # What refused attempts reported (zero included), kept apart from `cost`: a stop charges it, plus an estimate
    # (`cost_partial`) for an attempt that went out and never said its cost.
    paid, reported = 0.0, False

    def spent(partial: bool) -> dict:
        return {"cost_usd": paid, **({"cost_partial": True} if partial or cost is None else {})} if reported else {}
    for attempt in itertools.count():
        turn, worked, busy = once(again), False, None
        try:
            for event in turn:
                mark(event)
                if refused(event):
                    busy = event
                    break
                if event.meta.get("tool") != "astra_guard":
                    worked = worked or event.kind in ("delta", "tool", "approval")
                if event.kind == "done":
                    event.meta = charged(event.meta, carried, cost)
                elif event.kind == "error" and attempt:   # the attempts before it went out: never unsent, spend kept
                    sent = not (event.meta or {}).get("unsent")   # this attempt went out too: its own cost never came
                    meta = {k: v for k, v in (event.meta or {}).items() if k != "unsent"} | spent(sent)
                    event.meta = _error_usage(meta, carried, sent=sent)
                yield event
        finally:
            turn.close()
        if busy is None:
            return
        worked = worked or bool(busy.meta.get("followup_started"))
        carried = _carry_tokens(carried, busy, worked)
        price = busy.meta.get("cost_usd")
        if isinstance(price, (int, float)):
            paid, reported = paid + price, True
            cost = None if cost is None else cost + price
        elif worked:
            cost = None
        again = again or worked
        switched = reroute()
        if not over():
            if switched:
                continue
            yield from _wait(attempt, again, busy, over, mark)
        if over():   # what the refused attempts reported is spent: it goes with the stop, never re-estimated
            yield mark(Event("error", "멈췄다.", _error_usage(spent(False), carried, sent=False)))
            return
