"""Ordered measurement chapters, retained intermediate evidence and the owner's independent workbench."""

from __future__ import annotations

from fnmatch import fnmatchcase
import json
import ntpath
import re
import secrets
import shutil
import stat
import tempfile
import threading
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PureWindowsPath

from fastapi import HTTPException

from common import masked, swap
from . import oneshot_state
from .oneshot_slice import current_defects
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
        if not isinstance(key, str) or not re.fullmatch(SLUG, key) or key in ids or key == FINAL:
            raise ValueError("chapters의 id는 서로 다른 소문자로 시작하는 짧은 이름이어야 합니다.")
        ids.add(key)
    rows = [descriptor(r, ids, episodes, metrics, smoke) for r in value]
    by_id = {r['id']: r for r in rows}
    for row in rows:
        if (parent := row.get('parent')) and by_id[parent].get('parent'):
            raise ValueError('세부 단계의 상위 단계는 최상위 단계로 지정하세요.')
    return list(ordered(rows))


def binding_lists(row, result):
    for key in ("task_patterns", "ai_stages", "cache_key_inputs"):
        items = row.get(key, [])
        if not isinstance(items, list) or not all(isinstance(i, str) and 0 < len(i) <= 256 for i in items):
            raise ValueError(f"{key}에는 문자열 목록을 지정하세요.")
        if items:
            result[key] = items


def stage_fields(row, result, ids, owns):
    for key in ("parent", "description", "flow", "stage_command"):
        if key in row:
            if not isinstance(row[key], str) or not row[key].strip() or len(row[key]) > 2000:
                raise ValueError(f"{key} 값을 확인하세요.")
            result[key] = row[key]
    if "parent" in row and (row["parent"] not in ids or row["parent"] == row["id"]):
        raise ValueError("상위 단계를 확인하세요.")
    if "stage_command" in row and (not owns or not row.get("episode") or not row.get("cache_key_inputs")
                                   or reserved(row["id"])):
        raise ValueError("단독 실행에는 episode, owns, cache_key_inputs가 필요합니다.")


def artifact_fields(row, result):
    if "artifacts" in row:
        if not isinstance(row["artifacts"], list) or not all(artifact_valid(a) for a in row["artifacts"]):
            raise ValueError("단계 산출물의 경로와 형식을 확인하세요.")
        result["artifacts"] = row["artifacts"]
    if "artifact" in row:
        if not artifact_valid(row["artifact"]):
            raise ValueError("artifact의 상대 경로와 파일 형식을 확인해 주세요.")
        result["artifact"] = {k: v for k, v in row["artifact"].items() if k in ("path", "kind", "summary")}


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
    binding_lists(row, result)
    stage_fields(row, result, ids, owns)
    artifact_fields(row, result)
    return result


FINAL = "final-verify"
TITLES = {"receiving": "입력 받기", "separating": "목소리 분리", "diarizing": "화자 구분", "converting": "음성 변환",
          "separate-tiger": "TIGER 음원 분리", "separate-bsrnn": "BSRNN 음원 분리", "overlap": "겹친 음성 찾기",
          "extract": "음성 추출", "synth-index-tts2": "목소리 합성", "seed-vc": "음색 변환"}


def automatic(plan, observed):
    rows, used = [], {FINAL}
    episode_ids = {e['id'] for e in plan.get('episodes', [])}
    for e in plan.get("episodes", []):
        episode, previous, parent = e["id"], [], None
        for task in observed:
            prefix, _, suffix = task["id"].partition(":")
            if prefix != episode and prefix in episode_ids:
                parent = None
            if prefix != episode and not (prefix == "stage" and parent):
                continue
            if not re.fullmatch(SLUG, suffix) or len(rows) >= 100:
                continue
            key = suffix.replace("_", "-")
            if key in used:
                key = f"step-{len(rows)}-{key}"
            used.add(key)
            row = dict(id=key, title=TITLES.get(key, f"작업 · {suffix}"), episode=episode,
                       depends_on=previous, task_patterns=[task["id"]])
            if prefix == "stage":
                row["parent"] = parent
                if previous == [parent]:
                    row["depends_on"] = rows[-1]["depends_on"]
            else:
                parent = key
            rows.append(row)
            previous = [key]
        if not previous:
            key = episode if episode not in used else f"episode-{len(rows)}"
            used.add(key)
            rows.append(dict(id=key, title=f"실측 · {episode}", episode=episode, metrics=e["metrics"],
                             episode_summary=True))
    return rows


def newest(o, *groups, chapter_id=None):
    return max((r for group in groups for r in o.get(group) or [] if r.get("head") == o.get("built_head")
                and (chapter_id is None or r.get("chapter_id") == chapter_id)),
               key=lambda r: r.get("ts", 0), default=None)


def run_folder(base, record):
    folder = record.get("folder")
    try:
        if relative(folder) and "/" not in folder and plain(base, stat.S_IFDIR) and plain(base / folder, stat.S_IFDIR):
            return base / folder
    except OSError:
        pass
    return None


def current_folders(base, o, *groups):
    records = (r for group in groups for r in o.get(group) or [] if r.get("head") == o.get("built_head"))
    for record in sorted(records, key=lambda r: r.get("ts", 0), reverse=True):
        if folder := run_folder(base, record):
            yield record, folder


def stage_folders(base, o):
    """The latest retained test per chapter since the last full run or cut on this build."""
    boundary = newest(o, "measures", "cut_measures")
    folders = {}
    for record, folder in current_folders(base, o, "stage_tests"):
        if boundary and record.get("ts", 0) <= boundary.get("ts", 0):
            break
        folders.setdefault(record.get("chapter_id"), folder)
    return folders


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
            if path in (oneshot_state.STATE, "data/" + oneshot_state.STATE):
                value = strict(oneshot_state.snapshot_text(file, limit=2**20))
            else:
                value = strict(file.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def tasks(state):
    items = (state or {}).get("tasks")
    return [t for t in items if isinstance(t, dict) and isinstance(t.get("id"), str)] if isinstance(items, list) else []


def matches(row, task):
    key = row.get("smoke_stage", row["id"])
    return any(fnmatchcase(task, p) for p in row.get("task_patterns") or [key, "*/" + key, "*:" + key])


def derive_chapters(plan, spec, run_record=None, run_dir=None):
    observed = tasks(document(run_dir, "program-logs/oneshot-state.json")) + tasks(run_record)
    if not run_dir and spec.get("app_data"):
        observed += tasks(document(spec["app_data"], "oneshot-state.json"))
    derived = "chapters" not in plan
    rows = automatic(plan, observed) if derived else list(ordered(plan["chapters"]))
    result = []
    for row in rows:
        item = {"depends_on": [], "owns": [], "metrics": [], **row, "derived": derived}
        episodes = [e["id"] for e in plan.get("episodes", []) if set(e["metrics"]).intersection(item["metrics"])]
        if len(episodes) == 1:
            item.setdefault("episode", episodes[0])
        result.append(item)
    if observed and result:
        result[0]["_tasks"] = observed
    return result


def results(base):
    rows = document(base, "chapters.json").get("chapters")
    if not isinstance(rows, list):
        return {}
    return {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)}


def artifacts(base, result, hide, *, declarations=()):
    items = result.get("artifacts")
    seen = set()
    for item in [*(items if isinstance(items, list) else []), *declarations]:
        if not artifact_valid(item) or not safe_file(base, item["path"]):
            continue
        name = item.get("name", Path(item["path"]).name)
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]{1,100}", name) or name in (".", ".."):
            continue
        if name in seen or masked(name, hide) != name or masked(item["path"], hide) != item["path"]:
            continue
        seen.add(name)
        yield dict(name=name, kind=item["kind"], path=item["path"], summary=masked(item.get("summary", ""), hide)[:500])


def declarations(chapter):
    folder = f"stages/{chapter['id']}/intermediate/"
    for item in [*chapter.get("artifacts", []), chapter.get("artifact")]:
        if artifact_valid(item):
            yield item
            if not item["path"].startswith(folder):
                yield {**item, "path": folder + Path(item["path"]).name}


def stage_artifacts(base, chapter, result, hide):
    key = chapter["id"]
    folder = f"stages/{key}/intermediate/"
    for item in artifacts(base, result, hide, declarations=declarations(chapter)):
        if item["path"].startswith(folder) and 0 < (base / item["path"]).stat().st_size <= MAX_CLIP:
            yield item


def checkpoints(output, plan, episode, target, hide):
    if not (plan.get("dev_ui") and target):
        return ""
    manifest = results(output)
    for row in plan["chapters"]:
        key = row["id"]
        if row.get("episode") != episode or key != target or not row.get("artifacts"):
            continue
        item = manifest.get(key, {})
        if not any(stage_artifacts(output, row, item, hide)) or not isinstance(item.get("ok"), bool):
            return f"{key} 단계의 chapters.json 판정과 실제 intermediate 산출물이 필요합니다."
        if item.get("error") or not item["ok"]:
            return f"{key} 단계의 chapters.json 검증을 통과하지 못했습니다."
    return ""


def retained_artifacts(base, chapter, result, hide):
    # Older runs kept a declared output in place, before capture wrote an artifact list.
    declared = () if "artifacts" in result else (chapter.get("artifact"),)
    return artifacts(base, result, hide, declarations=declared)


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
        rows = derive_chapters(plan, {})
        for extra in manifest.keys() - {r["id"] for r in rows}:
            if re.fullmatch(SLUG, extra):
                rows.append({"id": extra})
        for row in rows:
            if row.get("episode", episode) != episode:
                continue
            key = row["id"]
            result = manifest.get(key, {})
            data = evidence(result, hide)
            previous = self.rows.get(key, {})
            files = list(previous.get("artifacts", []))
            self.append_files(output, row, result, files, hide)
            if previous.get("ok") is False:
                data = previous
            if files or data:
                self.rows[key] = {**previous, **data, "id": key, "artifacts": files}

    def append_files(self, output, row, result, files, hide):
        names = {f["name"] for f in files}
        for item in artifacts(output, result, hide, declarations=declarations(row)):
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
        if not 0 < (size := source.stat().st_size) <= MAX_CLIP:
            return None
        if not self.temp:
            self.temp = tempfile.TemporaryDirectory(dir=output.parent, ignore_cleanup_errors=True)
        target = Path(self.temp.name) / (secrets.token_hex(12) + source.suffix.lower())
        if source.suffix.lower() in TEXT:
            written(target, preview(source, hide))
        else:
            staged(target, lambda part: copy_media(source, part, size))
        return {**item, "path": "intermediate/" + target.name}

    def finish(self, out, failed):
        try:
            if not self.rows or not plain(out, stat.S_IFDIR):
                return failed
            if self.temp:
                source, target = Path(self.temp.name), out / "intermediate"
                try:
                    source.replace(target)
                except OSError:
                    # A reader can keep the directory in place on Windows.
                    target.mkdir()
                    for file in source.iterdir():
                        if not plain(file):
                            raise OSError("Invalid captured file")
                        shutil.copyfile(file, target / file.name)
            written(out / "chapters.json", json.dumps({"chapters": list(self.rows.values())}, ensure_ascii=False))
            return failed
        except OSError as exc:
            return f"챕터 결과를 보관하지 못했습니다 ({type(exc).__name__}). 디스크를 확인하고 다시 실측하세요."
        finally:
            if self.temp:
                self.temp.cleanup()


def observations(rows, record, events, live, metrics, ignored):
    for key, row in rows.items():
        owned = set(row.get("metrics", [])) - ignored
        event = events.get(row.get("episode"), {})
        if (key in record.get("cached_chapters", []) or owned and all(metrics.get(m) for m in owned)
                or not record.get("chapter_id") and event.get("ok") and not owned):
            row["verdict"] = True
        if not live.get("ended") and (live.get("chapter_id") == key or
                row.get("episode_summary") and live.get("episode") == row.get("episode") and not event.get("ok")):
            row["verdict"] = "running"


def manifest_verdicts(rows, manifest, final):
    for key, result in manifest.items():
        row = rows.get(key, final)
        if result.get("ok") is False or result.get("error"):
            row["errors"].append(result.get("error") or result.get("summary") or f"{key} 단계 실패")
        elif result.get("ok") is True and key in rows:
            row["verdict"] = True


def task_verdicts(rows, observed, final):
    for task in observed:
        hits = [r for r in rows.values() if matches(r, task["id"])]
        exact = [r for r in hits if task["id"] in r.get("task_patterns", [])]
        if exact:
            hits = exact
        row = hits[0] if len(hits) == 1 else final
        if task.get("state") == "failed":
            row["errors"].append(task.get("error") or f"{task['id']} 실패")
        elif row is not final and task.get("state") == "running":
            row["verdict"] = "running"
            percent = task.get("percent")
            if type(task.get("total")) is int and task["total"] > 0 and type(task.get("progress")) is int:
                percent = round(100 * task["progress"] / task["total"])
            if type(percent) in (int, float) and 0 <= percent <= 100:
                row["percent"] = percent
        elif task.get("state") == "done" and row is not final:
            row.setdefault("verdict", True)


def live_episode(rows, live):
    if live.get("episode") and not live.get("ended") and not any(r.get("verdict") == "running" for r in rows.values()):
        current = next((r for r in rows.values() if r.get("episode") == live["episode"] and not r.get("verdict")), None)
        if current:
            current["verdict"] = "running"


def metric_failures(rows, plan, metrics, final):
    for key in dict.fromkeys([*(m["id"] for m in plan.get("metrics", [])), *metrics]):
        hits = [r for r in rows.values() if key in r.get("metrics", []) and not r.get("episode_summary")]
        if len(hits) != 1:
            if metrics.get(key) is False or not any(key in r.get("metrics", []) for r in rows.values()):
                final["metrics"].append(key)
            row = final
        else:
            row = hits[0]
        if metrics.get(key) is False:
            row["failed_metrics"].append(key)


def ai_findings(rows, source, final):
    for channel in ("ear", "eye"):
        report = source.get(channel) or {}
        episode = report.get("episode") or source.get("id")
        findings = report.get("major") or []
        for f in findings:
            hits = [r for r in rows.values() if (not episode or r.get("episode", episode) == episode)
                    and set(r.get("ai_stages", [])).intersection([f.get("stage"), f.get("kind")])]
            row = hits[0] if len(hits) == 1 else final
            row["errors"].append(channel + " · " + " · ".join(str(f[k]) for k in
                                 ("stage", "kind", "heard", "watched", "seen", "expected", "why", "original", "output")
                                 if f.get(k)))
        if (report.get("majors") or 0) > len(findings):
            final["errors"].append(f"{channel} · 큰 문제 {report['majors']}개")


def other_failures(source, record, isolated, final, live):
    for field in ("contract_error", "error", "watch", "disk_error", "runtime_error", "why"):
        if source.get(field):
            isolated["errors"].append(source[field])
    failed_cases = [str(c.get("case")) for c in source.get("contract_results") or [] if c.get("outcome") != "passed"]
    if failed_cases:
        final["errors"].append("실측 후 계약 검사 실패 · " + ", ".join(failed_cases))
    if source.get("contracts_passed") is False and not source.get("contract_error"):
        final["errors"].append("실측 후 계약 검사 실패")
    if source is not record and not live and source.get('ok') is False and not source.get('error'):
        isolated['errors'].append(f"{source['id']} 에피소드 실패")
    if reason := source.get("input_error"):
        final["errors"].append(reason.get("why") or reason.get("asked") or "실측 입력 확인 필요")


def final_verdict(rows, chapters, record, plan, metrics, ignored, final, isolated):
    if (record.get("status") in ("failed", "input") or record.get("stage_passed") is False or record.get("code")) and not any(
            r["errors"] or r["failed_metrics"] for r in [*rows.values(), final]):
        isolated["errors"].append("실측 실패 · " + str(record.get("episode") or "최종 검증"))
    if final["metrics"] or final["errors"] or final.get("verdict") or not rows or plan.get('mapped') or any(r.get("derived") for r in chapters):
        if record.get("status") in ("passed", "owner") or set(final["metrics"]) - ignored and all(
                metrics.get(m) for m in final["metrics"] if m not in ignored):
            final.setdefault("verdict", True)
        rows[FINAL] = final


def bind(chapters, record, manifest, live, observed, plan):
    rows = {r["id"]: dict(r, errors=[], failed_metrics=[]) for r in chapters}
    ignored = {m["id"] for m in plan.get("metrics", []) if m.get("person") and record.get("mode") == "auto"}
    metrics = {m["id"]: m.get("ok") for m in record.get("metrics") or []
               if not (record.get("mode") == "auto" and m.get("person")) and m["id"] not in ignored}
    final = dict(id=FINAL, title="최종 결과 검증", owns=[], metrics=[], errors=[], failed_metrics=[],
                 depends_on=[k for k in rows if not any(k in r.get("depends_on", []) for r in chapters)])
    events = {e["id"]: e for e in record.get("episodes") or []}
    observations(rows, record, events, live, metrics, ignored)
    manifest_verdicts(rows, manifest, final)
    task_verdicts(rows, observed, final)
    live_episode(rows, live)
    metric_failures(rows, plan, metrics, final)
    isolated = rows.get(record.get("chapter_id"), final)
    for source in [record, *events.values()]:
        ai_findings(rows, source, final)
        other_failures(source, record, isolated, final, live)
    final_verdict(rows, chapters, record, plan, metrics, ignored, final, isolated)
    for row in rows.values():
        if row["errors"] or row["failed_metrics"]:
            row["verdict"] = False
    return list(rows.values())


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
        return pin.get("chapter_id") if pin.get("run_n", n) == n and pin.get("head") in (None, record.get("head")) else None
    return pin


def classify(row, verdict, root, resolved, blocked):
    if row["id"] == root:
        return "root_cause"
    if root and (verdict is False or not blocked.isdisjoint(row.get("depends_on", []))):
        return "cascaded"
    if verdict == "running":
        return "running"
    return "resolved" if verdict is True and resolved.issuperset(row.get("depends_on", [])) else "pending"


def observed_tasks(live, chapters, record, run_dir):
    return tasks(live) or (chapters and chapters[0].get("_tasks")) or tasks(record) or tasks(
        document(run_dir, "program-logs/oneshot-state.json"))


def analyze_chapters(chapters, plan, run_record=None, run_dir=None, live_state=None, workbench=None, *,
                     hide=None, spec=None):
    record, live = run_record or {}, live_state or {}
    observed = observed_tasks(live, chapters, record, run_dir)
    manifest = live.get("chapter_results") or results(run_dir)
    chapters = bind(chapters, record, manifest, live, observed, plan)
    root = pinned = pin_for(workbench or {}, record, spec)
    root, feedback = attributed(spec, record, chapters, pinned)
    resolved, blocked, rows = set(), set(), []
    for row in ordered(chapters):
        key = row["id"]
        result = manifest.get(key, {})
        state = classify(row, row.pop("verdict", None), root, resolved, blocked)
        error = "\n".join(dict.fromkeys(str(e) for e in row.pop("errors")))
        row.pop("_tasks", None)
        item = {**row, "state": state, "failed": bool(error or row["failed_metrics"] or result.get("ok") is False), "summary": evidence(result, hide).get("summary", ""),
                "error": masked(error, hide), "artifacts": list(retained_artifacts(run_dir, row, result, hide))}
        if state == "root_cause":
            blocked.add(key)
        elif state == "resolved":
            resolved.add(key)
        elif state == "cascaded":
            item["blocked_by"] = root
            blocked.add(key)
        rows.append(item)
    return dict(chapters=rows, triage_required=bool(feedback and not root), unattributed_feedback=feedback, root_cause=root, pinned_cause=pinned, resolved_count=len(resolved), total_count=len(rows),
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
    for other in rows:
        if other is not root and (other.get("error") or other.get("failed_metrics")):
            detail = ", ".join(other["failed_metrics"])
            lines.append(f"Related evidence ({other['id']}): {detail} {other['error']}".strip())
    if analysis.get("pin_note"):
        lines.append("Owner's pin: " + analysis["pin_note"])
    for case in analysis.get("focus_cases", []):
        if case.get("chapter_id") == root["id"] and case.get("status") == "active":
            lines.append("Focused example: " + json.dumps(case, ensure_ascii=False))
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


def diagnosis(spec, last, folder, board, planned):
    plan = planned(spec, last)
    rows = derive_chapters(plan, spec, last, folder)
    return analyze_chapters(rows, plan, last, folder, workbench=board, spec=spec)


def repair_note(spec, last, folder, root, planned):
    try:
        board = load_workbench(root, spec["repo"])
        analysis = diagnosis(spec, last, folder, board, planned)
        pin = board["pinned_causes"].get(pin_key(spec, last.get("n")))
        note = pin.get("note") if isinstance(pin, dict) and pin_for(board, last, spec) else ""
        return repair_focus_text(dict(analysis, focus_cases=board["focus_cases"], pin_note=note))
    except (HTTPException, OSError, KeyError, ValueError):
        return "Check the failed measurement and its final verification evidence first.\n\n"


def collect(live, output, plan, episode, hide):
    if capture := live.get("capture"):
        try:
            capture.collect(output, plan, episode, hide)
        except OSError:
            pass  # Optional diagnostics must not prevent reading the episode report.
        live["chapter_results"] = capture.rows.copy()


def attributed(spec, record, chapters, root):
    o = (spec or {}).get("oneshot", {})
    pending = outstanding(o)
    feedback = [w["text"] for w in pending if not w.get("chapter_id")]
    owner = record.get("owner") or {}
    if owner.get("approve") is False and (not record.get("diagnosis") or record["diagnosis"].get("ambiguous")):
        feedback.append(owner.get("note") or "주인 거절")
    root = root or next((w["chapter_id"] for w in reversed(pending) if w.get("chapter_id")), None)
    if root in {c["id"] for c in chapters}:
        return root, feedback
    if feedback:
        return None, feedback
    if chapters:
        # Break ties between independent failures by ID while keeping the display in plan order.
        # A failed subtask identifies the cause more precisely than its parent summary.
        parents = {r.get("parent") for r in chapters if r.get("verdict") is False}
        candidates = ordered(sorted(chapters, key=lambda c: (c["id"] in parents, c["id"])))
        root = next((c["id"] for c in candidates if c.get("verdict") is False), None)
    return root, feedback


def outstanding(o):
    active = set(current_defects(o))
    return [w for w in o.get("told") or [] if isinstance(w, dict) and w.get("defect") and w.get("text") in active
            and not w.get("triage_promoted")
            and (not o.get("active_slice") or w.get("slice") == o["active_slice"])
            and (not w.get("diagnosis") or w["diagnosis"].get("ambiguous"))]
