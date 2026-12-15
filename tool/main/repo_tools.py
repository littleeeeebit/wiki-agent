"""Run repository tools from disk, trusting only hub checkouts as code sources."""

import json
import os
import subprocess
import sys
from pathlib import Path

from common.paths import RESOURCES as WIKI, main_of
from common.process import background_options


def common_dir(repo: Path) -> Path | None:
    if not (repo / ".git").exists():
        return None
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=10, **background_options())
    return Path(result.stdout.strip()).resolve() if not result.returncode and result.stdout.strip() else None


def is_hub(repo: Path) -> bool:
    repo = repo.resolve()
    roots = [WIKI]
    if main := main_of(WIKI):
        roots.append(main)
    if any(repo == root.resolve() for root in roots):
        return True
    common = common_dir(repo)
    if common is None or not any(common == common_dir(root) for root in roots):
        return False
    # A target can point its own .git at the hub. Check the hub's registration too.
    result = subprocess.run(["git", "--git-dir", str(common), "worktree", "list", "--porcelain", "-z"],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=10, **background_options())
    return not result.returncode and any(
        Path(field[9:]).resolve() == repo for field in result.stdout.split("\0") if field.startswith("worktree "))


def source(repo: Path, path: Path, name: str) -> Path:
    local = path / "tool" / name
    if local.is_file() and is_hub(repo) and (repo == path or is_hub(path)) and local.resolve().is_relative_to(path.resolve()):
        return local
    return WIKI / "tool" / name


def run(repo: Path, path: Path, name: str, *args, structured=True):
    script = source(repo, path, name)
    command = [sys.executable, str(script.resolve()), *map(str, args)]
    if structured:
        command.append("--json")
    result = subprocess.run(command, cwd=script.parent, capture_output=True, encoding="utf-8", errors="replace",
                            env={**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": ""},
                            timeout=300, **background_options())
    unknown = result.stderr.partition("unrecognized arguments:")[2].split()
    if (result.returncode == 2 and {"--json", "--no-wiring"}.intersection(unknown)
            and script.resolve() != (WIKI / "tool" / name).resolve()):
        return run(WIKI, WIKI, name, *args, structured=structured)
    lint = name in ("lint.py", "repo_lint.py")
    if result.returncode and not (lint and result.returncode == 1 and result.stdout.strip()):
        raise ValueError((result.stderr + result.stdout).strip() or f"{name} 실패 ({result.returncode})")
    if structured:
        # Older debt CLIs accepted --json for scan but printed a sentence for tighten.
        if name == "debt.py" and args[:1] == ("tighten",):
            if result.stdout.strip() == ".wiki/ratchet.json: 그대로":
                return {"changed": []}
            if result.stdout.strip() == ".wiki/ratchet.json: 낮췄다":
                return {"changed": [".wiki/ratchet.json"]}
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{name} JSON 오류 — stderr: {result.stderr.strip()[-500:]} "
                             f"stdout: {result.stdout.strip()[:500]}") from exc
        return [tuple(row) for row in data["findings"]] if lint else data


def debt_tighten(repo: Path, path: Path) -> list[str]:
    changed = run(repo, path, "debt.py", "tighten", "--repo", path.resolve())["changed"]
    if changed not in ([], [".wiki/ratchet.json"]):
        raise ValueError("debt.py tighten 변경 파일 오류")
    return changed


def debt_scan(repo: Path) -> list[dict]:
    return run(repo, repo, "debt.py", "scan", "--repo", repo.resolve(), "--top", sys.maxsize)


def hub_lint(repo: Path, path: Path, wiring=True) -> list[tuple[str, str]]:
    flags = [] if wiring else ["--no-wiring"]
    return run(repo, path, "lint.py", "--wiki", path.resolve(), "--adapters", repo.resolve() / "adapters", *flags)


def repo_lint(path: Path, wiring=True) -> list[tuple[str, str]]:
    flags = [] if wiring else ["--no-wiring"]
    return run(path, path, "repo_lint.py", "--repo", path.resolve(), *flags)


def collect(path: Path) -> list[dict]:
    return run(path, path, "corpus.py", "--project", path.resolve())


def write_graph(path: Path) -> None:
    run(path, path, "repo_graph.py", "--repo", path.resolve(), structured=False)


def picture(path: Path) -> dict:
    return run(path, path, "repo_graph.py", "--picture", "--repo", path.resolve())
