"""Unit tests for compact, staleness-aware `.omm/` headers and structural trigger wiring."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent.chat_session import ChatSession
from main import architecture, decisions, handoff, omm_header, query, work


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, encoding="utf-8",
    ).stdout.strip()


def _init_repo(root: Path, *, with_omm: bool = True, with_pipeline: bool = False) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "Test")
    (root / "app.py").write_text("print('hi')\n", encoding="utf-8")
    if with_omm:
        overall = root / ".omm" / "overall-architecture"
        overall.mkdir(parents=True)
        (overall / "description.md").write_text(
            "Sample service handling HTTP routes through app.py.", encoding="utf-8")
        (overall / "diagram.mmd").write_text(
            'graph TD\napp["App\\napp.py"]\nstore["Store\\nstore.py"]\napp -->|"reads"| store\n',
            encoding="utf-8")
        nodes = ["overall-architecture", "overall-architecture/alpha", "overall-architecture/beta",
                 "overall-architecture/gamma"]
        for name, target in (("alpha", "src/alpha.py"), ("beta", "src/beta.py"), ("gamma", "src/gamma.py")):
            sub = overall / name
            sub.mkdir()
            (sub / "description.md").write_text(f"Handles {name} logic in {target}.", encoding="utf-8")
            (sub / "constraint.md").write_text(f"Keep {name} isolated.", encoding="utf-8")
        (root / ".omm" / "analysis.json").write_text(json.dumps(nodes), encoding="utf-8")
    if with_pipeline:
        pipe = root / ".omm" / "pipeline"
        pipe.mkdir(parents=True)
        (pipe / "description.md").write_text("Data ingestion pipeline.", encoding="utf-8")
        (pipe / "diagram.mmd").write_text('graph LR\nin["In"] --> out["Out"]\n', encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial")


def test_absent_omm_returns_short_note(tmp_path):
    repo = tmp_path / "empty"
    _init_repo(repo, with_omm=False)
    header = architecture.summary_header(repo)
    assert "Absent" in header and len(header) < 200


def test_symlink_omm_is_refused(tmp_path):
    repo = tmp_path / "empty"
    _init_repo(repo, with_omm=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "overall-architecture").mkdir()
    (outside / "overall-architecture" / "description.md").write_text("secret", encoding="utf-8")
    link = repo / ".omm"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("The host does not permit symbolic links")
    symlink_header = architecture.summary_header(repo)
    assert "Absent" in symlink_header and "secret" not in symlink_header


def test_summary_header_is_bounded_and_reports_staleness_and_subtrees(tmp_path):
    repo = tmp_path / "repo"
    _init_repo(repo)
    clean = architecture.summary_header(repo)
    assert len(clean) <= omm_header.MAX_HEADER_CHARS
    assert "overall-architecture" in clean
    assert "graph TD" in clean
    assert "Nodes (4):" in clean
    assert "up to date" in clean

    # Modify code after the commit touching .omm.
    (repo / "src").mkdir()
    (repo / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "src" / "beta.py").write_text("y = 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "touch alpha and beta")

    stale = architecture.summary_header(repo, touched=["src/alpha.py", "src/beta.py", "src/gamma.py"])
    assert len(stale) <= omm_header.MAX_HEADER_CHARS
    assert "2 file(s) changed since .omm" in stale
    assert "src/alpha.py" in stale and "src/beta.py" in stale
    assert "overall-architecture/alpha" in stale
    assert "overall-architecture/beta" in stale
    subtrees = stale.split("Matched subtrees:\n", 1)[1]
    assert "- overall-architecture/alpha:" in subtrees
    assert "- overall-architecture/beta:" in subtrees
    assert "- overall-architecture/gamma:" not in subtrees  # capped at 2 matched subtrees


def test_summary_header_clamps_oversized_documents(tmp_path):
    repo = tmp_path / "big"
    _init_repo(repo)
    overall = repo / ".omm" / "overall-architecture"
    (overall / "description.md").write_text("word " * 1000, encoding="utf-8")
    (overall / "diagram.mmd").write_text(
        "graph TD\n" + "\n".join(f'n{i}["Node {i}"] --> n{i + 1}' for i in range(120)), encoding="utf-8")
    nodes = [f"overall-architecture/m{i}" for i in range(150)]
    (repo / ".omm" / "analysis.json").write_text(json.dumps(nodes), encoding="utf-8")
    header = architecture.summary_header(repo)
    assert len(header) <= omm_header.MAX_HEADER_CHARS
    assert "Nodes (150):" in header


def test_pipeline_header_combines_pipeline_and_overall(tmp_path):
    repo = tmp_path / "pipe"
    _init_repo(repo, with_pipeline=True)
    header = omm_header.pipeline_header(repo)
    assert len(header) <= omm_header.MAX_HEADER_CHARS
    assert "overall-architecture" in header
    assert ".omm/pipeline/" in header
    assert "Data ingestion pipeline." in header


def test_turn_one_and_zero_reinjection_on_routine_turns(tmp_path, monkeypatch):
    repo = tmp_path / "chat"
    _init_repo(repo)
    chat = ChatSession(repo, model="sonnet")
    omm_header.mark_due(chat)
    monkeypatch.setattr(query, "session", lambda cid: chat)

    flags1: dict = {}
    sent1 = query._with_omm("next", repo, "first question", flags1, "first question")
    assert omm_header.has_header(sent1) and flags1["said"] == "first question"

    # Routine Turn 2..N: no re-injection.
    for n in (2, 3, 4):
        flags_n: dict = {}
        sent_n = query._with_omm("next", repo, f"turn {n}", flags_n, f"turn {n}")
        assert sent_n == f"turn {n}" and not flags_n

    # Work turn helper obeys the same once-only rule.
    omm_header.mark_due(chat)
    first_work = work._outgoing_text(chat, repo, "do work", None, False)
    second_work = work._outgoing_text(chat, repo, "continue", None, False)
    assert omm_header.has_header(first_work) and second_work == "continue"


def test_compaction_resume_and_model_switch_reanchor_without_mutating_system(tmp_path):
    repo = tmp_path / "reanchor"
    _init_repo(repo)

    # Fresh session with resume id starts due; system prompt never changes.
    resumed = ChatSession(repo, model="sonnet", system="BASE PROMPT", resume="sess-1")
    system_before = resumed.system
    assert resumed._omm_due is True
    assert omm_header.has_header(omm_header.prepend_due(resumed, repo, "after restart"))
    assert omm_header.prepend_due(resumed, repo, "routine next") == "routine next"
    assert resumed.system == system_before

    # Model switch sets _omm_due once without mutating system.
    resumed.reconfigure("opus", None)
    assert resumed._omm_due is True
    assert omm_header.has_header(omm_header.prepend_due(resumed, repo, "after switch"))
    assert omm_header.prepend_due(resumed, repo, "routine after switch") == "routine after switch"
    assert resumed.system == system_before

    # Compaction completed sets _omm_due; steer clears on success or leaves due on failure.
    resumed._events.put({"type": "system", "subtype": "compact_boundary", "compact_metadata": {"pre_tokens": 50000}})
    resumed._events.put({"type": "result", "result": "ok", "usage": {}})
    events = list(resumed._drain())
    assert any(ev.kind == "compaction" and ev.meta.get("phase") == "completed" for ev in events)
    assert resumed._omm_due is True
    assert resumed.system == system_before

    steered: list[str] = []
    resumed.steer = lambda msg: (steered.append(msg), False)[1]  # refuse steer
    assert omm_header.steer_due(resumed, repo) is False
    assert resumed._omm_due is True  # retained for next turn

    resumed.steer = lambda msg: (steered.append(msg), True)[1]  # accept steer
    assert omm_header.steer_due(resumed, repo) is True
    assert resumed._omm_due is False and any(omm_header.has_header(m.split("\n\n", 1)[1]) for m in steered)


def test_escalation_and_fix_turn_inject_header_and_clear_duplicate_due(tmp_path, monkeypatch):
    repo = tmp_path / "esc"
    _init_repo(repo)
    spec = {
        "id": "demo", "repo": "demo", "rev": 1, "base": "main",
        "worktree": str(repo), "goal": "g", "out": [], "done": ["d"],
        "grounds": {}, "decisions": [], "task": {"kind": "feature", "what": "w"},
        "precedence": [], "escalate": [], "review_profile": "code",
    }
    q = handoff.question(spec, {"condition": "c", "conflict": "x", "where": ["src/alpha.py:10"], "tried": "t", "question": "q"})
    assert omm_header.has_header(q)
    assert "overall-architecture/alpha" in q

    chat = ChatSession(repo, model="sonnet")
    omm_header.mark_due(chat)

    class _Pick:
        candidate = {"op": "fix"}
        operation = "fix"

        def done(self, *_args):
            pass

    monkeypatch.setattr(decisions, "choose", lambda *args, **kwargs: _Pick())
    monkeypatch.setattr(decisions, "session_of", lambda _path: chat)
    fix = decisions.fix_turn(
        type("L", (), {"halt": None})(), spec, repo, repo, 1, "abc1234",
        [{"head": "[P1] src/beta.py:2 bad", "file": "src/beta.py"}], [], "fix body",
    )
    assert fix is not None and omm_header.has_header(fix)
    assert "overall-architecture/beta" in fix
    assert chat._omm_due is False  # prevents duplicate injection in work.run_turn


def test_repository_omm_includes_ui_improve_refactor_and_release_nodes():
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / ".omm" / "analysis.json").read_text(encoding="utf-8"))
    diagram = (root / ".omm" / "overall-architecture" / "workflows" / "diagram.mmd").read_text(encoding="utf-8")
    for name in ("ui-improve", "refactor", "release"):
        assert f"overall-architecture/workflows/{name}" in manifest
        assert (root / ".omm" / "overall-architecture" / "workflows" / name / "description.md").is_file()
        assert f'{name}["' in diagram
