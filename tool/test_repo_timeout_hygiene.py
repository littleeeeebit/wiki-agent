"""Protect latency outcomes and distinguish healthy progress from host inactivity."""

import json
import os
import re
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import doc_lint
import lint
import markdown_emphasis
import shell_lint
from main import loop, oneshot, oneshot_critic, oneshot_desktop_look as desktop, oneshot_front as front
from main import oneshot_repin_critic as repin, oneshot_sla_timeout as sla, planning, refactor, specs, ui_improve
from oneshot_fixtures import git, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_desktop_look import Desk
from test_oneshot_spec import world  # noqa: F401
from test_planning import OUTLINE, OVERVIEW_MD, SOURCE, stage_md
from wiki import WIKI, front_matter, hub_pages

RULE = "craft/separate-sla-from-request-timeout.md"
PLAN = "docs/plans/oneshot/33-repo-wide-sla-timeout-and-activity-hygiene.md"
TARGET = {"id": "R1", "text": "응답 시간 900 ms 이내"}


def test_craft_sla_timeout_rule_exists_and_is_indexed_cleanly():
    text = (WIKI / RULE).read_text(encoding="utf-8")
    meta, body = front_matter(text, strict=True)
    assert (meta["scope"], meta["severity"], meta["repeat"]) == ("craft", "landmine", "rule")
    assert meta["links"] == ["measure-after-the-last-change", "diagnose-from-what-ran"]
    for term in ("시간 초과", "SLA", "지연", "응답 시간", "timeout", "마감", "AbortSignal", "httpx.Timeout"):
        assert any(re.search(pattern, term, re.I) for pattern in meta["triggers"])
    assert "elapsed_ms <= target" in body and "TimeoutError" in body and "supersedes" in body
    assert f"({RULE})" in (WIKI / "index.md").read_text(encoding="utf-8")
    assert not markdown_emphasis.findings(text)
    assert not list(shell_lint.instructions(text))


@pytest.mark.parametrize("section,cutoff", [("Contracts", "900 ms 요청 타임아웃"), ("Errors", "0.9초 타임아웃"),
                                            ("Tests", "assert timeout=0.9"), ("Contracts", "~~~py\nget(timeout=0.8)\n~~~")])
def test_plan_sla_timeout_problems_rejects_unrequested_sla_cutoff_same_and_cross_unit(tmp_path, monkeypatch, section, cutoff):
    root = "docs/plans/example"
    outline = {**OUTLINE, "requirements": [TARGET, OUTLINE["requirements"][1]]}
    monkeypatch.setattr(planning, "drafts", lambda *_: tmp_path / "drafts")
    write(tmp_path, "a.txt", "source")
    heading = f"## {section}\n\n"
    files = [("0-overview.md", OVERVIEW_MD, ["R1", "R2"]),
             ("1-entry.md", stage_md("R1").replace(heading, f"{heading}{cutoff}\n\n"), ["R1"]),
             ("2-publish.md", stage_md("R2"), ["R2"])]
    manifest = [planning.drafted("budget", "id", {"path": f"{root}/{name}", "content": body,
                "requirement_ids": reqs, "source_ids": ["S1"]}) for name, body, reqs in files]
    plan = {"input": {}, "artifact_root": root, "outline": outline, "artifact_manifest": manifest,
            "source_manifest": [{**SOURCE, "kind": "web"}], "limits": {"seconds": 120, "calls": 5, "tokens": 5000}}
    args = ("budget", "id", {"goal": "Show a response", "planning": plan}, tmp_path)
    (path, problem), = planning.problems(*args)
    assert path == f"{root}/1-entry.md" and "SLA" in problem and "elapsed_ms" in problem
    args[2]["goal"] = "Add a 900 ms request timeout with fallback"
    assert planning.problems(*args) == []


def test_plan_sla_timeout_problems_allows_four_safe_patterns():
    text = ("## Contracts\n요청 타임아웃 없이 900 ms 이내 실측. Without a request timeout log 0.9s.\n\n"
            "Never use this cutoff:\n~~~python\nget(url, timeout=0.9)\n~~~\n"
            "## Errors\n네트워크·타임아웃 오류 시 오류 로그를 기록한다. On upstream timeout, log and retry.\n"
            "## Tests\n800 ms 시효가 지나면 발화만 폐기하고 elapsed_ms를 기록한다.\n"
            "## Rollback\nRemove the old timeout=0.9")
    check = sla.plan_sla_timeout_problems
    assert check("", [TARGET], [("stage.md", text)]) == []
    for negated in ("A 900 ms SLA is not a request timeout", "900 ms는 목표이며 요청 타임아웃이 아니다",
                    "타임아웃을 0.9초로 두지 않는다", "900 ms 이내 요청 처리에 타임아웃이 필요 없다",
                    "without a fixed 900 ms request timeout"):
        assert not sla.owner_requested_timeout([{"text": negated}])
        assert check("", [TARGET], [("stage.md", "## Contracts\n" + negated)]) == []
        assert check("", [TARGET], [("stage.md", "## Contracts\n" + negated + ". Set timeout=0.9.")])
    assert check("8초 타임아웃을 두고 폴백", [], [("stage.md", "## Contracts\nrequest timeout 8 s")]) == []
    assert check("within 0.9 s", [], [("stage.md", text + "\n## Errors\nSet a request\ntimeout of 900 ms.")])
    assert check("without a timeout respond within 900 ms", [], [("stage.md", "## Tests\ntimeout=0.9")])
    assert check("", [TARGET], [("stage.md", "## Errors\nIf no data is available set timeout=0.9")])


def test_pr_sla_timeout_advisory_flags_production_diff_and_skips_tests_and_owner_timeouts(world):  # noqa: F811
    base = git(world, "rev-parse", "HEAD")
    write(world, "app/client.ts", "fetch(url, {signal: AbortSignal.timeout(900)})\n")
    write(world, "tests/helper.py", "request(timeout=0.9)\n")
    git(world, "add", "app/client.ts", "tests/helper.py")
    git(world, "commit", "-m", "request")
    head = git(world, "rev-parse", "HEAD")
    advise = sla.pr_sla_timeout_advisory
    for source in ({"goal": "reply within 0.9초"}, {"done": ["response within 900 ms"]},
                   {"planning": {"outline": {"requirements": [TARGET]}}}):
        result = advise(world, base, head, source)
        assert "app/client.ts:1" in result and "P1" in result and "helper.py" not in result
    assert not advise(world, base, head, {"goal": "Require a 900 ms request timeout"})
    assert not advise(world, "missing", head, {"goal": "within 900 ms"})
    spec = {"pr": {"number": 1}, "goal": "respond within 900 ms", "done": ["real service"]}
    with patch.object(specs, "sh", return_value=subprocess.CompletedProcess([], 0, "")):
        for profile in ("code", "mixed", "plan"):
            text = loop.instruction(spec, world, 1, head, "main", True, profile, base)
            assert ("app/client.ts:1" in text) == (profile != "plan")
            assert "tests/helper.py" not in text


def test_desktop_look_launches_extends_deadline_on_screen_progress_and_stops_on_inactivity(tmp_path, monkeypatch):
    now = 0

    def capture(*args, **kwargs):
        nonlocal now
        now += 12 * 60
        assert not kwargs["halt"].is_set()
        return {"end": {"clean": True}}

    monkeypatch.setattr(desktop, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setitem(sys.modules, "desktop_driver", SimpleNamespace(drive=capture))
    monkeypatch.setitem(sys.modules, "desktop_session", SimpleNamespace(Refused=RuntimeError, Halted=InterruptedError))
    monkeypatch.setattr(desktop.oneshot_desktop, "altered", lambda build: "")
    desk = Desk(tmp_path)
    build = {"folder": tmp_path, "launch": {"program": "app.exe", "cwd": ".", "args": [], "env": {}}}
    runs = desktop.Launches(desk, build, (1280, 800), desktop.never)
    for state in ("empty", "loading", "full"):
        runs.drive("S1", state, [])
    assert now > desktop.LOOK_SECONDS and runs.last_progress == now and not runs.over()
    now += desktop.LOOK_SECONDS + 1
    assert runs.halt.is_set()
    with pytest.raises(ValueError, match="분 안에"):
        runs.drive("S2", "empty", [])
    assert len(desk.started) == 3


def test_oneshot_front_preview_build_enables_extend_on_activity(tmp_path):
    spec = {"worktree": tmp_path, "oneshot": {"profile": {"device": "galaxy-s21"}}}
    preview = {"command": "flutter test", "files": {}, "screens": {}}
    with patch.object(front, "unpacked"), patch.object(front.oneshot_android, "build_env", return_value={}), \
            patch.object(specs, "gate", return_value=(0, "", "")) as gate:
        front.photographed(spec, "android", preview, tmp_path)
    kwargs = gate.call_args.kwargs
    assert kwargs["timeout"] == kwargs["idle"] == front.PREVIEW_SECONDS
    assert kwargs["extend_on_activity"] is True


@pytest.mark.parametrize("active", [True, False])
def test_ui_improve_detect_extends_on_active_output_and_stops_on_silence(tmp_path, monkeypatch, active):
    now, polls = 0, 0

    def wait(timeout=None):
        nonlocal now, polls
        if timeout is None or timeout >= 1:
            return
        polls += 1
        now += timeout
        if polls == 2:
            os.write(start.call_args.kwargs["stdout"].fileno(), b"[")
        if active and polls == 4:
            os.write(start.call_args.kwargs["stderr"].fileno(), b"scanning")
        if polls == 6:
            os.write(start.call_args.kwargs["stdout"].fileno(), b"]")
            return
        raise subprocess.TimeoutExpired("detect", timeout)

    monkeypatch.setattr(ui_improve, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(ui_improve, "DETECT_SECONDS", 0.25)
    child = SimpleNamespace(wait=wait, returncode=0)
    with patch.object(ui_improve.ui_scan, "engine", return_value=["scan"]), \
            patch.object(ui_improve.subprocess, "Popen", return_value=child) as start, \
            patch.object(ui_improve.process, "contained", return_value=1), \
            patch.object(ui_improve.process, "resumed"), patch.object(ui_improve.process, "terminated") as ended:
        if active:
            assert ui_improve.detected(tmp_path, 12345, 375) == []
            assert now == pytest.approx(0.6)
        else:
            with pytest.raises(refactor.Stop) as stalled:
                ui_improve.detected(tmp_path, 12345, 375)
            assert stalled.value.reason == "detect" and now == pytest.approx(0.45)
        ended.assert_called_once_with(1)


def test_all_non_oneshot_and_frontend_prompts_separate_sla_from_request_timeout():
    for name in ("plan-planner", "plan-reviser", "review-plan", "review-code", "recovery-research",
                 "review-ui-adoption", "work-spec", "next-task", "pr-write", "refactor-run", "refactor-modes"):
        text = " ".join((WIKI / f"tool/prompts/{name}.md").read_text(encoding="utf-8").split())
        assert "SLA" in text and "request timeout" in text, name
        if name.startswith("review-"):
            assert "Raise P1" in text
        if name == "pr-write":
            assert "owner explicitly requested" in text and "p99 of 5.1 s" in text
    for name in ("frontend", "build-front"):
        for kind in ("webapp", "desktop", "android", "kinds"):
            text = oneshot.prompt(name, kind)
            assert all(term in text for term in ("SLA", "request timeout", "AbortSignal.timeout", "AbortController",
                                                 "ViewModel", "Job", "elapsed_ms", "stale")), (name, kind)


def test_protected_timeout_contracts_remain_intact(world):  # noqa: F811
    assert oneshot_critic.TIMEOUT == 30
    assert "Never weaken an approved latency SLA assertion" in oneshot.prompt("repin-critic")
    name = "test_latency.py"
    write(world, name, "def test_latency():\n    assert elapsed_ms <= 900\n")
    git(world, "add", name)
    git(world, "commit", "-m", "latency contract")
    write(world, name, "def test_latency():\n    assert elapsed_ms <= 30000\n")
    context = {"auto_approved": True, "expected_invariants": ["elapsed_ms <= 900"], "approved_proposal": {},
               "requirements": [TARGET], "assumptions": [], "outside": []}
    answer = json.dumps({"verdict": "reject", "reasons": [f"{name}:2 latency ceiling increased"], "risk_notes": []})
    with patch.object(repin, "_ask", return_value=answer) as ask, \
            patch.object(oneshot_critic, "_critic_target", return_value=("fixture", "high")):
        why, _ = repin.check_repin(world, SimpleNamespace(halt=threading.Event()),
                                    {"oneshot": {"auto_repin_context": context}}, "HEAD", [name], [name], specs.sh, oneshot_critic)
    assert "latency ceiling increased" in why
    assert "elapsed_ms <= 30000" in ask.call_args.args[0]["diff"]


def test_doc_lint_and_shell_lint_pass_for_new_craft_and_plan_docs():
    loaded = hub_pages(WIKI)
    errors = []
    lint.page_links(loaded, set(loaded), errors)
    assert not errors
    assert not doc_lint.check(WIKI, loaded, set(loaded))[1]
    for path in (RULE, PLAN, "docs/plans/oneshot/0-overview.md", "index.md"):
        text = (WIKI / path).read_text(encoding="utf-8")
        assert not markdown_emphasis.findings(text), path
        assert all(shell_lint.catalogued(cmd, shell_lint.catalogue(WIKI)) for cmd in shell_lint.instructions(text))
    assert f"({PLAN.split('/')[-1]})" in (WIKI / "docs/plans/oneshot/0-overview.md").read_text(encoding="utf-8")
