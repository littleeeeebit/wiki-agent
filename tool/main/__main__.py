"""`python tool/main` — the pipelines live beside this folder, so `tool/` goes on the path."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.paths import PACKAGED  # noqa: E402

if not PACKAGED:
    import eval_inputs

    eval_inputs.restore(group="runtime")

from main.app import main  # noqa: E402

raise SystemExit(main())
