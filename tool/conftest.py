"""Every test runs against an empty home, never the machine's user-level hooks.

Set in the environment rather than patched on the module, so the installers
the tests start as subprocesses see the same empty home.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# Loaded on its own too (`test_verification_runtime` runs it with `runpy`), where pytest has not put `tool` on the path.
if (here := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, here)
import eval_inputs  # noqa: E402
from common import process, shell  # noqa: E402
from eval import model_overlay_inputs, model_overlay_opt02, model_overlay_opt03, model_overlay_validation  # noqa: E402
from eval import model_overlay_opt04  # noqa: E402

# A test worker has no console of its own: every console child it started flashed a window on the owner's screen.
process.hide_child_consoles()


@pytest.fixture(autouse=True)
def codex_caps():
    """Stand-in CLI processes must never probe the developer's Codex installation."""
    from unittest.mock import patch

    from common import codex_cli

    stages = dict.fromkeys(("view_image", "hooks", "multi_agent_v2", "apps", "plugins", "computer_use",
                            "shell_tool", "unified_exec", "browser_use", "browser_use_external", "in_app_browser",
                            "browser_use_full_cdp_access", "memories", "image_generation", "sleep_tool",
                            "goals", "code_mode_host"), "stable")
    stages.update(multi_agent="deprecated", default_mode_request_user_input="under development",
                  request_permissions_tool="under development")
    flags = frozenset({"--web-search", "--service-tier", "--effort", "--no-subagents", "--no-read-memories"})
    profile = codex_cli.Capabilities({name: (stage, True) for name, stage in stages.items()}, flags)
    with patch.object(codex_cli, "capabilities", lambda command: profile):
        yield


@pytest.fixture(autouse=True)
def _no_bare_powershell_left():
    """A test that patches `shutil.which` to return a bare name and reaches `shell.detect` cached `pwsh` with no
    path; every later test on that worker launched it inside an owned job, where `CreateProcessW` does not search
    PATH (CI run 46385397151: Windows error 2 in 24 tests on one worker). Such a cache goes back to what the
    worker had; a real detection, all absolute paths, is kept, so the next test does not probe again."""

    before = shell._detected
    yield
    if any(not os.path.isabs(found.executable) for found in shell._detected or ()):
        shell._detected = before


@pytest.hookimpl(optionalhook=True, tryfirst=True)
def pytest_xdist_auto_num_workers(config):
    full = any(Path(arg.split("::", 1)[0]).resolve() == Path(__file__).resolve().parent for arg in config.args)
    focused = config.option.keyword or config.option.markexpr or config.getoption("lf", False)
    if not full or focused:
        return 0
    cpus = os.cpu_count() or 1
    if os.environ.get("WIKI_FINAL_RUN") != "1":
        return min(4, cpus)
    # Only the repository's own final command asks for adaptive scheduling.
    if not getattr(config.option, "suite_report", None):
        return min(2, cpus)
    import machine

    cpu, ram = machine._cpu(), machine._ram()
    if cpu is None or ram is None:
        return min(2, cpus)
    available = int(cpus * (1 - cpu / 100))
    return max(1, min(cpus, 4, available - 1, int((ram[1] - ram[0]) / 2)))


# Windows applications can export TMPDIR pointing at their own shared scratch
# folder. Keep test Git repositories in the user's native temporary directory;
# pytest's explicit --basetemp still takes precedence for its fixtures.
if os.name == "nt" and os.environ.get("TEMP"):
    os.environ["TMPDIR"] = os.environ["TEMP"]
    tempfile.tempdir = None

# The machine's GPU queue and its load (`gpu_queue`, `machine`): a queue of the tests' own, never the owner's,
# whose real jobs a test would wait behind, and a machine with room, so no test waits on the real floor. A test
# of the queue gives each case a folder of its own. A session marker the tests were started under goes too.
os.environ["WIKI_AGENT_GPU_HOME"] = tempfile.mkdtemp(prefix="wiki-gpu-")
_load = Path(tempfile.mkdtemp(prefix="wiki-load-")) / "load.json"
_load.write_text('{"cpu": 1.0, "ram": [1, 32], "gpus": [], "holders": []}', encoding="utf-8")
os.environ["WIKI_AGENT_LOAD_FILE"] = str(_load)
# The download ceiling's proxy (`netcap`, plan 17): a folder of the tests' own and none started, so a hooked call or
# a gate in a test never leaves a proxy running; `test_netcap` starts its own. The owner's variables go too.
os.environ["WIKI_AGENT_NET_HOME"] = tempfile.mkdtemp(prefix="wiki-net-")
os.environ["WIKI_AGENT_NETCAP"] = "off"
for _name in ("WIKI_AGENT_JOB", "WIKI_AGENT_ROLE"):
    os.environ.pop(_name, None)

os.environ["WIKI_USER_HOME"] = tempfile.mkdtemp(prefix="wiki-home-")
os.environ["WIKI_DATA_HOME"] = tempfile.mkdtemp(prefix="wiki-data-")

# `search.ask` reaches the daemon only when this is unset. A test that spawned
# one would start a real daemon and download its model.
os.environ["WIKI_SEARCH"] = "off"

# No key and no seeded cache: opening a pull request translates it, and with
# the checkout's `.env` every such test spent a live Gemini request.
_scratch = tempfile.mkdtemp(prefix="wiki-translate-")
os.environ["TRANSLATE_ENV"] = os.path.join(_scratch, "absent.env")
os.environ["TRANSLATE_CACHE"] = os.path.join(_scratch, "cache.sqlite3")
# An absent file still falls back to the inherited machine key.
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("TRANSLATE_CLAUDE_API_KEY", None)
os.environ.pop("TRANSLATE_OPENAI_API_KEY", None)

# The same for Jev: the hub's `.env` holds a live TypeSafe key, and a machine
# may export one too. No test reads either; a test that wants a key writes
# its own file and points `JEV_ENV` at it.
os.environ["JEV_ENV"] = os.path.join(_scratch, "absent-jev.env")
# Langfuse's keys are read beside Jev's (`main.tracing`): no test sends a trace.
for _name in ("TYPESAFE_API_KEY", "WIKI_JEV", "WIKI_JEV_MODE", "WIKI_JEV_MODEL", "WIKI_JEV_DEGRADED",
              "LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
    os.environ.pop(_name, None)
# An uncertain verdict in active mode would start a real host CLI (`knowledge.host_decides`):
# a test that wants the fallback turns it on and stubs the host.
os.environ["WIKI_JEV_FALLBACK"] = "off"


def pytest_configure():
    # Guard and replay read their fixtures while pytest imports test modules.
    eval_inputs.restore()


@pytest.fixture(scope="session")
def validation_inputs():
    return model_overlay_validation.build()


@pytest.fixture(scope="session")
def successor_inputs(validation_inputs):
    model_overlay_opt02.build()
    return validation_inputs


@pytest.fixture(scope="session")
def opt03_inputs(validation_inputs):
    model_overlay_opt03.build()
    return validation_inputs


@pytest.fixture(scope="session")
def opt04_inputs(opt_inputs, successor_inputs, opt03_inputs):
    model_overlay_opt04.build()
    return opt03_inputs


@pytest.fixture(scope="session")
def opt_inputs():
    model_overlay_inputs.build()
    # The closed campaign used the snapshot's seeds, even after production changed.
    snapshot, _ = eval_inputs.inventory(eval_inputs.ROOT)
    return {profile: eval_inputs.local_git(eval_inputs.ROOT, "show", f"{snapshot}:tool/prompts/models/{profile}.md")
            for _, _, profile in model_overlay_inputs.MODELS}


@pytest.fixture(scope="session")
def oneshot_base(tmp_path_factory):
    """Build one immutable base per worker for all modules borrowing the oneshot world."""
    from main import oneshot

    tree = tmp_path_factory.mktemp("oneshot-base")
    identity = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                for what, value in (("NAME", "Oneshot test"), ("EMAIL", "oneshot@example.test"))}
    for args in (["init", "-b", oneshot.BRANCH], ["config", "--local", "maintenance.auto", "false"],
                 ["commit", "--allow-empty", "-m", "base"]):
        subprocess.run(["git", *args], cwd=tree, env={**os.environ, **identity}, check=True, capture_output=True)
    return tree, identity


@pytest.fixture(scope="session")
def slice_base(tmp_path_factory, oneshot_base):
    """Seed main and its bare origin once per worker. Each test copies both before adding worktrees."""
    base, identity = oneshot_base
    root = tmp_path_factory.mktemp("slice-base")
    repo, origin = root / "budget", root / "origin.git"
    shutil.copytree(base, repo)
    for args in (["branch", "-m", "main"], ["init", "--bare", "-b", "main", str(origin)],
                 ["-C", str(origin), "config", "receive.autoGC", "false"],
                 ["remote", "add", "origin", origin.as_posix()], ["push", "-q", "-u", "origin", "main"]):
        subprocess.run(["git", *args], cwd=repo, env={**os.environ, **identity}, check=True, capture_output=True)
    return root, identity
