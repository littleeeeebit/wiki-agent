"""CI and local ownership, bounded dispatch, and reuse without duplicate suites."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import verify as ci
from main import decisions, specs

HEAD, BASE = "a" * 40, "b" * 40
LOCKED = ci.locked   # `hosted_repo` replaces it


@pytest.fixture
def hosted_repo(tmp_path, monkeypatch):
    (tmp_path / ci.POLICY).write_text(
        '[verification]\nmode = "auto"\nworkflow = "verify.yml"\nround = "focused-check"\nlocal = "complete-check"\n',
        encoding="utf-8")
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, ""))
    monkeypatch.setattr(ci, "locked", lambda *_: nullcontext())
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "ci")
    monkeypatch.setattr(ci, "CI_DISPATCH_CONFIRM_SECONDS", 0)
    monkeypatch.setattr(ci.Actions, "request", lambda _, path: {"jobs": []}
                        if "/attempts/" in path else pytest.fail("unexpected network call"))
    monkeypatch.setattr(ci, "attested", lambda repo, cfg, row, head, base_oid: {
        "head": head, "base_oid": base_oid, "run_id": row["databaseId"], "attempt": row["attempt"],
        "url": row["url"], "workflow": cfg["workflow"], "backend": "ci"})
    return tmp_path


def completed(**changes):
    return {"databaseId": 10, "headSha": HEAD, "displayTitle": f"Final {HEAD} {BASE}",
            "status": "completed", "conclusion": "success", "url": "https://github.com/o/r/actions/runs/10",
            "attempt": 1, **changes}


def rest_row(row):
    return dict(zip(("id", "head_sha", "display_title", "status", "conclusion", "html_url", "run_attempt"),
                    (row[k] for k in ("databaseId", "headSha", "displayTitle", "status", "conclusion", "url", "attempt"))))


def listing(*rows):
    return SimpleNamespace(workflow=lambda: "workflows/42", bases={},
                           request=lambda _: {"workflow_runs": [rest_row(row) for row in rows]})


def test_local_full_suites_are_refused_but_focused_and_collection_remain_available(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    monkeypatch.delenv("WIKI_FINAL_RUN", raising=False)
    root = Path(ci.__file__).resolve().parent.parent
    config = SimpleNamespace(args=[str(root / "tool")],
                             option=SimpleNamespace(collectonly=False, keyword="", markexpr=""),
                             getoption=lambda *_: False)
    for target in (root, root / "tool"):
        config.args = [str(target)]
        assert ci.local_full_run(config)
    config.args = [str(root / "tool/test_ci.py")]
    assert not ci.local_full_run(config)
    config.args = [str(root / "tool")]
    for field in ("collectonly", "keyword", "markexpr"):
        original = getattr(config.option, field)
        setattr(config.option, field, True if field == "collectonly" else "one_case")
        assert not ci.local_full_run(config)
        setattr(config.option, field, original)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert ci.local_full_run(config), "A local self-hosted runner still uses this PC"
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    assert not ci.local_full_run(config)


def test_round_lints_the_task_tree_without_host_wiring(monkeypatch, tmp_path):
    root = Path(ci.__file__).resolve().parents[1]
    monkeypatch.setenv("WIKI_ROOT", str(tmp_path))
    monkeypatch.setattr(specs, "merge_base", lambda *_: BASE)
    selected = specs.selected(tmp_path, root, "main", "fallback")
    assert selected["commands"][0].split(" && ") == [
        "python -m ruff check tool", "python tool/debt.py check", "python tool/lint.py --check --no-wiring --wiki ."]


def test_only_exact_identity_matches_and_the_newest_failure_wins(monkeypatch, tmp_path):
    rows = [completed(), completed(databaseId=11, conclusion="failure"),
            completed(databaseId=12, headSha="c" * 40), completed(databaseId=13, displayTitle="Pending review")]
    monkeypatch.setattr(ci, "run", lambda *_: json.dumps(rows))
    assert ci.latest(tmp_path, listing(*rows), HEAD, BASE)["databaseId"] == 11
    assert ci.latest(tmp_path, listing(*rows), HEAD, "c" * 40) is None


def test_success_is_reused_without_dispatch_or_pytest(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "latest", lambda *_: completed())
    calls = []

    def run(args, repo):
        calls.append(args)
        assert args[0] == "git" and args[-1] == "--git-common-dir"
        return str(repo)

    monkeypatch.setattr(ci, "run", run)
    first = ci.final(hosted_repo, "main")
    assert ci.final(hosted_repo, "main", dispatch=False) == first
    assert first["head"] == HEAD and first["base_oid"] == BASE and first["attempt"] == 1
    assert len(calls) == 2


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral"])
def test_failed_ci_is_never_retried_or_replaced_locally(hosted_repo, monkeypatch, conclusion):
    monkeypatch.setattr(ci, "failed_jobs", lambda *_: "")
    monkeypatch.setattr(ci, "latest", lambda *_: completed(conclusion=conclusion))
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    with pytest.raises(RuntimeError, match="자동 재실행하지"):
        ci.final(hosted_repo, "main")


def test_failed_attempt_supplies_bounded_redacted_job_evidence_only_for_repair(hosted_repo, monkeypatch):
    def latest(repo, api, *_):
        api.cfg["owner"] = "o/r"
        return completed(conclusion="failure", attempt=3)

    monkeypatch.setattr(ci, "latest", latest)
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    logs = Mock(return_value="web\ttest\t2026-12-20T09:00:00Z AssertionError: wrong label\n"
                + "python\tUNKNOWN STEP\tsetup\n" * 5000
                + "python\tUNKNOWN STEP\tE   PermissionError: Bearer private-value\n"
                + "python\tUNKNOWN STEP\tFAILED test_run.py::test_app\n")
    monkeypatch.setattr(ci, "gh_read", logs)
    with pytest.raises(ci.Failure):
        ci.final(hosted_repo, "main", dispatch=False)
    logs.assert_not_called()
    result = ci.verdict(hosted_repo, hosted_repo, "main", "", None)
    logs.assert_called_once_with(hosted_repo, "run", "view", "10", "--repo", "o/r", "--attempt", "3", "--log-failed")
    assert not result["ok"] and not result["pending"] and result["backend"] == "ci"
    assert "wrong label" not in result["reason"] and "private-value" not in result["tail"]
    assert all(s in result["tail"] for s in ("[web]", "wrong label", "[python]", "PermissionError", "test_app"))
    assert len(result["tail"]) < 500


def test_shard_failures_keep_their_own_locations_and_diffs():
    def lines(job, step, *messages):
        return "".join(f"{job}\t{step}\t2026-12-20T09:00:00.123Z {s}\n" for s in messages)

    log = lines("python (1)", "UNKNOWN STEP", "___ test_owner_data ___",
                "E   TypeError: unexpected keyword", r"tool\test_oneshot_owner_data.py:421: TypeError")
    tests = ["ERROR at teardown of test_cleanup", "test_coding_grep_only_searches_visible_tracked_working_files",
             "test_path", "test_checkout", "test_report"]
    for i, name in enumerate(tests):
        log += lines("python (2)", "Windows tests", f"___ {name} ___", 'File "runner.py", line 27',
                     "E   assert (128, 'fatal: Permission denied') == (0, '')",
                     "E   + " + "a" * 580 + f"/hidden/path-{i}", rf"tool\test_run.py:{i+1}: AssertionError")
    log += lines("python (3)", "Windows tests", "Windows suite cost: {'normalized': 4001, 'limit': 3900, 'over_budget': True}",
                 "Windows test cost exceeds budget. Inspect pytest-costs.json.",
                 "fastapi/testclient.py:1: StarletteDeprecationWarning: deprecated client")
    log += lines("identity", "Identity and static checks", "docs/research/review-example.md: 미등록 명령")
    log += lines("web", "Playwright", "AssertionError: wrong label", "Actual value: Bearer private-value")
    log += lines("build", "Compile", "fatal: " + "x" * 50000)
    tail = ci.failure_excerpt(log)
    assert len(tail) <= 26000 and "private-value" not in tail
    assert "[python (3)] Windows tests" in tail and "'normalized': 4001" in tail
    assert "Windows test cost exceeds budget" in tail
    assert r"tool\test_oneshot_owner_data.py:421: TypeError" in tail and "unexpected keyword" in tail
    assert "[identity] Identity and static checks" in tail and "review-example.md" in tail
    assert "[web] Playwright" in tail and "wrong label" in tail and "[build] Compile" in tail and "fatal:" in tail
    for i, name in enumerate(tests):
        block = tail.split(f"___ {name} ___\n")[1].split("___ ")[0]
        assert 'File "runner.py", line 27' in block and "fatal: Permission denied" in block
        assert f"/hidden/path-{i}" in block and rf"tool\test_run.py:{i+1}: AssertionError" in block


@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_progress_is_attempt_specific_and_never_a_proof(hosted_repo, monkeypatch, conclusion):
    running = completed(status="in_progress", conclusion=None)
    end = completed(conclusion=conclusion)
    monkeypatch.setattr(ci, "latest", Mock(side_effect=[running, running, running, end, completed(), completed()]))
    monkeypatch.setattr(ci, "run", lambda *_: str(hosted_repo))
    monkeypatch.setattr(ci, "failed_jobs", lambda *_: "bad job")
    jobs = Mock(side_effect=[{"jobs": [{"name": "tests", "status": "queued"}]}, ci.Transient("503"),
                             {"jobs": [{"name": "tests", "status": "in_progress"}]},
                             {"jobs": [{"name": "tests", "status": "completed", "conclusion": conclusion}]}])
    monkeypatch.setattr(ci.Actions, "request", jobs)
    updates = []
    halt = SimpleNamespace(is_set=lambda: False, wait=lambda _: False)
    result = ci.verdict(hosted_repo, hosted_repo, "main", "", halt, on_update=updates.append)
    assert [u["jobs"][0]["status"] for u in updates] == ["queued", "in_progress", "completed"]
    assert all(call.args == ("runs/10/attempts/1/jobs?per_page=100",) for call in jobs.call_args_list)
    assert updates[-1]["conclusion"] == conclusion and updates[-1]["url"] == end["url"]
    assert all("head" not in u and "base_oid" not in u for u in updates)
    if conclusion == "success":
        assert result["ok"] and "jobs" not in result["verification"]
        ci.confirm(hosted_repo, hosted_repo, "main", "", result["verification"])
    else:
        assert not result["ok"] and result["verification"] == updates[-1]
    with pytest.raises(ci.Pending):
        ci.confirm(hosted_repo, hosted_repo, "main", "", updates[-1])


def test_missing_ci_log_uses_failed_steps_from_the_same_attempt(tmp_path, monkeypatch):
    api = ci.Actions(tmp_path, {"owner": "o/r"})
    monkeypatch.setattr(ci, "gh_read", Mock(side_effect=RuntimeError("unavailable")))
    api.request = Mock(return_value={"jobs": [{"name": "tests", "conclusion": "failure",
                        "steps": [{"name": "run regression checks", "conclusion": "failure"}]}]})
    assert ci.failed_jobs(api, completed(attempt=2)) == "tests: run regression checks"
    api.request.assert_called_once_with("runs/10/attempts/2/jobs?per_page=100")
    api.request.side_effect = ci.Transient("HTTP 503")
    assert ci.failed_jobs(api, completed()) == ""


def dispatching(monkeypatch, error):
    """No run is found and every dispatch raises `error(args)`; returns the dispatches sent."""
    monkeypatch.setattr(ci, "latest", lambda *_: None)
    dispatches = []

    def run(args, repo):
        if args[0] == "git":
            if "--git-common-dir" in args:
                return str(repo)
            return "topic" if "symbolic-ref" in args else f"{HEAD}\trefs/heads/topic"

    def post(api, path, args):
        dispatches.append(args)
        raise error(args)

    monkeypatch.setattr(ci, "run", run)
    monkeypatch.setattr(ci.Actions, "request", post)
    return dispatches


def test_interrupted_dispatch_does_not_submit_twice(hosted_repo, monkeypatch):
    dispatches = dispatching(monkeypatch, lambda args: subprocess.TimeoutExpired(args, 30))
    with pytest.raises(ci.Pending, match="CI 통신이 중단"):
        ci.final(hosted_repo, "main")
    with pytest.raises(RuntimeError, match="이미 기록"):
        ci.final(hosted_repo, "main")
    assert len(dispatches) == 1
    # Review round 2: a harvested record changed the receipt's name, not the request it would send.
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, "a record changed"))
    with pytest.raises(RuntimeError, match="이미 기록"):
        ci.final(hosted_repo, "main")
    assert len(dispatches) == 1
    # Review round 3: an unreadable receipt is named as such, not sent to GitHub to look for a request.
    for path in hosted_repo.glob("wiki-verification-*.json"):
        path.write_text("{", encoding="utf-8")
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, "another record"))
    with pytest.raises(ci.Pending, match="영수증을 읽지 못해") as stopped:
        ci.final(hosted_repo, "main")
    assert "wiki-verification-" in str(stopped.value) and len(dispatches) == 1


def test_a_dispatch_github_refused_is_not_recorded_as_a_request(hosted_repo, monkeypatch):
    dispatches = dispatching(monkeypatch, lambda _: ci.Refused(
        "could not create workflow dispatch event: HTTP 422: Workflow does not have 'workflow_dispatch' trigger"))
    for _ in range(2):   # never "already requested": GitHub's own refusal is shown each time
        with pytest.raises(ci.Pending, match="HTTP 422"):
            ci.final(hosted_repo, "main")
    assert len(dispatches) == 2 and not list(hosted_repo.glob("wiki-verification-*.json"))


def test_a_server_error_naming_a_refusal_later_is_still_a_request_that_may_exist(hosted_repo, monkeypatch):
    dispatches = dispatching(monkeypatch, lambda _: ci.Transient(
        "could not create workflow dispatch event: HTTP 503: upstream returned HTTP 422"))
    with pytest.raises(ci.Pending, match="HTTP 503"):
        ci.final(hosted_repo, "main")
    with pytest.raises(ci.Pending, match="이미 기록"):
        ci.final(hosted_repo, "main")
    assert len(dispatches) == 1


def test_a_request_recorded_for_a_workflow_without_dispatch_runs_the_local_check(hosted_repo, monkeypatch):
    dispatches = dispatching(monkeypatch, lambda args: subprocess.TimeoutExpired(args, 30))
    workflow = hosted_repo / ".github" / "workflows" / "verify.yml"   # its bytes are in the receipt's signature
    workflow.parent.mkdir(parents=True)
    workflow.write_text("on: [push, pull_request]\n", encoding="utf-8")
    with pytest.raises(ci.Pending):   # the receipt shape a refused dispatch left before backend read the trigger
        ci.final(hosted_repo, "main")
    read = ci.triggers
    for unproven in (None, {"push", "workflow_dispatch"}):   # unreadable, or the trigger is there: it may run
        monkeypatch.setattr(ci, "triggers", lambda _: unproven)
        with pytest.raises(ci.Pending, match="이미 기록"):
            ci.final(hosted_repo, "main")
    monkeypatch.setattr(ci, "triggers", read)
    with pytest.raises(ci.Failure):
        ci.final(hosted_repo, "main", judge=lambda *_: {"ok": False, "code": 1})
    proof = ci.final(hosted_repo, "main", again=("failed",), judge=lambda *_: {"ok": True, "head": HEAD})
    assert proof["backend"] == "local" and len(dispatches) == 1   # the retry kept the request's mark
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, "a record changed"))   # a new receipt, same request
    with pytest.raises(ci.Pending, match="이미 기록"):
        ci.final(hosted_repo, "main")
    assert len(dispatches) == 1


def test_one_dispatch_waits_then_reuses_the_completed_run(hosted_repo, monkeypatch):
    rows = iter([None, completed(status="in_progress", conclusion=""), completed()])
    monkeypatch.setattr(ci, "latest", lambda *_: next(rows))
    halt = SimpleNamespace(is_set=lambda: False, wait=lambda *_: None)
    calls = []

    def run(args, repo):
        calls.append(args)
        if args[0] == "git":
            if "--git-common-dir" in args:
                return str(repo)
            return "topic" if "symbolic-ref" in args else f"{HEAD}\trefs/heads/topic"
        return ""

    monkeypatch.setattr(ci, "run", run)
    posts = []
    monkeypatch.setattr(ci.Actions, "request", lambda api, path, data: posts.append((path, data)))
    assert ci.final(hosted_repo, "main", halt=halt)["run_id"] == 10
    assert posts == [("workflows/verify.yml/dispatches", {"ref": "topic", "inputs": {"head": HEAD, "base_oid": BASE}})]
    assert all(args[0] == "git" for args in calls)


def test_changed_identity_and_unfinished_status_cannot_pass(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "latest", lambda *_: completed())
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    identities = iter([(HEAD, BASE, ""), (HEAD, "c" * 40, "")])
    monkeypatch.setattr(ci, "identity", lambda *_: next(identities))
    with pytest.raises(RuntimeError, match="바뀌었습니다"):
        ci.final(hosted_repo, "main")
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, ""))
    monkeypatch.setattr(ci, "latest", lambda *_: completed(status="in_progress", conclusion=""))
    with pytest.raises(RuntimeError, match="아직 완료"):
        ci.final(hosted_repo, "main", dispatch=False)


def test_ci_policy_overrides_legacy_full_local_gates_and_optional_checks(hosted_repo, monkeypatch):
    monkeypatch.setattr(specs, "merge_base", lambda *_: BASE)
    monkeypatch.setattr(specs, "registered", lambda *_: pytest.fail("Legacy adapter mapping must not run"))
    spec = {"done": ["python -m pytest tool"], "pr": {"base": "dev"}}
    assert specs.gate_of(hosted_repo) == "focused-check"
    selected = specs.selected(hosted_repo, hosted_repo, "main", "python -m pytest tool")
    assert selected["commands"] == ["focused-check"] and selected["selection"] == "mapped"
    assert "-m pytest tool" not in specs.required(hosted_repo, spec)
    assert "--base dev" in specs.required(hosted_repo, spec)
    monkeypatch.setattr(decisions, "choose", lambda *_a, **_k: pytest.fail("No additive duplicate checks"))
    assert decisions.extra_check(hosted_repo, hosted_repo, None, spec) == (True, "")


def test_malformed_policy_stops_without_using_a_local_fallback(hosted_repo):
    (hosted_repo / ci.POLICY).write_text(
        '[verification]\nmode = "auto"\nworkflow = "../other.yml"\nround = "focused-check"\nlocal = "complete-check"\n',
        encoding="utf-8")
    with pytest.raises(ValueError):
        specs.required(hosted_repo, {"done": ["python -m pytest tool"]})


def test_unchanged_round_is_reused_and_changed_environment_is_not(hosted_repo, monkeypatch):
    chosen = {"base_oid": BASE, "commands": ["focused-check"], "selection": "mapped", "environment_digest": "same"}
    record = {"head": HEAD, **chosen, "ok": True}
    spec = {"validation": {"round": record}, "gate": {"head": HEAD}}
    monkeypatch.setattr(specs, "sh", lambda args, *_: subprocess.CompletedProcess(args, 0, HEAD if "HEAD" in args else "", ""))
    monkeypatch.setattr(specs, "judge", lambda *_: pytest.fail("Reused proof must not execute checks"))
    verdict, reused = specs.rounded(hosted_repo, hosted_repo, spec, "main", None, chosen=chosen)
    assert verdict["ok"] and reused is record
    monkeypatch.setattr(specs, "judge", lambda *_: {"head": HEAD, "ok": True, "ts": 1})
    _, changed = specs.rounded(hosted_repo, hosted_repo, spec, "main", None,
                               chosen={**chosen, "environment_digest": "changed"})
    assert changed["environment_digest"] == "changed" and changed["finished_at"] == 1


@pytest.mark.parametrize("visibility,active,on,expected", [
    ("PRIVATE", True, "workflow_dispatch", "local"), ("PUBLIC", False, "workflow_dispatch", "local"),
    ("PUBLIC", True, "workflow_dispatch", "ci"), ("PUBLIC", True, "[push, pull_request]", "local"),
    ("PUBLIC", True, "[push, pull_request]  # workflow_dispatch disabled", "local"),
    ("PUBLIC", True, '"workflow\\u005fdispatch"', "ci"), ("PUBLIC", True, "[[push]]", "local"), ("PUBLIC", True, "{push: {}, workflow_dispatch: {inputs: {}}}", "ci")])
def test_backend_discovery_respects_private_repositories_and_missing_ci(tmp_path, monkeypatch, visibility, active, on,
                                                                        expected):
    calls = []
    (tmp_path / "verify.yml").write_text(f"on: {on}\n", encoding="utf-8")

    def run(args, repo):
        calls.append(args)
        if args[1:3] == ["repo", "view"]:
            return json.dumps({"visibility": visibility, "nameWithOwner": "o/r"})
        if not active:
            raise RuntimeError("HTTP 404")
        return '{"id": 42, "state": "active", "path": "verify.yml"}'

    monkeypatch.setattr(ci, "run", run)
    assert ci.backend(tmp_path, {"mode": "auto", "workflow": "verify.yml"}) == expected
    assert len(calls) == (1 if visibility == "PRIVATE" else 2)
    calls.clear()
    assert ci.backend(tmp_path, None) == "local" and not calls
    assert ci.backend(tmp_path, {"mode": "local"}) == "local" and not calls


def test_private_local_verification_runs_once_and_reuses_across_sessions(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    calls = []

    def judge(repo, command, env, halt, timeout):
        calls.append(command)
        assert env["WIKI_FINAL_RUN"] == "1" and env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "2"
        assert 0 < timeout <= ci.FINAL_SECONDS
        return {"ok": True, "head": HEAD, "tail": "passed", "elapsed_seconds": 1}

    proof = ci.final(hosted_repo, "main", judge=judge)
    assert proof["backend"] == "local"
    assert ci.final(hosted_repo, "main", judge=judge) == proof
    assert ci.final(hosted_repo, "main", dispatch=False, judge=judge) == proof
    assert calls == ["complete-check"]


@pytest.mark.parametrize("status", ["failed", "running"])
def test_local_failure_or_interruption_never_retries_automatically(hosted_repo, monkeypatch, status):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    calls = []

    def judge(*_):
        calls.append(1)
        if status == "running":
            raise OSError("interrupted")
        return {"ok": False, "reason": "regression", "tail": "original failure"}

    with pytest.raises((RuntimeError, OSError)):
        ci.final(hosted_repo, "main", judge=judge)
    with pytest.raises(RuntimeError, match="자동 재실행하지"):
        ci.final(hosted_repo, "main", judge=judge)
    assert len(calls) == 1


def test_an_existing_ci_owner_never_switches_to_local_on_transport_failure(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    monkeypatch.setattr(ci, "latest", lambda *_: (_ for _ in ()).throw(RuntimeError("network unavailable")))
    with pytest.raises(RuntimeError, match="network unavailable"):
        ci.final(hosted_repo, "main")
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: pytest.fail("The owner was already recorded"))
    with pytest.raises(RuntimeError, match="network unavailable"):
        ci.final(hosted_repo, "main", judge=lambda *_: pytest.fail("No local fallback"))


def test_local_override_and_policy_changes_invalidate_old_success(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    def judge(*_):
        return {"ok": True, "head": HEAD}
    first = ci.final(hosted_repo, "main", judge=judge)
    override = hosted_repo / ".wiki" / ci.POLICY
    override.parent.mkdir()
    override.write_text('[verification]\nmode = "local"\n', encoding="utf-8")
    assert ci.policy(hosted_repo)["mode"] == "local"
    with pytest.raises(RuntimeError, match="결과가 없습니다"):
        ci.final(hosted_repo, "main", dispatch=False, judge=judge)
    second = ci.final(hosted_repo, "main", judge=judge)
    assert first["environment_digest"] != second["environment_digest"]


def test_investigated_local_failure_can_resume_with_a_new_environment(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    with pytest.raises(ci.Failure):
        ci.final(hosted_repo, "main", judge=lambda *_: {"ok": False, "reason": "Old command failed"})
    policy = hosted_repo / ci.POLICY
    policy.write_text(policy.read_text(encoding="utf-8").replace("complete-check", "repaired-check"), encoding="utf-8")
    calls = []

    def judge(repo, command, *_):
        calls.append(command)
        return {"ok": True, "head": HEAD}

    proof = ci.final(hosted_repo, "main", retry_reason="Corrected the command after investigation", judge=judge)
    assert ci.final(hosted_repo, "main", judge=judge) == proof and calls == ["repaired-check"]
    records = [json.loads(p.read_text(encoding="utf-8")) for p in hosted_repo.glob("wiki-verification-*.json")]
    assert sorted(r["status"] for r in records) == ["failed", "passed"]


def test_two_local_final_runs_cannot_overlap(tmp_path):
    with ci.locked(tmp_path / "shared.lock"):
        with pytest.raises(RuntimeError, match="중복 실행하지"):
            with ci.locked(tmp_path / "shared.lock"):
                pytest.fail("A second final run acquired the same repository lock")


def test_ci_can_check_another_head_but_refuses_the_same_receipt(hosted_repo, monkeypatch):
    other = hosted_repo / "worktree"
    other.mkdir()
    (other / ci.POLICY).write_bytes((hosted_repo / ci.POLICY).read_bytes())
    heads = {hosted_repo: HEAD, other: "c" * 40}
    monkeypatch.setattr(ci, "locked", LOCKED)
    monkeypatch.setattr(ci, "run", lambda *_: str(hosted_repo))
    monkeypatch.setattr(ci, "identity", lambda repo, _: (heads[repo], BASE, ""))

    def while_polling(_):
        with pytest.raises(ci.Pending, match="중복 실행하지"):
            ci.final(hosted_repo, "main")
        assert ci.final(other, "main")["head"] == heads[other]

    pending = completed(status="in_progress", conclusion="")
    rows = iter([pending, pending, completed()])
    monkeypatch.setattr(ci, "latest", lambda repo, *_: next(rows) if repo == hosted_repo else completed(headSha=heads[repo]))
    halt = SimpleNamespace(is_set=lambda: False, wait=while_polling)
    assert ci.final(hosted_repo, "main", halt=halt)["head"] == HEAD


def test_ci_cannot_dispatch_twice_from_different_receipts_for_the_same_head_and_base(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "locked", LOCKED)
    monkeypatch.setattr(ci, "latest", lambda *_: None)
    branch_reads = []

    def run(args, repo):
        if args[-1] == "--git-common-dir":
            return str(repo)
        if "symbolic-ref" in args:
            branch_reads.append(args)
            if len(branch_reads) == 1:
                with pytest.raises(ci.Pending, match="중복 실행하지"):
                    ci.final(hosted_repo, "main", local_command="other-check")
            return "topic"
        if "ls-remote" in args:
            return f"{HEAD}\trefs/heads/topic"
        raise subprocess.TimeoutExpired(args, 30)

    monkeypatch.setattr(ci, "run", run)
    monkeypatch.setattr(ci.Actions, "request", lambda *args: run(["post"], hosted_repo))
    with pytest.raises(ci.Pending, match="CI 통신이 중단"):
        ci.final(hosted_repo, "main")
    assert len(branch_reads) == 1


def test_a_final_run_in_one_repository_does_not_hold_up_another(hosted_repo, monkeypatch):
    """The lock is the repository's (its git common dir): a second run of the same one is refused, another
    repository's final run goes on beside it."""
    monkeypatch.setattr(ci, "locked", LOCKED)
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))   # each repository is its own common dir
    other = hosted_repo / "other"
    other.mkdir()
    (other / ci.POLICY).write_text((hosted_repo / ci.POLICY).read_text(encoding="utf-8"), encoding="utf-8")
    beside = []

    def judge(repo, command, env, halt, timeout):
        if repo == hosted_repo:   # while the first repository's final run is under way
            beside.append(ci.final(other, "main", judge=judge)["backend"])
            with pytest.raises(ci.Pending, match="중복 실행하지"):
                ci.final(hosted_repo, "main", local_command="other-check", judge=lambda *_: pytest.fail("Overlapping local run"))
        return {"ok": True, "head": HEAD}

    assert ci.final(hosted_repo, "main", judge=judge)["backend"] == "local" and beside == ["local"]


def test_direct_whole_suite_stops_before_collecting_or_running_tests():
    env = {k: v for k, v in os.environ.items() if k not in {"WIKI_FINAL_RUN", "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT"}}
    env["PYTHONUTF8"] = "1"
    result = subprocess.run([sys.executable, "-m", "pytest", "tool", "-n", "0"],
                            cwd=Path(ci.__file__).resolve().parent.parent, env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
    assert result.returncode == 4 and "전체 검사는 최종 검증 담당" in result.stderr
    assert "collected" not in result.stdout


def test_explicit_local_retry_keeps_the_original_failure(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    with pytest.raises(ci.Failure):
        ci.final(hosted_repo, "main", judge=lambda *_: {"ok": False, "reason": "missing browser"})
    proof = ci.final(hosted_repo, "main", retry_reason="Installed the required browser",
                     judge=lambda *_: {"ok": True, "head": HEAD})
    receipt = json.loads(next(hosted_repo.glob("wiki-verification-*.json")).read_text(encoding="utf-8"))
    assert proof["backend"] == "local" and receipt["history"][0]["reason"] == "missing browser"
    assert receipt["retry_reason"] == "Installed the required browser"


@pytest.mark.parametrize("cut", ["incomplete", "running", "failed"])
def test_only_a_persons_continue_runs_an_unfinished_local_final_again(hosted_repo, monkeypatch, cut):
    """Over its time, or left `running` by a dead server, a run proved nothing;
    a failure may have been fixed outside the code (rfg_rag #73). `again`, the
    statuses the loop's continue may run once more, runs only those (#185 round 2)."""

    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))

    def first(*_):
        if cut == "running":
            raise OSError("the server died mid-run")
        return {"ok": False, "code": None if cut == "incomplete" else 1, "reason": "cut"}

    with pytest.raises(ci.Failure if cut == "failed" else (ci.Pending, OSError)):
        ci.final(hosted_repo, "main", judge=first)
    never = lambda *_: pytest.fail("ran again without a person")  # noqa: E731
    with pytest.raises(ci.Failure if cut == "failed" else ci.Pending, match="자동 재실행하지"):
        ci.final(hosted_repo, "main", judge=never, again=tuple({"incomplete", "running", "failed"} - {cut}))
    proof = ci.final(hosted_repo, "main", again=(cut,), judge=lambda *_: {"ok": True, "head": HEAD})
    receipt = json.loads(next(hosted_repo.glob("wiki-verification-*.json")).read_text(encoding="utf-8"))
    assert proof["backend"] == "local" and receipt["history"][0]["status"] == cut and receipt["retry_reason"]


def test_a_continue_after_a_failed_ci_reads_its_rerun_instead_of_refusing(hosted_repo, monkeypatch):
    """#185 round 1: `again` is a local receipt's; a CI one reads the run's current result."""

    run = {"conclusion": "failure"}
    monkeypatch.setattr(ci, "failed_jobs", lambda *_: "")
    monkeypatch.setattr(ci, "latest", lambda *_: completed(**run))
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    with pytest.raises(ci.Failure, match="자동 재실행하지"):
        ci.final(hosted_repo, "main")
    run["conclusion"] = "success"   # rerun on GitHub
    proof = ci.final(hosted_repo, "main", again=("failed",), judge=lambda *_: pytest.fail("CI never runs locally"))
    assert proof["backend"] == "ci" and proof["head"] == HEAD


def test_transport_failure_while_polling_stays_pending(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    rows = iter([completed(status="in_progress", conclusion=""), RuntimeError("network unavailable")])

    def latest(*_):
        row = next(rows)
        if isinstance(row, Exception):
            raise row
        return row

    monkeypatch.setattr(ci, "latest", latest)
    with pytest.raises(ci.Pending, match="로컬로 전환하지"):
        ci.final(hosted_repo, "main", halt=SimpleNamespace(is_set=lambda: False, wait=lambda _: None),
                 judge=lambda *_: pytest.fail("No local fallback"))


def test_workflow_runs_only_requested_candidates_and_refuses_private_jobs():
    import yaml

    root = Path(ci.__file__).resolve().parent.parent
    workflow = yaml.load((root / ".github/workflows/verify.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch", "pull_request"}
    assert "!github.event.repository.private" in workflow["jobs"]["identity"]["if"]
    assert workflow["concurrency"]["cancel-in-progress"] == "true"
    for job in workflow["jobs"].values():
        assert job["steps"][0]["with"]["fetch-depth"] == "0"
    for name in ("python", "web"):
        assert workflow["jobs"][name]["needs"] == "identity"
        assert "self-hosted" not in workflow["jobs"][name]["runs-on"]
    steps = "\n".join(step.get("run", "") for step in workflow["jobs"]["web"]["steps"])
    assert "npm --prefix web run build" in steps and "task_browser.py" in steps


@pytest.fixture(params=[("bin", True), ("cmd", True), ("bin", False), ("custom", True)])
def windows_git_path(tmp_path, monkeypatch, request):
    folder, bundled = request.param
    launcher = tmp_path / "Git" / folder
    launcher.mkdir(parents=True)
    (launcher / "git.exe").touch()
    native = launcher.parent / "mingw64/bin"
    if bundled:
        native.mkdir(parents=True)
        (native / "git.exe").touch()
    path = [str(tmp_path), str(launcher)]
    monkeypatch.setenv("PATH", os.pathsep.join(path))
    if bundled and folder != "custom":
        path.insert(1, str(native))
    return os.pathsep.join(path)


def test_windows_shards_cover_each_module_once_and_propagate_failure(tmp_path, monkeypatch, windows_git_path):
    import yaml

    root = Path(ci.__file__).resolve().parent.parent
    job = yaml.load((root / '.github/workflows/verify.yml').read_text(encoding='utf-8'),
                    Loader=yaml.BaseLoader)['jobs']['python']
    step = next(s for s in job['steps'] if 'PYTEST_SHARD' in s.get('env', {}))
    assert 'windows-shard.py' in (root / step['run']).read_text(encoding='utf-8')
    script = (root / '.github/scripts/windows-shard.py').read_text(encoding='utf-8')
    assert job['strategy']['fail-fast'] == 'false'
    files = ['tool/test_a.py', 'tool/test_b.py', 'tool/nested/c_test.py', 'tool/test_b_test.py']
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.chdir(tmp_path)
    calls = []

    def launch(args, *, env):
        calls.append(args)
        assert env["PATH"] == windows_git_path
        return 1

    monkeypatch.setattr(subprocess, 'call', launch)
    assert step['env']['PYTEST_SHARDS'] == '${{ strategy.job-total }}'
    monkeypatch.setenv('PYTEST_SHARDS', str(len(job['strategy']['matrix']['shard'])))
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    for shard in job['strategy']['matrix']['shard']:
        monkeypatch.setenv('PYTEST_SHARD', shard)
        with pytest.raises(SystemExit) as stopped:
            exec(script, {})
        assert stopped.value.code == 1
    selected = [str(Path(arg).as_posix()) for call in calls for arg in call if arg.endswith('.py')]
    assert sorted(selected) == sorted(files)
    assert all('-u' in call and '-vv' in call and call[call.index('-n') + 1] == '4' for call in calls)
    assert {s['with']['path'] for s in job['steps'] if 'upload-artifact' in s.get('uses', '') and
            '${{ matrix.shard }}' in s['with']['name']} == {'pytest-windows.xml', 'pytest-costs.json'}


def test_frozen_local_contract_never_dispatches_ci(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: pytest.fail("Frozen local contract cannot select CI"))
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    calls = []

    def judge(repo, command, *_):
        calls.append(command)
        return {"ok": True, "head": HEAD}

    proof = ci.final(hosted_repo, "main", local_command="full-check && frozen-check", local_only=True, judge=judge)
    assert proof["backend"] == "local" and calls == ["full-check && frozen-check"]


def test_existing_private_project_without_a_policy_uses_its_adapter(tmp_path, monkeypatch):
    import wiki

    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, ""))
    monkeypatch.setattr(ci, "locked", lambda *_: nullcontext())
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    monkeypatch.setattr(wiki, "slots_for", lambda *_: {"gate_cmd": "legacy-complete-check"})
    commands = []

    def judge(repo, command, *_):
        commands.append(command)
        return {"ok": True, "head": HEAD}

    proof = ci.final(tmp_path, "main", judge=judge)
    assert proof["backend"] == "local" and commands[0].startswith("legacy-complete-check && ")


@pytest.mark.parametrize("jobs,attempt,valid", [([], 1, False),
    ([{"status": "completed", "conclusion": "skipped"}], 1, False),
    ([{"status": "completed", "conclusion": "success"}], 2, False),
    ([{"status": "completed", "conclusion": "success"}], 1, True)])
def test_ci_success_requires_actual_successful_jobs_on_the_same_attempt(tmp_path, monkeypatch, jobs, attempt, valid):
    result = rest_row(completed(attempt=attempt))
    api = SimpleNamespace(request=lambda path: {"jobs": jobs, "total_count": len(jobs)} if "/jobs" in path else result)
    if valid:
        assert ci.attested(api, {"workflow": "verify.yml"}, completed(), HEAD, BASE)["attempt"] == 1
    else:
        with pytest.raises(ci.Pending, match="실제 검사 완료"):
            ci.attested(api, {"workflow": "verify.yml"}, completed(), HEAD, BASE)


def test_a_local_policy_does_not_require_any_ci_fields(tmp_path, monkeypatch):
    (tmp_path / ci.POLICY).write_text('[verification]\nround = "focused-check"\nlocal = "complete-check"\n', encoding="utf-8")
    cfg = ci.policy(tmp_path)
    monkeypatch.setattr(ci, "run", lambda *_: pytest.fail("No CI configuration must not query GitHub"))
    assert ci.backend(tmp_path, cfg) == "local"


def test_corrupt_cached_proof_cannot_pass_or_trigger_another_run(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    ci.final(hosted_repo, "main", judge=lambda *_: {"ok": True, "head": HEAD})
    file = next(hosted_repo.glob("wiki-verification-*.json"))
    record = json.loads(file.read_text(encoding="utf-8"))
    record["proof"]["head"] = "c" * 40
    file.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ci.Pending, match="통과 증거"):
        ci.final(hosted_repo, "main", judge=lambda *_: pytest.fail("A corrupt cache must not rerun"))


def test_a_known_public_repository_with_uncertain_ci_does_not_start_local_work(tmp_path, monkeypatch):
    def run(args, repo):
        if args[1:3] == ["repo", "view"]:
            return '{"visibility": "PUBLIC", "nameWithOwner": "o/r"}'
        raise RuntimeError("HTTP 503")

    monkeypatch.setattr(ci, "run", run)
    with pytest.raises(ci.Pending, match="로컬 전체 검사는 시작하지"):
        ci.backend(tmp_path, {"mode": "auto", "workflow": "verify.yml"})


def test_no_ci_optional_selection_cannot_repeat_an_already_passed_round_check(tmp_path, monkeypatch):
    monkeypatch.setattr(decisions, "registered", lambda *_: {
        "repeat": {"cmd": "focused-check", "about": "Already passed"},
        "new": {"cmd": "another-check", "about": "Additional evidence"}})

    def choose(point, offered, *_a, **_k):
        assert [c["id"] for c in offered()] == ["none", "check:new"]
        return SimpleNamespace(candidate={"id": "none"}, operation="summarize_result", record=None, done=lambda *_a, **_k: None)

    monkeypatch.setattr(decisions, "choose", choose)
    monkeypatch.setattr(decisions, "hosted", lambda *_: None)
    spec = {"repo": "fixture", "id": "one-owner", "done": ["complete-check"], "gate": {"head": HEAD},
            "validation": {"round": {"head": HEAD, "commands": ["focused-check"]}}}
    run = SimpleNamespace(turn=1, halt=None, chat=SimpleNamespace(model=None))
    assert decisions.extra_check(tmp_path, tmp_path, run, spec) == (True, "")


def test_worktree_policy_and_project_local_override_have_separate_owners(tmp_path, monkeypatch):
    project, worktree = tmp_path / "project", tmp_path / "worktree"
    for root, mode, command in ((project, "auto", "old"), (worktree, "local", "reviewed")):
        root.mkdir()
        (root / ci.POLICY).write_text(
            f'[verification]\nmode = "{mode}"\nround = "{command}-round"\nlocal = "{command}-full"\n', encoding="utf-8")
    override = project / ".wiki" / ci.POLICY
    override.parent.mkdir()
    override.write_text('[verification]\nmode = "auto"\n', encoding="utf-8")
    (worktree / ".wiki").mkdir()
    (worktree / ".wiki" / ci.POLICY).write_text('[verification]\nmode = "local"\n', encoding="utf-8")
    cfg = ci.policy(worktree, project=project)
    assert cfg["mode"] == "auto" and cfg["local"] == "reviewed-full"
    monkeypatch.setattr(specs, "merge_base", lambda *_: BASE)
    spec = {"worktree": str(worktree), "done": ["legacy-full"]}
    assert specs.local_required(project, spec) == "reviewed-full"
    assert "reviewed-full" in specs.required(project, spec)
    assert specs.for_round(project, worktree, spec, "main")["commands"] == ["reviewed-round"]
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, ""))
    monkeypatch.setattr(ci, "run", lambda *_: str(worktree))
    commands = []

    def judge(repo, command, *_):
        commands.append(command)
        return {"ok": True, "head": HEAD}

    assert ci.final(worktree, "main", project=project, judge=judge)["backend"] == "local"
    assert commands == ["reviewed-full"]
    (worktree / ci.POLICY).unlink()
    assert ci.policy(worktree, project=project) is None, "A removed policy must not come back from the project"


@pytest.mark.parametrize("move_after_judge", [False, True])
def test_a_head_race_never_leaves_a_reusable_local_pass(hosted_repo, monkeypatch, move_after_judge):
    monkeypatch.setattr(ci, "backend", lambda *_, **kw: "local")
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    if move_after_judge:
        identities = iter([(HEAD, BASE, ""), ("c" * 40, BASE, "")])
        monkeypatch.setattr(ci, "identity", lambda *_: next(identities))
    with pytest.raises(ci.Pending):
        ci.final(hosted_repo, "main", judge=lambda *_: {"ok": True, "head": HEAD if move_after_judge else "c" * 40})
    receipt = json.loads(next(hosted_repo.glob("wiki-verification-*.json")).read_text(encoding="utf-8"))
    assert receipt["status"] == "incomplete" and "proof" not in receipt
    monkeypatch.setattr(ci, "identity", lambda *_: (HEAD, BASE, ""))
    with pytest.raises(ci.Pending, match="자동 재실행하지"):
        ci.final(hosted_repo, "main", judge=lambda *_: pytest.fail("The untested head cannot reuse or rerun"))


def git_in(path, *args):
    return ci.run(["git", *args], path)


def committed(path, name, text):
    (path / name).parent.mkdir(exist_ok=True)
    (path / name).write_text(text, encoding="utf-8")
    git_in(path, "add", name)
    git_in(path, "commit", "-qm", name)
    return git_in(path, "rev-parse", "HEAD")


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    """A local-policy repository whose `final` sees the newest of `heads`; `calls` lists the heads judged."""

    for path in (tmp_path, tmp_path / "dependency"):
        path.mkdir(exist_ok=True)
        git_in(path, "init", "-q", "-b", "main")
        git_in(path, "config", "user.name", "fixture")
        git_in(path, "config", "user.email", "fixture@example.com")
    (tmp_path / ci.POLICY).write_text('[verification]\nmode = "local"\nround = "focused-check"\nlocal = "complete-check"\n',
                                      encoding="utf-8")
    heads, calls = [committed(tmp_path, "code.py", "x = 1\n")], []
    monkeypatch.setattr(ci, "identity", lambda *_: (heads[-1], BASE, ""))
    return SimpleNamespace(heads=heads, calls=calls,
                           judge=lambda *_: calls.append(heads[-1]) or {"ok": True, "head": heads[-1]})


def test_a_local_pass_carries_over_a_commit_of_only_the_wiki_indexes(tmp_path, indexed):
    """ai-generation #60: merge preparation committed one line of `.wiki/corpus.json` and the
    30-minute suite ran again. A pass carries over the indexes; anything else beside them runs."""

    heads, calls, judge = indexed.heads, indexed.calls, indexed.judge
    first = ci.final(tmp_path, "main", judge=judge)
    heads.append(committed(tmp_path, ".wiki/corpus.json", '{"docs": []}\n'))
    carried = ci.final(tmp_path, "main", judge=judge)
    assert calls == [heads[0]] and carried["head"] == heads[1] and carried["carried_from"] == heads[0]
    assert ci.final(tmp_path, "main", dispatch=False, judge=judge) == carried, "the merge's confirm reads the same proof"
    assert {k: v for k, v in carried.items() if k not in ("head", "carried_from")} == \
        {k: v for k, v in first.items() if k != "head"}
    committed(tmp_path, ".wiki/graph.json", "{}\n")
    heads.append(committed(tmp_path, "code.py", "x = 2\n"))
    ci.final(tmp_path, "main", judge=judge)
    assert calls == [heads[0], heads[2]], "a code change beside the indexes runs the gate"


@pytest.mark.parametrize("beside", ["corrupt proof", "ignored submodule"])
def test_a_pass_does_not_carry_a_proof_its_own_head_refuses_or_a_submodule_diff_hides(tmp_path, indexed, beside):
    """PR #266 round 1: a proof bound elsewhere passed once carried; `diff.ignoreSubmodules=all`
    hid a dependency's new commit beside the index."""

    heads, calls, judge = indexed.heads, indexed.calls, indexed.judge
    dependency = tmp_path / "dependency"
    if beside == "ignored submodule":
        committed(dependency, "value.txt", "good\n")
        git_in(tmp_path, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(dependency), "vendor")
        git_in(tmp_path, "commit", "-qm", "vendor")
        git_in(tmp_path, "config", "diff.ignoreSubmodules", "all")
        heads.append(git_in(tmp_path, "rev-parse", "HEAD"))
    ci.final(tmp_path, "main", judge=judge)
    if beside == "corrupt proof":
        receipt = next((tmp_path / ".git").glob("wiki-verification-*.json"))
        record = json.loads(receipt.read_text(encoding="utf-8"))
        receipt.write_text(json.dumps({**record, "proof": {**record["proof"], "head": "f" * 40}}), encoding="utf-8")
    else:
        vendor = tmp_path / "vendor"
        git_in(vendor, "config", "user.name", "fixture")
        git_in(vendor, "config", "user.email", "fixture@example.com")
        committed(vendor, "value.txt", "bad\n")
        git_in(tmp_path, "add", "vendor")
    heads.append(committed(tmp_path, ".wiki/corpus.json", '{"docs": []}\n'))
    proof = ci.final(tmp_path, "main", judge=judge)
    assert calls == [heads[-2], heads[-1]] and "carried_from" not in proof


@pytest.fixture
def diverged_repo(tmp_path):
    def git(*args):
        return ci.run(["git", *args], tmp_path)

    git("init", "-q", "-b", "main")
    git("config", "user.name", "fixture")
    git("config", "user.email", "fixture@example.com")
    git("commit", "-qm", "base", "--allow-empty")
    base = git("rev-parse", "HEAD")
    git("checkout", "-qb", "task")
    git("commit", "-qm", "candidate", "--allow-empty")
    head = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    git("commit", "-qm", "advanced base", "--allow-empty")
    tip = git("rev-parse", "HEAD")
    git("checkout", "-q", "task")
    return tmp_path, head, base, tip


def test_real_base_fetch_failure_is_preparation_without_starting_a_check(diverged_repo, monkeypatch):
    repo, _, _, _ = diverged_repo
    ci.run(["git", "remote", "add", "origin", str(repo / "missing-origin.git")], repo)
    monkeypatch.setattr(ci, "local_result", lambda *_: pytest.fail("No test starts when preparation fails"))
    result = ci.verdict(repo, repo, "main", "complete-check", None)
    assert not result["ok"] and result["pending"] and "missing-origin" in result["reason"]


def test_label_bootstrap_normalizes_an_advanced_base_tip_to_the_reviewed_merge_base(diverged_repo, monkeypatch):
    import yaml

    repo, head, base, tip = diverged_repo
    root = Path(ci.__file__).resolve().parent.parent
    workflow = yaml.load((root / ".github/workflows/verify.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    script = workflow["jobs"]["identity"]["steps"][1]["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    env = {**os.environ, "EXPECTED_HEAD": head, "EXPECTED_BASE": tip, "EVENT_NAME": "pull_request", "DISPATCH_HEAD": head}
    result = subprocess.run([sys.executable, "-c", script], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert f"merge base: {base}" in result.stdout and base != tip
    row = completed(headSha=head, displayTitle=f"Final {head} {tip}")
    assert ci.latest(repo, listing(row), head, base) == row


@pytest.mark.parametrize("bad_first", [True, False])
def test_a_malformed_prior_ci_run_cannot_hide_valid_evidence(diverged_repo, monkeypatch, bad_first):
    repo, head, base, _ = diverged_repo
    valid = completed(headSha=head, displayTitle=f"Final {head} {base}")
    invalid = completed(databaseId=11, headSha=head, displayTitle=f"Final {head} {'0' * 40}", conclusion="failure")
    rows = [invalid, valid] if bad_first else [valid, invalid]
    assert ci.latest(repo, listing(*rows), head, base) == valid


@pytest.mark.parametrize("event,action,label,shares_final", [
    ("workflow_dispatch", "", "", True), ("pull_request", "synchronize", "", True),
    ("pull_request", "labeled", "ci-final", True), ("pull_request", "labeled", "bug", False),
    ("pull_request", "opened", "", False), ("pull_request", "reopened", "", False)])
def test_only_requests_and_new_commits_can_cancel_a_final_run(event, action, label, shares_final):
    import yaml

    root = Path(ci.__file__).resolve().parent.parent
    workflow = yaml.load((root / ".github/workflows/verify.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    expression = workflow["concurrency"]["group"].split("${{", 1)[1].rsplit("}}", 1)[0]
    context = SimpleNamespace(event_name=event, head_ref="task" if event == "pull_request" else "", ref_name="task",
        run_id=42, event=SimpleNamespace(action=action, label=SimpleNamespace(name=label)))
    group = eval(expression.strip().replace("&&", " and ").replace("||", " or "),
                 {"__builtins__": {}, "github": context, "format": lambda text, value: text.format(value)})
    assert (group == "task") == shares_final


def response(status, value=None, **headers):
    fields = ci.http.client.HTTPMessage()
    for name, field in headers.items():
        fields[name] = field
    return SimpleNamespace(status=status, headers=fields, read=lambda: json.dumps(value).encode())


@pytest.fixture
def connections(monkeypatch):
    monkeypatch.setattr(ci, "getproxies", lambda: {})
    monkeypatch.setattr(ci, "proxy_bypass", lambda _: False)
    monkeypatch.setattr(ci.ssl, "create_default_context", lambda: None)
    factory = Mock(side_effect=lambda *a, **kw: Mock())
    clients = []

    def connect(*args, **kwargs):
        client = factory(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(ci.http.client, "HTTPSConnection", connect)
    return clients, factory


def test_actions_rest_etag_jobs_and_retry(tmp_path, monkeypatch, connections):
    monkeypatch.setenv("GH_TOKEN", "test")
    monkeypatch.setattr(ci, "run", lambda *_: pytest.fail("started subprocess"))
    job = {"status": "completed", "conclusion": "success"}
    responses = iter([ConnectionRefusedError("proxy refused"), response(502),
                      response(429, **{"Retry-After": "45"}),
                      response(200, {"workflow_runs": [rest_row(completed())]}, ETag='"same"'),
                      response(304), TimeoutError(), response(200, rest_row(completed())),
                      response(200, {"total_count": 101, "jobs": [job] * 100}),
                      response(200, {"total_count": 101, "jobs": [job]})])
    clients, factory = connections
    factory.side_effect = lambda *a, **kw: Mock(getresponse=Mock(side_effect=responses))
    api = ci.Actions(tmp_path, {"owner": "o/r", "workflow": "verify.yml", "workflow_id": 42})
    waits = []
    halt = SimpleNamespace(is_set=lambda: False, wait=waits.append)
    deadline = ci.time.monotonic() + 600
    row = ci.read_ci(lambda: ci.latest(tmp_path, api, HEAD, BASE), True, deadline, halt)
    assert row == ci.latest(tmp_path, api, HEAD, BASE) == completed()
    proof = ci.read_ci(lambda: ci.attested(api, api.cfg, row, HEAD, BASE), True, deadline, halt)
    api.close()
    assert proof["run_id"] == 10 and waits[2] == 45 and len(waits) == 4
    assert len(clients) == 3 and all(client.close.called for client in clients)
    requests = [call for client in clients for call in client.request.call_args_list]
    assert requests[4].kwargs["headers"]["If-None-Match"] == '"same"'
    assert requests[0].args == ("GET", f"/repos/o/r/actions/workflows/42/runs?head_sha={HEAD}&per_page=100&exclude_pull_requests=true")
    assert requests[-1].args[1].endswith("page=2")


@pytest.mark.parametrize("error", [ci.http.client.RemoteDisconnected(), ci.http.client.BadStatusLine("stale")])
def test_reconnect_only_reads_and_never_send_conditional_post(tmp_path, monkeypatch, connections, error):
    monkeypatch.setenv("GH_TOKEN", "test")
    clients, factory = connections
    results = iter([response(200, {}, ETag="v1"), error, response(304), error])
    factory.side_effect = lambda *a, **kw: Mock(getresponse=Mock(side_effect=results))
    api = ci.Actions(tmp_path, {"owner": "o/r"})
    assert api.request("runs") == api.request("runs") == {}
    with pytest.raises(ci.Transient):
        api.request("runs", {"ref": "topic"})
    assert len(clients) == 2 and all(client.close.called for client in clients)
    sent = clients[-1].request.call_args
    assert sent.args[0] == "POST" and "If-None-Match" not in sent.kwargs["headers"]
    assert json.loads(sent.kwargs["body"]) == {"ref": "topic"}


def test_proxy_credentials_are_only_sent_on_connect(monkeypatch, connections):
    clients, factory = connections
    monkeypatch.setattr(ci, "getproxies", lambda: {"https": "http://u:p%40@localhost:3456"})
    client = ci.connection()
    assert factory.call_args.args == ("localhost", 3456)
    client.set_tunnel.assert_called_once_with("api.github.com", 443, headers={"Proxy-Authorization": "Basic dTpwQA=="})
    monkeypatch.setattr(ci, "getproxies", lambda: {"all": "socks5://localhost:1234"})
    with pytest.raises(ci.Pending, match="HTTP CONNECT"):
        ci.connection()
    monkeypatch.setattr(ci, "proxy_bypass", lambda host: host == "api.github.com")
    ci.connection()
    assert factory.call_args.args == ("api.github.com",) and not clients[-1].set_tunnel.called


@pytest.mark.parametrize("status", [401, 403, 404, 422])
def test_only_unauthorized_refreshes_once_before_refusal(tmp_path, monkeypatch, status, connections):
    monkeypatch.setenv("GH_TOKEN", "expired")
    token = Mock(return_value="fresh")
    monkeypatch.setattr(ci, "run", token)
    clients, factory = connections
    factory.side_effect = lambda *a, **kw: Mock(getresponse=Mock(return_value=response(status)))
    api = ci.Actions(tmp_path, {"owner": "o/r"})
    with pytest.raises(ci.Refused, match=f"HTTP {status}"):
        api.request("workflows/42/dispatches", {"ref": "topic"})
    assert token.call_count == (1 if status == 401 else 0)
    assert clients[0].request.call_count == (2 if status == 401 else 1)
    if status == 401:
        token.assert_called_once_with(["gh", "auth", "token"], tmp_path)
        assert clients[0].request.call_args.kwargs["headers"]["Authorization"] == "Bearer fresh"


@pytest.mark.parametrize("origin", ["https://github.com/o/r.git", "git@github.com:o/r.git", "ssh://git@github.com/o/r"])
def test_old_receipt_uses_origin_once(tmp_path, monkeypatch, origin, connections):
    monkeypatch.setenv("GH_TOKEN", "test")
    git = Mock(return_value=origin)
    monkeypatch.setattr(ci, "run", git)
    clients, factory = connections
    factory.side_effect = lambda *a, **kw: Mock(getresponse=Mock(return_value=response(200, {"workflow_runs": []})))
    api = ci.Actions(tmp_path, {"workflow": "verify.yml"})
    for _ in range(2):
        assert ci.latest(tmp_path, api, HEAD, BASE) is None
    git.assert_called_once_with(["git", "remote", "get-url", "origin"], tmp_path)
    assert clients[0].request.call_args.args[1].startswith("/repos/o/r/actions/workflows/verify.yml/")


def test_nonstandard_origin_retries_gh_and_token(tmp_path, monkeypatch, connections):
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    run = Mock(side_effect=["git@alias:o/r", RuntimeError("proxyconnect tcp: refused"),
                            "git@alias:o/r", '{"nameWithOwner":"o/r"}', RuntimeError("HTTP 502"), "token"])
    monkeypatch.setattr(ci, "run", run)
    _, factory = connections
    factory.side_effect = lambda *a, **kw: Mock(getresponse=Mock(return_value=response(200, {})))
    api = ci.Actions(tmp_path, {})
    waits = []
    halt = SimpleNamespace(is_set=lambda: False, wait=waits.append)
    assert ci.read_ci(lambda: api.request("runs"), True, ci.time.monotonic() + 60, halt) == {}
    assert [call.args[0][1] for call in run.call_args_list] == ["remote", "repo", "remote", "repo", "auth", "auth"]
    assert len(waits) == 2


@pytest.mark.parametrize("error", [FileNotFoundError(), RuntimeError("not a git repository"),
    RuntimeError("none of the git remotes"), RuntimeError("Could not resolve to a Repository"), RuntimeError("HTTP 404")])
def test_unconfigured_backend_keeps_local_owner(tmp_path, monkeypatch, error):
    monkeypatch.setattr(ci, "run", Mock(side_effect=error))
    assert ci.backend(tmp_path, {"mode": "auto", "workflow": "verify.yml"}) == "local"


def test_github_outage_exhausts_discovery_retries_without_local(tmp_path, monkeypatch):
    run = Mock(side_effect=[RuntimeError("proxyconnect tcp: refused"), subprocess.TimeoutExpired("gh", 60),
                            RuntimeError("HTTP 503: upstream HTTP 404")])
    monkeypatch.setattr(ci, "run", run)
    monkeypatch.setattr(ci.threading.Event, "wait", lambda *_: False)
    with pytest.raises(ci.Pending, match="HTTP 503"):
        ci.backend(tmp_path, {"mode": "auto", "workflow": "verify.yml"})
    assert run.call_count == 3


def test_legacy_receipt_lookup_exhaustion_is_pending(hosted_repo, monkeypatch):
    dispatching(monkeypatch, lambda _: TimeoutError())
    with pytest.raises(ci.Pending):
        ci.final(hosted_repo, "main")
    monkeypatch.setattr(ci, "triggers", lambda _: {"push"})
    monkeypatch.setattr(ci, "CI_TRANSPORT_GRACE_SECONDS", 0)
    monkeypatch.setattr(ci, "latest", Mock(side_effect=ci.Transient("proxy refused")))
    with pytest.raises(ci.Pending, match="로컬로 전환하지 않습니다"):
        ci.final(hosted_repo, "main", judge=lambda *_: pytest.fail("local fallback"))


def test_timeout_after_post_finds_existing_run(hosted_repo, monkeypatch):
    dispatches = dispatching(monkeypatch, lambda _: TimeoutError())
    monkeypatch.setattr(ci, "CI_DISPATCH_CONFIRM_SECONDS", 180)
    rows = iter([None, None, completed()])
    monkeypatch.setattr(ci, "latest", lambda *_: next(rows))
    halt = SimpleNamespace(is_set=lambda: False, wait=lambda _: None)
    assert ci.final(hosted_repo, "main", halt=halt)["run_id"] == 10
    assert len(dispatches) == 1


def test_transport_grace_never_falls_back(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "CI_TRANSPORT_GRACE_SECONDS", 0)
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    monkeypatch.setattr(ci, "latest", lambda *_: (_ for _ in ()).throw(ConnectionRefusedError()))
    with pytest.raises(ci.Pending, match="로컬로 전환하지"):
        ci.final(hosted_repo, "main", judge=lambda *_: pytest.fail("local fallback"))


def test_confirm_retries_read_once(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "run", lambda args, repo: str(repo))
    rows = iter([completed(), subprocess.TimeoutExpired("read", 30), completed()])

    def latest(*args):
        row = next(rows)
        if isinstance(row, Exception):
            raise row
        return row

    monkeypatch.setattr(ci, "latest", latest)
    proof = ci.final(hosted_repo, "main")
    ci.confirm(hosted_repo, hosted_repo, "main", "complete-check", proof)


@pytest.mark.parametrize("failure", [RuntimeError("not logged in"), FileNotFoundError(), ci.Transient("timeout"),
                                     subprocess.TimeoutExpired("gh", 1), "", "expired"])
def test_dispatch_401_refresh_failure_retires_receipt(monkeypatch, tmp_path, failure):
    monkeypatch.setenv("GH_TOKEN", "expired")
    api = ci.Actions(tmp_path, {"owner": "o/r", "workflow": "verify.yml"})
    exchange = Mock(return_value=(response(401), b""))
    monkeypatch.setattr(api, "exchange", exchange)
    monkeypatch.setattr(ci, "run", Mock(side_effect=["topic", HEAD, failure]))
    receipt = tmp_path / "request.json"
    with pytest.raises(ci.Refused, match="HTTP 401"):
        ci.submit(tmp_path, api, HEAD, BASE, {}, receipt, ci.threading.Event(), ci.time.monotonic() + 60)
    assert exchange.call_count == 1 and not receipt.exists()


@pytest.mark.parametrize("status", [429, 403])
@pytest.mark.parametrize("value,reset,expected", [
    ("soon", "bad", 0), ("-5", "0", 0), ("60.5", "bad", 60.5), ("²", "bad", 0),
    (" Wed, 99 Mar 2023 00:00:00 GMT ", "0", 0), ("", "bad", 0), (" ", "115", 15),
    ("", "inf", 0), ("", "NaN", 0), (" 10 ", "bad", 10),
])
def test_invalid_rate_limit_headers_stay_transient(tmp_path, monkeypatch, status, value, reset, expected):
    monkeypatch.setenv("GH_TOKEN", "test")
    monkeypatch.setattr(ci, "time", SimpleNamespace(time=lambda: 100))
    api = ci.Actions(tmp_path, {"owner": "o/r"})
    reply = response(status, **{"Retry-After": value, "X-RateLimit-Reset": reset, "X-RateLimit-Remaining": "0"})
    monkeypatch.setattr(api, "exchange", lambda *_: (reply, b""))
    with pytest.raises(ci.Transient) as caught:
        api.request("runs")
    assert caught.value.delay == expected


def test_retry_does_not_sleep_past_deadline(monkeypatch):
    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=lambda: 0))
    halt = SimpleNamespace(is_set=lambda: False, wait=Mock())
    with pytest.raises(ci.Transient):
        ci.read_ci(Mock(side_effect=ci.Transient("HTTP 429", 60)), True, 60, halt)
    halt.wait.assert_not_called()


@pytest.mark.parametrize("cancelled", [True, False])
def test_discovery_obeys_caller_stop_and_deadline(tmp_path, monkeypatch, cancelled):
    halt = ci.threading.Event()
    if cancelled:
        halt.set()
    run = Mock()
    monkeypatch.setattr(ci, "run", run)
    with pytest.raises(ci.Pending):
        ci.backend(tmp_path, {"mode": "auto", "workflow": "verify.yml"}, halt=halt,
                   deadline=ci.time.monotonic() + 60 if cancelled else 0)
    run.assert_not_called()


def test_preflight_timeout_never_enters_dispatch_confirmation(hosted_repo, monkeypatch):
    monkeypatch.setattr(ci, "CI_DISPATCH_CONFIRM_SECONDS", 180)
    monkeypatch.setattr(ci, "run", Mock(side_effect=[str(hosted_repo), "topic", subprocess.TimeoutExpired("git ls-remote", 120)]))
    latest = Mock(return_value=None)
    monkeypatch.setattr(ci, "latest", latest)
    halt = SimpleNamespace(is_set=lambda: False, wait=Mock())
    result = ci.verdict(hosted_repo, hosted_repo, "main", "", halt)
    assert result["ci_retryable"] and latest.call_count == 1
    halt.wait.assert_not_called()
    assert "requested" not in json.loads(next(hosted_repo.glob("*.json")).read_text(encoding="utf-8"))


@pytest.mark.parametrize("error", [ci.Refused("HTTP 422"), ci.Pending("cancelled"), ci.Pending("missing jobs"),
                                   ci.Pending("already requested")])
def test_permanent_ci_error_does_not_schedule_a_retry(hosted_repo, monkeypatch, error):
    monkeypatch.setattr(ci, "run", lambda *_: str(hosted_repo))
    monkeypatch.setattr(ci, "latest", Mock(side_effect=error))
    result = ci.verdict(hosted_repo, hosted_repo, "main", "", None)
    assert result["pending"] and result["backend"] == "ci" and not result["ci_retryable"]


@pytest.mark.parametrize("failure", [ci.Transient("HTTP 503"), subprocess.TimeoutExpired("git fetch", 120)])
def test_identity_remote_outage_keeps_ci_owner(hosted_repo, monkeypatch, failure):
    monkeypatch.setattr(ci, "identity", Mock(side_effect=failure))
    result = ci.verdict(hosted_repo, hosted_repo, "main", "", None)
    assert result["backend"] == "ci" and result["ci_retryable"] and result["pending"]
    assert not ci.verdict(hosted_repo, hosted_repo, "main", "", None, local_only=True)["ci_retryable"]


def test_identity_ignores_untracked_harvested_bytes_and_refuses_ordinary_untracked(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "verification.toml").write_text('[verification]\nmode = "local"\nround = "ok"\nlocal = "ok"\n', encoding="utf-8")
    git("add", "verification.toml")
    git("commit", "-q", "-m", "base")
    remote = tmp_path.parent / (tmp_path.name + "-remote.git")
    git("init", "--bare", "-q", str(remote))
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "origin", "main")
    base_identity = ci.identity(tmp_path, "main")
    (tmp_path / ".wiki" / "memory").mkdir(parents=True)
    raw = tmp_path / ".wiki" / "memory" / "2026-12-25-next.raw.md"
    raw.write_text("before **PR #22** **PR #23**\n", encoding="utf-8")
    (tmp_path / ".wiki" / "decisions").mkdir(parents=True)
    (tmp_path / ".wiki" / "decisions" / "2026-12-25-001.md").write_text("note\n", encoding="utf-8")
    assert ci.identity(tmp_path, "main") == base_identity
    raw.write_text("after PR #22 PR #23\n", encoding="utf-8")
    assert ci.identity(tmp_path, "main") == base_identity
    (tmp_path / "stray.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="커밋하지 않은 변경"):
        ci.identity(tmp_path, "main")


def test_confirm_raises_proof_mismatch_with_reason_when_command_changes(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "verification.toml").write_text('[verification]\nmode = "local"\nround = "ok"\nlocal = "cmd-a"\n', encoding="utf-8")
    git("add", "verification.toml")
    git("commit", "-q", "-m", "base")
    remote = tmp_path.parent / (tmp_path.name + "-confirm.git")
    git("init", "--bare", "-q", str(remote))
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "origin", "main")
    head = ci.run(["git", "rev-parse", "HEAD"], tmp_path)
    proof = ci.final(tmp_path, "main", judge=lambda repo, cmd, env, halt, timeout: {"ok": True, "head": head, "code": 0})
    with pytest.raises(ci.ProofMismatch, match="검사 명령"):
        ci.confirm(tmp_path, tmp_path, "main", "cmd-b", proof)
    common = Path(ci.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], tmp_path))
    with ci.locked(common / "wiki-verification.lock"):
        with pytest.raises(ci.Pending) as held:
            ci.confirm(tmp_path, tmp_path, "main", "cmd-a", proof)
    assert not isinstance(held.value, ci.ProofMismatch)
