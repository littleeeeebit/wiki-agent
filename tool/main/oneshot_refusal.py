"""Shared refusal types and review finding rules.

Zero internal imports so `oneshot_omm_triage`, `oneshot_answers`, `oneshot_contract`, and `oneshot_build`
can share these types without circular dependencies.
"""


class ProtocolRefusal(ValueError):
    """A server-side format, metadata, or git-hygiene refusal that target-repo deep search cannot solve."""


class ProtocolWhy(str):
    """String carrier for a `ProtocolRefusal` through `judged_turn` (preserved by `type(why)(...)`)."""


def area_of(f: dict) -> str:
    return " ".join(str(f.get("area") or "").split()).casefold()


def ruled_out(o: dict, f: dict) -> bool:
    """An owner ruling for the builder settles a P1. A P0 still blocks."""

    ruling = (o.get("rulings") or {}).get(area_of(f), {})
    if files := ruling.get("fake_files"):
        return bool(f.get("fake") and f.get("file") in files and f["severity"] == "P1" and ruling.get("keep") == "build")
    return f["severity"] == "P1" and ruling.get("keep") == "build"


def waits(f: dict) -> bool:
    return "device" in f or "later" in f


def blocking_indices(o: dict, found: dict) -> list[int]:
    return [i for i, f in enumerate(found.get("findings") or [])
            if f["severity"] != "P2" and not waits(f) and not ruled_out(o, f)]
