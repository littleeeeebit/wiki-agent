"""Resolve versioned runtime inputs for the tests owned by this slice."""

import hashlib
import json
import os
import re
import shutil
import time
from contextlib import contextmanager, ExitStack
from http.client import HTTPException
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import disk_guard
import netcap
from common.build_cache import linked
from common.file_lock import locked, Pending
from common.paths import shared_runtime_dir, uv_cache

from . import oneshot_slice
from .oneshot_design_needs import owed


def disk_watch(repo, tree, roots, **options):
    hf = disk_guard.shared_cache_roots()
    slot = [shared_runtime_dir(repo)] if repo else []
    cache = uv_cache()
    return disk_guard.DiskWatch([tree, *roots, *slot, *hf], tree, hf,
                                tmp_only_roots=[cache if cache.is_absolute() else tree / cache], **options)


def shared_env(repo):
    if not repo:
        return {}
    folder = shared_runtime_dir(repo)
    folder.mkdir(parents=True, exist_ok=True)
    return {"ONESHOT_SHARED_RUNTIME": str(folder)}


@contextmanager
def installing(key, *, halt=None):
    """After another worker finishes, check its result before doing any work."""
    folder = netcap.home().parent / "runtime-locks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / hashlib.sha256(str(key).encode()).hexdigest()
    with ExitStack() as stack:
        deadline = time.monotonic() + 900
        while True:
            try:
                stack.enter_context(locked(path))
                break
            except Pending:
                if halt is not None and halt.is_set():
                    raise ValueError("공유 결과를 기다리는 동안 중지했습니다.") from None
                if time.monotonic() >= deadline:
                    raise ValueError("다른 작업이 끝나지 않아 중복 실행을 보류합니다.") from None
                time.sleep(.25)
        yield


def tool_needs(o, design=None):
    """Runtime tools and assigned test IDs, without extending the slice's outside-call permissions."""
    # Old pins must not pull a later slice's expensive runtimes into this one.
    if o.get("slices"):
        o = {**o, "slices": [{**s, "cases": []} for s in o["slices"]]}
    spec = {"oneshot": o}
    assigned = oneshot_slice.part(spec)[0]
    tests = assigned.get("tests", [])
    ids = {t["id"] for t in tests}
    needs = owed(assigned if design is None else design)
    tools = {nid: n for nid, (n, _) in needs.items() if n["kind"] == "tool"}
    active = oneshot_slice.current(spec)
    full = o.get("design") or {}
    if not active or active.get("slice") or not full.get("modules"):
        return tools, ids
    ready = oneshot_slice.available_modules([*oneshot_slice.merged(spec), active])[active["id"]]
    required = {mid for test in tests for mid in test.get("depends_on") or []}
    inherited = (required & ready) - set(active.get("modules") or [])
    calls = {cid for m in full.get("modules") or [] if m["id"] in inherited for cid in m.get("calls") or []}
    for call in full.get("outside") or []:
        if call.get("id") in calls:
            tools.update((n["id"], n) for n in call.get("needs") or [] if n["kind"] == "tool")
    return tools, ids


def selected(tree, o):
    """Only the active slice may request an installation."""
    path = tree / "setup-manifest.json"
    if not path.is_file():
        return [], False
    if linked(path):
        raise ValueError("setup-manifest.json은 일반 파일이어야 합니다.")
    data = json.loads(path.read_bytes())
    rows = data.get("oneshot", []) if isinstance(data, dict) else []
    if not isinstance(rows, list):
        raise ValueError("setup-manifest.json의 oneshot은 배열이어야 합니다.")
    if not rows:
        return [], False
    if o.get("slices") and not oneshot_slice.current({"oneshot": o}):
        return [], True
    tools, active = tool_needs(o)
    if tools and o.get("slices"):
        from . import oneshot_pins

        # Regressions share the command, but cannot authorize additional tools.
        pins = oneshot_pins.regression({"oneshot": o})
        active.update(t["id"] for t in (o.get("design") or {}).get("tests") or []
                      if t.get("test_name") and any(oneshot_slice.named(t["test_name"], pin[1]) for pin in pins))
    return [row for row in rows if dependency(row, tools.keys(), active)], True


def dependency(row, tools: set, active: set) -> bool:
    """One `setup-manifest.json` dependency checked: whether this slice's design needs it now."""

    if not isinstance(row, dict) or not isinstance(row.get("tests"), list) or not row["tests"] or not all(
            isinstance(t, str) for t in row["tests"]) or not isinstance(row.get("need"), str):
        raise ValueError("setup-manifest.json의 oneshot 항목마다 need와 tests가 필요합니다.")
    if isinstance(row.get("environment"), str) and "model" not in row:
        rel = Path(row["environment"])
        if rel.anchor or ".." in rel.parts or rel.name not in (".venv", "node_modules"):
            raise ValueError("설치 환경은 작업트리 안의 .venv 또는 node_modules 경로여야 합니다.")
    elif "environment" in row or not isinstance(row.get("model"), dict):
        raise ValueError("각 의존성에 environment 또는 model을 지정하세요.")
    return row["need"] in tools and bool(active.intersection(row["tests"]))


def paths(tree, o):
    found = {}
    try:
        for row in selected(tree, o)[0]:
            target = tree / row["environment"] if "environment" in row else model_file(row["model"], fetch=False)
            if "environment" in row and not target.resolve().is_relative_to(tree.resolve()):
                continue
            if target and target.exists() and not linked(target):
                paths = found.setdefault(row["need"], [])
                if str(target) not in paths:
                    paths.append(str(target))
    except (ValueError, OSError):
        # requested() reports the repair to the builder. Keep the repair session launchable.
        return {}
    return found


def verified(path, size, digest):
    if not path.is_file() or linked(path) or path.stat().st_size != size:
        return False
    # A same-size rewrite can leave the file ID and both timestamps unchanged.
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == digest


def model_parts(item: dict) -> tuple[str, str, str, int, str]:
    """A model file's identity checked: its repository, revision, file, byte count and SHA-256."""

    repo, rev, file, size, digest = (item.get(k) for k in ("repo", "revision", "file", "bytes", "sha256"))
    if not (all(isinstance(x, str) for x in (repo, rev, file, digest)) and type(size) is int and size > 0
            and re.fullmatch(r"[\w-]+/[\w.-]+", repo) and re.fullmatch("[a-f0-9]{40}", rev)
            and re.fullmatch("[a-f0-9]{64}", digest) and re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", file)
            and Path(file).suffix.lower() in disk_guard.WEIGHT_SUFFIXES
            and not {".", ".."}.intersection((repo + "/" + file).split("/"))):
        raise ValueError("모델에는 저장소, 고정 커밋, 파일, 바이트 수와 SHA-256이 필요합니다.")
    return repo, rev, file, size, digest


def download(url, dest, size, digest):
    part = dest.with_suffix(".part")
    if linked(part) or part.exists() and part.stat().st_nlink != 1:
        raise ValueError("모델 임시 파일이 연결되어 있습니다.")
    offset = part.stat().st_size if part.exists() else 0
    if offset >= size:
        if verified(part, size, digest):
            part.replace(dest)
            return
        part.unlink()
        offset = 0
    if shutil.disk_usage(dest.parent).free < disk_guard.MIN_FREE_BYTES + size - offset:
        raise ValueError("모델을 저장한 뒤 남는 디스크 공간이 부족합니다.")
    proxy = netcap.ensure()
    opener = build_opener(ProxyHandler({"https": proxy} if proxy else {}))
    req = Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
    try:
        with opener.open(req, timeout=90) as response:
            resume = response.status == 206
            if resume and response.headers.get("Content-Range") != f"bytes {offset}-{size-1}/{size}":
                raise ValueError("모델의 이어받기 범위가 일치하지 않습니다.")
            with part.open("ab" if resume else "wb") as out:
                while chunk := response.read(1024 * 1024):
                    if out.tell() + len(chunk) > size:
                        raise ValueError("받은 모델이 지정한 크기를 초과했습니다.")
                    out.write(chunk)
    except HTTPException as exc:
        raise ValueError("모델 전송이 끊겼습니다. 다음 시도에서 이어받습니다.") from exc
    if part.stat().st_size < size:
        raise ValueError("모델 전송이 끊겼습니다. 다음 시도에서 이어받습니다.")
    if not verified(part, size, digest):
        part.unlink()
        raise ValueError("받은 모델의 SHA-256이 일치하지 않습니다.")
    part.replace(dest)


def model_file(item, fetch):
    repo, rev, file, size, digest = model_parts(item)
    cache = disk_guard.shared_cache_roots()[0]
    dest = cache.parent / "wiki-agent-models" / digest
    with installing(digest):
        if verified(dest, size, digest):
            return dest
        for root in (cache / "hub", Path.home() / "models",
                     *(Path(p) for p in os.environ.get("ONESHOT_MODEL_ROOTS", "").split(os.pathsep) if p)):
            for path in root.rglob("*"):
                if (path.name == digest or path.suffix.lower() in disk_guard.WEIGHT_SUFFIXES) and verified(path, size, digest):
                    return path
        if fetch:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if linked(dest.parent) or linked(dest):
                raise ValueError("연결된 모델 저장 위치는 사용할 수 없습니다.")
            download(f"https://huggingface.co/{repo}/resolve/{rev}/{file}", dest, size, digest)
            return dest
    return None
