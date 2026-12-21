"""Ordered measurement chapters, retained intermediate evidence and the owner's independent workbench."""

from __future__ import annotations

import json
import ntpath
import re
import secrets
import stat
import tempfile
import threading
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PureWindowsPath

from fastapi import HTTPException

from common import masked, swap
from .oneshot_evidence_files import MAX_CLIP, MAX_CLIPS, plain, staged, strict, written

SLUG = r"[a-z][a-z0-9_-]{0,40}"
FOCUS = "ONESHOT_FOCUS_CASES"
LIMIT = 256 * 1024
MEDIA = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
         ".flac": "audio/flac", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
         ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
TEXT = {".txt", ".json", ".jsonl", ".md", ".log", ".srt", ".vtt"}
workbench_lock = threading.RLock()


def reserved(part):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part.replace("*", "x").replace("?", "x"))
    return PureWindowsPath(part).is_reserved()


def relative(path):
    return (isinstance(path, str) and 0 < len(path) <= 512 and not re.search(r'[:\\\x00-\x1f]', path)
            and all(p and p not in (".", "..") and not p.endswith((" ", ".")) and not reserved(p)
                    for p in path.split("/")))


def artifact_valid(item):
    if not isinstance(item, dict) or not relative(item.get("path")) or not isinstance(item.get("summary", ""), str):
        return False
    if "*" in item["path"] or "?" in item["path"]:
        return False
    suffix = Path(item["path"]).suffix.lower()
    return (item.get("kind") in ("text", "json") if suffix in TEXT
            else suffix in MEDIA and item.get("kind") == MEDIA[suffix].split("/")[0])


def ordered(rows):
    graph = {r["id"]: r.get("depends_on", []) for r in rows}
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError("chapters 의존 순환 — " + " → ".join(exc.args[1])) from None
    remaining = {r["id"]: r for r in rows}
    while remaining:  # Prefer declaration order among ready chapters, including newly ready ones.
        ready = next(k for k in remaining if remaining.keys().isdisjoint(graph[k]))
        yield remaining.pop(ready)


def references(row, key, allowed):
    values = row.get(key, [])
    if not isinstance(values, list) or not all(isinstance(x, str) and x in allowed for x in values):
        raise ValueError(f"{row['id']}의 {key}에 등록된 이름만 적어 주세요.")
    return values


def optional(value, episodes, metrics, smoke):
    return {"chapters": declared_chapters(value["chapters"], episodes, metrics, smoke)} if "chapters" in value else {}


def declared_chapters(value, episodes, metrics, smoke):
    if not isinstance(value, list) or not value:
        raise ValueError("chapters에 챕터를 하나 이상 적어 주세요.")
    ids = set()
    for row in value:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not re.fullmatch(SLUG, key) or key in ids:
            raise ValueError("chapters의 id는 서로 다른 소문자로 시작하는 짧은 이름이어야 합니다.")
        ids.add(key)
    rows = [descriptor(r, ids, episodes, metrics, smoke) for r in value]
    return list(ordered(rows))


def descriptor(row, ids, episodes, metrics, smoke):
    title = row.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 80:
        raise ValueError("챕터 제목을 80자 이내로 적어 주세요.")
    owns = row.get("owns", [])
    if not isinstance(owns, list) or not all(relative(p) and p.strip() for p in owns):
        raise ValueError("owns에 저장소 안의 경로 패턴을 적어 주세요.")
    result = dict(id=row["id"], title=title.strip(), depends_on=references(row, "depends_on", ids),
                  owns=owns, metrics=references(row, "metrics", {m["id"] for m in metrics}))
    for key, collection in (("episode", episodes), ("smoke_stage", (smoke or {}).get("stages", []))):
        if key in row:
            if row[key] not in [x["id"] for x in collection]:
                raise ValueError(f"{row['id']}의 {key}를 찾을 수 없습니다.")
            result[key] = row[key]
    if "artifact" in row:
        if not artifact_valid(row["artifact"]):
            raise ValueError("artifact의 상대 경로와 파일 형식을 확인해 주세요.")
        result["artifact"] = {k: v for k, v in row["artifact"].items() if k in ("path", "kind", "summary")}
    return result


def matches(key, text):
    return re.search(r"(?<![a-z0-9])" + re.escape(key) + r"(?![a-z0-9])", text.lower()) is not None


def automatic(plan):
    stages = (plan.get("smoke") or {}).get("stages", [])
    episodes = plan.get("episodes", [])
    if len(stages) < 2:
        return [dict(id=e["id"], title=e.get("what") or e["id"], episode=e["id"], metrics=e["metrics"],
                     owns=[], depends_on=[]) for e in episodes]
    rows = [dict(id=s["id"], title=s["id"], smoke_stage=s["id"], owns=s.get("owns", []), metrics=[],
                 depends_on=[stages[i-1]["id"]] if i else []) for i, s in enumerate(stages)]
    for m in plan.get("metrics", []):
        episode = next((e for e in episodes if m["id"] in e["metrics"]), {})
        for text in (m["id"], m.get("what", ""), episode.get("id", ""), episode.get("what", "")):
            hits = [r for r in rows if matches(r["id"], text)]
            if len(hits) == 1:
                hits[0]["metrics"].append(m["id"])
                break
            if hits:
                break  # A later episode label cannot disambiguate a cross-stage metric.
    return rows


def run_folder(base, record):
    folder = record.get("folder")
    try:
        if relative(folder) and "/" not in folder and plain(base, stat.S_IFDIR) and plain(base / folder, stat.S_IFDIR):
            return base / folder
    except OSError:
        pass
    return None


def safe_file(base, path):
    if not base or not relative(path):
        return None
    try:
        base = Path(base)
        if not plain(base, stat.S_IFDIR):
            return None
        current = base
        for part in path.split("/")[:-1]:
            current /= part
            if not plain(current, stat.S_IFDIR):
                return None
        file = base / path
        if plain(file) and file.resolve().is_relative_to(base.resolve()):
            return file
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def document(base, path):
    try:
        if (file := safe_file(base, path)) and file.stat().st_size <= 2**20:
            value = strict(file.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def tasks(state):
    items = (state or {}).get("tasks")
    return [t for t in items if isinstance(t, dict) and isinstance(t.get("id"), str)] if isinstance(items, list) else []


def task_state(row, observed):
    key = row.get("smoke_stage", row["id"])
    matching = [t for t in observed if matches(key, t["id"])]
    for state in ("failed", "running", "done"):
        for task in matching:
            if task.get("state") == state:
                error = task.get("error")
                return state, error if state == "failed" and isinstance(error, str) else ""
    return None, ""


def derive_chapters(plan, spec, run_record=None, run_dir=None):
    observed = tasks(document(run_dir, "program-logs/oneshot-state.json")) + tasks(run_record)
    if not run_dir and spec.get("app_data"):
        observed += tasks(document(spec["app_data"], "oneshot-state.json"))
    derived = "chapters" not in plan
    rows = automatic(plan) if derived else list(ordered(plan["chapters"]))
    result = []
    for row in rows:
        item = {"depends_on": [], "owns": [], "metrics": [], **row, "derived": derived}
        episodes = [e["id"] for e in plan.get("episodes", []) if set(e["metrics"]).intersection(item["metrics"])]
        if len(episodes) == 1:
            item.setdefault("episode", episodes[0])
        if observed:
            item["task_state"], item["task_error"] = task_state(row, observed)
        result.append(item)
    return result


def results(base):
    rows = document(base, "chapters.json").get("chapters")
    if not isinstance(rows, list):
        return {}
    return {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}


def artifacts(base, chapter, result, hide):
    items = result.get("artifacts")
    seen = set()
    for item in [*(items if isinstance(items, list) else []), chapter.get("artifact")]:
        if not artifact_valid(item) or not safe_file(base, item["path"]):
            continue
        name = item.get("name", Path(item["path"]).name)
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]{1,100}", name) or name in (".", ".."):
            continue
        if name in seen or masked(name, hide) != name or masked(item["path"], hide) != item["path"]:
            continue
        seen.add(name)
        yield dict(name=name, kind=item["kind"], path=item["path"], summary=masked(item.get("summary", ""), hide)[:500])


def evidence(result, hide):
    data = {k: masked(result[k], hide)[:2000] for k in ("summary", "error") if isinstance(result.get(k), str)}
    if type(result.get("ok")) is bool:
        data["ok"] = result["ok"]
    return data


def preview(file, hide):
    overlap = max(map(len, hide), default=0) * 4
    with file.open("rb") as stream:
        raw = stream.read(LIMIT + overlap + 1)
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    safe = masked(text, hide).encode("utf-8")
    if overlap and len(raw) > LIMIT + overlap:
        safe = safe[:-overlap]  # A short replacement can pull an incomplete trailing secret into the preview.
    return safe[:LIMIT].decode("utf-8", errors="ignore")


def copy_media(source, part, size):
    # Limit the read as well as the initial stat in case the producer keeps writing.
    with source.open("rb") as reader, part.open("xb") as writer:
        while size:
            chunk = reader.read(min(size, 1024 * 1024))
            if not chunk:
                raise OSError("Incomplete artifact")
            writer.write(chunk)
            size -= len(chunk)
        if reader.read(1):
            raise OSError("Artifact changed during capture")


class Capture:
    """Snapshot each episode before the next command replaces its output or the listener discards it."""

    def __init__(self):
        self.rows = {}
        self.temp = None
        self.sources = set()

    def collect(self, output, plan, episode, hide):
        manifest = results(output)
        if not manifest and "chapters" not in plan:
            return
        for row in derive_chapters(plan, {}):
            if row.get("episode", episode) != episode:
                continue
            key = row["id"]
            result = manifest.get(key, {})
            data = evidence(result, hide)
            previous = self.rows.get(key, {})
            files = list(previous.get("artifacts", []))
            self.append_files(output, row, result, files, hide)
            if files or data:
                self.rows[key] = {**previous, **data, "id": key, "artifacts": files}

    def append_files(self, output, row, result, files, hide):
        names = {f["name"] for f in files}
        for item in artifacts(output, row, result, hide):
            if len(self.sources) >= MAX_CLIPS:
                break
            source = (row["id"], output / item["path"])
            if source in self.sources or item["name"] in names:
                continue
            try:
                copied = self.copy(output, item, hide)
            except OSError:
                continue
            if copied:
                files.append(copied)
                self.sources.add(source)
                names.add(item["name"])

    def copy(self, output, item, hide):
        source = safe_file(output, item["path"])
        if not source:
            return None
        if source.suffix.lower() not in TEXT and not 0 < (size := source.stat().st_size) <= MAX_CLIP:
            return None
        if not self.temp:
            self.temp = tempfile.TemporaryDirectory(dir=output.parent)
        target = Path(self.temp.name) / (secrets.token_hex(12) + source.suffix.lower())
        if source.suffix.lower() in TEXT:
            written(target, preview(source, hide))
        else:
            staged(target, lambda part: copy_media(source, part, size))
        return {**item, "path": "intermediate/" + target.name}

    def finish(self, out, failed):
        try:
            if failed or not self.rows:
                return failed
            if self.temp:
                Path(self.temp.name).replace(out / "intermediate")
            written(out / "chapters.json", json.dumps({"chapters": list(self.rows.values())}, ensure_ascii=False))
            return ""
        except OSError as exc:
            return f"챕터 결과를 보관하지 못했습니다 ({type(exc).__name__}). 디스크를 확인하고 다시 실측하세요."
        finally:
            if self.temp:
                self.temp.cleanup()


def checks(chapter, plan, record, result, live):
    auto = record.get("mode") == "auto"
    reported = record.get("metrics") or []
    ignored = {m["id"] for m in [*plan.get("metrics", []), *reported] if auto and m.get("person")}
    owned = set(chapter.get("metrics", [])) - ignored
    metrics = [m for m in reported if m["id"] in owned]
    failed = [m["id"] for m in metrics if m.get("ok") is False]
    if "ok" in result:
        return result["ok"], failed, result.get("error", "")
    if failed or metrics and len(metrics) == len(owned) and all(m.get("ok") for m in metrics):
        return not failed, failed, result.get("error", "")
    if chapter.get("metrics") and not owned:
        return None, [], ""
    return fallback(chapter, record, live)


def fallback(chapter, record, live):
    state, error = task_state(chapter, tasks(live))
    if not state:
        state, error = chapter.get("task_state"), chapter.get("task_error", "")
    episode = chapter.get("episode")
    event = next((e for e in record.get("episodes") or [] if e["id"] == episode), {})
    if state:
        return {"failed": False, "done": True, "running": "running"}[state], [], error
    if live and not event and not live.get("ended") and (live.get("chapter_id") == chapter["id"]
                                          or episode and live.get("episode") == episode):
        return "running", [], ""
    why = event.get("error") or event.get("contract_error") or ""
    if not why and episode and episode == record.get("episode"):
        why = record.get("error") or ""
    return (False if why else event.get("ok")), [], why


def pin_key(spec, n):
    # Measurement numbers restart in each slice. Only unsliced runs own the legacy numeric keys.
    o = (spec or {}).get("oneshot") or {}
    if sid := o.get("active_slice"):
        return f"{o.get('run', '')}:{sid}:{n}"
    return str(n)


def pin_for(workbench, record, spec=None):
    n = record.get("n")
    key = pin_key(spec, n)
    pin = workbench.get("pinned_causes", {}).get(key)
    if not pin and key == str(n):
        pin = workbench.get("pinned_root_cause")
    if isinstance(pin, dict):
        return pin.get("chapter_id") if pin.get("run_n", n) == n else None
    return pin


def classify(row, verdict, root, resolved, blocked):
    if row["id"] == root:
        return "root_cause"
    if root and (verdict is False or not blocked.isdisjoint(row.get("depends_on", []))):
        return "cascaded"
    if verdict == "running":
        return "running"
    return "resolved" if verdict is True and resolved.issuperset(row.get("depends_on", [])) else "pending"


def observations(chapters, run_dir, live):
    if live or any("task_state" in row for row in chapters):
        return live
    return {"tasks": tasks(document(run_dir, "program-logs/oneshot-state.json"))}


def analyze_chapters(chapters, plan, run_record=None, run_dir=None, live_state=None, workbench=None, *,
                     hide=None, spec=None):
    record = run_record or {}
    live_state = observations(chapters, run_dir, live_state)
    manifest = (live_state or {}).get("chapter_results") or results(run_dir)
    details = {c["id"]: evidence(manifest.get(c["id"], {}), hide) for c in chapters}
    outcomes = {c["id"]: checks(c, plan, record, details[c["id"]], live_state) for c in chapters}
    root = pinned = pin_for(workbench or {}, record, spec)
    if root not in outcomes:
        # Break ties between independent failures by ID while keeping the display in plan order.
        candidates = ordered(sorted(chapters, key=lambda c: c["id"]))
        root = next((c["id"] for c in candidates if outcomes[c["id"]][0] is False), None)
    resolved, blocked, rows = set(), set(), []
    for row in ordered(chapters):
        key = row["id"]
        result = manifest.get(key, {})
        verdict, failed, error = outcomes[key]
        state = classify(row, verdict, root, resolved, blocked)
        item = {**row, "state": state, "failed_metrics": failed, "summary": details[key].get("summary", ""),
                "error": masked(error, hide), "artifacts": list(artifacts(run_dir, row, result, hide))}
        item.pop("task_error", None)
        if state == "root_cause":
            blocked.add(key)
        elif state == "resolved":
            resolved.add(key)
        elif state == "cascaded":
            item["blocked_by"] = root
            blocked.add(key)
        rows.append(item)
    return dict(chapters=rows, root_cause=root, pinned_cause=pinned, resolved_count=len(resolved), total_count=len(rows),
                derived=any(r.get("derived") for r in rows))


def repair_focus_text(analysis):
    if not analysis["root_cause"]:
        return ""
    rows = analysis["chapters"]
    root = next(c for c in rows if c["id"] == analysis["root_cause"])
    later = [c["id"] for c in rows if c["state"] == "cascaded"]
    lines = [f"Repair this upstream chapter first: {root['id']} ({root['title']})."]
    for key, label in (("owns", "Owned paths"), ("failed_metrics", "Failing metrics")):
        if root.get(key):
            lines.append(f"{label}: {', '.join(root[key])}")
    if why := root.get("error") or root.get("summary"):
        lines.append(f"Observed evidence: {why}")
    if later:
        lines.append(f"Ignore cascaded chapters until this cause is fixed, then recheck: {', '.join(later)}.")
    return "\n".join(lines) + "\n\n"


def workbench_path(root, repo):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", repo):
        raise HTTPException(404, "저장소를 찾지 못했습니다.")
    return root / repo / "eval-workbench.json"


def load_workbench(root, repo):
    with workbench_lock:
        path = workbench_path(root, repo)
        try:
            if not path.exists():
                return dict(version=1, focus_cases=[], pinned_causes={})
            if plain(path.parent, stat.S_IFDIR) and plain(path):
                data = strict(path.read_text(encoding="utf-8"))
                if (isinstance(data, dict) and data.get("version") == 1 and "history" not in data
                        and isinstance(data.get("focus_cases"), list) and isinstance(data.get("pinned_causes"), dict)):
                    return data
        except (ValueError, OSError, RecursionError):
            pass
        raise HTTPException(409, "eval-workbench.json을 확인해 주세요. 기존 파일은 그대로 두었습니다.")


def save_workbench(root, repo, data):
    with workbench_lock:
        path = workbench_path(root, repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        load_workbench(root, repo)
        if not plain(path.parent, stat.S_IFDIR):
            raise HTTPException(409, "집중 테스트를 보관할 수 없습니다.")
        text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as part:
            temporary = Path(part.name)
        try:
            temporary.write_text(text, encoding="utf-8", newline="\n")
            swap(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def focus_env(root, repo, episode, env):
    env.pop(FOCUS, None)
    try:
        cases = load_workbench(root, repo)["focus_cases"]
    except HTTPException:
        return  # The workbench screen reports a conflicting legacy task. Measurement can still run.
    for case in cases:
        if isinstance(case, dict) and case.get("status") == "active" and case.get("episode_id") in (None, "", episode):
            env[FOCUS] = str(workbench_path(root, repo).absolute())
            break


def repair_note(spec, last, folder, root, planned):
    try:
        plan = planned(Path(spec["worktree"]), spec, last["head"])
        board = load_workbench(root, spec["repo"])
        rows = derive_chapters(plan, spec, last, folder)
        return repair_focus_text(analyze_chapters(rows, plan, last, folder, workbench=board, spec=spec))
    except (HTTPException, OSError, KeyError, ValueError):
        return ""  # A historical plan can be unavailable during repair.


def collect(live, output, plan, episode, hide):
    if capture := live.get("capture"):
        try:
            capture.collect(output, plan, episode, hide)
        except OSError:
            pass  # Optional diagnostics must not prevent reading the episode report.
        live["chapter_results"] = capture.rows.copy()
