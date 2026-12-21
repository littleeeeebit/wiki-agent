"""Run this hosted Windows shard and propagate pytest's result."""

import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path.cwd()))
from tool.suite_cost import baseline, distribute, modules  # noqa: E402


def suite_path(path):
    # Git for Windows' bin and cmd launchers start a second process for every fixture Git call.
    entries = path.split(os.pathsep)
    for i, entry in enumerate(entries):
        folder = Path(entry)
        if not (folder / "git.exe").is_file():
            continue
        native = folder.parent / "mingw64/bin"
        if (folder.is_absolute() and folder.parent.name.lower() == "git"
                and folder.name.lower() in ("bin", "cmd") and (native / "git.exe").is_file()):
            entries.insert(i, str(native))
        break
    return os.pathsep.join(entries)


shard = int(os.environ["PYTEST_SHARD"])
groups = distribute(modules(), baseline(), int(os.environ["PYTEST_SHARDS"]))
if not 0 <= shard < len(groups):
    raise ValueError("Invalid Windows shard")
selected = groups[shard]
raise SystemExit(subprocess.call([
    sys.executable, "-u", "-m", "pytest", *selected, "-n", "4", "-vv",
    "-p", "tool.suite_cost", "--suite-report=pytest-costs.json",
    "--maxfail=0", "--durations=25", "--junitxml=pytest-windows.xml",
], env={**os.environ, "PATH": suite_path(os.environ["PATH"])}))
