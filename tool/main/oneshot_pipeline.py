"""Read-only pipeline analysis. Completed OMM snapshots are immutable per built commit."""

import json
import re
import shutil
import tempfile
import threading
from pathlib import Path, PurePosixPath

import yaml

from common import errorlog

from . import architecture, oneshot_chapter_engine as engine, runtime, specs

lock = threading.Lock()
states = {}
RESERVED = set("end subgraph graph flowchart class classdef click style linkstyle direction default call href interpolate".split())


def slug(value):
    name = re.sub("[^a-z0-9]+", "-", value.lower()).strip("-")
    if not re.match("[a-z]", name) or name in RESERVED or engine.reserved(name):
        name = "node-" + (name or "step")
    return name


def snapshot(spec, head):
    if not re.fullmatch("[a-f0-9]{7,64}", head or "") or not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", spec["repo"]):
        return None
    return engine.workbench_path(specs.SPECS, spec["repo"]).parent / "omm" / head / "pipeline"


def korean(value):
    return isinstance(value, str) and re.search("[가-힣]", value)


def validate(nodes, plan):
    rows = engine.declared_chapters(nodes, plan["episodes"], plan["metrics"], plan.get("smoke"))
    declared = {r["id"]: r for r in plan.get("chapters", [])}
    by_id = {r["id"]: r for r in rows}
    if not declared.keys() <= by_id.keys():
        raise ValueError("Missing declared chapter")
    for row in rows:
        key = row["id"]
        if key != slug(key) or key == engine.FINAL or not row.get("episode") or not all(
                korean(row.get(k)) for k in ("title", "description", "flow")):
            raise ValueError("Expected Korean title, description and flow, episode and safe kebab-case ID")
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
    if {r["episode"] for r in rows} != {e["id"] for e in plan["episodes"]}:
        raise ValueError("Missing episode")
    result = list(engine.ordered(rows))
    if len(json.dumps(result, ensure_ascii=False, indent=2).encode("utf8")) > 2**20:
        raise ValueError("Pipeline metadata exceeds the reader limit")
    return result


def label(text):
    return re.sub(r'["<>|\\\[\]{}&%\r\n]', " ", text)[:85]


def diagram(rows):
    lines = ["graph TD"]
    ids = {r["id"] for r in rows}
    for r in rows:
        source = next(iter(r.get("owns", [])), ".wiki/measure.json")
        lines.append(f'  {slug(r["id"])}["{label(r["title"])}\\n{label(source)}"]')
    for row in rows:
        for parent in row.get("depends_on", []):
            if parent in ids:
                lines.append(f'  {slug(parent)} -->|"{label(row.get("flow", "처리 결과"))}"| {slug(row["id"])}')
    return "\n".join(lines) + "\n"


def episode_title(episode):
    return episode["what"][:80] if korean(episode.get("what")) else f"실측 흐름 · {episode['id']}"


def pages(rows, plan):
    for e in plan["episodes"]:
        key = e["id"]
        relevant = [r for r in rows if r.get("episode", key) == key]
        parents = {r["id"]: r.get("parent") or r["id"] for r in relevant}
        top = {r["id"]: {**r, "depends_on": []} for r in relevant if not r.get("parent")}
        for row in relevant:
            target = parents[row["id"]]
            if target not in top:
                continue
            deps = top[target]["depends_on"]
            for dep in row.get("depends_on", []):
                if dep in parents and parents[dep] != target and parents[dep] not in deps:
                    deps.append(parents[dep])
        for parent in [None, *top]:
            group = [r for r in relevant if r.get("parent") == parent] if parent else list(top.values())
            if group:
                yield dict(episode=key, parent=parent, title=top[parent]["title"] if parent else episode_title(e),
                           diagram=diagram(group), ids=[r["id"] for r in group],
                           nodes={slug(r['id']): r['id'] for r in group})


def publish(target, rows, plan):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        base = Path(temp) / "pipeline"
        base.mkdir()
        by_id = {r["id"]: r for r in rows}
        def write(folder, title, description, chart):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "meta.yaml").write_text(yaml.safe_dump({"title": title}, allow_unicode=True), encoding="utf8")
            (folder / "description.md").write_text(description + "\n", encoding="utf8")
            (folder / "diagram.mmd").write_text(chart, encoding="utf8")

        summary = [dict(id=e["id"], title=episode_title(e)) for e in plan["episodes"]]
        if len(set(slug(r["id"]) for r in summary)) != len(summary):
            raise ValueError("Duplicate episode path")
        write(base, "실측 파이프라인", "에피소드를 선택해 처리 단계와 데이터 흐름을 확인하세요.", diagram(summary))
        for page in pages(rows, plan):
            folder = base / slug(page["episode"])
            if page["parent"]:
                folder /= page["parent"]
            description = "\n\n".join(f"## {by_id[k]['title']}\n\n{by_id[k]['description']}" for k in page["ids"])
            write(folder, page["title"], description, page["diagram"])
        (base / "bindings.json").write_text(json.dumps({"nodes": rows}, ensure_ascii=False, indent=2), encoding="utf8")
        base.replace(target)


def bound(spec, head, plan):
    target = snapshot(spec, head)
    saved = engine.document(target, "bindings.json")
    if saved:
        try:
            return {**plan, "chapters": validate(saved["nodes"], plan), "mapped": True}
        except (KeyError, TypeError, ValueError):
            pass
    return plan


def generate(spec, head, plan, model, effort):
    from . import oneshot_front, oneshot_measure
    root, target = Path(spec["worktree"]), snapshot(spec, head)
    if not plan:
        plan = engine.historical(spec, {"head": head}, oneshot_measure.planned)
        if not plan["metrics"]:
            raise ValueError("Missing measurement plan")
    previous = next((m["head"] for m in reversed(spec["oneshot"].get("measures") or [])
                     if m.get("head") != head and (prior := snapshot(spec, m.get("head"))) and
                     (prior / "bindings.json").exists()), None)
    if not previous and target.parent.parent.exists():
        snapshots = [p for p in target.parent.parent.glob("*/pipeline/bindings.json")
                     if snapshot(spec, p.parents[1].name) and p.parents[1].name != head]
        if snapshots:
            previous = max(snapshots, key=lambda p: p.stat().st_mtime).parents[1].name
    old = engine.document(snapshot(spec, previous), "bindings.json").get("nodes", []) if previous else []
    files = []
    if old:
        diff = specs.sh(["git", "diff", "--name-only", "--no-renames", "-z", previous, head], root)
        if diff.returncode:
            old = []
        else:
            files = [f for f in diff.stdout.split("\0") if f and not architecture.read_tools.private(Path(f))]
    touched = {r["id"] for r in old if any(PurePosixPath(f).full_match(p) for p in r["owns"] for f in files)}
    if ".wiki/measure.json" in files:
        touched.update(r["id"] for r in old)
    if old and not files:
        rows = validate(old, plan)
    else:
        ask = dict(changed=files, existing=[r["id"] for r in old], affected=[r for r in old if r["id"] in touched])
        # Repair and publication can already be on a different commit when the owner opens the run.
        with tempfile.TemporaryDirectory() as temp:
            oneshot_front.unpacked(root, Path(temp), head, include=lambda p: not architecture.read_tools.private(p))
            reply = architecture.answered(Path(temp), model, effort, runtime.stopping,
                                          json.dumps(ask, ensure_ascii=False), "oneshot-pipeline")
        nodes = reply["nodes"]
        if old and any(k in ask["existing"] and k not in touched for k in
                       [*(r["id"] for r in nodes), *reply.get("removed", [])]):
            raise ValueError("Unrelated chapter changed")
        merged = {r["id"]: r for r in old if r["id"] not in reply.get("removed", [])}
        if len({r["id"] for r in nodes}) != len(nodes):
            raise ValueError("Duplicate stage")
        merged.update({r["id"]: r for r in nodes})
        rows = validate(list(merged.values()), plan)
    publish(target, rows, plan)


def ensure(spec, head, plan):
    target = snapshot(spec, head)
    if not target or not spec.get("worktree"):
        return "fallback"
    with lock:
        if (target / "bindings.json").is_file():
            return "ready"
        if target in states:
            return states[target]
        try:
            settings = architecture.settings()
        except (OSError, ValueError):
            return "fallback"
        role = (spec["oneshot"].get("models") or {}).get("spec") or {}
        model = settings["omm_model"] or role.get("model")
        effort = settings["omm_effort"] if settings["omm_model"] else role.get("effort")
        if not model:
            return "fallback"

        def run():
            try:
                generate(spec, head, plan, model, effort)
                states[target] = "ready"
            except Exception as exc:
                states[target] = "failed"
                errorlog.record('oneshot-pipeline', ValueError(type(exc).__name__), repo=spec['repo'])

        states[target] = "generating"
        try:
            threading.Thread(target=run, daemon=True, name="oneshot-pipeline").start()
        except RuntimeError:
            states.pop(target, None)
            return "fallback"
        return "generating"


def sync(spec):
    """Only while the README turn holds the worktree. Never replace existing documentation."""
    from . import oneshot_spec
    source = snapshot(spec, spec["oneshot"].get("built_head"))
    if not source or not engine.safe_file(source, "bindings.json"):
        return ""
    root = Path(spec["worktree"])
    target = oneshot_spec.within(root.resolve(), ".omm", "pipeline")
    if not target or target.exists():
        return ""
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        folder = Path(temp) / "pipeline"
        for path in source.rglob("*"):
            if path.name not in {"diagram.mmd", "description.md", "meta.yaml", "bindings.json"}:
                continue
            name = path.relative_to(source).as_posix()
            if not engine.safe_file(source, name) or any(slug(k) != k for k in name.split("/")[:-1]):
                raise ValueError("Invalid pipeline document")
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, folder / name)
        folder.replace(target)
    return ("\nThe server has placed the Korean pipeline documentation in .omm/pipeline/. "
            "Check it for secrets and include it with the README commit.\n")
