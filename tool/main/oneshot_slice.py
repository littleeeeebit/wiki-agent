"""The active slice's record, and the slice-scoped view the backend's stages read.

`docs/plans/oneshot/26-pipeline-pr-slices.md` ("The active slice and its lifecycle", "Slice-scoped review, pins
and prompts", "State schema") is the design: `oneshot.slices` holds one record per slice, in merge order, and
`oneshot.active_slice` names the one a turn or worker is on. A run without `slices` is the unsliced run these
stages have always read: every helper here answers for it with the run's own record, so a legacy run keeps its
whole design, its `start_head` diff and its own pins. Pure functions: no records, no sessions.
"""

from __future__ import annotations

# The design's item kinds whose items rest on a slice's own items: a flow uses its API rows, a planned test checks
# its requirements and rows, an assumption explains one of its requirements. They join the slice's part shown to
# the reviewer, without reaching further into other slices.
RESTING = ("flows", "tests", "assumptions")


def current(spec: dict) -> dict:
    """The active slice's record, or `{}` when the run has none: an unsliced run, or between slices."""

    o = spec.get("oneshot") or {}
    sid = o.get("active_slice") or ""
    if not sid:
        return {}
    return next((s for s in o.get("slices") or [] if isinstance(s, dict) and s.get("id") == sid), {})


def merged(spec: dict) -> list[dict]:
    """The slices already merged to `main`, in order: their contract files live there and their pinned cases are
    the ordinary regression checks of every later slice."""

    return [s for s in (spec.get("oneshot") or {}).get("slices") or []
            if isinstance(s, dict) and s.get("status") == "merged"]


def field(spec: dict, name: str, default=None):
    """`name` off the active slice's record, or off the run's own `oneshot` for an unsliced run: a sliced record
    keeps its own (`stopped`, `conflicts`, `rulings`, `answers`), and the run's own belong to the screen lane."""

    s = current(spec)
    if s:
        return default if s.get(name) is None else s[name]
    return (spec.get("oneshot") or {}).get(name, default)


def base(spec: dict) -> str:
    """The commit the active slice's diff starts at: its `slice_base`, cut off `main`. The run's `start_head` for
    an unsliced run."""

    return current(spec).get("slice_base") or spec.get("start_head") or ""


def measures(spec: dict) -> list[dict]:
    """The active slice's measurement records, oldest first: the run's own for an unsliced run."""

    s = current(spec)
    if not s:
        return list((spec.get("oneshot") or {}).get("measures") or [])
    if isinstance(s.get("measures"), list):
        return list(s["measures"])
    return [s["measure"]] if isinstance(s.get("measure"), dict) else []


def verifying(spec: dict) -> bool:
    """Whether this slice measures before its review: a slice whose `verify.measure` is empty is checked by its
    gate and smoke alone. Every unsliced run measures."""

    s = current(spec)
    return True if not s else bool((s.get("verify") or {}).get("measure"))


def reading(spec: dict) -> dict:
    """`oneshot` as a stage reading one slice sees it: the active slice's `tests_head`, its built `head` as
    `built_head`, `contract`, `cases`, `reviews`, `answers`, `rulings`, `measures` and `verify`. The run's own
    record for an unsliced run, unchanged."""

    o, s = spec.get("oneshot") or {}, current(spec)
    if not s:
        return o
    return {**o, "tests_head": s.get("tests_head") or "", "built_head": s.get("head") or "",
            "contract": [str(f) for f in s.get("contract") or []], "cases": list(s.get("cases") or []),
            "reviews": list(s.get("reviews") or []), "answers": list(s.get("answers") or []),
            "rulings": dict(s.get("rulings") or {}), "measures": measures(spec), "verify": dict(s.get("verify") or {})}


def part(spec: dict) -> tuple[dict, list[dict]]:
    """`(design, requirements)` for the active slice: its owned items and what their `depends_on` reaches (entities
    and flows among them), the flows, tests and assumptions resting on its items, and the requirements reached.
    The whole design and every requirement for an unsliced run: nothing of it is filtered."""

    o = spec.get("oneshot") or {}
    design = {k: v for k, v in (o.get("design") or {}).items() if isinstance(v, list)}
    reqs = [r for r in spec.get("requirements") or [] if isinstance(r, dict) and r.get("id")]
    s = current(spec)
    if not s:
        return design, reqs
    under = {r["id"]: [str(d) for d in r.get("depends_on") or []] for r in reqs}
    items, needs = _reaches(_items(o), under, s)
    items |= _resting(design, items)
    return _only(design, items), [r for r in reqs if r["id"] in needs]


def owns(o: dict) -> set[str] | None:
    """The ids of the active slice's part, read off the run's `oneshot` record alone (a turn's text has no
    requirements list): its modules, its requirements and the items the modules reach through `depends_on` in the
    design. `None` when the run has no active slice, so nothing is filtered for an unsliced run."""

    s = current({"oneshot": o})
    if not s:
        return None
    by_id = _items(o)
    ids = {str(i) for i in s.get("modules") or []} & set(by_id) | {str(i) for i in s.get("requirements") or []}
    while True:
        more = _deps(by_id, ids) - ids
        if not more:
            return ids
        ids |= more


def _items(o: dict) -> dict:
    """Every design item of `o`, by its id."""

    found = {}
    for items in (o.get("design") or {}).values():
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("id"):
                    found[it["id"]] = it
    return found


def _deps(by_id: dict, ids: set[str]) -> set[str]:
    """The item and requirement ids the design items of `ids` name in their `depends_on`."""

    out = set()
    for name in ids:
        for d in by_id.get(name, {}).get("depends_on") or []:
            if str(d) in by_id or str(d).startswith("R"):
                out.add(str(d))
    return out


def _reaches(by_id: dict, under: dict, s: dict) -> tuple[set[str], set[str]]:
    """The slice's own items and requirements, and what each reaches through `depends_on`: an item reaches the
    items and requirements it names, a requirement the requirements it names. Only the slice's own items seed
    the reach, so a requirement another slice shares brings no other slice's modules in."""

    items = {str(i) for i in s.get("modules") or [] if str(i) in by_id}
    needs = {str(i) for i in s.get("requirements") or [] if str(i) in under}
    while True:
        deps = {str(d) for i in items for d in by_id[i].get("depends_on") or []}
        deps |= {str(d) for r in needs for d in under[r]}
        more = deps - items - needs
        if not more:
            return items, needs
        items |= more & set(by_id)
        needs |= more & set(under)


def _resting(design: dict, items: set[str]) -> set[str]:
    """The flows, tests and assumptions whose `depends_on` names one of `items`."""

    return {it["id"] for sec in RESTING for it in design.get(sec) or []
            if isinstance(it, dict) and it.get("id") and any(str(d) in items for d in it.get("depends_on") or [])}


def _only(design: dict, ids: set[str]) -> dict:
    """The design blocks holding only the items `ids`; a block left with none of them stays out."""

    kept = {sec: [it for it in items if isinstance(it, dict) and it.get("id") in ids] for sec, items in design.items()}
    return {sec: items for sec, items in kept.items() if items}
