"""Step 4 of the maintenance plan: the problem intake reads main's records, and a problem fix needs `해결됨`."""

import json
import time
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from main import maintenance_intake as intake, verify_main


@pytest.fixture
def main_raw(tmp_path, monkeypatch):
    """Main's `raw/`: one task with an old and a recent turn, and an old and a recent error."""

    raw = tmp_path / "raw"
    now = time.time()
    (raw / "specs" / "budget").mkdir(parents=True)
    tree = tmp_path / "budget-worktrees" / "fix-total"
    spec = {"id": "fix-total", "repo": "budget", "state": "멈춤", "goal": "합계를 고친다", "worktree": str(tree),
            "stopped": {"reason": "게이트 실패"}}
    (raw / "specs" / "budget" / "fix-total.json").write_text(json.dumps(spec), encoding="utf-8")
    (raw / "specs" / "budget" / "zeroed.json").write_text("", encoding="utf-8")
    (raw / "work" / "budget-worktrees").mkdir(parents=True)
    turns = [{"ts": str(now - 7200), "role": "user", "text": "어제 지시"},
             {"ts": str(now - 60), "role": "assistant", "text": "합계가 0으로 나온다", "error": "exit 1"}]
    (raw / "work" / "budget-worktrees" / "fix-total.jsonl").write_text(
        "\n".join(json.dumps(t) for t in turns), encoding="utf-8")
    # errors.jsonl stamps ISO times with their zone, as main writes them; work logs stamp seconds.
    iso = lambda at: datetime.fromtimestamp(at, timezone.utc).isoformat()  # noqa: E731
    errors = [{"ts": iso(now - 7200), "repo": "budget", "spec": "fix-total", "error": "old failure"},
              {"ts": iso(now - 30), "repo": "budget", "spec": "fix-total", "type": "KeyError", "error": "total"},
              {"ts": iso(now - 30), "repo": "other", "error": "not ours"}]
    (raw / "errors.jsonl").write_text("\n".join(json.dumps(e) for e in errors), encoding="utf-8")
    monkeypatch.setattr(intake, "main_raw", lambda: raw)
    return raw


def test_maintenance_stop_is_visible_without_other_run_data(main_raw):
    path = main_raw / "specs/budget/fix-total.json"
    stop = dict(reason="maintenance", target="service", detail="change host" * 1500, server="rev")
    spec = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**spec, "oneshot": {"stopped": stop, "private": "hidden"}}), encoding="utf-8")
    assert intake.listing()["repos"][0]["tasks"][0]["oneshot"] == {"stopped": {**stop, "detail": stop["detail"][:500]}}
    text = intake.context("budget", "fix-total", 60)
    assert all(v in text for v in stop.values()) and "hidden" not in text


def test_the_context_holds_only_the_task_and_the_window(main_raw):
    text = intake.context("budget", "fix-total", 60)

    assert "합계를 고친다" in text and "게이트 실패" in text
    assert "합계가 0으로 나온다" in text and "exit 1" in text
    assert "KeyError: total" in text
    assert "어제 지시" not in text and "old failure" not in text and "not ours" not in text
    assert [t["id"] for t in intake.listing()["repos"][0]["tasks"]] == ["fix-total"], "a zeroed spec is skipped"
    with pytest.raises(HTTPException, match="작업이 없다"):
        intake.context("budget", "../fix-total", 60)


def test_a_problem_fix_merges_only_after_solved_on_that_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_main.channels, "MAINTENANCE", True)
    monkeypatch.setattr(verify_main, "WIKI", tmp_path)
    problem = {"id": "fix-it", "source": {"kind": "problem"}}
    log = tmp_path / "raw" / "verify" / "fix-it.jsonl"
    log.parent.mkdir(parents=True)

    assert "[해결됨]" in verify_main.unverified(problem, "a" * 40)
    log.write_text(json.dumps({"commit": "a" * 40, "verdict": "안 됨"}) + "\n"
                   + json.dumps({"commit": "b" * 40, "verdict": "해결됨"}) + "\n", encoding="utf-8")
    assert "[해결됨]" in verify_main.unverified(problem, "a" * 40), "solved on another commit does not count"
    assert verify_main.unverified(problem, "b" * 40) == ""
    assert verify_main.unverified({"id": "add-it", "source": {"kind": "feature"}}, "a" * 40) == ""
