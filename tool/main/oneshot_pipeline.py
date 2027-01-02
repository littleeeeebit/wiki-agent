"""Read-only pipeline analysis. Completed OMM snapshots are immutable per built commit."""

import json
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

import yaml

from common import errorlog

from . import architecture, oneshot_chapter_engine as engine, oneshot_front, oneshot_measure_plan, oneshot_spec, runtime, specs
from . import oneshot_pipeline_map as pipeline_map
from .oneshot_pipeline_map import korean, saved, slug, validate

lock = threading.Lock()
states = {}
RETRY_SECONDS = 60


def snapshot(spec, head):
    return pipeline_map.snapshot(specs.SPECS, spec, head)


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
                flow = row.get("edge_flows", {}).get(parent, row.get("flow", "처리 결과"))
                lines.append(f'  {slug(parent)} -->|"{label(flow)}"| {slug(row["id"])}')
    return "\n".join(lines) + "\n"


def episode_title(episode):
    return episode["what"][:80] if korean(episode.get("what")) else f"실측 흐름 · {episode['id']}"


def overview(relevant):
    parents = {r["id"]: r.get("parent") or r["id"] for r in relevant}
    top = {r["id"]: {**r, "depends_on": [], "edge_flows": {}} for r in relevant if not r.get("parent")}
    for row in relevant:
        target = parents[row["id"]]
        if target not in top:
            continue
        deps = top[target]["depends_on"]
        flows = top[target]["edge_flows"]
        for dep in row.get("depends_on", []):
            source = parents.get(dep)
            if not source or source == target:
                continue
            if source not in deps:
                deps.append(source)
            flow = row.get("edge_flows", {}).get(dep)
            if flow and (row["id"] == target or source not in flows):
                flows[source] = flow
    if engine.FINAL in top:
        connect_final(top)
    return top


def connect_final(top):
    # Keep the engine's leaf dependencies intact for failure propagation.
    upstream = {dep for key, row in top.items() if key != engine.FINAL for dep in row["depends_on"]}
    sinks = [key for key in top if key != engine.FINAL and key not in upstream]
    if sinks:
        final = top[engine.FINAL]
        final["depends_on"] = sinks
        final["edge_flows"] = {key: label for key, label in final["edge_flows"].items() if key in sinks}


def pages(rows, plan):
    for e in plan["episodes"]:
        key = e["id"]
        relevant = [r for r in rows if r.get("episode", key) == key]
        top = overview(relevant)
        for parent in [None, *top]:
            group = [r for r in relevant if r.get("parent") == parent] if parent else list(top.values())
            if group:
                yield dict(episode=key, parent=parent, title=top[parent]["title"] if parent else episode_title(e),
                           diagram=diagram(group), ids=[r["id"] for r in group],
                           nodes={slug(r['id']): r['id'] for r in group})


def install(base, target):
    # Windows cannot replace a populated directory. Keep the old snapshot recoverable until the swap succeeds.
    if not target.exists():
        base.replace(target)
        return
    backup = target.with_name(f".pipeline-{base.parent.name}")
    target.rename(backup)
    try:
        base.replace(target)
    except OSError:
        backup.rename(target)
        raise
    shutil.rmtree(backup, ignore_errors=True)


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
        (base / "bindings.json").write_text(pipeline_map.bindings(rows), encoding="utf8")
        install(base, target)


def bound(spec, head, plan):
    return pipeline_map.bound(specs.SPECS, spec, head, plan)


def previous_head(spec, head, target):
    for run in reversed(spec["oneshot"].get("measures") or []):
        prior = run.get("head")
        if prior != head and saved(snapshot(spec, prior)):
            return prior
    files = target.parent.parent.glob("*/pipeline/bindings.json")
    for path in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True):
        prior = path.parents[1].name
        if prior != head and saved(snapshot(spec, prior)):
            return prior
    return None


def changes(root, spec, head, target):
    previous = previous_head(spec, head, target)
    if not previous:
        return [], [], set()
    old = saved(snapshot(spec, previous)).get("nodes", [])
    diff = specs.sh(["git", "diff", "--name-only", "--no-renames", "-z", previous, head], root)
    if diff.returncode:
        return [], [], set()
    files = [f for f in diff.stdout.split("\0") if f and not architecture.read_tools.private(Path(f))]
    touched = {r["id"] for r in old if any(PurePosixPath(f).full_match(p) for p in r["owns"] for f in files)}
    if ".wiki/measure.json" in files:
        touched.update(r["id"] for r in old)
    return old, files, touched


def update_nodes(old, reply, allowed):
    nodes, removed = reply["nodes"], reply.get("removed") or []
    merged = {r["id"]: r for r in old}
    ids = {r["id"] for r in nodes}
    if len(ids) != len(nodes):
        raise ValueError("Duplicate stage")
    if (ids | set(removed)).intersection(merged) - allowed:
        raise ValueError("Unrelated chapter changed")
    for key in removed:
        merged.pop(key, None)
    merged.update({r["id"]: r for r in nodes})
    return list(merged.values())


def proposed(root, model, effort, ask, old, allowed, plan):
    reply = architecture.answered(root, model, effort, runtime.stopping,
                                  json.dumps(ask, ensure_ascii=False), "oneshot-pipeline")
    try:
        return validate(update_nodes(old, reply, allowed), plan)
    except (KeyError, TypeError, ValueError) as exc:
        raise architecture.Invalid(str(exc)) from exc


def generate(spec, head, plan, model, effort):
    root, target = Path(spec["worktree"]), snapshot(spec, head)
    if not plan:
        plan = oneshot_measure_plan.planned(root, spec, head)
    if plan.get("display_only"):
        return
    old, files, touched = changes(root, spec, head, target)
    if old and not touched:
        return publish(target, validate(old, plan), plan)
    allowed = touched | {r["id"] for r in old if touched.intersection(r["depends_on"])}
    ask = dict(changed=files, existing=[r["id"] for r in old], affected=[r for r in old if r["id"] in allowed])
    # Use the same committed sources for the initial answer and its single correction.
    # Unpack beside the app-owned snapshot rather than system TEMP, whose parents can be unreadable on Windows.
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        oneshot_front.unpacked(root, Path(temp), head, include=lambda p: not architecture.read_tools.private(p))
        try:
            rows = proposed(Path(temp), model, effort, ask, old, allowed, plan)
        except architecture.Invalid as exc:
            ask["rejected"] = str(exc)
            rows = proposed(Path(temp), model, effort, ask, old, allowed, plan)
    publish(target, rows, plan)


def ensure(spec, head, plan):
    target = snapshot(spec, head)
    if not target or not spec.get("worktree") or (plan or {}).get("display_only"):
        return "fallback"
    if saved(target):
        return "ready"
    try:
        settings = architecture.settings()
    except (OSError, ValueError):
        return "fallback"
    role = (spec["oneshot"].get("models") or {}).get("spec") or {}
    model = settings["omm_model"] or role.get("model")
    effort = settings["omm_effort"] if settings["omm_model"] else role.get("effort")
    if not model:
        return "fallback"
    with lock:
        state, choice, retry = states.get(target, (None, None, 0))
        if state == "generating" or (choice == (model, effort) and time.monotonic() < retry):
            return state
        if saved(target):
            return "ready"
        states[target] = ("generating", (model, effort), 0)
        try:
            threading.Thread(target=run, args=(target, spec, head, plan, model, effort),
                             daemon=True, name="oneshot-pipeline").start()
        except RuntimeError:
            states.pop(target, None)
            return "fallback"
        return "generating"


def run(target, spec, head, plan, model, effort):
    try:
        generate(spec, head, plan, model, effort)
    except Exception as exc:
        with lock:
            states[target] = ("failed", (model, effort), time.monotonic() + RETRY_SECONDS)
        errorlog.record("oneshot-pipeline", ValueError(errorlog.redact(str(exc))), repo=spec["repo"])
    else:
        with lock:
            states.pop(target, None)


def sync(spec):
    """Only while the README turn holds the worktree. Never replace existing documentation."""
    source = snapshot(spec, spec["oneshot"].get("built_head"))
    if not saved(source):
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
