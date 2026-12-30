"""Read recorded screen geometry, action identity and requested changes without loading routes."""

import json
import math
import re
from pathlib import Path

HEIGHT = 1080
PHONE_HEIGHT = 812
DIFF = 20_000   # a candidate's change from the base, as far as a turn reads it


def viewport(route: dict, width: int) -> tuple[int, int]:
    """Host window dimensions, or the PC/phone viewport for this width."""

    return tuple(route["size"]) if route.get("size") else (width, PHONE_HEIGHT if width < 768 else HEIGHT)


def actions_of(screen: dict) -> list[dict]:
    """A screen's actions, as the critic listed them with its composition verdict."""

    return (screen.get("composition") or {}).get("actions") or []


def action_keys(action, actions):
    """Keep a contextual link distinct from a navigation link to the same destination."""
    own = set(action["keys"])
    shared = {key for other in actions if other["id"] != action["id"]
              for key in other["keys"] if key.startswith("href:")}
    return own - shared or own


def valid_box(box) -> bool:
    return (isinstance(box, list) and len(box) == 4
            and all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in box)
            and box[2] > 0 and box[3] > 0)


def box_rows(picture: Path) -> list:
    try:
        sidecar = picture.with_suffix(".boxes.json")
        if sidecar.resolve().parent != picture.parent.resolve():
            return []
        rows = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, list) and len(r) >= 7 and valid_box(r[:4])
            and all(isinstance(v, str) for v in r[4:8])]


def box_attributes(row):
    return dict(re.findall(r'\s([\w-]+)="([^"]*)"', row[7].split(">", 1)[0])) if len(row) >= 8 else {}


def requested_edits(item, names):
    """Keep the design intent through visual review and repairs, without replaying live HTML."""
    request = item.get("request") or {}
    if request.get("scope") == "problems":
        for previous in reversed(item.get("rounds") or []):
            request = previous.get("request") or {}
            if request.get("scope") != "problems":
                break
    edits = []
    for t in request.get("targets") or []:
        name = t.get("screen") or request.get("screen")
        if name in names:
            edits.append(dict(screen=name, picked_width=t.get("width"), tag=t.get("tag"),
                              label=t.get("text", "")[:80], note=t.get("note") or request.get("text", ""),
                              donor=(t.get("take") or request.get("take") or {}).get("part")))
    return edits
