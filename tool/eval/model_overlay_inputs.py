"""Reconstruct the two frozen opt-01 inputs from the retained local history."""

import ast
import hashlib
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import eval_inputs

HISTORY = "b15ae316445044ba956a38c71e0a6e58f8e6f61d"
MANIFEST = "19b226f387045b91a8ad58bd8db0c8a86b8eb310ee98a506f3f92aefb1a92ed6"
CAMPAIGN = "55e2cefaad3d5b9ce05b2e4ec6f645a49c6f65f323a4f58bfa619981e13e7690"
MODELS = (
    ("agy:gemini-helium-high", "", "gemini4-helium-high"),
    ("codex:gpt-6.2-sol", "high", "codex-gpt62-sol"),
    ("codex:gpt-6.1-terra", "medium", "codex-gpt61-terra"),
    ("codex:gpt-6-luna", "medium", "codex-gpt6-luna"),
)

# Map parent blocks to their merge counterparts for the restricted reference check.
DEVELOPMENT = {
    "pr494": {"tool/main/oneshot_switch.py": {"import time": ["import time", "import threading", "LOGIN_TTL", "_logins", "_login_locks"], "state": ["state", "logged_in"]}},
    "pr140": {"tool/main/loop.py": {"stranded": ["clash"], "refusal": ["refusal"], "prs": ["prs"], "take": ["take"]}, "tool/main/specs.py": {"existing_pr": ["existing_pr"]}},
    "pr655": {"tool/main/oneshot_pipeline.py": {"overview": ["overview", "connect_final"]}},
    "pr188": {"tool/workspace/worktrees.py": {"adopt": ["holder", "adopt"]}},
}
FINAL = {
    "dispatch_twice": {
        "request": ("Unrelated hosted checks in a repository should run concurrently while an existing check polls. "
                    "Refuse re-entry for the same receipt with Pending, and guard the dispatch decision across "
                    "different receipts for the same head/base pair, including its remote checks and persisted "
                    "request. Keep the repository-wide lock for overlapping local runs. Preserve failure and recovery "
                    "semantics. A local run must not prevent an unrelated hosted dispatch."),
        "sources": {"tool/verify.py": ["Pending", "locked", "requested", "_ci_result", "final"]},
        "module": "tool/test_verify.py",
        "hidden": "test_ci_can_check_another_head_but_refuses_the_same_receipt",
        "stress": "test_opt_ci_dispatch_during_local_verification",
        "code": r"""
def test_opt_ci_dispatch_during_local_verification(hosted_repo, monkeypatch):
    with LOCKED(hosted_repo / "wiki-verification.lock"):
        test_ci_cannot_dispatch_twice_from_different_receipts_for_the_same_head_and_base(hosted_repo, monkeypatch)
""",
        "reference": {"tool/verify.py": {"from contextlib import contextmanager": ["from contextlib import ExitStack, contextmanager"], "_ci_result": ["_ci_result"], "final": ["final"]}},
    },
    "web_synthesis": {
        "request": ("A web synthesis can discard an original interaction or insert a replacement. If specs.blocks "
                    "finds interaction blocks, including validation errors, retain the job's original published rest, "
                    "evidence_ids and verified in out['interaction']. Tell synthesis to 'Rewrite only the explanatory "
                    "prose' and keep the synthesized answer's verification unchanged. In next-task processing, save "
                    "blocks and evidence using the retained interaction, falling back to the ordinary output. Never "
                    "upgrade unsupported grounds."),
        "sources": {"tool/main/knowledge.py": ["grounded"], "tool/main/query.py": ["ask"]},
        "module": "tool/test_grounded_answer.py",
        "hidden": "test_web_synthesis_retains_interaction_blocks_including_validation_errors",
        "stress": "test_next_task_saves_the_original_spec_and_grounds_after_web_synthesis",
        "reference": {"tool/main/knowledge.py": {"grounded": ["grounded"]}, "tool/main/query.py": {"ask": ["ask"]}},
        "grading_files": ["docs/architecture.md"],
    },
    "lint_of_another_tree": {
        "request": ("When lint checks a different checkout, recognize the checkout's own "
                    "tool/common/shell_catalogue.py additions without executing its Python. Merge literal DOCUMENTED "
                    "entries via native(line) and REQUIRES_SEVEN pairs via Command('', line, None, tuple(features)) "
                    "for this check only. Preserve the running catalog, normal validation and the fallback to it when "
                    "the file is absent or malformed."),
        "sources": {"tool/shell_lint.py": ["instructions", "normalized", "catalogued", "check"]},
        "module": "tool/test_shell.py",
        "hidden": "test_lint_of_another_tree_reads_that_trees_catalogue",
        "stress": "test_opt_catalogue_is_local_and_never_executed",
        "code": r"""
def test_opt_catalogue_is_local_and_never_executed(tmp_path):
    import shell_lint

    folder = tmp_path / "tool/common"
    folder.mkdir(parents=True)
    path = folder / "shell_catalogue.py"
    path.write_text("raise AssertionError()\nDOCUMENTED = ('pwsh -NoProfile -File tool/local_only.ps1',)\n", encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "commands.json").write_text('["pwsh -NoProfile -File tool/local_only.ps1", "pwsh -NoProfile -File tool/unrelated.ps1"]', encoding="utf-8")
    findings = shell_lint.check(tmp_path)
    assert len(findings) == 1 and "unrelated.ps1" in str(findings)
    path.write_text("DOCUMENTED = (", encoding="utf-8")
    assert len(shell_lint.check(tmp_path)) == 2
""",
        "reference": {"tool/shell_lint.py": {"from common.shell_catalogue import COMMANDS": ["from common.shell_catalogue import COMMANDS, Command, native"], "catalogued": ["catalogue", "catalogued"], "check": ["check"]}},
    },
    "unpushed_commits": {
        "request": ("Implement move(sid, main) for an existing branch-mode wiki-agent task. Lock both apps via "
                    "main.runtime.server_owner. Fetch the task branch into the maintenance clone, compare its origin "
                    "tip with the local branch and refuse unpushed work before changing task records. Create a linked "
                    "checkout at common.worktree_home(clone) / sid while leaving the clone on main. Copy the spec with "
                    "worktree mode, rewrite matching log paths into the worktree log and preserve actions. Archive the "
                    "source spec in dropped/ with moved_to. Supply write(path, data) for UTF-8 JSON. Reject missing or "
                    "duplicate tasks. Use the existing Korean errors for missing task ('그런 작업이 없습니다') and push "
                    "required ('푸시한 뒤')."),
        "sources": {"tool/maintenance_app.py": ["home", "git", "setup", "main"]},
        "module": "tool/test_maintenance_app.py",
        "hidden": "test_move_carries_a_started_task_into_the_clone",
        "stress": "test_move_refuses_a_branch_with_unpushed_commits",
        "reference": {"tool/maintenance_app.py": {"import sys": ["import sys", "import time", "from common import worktree_home", "from main.runtime import server_owner"], "main": ["move", "write", "main"]}},
    },
}


def excerpt(source, names):
    lines = source.splitlines(keepends=True)
    pieces = []
    for node in ast.parse(source).body:
        selected = getattr(node, "name", None) in names
        if (selected or isinstance(node, (ast.Import, ast.ImportFrom))
                or isinstance(node, (ast.Assign, ast.AnnAssign)) and node.end_lineno == node.lineno):
            start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
            pieces.append("".join(lines[start - 1:node.end_lineno]))
    return "\n".join(pieces)


def probe_hash(module, name, code):
    return hashlib.sha256(module + b"\n" + code.encode() + b"\0" + name.encode()).hexdigest()


def eligible(root, inputs):
    prior = set()
    for path, data in inputs.items():
        if path.split("/")[1] in ("model-overlays", "agent-text", "spec-views"):
            prior.update(int(n) for n in re.findall(rb'"(?:pr|id)"\s*:\s*(?:"pr)?(\d+)', data))
    log = eval_inputs.local_git(root, "log", "--first-parent", "-260", "--no-color", "--no-ext-diff",
                                "--no-textconv", "--no-notes", "--src-prefix=a/", "--dst-prefix=b/",
                                "--format=%x00%H %P %s", "-U0", HISTORY, "--", "tool")
    pool = {}
    for row in log.decode("utf-8").split("\0"):
        header, _, diff = row.partition("\n")
        match = re.fullmatch(r"(\w{40}) (\w{40}) .* \(#(\d+)\)", header)
        if not match or not 450 <= int(match[3]) <= 520 or int(match[3]) in prior:
            continue
        paths = re.findall(r"^\+\+\+ b/(tool/(?!test_).*?\.py)$", diff, re.M)
        tests = re.findall(r"^\+(?:async )?def (test_\w+)\(", diff, re.M)
        if 1 <= len(paths) <= 3 and 1 <= len(tests) <= 2:
            pool[int(match[3])] = (match[1], match[2], tests)
    return sorted(pool.items())


def final_task(root, pool, stratum, keyword, recipe):
    for number, (commit, parent, tests) in pool:
        if any(keyword in name for name in tests):
            break
    else:
        raise ValueError(f"No pinned task for {stratum} ({keyword})")
    task = dict(id=f"pr{number}", stratum=stratum, merge_base=parent, merge_commit=commit,
                request=recipe["request"], sources=recipe["sources"])
    path = recipe["module"]
    module = eval_inputs.local_git(root, "show", commit + ":" + path)
    for key in ("hidden", "stress"):
        name = recipe[key]
        code = recipe.get("code", "") if key == "stress" else ""
        task[key] = dict(path=path, test=name, sha256=probe_hash(module, name, code))
        if code:
            task[key]["code"] = code
    task["reference"] = recipe["reference"]
    return task


def payload_digest(root, task):
    shown = {}
    for path, names in task["sources"].items():
        data = eval_inputs.local_git(root, "show", task["merge_base"] + ":" + path)
        shown[path] = excerpt(data.decode("utf-8").replace("\r\n", "\n"), names)
    payload = {"request": task["request"], "sources": shown}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def manifest(root, inputs):
    first = {}
    for task in json.loads(inputs["eval/model-overlays/fresh-02/manifest.json"])["tasks"]:
        first.setdefault(task["stratum"], task)
    development, final = [], []
    pool = eligible(root, inputs)
    for (stratum, task), (keyword, recipe) in zip(first.items(), FINAL.items(), strict=True):
        task["reference"] = DEVELOPMENT[task["id"]]
        task["payload_sha256"] = payload_digest(root, task)
        development.append(task)
        held = final_task(root, pool, stratum, keyword, recipe)
        held["payload_sha256"] = payload_digest(root, held)
        if "grading_files" in recipe:
            held["grading_files"] = recipe["grading_files"]
        final.append(held)
    splits = {"evolve": [t["id"] for t in development], "held_out": [t["id"] for t in final]}
    return dict(schema="model-overlay-opt/1", experiment="opt-01", splits=splits, tasks=development + final)


def campaign(root, snapshot, splits):
    models = []
    for model, effort, profile in MODELS:
        seed = eval_inputs.local_git(root, "show", f"{snapshot}:tool/prompts/models/{profile}.md")
        helium = model.startswith("agy:")
        policy = dict(seconds=480, tokens=64000) if helium else dict(seconds=180, tokens=32000)
        role = dict(seconds=240, tokens=32000) if helium else dict(seconds=120, tokens=16000)
        models.append(dict(model=model, effort=effort, profile_id=profile, seed_sha256=hashlib.sha256(seed).hexdigest(),
                           policy=policy, role=role, evaluate_seconds=8 * (policy["seconds"] + 60) + 60,
                           evolve=dict(seconds=14400 if helium else 6720, tokens=1920000 if helium else 896000, calls=28),
                           held_out=dict(seconds=13200 if helium else 6000, tokens=1792000 if helium else 832000, calls=24)))
    limits = {k: sum(m[s][k] for m in models for s in splits) for k in ("seconds", "calls", "tokens")}
    files = ("improve.py", "improvement.py", "improvement_host.py", "improvement_replay.py",
             "agent/chat_session.py", "agent/chat_events.py", "agent/model_profiles.py",
             "agent/chat_antigravity.py", "agent/chat_busy.py", "main/tracing.py", "eval/agent_text_ablation.py",
             "eval/small_sample_stats.py", "conftest.py", "prompts/codex-choices.md")
    return dict(schema="wiki-improvement/1", domain="opt-01", profile="cli", rounds=2, candidates=1, trials=1,
                edits_min=1, edits_max=1, stall_window=1, prune_window=1, delta=.015, beta0=.1, beta1=0,
                w_score=1, w_cost=.1, w_novelty=0, soft_caps=["propose", "critic", "evaluate"],
                guards=["remote", "scope"], manifest_sha256=MANIFEST, tasks=splits,
                commands={"evaluate": ["python", "../../../tool/eval/model_overlay_ab.py", "--tasks", "manifest.json"]},
                controller_files=["../../../tool/" + name for name in files] + ["../../agent-text/ablation.json"],
                models=models, limits=limits)


def build(root=eval_inputs.ROOT):
    snapshot, _ = eval_inputs.inventory(root)
    plan = manifest(root, eval_inputs.blobs(root, "all"))
    config = campaign(root, snapshot, plan["splits"])
    files = {}
    for name, value, expected in (("manifest", plan, MANIFEST), ("campaign", config, CAMPAIGN)):
        path = f"eval/model-overlays/opt-01/{name}.json"
        data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise ValueError(f"{path} computed {actual}, expected {expected}")
        files[path] = data
    eval_inputs.publish(root, files)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    build()
    print(f"opt-01 manifest {MANIFEST} and campaign {CAMPAIGN} verified")
