"""Run this hosted Windows shard and propagate pytest's result."""

import os
from pathlib import Path
import subprocess
import sys

files = sorted(set(Path("tool").rglob("test_*.py")) | set(Path("tool").rglob("*_test.py")))
selected = files[int(os.environ["PYTEST_SHARD"])::2]
assert selected, "The test shard is empty"
raise SystemExit(subprocess.call([
    sys.executable, "-u", "-m", "pytest", *map(str, selected), "-n", "4", "-v",
    "--maxfail=0", "--durations=25", "--junitxml=pytest-windows.xml",
]))
