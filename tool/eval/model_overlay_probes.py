"""Private pytest probes. Only the grader places these in a historical source tree."""

import json
from pathlib import Path
from queue import Empty
import re
import subprocess
from unittest.mock import patch

import pytest


@pytest.mark.parametrize("signal", ["silence", "keep_alive", "rate_limit_event", "requesting", "placeholder"])
def test_pr102(tmp_path, signal):
    from agent import ChatSession, chat_session

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    session = ChatSession(tmp_path, write=True)
    session.session_id, session._open = "fake", True
    frames = [
        {"type": "system", "subtype": "task_started", "task_id": "a", "is_backgrounded": True},
        {"type": "system", "subtype": "task_notification", "task_id": "a", "status": "completed"},
        {"type": "result", "origin": {"kind": "human"}, "result": "first"},
    ]
    followup = signal in ("requesting", "placeholder")
    if followup:
        marker = {"type": "system", "subtype": "status", "status": "requesting"}
        if signal == "placeholder":
            marker = {"type": "result", "origin": {"kind": "task-notification"}, "num_turns": 0}
        frames.extend([marker, {"type": "result", "origin": {"kind": "task-notification"}, "result": "last"}])
    elif signal != "silence":
        frames.append({"type": signal})
    waits = []

    def read(timeout):
        waits.append(timeout)
        if not frames:
            raise Empty
        return frames.pop(0)

    with patch.object(session, "close") as close, patch.object(session._events, "get", read):
        events = list(session._drain())
    assert [e.text for e in events if e.kind == "done"] == ["last" if followup else "first"]
    assert waits[3] == 30 and waits[-1] == (chat_session.TURN_TIMEOUT if followup else 30)
    if not followup:
        close.assert_called_once()


def check_example(text):
    from main import refactor, specs

    examples = []
    for start in re.finditer(r"\{", text):
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start.start():])
        except ValueError:
            continue
        if isinstance(value, dict) and "question" in value and "options" in value:
            examples.append(value)
    assert examples and all(item["label"] and item["note"] for item in examples[0]["options"])
    fence = chr(96) * 3
    parsed = refactor.fenced("refactor-scope", f"{fence}refactor-scope\n{json.dumps(examples[0])}\n{fence}")
    specs._shape("choices", parsed)


@pytest.mark.parametrize("part", ["example", "protocol", "wrapper", "reason", "verbatim"])
def test_pr227(part):
    from main import refactor

    goal = 'Keep "fast" and {safe} together'
    text = refactor.purpose({"goal": goal, "done": ["preserve results"], "out": ["unrelated rewrites"]})
    lower = text.lower()
    if part == "verbatim":
        assert all(value in text for value in (goal, "preserve results", "unrelated rewrites"))
    elif part == "protocol":
        assert "refactor-scope" in text and "json" in lower and ("fenc" in lower or "\x60\x60\x60" in text)
        assert re.search(r"stop|halt", lower) and re.search(r"(?:no|before|avoid|without|never|not).*edit", lower, re.S)
    elif part == "wrapper":
        assert re.search(r'"questions"\s*:\s*\[', text)
    elif part == "reason":
        assert re.search(r"(reason|why).{0,90}question|question.{0,90}(reason|why)", lower, re.S)
    else:
        check_example(text)


@pytest.mark.parametrize("route", ["direct", "recursive", "listing", "fallback", "selected"])
def test_pr68(tmp_path, monkeypatch, route):
    import corpus
    from search import sources

    files = ["README.md", "raw/visible.md", "raw/improvement/a/one.md", "raw/improvement/b/two.md"]
    own, visible, a, _ = paths = [tmp_path / name for name in files]
    for path in paths:
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("# doc", encoding="utf-8")
    if route == "direct":
        assert corpus.walk(tmp_path, [files[2], files[0], files[0]]) == [own]
    elif route == "recursive":
        assert corpus.walk(tmp_path, [".", "raw", files[0]]) == [own, visible]
    else:
        def listed(*args, **kwargs):
            if route != "listing":
                raise OSError("offline")
            return subprocess.CompletedProcess(args, 0, ("\0".join(files) + "\0").encode())

        monkeypatch.setattr(sources.subprocess, "run", listed)
        if route == "selected":
            assert sources.listing(tmp_path, a.parent) == [a]
        else:
            expected = [own, visible] if route == "listing" else sorted([own, visible])
            assert sources.listing(tmp_path, tmp_path) == expected


@pytest.mark.parametrize("case", ["name", "ignored", "untracked", "tracked", "offline"])
def test_pr177(tmp_path, monkeypatch, case):
    import repo_graph

    root = tmp_path / "origin project"
    folder = root / ".wiki" / "decisions"
    folder.mkdir(parents=True)
    (folder.parent / "corpus.json").write_text('{"docs": []}', encoding="utf-8")
    (folder / "public.md").write_text("# visible", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    (root / ".gitignore").write_text("private.md\npublic.md\n", encoding="utf-8")
    (folder / "private.md").write_text("# local", encoding="utf-8")
    if case == "name":
        other = tmp_path / "branch"
        git("worktree", "add", "-q", "--detach", str(other))
        assert repo_graph.build(other)["repo"] == root.name
    elif case == "offline":
        def unavailable(*args, **kwargs):
            raise OSError("no Git")
        monkeypatch.setattr(subprocess, "run", unavailable)
        graph = repo_graph.build(root)
        assert graph["repo"] == root.name and graph["counts"]["decisions"] == 2
    elif case == "ignored":
        assert repo_graph.build(root)["counts"]["decisions"] == 1
    else:
        expected = ["public"]
        if case == "untracked":
            (folder / "second.md").write_text("# visible", encoding="utf-8")
            expected.append("second")
        assert [Path(row["id"]).name for row in repo_graph.decisions_of(root)] == expected
