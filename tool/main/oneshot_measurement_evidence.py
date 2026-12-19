"""Owner approval and the current build's required measurement evidence."""

from . import oneshot_slice   # pure: the slice view of the design, no records


def owned_tests(o: dict, tests: list[dict]) -> list[dict]:
    """`tests` of the active slice (its own part of the design), or every test of an unsliced run."""

    own = oneshot_slice.owns(o)
    return tests if own is None else [t for t in tests if t.get("id") in own]


def deferred(o: dict) -> dict[tuple[str, str, str], str]:
    """The deferred contract checks of the active slice's planned tests, or the run's own for an unsliced one."""

    return {(b["classname"], t["test_name"], b["file"]): b["episode"]
            for t in owned_tests(o, (o.get("design") or {}).get("tests", [])) if (b := t.get("after_measure"))}


def deferred_of(o: dict) -> dict[tuple[str, str, str], str]:
    """The slice-scoped deferred checks (`deferred` already reads the active slice's part)."""

    return deferred(o)


def missing_evidence(o: dict, record: dict) -> str:
    due = deferred(o)
    if not due:
        return ""
    proven = {(tuple(pin), episode["id"]) for episode in record.get("episodes") or []
              if episode.get("ok") and episode.get("contracts_passed") for pin in episode.get("contracts") or []}
    if record.get("head") != o.get("built_head") or record.get("tests_head") != o.get("tests_head") or due.items() - proven:
        return "이 빌드의 실측 후 계약 검사 통과 기록이 필요하다"
    return ""


def owner_approval(o: dict) -> dict | None:
    """The latest owner decision applies across rebuilds of this run."""
    last = next((m for m in reversed(o.get("measures") or []) if m.get("owner")), None)
    return last if last and last["owner"].get("approve") is True else None


def measured(o: dict, head: str) -> dict | None:
    """Keep the owner's decision separate from the latest build's required evidence."""
    last = (o.get("measures") or [None])[-1]
    if not head or not last or last.get("head") != head or missing_evidence(o, last):
        return None
    if last.get("n") is not None and last["n"] == o.get("measure_restart_after"):
        return None
    approval = owner_approval(o)
    if approval and (last is approval or last.get("mode") == "auto" and last.get("status") == "passed"):
        return last
    return None


def ready_for_review(o: dict) -> bool:
    last = (o.get("measures") or [{}])[-1]
    return last.get("status") == "passed" and bool(measured(o, o.get("built_head")))


def next_mode(o: dict) -> str:
    """`owner` once the server's own measurement of the built HEAD passed every metric that needs no person, and
    nothing since; else `auto`: the owner is called only when a machine has nothing left to find."""

    last = (o.get("measures") or [None])[-1]
    if owner_approval(o):
        return "auto"
    return "owner" if last and last.get("mode") == "auto" and last["status"] == "passed" \
        and last["head"] == o.get("built_head") and not missing_evidence(o, last) else "auto"
