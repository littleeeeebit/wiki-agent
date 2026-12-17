"""The active slice's record, and the slice-scoped view the backend's stages read.

`docs/plans/oneshot/26-pipeline-pr-slices.md` ("The active slice and its lifecycle", "Slice-scoped review, pins
and prompts", "State schema") is the design: `oneshot.slices` holds one record per slice, in merge order, and
`oneshot.active_slice` names the one a turn or worker is on. A run without `slices` is the unsliced run these
stages have always read: every helper here answers for it with the run's own record, so a legacy run keeps its
whole design, its `start_head` diff and its own pins. Pure functions: no records, no sessions.
"""

from __future__ import annotations

# The design's item kinds that rest on a slice's own items: a flow uses its endpoints, a planned test names the
# endpoint or module it checks, an outside call is made by its endpoint, an assumption explains a requirement. A
# core design also has endpoints (`api`) that rest on its modules. A core's outside calls are not here: its modules
# reach them through `calls`, and their `depends_on` names only requirements, which any slice may share.
RESTING = ("flows", "tests", "assumptions", "outside")
CORE_RESTING = ("tests", "assumptions", "api")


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
    """Whether this slice measures before its review. Only a slice whose `verify.measure` is an explicit empty list
    has no measurement of its own; a record that leaves `verify`, or its `measure`, out keeps the measurement gate
    every unsliced run has, so an unfinished record never skips the owner's approval."""

    s = current(spec)
    if not s:
        return True
    verify = s.get("verify")
    if not isinstance(verify, dict):
        return True
    measure = verify.get("measure")
    return not (isinstance(measure, list) and not measure)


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
    """`(design, requirements)` for the active slice: its owned items and what their `depends_on` and a core
    module's `calls` reach (entities and outside calls among them), the flows, tests, assumptions and outside
    calls resting on its items or requirements, and the requirements reached. The whole design and every
    requirement for an unsliced run: nothing of it is filtered."""

    o = spec.get("oneshot") or {}
    design = {k: v for k, v in (o.get("design") or {}).items() if isinstance(v, list)}
    reqs = [r for r in spec.get("requirements") or [] if isinstance(r, dict) and r.get("id")]
    s = current(spec)
    if not s:
        return design, reqs
    under = {r["id"]: [str(d) for d in r.get("depends_on") or []] for r in reqs}
    items, needs, resting = _closure(design, _items(o), under, s)
    return _only(design, items | resting), [r for r in reqs if r["id"] in needs]


def owns(o: dict) -> set[str] | None:
    """The ids of the active slice's part, read off the run's `oneshot` record alone (a turn's text has no
    requirements list): its modules, its requirements, what they reach and the items resting on them. `None` when
    the run has no active slice, so nothing is filtered for an unsliced run."""

    s = current({"oneshot": o})
    if not s:
        return None
    design = {k: v for k, v in (o.get("design") or {}).items() if isinstance(v, list)}
    items, needs, resting = _closure(design, _items(o), {}, s)
    return items | needs | resting


def _items(o: dict) -> dict:
    """Every design item of `o`, by its id."""

    found = {}
    for items in (o.get("design") or {}).values():
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("id"):
                    found[it["id"]] = it
    return found


def _links(item: dict) -> list[str]:
    """The ids `item` names: its `depends_on`, and the `calls` a core module makes (another module, an outside
    call, an endpoint)."""

    return [str(d) for d in item.get("depends_on") or []] + [str(c) for c in item.get("calls") or []]


def _closure(design: dict, by_id: dict, under: dict, s: dict) -> tuple[set[str], set[str], set[str]]:
    """`(items, needs, resting)` for the slice: its own items and requirements, what each reaches through
    `depends_on` and a module's `calls`, and the items of the resting kinds that belong to those. Only the slice's
    own items seed the reach, so a requirement another slice shares brings no other slice's modules in; a resting
    item joins the part without reaching further into other items."""

    items = {str(i) for i in s.get("modules") or [] if str(i) in by_id}
    needs = {str(i) for i in s.get("requirements") or []}
    resting: set[str] = set()
    kinds = CORE_RESTING if "modules" in design else RESTING
    while True:
        reached = {str(d) for i in items for d in _links(by_id[i])}
        reached |= {str(d) for r in needs for d in under.get(r, ())}
        more_items = (reached & set(by_id)) - items
        more_needs = {d for d in reached if d.startswith("R")} - needs
        anchored = _anchored(design, kinds, by_id, items | more_items | resting, needs | more_needs)
        anchored -= items | resting
        if not (more_items or more_needs or anchored):
            return items, needs, resting
        items |= more_items
        needs |= more_needs
        resting |= anchored


def _anchored(design: dict, kinds: tuple[str, ...], by_id: dict, known: set[str], needs: set[str]) -> set[str]:
    """The resting items that belong to the slice: one naming a design item of `known` in its `depends_on`, or one
    whose `depends_on` names requirements alone (an assumption) and names one of `needs`. A resting item that names
    another slice's item stays out, however many requirements the two slices share."""

    out = set()
    for kind in kinds:
        for it in design.get(kind) or []:
            if not (isinstance(it, dict) and it.get("id")):
                continue
            deps = [str(d) for d in it.get("depends_on") or []]
            item_deps = [d for d in deps if d in by_id]
            if any(d in known for d in item_deps) if item_deps else any(d in needs for d in deps):
                out.add(it["id"])
    return out


def _only(design: dict, ids: set[str]) -> dict:
    """The design blocks holding only the items `ids`; a block left with none of them stays out."""

    kept = {sec: [it for it in items if isinstance(it, dict) and it.get("id") in ids] for sec, items in design.items()}
    return {sec: items for sec, items in kept.items() if items}
