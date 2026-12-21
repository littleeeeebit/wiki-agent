"""Validate pipeline bindings independently of the generation service."""

import json
import re

from . import oneshot_chapter_engine as engine

RESERVED = set("end subgraph graph flowchart class classdef click style linkstyle direction default call href interpolate".split())


def slug(value):
    name = re.sub("[^a-z0-9]+", "-", value.lower()).strip("-")
    if not re.match("[a-z]", name) or name in RESERVED or engine.reserved(name):
        name = "node-" + (name or "step")
    return name


def snapshot(root, spec, head):
    if not re.fullmatch("[a-f0-9]{7,64}", head or "") or not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", spec["repo"]):
        return None
    return engine.workbench_path(root, spec["repo"]).parent / "omm" / head / "pipeline"


def korean(value):
    return isinstance(value, str) and re.search("[가-힣]", value)


def validate_node(row, declared, by_id, plan):
    key = row["id"]
    if key != slug(key) or key == engine.FINAL or not row.get("episode") or not all(
            korean(row.get(k)) for k in ("title", "description", "flow")):
        raise ValueError("Expected Korean title, description and flow, episode and safe kebab-case ID")
    row.pop("artifact", None)  # Only a committed declaration can name an in-place legacy file.
    row.pop("stage_command", None)
    row.pop("cache_key_inputs", None)
    if key in declared:
        row.update({k: v for k, v in declared[key].items() if k not in ("title", "description", "flow")})
    episode = next(e for e in plan["episodes"] if e["id"] == row["episode"])
    if not set(row["metrics"]) <= set(episode["metrics"]):
        raise ValueError("Metric belongs to another episode")
    if parent := row.get("parent"):
        if by_id[parent].get("parent") or by_id[parent].get("episode") != row["episode"]:
            raise ValueError("Invalid drill-down")
    for field in ("task_patterns", "ai_stages", "artifacts"):
        row.setdefault(field, [])


def validate(nodes, plan):
    rows = engine.declared_chapters(nodes, plan["episodes"], plan["metrics"], plan.get("smoke"))
    declared = {r["id"]: r for r in plan.get("chapters", [])}
    by_id = {r["id"]: r for r in rows}
    if not declared.keys() <= by_id.keys():
        raise ValueError("Missing declared chapter")
    for row in rows:
        validate_node(row, declared, by_id, plan)
    if {r["episode"] for r in rows} != {e["id"] for e in plan["episodes"]}:
        raise ValueError("Missing episode")
    result = list(engine.ordered(rows))
    if len(json.dumps(result, ensure_ascii=False, indent=2).encode("utf8")) > 2**20:
        raise ValueError("Pipeline metadata exceeds the reader limit")
    return result


def bound(root, spec, head, plan):
    target = snapshot(root, spec, head)
    saved = engine.document(target, "bindings.json")
    if saved:
        try:
            return {**plan, "chapters": validate(saved["nodes"], plan), "mapped": True}
        except (KeyError, TypeError, ValueError):
            pass
    return plan
