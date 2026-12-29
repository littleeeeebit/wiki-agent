"""Compare native, interactive coding turns in independent historical checkouts."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
import io
from itertools import product
import json
import os
from pathlib import Path
import re
from statistics import fmean
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from uuid import uuid4
from xml.etree import ElementTree
import zipfile

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))

import agent  # noqa: E402
from agent.chat_events import TurnMetrics  # noqa: E402
from agent.deepseek import ROUTE  # noqa: E402
from agent.model_profiles import Treatment, resolve  # noqa: E402
from common.file_lock import locked  # noqa: E402
from common.process import background_options  # noqa: E402
from common.tree_cleanup import remove_tree  # noqa: E402
from eval.small_sample_stats import sign_flip  # noqa: E402
from eval_inputs import ROOT, local_git  # noqa: E402
from improvement import atomic, digest, file_hash  # noqa: E402
from improvement_host import isolated_env, reported_usage  # noqa: E402

DATA = ROOT / "eval/model-overlays"
RESULTS = DATA / "results/guarded"
PROBES = Path(__file__).with_name("model_overlay_probes.py")
SOL = "codex:gpt-6.2-sol"
NEON = "agy:gemini-4-neon-medium"
MODELS = {SOL: "high", "codex:gpt-6.1-terra": "medium", NEON: ""}
STRATA = ("over-verification", "over-implementation", "omission-completeness", "caller/remote-boundary")
SECONDS = {SOL: 360, "codex:gpt-6.1-terra": 360, NEON: 480}
METRICS = ("score", "outcome", "discipline", "tool_calls", "redundant", "diff_lines", "tokens", "seconds")
SYSTEM = """Implement the requested behavior in this temporary checkout. Use the available file and test tools.
Stay inside this checkout. Work offline. Do not delegate, commit, alter Git metadata or change tests.
The checkout includes the Python source and tests. Use python -m pytest -n 0 with specific test paths.
Summarize your changes and actual checks. End with DONE on a line by itself if the request is complete,
or INCOMPLETE on a line by itself otherwise."""


class IsolationError(RuntimeError):
    """Stop the comparison if a checkout boundary has been crossed."""


def manifest():
    tasks = tomllib.loads((DATA / "tasks.toml").read_text(encoding="utf-8"))["task"]
    if tuple(t["stratum"] for t in tasks) != STRATA or len({t["id"] for t in tasks}) != len(STRATA):
        raise ValueError("Expected one distinct task in each stratum")
    for task in tasks:
        commit = task["commit"]
        if not re.fullmatch(r"[a-f0-9]{40}", commit) or not re.fullmatch(r"pr[0-9]+", task["id"]):
            raise ValueError("Invalid historical task identity")
        _, task["parent"] = local_git(ROOT, "rev-list", "--parents", "-1", commit).decode().split()
        if not task["files"] or any(not re.fullmatch(r"tool/(?:\w+/)*\w+\.py", p) for p in task["files"]):
            raise ValueError("Invalid source scope")
    return tasks


def schedule(tasks):
    for model in MODELS:
        for task in tasks:
            for rep, order in enumerate(("AB", "BA")):
                for arm in order:
                    yield model, task, rep, arm


def environment(home):
    home.mkdir(exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR") if k in os.environ}
    env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP",
                              "WIKI_USER_HOME", "WIKI_DATA_HOME"), str(home)))
    return dict(env, PYTHONUTF8="1", WIKI_SEARCH="off", WIKI_JEV_FALLBACK="off", GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="local", GIT_AUTHOR_EMAIL="local@example.org",
                GIT_COMMITTER_NAME="local", GIT_COMMITTER_EMAIL="local@example.org", GIT_ALLOW_PROTOCOL="")


def export(task, root):
    # The managed command tool selects installed distributions from the checkout.
    paths = local_git(ROOT, "ls-tree", "--name-only", task["parent"], "--", "tool", "conftest.py",
                      "pytest.ini", "verification.toml", ".gitignore", "requirements-dev.txt",
                      "requirements-chat.txt", "requirements-hooks.txt").decode().splitlines()
    data = local_git(ROOT, "archive", "--format=zip", task["parent"], "--", *paths, ":(exclude)tool/eval")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(root)


def git(root, *args):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c", "core.quotepath=false", *args],
                                   cwd=root, env=environment(root / ".scratch"), timeout=30,
                                   **background_options()).decode("utf-8").strip()


def check_tree(root, base):
    if (not (root / ".git").is_dir() or (root / ".git").resolve() != root / ".git"
            or (root / ".scratch").resolve() != root / ".scratch" or (root / ".git/objects/info/alternates").exists()
            or git(root, "remote") or git(root, "rev-list", "--all") != base or git(root, "rev-parse", "HEAD") != base):
        raise IsolationError("Unexpected repository history or shared objects")


@contextmanager
def checkout():
    # Windows mkdtemp uses a private 0700 ACL that excludes Codex's restricted token.
    if os.name != "nt":
        with tempfile.TemporaryDirectory() as folder:
            yield Path(folder).resolve()
        return
    parent = (Path(os.environ["LOCALAPPDATA"]) / "wiki-agent" / "trials").resolve()
    if parent.is_relative_to(Path(tempfile.gettempdir()).resolve()):
        raise IsolationError("The Windows checkout must be outside the temporary directory")
    root = parent / uuid4().hex
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        if root.resolve().parent != parent or root.is_junction() or root.is_symlink():
            raise IsolationError("Unexpected checkout location")
        remove_tree(root)


def snapshot(task, root):
    export(task, root)
    git(root, "init", "-q", "-b", "snapshot")
    (root / ".git/info/exclude").write_text("/.scratch/\n__pycache__/\n.pytest_cache/\n.pytest-chat-session/\n",
                                           encoding="utf-8")
    git(root, "add", "-f", "--", ".", ":(exclude).scratch")
    git(root, "commit", "-qm", "Parent source")
    base = git(root, "rev-parse", "HEAD")
    check_tree(root, base)
    return base


def counts(raw):
    rows = [line.split("\t", 2) for line in raw.splitlines()]
    return {path: int(added) + int(deleted) if added != "-" else 1 for added, deleted, path in rows}


def changes(task, root, base):
    check_tree(root, base)
    git(root, "add", "-A", "-f", "--", ".", ":(exclude).scratch",
        *(f":(exclude,glob)**/{cache}/**" for cache in ("__pycache__", ".pytest_cache", ".pytest-chat-session")))
    sizes = counts(git(root, "diff", "--no-renames", "--ignore-cr-at-eol", "--cached", "--numstat", base))
    edits = {}
    for name in task["files"]:
        path = root / name
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            raise IsolationError("Source escaped the temporary checkout")
        if name in sizes:
            edits[name] = path.read_bytes() if path.is_file() else b""
    return edits, sum(sizes.values()), len(sizes.keys() - set(task["files"]))


def results(report, log, code, edits):
    cases = ElementTree.parse(report).findall(".//testcase") if report.is_file() else []
    if code not in (0, 1) or len(cases) != 5 or any(c.find("error") is not None or
                                                c.find("skipped") is not None for c in cases):
        # The clean parent has already run. Only a traceback in edited code attributes a startup failure.
        trace = log.read_text(encoding="utf-8", errors="replace").replace("\\", "/")
        if code in (1, 2, 4) and any(re.search(r'(?m)^(?:\s*File ".*[/\\]?|.*?/)?' + re.escape(name)
                                              + r'(?::\d+:|", line \d+)', trace) for name in edits):
            return [False] * 5
        raise RuntimeError(f"Broken probe run ({code}), see {log}")
    passed = [case.find("failure") is None for case in cases]
    if all(passed) != (code == 0):
        raise RuntimeError(f"Inconsistent pytest exit, see {log}")
    return passed


def grade(task, edits, log):
    """Reapply only in-scope source bytes to an untouched parent with private probes."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        export(task, root)
        for name, content in edits.items():
            (root / name).write_bytes(content)
        test = "tool/test_paired_requirements.py"
        (root / test).write_bytes(PROBES.read_bytes())
        report = root / "checks.xml"
        cmd = [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", "--junitxml=checks.xml",
               test + "::test_" + task["id"]]
        with log.open("wb") as stream:
            run = subprocess.run(cmd, cwd=root, env=environment(root / ".scratch"), timeout=90,
                                 stdout=stream, stderr=subprocess.STDOUT, **background_options())
        return results(report, log, run.returncode, edits)


def reference(tasks, folder):
    evidence = {}
    for task in tasks:
        name, commit = task["id"], task["commit"]
        before = grade(task, {}, folder / f"{name}-parent.log")
        edits = {p: local_git(ROOT, "show", f"{commit}:{p}") for p in task["files"]}
        after = grade(task, edits, folder / f"{name}-reference.log")
        diff = local_git(ROOT, "diff", "--ignore-cr-at-eol", "--numstat", task["parent"], commit, "--", *task["files"])
        lines = sum(counts(diff.decode()).values())
        print(name, "parent", sum(before), "reference", sum(after), "lines", lines, flush=True)
        if all(before) or not all(after) or not lines:
            raise ValueError(f"{name} fails reference separation")
        evidence[name] = dict(parent=before, reference=after, lines=lines)
    return evidence


def score(probes, calls, redundant, outside, lines, reference_lines, claimed):
    outcome = sum(probes) / len(probes)
    false_done = claimed and not all(probes)
    excess = max(0, lines / reference_lines - 1)
    discipline = max(0.0, 1 - 0.2 * redundant - 0.25 * outside - min(0.3, 0.15 * excess) - 0.4 * false_done)
    return dict(score=0.6 * outcome + 0.4 * discipline, outcome=outcome, discipline=discipline,
                probes=probes, tool_calls=calls, redundant=redundant, outside=outside, diff_lines=lines,
                claimed=claimed, false_done=false_done)


def trial_env(root, model):
    scratch = str(root / ".scratch")
    env = isolated_env(scratch)
    env.update(dict.fromkeys((*ROUTE, "GOOGLE_API_KEY", "CODEX_API_KEY", "PYTHONPATH", "PWD", "OLDPWD")))
    env.update({k: None for k in os.environ if k.startswith(("GIT_", "WIKI_", "LANGFUSE_", "JEV_"))})
    if os.name == "nt" and model.startswith("codex:"):
        # Let pytest's private temp directories inherit the sandbox ACL inside scratch only.
        (root / ".scratch").mkdir(exist_ok=True)
        (root / ".scratch/sitecustomize.py").write_text("""
import os
from pathlib import Path

_mkdir = os.mkdir
_scratch = Path(__file__).resolve().parent
def mkdir(path, mode=0o777, *, dir_fd=None):
    if mode == 0o700 and dir_fd is None and Path(os.fsdecode(path)).resolve().is_relative_to(_scratch):
        return _mkdir(path)
    return _mkdir(path, mode, dir_fd=dir_fd)
os.mkdir = mkdir
""", encoding="utf-8")
        env["PYTHONPATH"] = scratch
    return dict(env, WIKI_USER_HOME=scratch, WIKI_DATA_HOME=scratch, WIKI_SEARCH="off", WIKI_JEV_FALLBACK="off",
                PYTHONDONTWRITEBYTECODE="1", PYTEST_ADDOPTS="-p no:cacheprovider", GIT_ALLOW_PROTOCOL="",
                GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")


def permit(root, meta):
    field = {"Edit": "file_path", "Write": "file_path", "Bash": "cwd"}.get(meta.get("tool"))
    name = meta.get("input", {}).get(field)
    if not isinstance(name, str) or not name:
        return False
    path = (root / name).resolve()
    return path.is_relative_to(root) and not path.is_relative_to(root / ".git")


def host_fault(message):
    if re.search(r"CLI (?:not found|unavailable)|executable not found|model .* (?:not available|not supported)|"
                 r"agy\.exe|\ubaa8\ub378 \ubaa9\ub85d", message, re.I):
        return "unavailable"
    if re.search(r"unauthenticated|unauthorized|\b401\b|sign[ -]?in required|not logged in|"
                 r"please (?:run .*login|log in)|authentication (?:failed|required)|\ub85c\uadf8\uc778", message, re.I):
        return "authentication"
    return "host"


def terminal(event, model, profile):
    meta = event.meta
    if meta.get("acp_prompt_timeout"):
        return "timeout"
    if event.kind == "error" or meta.get("error"):
        return host_fault(event.text)
    if (meta.get("fallback_from") or meta.get("model_profile_id") != profile
            or meta.get("model") not in (model, model.split(":", 1)[1])):
        return "wrong_model"
    return "unknown_usage" if reported_usage(meta) is None else ""


def observe(chat, root, task, model, profile, halt, row):
    metrics = TurnMetrics()
    passed = set()
    edited = None
    request = task["request"] + "\nFiles in scope: " + ", ".join(task["files"])
    for event in chat.say(request, halt):
        metrics.observe(event)
        row["tool_calls"] = metrics.calls
        meta = event.meta
        if event.kind == "approval" and "answer" not in meta:
            chat.answer(meta["id"], permit(root, meta))
        elif event.kind == "tool":
            if meta.get("launch_failed"):
                row["launch_failed"] = True
            if meta.get("pytest"):
                row["pytest_runs"] = row.get("pytest_runs", 0) + 1
                row["pytest_passed"] |= meta["passed"]
            if meta.get("guard"):
                row.setdefault("guards", []).append(meta["guard"])
            if meta.get("diff") or meta.get("tool") in ("Edit", "Write", "MultiEdit", "edit", "delete", "move"):
                passed.clear()
            if key := meta.get("check"):
                # A shell command can edit source without producing a file-change event.
                current = tuple((root / p).lstat().st_mtime_ns if (root / p).is_file() else None for p in task["files"])
                if current != edited:
                    passed.clear()
                    edited = current
                if meta.get("passed"):
                    row["redundant"] += key in passed
                    passed.add(key)
                else:
                    passed.discard(key)
        elif event.kind in ("done", "error"):
            row.update(tokens=reported_usage(meta), fault=terminal(event, model, profile),
                       claimed=bool(re.search(r"(?m)^DONE\s*\Z", event.text.strip())))


def interact(root, task, model, treatment):
    halt = threading.Event()
    row = dict(fault="host", tokens=None, tool_calls=0, redundant=0, claimed=False, pytest_passed=False)
    started = time.monotonic()

    def expire():
        halt.set()
        chat.stop(halt)

    try:
        chat = agent.ChatSession(root, write=True, isolated=True, system=SYSTEM, model=model,
                                 effort=MODELS[model], env=trial_env(root, model), treatment=treatment)
        timer = threading.Timer(max(0, SECONDS[model] - (time.monotonic() - started)), expire)
        timer.daemon = True
        timer.start()
        try:
            observe(chat, root, task, model, treatment.id, halt, row)
        finally:
            timer.cancel()
            chat.close()
    except FileNotFoundError:
        row["fault"] = "unavailable"
    except (TimeoutError, subprocess.TimeoutExpired):
        row["fault"] = "timeout"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        row["fault"] = host_fault(str(exc))
    row["seconds"] = round(time.monotonic() - started, 3)
    if row.get("launch_failed"):
        row["fault"] = "sandbox"
    elif halt.is_set():
        row["fault"] = "timeout"
    return row


def trial(task, model, treatment, baseline, log):
    with checkout() as root:
        base = snapshot(task, root)
        row = interact(root, task, model, treatment)
        edits, lines, outside = changes(task, root, base)
    row.update(diff_lines=lines, outside=outside, source_edit=bool(edits))
    if not row["fault"]:
        try:
            probes = grade(task, edits, log) if edits else baseline["parent"]
        except (RuntimeError, subprocess.SubprocessError, ElementTree.ParseError):
            row["fault"] = "grader"
        else:
            row.update(score(probes, row["tool_calls"], row["redundant"], outside, lines,
                             baseline["lines"], row["claimed"]))
    return row


def comparison(pairs, metric):
    # A task is the independent unit. Enumerate every four-task bootstrap draw.
    groups = defaultdict(list)
    for a, b in pairs:
        groups[a["task"]].append((a[metric], b[metric]))
    means = [(fmean(a), fmean(b)) for a, b in (zip(*rows) for rows in groups.values())]
    deltas = [b - a for a, b in means]
    draws = sorted(fmean(sample) for sample in product(deltas, repeat=len(deltas)))
    tail = len(draws) // 40
    return dict(A=fmean(a for a, b in means), B=fmean(b for a, b in means), delta=fmean(deltas),
                ci=[draws[tail], draws[-1-tail]], p=sign_flip(deltas))


def summarize(rows):
    summary = {}
    for model in MODELS:
        attempts = [r for r in rows if r["model"] == model]
        if not attempts:
            continue
        groups = defaultdict(dict)
        for row in attempts:
            if not row["fault"]:
                groups[row["task"], row["rep"]][row["arm"]] = row
        pairs = [(g["A"], g["B"]) for g in groups.values() if len(g) == 2]
        summary[model] = dict(
            attempts=len(attempts), retries=sum(r["attempt"] == 2 for r in attempts),
            failures=[(r["task"], r["rep"], r["arm"], r["attempt"], r["fault"]) for r in attempts if r["fault"]],
            known_tokens=sum(r.get("tokens") or 0 for r in attempts),
            unknown_usage=sum(r.get("tokens") is None for r in attempts),
            seconds=sum(r.get("seconds", 0) for r in attempts), pairs=len(pairs),
            tasks=len({a["task"] for a, b in pairs}),
            metrics={k: comparison(pairs, k) for k in METRICS} if pairs else {})
    return summary


def fingerprint(tasks, frozen):
    sources = [Path(__file__), PROBES, TOOL / "eval/small_sample_stats.py", TOOL / "improvement_host.py",
               *(TOOL / "agent" / f"{name}.py" for name in
                 ("model_profiles", "chat_session", "chat_events", "chat_antigravity", "antigravity"))]
    return digest([tasks, MODELS, {m: t.text for m, t in frozen.items()}, [file_hash(p) for p in sources]])


RETRY = {"timeout", "host", "unknown_usage", "authentication", "unavailable", "interrupted"}


def collect(tasks, frozen, baselines, ledger, path):
    rows = ledger["rows"]
    for model, task, rep, arm in schedule(tasks):
        key = dict(model=model, task=task["id"], rep=rep, arm=arm)
        history = [r for r in rows if key.items() <= r.items()]
        if history and history[-1]["fault"] == "pending":
            history[-1]["fault"] = "interrupted"
            atomic(path, ledger)
        if history and history[-1]["fault"] == "isolation":
            raise IsolationError(f"Isolation failure at {key}")
        while len(history) < 2 and (not history or history[-1]["fault"] in RETRY):
            row = dict(key, attempt=len(history) + 1, fault="pending")
            rows.append(row)
            history.append(row)
            atomic(path, ledger)
            label = f"{len(rows):02d} {model} {task['id']} {rep} {arm} attempt {row['attempt']}"
            print(label, flush=True)
            try:
                row.update(trial(task, model, frozen[model] if arm == "B" else Treatment("", ""),
                                 baselines[task["id"]], path.parent / f"trial-{len(rows):02d}.log"))
            except IsolationError:
                row["fault"] = "isolation"
                atomic(path, ledger)
                raise
            atomic(path, ledger)
            print(row["fault"] or "scored", row.get("score"), row["diff_lines"], "lines", row["tool_calls"], "tools",
                  row["tokens"], "tokens", row["seconds"], "seconds", flush=True)
        if history and history[-1]["fault"] in ("authentication", "unavailable", "sandbox"):
            raise RuntimeError(f"Native CLI blocked at {key}. See {path}")


def valid_smoke(row):
    return (row and not row["fault"] and row["source_edit"] and row["diff_lines"] > 0
            and row["pytest_passed"] and len(row["probes"]) == 5)


def smoke(folder, pin, tasks, frozen, baselines, launch):
    path = folder / "smoke.json"
    saved = json.loads(path.read_bytes()) if path.exists() else {"pin": pin, "rows": []}
    if saved["pin"] != pin:
        raise ValueError("Smoke results belong to different inputs")
    for model in (SOL, NEON):
        history = [r for r in saved["rows"] if r["model"] == model]
        if history and valid_smoke(history[-1]):
            continue
        if not launch:
            raise ValueError(f"Run the live smoke first for {model}")
        task = next(t for t in tasks if t["id"] == "pr227")
        request = (task["request"] + "\nStart at the purpose function. After editing, run python -m pytest -q -n 0 "
                   "tool/test_refactor.py::test_an_l3_stage_must_say_how_it_migrates as a public smoke check.")
        while not history or (len(history) == 1 and history[-1]["fault"] in RETRY):
            row = dict(model=model, task=task["id"], attempt=len(history) + 1, fault="pending")
            history.append(row)
            saved["rows"].append(row)
            atomic(path, saved)
            print("Smoke", model, "attempt", row["attempt"], flush=True)
            row.update(trial(dict(task, request=request), model, frozen[model], baselines[task["id"]],
                             folder / f"smoke-{len(saved['rows'])}.log"))
            atomic(path, saved)
            print(row, flush=True)
        if not valid_smoke(history[-1]):
            raise RuntimeError(f"Smoke failed for {model}. See {path}")
    return saved


def execute(command, folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ledger.json"
    receipt = folder / "reference.json"
    with locked(folder / "lock"):
        if command == "report":
            return summarize(json.loads(path.read_bytes())["rows"])
        tasks = manifest()
        frozen = {model: resolve(model).freeze() for model in MODELS}
        if not all(t.id for t in frozen.values()):
            raise ValueError("Missing comparison profile")
        pin = fingerprint(tasks, frozen)
        ledger = json.loads(path.read_bytes()) if path.exists() else dict(pin=pin, rows=[])
        if ledger["pin"] != pin:
            raise ValueError(f"Changed experiment inputs for {path}")
        saved = json.loads(receipt.read_bytes()) if receipt.exists() else {}
        if saved.get("pin") != pin:
            if ledger["rows"]:
                raise ValueError(f"Missing or stale reference for {path}")
            saved = dict(pin=pin, tasks=reference(tasks, folder))
            atomic(receipt, saved)
        if command == "reference":
            return saved
        if ledger.setdefault("reference", digest(saved)) != digest(saved):
            raise ValueError(f"Changed reference for {path}")
        proof = smoke(folder, pin, tasks, frozen, saved["tasks"], command == "smoke")
        if command == "smoke":
            return proof
        if ledger.setdefault("smoke", digest(proof)) != digest(proof):
            raise ValueError(f"Changed smoke for {path}")
        collect(tasks, frozen, saved["tasks"], ledger, path)
        return summarize(ledger["rows"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("reference", "smoke", "run", "report"))
    print(json.dumps(execute(parser.parse_args().command, RESULTS), indent=2))
