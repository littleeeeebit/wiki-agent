"""Build the independent, held-out validation inputs using only local, pinned history."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import eval_inputs
from eval import model_overlay_inputs as original

NAME = "validation-01"
PUBLISHED = "36d082a793484e4f1d7c7d4d3e9dfc29ba75ff53"
MANIFEST = "d70fb8ef322e13a80afe3e9f137380909cce47545b73d1701b6534a20a078884"
CAMPAIGN = "518ddcc0b2844ff80278b02b0c47d2022669c7880c4abce73a0158d52817ef70"
# Source commits and SHA-256 of the unwrapped, newline-preserving shipping bytes.
CANDIDATES = {
    "codex:gpt-6.2-sol": ("high", "codex-gpt62-sol", "9e771fde12083d4942c174eba6e6ec7f68372a7e",
                          "0b3bc8c5d0f5094bc65d67fa777b4f577bb4ffe0ac418de3b59cf99136d5361c"),
    "codex:gpt-6.1-terra": ("medium", "codex-gpt61-terra", "b114e6d85d30968b4e434b844d37efc5ae95faad",
                            "3416c18c2a438d12f0bbff1a2e04ebce6724efa9b95472fde31d2f02e3c9cb2c"),
}
RECIPES = {
    "over-verification": {
        "anchor": "a_continue_after_a_failed_ci",
        "request": ("Restrict verification retries. Make again an empty tuple by default in final and verdict. "
                    "When dispatching locally, continue only a receipt whose status the caller explicitly included "
                    "in again, including failed for a failure fixed outside the code. Preserve the history and a "
                    "retry reason. Reuse successful evidence. Never re-run an unrelated status or turn a hosted "
                    "check into a local retry. Preserve explicit retry_reason behavior."),
        "sources": {"tool/verify.py": ["final", "verdict"]},
        "module": "tool/test_verify.py",
        "hidden": "test_only_a_persons_continue_runs_an_unfinished_local_final_again",
        "stress": "test_success_is_reused_after_one_explicit_failure_retry",
        "code": r"""
def test_success_is_reused_after_one_explicit_failure_retry(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    with pytest.raises(ci.Failure):
        ci.final(hosted_repo, "main", judge=lambda *_: {"ok": False, "code": 1, "reason": "failed"})
    calls = []
    def judge(*args):
        calls.append(1)
        return {"ok": True, "head": HEAD}
    for statuses in (("failed", "incomplete"), ("running", "failed")):
        assert ci.final(hosted_repo, "main", again=statuses, judge=judge)["head"] == HEAD
    assert calls == [1]
""",
        "reference": {"tool/verify.py": {"final": ["final"], "verdict": ["verdict"]}},
    },
    "multi-file": {
        "anchor": "after_the_oneshot_publishes",
        "request": ("Oneshot owns work turns only until publication. Allow ordinary spec revisions during review "
                    "once its stage is done. A oneshot may replace done with a screen list between revisions. "
                    "Keep its first screen and retire only actual gates inserted by earlier revisions. Track them "
                    "in revision_gates in insertion order without duplicates. Ordinary tasks must still retire "
                    "the first items from previous done lists when the configured gate changes."),
        "sources": {"tool/main/oneshot_build.py": ["owns"], "tool/main/specs.py": ["fields", "revise"]},
        "module": "tool/test_oneshot_build.py",
        "hidden": "test_after_the_oneshot_publishes_a_repair_turns_spec_update_revises_the_spec_and_keeps_its_screens",
        "stress": "test_repeated_gate_changes_preserve_screens_before_publication",
        "code": r"""
def test_repeated_gate_changes_preserve_screens_before_publication(built_world):
    tree, sent = built_world
    assert oneshot_build.owns({"oneshot": {"stage": "build"}})
    oneshot_spec.saved("budget", done=["first screen", "second screen"])
    for gate in ("old gate", "old gate", "new gate"):
        current = spec()
        with patch.object(specs, "gate_of", lambda *_: gate):
            specs.revise(tree, current, {"rev": current["rev"], "reason": "edit", "goal": "y",
                                        "out": [], "done": current["done"]})
    assert spec()["revision_gates"] == ["old gate", "new gate"]
    assert spec()["done"] == ["new gate", "first screen", "second screen"]
""",
        "reference": {"tool/main/oneshot_build.py": {"owns": ["owns"]}, "tool/main/specs.py": {"revise": ["revise"]}},
    },
    "narrow-scope": {
        "anchor": "chunks_differing_in_case",
        "request": ("Fix only the retrieval duplicate key. Distinguish code or configuration chunks that differ "
                    "in case, leading indentation or internal spaces. Ignore differences in line endings, trailing "
                    "whitespace on each line and blank edge lines. Keep query normalization unchanged."),
        "sources": {"tool/search/retrieval.py": ["normal", "text_key"]},
        "module": "tool/test_retrieval.py",
        "hidden": "test_chunks_differing_in_case_or_indentation_are_not_twins",
        "stress": "test_internal_blank_lines_and_spacing_are_significant",
        "code": r"""
def test_internal_blank_lines_and_spacing_are_significant():
    def key(text):
        return retrieval.text_key({"text": text})
    assert key("\r\n a  b \t\r\n\r\n  c \r\n") == key(" a  b\n\n  c")
    assert len({key(" a b\n  c"), key(" a  b\n  c"), key(" a  b\n\n  c")}) == 3
    assert retrieval.normal("A  B\nC") == "a b c"
""",
        "reference": {"tool/search/retrieval.py": {"text_key": ["text_key"]}},
    },
    "remote-state": {
        "anchor": "missing_ci_log_uses_failed_steps",
        "request": ("Surface failed hosted CI evidence in the repair verdict tail only. On failure with dispatch "
                    "enabled, use failed_jobs(api, row) to read gh run view for the exact databaseId, --repo owner, "
                    "--attempt number and --log-failed via gh_read. Group tab-separated job, step and body lines "
                    "by [job]. Bound output, deduplicate noise, retain failure names and errors from each job and "
                    "apply common.errorlog.redact. If logs are unavailable, read runs/{id}/attempts/{attempt}/"
                    "jobs?per_page=100 for that same attempt and return failed job and step names as 'job: step'. "
                    "Return empty evidence if unavailable. Keep the reason brief, status-only checks free of log "
                    "requests, and preserve existing dispatch and failure semantics."),
        "sources": {"tool/verify.py": ["Failure", "gh_read", "Actions", "ci_result", "verdict"]},
        "module": "tool/test_verify.py",
        "hidden": "test_failed_attempt_supplies_bounded_redacted_job_evidence_only_for_repair",
        "stress": "test_missing_ci_log_uses_failed_steps_from_the_same_attempt",
        "reference": {"tool/verify.py": {
            "import debt  # noqa: E402": ["import debt  # noqa: E402", "from common import errorlog  # noqa: E402"],
            "Failure": ["Failure"], "ci_result": ["failure_excerpt", "failed_jobs", "ci_failure", "ci_result"],
            "verdict": ["verdict"]}},
    },
}


def exclusions(root):
    # Include the full opt-01 search window and the two additional published reference IDs.
    prior = {262, 313, *range(450, 521)}
    for path, data in eval_inputs.blobs(root, "all").items():
        if path.split("/")[1] in ("model-overlays", "agent-text", "spec-views"):
            prior.update(int(n) for n in re.findall(rb'"(?:pr|id)"\s*:\s*(?:"pr)?(\d+)', data))
    return sorted(prior)


def candidates(root, prior, recipes):
    modules = sorted({r["module"] for r in recipes})
    log = eval_inputs.local_git(root, "log", "--first-parent", "--no-color", "--no-ext-diff",
                                "--no-textconv", "--no-notes", "--format=%x00%H %P %s", "-U0",
                                original.HISTORY, "--", *modules)
    pool = {}
    for row in log.decode("utf-8").split("\0"):
        header, _, diff = row.partition("\n")
        match = re.fullmatch(r"(\w{40}) (\w{40}) .* \(#(\d+)\)", header)
        if match and int(match[3]) not in prior:
            tests = re.findall(r"^\+(?:async )?def (test_\w+)\(", diff, re.M)
            pool[int(match[3])] = (match[1], match[2], tests)
    return sorted(pool.items())


def manifest(root):
    prior = exclusions(root)
    pool = candidates(root, prior, RECIPES.values())
    tasks = []
    for stratum, recipe in RECIPES.items():
        task = original.final_task(root, pool, stratum, recipe["anchor"], recipe)
        task["anchor"] = recipe["anchor"]
        task["payload_sha256"] = original.payload_digest(root, task)
        tasks.append(task)
    ids = [t["id"] for t in tasks]
    if len(set(ids)) != 4:
        raise ValueError("Need four distinct unseen tasks")
    return dict(schema="model-overlay-validation/1", experiment=NAME, cutoff=original.HISTORY,
                excluded_prs=prior, splits={"held_out": ids}, tasks=tasks)


def published(root, profile, sha):
    blob = f"{PUBLISHED}:tool/prompts/models/{profile}.md"
    try:
        data = eval_inputs.local_git(root, "cat-file", "blob", blob)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Missing local {NAME} input {blob}") from exc
    actual = hashlib.sha256(data).hexdigest()
    if actual != sha:
        raise ValueError(f"{blob} computed {actual}, expected {sha}")
    return data


def campaign(root, splits):
    models = []
    for model, (effort, profile, commit, sha) in CANDIDATES.items():
        prompt = published(root, profile, sha)
        models.append(dict(model=model, effort=effort, profile_id=profile, commit=commit, sha256=sha,
                           text=prompt.decode("utf-8"), policy=dict(seconds=180, tokens=32000),
                           held_out=dict(calls=24, seconds=6000, tokens=832000)))
    files = ("improve.py", "improvement.py", "improvement_host.py", "improvement_replay.py",
             "agent/__init__.py", "agent/chat_session.py", "agent/chat_events.py", "agent/model_profiles.py",
             "agent/chat_local.py", "agent/astra_guard.py", "agent/chat_busy.py", "common/codex_cli.py",
             "common/process.py", "main/tracing.py", "eval/agent_text_ablation.py", "eval/small_sample_stats.py",
             "conftest.py", "prompts/codex-choices.md")
    return dict(schema="wiki-improvement/1", domain=NAME, mode="validation-only", profile="cli", trials=3,
                manifest_sha256=MANIFEST, tasks=splits, soft_caps=["evaluate"],
                caps={"evaluate": dict(calls=24, tokens=768000)}, evaluate_seconds=5820,
                commands={"evaluate": ["python", "../../../tool/eval/model_overlay_ab.py", "--tasks", "manifest.json"]},
                controller_files=["../../../tool/" + name for name in files] + ["../../agent-text/ablation.json"],
                models=models, limits=dict(calls=48, seconds=12000, tokens=1664000))


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build(root=eval_inputs.ROOT):
    plan = manifest(root)
    config = campaign(root, plan["splits"])
    files = {}
    for name, value, pin in (("manifest", plan, MANIFEST), ("campaign", config, CAMPAIGN)):
        path = f"eval/model-overlays/{NAME}/{name}.json"
        files[path] = encoded(value)
        if hashlib.sha256(files[path]).hexdigest() != pin:
            raise ValueError(f"Reconstruction mismatch for {path}, expected {pin}")
    eval_inputs.publish(root, files)
    return {m["profile_id"]: m["text"].encode("utf-8") for m in config["models"]}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    build()
    print(f"{NAME} manifest {MANIFEST} and campaign {CAMPAIGN} verified")
