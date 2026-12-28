"""Bounded harness experiments, separately owned by the hub and each project.

Commands are trusted domain adapters, not candidate code. They consume one JSON
request on stdin and return one JSON result. Selection never writes into the
source checkout, deploys hooks, publishes a PR, or changes the repository gate.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

from common.paths import RAW
from common.process import background_options, resumed
from eval_inputs import local_git

HUB = Path(__file__).resolve().parents[1]
STORE = RAW / "improvement"
OVERLAY_PLAN = HUB / "eval/model-overlays/opt-01"
OVERLAY_CONFIG = "55e2cefaad3d5b9ce05b2e4ec6f645a49c6f65f323a4f58bfa619981e13e7690"
VALIDATION = "validation-01"
VALIDATION_CONFIG = "518ddcc0b2844ff80278b02b0c47d2022669c7880c4abce73a0158d52817ef70"
SUCCESSOR = "opt-02"
OPT03 = "opt-03"
OPT04 = "opt-04"
BOUNDED_FEEDBACK = (OPT03, OPT04)
CONFIRMATIONS = (SUCCESSOR, *BOUNDED_FEEDBACK)
OPTIMIZATIONS = ("opt-01", *CONFIRMATIONS)
CAMPAIGN_PINS = {"opt-01": OVERLAY_CONFIG, VALIDATION: VALIDATION_CONFIG,
                 SUCCESSOR: "a8d13ee9db791e50a6fb1b620859de282b7d6e4c9ee2215e4e5b6c017138a0aa",
                 OPT03: "ca5887e8de8ae2e3cbe57779a5d07909863b628dc3f407be1e51c24454bd3399",
                 OPT04: "f350dac8baa8a850fee0a97668ddc9cc6daf77bf2e67283f7caad688d9f877ab"}
RECONSTRUCTION = ("tool/eval-inputs.toml", "tool/eval_inputs.py", "tool/eval/model_overlay_inputs.py")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
STRUCTURAL = {"client_tool", "skill", "memory", "subagent"}
SUPERVISOR = ("tool/improvement.py", "tool/improve.py", "tool/improvement_host.py",
              "tool/improvement_evaluate.py", "tool/improvement_replay.py", "tool/main/improvements.py",
              "eval/", "tool/eval/", "tool/test_", "tool/conftest.py")


class Refused(ValueError):
    """A boundary, measurement or persisted allowance cannot be established."""


def usage_ceiling(value: object) -> dict:
    """Validate an adapter's declared, provider-enforced usage upper bound."""
    if not isinstance(value, dict) or set(value) != {"calls", "tokens"} or any(
            type(value[k]) is not int or value[k] < 0 for k in value):
        raise Refused("Declare a provider-enforced calls/tokens usage ceiling")
    return value


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                     suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
        stream.write("\n")
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def git(repo: Path, *args: str, data: str | None = None) -> str:
    done = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
                          input=data, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60, **background_options())
    if done.returncode:
        raise Refused(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout.strip() if "-z" not in args else done.stdout


def execute(argv: list[str], path: Path, data: bytes | None, seconds: float | None, env: dict,
            halt: threading.Event | None = None, process_group: bool = True) -> tuple[int, bytes, str]:
    """Bounded output and termination of this command's descendants on timeout or interrupt."""
    process_helpers = None
    options = background_options()
    if halt is not None:
        # Reuse the refactoring command's process-tree containment for a run
        # that must remain cancellable without a deadline.
        import refactor_profile as process_helpers
        if os.name == "nt":
            options["creationflags"] |= 0x4
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(argv, cwd=path, stdin=subprocess.PIPE, stdout=output, stderr=errors, env=env,
                                **({"start_new_session": process_group} if os.name != "nt" else {}), **options)
        job = None
        try:
            if process_helpers:
                job = process_helpers._contained(proc)
                resumed(proc)
            deadline = time.monotonic() + seconds if seconds is not None else float("inf")
            while True:
                if halt and halt.is_set():
                    raise Refused("cancelled")
                try:
                    proc.communicate(data, timeout=min(0.5, max(0, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    data = None
                    if time.monotonic() >= deadline:
                        raise
        except BaseException:
            if proc.poll() is None and process_helpers is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                                   timeout=10, **background_options())
                    if proc.poll() is None:
                        proc.kill()
                else:
                    import signal
                    try:
                        os.killpg(proc.pid, signal.SIGKILL) if process_group else proc.kill()
                    except ProcessLookupError:
                        pass
                proc.wait(timeout=10)
            raise
        finally:
            if process_helpers:
                process_helpers._ended(proc, job, process_group)
        output.seek(0)
        raw = output.read(2_000_001)
        if len(raw) > 2_000_000:
            raise Refused("Command output exceeded the record limit; usage is unknown")
        errors.seek(0)
        return proc.returncode, raw, errors.read(8_000).decode("utf-8", "replace")


def identity(repo: Path) -> tuple[Path, str]:
    repo = repo.resolve()
    if Path(git(repo, "rev-parse", "--show-toplevel")).resolve() != repo:
        raise Refused("The experiment must name a repository root")
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    return repo, hashlib.sha256(os.path.normcase(str(common)).encode("utf-8")).hexdigest()


def owner(repo: Path, scope: str, hub: Path = HUB) -> tuple[Path, str]:
    repo, key = identity(repo)
    _, hub_key = identity(hub)
    if scope not in ("hub", "project") or (scope == "hub") != (key == hub_key):
        raise Refused("Hub experiments belong to wiki-agent; project experiments belong to a connected repository")
    return repo, key


def relative(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or "\0" in value:
        raise Refused("Paths must be repository-relative POSIX paths")
    path = PurePosixPath(value)
    if path.is_absolute() or any(p.casefold() in (".", "..", ".git") or p.endswith((".", " "))
                                for p in value.split("/")):
        raise Refused("A path escapes the candidate or reaches Git metadata")
    return value


def matches(path: str, prefix: str) -> bool:
    if os.name == "nt":
        path, prefix = path.casefold(), prefix.casefold()
    return path.startswith(prefix) if prefix.endswith("/") else path == prefix


def finite(value: object, *, positive: bool = False) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and (value > 0 if positive else value >= 0)


def validate_caps(config: dict, caps: dict | None) -> None:
    soft = config.get("soft_caps", [])
    if not isinstance(soft, list) or not all(isinstance(s, str) for s in soft):
        raise Refused("soft_caps must list role names")
    if config.get("profile") == "cli":
        if not {"propose", "critic"} <= set(soft) <= set(caps):
            raise Refused("CLI proposal and criticism require soft_caps")
        if any(not all(caps[stage].values()) for stage in soft):
            raise Refused("Native CLI turns require positive call and token caps")
    elif soft and (config.get("profile") != "refactor" or set(soft) - {"propose"}):
        raise Refused("Only the refactor profile or CLI roles may soften a ceiling")


def _paired_inputs(config, manifest, data, domain="opt-01"):
    if (config.get("domain") != domain or manifest != OVERLAY_PLAN.with_name(domain) / "manifest.json"
            or data.get("experiment") != domain or data.get("splits") != config["tasks"]
            or "evaluate" not in config["soft_caps"] or file_hash(manifest) != config.get("manifest_sha256")):
        raise Refused(f"Paired replay needs the pinned {domain} splits and a soft evaluation cap")


def cli_commands(config: dict, commands: dict, files: dict) -> None:
    for stage in ("propose", "critic"):
        args = commands[stage]
        if len(args) < 4 or Path(args[1]) != HUB / "tool/improvement_host.py" \
                or ("--profile", "cli") not in zip(args, args[1:]):
            raise Refused("CLI roles must use improvement_host.py --profile cli")
    _, *args = commands["evaluate"]
    if len(args) != 3 or args[1] != "--tasks":
        raise Refused("Supply an evaluator and --tasks manifest")
    script, manifest = Path(args[0]), Path(args[2])
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if script == HUB / "tool/eval/model_overlay_ab.py":
        _paired_inputs(config, manifest, data, config["domain"] if config.get("domain") in CONFIRMATIONS else "opt-01")
    elif script == HUB / "tool/improvement_replay.py":
        if "evaluate" not in config["soft_caps"] or data.get("splits") != config["tasks"]:
            raise Refused("CLI replay needs a soft evaluate cap and matching frozen splits")
        for name in ("tool/eval/agent_text_ablation.py", "eval/agent-text/ablation.json"):
            files[str(HUB / name)] = file_hash(HUB / name)
    elif script != HUB / "tool/improvement_evaluate.py" or any(
            task.get("inference") is not False for task in data["tasks"].values()):
        raise Refused("CLI evaluation requires native replay or explicitly offline tasks")


def contract(config: dict, source: Path) -> dict:
    """Freeze the owner-supplied experiment, including external adapter inputs."""
    if not isinstance(config, dict) or config.get("schema") != "wiki-improvement/1":
        raise Refused("Expected schema wiki-improvement/1")
    if not isinstance(config.get("model"), str) or not config["model"].strip():
        raise Refused("Pin the policy model and its version")
    for field in ("rounds", "candidates", "trials", "edits_min", "edits_max", "stall_window", "prune_window"):
        if type(config.get(field)) is not int or config[field] <= 0:
            raise Refused(f"{field} must be a positive integer")
    if config["edits_min"] > config["edits_max"]:
        raise Refused("edits_min exceeds edits_max")
    for field in ("delta", "beta0", "beta1", "w_score", "w_cost", "w_novelty"):
        if not finite(config.get(field)):
            raise Refused(f"{field} must be finite and nonnegative")
    limits = config.get("limits", {})
    unlimited = config.get("profile") == "refactor" and limits is None
    if not unlimited and (not isinstance(limits, dict) or not finite(limits.get("seconds"), positive=True) or any(
            type(limits.get(k)) is not int or limits[k] <= 0 for k in ("calls", "tokens"))):
        raise Refused("Submit positive finite time, call and token limits")
    caps = config.get("caps")
    if not unlimited and (not isinstance(caps, dict) or set(caps) != {"propose", "critic", "evaluate"}):
        raise Refused("Declare usage caps for propose, critic and evaluate")
    for value in (caps or {}).values():
        cap = usage_ceiling(value)
        if not unlimited and any(cap[k] > limits[k] for k in cap):
            raise Refused("An operation's usage ceiling exceeds the total allowance")
    validate_caps(config, caps)
    tasks = config.get("tasks", {})
    for split in ("evolve", "held_out"):
        ids = tasks.get(split)
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or not i.strip() for i in ids) \
                or len(ids) != len(set(ids)):
            raise Refused(f"{split} must contain unique nonempty task IDs")
    if set(tasks["evolve"]) & set(tasks["held_out"]):
        raise Refused("Evolve and held-out task IDs overlap")
    components = config.get("components")
    if not isinstance(components, dict) or not components:
        raise Refused("Declare components and their editable path prefixes")
    for component, paths in components.items():
        if not NAME.fullmatch(component.replace("_", "-")) or not isinstance(paths, list) or not paths:
            raise Refused("Invalid component mapping")
        for path in paths:
            relative(path.rstrip("/"))
    guards = config.get("guards")
    if not isinstance(guards, list) or not guards or len(set(guards)) != len(guards) \
            or any(not isinstance(g, str) or not g for g in guards):
        raise Refused("Declare mandatory domain guard names")
    protected = [relative(p.rstrip("/")) + ("/" if p.endswith("/") else "")
                 for p in config.get("protected", [])]
    patterns = config.get("leakage_patterns", [])
    if not isinstance(patterns, list):
        raise Refused("leakage_patterns must be a list")
    for pattern in patterns:
        re.compile(pattern)
    commands, files = _freeze_commands(config, source, ("propose", "critic", "evaluate"))
    if config.get("profile") == "cli":
        cli_commands(config, commands, files)
    return {**config, "commands": commands, "protected": protected, "files": files,
            "supervisor": file_hash(Path(__file__)), "environment_hash": digest(dict(os.environ))}


def _freeze_commands(config, source, stages):
    files = {str(source.resolve()): file_hash(source)}
    commands = {}
    for stage in stages:
        argv = config.get("commands", {}).get(stage)
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or not a for a in argv):
            raise Refused(f"{stage} must be an argv array, never a shell string")
        executable = shutil.which(argv[0])
        if not executable:
            raise Refused(f"Cannot resolve executable {argv[0]}")
        normalized = [str(Path(executable).resolve())]
        files[normalized[0]] = file_hash(Path(normalized[0]))
        for arg in argv[1:]:
            path = (source.parent / arg).resolve()
            if path.is_file():
                arg = str(path)
                files[arg] = file_hash(path)
            normalized.append(arg)
        commands[stage] = normalized
    declared = config.get("controller_files")
    if not isinstance(declared, list) or not declared:
        raise Refused("Declare evaluator dependencies and immutable task snapshots in controller_files")
    for name in declared:
        path = (source.parent / name).resolve()
        files[str(path)] = file_hash(path)
    return commands, files


def score(result: dict, ids: list[str], trials: int, guards: list[str]) -> dict:
    expected = {(i, t) for i in ids for t in range(trials)}
    found = {}
    rows = result.get("trials")
    if not isinstance(rows, list):
        raise Refused("Evaluator returned no trial records")
    for row in rows:
        if not isinstance(row, dict) or type(row.get("trial")) is not int:
            raise Refused("Malformed trial")
        key = (row.get("id"), row["trial"])
        if key not in expected or key in found:
            raise Refused("Unknown or duplicate trial")
        if not finite(row.get("reward")) or row["reward"] > 1 or not finite(row.get("tokens")):
            raise Refused("Rewards must be in [0, 1] and token costs must be known")
        found[key] = row
    missing = len(expected - found.keys())
    return {"score": sum(r["reward"] for r in found.values()) / len(expected),
            "cost": sum(r["tokens"] for r in found.values()) / len(expected), "missing": missing,
            "guards": {g: result.get("guards", {}).get(g) is True for g in guards},
            "per_task": {i: sum(found.get((i, t), {}).get("reward", 0) for t in range(trials)) / trials
                         for i in ids}, "trials": rows}


def admissible(candidate: dict, incumbent: dict, best: float, config: dict, novelty: int) -> tuple[bool, str]:
    if candidate["missing"] or not all(candidate["guards"].values()):
        return False, "incomplete evaluation or domain guard failed"
    gain = candidate["score"] - incumbent["score"]
    if candidate["score"] < best - config["delta"]:
        return False, "below the noise-adjusted best-score floor"
    if incumbent["cost"] == 0 and candidate["cost"] > 0:
        return False, "added cost has no nonzero reference for the relative cost rule"
    cost = (candidate["cost"] - incumbent["cost"]) / incumbent["cost"] if incumbent["cost"] else 0
    if gain > config["delta"]:
        ok = cost <= config["beta0"] + config["beta1"] * gain
    else:
        ok = config["w_score"] * gain - config["w_cost"] * cost + config["w_novelty"] * novelty > 0
    return ok, "admissible" if ok else "performance gain does not justify cost and complexity"


def proposal_edits(proposal: dict) -> list[dict]:
    edits = proposal.get("edits")
    if not isinstance(edits, list) or not all(isinstance(e, dict) and isinstance(e.get("component"), str)
                                               for e in edits):
        raise Refused("Expected a list of edits with component names")
    return edits


class Experiment:
    def __init__(self, repo: Path, scope: str, name: str, *, hub: Path = HUB, store: Path = STORE,
                 halt: threading.Event | None = None):
        if not NAME.fullmatch(name):
            raise Refused("Experiment names use 1-48 lowercase letters, digits and hyphens")
        self.repo, self.key = owner(repo, scope, hub)
        self.hub, self.scope, self.name = hub.resolve(), scope, name
        self.root = store.resolve() / scope / self.key / name
        self.state_file = self.root / "state.json"
        self._clock = None
        self.halt = halt

    @contextlib.contextmanager
    def locked(self):
        """OS-owned locking survives crashes without reclaiming another worker's lock."""
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "lock").open("a+b") as stream:
            stream.seek(0)
            stream.write(b"0")
            stream.flush()
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Refused("This experiment already has a running operation") from exc
            try:
                yield
            finally:
                try:
                    if self._clock is not None:
                        state = self.read()
                        self.tick(state)
                        limits = state["contract"]["limits"]
                        exceeded = limits is not None and state["spent"]["seconds"] > limits["seconds"]
                        if exceeded:
                            state["stopped"] = state.get("stopped") or "The experiment's active time allowance is exhausted"
                        self.save(state)
                        if exceeded:
                            raise Refused(state["stopped"])
                finally:
                    self._clock = None
                    stream.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(stream, fcntl.LOCK_UN)

    def begin(self, state: dict) -> None:
        self._clock = (time.monotonic(), state["spent"]["seconds"])

    def tick(self, state: dict) -> None:
        if self._clock is not None:
            started, prior = self._clock
            state["spent"]["seconds"] = prior + time.monotonic() - started

    def read(self) -> dict:
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Refused("No readable experiment exists for this owner and name") from exc
        if (state["scope"], state["repo_key"], state["name"]) != (self.scope, self.key, self.name):
            raise Refused("Experiment ownership does not match")
        return state

    def save(self, state: dict) -> None:
        self.tick(state)
        atomic(self.state_file, state)

    def resume_cancelled(self) -> dict:
        """Retain cancelled refactor evidence and restart only its unfinished trial."""
        with self.locked():
            state = self.read()
            if state.get("stopped") != "cancelled":
                return state
            if state["contract"].get("profile") != "refactor" or state["contract"]["limits"] is not None:
                raise Refused("Only unlimited refactoring can resume a cancelled experiment")
            self.check({**state, "stopped": None, "active": None})
            self.begin(state)
            recovery = state.get("recovery", 0) + 1
            atomic(self.root / "cancellations" / f"{recovery}.json", state)
            state.update(stopped=None, active=None, recovery=recovery)
            if state["rounds"] and state["rounds"][-1]["phase"] == "stopped":
                state["rounds"].pop()
            if state.get("held_out") and state["held_out"]["phase"] == "running":
                state["held_out"] = None
            self.save(state)
            return self.measure_base(state) if state["incumbent"] is None else state

    def check(self, state: dict) -> None:
        if self.halt and self.halt.is_set():
            raise Refused("cancelled")
        cfg = state["contract"]
        if digest(cfg) != state["contract_hash"] or cfg["supervisor"] != file_hash(Path(__file__)):
            raise Refused("The experiment supervisor or contract changed; start a new experiment")
        if cfg["environment_hash"] != digest(dict(os.environ)):
            raise Refused("The experiment environment changed; start a new experiment")
        for name, recorded in cfg["files"].items():
            path = Path(name)
            if not path.is_file() or file_hash(path) != recorded:
                raise Refused("An evaluator, role command or frozen input changed; start a new experiment")
        if any(file_hash(Path(p)) != h for p, h in state.get("frozen_files", {}).items()):
            raise Refused("Frozen validation treatment changed")
        if state.get("active"):
            raise Refused("An operation was interrupted with unknown usage; retain its evidence and start a new experiment")
        if state.get("stopped"):
            raise Refused(state["stopped"])

    def clean(self, path: Path, commit: str) -> None:
        if git(path, "rev-parse", "HEAD") != commit or git(path, "status", "--porcelain", "--untracked-files=all"):
            raise Refused("The measured candidate checkout changed")

    def checkout(self, label: str, commit: str) -> Path:
        path = self.root / "checkouts" / label
        if path.exists():
            self.clean(path, commit)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            git(self.repo, "worktree", "add", "--detach", str(path), commit)
        return path

    def protected(self, cfg: dict, target: str) -> bool:
        protected = [".wiki/adapter.toml", ".wiki/improvement.json", *cfg["protected"]]
        if self.scope == "hub":
            protected += list(SUPERVISOR)
        for name in cfg["files"]:
            try:
                protected.append(Path(name).relative_to(self.repo).as_posix())
            except ValueError:
                pass
        return any(matches(target, p) or (p == "tool/test_" and target.casefold().startswith(p))
                   for p in protected)

    def cli_inputs(self, cfg: dict, stage: str, path: Path, request: dict) -> dict:
        inputs = {"soft_cap": stage in cfg["soft_caps"]}
        if stage == "critic":
            return inputs
        if stage == "propose":
            inputs["history"] = [{k: v for k, v in item.items() if k != "checkout"} for item in request["history"]]
        prefixes = [p for paths in cfg["components"].values() for p in paths]
        files = {}
        for name in git(path, "--literal-pathspecs", "ls-files", "-z", "--", *prefixes).split("\0"):
            if not name or self.protected(cfg, name) or not any(matches(name, p) for p in prefixes):
                continue
            file = path / name
            if file.is_symlink() or not file.resolve().is_relative_to(path.resolve()):
                raise Refused("CLI input traverses a symbolic link")
            files[name] = file.read_text(encoding="utf-8")
        if not files:
            raise Refused("No editable tracked harness files")
        return {**inputs, "files": files}

    @staticmethod
    def charge(state: dict, result: dict, stage: str, cap: dict, artifact: str, unlimited: bool) -> None:
        cfg, used = state["contract"], state["spent"]
        usage = result.get("usage", {})
        if not isinstance(usage, dict):
            raise Refused("Adapter usage is missing or malformed")
        if any((type(usage.get(k)) is not int or usage[k] < 0)
               and not (unlimited and k == "tokens" and usage.get(k) is None) for k in ("calls", "tokens")):
            raise Refused("Adapter usage is missing or malformed; it is never charged as zero")
        used["calls"] += usage["calls"]
        if usage.get("tokens") is None:
            used["unknown"] = True
        else:
            used["tokens"] += usage["tokens"]
        if any(usage[k] > cap[k] for k in cap):
            if stage not in cfg.get("soft_caps", []):
                raise Refused("Adapter violated its hard usage ceiling; retain evidence and replace the adapter")
            # Crossed, not kept: recorded; the total allowance still stops the next operation.
            state.setdefault("overruns", []).append({"stage": stage, "artifact": artifact, "usage": usage,
                                                     "cap": cap})

    def invoke(self, state: dict, stage: str, path: Path, request: dict, artifact: str) -> dict:
        self.check(state)
        cfg, used = state["contract"], state["spent"]
        if cfg.get("profile") == "cli":
            request = {**request, **self.cli_inputs(cfg, stage, path, request)}
        self.tick(state)
        if state.get("recovery"):
            artifact += f"-resume-{state['recovery']}"
        unlimited = cfg["limits"] is None
        remaining = {k: None if unlimited else cfg["limits"][k] - used[k] for k in ("seconds", "calls", "tokens")}
        cap = {} if unlimited else cfg["caps"][stage]
        if not unlimited and (remaining["seconds"] <= 0 or any(remaining[k] < cap[k] for k in cap)):
            state["stopped"] = "The experiment's persisted allowance is exhausted for the next operation's ceiling"
            self.save(state)
            raise Refused(state["stopped"])
        payload = {**request, "scope": self.scope, "repo_key": self.key, "root": str(path),
                   "model": cfg["model"], "profile": cfg.get("profile"),
                   "limits": {"seconds": remaining["seconds"], **cap}}
        atomic(self.root / "records" / f"{artifact}-request.json", payload)
        state["active"] = {"stage": stage, "artifact": artifact, "started": time.time()}
        self.save(state)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
               "WIKI_IMPROVEMENT_SCOPE": self.scope, "WIKI_IMPROVEMENT_REPO": self.key,
               "WIKI_IMPROVEMENT_MODEL": cfg["model"], "WIKI_IMPROVEMENT_CACHE": str(self.root / "cache" / artifact)}
        # Each adapter must use this root for memory, tool caches and trial state.
        # A worktree isolates source files, not an arbitrary process's filesystem access.
        reported = False
        try:
            code, raw, errors = execute(cfg["commands"][stage], path,
                                        json.dumps(payload, ensure_ascii=False).encode("utf-8"), remaining["seconds"], env,
                                        **({"halt": self.halt} if self.halt is not None else {}))
            atomic(self.root / "records" / f"{artifact}-process.json", {"exit_code": code, "stderr": errors})
            result = json.loads(raw.decode("utf-8"))
            atomic(self.root / "records" / f"{artifact}-result.json", result)
            self.charge(state, result, stage, cap, artifact, unlimited)
            reported = True
            if code or "error" in result:
                raise Refused(f"{stage} adapter failed; its process record was retained")
            if unlimited and result.get("scope_change"):
                state["scope_change"] = result["scope_change"]
                raise Refused("The agreed refactoring scope needs a new decision")
        except BaseException as exc:
            if unlimited and stage == "propose" and not reported:
                used["unknown"] = True
            state["stopped"] = str(exc) or type(exc).__name__
            if not isinstance(exc, Exception):
                raise
            raise Refused(str(exc)) from exc
        finally:
            self.tick(state)
            state["active"] = None
            self.save(state)
        if not unlimited and any(used[k] > cfg["limits"][k] for k in ("seconds", "calls", "tokens")):
            state["stopped"] = "An adapter exceeded the experiment's persisted allowance"
            self.save(state)
            raise Refused(state["stopped"])
        self.check(state)
        return result

    def evaluate(self, state: dict, path: Path, commit: str, split: str, label: str) -> dict:
        self.clean(path, commit)
        cfg = state["contract"]
        result = self.invoke(state, "evaluate", path,
                             {"stage": "evaluate", "commit": commit, "split": split,
                              "ids": cfg["tasks"][split], "trials": cfg["trials"]}, label)
        self.clean(path, commit)
        measured = score(result, cfg["tasks"][split], cfg["trials"], cfg["guards"])
        if result["usage"]["tokens"] < sum(row["tokens"] for row in measured["trials"]):
            state["stopped"] = "Evaluator usage omits measured policy tokens"
            self.save(state)
            raise Refused(state["stopped"])
        return measured

    def initialize(self, config_path: Path) -> dict:
        with self.locked():
            if self.state_file.exists():
                raise Refused("An experiment with this name already exists")
            cfg = contract(json.loads(config_path.read_text(encoding="utf-8")), config_path)
            if cfg.get("domain") in OPTIMIZATIONS:
                raise Refused("Use the single-use optimization command for model overlays")
            if git(self.repo, "diff", "HEAD", "--name-only"):
                raise Refused("Commit or preserve tracked source changes before freezing a baseline")
            base = git(self.repo, "rev-parse", "HEAD")
            context = {}
            for name in cfg.get("context_files", []):
                relative(name)
                source = (self.repo / name).resolve()
                if not source.is_relative_to(self.repo):
                    raise Refused("Context must belong to this repository")
                if cfg.get("profile") == "cli" and self.protected(cfg, source.relative_to(self.repo).as_posix()):
                    raise Refused("Protected inputs cannot be sent as CLI proposal context")
                context[name] = source.read_text(encoding="utf-8")
                cfg["files"][str(source)] = file_hash(source)
            if sum(len(text) for text in context.values()) > 60_000:
                raise Refused("Select at most 60,000 characters of repository context")
            state = {"schema": "wiki-improvement-state/1", "scope": self.scope, "repo_key": self.key,
                     "repo": str(self.repo), "name": self.name, "base": base, "contract": cfg,
                     "contract_hash": digest(cfg), "spent": {"seconds": 0.0, "calls": 0, "tokens": 0},
                     "rounds": [], "history": [], "active": None, "stopped": None, "incumbent": None,
                     "held_out": None, "handoff": None, "context": context}
            self.begin(state)
            self.save(state)
            return self.measure_base(state)

    def measure_base(self, state: dict) -> dict:
        path = self.checkout("base", state["base"])
        measured = self.evaluate(state, path, state["base"], "evolve", "baseline")
        if measured["missing"] or not all(measured["guards"].values()):
            state["stopped"] = "The baseline is incomplete or fails a mandatory guard"
            self.save(state)
            raise Refused(state["stopped"])
        state["incumbent"] = {"commit": state["base"], "checkout": str(path), "evaluation": measured}
        state["best"] = measured["score"]
        state["trajectory"] = [measured["score"]]
        self.save(state)
        return state

    def directives(self, state: dict, n: int) -> dict:
        cfg = state["contract"]
        budget = math.ceil(round(cfg["edits_min"] + (cfg["edits_max"] - cfg["edits_min"])
                                * (1 + math.cos(math.pi * n / cfg["rounds"])) / 2, 9))
        measured = [r for r in state["history"] if r.get("evaluation")]
        tried = {e["component"] for r in measured for e in r["edits"]}
        untried = sorted(set(cfg["components"]) - tried)
        window = cfg["stall_window"]
        trajectory = state["trajectory"]
        stalled = len(trajectory) > window and trajectory[-1] - trajectory[-1 - window] <= cfg["delta"]
        recent = [r for r in measured if n - r["round"] <= cfg["prune_window"]]
        prune = []
        for component in tried:
            gains = [r["gain"] for r in recent if any(e["component"] == component for e in r["edits"])]
            machinery = [e for r in measured if r["verdict"] == "accepted" for e in r["edits"]
                         if e["component"] == component]
            if machinery and (not gains or max(gains) <= 0):
                prune.append({"component": component, "accepted_edits": machinery})
        return {"edit_budget": budget, "stalled": stalled, "untried": untried, "prune": prune}

    def apply(self, state: dict, path: Path, proposal: dict, directives: dict, reserved: bool) -> list[dict]:
        cfg = state["contract"]
        edits, patch = proposal_edits(proposal), proposal.get("patch")
        if not 1 <= len(edits) <= directives["edit_budget"] or not isinstance(patch, str):
            raise Refused("The proposal is empty or exceeds its independent-edit budget")
        declared = set()
        for edit in edits:
            component, hypothesis = edit.get("component"), edit.get("hypothesis")
            if component not in cfg["components"] or not isinstance(hypothesis, str) or not hypothesis.strip():
                raise Refused("Each edit needs a known component and a hypothesis")
            if not isinstance(edit.get("paths"), list) or not edit["paths"]:
                raise Refused("Each edit must declare its affected paths")
            for name in edit["paths"]:
                relative(name)
                if not any(matches(name, p) for p in cfg["components"][component]):
                    raise Refused("A component tag does not own the edit's paths")
                declared.add(name)
            signature = (component, " ".join(hypothesis.lower().split()))
            if any(r["verdict"] == "rejected" and any(
                    (e["component"], " ".join(e["hypothesis"].lower().split())) == signature for e in r["edits"])
                   for r in state["history"]):
                raise Refused("This hypothesis was already rejected; formulate a different experiment")
        if reserved and not any(e["component"] in directives["untried"] for e in edits):
            raise Refused("A stalled run reserved this candidate for an untried component")
        if any(self.protected(cfg, name) for name in declared):
            raise Refused("A candidate cannot edit its supervisor, evaluator, task data or gate contract")
        if any(re.search(pattern, patch) for pattern in cfg.get("leakage_patterns", [])):
            raise Refused("A deterministic leakage screen rejected the patch")
        if cfg.get("profile") == "cli":
            changes = git(path, "apply", "--numstat", "-z", "-", data=patch)
            paths = {row.split("\t", 2)[-1] for row in changes.split("\0") if row}
            if paths != declared or not all((path / name).is_file() for name in paths):
                raise Refused("Only declared tracked harness files may change")
        git(path, "apply", "--check", "--whitespace=error", "-", data=patch)
        git(path, "apply", "--whitespace=error", "-", data=patch)
        git(path, "add", "--all")
        changed = set(filter(None, git(path, "diff", "--cached", "--name-only", "--no-renames", "-z").split("\0")))
        if not changed or changed != declared:
            raise Refused("The patch and declared edit paths disagree")
        for name in changed:
            target = path / name
            if target.is_symlink() or any(parent.is_symlink() for parent in target.parents if parent != path.parent):
                raise Refused("An edited path traverses a symbolic link")
            if target.exists():
                blob = target.read_bytes()
                blob.decode("utf-8")
                if blob.startswith(b"\xef\xbb\xbf"):
                    raise Refused("Candidate text must be UTF-8 without BOM")
        return edits

    def round(self) -> dict:
        with self.locked():
            state = self.read()
            self.check(state)
            if state.get("held_out") or state.get("handoff"):
                raise Refused("Held-out evidence ends search; further tuning needs a fresh experiment and split")
            n, cfg = len(state["rounds"]), state["contract"]
            if any(r["phase"] != "complete" for r in state["rounds"]):
                raise Refused("An incomplete round cannot be replayed with a fresh allowance")
            if n >= cfg["rounds"] or state["incumbent"] is None:
                raise Refused("No initialized round remains")
            incumbent = state["incumbent"]
            self.begin(state)
            self.clean(Path(incumbent["checkout"]), incumbent["commit"])
            directives = self.directives(state, n)
            candidates = []
            # Persist the round before any paid call; an interrupted round is never redrawn.
            state["rounds"].append({"n": n, "base": incumbent["commit"], "phase": "running",
                                    "directives": directives, "candidates": candidates})
            self.save(state)
            try:
                for v in range(cfg["candidates"]):
                    label = f"r{n}-c{v}"
                    checkout = f"{label}-resume-{state['recovery']}" if state.get("recovery") else label
                    path = self.checkout(checkout, incumbent["commit"])
                    item = {"round": n, "candidate": v, "edits": [], "verdict": "rejected", "reason": "",
                            "commit": None, "checkout": str(path), "evaluation": None}
                    reserved = bool(directives["stalled"] and directives["untried"] and v == cfg["candidates"] - 1)
                    proposal = self.invoke(state, "propose", path,
                                           {"stage": "propose", "components": cfg["components"],
                                            "incumbent": incumbent["evaluation"], "history": state["history"],
                                            "context": state["context"],
                                            "directives": {**directives, "exploration_required": reserved}}, f"{label}-propose")
                    self.clean(path, incumbent["commit"])
                    try:
                        item["edits"] = [e for e in proposal_edits(proposal) if e["component"] in cfg["components"]
                                         and isinstance(e.get("hypothesis"), str) and e["hypothesis"].strip()]
                        item["edits"] = self.apply(state, path, proposal, directives, reserved)
                        staged = git(path, "diff", "--cached", "--binary")
                        critic = self.invoke(state, "critic", path,
                                             {"stage": "critic", "edits": item["edits"], "patch": proposal["patch"],
                                              "evolve_ids": cfg["tasks"]["evolve"]}, f"{label}-critic")
                        # The critic may read the staged patch but cannot change it.
                        if git(path, "rev-parse", "HEAD") != incumbent["commit"] \
                                or git(path, "diff", "--cached", "--binary") != staged \
                                or git(path, "diff", "HEAD", "--binary") != staged:
                            raise Refused("The critic changed the candidate checkout")
                        if critic.get("verdict") != "accept":
                            item["reason"] = "critic rejected: " + str(critic.get("reasons", []))
                        else:
                            git(path, "commit", "-m", f"Improvement experiment {self.name}: round {n}, candidate {v}")
                            item["commit"] = git(path, "rev-parse", "HEAD")
                            ev = item["evaluation"] = self.evaluate(state, path, item["commit"], "evolve", f"{label}-eval")
                            accepted_components = {e["component"] for r in state["history"] if r["verdict"] == "accepted"
                                                   for e in r["edits"]}
                            novelty = len(({e["component"] for e in item["edits"]} & STRUCTURAL) - accepted_components)
                            ok, item["reason"] = admissible(ev, incumbent["evaluation"], state["best"], cfg, novelty)
                            item["verdict"] = "admissible" if ok else "rejected"
                            item["gain"] = ev["score"] - incumbent["evaluation"]["score"]
                            item["cost_change"] = ev["cost"] - incumbent["evaluation"]["cost"]
                    except (ValueError, OSError) as exc:
                        item["reason"] = str(exc)
                        if state.get("stopped"):
                            raise
                    candidates.append(item)
                    self.save(state)
                self.check(state)
                eligible = [c for c in candidates if c["verdict"] == "admissible"]
                winner = max(eligible, key=lambda c: c["evaluation"]["score"]) if eligible else None
                for item in candidates:
                    if item is winner:
                        item["verdict"] = "accepted"
                    elif item["verdict"] == "admissible":
                        item["verdict"] = "lost"
                state["history"].extend(candidates)
                if winner:
                    self.clean(Path(winner["checkout"]), winner["commit"])
                    state["incumbent"] = {k: winner[k] for k in ("commit", "checkout", "evaluation")}
                    state["best"] = max(state["best"], winner["evaluation"]["score"])
                state["trajectory"].append(state["incumbent"]["evaluation"]["score"])
                state["rounds"][-1].update(phase="complete", winner=winner["commit"] if winner else None)
                self.save(state)
                return state
            except Exception as exc:
                state["stopped"] = state.get("stopped") or str(exc)
                state["rounds"][-1]["phase"] = "stopped"
                self.save(state)
                raise

    def handoff(self) -> dict:
        """Fresh held-out validation followed by a local review branch, never deployment."""
        with self.locked():
            state = self.read()
            self.check(state)
            if state["handoff"]:
                if state["contract"].get("domain") in OPTIMIZATIONS:
                    return state["handoff"]
                if git(self.repo, "rev-parse", f"refs/heads/{state['handoff']['branch']}") != state["handoff"]["commit"]:
                    raise Refused("The adoption branch changed after handoff")
                return state["handoff"]
            incumbent = state["incumbent"]
            if not incumbent or incumbent["commit"] == state["base"] or any(r["phase"] != "complete" for r in state["rounds"]):
                raise Refused("No completed improvement is available for handoff")
            self.begin(state)
            self.clean(Path(incumbent["checkout"]), incumbent["commit"])
            if not state["held_out"]:
                # Claim the reveal first. Failure or restart cannot turn these tasks into unseen data again.
                state["held_out"] = {"phase": "running", "commit": incumbent["commit"]}
                self.save(state)
                try:
                    base = self.evaluate(state, self.root / "checkouts/base",
                                         state["base"], "held_out", "heldout-base")
                    champion = self.evaluate(state, Path(incumbent["checkout"]), incumbent["commit"],
                                             "held_out", "heldout-champion")
                    passed = not base["missing"] and not champion["missing"] \
                        and all(base["guards"].values()) and all(champion["guards"].values()) \
                        and champion["score"] >= base["score"] - state["contract"]["delta"]
                    state["held_out"] = {"phase": "passed" if passed else "failed", "base": base,
                                         "champion": champion, "commit": incumbent["commit"]}
                    self.save(state)
                except Exception as exc:
                    state["stopped"] = state.get("stopped") or str(exc)
                    self.save(state)
                    raise
            if state["held_out"]["phase"] != "passed":
                raise Refused("Held-out validation did not pass; use new tasks for further tuning")
            branch = f"improve-{self.name[:40]}-{digest([self.key, self.name])[:12]}"
            refs = git(self.repo, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}")
            if refs and refs != incumbent["commit"]:
                raise Refused("The adoption branch already points to another commit")
            if not refs:
                git(self.repo, "branch", branch, incumbent["commit"])
            report = {"scope": self.scope, "repo_key": self.key, "repo": str(self.repo), "experiment": self.name,
                      "branch": branch, "base": state["base"], "commit": incumbent["commit"],
                      "evidence": str(self.state_file), "contract_hash": state["contract_hash"],
                      "review_required": True, "gate_required": True, "deployed": False}
            atomic(self.root / "handoff.json", report)
            state["handoff"] = report
            self.save(state)
            return report


def reconstruction(root, domain="opt-01"):
    names = RECONSTRUCTION
    if domain in (VALIDATION, *CONFIRMATIONS):
        names += ("tool/eval/model_overlay_validation.py",)
    if domain in CONFIRMATIONS:
        names += ("tool/eval/model_overlay_opt02.py",)
    if domain in BOUNDED_FEEDBACK:
        names += ("tool/eval/model_overlay_opt03.py",)
    if domain == OPT04:
        names += ("tool/eval/model_overlay_opt04.py",)
    return {name: file_hash(root / name) for name in names}


def validation_contract(source, spec, model):
    """Only the separately pinned validation plan admits an evaluate-only command."""
    commands, files = _freeze_commands(spec, source, ("evaluate",))
    _, script, option, path = commands["evaluate"]
    if (spec["mode"] != "validation-only" or set(spec["tasks"]) != {"held_out"}
            or Path(script) != HUB / "tool/eval/model_overlay_ab.py" or option != "--tasks"
            or files[str(source)] != VALIDATION_CONFIG):
        raise Refused("Expected a frozen validation-only contract")
    _paired_inputs(spec, Path(path), json.loads(Path(path).read_bytes()), VALIDATION)
    prompt = HUB / f"tool/prompts/models/{model['profile_id']}.md"
    if file_hash(prompt) != model["sha256"] or prompt.read_bytes() != model["text"].encode("utf-8"):
        raise Refused("Validation treatment differs from the shipping bytes")
    files[str(prompt)] = model["sha256"]
    return {**spec, **model, "commands": commands, "files": files}


def overlay_contract(source, spec, model):
    """Use the ordinary CLI contract for each independent policy and its two role hosts."""
    filename = f"tool/prompts/models/{model['profile_id']}.md"
    if file_hash(HUB / filename) != model["seed_sha256"]:
        raise Refused("Overlay seed changed")
    role = ["python", "../../../tool/improvement_host.py", "--profile", "cli",
            "--model", model["model"], "--effort", model["effort"] or "default"]
    role_cap = {"calls": 1, "tokens": model["role"]["tokens"]}
    limits = {k: model["evolve"][k] + model["held_out"][k] for k in spec["limits"]}
    calls = max(2 * len(spec["tasks"]["evolve"]), 6 * len(spec["tasks"]["held_out"]))
    cfg = contract({**spec, **model, "limits": limits, "components": {"overlay": [filename]},
                    "commands": {**spec["commands"], "propose": role, "critic": role},
                    "caps": {"propose": role_cap, "critic": role_cap,
                             "evaluate": {"calls": calls, "tokens": model["policy"]["tokens"] * calls}}}, source)
    cfg["files"][str(HUB / filename)] = model["seed_sha256"]
    return cfg


def overlay_allocation(cfg, split, stage):
    if stage != "evaluate":
        return dict(calls=1, seconds=cfg["role"]["seconds"] + 30, tokens=cfg["role"]["tokens"])
    calls = len(cfg["tasks"][split]) * (2 if split == "evolve" else 6)
    return dict(calls=calls, seconds=calls * (cfg["policy"]["seconds"] + 60) + 60,
                tokens=calls * cfg["policy"]["tokens"])


def opt04_protocol(spec, models):
    """Include the complete decision and operation bounds in the approval digest."""
    preview = ("python tool/improve.py --repo . --scope hub --name opt-04 optimize "
               "--config eval/model-overlays/opt-04/campaign.json")
    commands = ["python tool/eval_inputs.py",
                *(f"python tool/eval/model_overlay_{recipe}.py"
                  for recipe in ("inputs", "validation", "opt02", "opt03", "opt04")),
                "python tool/eval/model_overlay_ab.py reference --tasks eval/model-overlays/opt-04/manifest.json",
                preview, preview + " --approve <approval>"]
    cfg = {**models[0], "tasks": spec["tasks"]}
    operations = {split: overlay_allocation(cfg, split, "evaluate") for split in spec["tasks"]}
    operations["each_role"] = overlay_allocation(cfg, "evolve", "propose")
    operations["policy"] = dict(calls=1, **cfg["policy"])
    operations["each_stage_headroom"] = dict(calls=0, seconds=180, tokens=64000)
    totals = {m["model"]: {k: sum(m[s][k] for s in spec["tasks"]) for k in spec["limits"]} for m in models}
    selection = {k: spec[k] for k in ("delta", "beta0", "beta1", "w_score", "w_cost", "w_novelty", "guards")}
    selection.update(reward="mean (1 + quality_B - quality_A) / 2", cost="mean actual B tokens",
                     neutral="0.5 at mean A cost", order="admissible score descending, lower cost, earlier candidate")
    return dict(commands=commands, operations=operations, totals=totals, selection=selection,
                schedule="Serial Sol high then Terra medium per stage. Seed then two single proposals with at most "
                         "one critique each. Measure every acceptance with fresh controls. Consume malformed and "
                         "rejected rounds. One development replicate. Freeze both texts, commits and byte hashes "
                         "before one reveal. Three confirmation replicates, AB on even task index plus replicate.",
                charging="Full operation must fit. Each role has 30 extra controller seconds. Evaluations include "
                         "60 grading seconds per turn plus 60 per evaluation including a 30 second controller margin. "
                         "Charge setup, orchestration, elapsed time and reported usage including soft overruns.",
                comparator="A empty, B frozen registered text. Fresh isolated tool-free CLI sessions.",
                confirmation="24 ordered pairs per model, both arms with passes. Failure-inclusive tokens per pass. "
                             "Quality requires lower 95% > 0, upper ratio <= 1.10 and P(delta > .03) >= .90. "
                             "Efficiency requires lower 95% >= -.02, upper ratio < 1 and "
                             "P(delta >= -.02 and ratio <= .85) >= .90. Veto pass^3 loss, B scope violations "
                             "or paired remote stress loss. Quality ruled out at upper delta <= .03 or lower ratio "
                             "> 1.10. Efficiency ruled out at upper delta < -.02 or lower ratio > .85. "
                             "Both ruled out means no demonstrated improvement, otherwise unresolved means "
                             "inconclusive. Missing evidence is incomplete. No other significance gate.",
                stop="Stop both for changed pins, unknown usage, authentication, quota, load, cancellation, "
                     "interruption, infrastructure, insufficient allocation or no selection. Charge actual costs "
                     "including failures. No retry, transfer, resumption, substitution or post-reveal search.",
                production="All ten stay enabled. Propose both exact frozen texts together only on two complete "
                           "independent improvements. No automatic source changes.")


def overlay_selection(result, cfg, incumbent):
    """The neutral comparator is derived from this evaluation's ordinary turns, never a candidate."""
    measured = score(result, cfg["tasks"]["evolve"], 1, cfg["guards"])
    trials = measured["trials"]
    if (measured["missing"] or result["usage"]["tokens"] != sum(r["tokens"] + r["control_tokens"] for r in trials)
            or result["pass^3"] is not None):
        raise Refused("Incomplete paired development measurement")
    measured["pass^3"] = None
    measured["arms"] = result["arms"]
    reference = {"score": .5, "cost": sum(r["control_tokens"] for r in trials) / len(trials), "derived": True}
    previous = incumbent["evaluation"] if incumbent else reference
    best = max(.5, previous["score"])
    ok, reason = admissible(measured, previous, best, cfg, 0)
    if ok and incumbent and (measured["score"], -measured["cost"]) <= (previous["score"], -previous["cost"]):
        ok, reason = False, "incumbent wins on quality, cost or earlier round"
    return {"evaluation": measured, "neutral": reference, "reason": reason, "eligible": ok}


def overlay_edit(proposal, current, *, plain=False):
    text = proposal.get("text")
    hypothesis = proposal.get("hypothesis")
    if not isinstance(hypothesis, str) or not hypothesis.strip() or not isinstance(text, str):
        return False
    if not 0 < len(text.strip()) <= 1200 or text.strip() == current.strip():
        return False
    if plain and (not re.search("[a-zA-Z]", text) or any(c.isalpha() and not c.isascii() for c in text)
                  or re.search(r"[<>`]|(?:^|\n)\s*#|\*\*|\]\(", text)):
        return False
    return not re.search(r"[\x00\ufeff]|<!--|```|\{[a-z_]\w*\}|\bpr[ #]?\d+\b|tool/|test_\w+|[0-9a-f]{40}", text, re.I)


def critique(answer, concerns):
    reasons = answer.get("reasons")
    if answer.get("verdict") == "accept" and reasons == []:
        return "accepted"
    if (answer.get("verdict") == "reject" and isinstance(reasons, list) and reasons
            and all(r in concerns for r in reasons) and len(set(reasons)) == len(reasons)):
        return "rejected"
    return "malformed-critique"


def development_feedback(item, schema):
    """Only measured development costs, scores and bounded categories cross into the next proposal."""
    if item["decision"] not in schema["decisions"]:
        raise Refused("Unknown development decision")
    result = {"label": item["label"], "decision": item["decision"]}
    if item["decision"] == "rejected":
        if any(reason not in schema["concerns"] for reason in item["concerns"]):
            raise Refused("Unknown critic category")
        result["concerns"] = item["concerns"]
    if item["decision"] == "measured":
        measured = item["evaluation"]
        result.update(score=measured["score"], guards=measured["guards"], selected=item["selected"])
        result["pairs"] = []
        for row in measured["trials"]:
            if any(row[k] not in schema["submissions"] for k in ("control_result", "treatment_result")):
                raise Refused("Unknown development submission category")
            result["pairs"].append({k: row[k] for k in ("reward", "control_tokens", "tokens",
                                                       "control_result", "treatment_result")})
    return result


def overlay_commit(folder, filename, text):
    """Create only a local one-file source commit under the ignored evidence directory."""
    root = folder / "source"
    path = root / filename
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    git(root, "init", "-q", "-b", "candidate")
    git(root, "add", "-f", "--", filename)
    git(root, "-c", "user.name=Local evaluation", "-c", "user.email=local@example.org",
        "-c", "core.hooksPath=" + str(root / ".git/no-hooks"), "commit", "--no-gpg-sign", "-qm", "Overlay candidate")
    return git(root, "rev-parse", "HEAD")


def overlay_reservation(request):
    """An adapter may consume only the operation currently reserved by the hub controller."""
    if request.get("domain") not in CAMPAIGN_PINS:
        raise Refused("Unknown overlay campaign")
    campaign = OverlayCampaign(HUB, "hub", request["domain"], hub=HUB, store=STORE)
    state = campaign.read()
    active = state.get("active") or {}
    folder = Path(os.environ["WIKI_IMPROVEMENT_CACHE"]).resolve()
    if (state["stopped"] or active.get("path") != str(folder) or active.get("request_hash") != digest(request)
            or not folder.is_relative_to(campaign.outputs) or request.get("domain") != campaign.name
            or (request.get("split") == "held_out") != bool(state["held_out"])):
        raise Refused(f"No matching active {campaign.name} reservation")
    (folder / "started").touch(exist_ok=False)
    return {**state["contract"]["files"], **state.get("frozen_files", {})}


def interrupted_usage(folder, stage):
    """A killed evaluator may have flushed complete cells and one outstanding reservation."""
    if stage != "evaluate":
        return {"calls": int((folder / "started").exists()), "tokens": 0}
    usage = {"calls": 0, "tokens": 0}
    with contextlib.suppress(OSError, ValueError):
        with (folder / "ledger.jsonl").open("rb") as stream:
            for line in stream:
                cell = json.loads(line)
                usage["calls"] += int("reserve" in cell)
                usage["tokens"] += cell.get("tokens") or 0
    return usage


class OverlayCampaign(Experiment):
    """One hub lock and one terminal checkpoint cover all models and the single final reveal."""

    @property
    def outputs(self):
        return self.repo / "eval/model-overlays/results" / self.name / "campaign"

    def prepare(self, source):
        validation = self.name == VALIDATION
        config_pin = CAMPAIGN_PINS.get(self.name)
        if (not config_pin or self.scope != "hub" or self.repo != HUB
                or source != OVERLAY_PLAN.with_name(self.name) / "campaign.json" or file_hash(source) != config_pin):
            raise Refused(f"Expected the frozen {self.name} hub campaign")
        if self.outputs.resolve() != self.outputs or git(self.repo, "ls-files", "--", "eval/model-overlays/results"):
            raise Refused("Campaign evidence must remain local and untracked")
        git(self.repo, "check-ignore", self.outputs.relative_to(self.repo).as_posix() + "/ledger.jsonl")
        spec = json.loads(source.read_bytes())
        models = spec.pop("models")
        freeze = validation_contract if validation else overlay_contract
        contracts = [freeze(source, spec, m) for m in models]
        files, pins, receipt = self.reference_files(spec, contracts)
        base = git(self.repo, "rev-parse", "HEAD")
        cfg = {**spec, "models": contracts, "files": files,
               "supervisor": file_hash(Path(__file__)), "environment_hash": digest(dict(os.environ))}
        plan = {"commit": base, "campaign": config_pin, "manifest": spec["manifest_sha256"], "reconstruction": pins,
                "receipt": receipt, "limits": spec["limits"], "tasks": spec["tasks"], "models": models}
        if validation:
            plan.update(mode=spec["mode"], caps=spec["caps"], evaluate_seconds=spec["evaluate_seconds"],
                        dependencies=digest(files))
        else:
            cfg["rounds"] = len(models) * spec["rounds"]
            if self.name in CONFIRMATIONS:
                plan.update(rounds=spec["rounds"], hypotheses=spec["hypotheses"], dependencies=digest(files))
            if self.name in BOUNDED_FEEDBACK:
                plan.update({k: spec[k] for k in ("feedback", "diagnostics", "exclusion_sha256")})
            if self.name == OPT04:
                plan.update(opt04_protocol(spec, models))
        return cfg, {**plan, "approval": digest(plan)}

    def reference_files(self, spec, contracts):
        receipt = self.outputs.parent / "reference/verified.json"
        verified = json.loads(receipt.read_bytes())
        if verified.get("manifest") != spec["manifest_sha256"] or verified.get("experiment") != self.name:
            raise Refused(f"Missing {self.name} reference checks")
        if self.name in CONFIRMATIONS and verified.get("campaign") != CAMPAIGN_PINS[self.name]:
            raise Refused("Reference campaign changed")
        pins = reconstruction(self.repo, self.name)
        if verified.get("reconstruction") != pins:
            raise Refused("Reference input reconstruction changed")
        files = {p: h for c in contracts for p, h in c["files"].items()}
        files.update({str(self.repo / name): pin for name, pin in pins.items()})
        files.update(verified["binaries"])
        files[str(receipt)] = file_hash(receipt)
        for path, pinned in files.items():
            if Path(path).name in verified["files"] and verified["files"][Path(path).name] != pinned:
                raise Refused("Reference evaluator changed")
        return files, pins, files[str(receipt)]

    def verify(self, state):
        self.check(state)
        if (git(self.repo, "rev-parse", "HEAD") != state["base"]
                or git(self.repo, "status", "--porcelain", "--", "tool", "eval/model-overlays", "eval/agent-text")):
            raise Refused("Committed campaign inputs changed")

    def optimize(self, source, approval):
        if self.name not in OPTIMIZATIONS:
            raise Refused("Unregistered optimization contract")
        return self._once(source, approval, self.successor if self.name in CONFIRMATIONS else self.campaign)

    def validate(self, source, approval):
        if self.name != VALIDATION:
            raise Refused("Validation requires the independent validation-01 identity")
        return self._once(source, approval, self.measure_frozen)

    def _once(self, source, approval, operation):
        started = time.monotonic()
        cfg, plan = self.prepare(source)
        state = {"schema": "wiki-improvement-state/1", "scope": self.scope, "repo_key": self.key,
                 "repo": str(self.repo), "name": self.name, "base": plan["commit"], "contract": cfg,
                 "contract_hash": digest(cfg), "spent": {"seconds": 0.0, "calls": 0, "tokens": 0},
                 "rounds": [], "history": [], "active": None, "stopped": None, "incumbent": None,
                 "held_out": None, "handoff": None, "evidence": str(self.outputs), "cohort": {}}
        self.verify(state)
        if not approval:
            return plan
        if approval != plan["approval"]:
            raise Refused("Explicit approval must match the frozen plan")
        with self.locked():
            if self.state_file.exists() or self.outputs.exists():
                raise Refused(f"The {self.name} cohort cannot be replayed")
            if self.name in (VALIDATION, *CONFIRMATIONS):
                state["spent"]["seconds"] = time.monotonic() - started
            self.begin(state)
            self.save(state)
            try:
                self.outputs.mkdir(parents=True)
                atomic(self.outputs / "plan.json", plan)
                operation(state)
            except BaseException as exc:
                state["stopped"] = str(exc) if isinstance(exc, Refused) else type(exc).__name__
                self.save(state)
                raise Refused(f"{state['stopped']} at {state.get('operation')}, spent {state['spent']}") from exc
        return summary(self.read())

    def measure_frozen(self, state):
        models = state["contract"]["models"]
        if state["held_out"] or state["cohort"]:
            raise Refused("The revealed cohort cannot be replayed")
        pins = {}
        for cfg in models:
            path = self.outputs / cfg["profile_id"] / "frozen.json"
            atomic(path, {k: cfg[k] for k in ("model", "profile_id", "text", "sha256", "commit")})
            pins[str(path)] = file_hash(path)
            state["cohort"][cfg["model"]] = {"reserved": cfg["held_out"], "frozen": str(path)}
        self.confirm(state, pins, 0.0)

    def successor(self, state):
        models = state["contract"]["models"]
        if state["held_out"] or state["cohort"]:
            raise Refused("The optimization cohort cannot be replayed")
        for cfg in models:
            state["cohort"][cfg["model"]] = {"history": [], "selected": None,
                                             "reserved": {s: cfg[s] for s in cfg["tasks"]}}
        self.save(state)
        start = 0.0
        for cfg in models:
            self.develop(state, cfg, start)
            start = state["spent"]["seconds"]
        pins = {}
        for cfg in models:
            entry = state["cohort"][cfg["model"]]
            if entry["selected"]:
                path = self.freeze_selection(cfg, entry["selected"])
                pins[str(path)] = file_hash(path)
                entry["frozen"] = str(path)
        if len(pins) != len(models):
            raise Refused("No admissible candidate for every model. Confirmation remains sealed")
        self.confirm(state, pins, start)

    def freeze_selection(self, cfg, selected):
        folder = self.outputs / cfg["profile_id"]
        label = selected["label"]
        root = self.repo if label == "seed" else folder / label / "source"
        filename = cfg["components"]["overlay"][0]
        blob = f"{selected['commit']}:{filename}"
        try:
            data = local_git(root, "cat-file", "blob", blob)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused(f"Missing selected {label} source {blob}") from exc
        text = data.decode("utf-8")
        if hashlib.sha256(data).hexdigest() != selected["sha256"] or digest(text) != selected["digest"]:
            raise Refused(f"Selected {label} bytes differ from {blob}")
        path = folder / "frozen.json"
        atomic(path, dict(model=cfg["model"], profile_id=cfg["profile_id"], text=text, label=label,
                          commit=selected["commit"], sha256=selected["sha256"], digest=selected["digest"]))
        return path

    def confirm(self, state, pins, start):
        models = state["contract"]["models"]
        state["frozen_files"] = pins
        self.save(state)
        self.verify(state)
        state["held_out"] = {"phase": "running", "frozen": digest(pins), "measurements": {}}
        self.save(state)
        classifications = {"quality-improvement", "efficiency-improvement", "regression",
                           "no-demonstrated-improvement", "inconclusive"}
        if self.name in BOUNDED_FEEDBACK:
            # All pairs can be observed yet an arm has no verified pass. Finish the other model.
            classifications.add("incomplete")
        for cfg in models:
            entry = self.stage(state, cfg, "held_out", start)
            text = self.frozen(cfg, entry["selected"]) if self.name in CONFIRMATIONS else cfg["text"]
            report = self.paired(state, cfg, "held_out", "final", text)["final"]
            count = len(cfg["tasks"]["held_out"])
            if (report.get("n") != count or report.get("paired_replicates") != 3 * count
                    or report.get("classification") not in classifications):
                raise Refused("Incomplete validation measurement")
            state["held_out"]["measurements"][cfg["model"]] = report["classification"]
            self.finish_stage(state, cfg, "held_out")
            start = state["spent"]["seconds"]
        updates = None
        if self.name in CONFIRMATIONS and all(
                state["held_out"]["measurements"][cfg["model"]] in ("quality-improvement", "efficiency-improvement")
                for cfg in models):
            updates = {cfg["components"]["overlay"][0]: self.source_update(state, cfg) for cfg in models}
        self.verify(state)
        self.finish_stage(state, models[-1], "held_out")
        state["held_out"]["phase"] = "complete"
        if updates:
            state["handoff"] = {"proposed_updates": updates}
        self.save(state)

    def source_update(self, state, cfg):
        entry = state["cohort"][cfg["model"]]
        selected = entry["selected"]
        self.frozen(cfg, selected)
        return {k: selected[k] for k in ("label", "commit", "sha256")} | {"frozen": entry["frozen"]}

    def stage(self, state, cfg, split, start=None):
        self.tick(state)
        model = cfg["model"]
        entry = state["cohort"].setdefault(model, {"history": [], "selected": None})
        entry[split] = {"calls": 0, "tokens": 0, "seconds": 0,
                        "started": state["spent"]["seconds"] if start is None else start}
        state["operation"] = {"model": model, "split": split}
        self.save(state)
        return entry

    def remaining(self, state, cfg, split):
        self.tick(state)
        spent = state["cohort"][cfg["model"]][split]
        spent["seconds"] = state["spent"]["seconds"] - spent["started"]
        left = {k: min(cfg[split][k] - spent[k], state["contract"]["limits"][k] - state["spent"][k])
                for k in ("seconds", "tokens", "calls")}
        if self.name == OPT04 and split == "evolve":
            # Retire skipped allocations without reporting them as spending.
            decisions = [item["decision"] for item in state["cohort"][cfg["model"]]["history"]]
            skipped = {"evaluate": len(decisions) - decisions.count("measured"),
                       "critic": decisions.count("malformed-proposal")}
            for stage, count in skipped.items():
                for key, amount in overlay_allocation(cfg, split, stage).items():
                    left[key] -= count * amount
        return left

    def reserve(self, state, cfg, split, stage):
        if self.name == VALIDATION and (split != "held_out" or stage != "evaluate" or not state["held_out"]):
            raise Refused("Validation permits only revealed final evaluations")
        if self.name in CONFIRMATIONS and (bool(state["held_out"]) != (split == "held_out")
                                       or split == "held_out" and stage != "evaluate"):
            raise Refused("Only paired confirmation is allowed after reveal")
        remaining = self.remaining(state, cfg, split)
        cap = overlay_allocation(cfg, split, stage)
        seconds = cap.pop("seconds")
        if remaining["seconds"] < seconds or any(remaining[k] < cap[k] for k in cap):
            raise Refused("Insufficient reserved allowance for the next operation")
        return cap, seconds, remaining["tokens"]

    def invoke_overlay(self, state, cfg, label, stage, request):
        split = state["operation"]["split"]
        state["operation"].update(candidate=label, stage=stage)
        self.verify(state)
        cap, seconds, available = self.reserve(state, cfg, split, stage)
        limits = {**cap, "seconds": seconds - 30}
        if stage == "evaluate":
            request = {**request, "stage_tokens_left": available}
        folder = self.outputs / cfg["profile_id"] / label / stage
        folder.mkdir(parents=True)
        payload = {**request, "stage": stage, "domain": self.name, "profile": "cli", "soft_cap": True,
                   "model": cfg["model"], "effort": cfg["effort"], "profile_id": cfg["profile_id"], "limits": limits}
        atomic(folder / "request.json", payload)
        state["active"] = {**state["operation"], "path": str(folder), "cap": cap, "seconds": seconds,
                           "request_hash": digest(payload)}
        self.save(state)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
               "WIKI_IMPROVEMENT_CACHE": str(folder), "WIKI_IMPROVEMENT_MODEL": cfg["model"],
               "WIKI_IMPROVEMENT_SCOPE": self.scope, "WIKI_IMPROVEMENT_REPO": self.key}
        try:
            code, raw, _ = execute(cfg["commands"][stage], folder,
                                   json.dumps(payload, ensure_ascii=False).encode(), seconds, env)
            result = json.loads(raw)
            usage = result["usage"]
            unknown = result.get("unknown") or usage["tokens"] is None
            usage = usage_ceiling({"calls": usage["calls"], "tokens": 0 if usage["tokens"] is None else usage["tokens"]})
            atomic(folder / "result.json", result)
        except BaseException as exc:
            code, unknown = 1, True
            usage = interrupted_usage(folder, stage)
            result = {"error": type(exc).__name__}
        if unknown:
            state["spent"]["unknown"] = True
        self.charge(state, {"usage": usage}, stage, cap, str(folder), False)
        spent = state["cohort"][cfg["model"]][split]
        for k in ("calls", "tokens"):
            spent[k] += usage[k]
        state["active"] = None
        state["history"].append({**state["operation"], "usage": usage, "path": str(folder)})
        left = self.remaining(state, cfg, split)
        self.save(state)
        if code or "error" in result or unknown or usage["calls"] != cap["calls"]:
            raise Refused(result.get("error", "Unknown usage or incomplete operation"))
        if min(left.values()) < 0:
            raise Refused("Stage allowance exceeded")
        self.verify(state)
        return result

    def proposal(self, state, cfg, entry, label, current):
        history = entry["history"]
        request = {"current": current}
        if self.name in BOUNDED_FEEDBACK:
            request["history"] = [development_feedback(item, cfg["feedback"]) for item in history]
            request["focus"] = cfg["hypotheses"][cfg["model"]][len(history) - 1]
        else:
            keys = ("label", "reason", "hypothesis", "evaluation")
            request["history"] = [{k: item[k] for k in keys if k in item} for item in history]
            if self.name == SUCCESSOR:
                request["focus"] = cfg["hypotheses"][len(history) - 1]
        result = self.invoke_overlay(state, cfg, label, "propose", request)
        if not overlay_edit(result, current, plain=self.name in BOUNDED_FEEDBACK):
            if self.name in BOUNDED_FEEDBACK:
                return None, {"decision": "malformed-proposal"}
            return None, {"reason": "malformed, unchanged or specialized proposal"}
        text = result["text"].strip().replace("\r\n", "\n") + "\n"
        change = {"hypothesis": result["hypothesis"], "text": text}
        review_request = {"current": current, **change}
        if self.name in BOUNDED_FEEDBACK:
            review_request["concerns"] = cfg["feedback"]["concerns"]
        review = self.invoke_overlay(state, cfg, label, "critic", review_request)
        reasons = review.get("reasons")
        record = {"hypothesis": change["hypothesis"], "digest": digest(text)}
        if self.name in BOUNDED_FEEDBACK:
            decision = critique(review, cfg["feedback"]["concerns"])
            if decision != "accepted":
                return None, dict(record, decision=decision, concerns=reasons if decision == "rejected" else [])
        elif (review.get("verdict") != "accept" or not isinstance(reasons, list)
                or any(not isinstance(reason, str) for reason in reasons)):
            return None, {**record, "reason": "critic rejected or malformed"}
        folder = self.outputs / cfg["profile_id"] / label
        commit = overlay_commit(folder, cfg["components"]["overlay"][0], text)
        return text, {**record, "commit": commit}

    def paired(self, state, cfg, split, label, text):
        return self.invoke_overlay(state, cfg, label, "evaluate",
                                   {"split": split, "ids": cfg["tasks"][split],
                                    "trials": 1 if split == "evolve" else 3, "text": text, "digest": digest(text)})

    def develop(self, state, cfg, start=None):
        if state["held_out"] is not None:
            raise Refused("Final reveal ends development")
        entry = self.stage(state, cfg, "evolve", start)
        seed = (self.repo / cfg["components"]["overlay"][0]).read_bytes().decode("utf-8")
        current = seed
        for n in range(cfg["rounds"] + 1):
            label = f"round-{n}" if n else "seed"
            if n:
                text, record = self.proposal(state, cfg, entry, label, current)
            else:
                text, record = seed, {"commit": state["base"], "digest": digest(seed)}
            record.update(label=label, selected=False)
            if text is not None:
                if self.name in CONFIRMATIONS:
                    record["sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
                result = self.paired(state, cfg, "evolve", label, text)
                record.update(overlay_selection(result, cfg, entry["selected"]))
                if self.name in BOUNDED_FEEDBACK:
                    record["decision"] = "measured"
                if record["eligible"]:
                    current = text
                    entry["selected"] = record
                    record["selected"] = True
            entry["history"].append(record)
            if n:
                state["rounds"].append({"model": cfg["model"], "round": n, "phase": "complete"})
            self.save(state)
        if entry["selected"] and self.name not in CONFIRMATIONS:
            selected = entry["selected"]
            freeze = {"text": current, "digest": selected["digest"], "commit": selected["commit"]}
            atomic(self.outputs / cfg["profile_id"] / "frozen.json", freeze)
        elif not entry["selected"]:
            entry["verdict"] = "no-candidate"
        self.finish_stage(state, cfg, "evolve")

    def finish_stage(self, state, cfg, split):
        if min(self.remaining(state, cfg, split).values()) < 0:
            raise Refused("Stage allowance exceeded")
        self.save(state)

    def frozen(self, cfg, selected):
        folder = self.outputs / cfg["profile_id"]
        frozen = json.loads((folder / "frozen.json").read_bytes())
        if frozen["commit"] != selected["commit"] or frozen["digest"] != selected["digest"] \
                or digest(frozen["text"]) != selected["digest"]:
            raise Refused("Selected overlay changed after development")
        if selected["label"] != "seed":
            self.clean(folder / selected["label"] / "source", selected["commit"])
        if self.name in CONFIRMATIONS and (frozen["sha256"] != selected["sha256"]
                                      or hashlib.sha256(frozen["text"].encode()).hexdigest() != selected["sha256"]):
            raise Refused("Frozen selection byte digest changed")
        return frozen["text"]

    def campaign(self, state):
        models = state["contract"]["models"]
        for cfg in models:
            self.develop(state, cfg)
        selected = {c["model"]: state["cohort"][c["model"]]["selected"] for c in models}
        texts = {c["model"]: self.frozen(c, selected[c["model"]]) for c in models if selected[c["model"]]}
        self.verify(state)
        state["held_out"] = {"phase": "running", "frozen": digest(texts)}
        self.save(state)
        for cfg in models:
            model = cfg["model"]
            if model in texts:
                entry = self.stage(state, cfg, "held_out")
                report = self.paired(state, cfg, "held_out", "final", texts[model])["final"]
                if report["n"] != 4 or report["paired_replicates"] != 12:
                    raise Refused("Incomplete final cohort")
                entry["verdict"] = report["verdict"]
                self.finish_stage(state, cfg, "held_out")
        self.verify(state)
        outcomes = {m: item["verdict"] for m, item in state["cohort"].items()}
        passing = [m for m, v in outcomes.items() if v in ("adopt-quality", "adopt-efficiency")]
        state["held_out"]["phase"] = "complete"
        state["handoff"] = {"verdicts": outcomes, "qualifying": passing, "unmeasured_extension": len(passing) == 4}
        self.save(state)


def summary(state: dict) -> dict:
    incumbent = state.get("incumbent") or {}
    evaluation = incumbent.get("evaluation") or {}
    return {"scope": state["scope"], "repo_key": state["repo_key"], "name": state["name"],
            "rounds": len(state["rounds"]), "round_limit": state["contract"].get("rounds", 0),
            **({"measurements": (state["held_out"] or {}).get("measurements", {})}
               if state["name"] in CONFIRMATIONS or state["contract"].get("mode") == "validation-only" else {}),
            "commit": incumbent.get("commit"), "score": evaluation.get("score"), "cost": evaluation.get("cost"),
            "spent": state["spent"], "limits": state["contract"]["limits"], "stopped": state.get("stopped"),
            "active": state.get("active"), "held_out": (state.get("held_out") or {}).get("phase"),
            "handoff": state.get("handoff"), "overruns": state.get("overruns", [])}


def listing(repo: Path, *, hub: Path = HUB, store: Path = STORE) -> dict:
    _, key = identity(repo)
    _, hub_key = identity(hub)
    scope = "hub" if key == hub_key else "project"
    records = []
    for path in (store / scope / key).glob("*/state.json"):
        if NAME.fullmatch(path.parent.name):
            records.append(summary(Experiment(repo, scope, path.parent.name, hub=hub, store=store).read()))
    return {"scope": scope, "repo_key": key, "experiments": records}
