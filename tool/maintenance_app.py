"""Make the maintenance app: a second clone of wiki-agent that maintains wiki-agent itself.

`python tool/maintenance_app.py setup [--main PATH]` clones the main checkout at
the commit it runs into `<parent>/<name>-maint/<name>`, so the repository keeps
its name and its records their paths. Its `raw/`, its server lock and its
window's exe are its own; `tool/app.cmd` starts it beside the main window.

`python tool/maintenance_app.py move TASK [--main PATH]` moves a wiki-agent task
the main app started into the clone, with both windows closed. The plan is
`docs/plans/maintenance/0-overview.md`. Printed text is Korean: the person
running the command reads it.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time

from agent import cli_command
from common import worktree_home
from main.runtime import server_owner

ROOT = Path(__file__).resolve().parents[1]
MARKER = "maintenance.json"


def home(main: Path) -> Path:
    return main.parent / f"{main.name}-maint" / main.name


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def _writable(func, path, _):
    """Git's object files are read-only on Windows, which `rmtree` cannot remove as they are."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def setup(main: Path, build: bool = True) -> Path:
    main = main.resolve()
    if (main / MARKER).is_file():
        raise ValueError(f"이 폴더가 이미 유지보수 클론입니다: {main}")
    dest = home(main)
    if dest.exists():
        raise ValueError(f"유지보수 클론이 이미 있습니다: {dest}")
    commit = git(main, "rev-parse", "HEAD")
    url = git(main, "remote", "get-url", "origin")
    print(f"1/3: {main} 의 {commit[:8]} 을 {dest} 로 복제합니다.", flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(main), str(dest)], check=True)
        git(dest, "remote", "set-url", "origin", url)
        git(dest, "checkout", "--quiet", "-B", "main", commit)
        # Out of git on purpose, so a clone leaves them behind: the target's wiki with
        # its adapter, the hub map, and this repository's connection record.
        for rel in (".wiki", "graph.json", f"raw/connect/{main.name}.json"):
            source = main / rel
            if source.is_dir():
                shutil.copytree(source, dest / rel, dirs_exist_ok=True)   # `.wiki/decisions/` is tracked
            elif source.is_file():
                (dest / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest / rel)
        if build:
            print("2/3: 화면을 빌드합니다. 패키지는 npm 캐시에서 먼저 찾습니다.", flush=True)
            npm = cli_command("npm")
            subprocess.run([*npm, "ci", "--prefer-offline"], cwd=dest / "web", check=True)
            subprocess.run([*npm, "run", "build"], cwd=dest / "web", check=True)
        # Last: `app.cmd` starts a clone only once this marker is there.
        (dest / MARKER).write_text(json.dumps({"main": str(main)}, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8", newline="\n")
    except BaseException:
        # A half-made clone would refuse the next run; this run made it, so it goes.
        shutil.rmtree(dest, **{"onexc" if sys.version_info >= (3, 12) else "onerror": _writable})
        raise
    print("3/3: 완료. 이제 tool\\app.cmd 를 실행하면 메인 창과 유지보수 창이 같이 뜹니다. "
          "유지보수 창은 처음 한 번 Rust 빌드로 몇 분 걸립니다.", flush=True)
    return dest


def _finish_move(main: Path, clone: Path, name: str, sid: str, spec: dict, *, step: str) -> None:
    actions = main / "raw/actions" / name / f"{sid}.jsonl"
    if actions.is_file():
        (clone / "raw/actions" / name).mkdir(parents=True, exist_ok=True)
        shutil.copy2(actions, clone / "raw/actions" / name / actions.name)
    print(f"{step}: 메인 앱의 명세는 지우지 않고 dropped/ 로 옮겨 둡니다.", flush=True)
    specs = main / "raw/specs" / name
    write(specs / "dropped" / f"{sid}.{time.time_ns()}.json", {**spec, "moved_to": str(clone)})
    (specs / f"{sid}.json").unlink()
    print(f"완료. 유지보수 앱에서 {sid} 를 이어서 하세요.", flush=True)


def move(sid: str, main: Path) -> Path:
    """Move task `sid` of the main app into the clone: its branch into a linked worktree there, its spec, work
    log and action log into the clone's records, and the main copy set aside (`raw/specs/NAME/dropped/`, as
    `specs.aside` does) with where it went. Both servers' locks are held, so neither app runs meanwhile."""

    main = main.resolve()
    clone, name = home(main), main.name
    if not (clone / MARKER).is_file():
        raise ValueError(f"유지보수 클론이 없습니다. 먼저 setup 을 실행하세요: {clone}")
    specs = main / "raw/specs" / name
    if not (specs / f"{sid}.json").is_file():
        raise ValueError(f"메인 앱에 그런 작업이 없습니다: {sid}")
    with server_owner(main / "raw"), server_owner(clone / "raw"):
        spec = json.loads((specs / f"{sid}.json").read_text(encoding="utf-8"))
        if spec.get("state") == "정리됨" and not spec.get("worktree") and not spec.get("branch"):
            dest = clone / "raw/specs" / name / f"{sid}.json"
            if dest.exists():
                raise ValueError(f"유지보수 앱에 이미 있습니다: {sid}")
            print(f"1/2: 미시작 명세 {sid} 를 유지보수 앱으로 옮깁니다.", flush=True)
            write(dest, spec)
            _finish_move(main, clone, name, sid, spec, step="2/2")
            return dest
        branch = spec.get("branch") or sid
        tree = worktree_home(clone) / sid
        log = clone / "raw/work" / tree.parent.name / f"{sid}.jsonl"
        if (clone / "raw/specs" / name / f"{sid}.json").exists() or tree.exists() or log.exists():
            raise ValueError(f"유지보수 앱에 이미 있습니다: {sid}")
        if git(main, "branch", "--show-current") == branch:
            raise ValueError(f"메인 체크아웃이 {branch} 에 있습니다. main 으로 돌린 뒤 옮기세요")
        git(clone, "fetch", "--quiet", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        remote = git(clone, "rev-parse", f"refs/remotes/origin/{branch}")
        local = git(main, "rev-parse", f"refs/heads/{branch}")
        if local != remote:
            raise ValueError(f"{branch} 의 로컬({local[:8]})과 원격({remote[:8]})이 다릅니다. 푸시한 뒤 옮기세요")
        print(f"1/3: {branch} 를 {tree} 에 엽니다.", flush=True)
        git(clone, "worktree", "add", "--quiet", "-b", branch, str(tree), remote)
        print("2/3: 명세와 작업 기록을 옮깁니다.", flush=True)
        old = spec.get("worktree")
        write(clone / "raw/specs" / name / f"{sid}.json", {**spec, "worktree": str(tree), "workspace_mode": "worktree"})
        rows = main / "raw/work" / name / f"{sid}.jsonl"   # `work.record` of a branch-mode task
        if rows.is_file():
            log.parent.mkdir(parents=True, exist_ok=True)
            # `work.recall` keeps only rows whose `path` is the task's checkout.
            log.write_text("".join(json.dumps({**row, "path": str(tree)} if row.get("path") == old else row,
                                              ensure_ascii=False) + "\n"
                                   for row in map(json.loads, rows.read_text(encoding="utf-8").splitlines())),
                           encoding="utf-8", newline="\n")
        _finish_move(main, clone, name, sid, spec, step="3/3")
    return tree


def write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "move"))
    parser.add_argument("task", nargs="?", help="move: the task to move")
    parser.add_argument("--main", type=Path, default=ROOT, help="the main checkout (default: this one)")
    args = parser.parse_args()
    try:
        if args.action == "move":
            if not args.task:
                parser.error("move 에는 작업 이름이 필요합니다")
            move(args.task, args.main)
        else:
            setup(args.main)
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"멈춤: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
