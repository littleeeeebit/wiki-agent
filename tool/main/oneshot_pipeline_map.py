"""Validate pipeline bindings independently of the generation service."""

import json
import re

from . import oneshot_chapter_engine as engine

SCHEMA_VERSION = 2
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


def saved(target):
    data = engine.document(target, "bindings.json")
    if data.get("schema_version") == SCHEMA_VERSION and isinstance(data.get("nodes"), list) and data["nodes"]:
        return data
    return {}


def check_flow(key, label):
    if not korean(label) or len(label) > 28 or "→" in label or "->" in label or "\n" in label:
        raise ValueError(f"{key}: use a short Korean data label (max 28 characters, no arrows)")


def check_edges(row, edges, proposed):
    key = row["id"]
    check_flow(f"{key}.flow", row["flow"])
    dependencies = set(row["depends_on"])
    if not isinstance(edges, dict) or not edges.keys() <= dependencies.union(proposed):
        raise ValueError(f"{key}.edge_flows must map dependency IDs to Korean labels")
    for parent, label in edges.items():
        check_flow(f"{key}.edge_flows[{parent}]", label)
        if parent in dependencies:
            row.setdefault("edge_flows", {})[parent] = label


def check_episode(episode, rows):
    members = [r for r in rows if r["episode"] == episode["id"]]
    top = {r["id"] for r in members if not r.get("parent")}
    if len(top) == 1 and len(members) > 1:
        raise ValueError(f"{episode['id']}: promote the real processing stages out of the single wrapper node")
    total = len(episode["metrics"])
    if len(top) < 4 or total < 10:
        return
    check_distribution(members, total)


def check_distribution(members, total):
    owners = {r["id"]: r.get("parent") or r["id"] for r in members}
    measured = {owners[r["id"]] for r in members if r["metrics"]}
    edges = [(d, r["id"]) for r in members for d in r["depends_on"] if d in owners]
    upstream = {d for d, _ in edges}
    stages = {owners[d] for d, child in edges if owners[d] != owners[child]}
    empty = sorted(k for k in stages - measured if not {"setup", "account"}.intersection(k.split("-")))
    if not empty:
        return
    # Several children may each own a different part of the output quality.
    for row in members:
        key = row["id"]
        if key not in upstream and owners[key] not in stages and len(row["metrics"]) * 5 > total * 3:
            raise ValueError(f"{key}: over 60% of episode metrics on one terminal stage. "
                             f"Assign quality metrics to the responsible stages, including {empty}")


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
    edges = {r["id"]: r.get("edge_flows", {}) for r in nodes}
    for row in rows:
        proposed = row["depends_on"]
        validate_node(row, declared, by_id, plan)
        check_edges(row, edges[row["id"]], proposed)
    if {r["episode"] for r in rows} != {e["id"] for e in plan["episodes"]}:
        raise ValueError("Missing episode")
    for episode in plan["episodes"]:
        check_episode(episode, rows)
    result = list(engine.ordered(rows))
    if len(bindings(result).encode("utf8")) > 2**20:
        raise ValueError("Pipeline metadata exceeds the reader limit")
    return result


def bindings(rows):
    return json.dumps({"schema_version": SCHEMA_VERSION, "nodes": rows}, ensure_ascii=False, indent=2)


def bound(root, spec, head, plan):
    if data := saved(snapshot(root, spec, head)):
        try:
            return {**plan, "chapters": validate(data["nodes"], plan), "mapped": True}
        except (KeyError, TypeError, ValueError):
            pass
    return plan
