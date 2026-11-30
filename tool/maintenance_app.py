"""Make the maintenance app: a second clone of wiki-agent that maintains wiki-agent itself.

`python tool/maintenance_app.py setup [--main PATH]` clones the main checkout at
the commit it runs into `<parent>/<name>-maint/<name>`, so the repository keeps
its name and its records their paths. Its `raw/`, its server lock and its
window's exe are its own; `tool/app.cmd` starts it beside the main window.
The plan is `docs/plans/maintenance/0-overview.md`. Printed text is Korean:
the person running the setup reads it.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

from agent import cli_command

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


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup",))
    parser.add_argument("--main", type=Path, default=ROOT, help="the main checkout (default: this one)")
    args = parser.parse_args()
    try:
        setup(args.main)
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"멈춤: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
