"""UI workers: one parent owns cancellation, live progress and accounting of concurrent HTML turns."""

from __future__ import annotations

import sys
import threading
from collections import Counter, defaultdict
from pathlib import Path

from . import refactor, runtime, ui_roles


class Worker(refactor.Worker):
    """The refactoring survey's worker, `refactor.turn`, `drive` and `launch` included, on this module's records,
    phases and workers."""

    home = sys.modules[f"{__package__}.ui_improve"]
    area = "ui_improve"
    busy = "이 진단은 이미 돌고 있다"

    def __init__(self, repo: Path, run: dict) -> None:
        super().__init__(repo, run)
        self._children: list[Worker] = []
        self._child_lock = threading.RLock()
        self.by_phase = defaultdict(Counter)

    def charge(self, tokens, usage):
        super().charge(tokens, usage)
        cost = self.by_phase[self.phase or "other"]
        cost["calls"] += 1
        if type(tokens.get("in")) is int and type(tokens.get("out")) is int:
            cost.update(input=tokens["in"], output=tokens["out"])
            cached = tokens.get("cache_read")
            if type(cached) is int and cached >= 0:
                cost["cache_read"] += cached
                # Codex includes cached reads in input. Other providers can report them separately.
                if self.active and getattr(self.active.chat, "is_codex", False) and cached <= tokens["in"]:
                    cost["inclusive"] += 1
        if parent := getattr(self, "_parent", None):
            parent.absorb(self)

    def child(self, run: dict) -> Worker:
        with self._child_lock:
            child = Worker(self.repo, run)
            child._parent = self
            child.halt = self.halt
            child.budget.cancel = self.halt
            child.note = self.note
            child._counted = {"calls": 0, "tokens": 0}
            self._children.append(child)
            if self.halt.is_set():
                child.cancel()
            return child

    def collect(self, child: Worker) -> None:
        self.absorb(child)
        with self._child_lock:
            self._children.remove(child)

    def absorb(self, child: Worker) -> None:
        with self._child_lock:
            for key in ("calls", "tokens"):
                self.budget.used[key] += child.budget.used[key] - child._counted[key]
                child._counted[key] = child.budget.used[key]
                for slot, counts in child.by_role.items():
                    self.by_role[slot][key] += counts[key]
                    counts[key] = 0
            self.unknown |= child.unknown
            for phase, cost in child.by_phase.items():
                self.by_phase[phase].update(cost)
            child.by_phase.clear()

    def spent(self) -> dict:
        with self._child_lock:
            phases = dict(self.base.get("by_phase", {}))
            cached = self.base.get("cache_read", 0)
            for phase, cost in self.by_phase.items():
                total = Counter(phases.get(phase, {}))
                total.update(cost)
                phases[phase] = dict(total)
                cached += cost["cache_read"]
            return {**super().spent(), "by_role": ui_roles.totals(self.base.get("by_role", {}), self.by_role),
                    **({"by_phase": phases} if phases else {}),
                    **({"cache_read": cached} if cached else {})}

    def live(self) -> dict | None:
        with self._child_lock:
            for child in self._children:
                if live := child.live():
                    return live
            return super().live() or ({"phase": self._children[0].phase} if self._children else None)

    def cancel(self) -> None:
        super().cancel()
        with self._child_lock:
            for child in self._children:
                child.cancel()

    def admit(self, run: dict) -> None:
        pass

    def ended(self, stop: refactor.Stop) -> None:
        if stop.reason == "cancelled" and not runtime.stopping.is_set():
            self.home.removed(self.repo, self.rid)   # a person's stop; after a restart the worktree waits for `[재개]`


