"""UI workers: one parent owns cancellation, live progress and accounting of concurrent HTML turns."""

from __future__ import annotations

import sys
import threading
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

    def spent(self) -> dict:
        with self._child_lock:
            return {**super().spent(), "by_role": ui_roles.totals(self.base.get("by_role", {}), self.by_role)}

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


