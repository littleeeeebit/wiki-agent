"""Content-addressed stage handoffs. Only a committed measurement can opt into execution."""

import hashlib
import json
import shutil
import stat
import tempfile
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from . import oneshot_chapter_engine as engine, oneshot_smoke as smoke, specs
from .oneshot_evidence_files import plain, written

VARIABLES = ("ONESHOT_CHAPTER_ID", "ONESHOT_STAGE_IN", "ONESHOT_STAGE_OUT", "ONESHOT_STAGE_CACHE_DIR")


def keys(files, plan, o, env):
    rows = plan.get("chapters", [])
    owned = {r["id"]: sorted((f, blob) for f, blob in files.items()
                            if any(PurePosixPath(f).full_match(p) for p in r["owns"])) for r in rows}
    shared = sorted(set(files.items()).difference(*owned.values()))
    shared = [(f, b) for f, b in shared if not f.startswith(smoke.SKIPPED)]
    base = smoke.digest(shared, o.get("smoke_revision"), [(x["env"], env.get(x["env"])) for x in plan["inputs"]])
    result = {}
    for r in engine.ordered(rows):
        key = r["id"]
        deps = r["depends_on"]
        if r.get("stage_command") and owned[key] and all(d in result for d in deps):
            result[key] = smoke.digest(base, key, r["episode"], [result[d] for d in deps], owned[key], r["stage_command"],
                                       [(name, env.get(name)) for name in r["cache_key_inputs"]])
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


def cached(folder, key):
    try:
        if not plain(folder.parent, stat.S_IFDIR):
            return False
        done = engine.document(folder, ".stage-done")
        files = done.get("files")
        if done.get("key") != key or not isinstance(files, dict) or "chapters.json" not in files or len(files) < 2:
            return False
        return files == {file.relative_to(folder).as_posix(): checksum(file) for file in files_under(folder)
                         if file != folder / ".stage-done"}
    except (OSError, ValueError, RecursionError):
        return False


def save(cache, output, episode, halt, failed=()):
    if not cache or cache.get("target") or halt.is_set():
        return
    manifest = engine.results(output)
    for row in cache["rows"]:
        key = row["id"]
        result = manifest.get(key, {})
        if (row.get("episode") != episode or key not in cache["keys"] or result.get("ok") is not True
                or result.get("error") or set(failed).intersection(row['metrics'])):
            continue
        name = cache["keys"][key]
        root = cache["root"]
        folder = root / name
        if folder.exists() or any(not cached(root / cache["keys"][d], cache["keys"][d]) for d in row["depends_on"]):
            continue
        base = output / "stages" / key / "intermediate"
        try:
            root.mkdir(exist_ok=True)
            if not all(plain(p, stat.S_IFDIR) for p in (root, output, base.parent.parent, base.parent)):
                continue
            with tempfile.TemporaryDirectory(dir=root) as temp:
                stage = Path(temp) / "output"
                stage.mkdir()
                files = {}
                for file in files_under(base):
                    if halt.is_set():
                        return
                    path = file.relative_to(base.parent).as_posix()
                    if not engine.relative(path):
                        raise ValueError("Invalid cache file")
                    target = stage / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(file, target)
                    files[path] = checksum(target)
                if files:
                    written(stage / "chapters.json", json.dumps({"chapters": [{"id": key, "ok": True}]}))
                    files["chapters.json"] = checksum(stage / "chapters.json")
                    written(stage / ".stage-done", json.dumps(dict(key=name, files=files)))
                    stage.replace(folder)
        except (OSError, ValueError, RecursionError):
            continue  # Optional acceleration must not discard the measurement.


def prepare(spec, plan, tree, folder, env, requested, planned):
    o = spec["oneshot"]
    if not any(r.get("stage_command") for r in plan.get("chapters", [])):
        return None
    try:
        cache = dict(root=folder / "stage-cache", rows=plan["chapters"],
                     keys=keys(smoke.tree(tree, o["built_head"]), plan, o, env))
    except (OSError, ValueError):
        return None
    last = (o.get("measures") or [{}])[-1]
    if not requested and last.get("status") == "failed" and last.get("head") != o["built_head"]:
        base = engine.run_folder(folder / "measure", last)
        try:
            board = engine.load_workbench(specs.SPECS, spec["repo"])
            requested = engine.diagnosis(spec, last, base, board, planned)["root_cause"]
        except (ValueError, KeyError, HTTPException, OSError):
            return cache
    row = next((r for r in cache["rows"] if r["id"] == requested), None)
    if row and requested in cache["keys"]:
        deps = {d: cache["keys"][d] for d in row["depends_on"]}
        if all(cached(cache["root"] / name, name) for name in deps.values()):
            cache.update(target=row, inputs=deps)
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


def environment(cache, output, launch):
    for name in VARIABLES:
        launch.pop(name, None)
    if not cache:
        return
    launch.update(ONESHOT_STAGE_OUT=str(output / "stages"), ONESHOT_STAGE_CACHE_DIR=str(cache["root"]))
    if stage := cache.get("target"):
        launch.update(ONESHOT_CHAPTER_ID=stage["id"], ONESHOT_STAGE_IN=json.dumps(cache["inputs"]))
