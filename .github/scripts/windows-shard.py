"""Run this hosted Windows shard and propagate pytest's result."""

import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path.cwd()))
from tool.suite_cost import baseline, distribute, modules  # noqa: E402

shard = int(os.environ["PYTEST_SHARD"])
groups = distribute(modules(), baseline(), int(os.environ["PYTEST_SHARDS"]))
if not 0 <= shard < len(groups):
    raise ValueError("Invalid Windows shard")
selected = groups[shard]
raise SystemExit(subprocess.call([
    sys.executable, "-u", "-m", "pytest", *selected, "-n", "4", "-vv",
    "-p", "tool.suite_cost", "--suite-report=pytest-costs.json",
    "--maxfail=0", "--durations=25", "--junitxml=pytest-windows.xml",
]))
