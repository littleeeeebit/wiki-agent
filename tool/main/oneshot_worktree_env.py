"""Server-owned gate and per-worktree dependencies for oneshot turns."""

import hashlib
import json
import os
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import netcap
from common import errorlog, process
from common.build_cache import linked
from common.file_lock import Pending, locked
from common.temp_reclaim import old
from common.tree_cleanup import remove_tree
from . import oneshot_runtime as runtime

ADAPTER = ".wiki/adapter.toml"
CORE = {ADAPTER, ".wiki/verification.toml", ".wiki/measure.json", ".gitignore"}
SKIP = {".git", ".venv", "venv", "node_modules", "target", "dist", "build", "artifacts", "__pycache__",
        ".gradle", ".next", ".nuxt", ".svelte-kit", ".pytest_cache"}
INPUTS = {"pyproject.toml", "uv.lock", "setup-manifest.json", "package.json", "package-lock.json"}
MARKER = ".wiki-env-lock.sha256"
CACHE_MISS = ("offline", "cache miss", "not cached", "enotcached", "not found in the cache",
              "wasn't found in the cache", "network connectivity is disabled")


def git(tree, *args):
    result = subprocess.run(["git", *args], cwd=tree, capture_output=True, timeout=60,
                            stdin=subprocess.DEVNULL, **process.background_options())
    if result.returncode:
        raise ValueError(f"git {args[0]} — {result.stderr.decode('utf-8', 'replace')[-300:]}")
    return result.stdout


def rollback_adapter(tree, source, original, written, blob):
    # Rescue staged the checkpoint, not HEAD. Leave any intervening edits alone.
    path = tree / ADAPTER
    if not linked(path.parent) and not linked(path) and path.is_file() and path.read_bytes() == written:
        if original is None:
            path.unlink()
        else:
            path.write_bytes(original)
    if blob and git(tree, "ls-files", "--format=%(objectname)", "--", ADAPTER).decode().strip() == blob:
        git(tree, "restore", "--staged", f"--source={source}", "--", ADAPTER)


def reconcile(tree, gate, adapter_text, *, commit, source="HEAD"):
    """Rescue has already staged the checkpoint's copy. Only that exact copy may differ from HEAD."""
    path = tree / ADAPTER
    if linked(path.parent) or linked(path):
        raise ValueError(f"{ADAPTER} 링크는 변경할 수 없습니다")
    if commit:
        dirty = git(tree, "status", "--porcelain", "--ignored", "--", ADAPTER)
    else:
        dirty = (git(tree, "diff", "--cached", "--name-only", source, "--", ADAPTER)
                 or git(tree, "diff", "--name-only", "--", ADAPTER)
                 or git(tree, "ls-files", "--others", "--", ADAPTER))
    if dirty:
        raise ValueError(f"{ADAPTER} 에 커밋하지 않은 변경이 있습니다")
    try:
        original = path.read_bytes() if path.exists() else None
        old = (original or b"").decode("utf-8")
        slots = tomllib.loads(old).get("slots", {})
        if not isinstance(slots, dict):
            raise ValueError("[slots]")
        if slots.get("gate_cmd") == gate:
            return ""
        written = adapter_text({**slots, "gate_cmd": gate}, old).encode("utf-8")
    except (ValueError, TypeError, OSError) as exc:
        raise ValueError(f"{ADAPTER} 를 읽지 못했습니다 — {exc}") from exc
    return write_adapter(tree, original, written, source, commit)


def write_adapter(tree, original, written, source, commit):
    path = tree / ADAPTER
    path.parent.mkdir(exist_ok=True)
    head = git(tree, "rev-parse", "HEAD") if commit else None
    blob = ""
    try:
        path.write_bytes(written)
        blob = git(tree, "hash-object", "--", ADAPTER).decode().strip()
        git(tree, "add", "--", ADAPTER)
        if commit:
            git(tree, "commit", "-m", "Restore the approved oneshot gate", "--", ADAPTER)
    except Exception:
        if not commit or git(tree, "rev-parse", "HEAD") == head:
            rollback_adapter(tree, source, original, written, blob)
        raise
    if commit:
        if (git(tree, "rev-parse", f"HEAD:{ADAPTER}").decode().strip() != blob
                or git(tree, "status", "--porcelain", "--", ADAPTER)):
            raise ValueError(f"{ADAPTER} 커밋을 확인하세요")
    return blob


def snapshot(tree):
    def unreadable(error):
        raise error

    inputs = {}
    for root, dirs, files in os.walk(tree, onerror=unreadable):
        folder = Path(root)
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP and not linked(folder / d))
        for name in INPUTS.intersection(files):
            path = folder / name
            if linked(path):
                raise ValueError(f"링크된 의존성 파일 — {path}")
            inputs[path] = hashlib.sha256(path.read_bytes()).hexdigest()
    return inputs


def environments(inputs):
    for lock in sorted(inputs):
        folder = lock.parent
        if lock.name == "uv.lock" and folder / "pyproject.toml" in inputs:
            yield folder / ".venv", inputs[lock]
        if lock.name == "package-lock.json" and folder / "package.json" in inputs:
            yield folder / "node_modules", inputs[lock]


def populated(env):
    if not env.is_dir():
        return False
    if env.name == "node_modules":
        return (env / ".package-lock.json").is_file() or any(not p.name.startswith(".") for p in env.iterdir())
    return ((env / "Scripts/python.exe").is_file() and (env / "Lib/site-packages").is_dir()
            or (env / "bin/python").is_file() and any(p.is_dir() for p in env.glob("lib/python*/site-packages")))


def local_marker(env):
    marker = env / MARKER
    if linked(env) or linked(marker):
        raise ValueError(f"연결된 작업 환경은 사용할 수 없습니다 — {env}")
    return marker


def ready(env, digest):
    marker = local_marker(env)
    return populated(env) and marker.is_file() and marker.read_bytes().strip() == digest.encode()


def matching_npm(env):
    """Adopt a pre-existing exact install. npm ci would delete it before checking the cache."""
    installed = env / ".package-lock.json"
    if not installed.is_file() or linked(installed):
        return False
    try:
        expected = json.loads((env.parent / "package-lock.json").read_bytes())["packages"]
        actual = json.loads(installed.read_bytes())["packages"]
        if not isinstance(expected, dict) or not isinstance(actual, dict):
            return False
        expected.pop("", None)
        return actual == expected and all(
            name.startswith("node_modules/") and ".." not in Path(name).parts
            and (env.parent / name / "package.json").is_file() for name in expected)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def uv_cache():
    default = Path(os.environ["LOCALAPPDATA"]) / "uv/cache" if os.name == "nt" and os.getenv("LOCALAPPDATA") \
        else Path.home() / ".cache/uv"
    return Path(os.environ.get("UV_CACHE_DIR") or default).expanduser()


def clean_uv(cache):
    if not cache.is_dir() or linked(cache) or cache.resolve() != cache.absolute() or linked(cache / ".lock"):
        return
    cutoff = time.time() - 24 * 3600
    try:
        with locked(cache / ".lock"):
            for item in cache.glob(".tmp*"):
                if linked(item) or item.stat().st_mtime >= cutoff:
                    continue
                if item.is_dir():
                    if old(item, cutoff):
                        remove_tree(item)
                elif item.is_file():
                    item.unlink()
    except (Pending, OSError):
        return


def uv_settings(env, settings):
    cache = uv_cache()
    if not cache.is_absolute():
        cache = env.parent / cache
    try:
        clean_uv(cache)
        volume = next(p for p in (cache, *cache.parents) if p.exists())
        if env.parent.stat().st_dev == volume.stat().st_dev:
            settings.setdefault("UV_LINK_MODE", "hardlink")
    except OSError:
        pass


def sync(env, offline):
    flags = ["--offline"] if offline else []
    settings = os.environ.copy()
    if not offline and (proxy := netcap.ensure()):
        settings.update(netcap.variables(proxy))
    if env.name == ".venv":
        uv_settings(env, settings)
        settings["UV_PROJECT_ENVIRONMENT"] = str(env)
        args = ["uv", "sync", "--frozen", *flags, "--no-progress"]
    else:
        args = ["npm", "ci", *flags, "--no-audit", "--no-fund"]
    args[0] = shutil.which(args[0]) or args[0]
    return subprocess.run(args, cwd=env.parent, env=settings, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=900, **process.background_options())


def status(tree):
    return git(tree, "status", "--porcelain=v2", "--branch", "-z", "-uall")


def install(tree, env, digest, unchanged):
    relative = env.relative_to(tree).as_posix() + "/"
    if git(tree, "--literal-pathspecs", "ls-files", "--", relative):
        raise ValueError(f"Git에서 추적하는 작업 환경입니다 — {relative}")
    try:
        git(tree, "check-ignore", "--", relative)
    except ValueError as exc:
        raise ValueError(f"작업 환경이 Git에서 제외되지 않았습니다 — {relative}") from exc
    # A failed repair must not leave an old matching marker on a partially restored environment.
    local_marker(env).unlink(missing_ok=True)
    if env.name == "node_modules" and matching_npm(env):
        local_marker(env).write_bytes(digest.encode())
        return
    for offline in (True, False):
        result = sync(env, offline)
        unchanged()
        marker = local_marker(env)
        if not result.returncode:
            break
        detail = errorlog.redact(result.stderr or result.stdout or "")
        if not offline or not any(s in detail.lower() for s in CACHE_MISS):
            raise ValueError(f"{relative} 설치 실패 — {detail[-500:]}")
    if not populated(env):
        raise ValueError(f"환경 설치가 끝나지 않았습니다 — {relative}")
    marker.write_bytes(digest.encode())


def hydrate(tree, o=None, *, requested_only=False):
    inputs = snapshot(tree)
    try:
        chosen, managed = runtime.selected(tree, o or {})
    except ValueError:
        if requested_only:
            raise
        return  # A malformed request is repaired in the build session, never by installing everything.
    if requested_only != managed:
        return
    requested = {tree / r["environment"] for r in chosen if "environment" in r}
    locked = [(p, d) for p, d in environments(inputs) if not managed or p in requested]
    if requested - {p for p, _ in locked}:
        raise ValueError("현재 단계의 설치 환경에 고정된 패키지 목록이 필요합니다.")
    for row in chosen:
        if "model" in row:
            runtime.model_file(row["model"], fetch=True)
    pending = [(env, digest) for env, digest in locked if not ready(env, digest)]
    if not pending:
        return
    before = status(tree)

    def unchanged():
        if inputs != snapshot(tree) or before != status(tree):
            raise ValueError(f"환경 설치 중 의존성 파일이나 Git 상태가 바뀌었습니다 — {tree}")

    for env, digest in pending:
        with runtime.installing(os.path.normcase(env.resolve())):
            if not ready(env, digest):
                unchanged()
                install(tree, env, digest, unchanged)
    unchanged()
    verified(locked)


def verified(locked):
    """After installing: every locked environment is ready, or the worktree is the owner's to see to."""

    for env, digest in locked:
        if not ready(env, digest):
            raise ValueError(f"작업 환경을 확인하세요 — {env}")


def requested(tree, o):
    if (tree / "setup-manifest.json").is_file():
        hydrate(tree, o, requested_only=True)


def prepare_worktree(tree, stage, o, adapter_text):
    # Targeted fixes inherit main's gate and remeasurement must preserve the frontend's gate and HEAD.
    if (stage == "build" and o.get("gate") and not o.get("resume_slice")
            and not o.get("evidence_return") and not o.get("fix_merge")):
        reconcile(tree, o["gate"], adapter_text, commit=True)
    hydrate(tree)
