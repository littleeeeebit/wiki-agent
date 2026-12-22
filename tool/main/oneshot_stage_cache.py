"""Content-addressed stage handoffs. Only a committed measurement can opt into execution."""

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from common import is_junction

from . import oneshot_chapter_engine as engine
from .oneshot_cache_keys import SKIPPED, digest
from .oneshot_evidence_files import plain, written

VARIABLES = ("ONESHOT_CHAPTER_ID", "ONESHOT_STAGE_IN", "ONESHOT_STAGE_OUT", "ONESHOT_STAGE_CACHE_DIR")


def keys(files, plan, o, env):
    rows = plan.get("chapters", [])
    owned = {r["id"]: sorted((f, blob) for f, blob in files.items()
                            if any(PurePosixPath(f).full_match(p) for p in r["owns"])) for r in rows}
    shared = sorted(set(files.items()).difference(*owned.values()))
    shared = [(f, b) for f, b in shared if not f.startswith(SKIPPED)]
    # Only public input values may enter the digest. Credentials rotate via smoke_revision.
    public = {x["env"]: env.get(x["env"]) for x in plan["inputs"] if x.get("kind") == "text"}
    base = digest("stage-v2", shared, o.get("smoke_revision"), public, o.get("ai_eval", "auto"), plan.get("serve"),
                  plan.get("app"), plan.get("measure"))
    definitions = {m["id"]: m for m in plan["metrics"]}
    evaluations = {e["id"]: e.get("evaluation") for e in plan["episodes"]}
    result = {}
    for r in engine.ordered(rows):
        key = r["id"]
        deps = r["depends_on"]
        if r.get("stage_command") and owned[key] and all(d in result for d in deps):
            result[key] = digest(base, key, r["episode"], [result[d] for d in deps], owned[key], r["stage_command"],
                                 r["cache_key_inputs"], [definitions[m] for m in r["metrics"]], evaluations[r["episode"]])
    return result


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def files_under(folder):
    if not plain(folder, stat.S_IFDIR):
        raise ValueError("Invalid cache directory")
    for child in folder.iterdir():
        if plain(child, stat.S_IFDIR):
            yield from files_under(child)
        elif plain(child):
            yield child
        else:
            raise ValueError("Invalid cache file")


def cached(folder, key, *, reusable_only: bool = False) -> bool:
    try:
        if not plain(folder.parent, stat.S_IFDIR):
            return False
        done = engine.document(folder, ".stage-done")
        if reusable_only and done.get("reusable") is not True:
            return False
        files = done.get("files")
        if done.get("key") != key or not isinstance(files, dict) or "chapters.json" not in files or len(files) < 2:
            return False
        return files == {file.relative_to(folder).as_posix(): checksum(file) for file in files_under(folder)
                         if file != folder / ".stage-done"}
    except (OSError, ValueError, RecursionError):
        return False


def prune(root, keep=None):
    """Without current keys, retire only the previous run's unverified checkpoints."""
    try:
        if not plain(root, stat.S_IFDIR):
            return
        if keep is not None:
            prune_entries(root, keep)
        checkpoints = root / "checkpoints"
        if plain(checkpoints, stat.S_IFDIR):
            if keep is None:
                keep = {p.name for p in checkpoints.iterdir() if engine.document(p, ".stage-done").get("reusable") is True}
            prune_entries(checkpoints, {name for name in keep if not (root / name).exists()})
    except OSError:
        pass  # A busy cache must not interrupt a measurement.


def prune_entries(root, keep):
    for folder in root.iterdir():
        if folder.name not in keep and re.fullmatch("[a-f0-9]{64}", folder.name):
            discard(folder)


def discard(folder):
    if engine.document(folder, ".stage-done").get("key") == folder.name:
        shutil.rmtree(folder, ignore_errors=True)


def install(stage, dest, name, reusable):
    target = dest / name
    if os.path.lexists(target):
        # Only full-run caches had a verdict before the reusable marker existed.
        if not reusable or cached(target, name, reusable_only=dest.name == "checkpoints"):
            return
        if plain(target, stat.S_IFDIR):
            shutil.rmtree(target)
        elif is_junction(target):
            target.rmdir()
        else:
            target.unlink()
    stage.replace(target)


def publish(root, name, output, key, halt, hide=None, *, reusable: bool = True):
    base = output / "stages" / key / "intermediate"
    root.mkdir(exist_ok=True)
    if not all(plain(p, stat.S_IFDIR) for p in (root, output, base.parent.parent, base.parent)):
        return
    with tempfile.TemporaryDirectory(dir=root) as temp:
        stage = Path(temp) / "output"
        stage.mkdir()
        files = {}
        for file in files_under(base):
            if halt is not None and halt.is_set():
                return
            path = file.relative_to(base.parent).as_posix()
            if not engine.relative(path):
                raise ValueError("Invalid cache file")
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if not 0 < file.stat().st_size <= engine.MAX_CLIP:
                raise ValueError("Invalid checkpoint size")
            if hide and file.suffix.lower() in engine.TEXT:
                from common import masked
                text = file.read_text(encoding="utf8")
                if masked(text, hide) != text:
                    if halt is not None:
                        raise ValueError("Private checkpoint")
                    written(target, masked(text, hide))
                    files[path] = checksum(target)
                    continue
            shutil.copyfile(file, target)
            files[path] = checksum(target)
        if files and (halt is None or not halt.is_set()):
            written(stage / "chapters.json", json.dumps({"chapters": [{"id": key, "ok": True}]}))
            files["chapters.json"] = checksum(stage / "chapters.json")
            written(stage / ".stage-done", json.dumps(dict(key=name, files=files, reusable=reusable)))
            install(stage, root, name, reusable)


def verified_rows(cache, output, episode, metrics):
    manifest = engine.results(output)
    passed = {m["id"] for m in metrics if m.get("ok") is True}
    for row in cache["rows"]:
        key = row["id"]
        result = manifest.get(key, {})
        required = set(row["metrics"]) - cache["person"]
        if (row.get("episode") == episode and key in cache["keys"] and result.get("ok") is True
                and not result.get("error") and required <= passed):
            yield row


def with_checkpoints(cache, plan, folder, hide):
    if not cache:
        cache = dict(root=folder / "stage-cache", rows=plan["chapters"], keys={}, person=set())
        prune(cache["root"])
    return {**cache, "dev_ui": True, "hide": hide}


def completed(cache, output, episode, hide):
    if cache.get("target"):
        return
    # A cut has no metric verdict. Preserve its completed checkpoints separately from reusable inputs.
    root = cache.get("previous", cache["root"]) / "checkpoints"
    if not engine.plain(root.parent, stat.S_IFDIR):
        root.parent.mkdir(exist_ok=True)
    if not engine.plain(root.parent, stat.S_IFDIR):
        return
    manifest = engine.results(output)
    for row in cache["rows"]:
        key = row["id"]
        item = manifest.get(key, {})
        if row.get("episode") != episode or item.get("ok") is not True or item.get("error"):
            continue
        name = cache["keys"].get(key) or digest("evidence", output.name, key)
        if any((base / name).exists() for base in (root, root.parent, cache["root"])):
            continue
        try:
            publish(root, name, output, key, None, hide, reusable=False)
        except (OSError, ValueError, RecursionError):
            continue


def save(cache, output, episode, halt, report, *, cut, code, tasks):
    if not cache or halt.is_set() or cut or code != 0:
        return
    if report.keys() - {"metrics", "notes"} or not isinstance(report.get("metrics"), list):
        return
    if any(t.get("state") == "failed" for t in tasks):
        return
    target = cache.get("target")
    if target and not cache.get("manual"):
        return
    for row in verified_rows(cache, output, episode, report["metrics"]):
        if target and row != target:
            continue
        name = cache["keys"][row["id"]]
        root = cache["root"]
        try:
            if target:
                root.mkdir(exist_ok=True)
                if not plain(root, stat.S_IFDIR) or resolve_input(cache, name, allow_checkpoints=True):
                    return
                root = root / "checkpoints"
            if valid_inputs(cache, row, allow_checkpoints=bool(target)):
                publish(root, name, output, row["id"], halt, cache.get("hide"), reusable=True)
        except (OSError, ValueError, RecursionError):
            continue  # Optional acceleration must not discard the measurement.


@contextmanager
def pending(cache, episode, halt, episodic):
    """Retain intermediate files before raw media is discarded, publish only after its verdict."""
    if not cache or cache.get("target") or not (episodic or cache.get("keys")):
        yield cache
        return
    root = cache["root"]
    try:
        temp = tempfile.TemporaryDirectory(dir=root.parent, ignore_cleanup_errors=True)
    except OSError:
        yield None
        return
    with temp as folder:
        staged = Path(folder)
        verified = False
        try:
            yield {**cache, "root": staged, "previous": root}
            verified = episode["ok"] and not halt.is_set()
        finally:
            if verified or cache.get("dev_ui"):
                promote(staged, root, cache["keys"].values(), verified)


def promote(staged, root, names, verified):
    try:
        root.mkdir(exist_ok=True)
        if not plain(root, stat.S_IFDIR):
            return
        dest = root if verified else root / "checkpoints"
        dest.mkdir(exist_ok=True)
        if plain(dest, stat.S_IFDIR):
            for name in names:
                if (staged / name).exists() and (verified or not (root / name).exists()):
                    install(staged / name, dest, name, True)
                    if verified and plain(root / "checkpoints", stat.S_IFDIR):
                        discard(root / "checkpoints" / name)
    except OSError:
        pass  # A missing handoff falls back to a full measurement.


def resolve_input(cache, key, *, allow_checkpoints: bool = False) -> str | None:
    roots = [cache["root"]]
    if "previous" in cache:
        roots.append(cache["previous"])
    if any(cached(root / key, key) for root in roots):
        return key
    if allow_checkpoints and any(plain(root, stat.S_IFDIR) and
                                 cached(root / "checkpoints" / key, key, reusable_only=True) for root in roots):
        return f"checkpoints/{key}"
    return None


def valid_inputs(cache, row, *, allow_checkpoints: bool = False):
    return all(resolve_input(cache, cache["keys"][d], allow_checkpoints=allow_checkpoints) for d in row["depends_on"])


def prepare(plan, folder, stage_keys, requested, *, manual: bool = False, prune_cache: bool = True):
    cache = dict(root=folder / "stage-cache", rows=plan["chapters"], keys=stage_keys,
                 person={m["id"] for m in plan["metrics"] if m.get("person")})
    if prune_cache:
        prune(cache["root"], set(stage_keys.values()))
    row = next((r for r in cache["rows"] if r["id"] == requested), None)
    if row and requested in stage_keys:
        resolved = {d: resolve_input(cache, stage_keys[d], allow_checkpoints=manual) for d in row["depends_on"]}
        if all(resolved.values()):
            cache.update(target=row, manual=manual, inputs=resolved)
    return cache


def narrow(plan, record, cache, manual):
    stage = cache["target"]
    upstream = set(stage["depends_on"])
    for row in reversed(list(engine.ordered(plan["chapters"]))):
        if row["id"] in upstream:
            upstream.update(row["depends_on"])
    record.update(chapter_id=stage["id"], cached_chapters=sorted(upstream), partial=True, manual=manual)
    episode = next(e for e in plan["episodes"] if e["id"] == stage["episode"])
    single = {k: v for k, v in episode.items() if k not in ("evaluation", "listen")}
    single["metrics"] = stage["metrics"]
    return {**{k: v for k, v in plan.items() if k not in ("listen", "watch")}, "episodes": [single],
            "measure": {"command": stage["stage_command"]}, "clips": False}


def environment(cache, output, launch, declared=False):
    for name in VARIABLES:
        launch.pop(name, None)
    if not cache:
        if declared:
            launch["ONESHOT_STAGE_OUT"] = str(output / "stages")
        return
    launch.update(ONESHOT_STAGE_OUT=str(output / "stages"), ONESHOT_STAGE_CACHE_DIR=str(cache["root"]))
    if stage := cache.get("target"):
        launch.update(ONESHOT_CHAPTER_ID=stage["id"], ONESHOT_STAGE_IN=json.dumps(cache["inputs"]))
