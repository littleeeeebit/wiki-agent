"""Plan 18: a real measurement runs its plan's episodes in order and stops at the first that fails.

`docs/plans/oneshot/18-real-measurement-episodes.md` is the design. Each episode is one run of the measuring
command with `ONESHOT_EPISODE` naming it, against the whole real input, while the program keeps running; its
`minutes` only guard a hang. The next measurement by the server starts at the episode that failed, and a pass
that did not start at the first is followed by a whole pass (`oneshot_measure.result`).
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

from . import oneshot_build, oneshot_measure_app as product, specs
from .oneshot_kept import RUNNING, plain, strict


def first_episode(o: dict, plan: dict, how: str) -> int:
    """Where this measurement starts: the server's own at the episode the last one failed in, while the plan still
    has it; the owner's, and every other, at the first."""

    ids = [e["id"] for e in plan["episodes"]]
    return ids.index(o["episode_from"]) if how == "auto" and o.get("episode_from") in ids else 0


def folded(raw: Path, merged: dict, episode: str) -> bool:
    """The episode's `report.json` of metrics folded into `merged` and removed, so the next episode writes its own;
    `False`, the file left as it is, when it is not such a report (an input error, or no JSON object)."""

    try:
        if not plain(raw / "report.json"):
            return False
        value = strict((raw / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(value, dict) or "input_error" in value or not isinstance(value.get("metrics"), dict):
        return False
    merged["metrics"].update(value["metrics"])
    if notes := str(value.get("notes") or "").strip():
        merged["notes"].append(f"[{episode}] {notes}")
    (raw / "report.json").unlink()
    return True


def episodes_run(repo: str, plan: dict, o: dict, tree: Path, raw: Path, env: dict, halt, hide: dict[str, str],
                 how: str, record: dict) -> tuple:
    """The plan's episodes in order from `first_episode`, the program kept running between them, each its own run of
    the measuring command with `ONESHOT_EPISODE` naming it and its own hang guard. It stops at the first episode that
    does not pass; `{out}/report.json` is then every metric measured so far (or that episode's input error, as
    written). Returns `(code, output, cut, episode ids run)` of the last episode run."""

    from .oneshot_measure import report_of   # it imports this module

    episodes = plan["episodes"]
    first = first_episode(o, plan, how)
    command = oneshot_build.run_as(plan["measure"]["command"].replace(
        "{out}", oneshot_build.literal(raw.as_posix())), o, tree)
    record |= {"from": episodes[first]["id"], "episodes": []}
    code, texts, cut, ran, merged = None, [], None, [], {"metrics": {}, "notes": []}
    for e in episodes[first:]:
        RUNNING[repo].update(cut=time.time(), episode=e["id"])   # when the episode began
        # No bound on how long it works (owner, 2026-12-01): only `minutes` with no output at all is a hang.
        code, said, cut = specs.gate(command, tree, halt, env={**env, product.EPISODE: e["id"]}, timeout=math.inf,
                                     idle=e["minutes"] * 60, hide=hide)
        texts.append(f"[{e['id']}]\n{(said or '').strip()}")
        ran.append(e["id"])
        found = report_of(raw, {**plan, "metrics": [m for m in plan["metrics"] if m["id"] in e["metrics"]]}, hide, env)
        judged = [m for m in found.get("metrics") or [] if how == "owner" or not m["person"]]
        ok = not (cut or code or halt.is_set() or found.keys() - {"metrics", "notes"}) and all(m["ok"] for m in judged)
        record["episodes"].append({"id": e["id"], "ok": ok})
        if not folded(raw, merged, e["id"]) or not ok:
            break
    if not (raw / "report.json").exists():   # what was measured, as one report to keep
        (raw / "report.json").write_text(json.dumps({"metrics": merged["metrics"], "notes": "\n".join(
            merged["notes"])}, ensure_ascii=False), encoding="utf-8")
    return code, "\n\n".join(texts), cut, ran
