"""Measurement cancellation: owner stops and disk headroom stop without charging the build; amplified writes fail it."""

from common import masked
from common.process import Halt

from . import runtime


class Halted(Halt):
    """A stop made before the worker starts; launches are ordered with it through Halt.gate."""

    superseded = None

    def is_set(self) -> bool:
        check = self.superseded
        return super().is_set() or runtime.stopping.is_set() or bool(check and check())


HALTS: dict[str, Halted] = {}


def disk_failed(halt) -> bool:
    """The watchdog's amplification cancellation is a build failure; an owner's later stop still wins."""

    return (getattr(halt, "disk_trip", None) or (None,))[0] == "amplification" \
        and not getattr(halt, "owner_stop", False) and not getattr(halt, "told", False) and not runtime.stopping.is_set()


def halted(repo: str, store, hide: dict[str, str] | None = None) -> bool:
    """Save a stop under oneshot._lock, unless the disk cancellation must be judged as a failed measurement."""

    if (halt := HALTS.get(repo)) is None or not halt.is_set():
        return False
    if (getattr(halt, "disk_trip", None) or (None,))[0] == "disk_floor":
        store.stop("disk", getattr(halt, "seen", "") or masked(halt.disk_trip[1], hide))
        return True
    if disk_failed(halt):
        return False
    store.stop("measure", "; ".join(filter(None, [masked(
        "사람이 실측을 멈췄다 — 다시 하려면 [실측 시작]을 누른다" if not runtime.stopping.is_set()
        else "서버가 꺼져 실측이 멈췄다 — 다시 켠 뒤 [실측 시작]을 누른다", hide), getattr(halt, "seen", "")])))
    return True
