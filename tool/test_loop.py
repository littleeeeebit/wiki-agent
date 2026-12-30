"""The review loop: rounds between a read-only review cell and the work cell,
the stops and what `[계속]` does for each, the pull request list and `adopt`,
and `[머지]` through the cleanup.
Both cells are stand-ins. GitHub is a stand-in behind `specs.sh`; git is real,
against a bare origin, so pushes, the squash merge and the lease on deleting
the remote branch all run through git itself."""

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import debt
from agent import chat_session, deepseek, read_tools
from agent.chat_session import Event
from common import worktree_home
from common.indexes import git_dir
from main import channels as chat_channels
from main import app as main_app
from main import loop, specs, work
from main.specs import sh as git_command
from main import maintenance
from main import query as chat
from test_main import _repo, client, copy_project, fixture_run, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_specs import Worker
from workspace import TASK, adopt, create

GATE = "python gate.py"
FINAL = f"{GATE} && {debt.command('main')}"   # these fixtures attach their PRs to main
INTEGRATION_WAIT = 120  # Completion ceiling, not a product performance or timeout contract.


def git(cwd: Path, *args: str) -> str:
    done = git_command(["git", "-C", str(cwd), *args], cwd)
    done.check_returncode()
    return done.stdout.strip()


def write_commit(path: Path, name: str, text: str = "x\n") -> None:
    (path / name).write_text(text, encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", name)


def commit(path: Path, name: str, text: str = "x\n") -> str:
    write_commit(path, name, text)
    return git(path, "rev-parse", "HEAD")


def waited(test, seconds: float = INTEGRATION_WAIT) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return
        time.sleep(0.05)
    raise AssertionError("기다린 일이 오지 않았다")


class Hub:
    """GitHub as `specs.sh` sees it. PRs follow their bare origin branches.
    Reuse successful Git results only for repeated polls of unchanged fixture refs."""

    def __init__(self, origin: Path, scratch: Path):
        self.origin, self.scratch, self.real = origin, scratch, specs.sh
        self.verify_run = specs.verify.run
        self.common = origin.parent / "proj/.git"
        self.polls = {}
        self.prs: dict[int, dict] = {}
        self.calls: list[list[str]] = []
        self.comments: list[tuple[int, str]] = []
        self.merge_as = "merged"   # merged · queued · auto · open
        self.broken = False        # every `gh` fails, as when the network is down

    def open(self, n: int, branch: str, **extra) -> None:
        self.prs[n] = {"branch": branch, "base": "main", "state": "OPEN", "title": f"PR {n}", "body": "",
                       "cross": False, "auto": None, "queue": False, "merged": None, "draft": False, **extra}

    def head(self, n: int) -> str:
        # A push leaves a loose ref: read it rather than start a git per `gh`
        # read. `rev-parse` still answers for one that was packed.
        loose = self.origin / "refs/heads" / self.prs[n]["branch"]
        return loose.read_text(encoding="utf-8").strip() if loose.is_file() else \
            git(self.origin, "rev-parse", f"refs/heads/{self.prs[n]['branch']}")

    def elsewhere(self) -> Path:
        """Another clone of the origin: someone else's machine, or GitHub's."""

        if not self.scratch.exists():
            subprocess.run(["git", "clone", "-q", "-c", "user.email=o@o", "-c", "user.name=o",
                            str(self.origin), str(self.scratch)], check=True)
        else:
            git(self.scratch, "fetch", "-q", "origin")
        return self.scratch

    def push_elsewhere(self, n: int, name: str = "") -> str:
        """Someone else pushes to the pull request's branch."""

        branch = self.prs[n]["branch"]
        git(self.elsewhere(), "checkout", "-q", "-B", branch, f"origin/{branch}")
        sha = commit(self.scratch, name or f"other-{uuid.uuid4().hex[:6]}.txt")
        git(self.scratch, "push", "-q", "origin", branch)
        return sha

    def squash(self, n: int) -> str:
        pr = self.prs[n]
        self.elsewhere()
        git(self.scratch, "checkout", "-q", "-B", pr["base"], f"origin/{pr['base']}")
        git(self.scratch, "merge", "-q", "--squash", f"origin/{pr['branch']}")
        git(self.scratch, "commit", "-qm", f"squash #{n}")
        git(self.scratch, "push", "-q", "origin", pr["base"])
        return git(self.scratch, "rev-parse", "HEAD")

    def full(self, n: int) -> dict:
        pr = self.prs[n]
        return {"number": n, "title": pr["title"], "body": pr["body"], "headRefName": pr["branch"],
                "headRefOid": self.head(n), "baseRefName": pr["base"], "state": pr["state"],
                "mergeCommit": {"oid": pr["merged"]} if pr["merged"] else None, "autoMergeRequest": pr["auto"],
                "isCrossRepository": pr["cross"], "isDraft": pr["draft"], "headRepositoryOwner": {"login": "o"},
                "url": f"https://github.com/o/proj/pull/{n}", "mergedAt": None}

    def poll_key(self, args, cwd):
        """No tags, shallow history or replace refs in this fixture. Packed refs go through Git."""
        directory = git_dir(cwd) if cwd and args[0] == "git" else None
        if not directory or (directory != self.common and directory.parent != self.common / "worktrees"):
            return None
        try:
            # The loop asks about the same commit by ID and by HEAD. Resolve only for the cache key.
            if args[-1] == "HEAD":
                ref = (directory / "HEAD").read_text(encoding="utf-8").strip()
                if not ref.startswith("ref: refs/heads/"):
                    return None
                tip = (self.common / ref.removeprefix("ref: ")).read_bytes().strip()
                if not re.fullmatch(rb"[0-9a-f]{40}", tip):
                    return None
                if args == ["git", "rev-parse", "HEAD"]:
                    return directory, ref, tip
                args = [*args[:-1], tip.decode("ascii")]
            key = directory, tuple(args)
            tracking = self.common / "refs/remotes/origin/main"
            match args:
                case ["git", "rev-parse", "origin/main"]:
                    return key, tracking.read_bytes()
                case ["git", "merge-base", "origin/main", oid] if re.fullmatch("[0-9a-f]{40}", oid):
                    return key, tracking.read_bytes()
                case ["git", "merge-tree", "--write-tree", head, base] if (
                        re.fullmatch("[0-9a-f]{40}", head) and re.fullmatch("[0-9a-f]{40}", base)):
                    # A successful preview already wrote its tree in this disposable repository.
                    return key, (self.common / "config").read_bytes()
                case ["git", "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", a, b] if (
                        re.fullmatch("[0-9a-f]{40}", a) and re.fullmatch("[0-9a-f]{40}", b)):
                    return key
                case ["git", "fetch", "origin", "+refs/heads/main:refs/remotes/origin/main"]:
                    tip = (self.origin / "refs/heads/main").read_bytes()
                    fetched = (directory / "FETCH_HEAD").read_bytes()
                    if tip == tracking.read_bytes() and fetched.startswith(tip.strip() + b"\t"):
                        return key, fetched, (self.common / "config").read_bytes()
        except OSError:
            return None

    def local_git(self, args, cwd, timeout):
        key = self.poll_key(args, cwd)
        if key and (previous := self.polls.get(key)):
            return subprocess.CompletedProcess(args, 0, previous.stdout, previous.stderr)
        result = self.real(args, cwd, timeout, run=fixture_run)
        if not result.returncode and (key or args[:2] == ["git", "fetch"]):
            after = self.poll_key(args, cwd)
            if after and (after == key or args[1] == "fetch"):
                self.polls[after] = result
        return result

    def verification_git(self, args, repo):
        """Share the fixture's successful polls with verification's separate Git runner."""
        if args[:3] == ["git", "fetch", "--quiet"]:
            poll = ["git", "fetch", *args[3:]]
        elif args == ["git", "rev-parse", "HEAD"]:
            poll = args
        else:
            return self.verify_run(args, repo)
        if previous := self.polls.get(self.poll_key(poll, repo)):
            return previous.stdout.strip()
        return self.verify_run(args, repo)

    def __call__(self, args, cwd, timeout=60):
        self.calls.append(args)
        if args[0] != "gh":
            return self.local_git(args, cwd, timeout)
        ok = lambda out="": subprocess.CompletedProcess(args, 0, out, "")  # noqa: E731
        no = lambda err: subprocess.CompletedProcess(args, 1, "", err + "\n")  # noqa: E731
        if self.broken:
            return no("error connecting to api.github.com")
        what = args[1:3]
        if what == ["pr", "view"]:
            fields = args[args.index("--json") + 1].split(",")
            full = self.full(int(args[3]))
            return ok(json.dumps({f: full[f] for f in fields if f in full}))
        if what == ["pr", "list"]:
            return ok(json.dumps([self.full(n) for n, pr in self.prs.items() if pr["state"] == "OPEN"]))
        if what == ["pr", "merge"]:
            n = int(args[3])
            if args[args.index("--match-head-commit") + 1] != self.head(n):
                return no("GraphQL: Head branch was modified. Review and try the merge again.")
            if self.prs[n]["draft"]:
                return no("GraphQL: Pull Request is still a draft (mergePullRequest)")
            if self.merge_as == "merged":
                self.prs[n].update(state="MERGED", merged=self.squash(n))
            elif self.merge_as == "queued":
                self.prs[n]["queue"] = True
            elif self.merge_as == "auto":
                self.prs[n]["auto"] = {"enabledAt": "now"}
            return ok()
        if what == ["pr", "ready"]:
            self.prs[int(args[3])]["draft"] = False
            return ok()
        if what == ["pr", "comment"]:
            self.comments.append((int(args[3]), Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")))
            return ok()
        if what == ["pr", "diff"]:
            return ok(f"diff --git a/x b/x\n+the diff of #{args[3]}\n")
        if what == ["api", "graphql"]:
            n = int(next(a for a in args if a.startswith("n="))[2:])
            return ok(json.dumps({"data": {"repository": {"pullRequest": {"isInMergeQueue": self.prs[n]["queue"]}}}}))
        if what == ["repo", "view"]:
            return ok("main\n")
        return no(f"unknown: {' '.join(args)}")


class Reviewer:
    """A review cell that answers each turn with the next of `replies`. A
    callable reply gets the first line of the round's instruction — what the
    answer's own first line must say — and the turn's text."""

    replies: list = []
    made: list = []

    def __init__(self, path, tools="", system="", model="", effort="", **rest):
        self.path, self.tools, self.model, self.effort, self.rest = Path(path), tools, model, effort, rest
        self.system = system
        self.verification = rest.get("verification")
        self._env = rest.get("env", {})
        self.is_codex, self.session_id, self.alive, self.heard = model.startswith("codex:"), None, True, []
        self.id = uuid.uuid4().hex
        Reviewer.made.append(self)

    def reconfigure(self, model, effort):
        self.model, self.effort = model, effort

    def say(self, text, halt=None):
        self.heard.append(text)
        named = re.search(r"`([^`]+round-\d+\.md)`", text)
        first = Path(named[1]).read_text(encoding="utf-8").splitlines()[0] if named else ""
        reply = Reviewer.replies.pop(0) if Reviewer.replies else allow
        if callable(reply):
            reply = reply(first, text)
        self.session_id = f"review-{id(self)}"
        yield Event("done", reply, {"session_id": self.session_id, "error": False})

    def stop(self, halt):
        pass

    def close(self):
        self.alive = False


def allow(first, _text=""):
    return f"{first}\n새 발견 없음\n머지 허용"


def deny(*findings):
    return lambda first, _text: f"{first}\n" + "\n".join(findings) + "\n머지 불가 — 고칠 것이 있다"


def keep(*kept, korean=None):
    return "고른 것.\n\n```p2-keep\n" + json.dumps(list(kept), ensure_ascii=False) + "\n```" + ("" if korean is None else "\n\n```p2-korean\n" + json.dumps(korean, ensure_ascii=False) + "\n```")


CLEANED = '```test-cleanup\n{"audited": ["test_fix.py"], "removed": []}\n```\n\n'
REPORTED = '```done-report\n[{"item":"python gate.py","pass":true,"evidence":"focused check passed at HEAD"}]\n```'


def fixed(*entries, name=None, broken=False, cleanup=CLEANED):
    """A work cell's reply: a commit, its test cleanup report, and a
    disposition of `(finding, action)`."""

    def reply(path, halt):
        write_commit(path, name or f"fix-{uuid.uuid4().hex[:6]}.txt")
        if broken:
            write_commit(path, "broken")
        items = [{"finding": f, "action": a, "evidence": "ran it"} for f, a in entries]
        return "고쳤다.\n\n" + cleanup + "```disposition\n" + json.dumps(items, ensure_ascii=False) + "\n```"
    return reply


def unbroken(path, halt, cleanup=CLEANED):
    (path / "broken").unlink()
    git(path, "commit", "-qam", "unbreak")
    return cleanup + "게이트를 고쳤다"


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    """The project and its bare origin, built once. Never used in place:
    every test copies it (`world`), so nothing a test does reaches another."""

    top = tmp_path_factory.mktemp("template")
    origin = top / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo = _repo(top)
    # These disposable repositories never grow enough to need Git's per-fetch, commit or push upkeep.
    git(repo, "config", "--local", "maintenance.auto", "false")
    git(origin, "config", "--local", "receive.autoGC", "false")
    (repo / "gate.py").write_text("import os, sys\nsys.exit(1 if os.path.exists('broken') else 0)\n", encoding="utf-8")
    (repo / ".wiki").mkdir()
    (repo / ".wiki/adapter.toml").write_text(f'[slots]\ngate_cmd = "{GATE}"\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "gate")
    git(repo, "remote", "add", "origin", origin.as_posix())   # as written: `world` rewrites it
    git(repo, "push", "-q", "-u", "origin", "main")
    return top


@pytest.fixture
def world(tmp_path, template):
    repo, origin = copy_project(template, tmp_path, "proj")
    hub = Hub(origin, tmp_path / "elsewhere")
    Reviewer.replies, Reviewer.made, Worker.replies, Worker.made = [], [], [], []
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), patch.object(work, "ChatSession", Worker), \
         patch.object(loop, "ChatSession", Reviewer), patch.object(loop, "review_model", lambda: "codex:test"), \
         patch.object(specs, "sh", hub), patch.object(specs.verify, "run", hub.verification_git), \
         patch.object(loop, "REVIEW", tmp_path / "review"), \
         patch.object(loop, "_cells", {}), patch.object(loop, "_loops", {}), patch.object(loop, "_review_runs", {}), \
         patch.object(loop, "_seated", 0):
        loop.store(auto_merge=False)  # Legacy round tests inspect the manual merge boundary.
        loop.store(omm_model="claude-test", omm_effort="")   # a merge refreshes the structure documents
        yield SimpleNamespace(repo=repo, hub=hub, origin=origin, tmp=tmp_path)
        for running in list(loop._loops.values()):
            running.stop()
            running.thread.join(10)
        work.close_all()


def test_disposable_git_round_trip_starts_no_housekeeping(world, monkeypatch):
    trace = world.tmp / "git-events.jsonl"
    monkeypatch.setenv("GIT_TRACE2_EVENT", trace.as_posix())
    head = commit(world.repo, "sample.txt")
    git(world.repo, "push", "-q", "origin", "main")
    with patch.object(subprocess, "run", wraps=subprocess.run) as run:
        specs.sh(["git", "fetch", "-q", "origin"], world.repo).check_returncode()
        tip = specs.sh(["git", "rev-parse", "main"], world.origin)
        tip.check_returncode()
        assert tip.stdout.strip() == head
    if os.name == "nt":
        assert [call.kwargs["creationflags"] for call in run.call_args_list] == [
            subprocess.CREATE_NO_WINDOW, subprocess.DETACHED_PROCESS]
    events = map(json.loads, trace.read_text(encoding="utf-8").splitlines())
    commands = {event["name"] for event in events if event["event"] == "cmd_name"}
    assert {"commit", "push", "fetch"} <= commands
    assert not commands.intersection({"gc", "maintenance"})


def test_git_polls_reuse_only_unchanged_fixture_refs(world):
    path = create(world.repo, "polls", linked=True)
    head = ["git", "rev-parse", "HEAD"]
    tracking = ["git", "rev-parse", "origin/main"]
    base = ["git", "merge-base", "origin/main"]
    fetch = ["git", "fetch", "origin", "+refs/heads/main:refs/remotes/origin/main"]
    quiet = ["git", "fetch", "--quiet", *fetch[2:]]
    initial = git(path, "rev-parse", "HEAD")
    diff = ["git", "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", initial]
    with patch.object(world.hub, "real", wraps=world.hub.real) as run:
        for _ in range(2):
            specs.sh(fetch, path).check_returncode()
            assert specs.sh(head, path).stdout.strip() == initial
        assert run.call_count == 2
        with patch.object(world.hub, "verify_run", wraps=world.hub.verify_run) as verify:
            assert specs.verify.run(head, path) == initial
            assert specs.verify.run(quiet, path) == ""
            verify.assert_not_called()
        for rev in (initial, "HEAD"):
            assert specs.sh(tracking, path).stdout.strip() == initial
            unchanged = specs.sh([*diff, rev], path)
            unchanged.check_returncode()
            assert unchanged.stdout == ""
        assert run.call_count == 4
        local = commit(path, "local.txt")
        assert specs.verify.run(head, path) == local
        assert specs.sh(head, path).stdout.strip() == local
        for rev in ("HEAD", local):
            assert specs.sh([*base, rev], path).stdout.strip() == initial
            assert specs.sh([*diff, rev], path).stdout.strip() == "local.txt"
        assert run.call_count == 7
        git(path, "push", "-q", "origin", "HEAD:main")
        with patch.object(world.hub, "verify_run", wraps=world.hub.verify_run) as verify:
            specs.verify.run(quiet, path)
            verify.assert_called_once_with(quiet, path)
        git(path, "update-ref", "refs/remotes/origin/main", initial)
        specs.sh(fetch, path).check_returncode()
        for rev in (local, "HEAD"):
            assert specs.sh(tracking, path).stdout.strip() == local
            assert specs.sh([*base, rev], path).stdout.strip() == local
            assert specs.sh([*diff, rev], path).stdout.strip() == "local.txt"
        assert run.call_count == 10
        (path / "a.txt").write_text("changed", encoding="utf-8")
        assert set(specs.sh(diff, path).stdout.splitlines()) == {"a.txt", "local.txt"}

        run.reset_mock()
        preview = ["git", "merge-tree", "--write-tree"]
        first = specs.sh([*preview, initial, initial], path)
        first.check_returncode()
        assert specs.sh([*preview, initial, initial], path).stdout == first.stdout and run.call_count == 1
        for pair in ((local, initial), (initial, local)):
            changed = specs.sh([*preview, *pair], path)
            changed.check_returncode()
            assert changed.stdout != first.stdout
        assert run.call_count == 3
        for _ in range(2):
            assert specs.sh([*preview, local, "0" * 40], path).returncode
        assert run.call_count == 5


def pr_spec(w, name: str, n: int, file: str = "", **extra) -> dict:
    """A spec as stage 3 leaves it: the pull request up, its gate passed.
    Its one commit adds `file`, by default `<name>.txt`."""

    # world already owns a fresh main checkout. Avoid rediscovering its root twice per PR.
    assert TASK.fullmatch(name)
    path = worktree_home(w.repo) / name
    git(w.repo, "worktree", "add", "-b", name, str(path))
    (path / (file or name)).parent.mkdir(parents=True, exist_ok=True)
    write_commit(path, file or f"{name}.txt")
    git(path, "push", "-q", "-u", "origin", name)
    w.hub.open(n, name)
    head = w.hub.head(n)
    spec = {"id": name, "repo": "proj", "rev": 1, "goal": f"{name} 의 목표", "out": [], "done": [GATE],
            "cell": {"model": "claude:default", "effort": "", "fast": False},
            "grounds": {"pages": [], "files": [], "rules": []}, "decisions": [],
            "source": {"focus": "next", "turn": 1.0, "plan": None}, "state": f"PR #{n}", "stopped": None,
            "worktree": str(path), "pr": {"number": n, "url": f"https://github.com/o/proj/pull/{n}",
                                          "base": "main", "head": head, "branch": name},
            "report": None, "gate": {"ok": True, "reason": "", "cmd": GATE, "tail": "", "head": head},
            "fault": None, "rounds": [], "history": [{"ts": time.time(), "state": f"PR #{n}"}], **extra}
    specs.save(spec)
    return spec


@pytest.mark.parametrize("shared", [False, True])
def test_review_button_reuses_a_manually_published_task_pr(world, shared):
    sid = "migrate-postgresql-pgvector-reduced-embeddings"
    spec = pr_spec(world, sid, 11)
    if shared:
        git(world.repo, "worktree", "remove", spec["worktree"])
        git(world.repo, "checkout", "-q", sid)
        spec.update(worktree=str(world.repo), workspace_mode="branch")
    original = {key: spec[key] for key in ("goal", "done", "grounds", "rev", "source")}
    spec.update(pr=None, state="작업 중", branch=sid, gate=None)
    specs.save(spec)
    web = client()
    row = web.get("/api/prs").json()["rows"][0]
    assert row["spec"] == sid and row["pickable"]
    result = web.post("/api/loops", json={"prs": [11]}).json()["results"]
    assert result == [{"number": 11, "id": sid}]
    waited(lambda: not loop._loops)
    fresh = specs.load("proj", sid)
    assert fresh["state"] == "머지 가능" and len(fresh["rounds"]) == 1
    assert fresh["pr"]["number"] == 11 and fresh["worktree"] == spec["worktree"]
    assert {key: fresh[key] for key in original} == original
    assert len(specs.listing("proj")) == 1
    # A repeated click follows the existing review path, without a new task.
    assert web.post("/api/loops", json={"prs": [11]}).json()["results"] == result
    waited(lambda: not loop._loops)


def test_external_pr_waits_for_click_even_with_legacy_auto_merge_enabled(world):
    repo = world.repo
    git(repo, "switch", "-c", "external-task")
    head = commit(repo, "external.txt")
    git(repo, "push", "-qu", "origin", "external-task")
    world.hub.open(12, "external-task")
    loop.store(auto_merge=True)
    response = client().post("/api/loops", json={"prs": [12]}).json()
    assert response["results"] == [{"number": 12, "id": "external-task"}]
    waited(lambda: not loop._loops)
    fresh = specs.load("proj", "external-task")
    assert fresh["state"] == "머지 가능"
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)
    assert loop.settings()["auto_merge"] is False
    client().post("/api/specs/external-task/merge", json={"head": head}).raise_for_status()
    fresh = specs.load("proj", "external-task")
    assert fresh["state"] == "머지됨" and fresh["cleanup_complete"], fresh
    assert fresh["workspace_mode"] == "branch" and fresh["worktree"] == str(repo)
    assert git(repo, "branch", "--show-current") == "main" and (repo / "external.txt").exists()
    assert not git(repo, "branch", "--list", "external-task")
    assert not git(world.origin, "branch", "--list", "external-task")
    assert not loop.folder("proj", 12).exists()
    assert not loop._cells
    assert fresh["rounds"][0]["head"] == head


def test_adoption_preserves_a_dirty_checked_out_pr_and_does_not_create_metadata(world):
    git(world.repo, "switch", "-c", "dirty-pr")
    commit(world.repo, "published.txt")
    git(world.repo, "push", "-qu", "origin", "dirty-pr")
    world.hub.open(12, "dirty-pr")
    (world.repo / "notes.txt").write_text("keep\n", encoding="utf-8")
    result = client().post("/api/loops", json={"prs": [12]}).json()["results"][0]
    assert "커밋하지 않은 변경" in result["error"]
    assert specs.load("proj", "dirty-pr") is None
    assert (world.repo / "notes.txt").read_text(encoding="utf-8") == "keep\n"


def test_cleanup_retries_after_dirty_checkout_without_repeating_merge(world):
    spec = allowed_spec(world, "retry-cleanup", 12)
    path = spec["worktree"]
    git(world.repo, "worktree", "remove", path)
    git(world.repo, "switch", "retry-cleanup")
    spec.update(workspace_mode="branch", worktree=str(world.repo))
    specs.save(spec)
    # Start with the saved evidence a completed review leaves for cleanup.
    evidence = loop.folder("proj", 12) / "round-1.md"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text("approved", encoding="utf-8")
    specs.validate("proj", spec["id"], final=final_of(world, spec))
    ready = specs.load("proj", "retry-cleanup")
    real = world.hub
    def dirtied_after_merge(args, cwd, timeout=60):
        done = real(args, cwd, timeout)
        if args[:3] == ["gh", "pr", "merge"]:
            (world.repo / "notes.txt").write_text("keep\n", encoding="utf-8")
        return done
    with patch.object(specs, "sh", dirtied_after_merge):
        loop.merge_spec(world.repo, ready, loop.Merge(head=ready["pr"]["head"]))
    pending = specs.load("proj", "retry-cleanup")
    assert pending["state"] == "머지됨" and not pending["cleanup_complete"]
    assert evidence.read_text(encoding="utf-8") == "approved"
    assert (world.repo / "notes.txt").read_text(encoding="utf-8") == "keep\n"
    assert git(world.repo, "branch", "--list", "retry-cleanup")
    with pytest.raises(specs.HTTPException, match="동기화") as blocked:
        specs.checkout_idle(world.repo)
    assert blocked.value.status_code == 409
    (world.repo / "notes.txt").unlink()
    # A freshly loaded record is all restart recovery needs.
    loop.finish(world.repo, specs.load("proj", "retry-cleanup"), "main", pending["merge"]["commit"], "")
    done = specs.load("proj", "retry-cleanup")
    assert done["cleanup_complete"] and not loop.folder("proj", 12).exists()
    assert git(world.repo, "branch", "--show-current") == "main"
    assert not git(world.repo, "branch", "--list", "retry-cleanup")
    assert sum(args[:3] == ["gh", "pr", "merge"] for args in world.hub.calls) == 1


def test_legacy_pending_auto_merge_cannot_authorize_a_merge(world):
    spec = pr_spec(world, "automatic-race", 12)
    loop.store(auto_merge=True)
    specs.update("proj", spec["id"], auto_merge_pending=True)
    looped(spec["id"])
    fresh = specs.load("proj", spec["id"])
    loop.requested_merge(world.repo, fresh)
    assert fresh["state"] == "머지 가능" and len(fresh["rounds"]) == 1
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)


@pytest.mark.parametrize("skip_ci", [False, True])
def test_merge_click_commits_wiki_indexes_and_omm_then_reviews_that_head(world, skip_ci):
    spec = pr_spec(world, "prepared-docs", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".omm/description.md", "# Architecture\n\nOld architecture.\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    original = specs.approved(ready)["head"]
    if skip_ci:
        specs.validate("proj", spec["id"], final={"head": original, "ok": False, "backend": "ci"})
        specs.update("proj", spec["id"], state="멈춤", stopped={"reason": loop.Why.CI.value})
    calls = []
    def scan(root, since, **kwargs):
        calls.append((root, kwargs.get("model")))
        (root / ".omm/description.md").write_text("# Architecture\n\nCurrent architecture.\n", encoding="utf-8")
    with patch.object(maintenance.architecture, "changed", scan), patch.object(loop, "finalized", wraps=loop.finalized) as gate:
        response = client().post(f"/api/specs/{spec['id']}/merge", json={"head": original, "skip_ci": skip_ci})
        assert response.status_code == 200, response.text
        waited(lambda: not loop._loops)
    fresh = specs.load("proj", spec["id"])
    assert fresh["state"] == "머지됨" and fresh["cleanup_complete"], fresh
    assert len(fresh["rounds"]) == 2
    prepared = fresh["maintenance"]["head"]
    assert prepared != original and fresh["rounds"][-1]["head"] == prepared
    assert not fresh["merge_request"]
    if skip_ci:
        gate.assert_not_called()
        assert not (fresh["validation"].get("final") or {}).get("ok")
    else:
        assert fresh["validation"]["final"]["head"] == prepared
    command = next(c for c in world.hub.calls if c[:3] == ["gh", "pr", "merge"])
    assert command[-1] == prepared
    assert calls == [(path, "claude-test")], "once, on the model the settings chose"
    files = git(world.repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
    assert {".wiki/corpus.json", ".wiki/graph.json", ".omm/description.md"}.issubset(files)
    assert git(world.repo, "rev-parse", "main") == git(world.origin, "rev-parse", "main")
    assert not git(world.repo, "status", "--porcelain")


def test_merge_preparation_repairs_lint_before_committing(world):
    spec = pr_spec(world, "repair-wiki", 12, file="docs/feature.md")
    ready = looped(spec["id"])
    def problems(_repo, root):
        return [] if "Repaired" in (root / "docs/feature.md").read_text(encoding="utf-8") else [("lint", "Bad prose")]
    def repair(root, halt):
        (root / "docs/feature.md").write_text("# Repaired\n\nThe documented contract.\n", encoding="utf-8")
        return "Repaired the wiki prose."
    Worker.replies = [repair]
    with patch.object(maintenance, "findings", problems):
        client().post(f"/api/specs/{spec['id']}/merge", json={"head": ready["pr"]["head"]}).raise_for_status()
        waited(lambda: not loop._loops)
    fresh = specs.load("proj", spec["id"])
    assert fresh["state"] == "머지됨", fresh
    assert (world.repo / "docs/feature.md").read_text(encoding="utf-8").startswith("# Repaired")
    corpus = json.loads((world.repo / ".wiki/corpus.json").read_text(encoding="utf-8"))
    assert next(d for d in corpus["docs"] if d["path"] == "docs/feature.md")["title"] == "Repaired"


def test_merge_progress_is_readable_while_the_merge_request_is_waiting(world):
    spec = pr_spec(world, "visible-merge", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".omm/description.md", "# Architecture\n\nBefore scan.\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    reached, release = threading.Event(), threading.Event()
    responses = []

    def scan(root, since, **kwargs):
        reached.set()
        assert release.wait(120)

    def merge():
        responses.append(client().post(f"/api/specs/{spec['id']}/merge", json={"head": specs.approved(ready)["head"]}))

    with patch.object(maintenance.architecture, "changed", scan):
        worker = threading.Thread(target=merge)
        worker.start()
        try:
            assert reached.wait(120), [response.text for response in responses]
            rows = client().get("/api/specs").json()["specs"]
            visible = next(row for row in rows if row["id"] == spec["id"])["merge_progress"]
            assert visible["state"] == "running" and "구조 문서 새로 고침" in visible["stage"]
            assert any("색인" in step["text"] for step in visible["steps"])
            assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)
        finally:
            release.set()
            worker.join(30)
        waited(lambda: not loop._loops)
    assert responses[0].status_code == 200
    done = specs.load("proj", spec["id"])
    assert done["merge_progress"]["state"] == "completed" and done["cleanup_complete"]
    assert any("origin/main" in step["text"] for step in done["merge_progress"]["steps"])


@pytest.mark.parametrize("failure", ["dirty", "scan", "lint"])
def test_failed_merge_preparation_preserves_files_and_never_merges(world, failure):
    spec = looped(pr_spec(world, "failed-preparation", 12)["id"])
    path = Path(spec["worktree"])
    if failure == "dirty":
        (path / "personal.txt").write_text("Preserve this", encoding="utf-8")
    if failure == "scan":
        (path / ".omm").mkdir()
    with patch.object(maintenance.architecture, "changed", side_effect=ValueError("Scan failed")), \
         patch.object(maintenance, "findings", return_value=[("lint", "Unresolved")] if failure == "lint" else []), \
         patch.object(maintenance, "repair"), \
         patch.object(loop.update, "backend_drift", return_value={"running": "1111111", "disk": "2222222",
                                                                  "tool_changed": True}):
        response = client().post(f"/api/specs/{spec['id']}/merge", json={"head": spec["pr"]["head"]})
    assert response.status_code == 409
    assert "1111111" in response.text and "2222222" in response.text and "재시작" in response.text
    records = map(json.loads, (world.tmp / "errors.jsonl").read_text(encoding="utf-8").splitlines())
    logged = next(row for row in records if row["source"] == "merge-preparation")
    assert (logged["server_started"], logged["disk_head"]) == ("1111111", "2222222")
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)
    assert not specs.load("proj", spec["id"]).get("merge_request")
    if failure == "dirty":
        assert (path / "personal.txt").read_text(encoding="utf-8") == "Preserve this"


def test_merge_intent_does_not_follow_a_later_repair_head(world):
    spec = looped(pr_spec(world, "request-scope", 12)["id"])
    specs.update("proj", spec["id"], merge_request={"head": "0" * 40, "base": "main", "rev": 1, "pr": 12})
    loop.requested_merge(world.repo, specs.load("proj", spec["id"]))
    assert not specs.load("proj", spec["id"])["merge_request"]
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)


@pytest.mark.parametrize("repair,merges,skip_ci", [("docs/fixed.md", True, False), (".omm/fixed/description.md", True, False),
                                                   ("fixed.py", False, False), ("docs/fixed.md", False, True)])
def test_merge_intent_follows_a_reviewed_document_repair_of_the_prepared_head(world, repair, merges, skip_ci):
    spec = looped(pr_spec(world, "request-repair", 12)["id"])
    prepared = specs.approved(spec)["head"]
    request = {"head": prepared, "base": "main", "rev": 1, "pr": 12}
    if skip_ci:
        request.update(skip_ci=True, round=2)
    specs.update("proj", spec["id"], merge_request=request)
    path = Path(spec["worktree"])
    (path / repair).parent.mkdir(parents=True, exist_ok=True)
    repaired = commit(path, repair, "# Fixed\n\nThe reviewer's correction.\n")
    git(path, "push", "origin", spec["id"])
    done = looped(spec["id"])
    merged = [c for c in world.hub.calls if c[:3] == ["gh", "pr", "merge"]]
    if merges:
        assert done["state"] == "머지됨" and merged[-1][-1] == repaired, done
    else:
        assert done["state"] == "머지 가능" and not merged and not done["merge_request"]
        assert done["validation"]["final"]["ok"] and done["validation"]["final"]["head"] == repaired
        assert "머지 요청 취소" in done["merge_progress"]["stage"]


def test_a_source_renamed_into_a_document_is_not_a_document_repair(world):
    spec = pr_spec(world, "rename-repair", 12, file="app.py")
    path = Path(spec["worktree"])
    before = git(path, "rev-parse", "HEAD")
    (path / "docs").mkdir()
    git(path, "mv", "app.py", "docs/retired.md")
    git(path, "commit", "-qm", "rename")
    assert not maintenance.documents_only(path, before, git(path, "rev-parse", "HEAD"))


def test_an_invalid_architecture_answer_keeps_the_documents_and_merges(world):
    spec = pr_spec(world, "invalid-omm", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".omm/description.md", "# Architecture\n\nReviewed.\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    failed = maintenance.architecture.Invalid("Every diagram component requires a described child")
    with patch.object(maintenance.architecture, "changed", side_effect=failed):
        client().post(f"/api/specs/{spec['id']}/merge", json={"head": specs.approved(ready)["head"]}).raise_for_status()
        waited(lambda: not loop._loops)
    done = specs.load("proj", spec["id"])
    assert done["state"] == "머지됨", done
    assert (world.repo / ".omm/description.md").read_text(encoding="utf-8") == "# Architecture\n\nReviewed.\n"
    assert any(".omm 구조 문서는 그대로" in step["text"] for step in done["merge_progress"]["steps"])


def test_a_merge_with_no_structure_model_chosen_skips_the_refresh(world):
    # User's choice: no model in the settings spends nothing and does not hold the merge.
    spec = pr_spec(world, "no-omm-model", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".omm/description.md", "# Architecture\n\nReviewed.\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    loop.store(omm_model="")
    with patch.object(maintenance.architecture, "changed") as changed:
        client().post(f"/api/specs/{spec['id']}/merge", json={"head": specs.approved(ready)["head"]}).raise_for_status()
        waited(lambda: not loop._loops)
    done = specs.load("proj", spec["id"])
    assert done["state"] == "머지됨" and not changed.called, done
    assert any("모델을 고르지 않아 건너뛴다" in step["text"] for step in done["merge_progress"]["steps"])


@pytest.mark.parametrize("stage", ["scan", "lint"])
def test_interrupted_maintenance_retries_saved_outputs_after_a_new_click(world, stage):
    spec = pr_spec(world, "interrupted-maintenance", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".omm/description.md", "# Architecture\n\nBefore scan.\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    head = specs.approved(ready)["head"]

    def interrupt(*args, **kwargs):
        if stage == "lint":
            (path / "docs/feature.md").write_text("# Repaired\n\nSaved before interruption.\n", encoding="utf-8")
        raise ValueError("Interrupted maintenance")

    with patch.object(maintenance, "findings", return_value=[("lint", "Bad prose")] if stage == "lint" else []), \
         patch.object(maintenance, "repair", interrupt), \
         patch.object(maintenance.architecture, "changed", interrupt):
        response = client().post(f"/api/specs/{spec['id']}/merge", json={"head": head})
    assert response.status_code == 409
    saved = specs.load("proj", spec["id"])
    assert saved["maintenance"]["state"] == "interrupted" and not saved.get("merge_request")
    assert (path / ".wiki/corpus.json").exists()
    loop.requested_merge(world.repo, saved)
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)
    with patch.object(maintenance, "findings", return_value=[]), patch.object(maintenance.architecture, "changed"):
        client().post(f"/api/specs/{spec['id']}/merge", json={"head": head}).raise_for_status()
        waited(lambda: not loop._loops)
    done = specs.load("proj", spec["id"])
    assert done["state"] == "머지됨" and len(done["rounds"]) == 2, done
    assert done["validation"]["final"]["head"] == done["maintenance"]["head"] != head
    if stage == "lint":
        assert (world.repo / "docs/feature.md").read_text(encoding="utf-8").startswith("# Repaired")


@pytest.mark.parametrize("change", ["user_file", "generated_file", "staging", "rev", "base", "pr", "source_head"])
def test_interrupted_maintenance_never_adopts_changed_outputs_or_identity(world, change):
    spec = pr_spec(world, "interrupted-scope", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".omm/description.md", "# Architecture\n\nBefore scan.\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    head = specs.approved(ready)["head"]
    with patch.object(maintenance.architecture, "changed", side_effect=ValueError("Scan interrupted")):
        with pytest.raises(ValueError, match="Scan interrupted"):
            maintenance.prepare(world.repo, path, ready, head, "main")
    saved = specs.load("proj", spec["id"])
    if change == "user_file":
        (path / "personal.md").write_text("# Personal\n\nPreserve me.\n", encoding="utf-8")
    elif change == "generated_file":
        (path / ".wiki/corpus.json").write_text('{"keep": true}', encoding="utf-8")
    elif change == "staging":
        git(path, "add", "-f", ".wiki/corpus.json")
    else:
        saved["maintenance"][change] = "another" if change == "base" else 99
        if change == "source_head":
            saved["maintenance"]["head"] = "0" * 40
    before = maintenance.outputs(path)
    with pytest.raises(ValueError, match="커밋하지 않은"):
        maintenance.prepare(world.repo, path, saved, head, "main")
    assert maintenance.outputs(path) == before
    assert git(path, "rev-parse", "HEAD") == head


def test_completed_preparation_is_reused_and_ignored_documents_stay_private(world):
    spec = pr_spec(world, "reuse-preparation", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    commit(path, ".gitignore", "docs/private.md\n")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    (path / "docs/private.md").write_text("# Private\n\nPRIVATE_SENTINEL", encoding="utf-8")
    with patch.object(maintenance.architecture, "changed") as scan:
        prepared = maintenance.prepare(world.repo, path, ready, specs.approved(ready)["head"], "main")
        saved = specs.load("proj", spec["id"])
        assert maintenance.prepare(world.repo, path, saved, prepared, "main") == prepared
    scan.assert_called_once()
    assert "PRIVATE_SENTINEL" not in (path / ".wiki/corpus.json").read_text(encoding="utf-8")
    assert "docs/private.md" not in git(path, "ls-tree", "-r", "--name-only", "HEAD").splitlines()


def flagged_spec(world, name: str, flags: tuple[str, ...]):
    spec = pr_spec(world, name, 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".omm").mkdir()
    for file, text in ((".wiki/corpus.json", '{"docs": []}'), (".wiki/graph.json", "{}\n"),
                       (".omm/description.md", "Before scan.\n"),
                       (".wiki/ratchet.json", json.dumps({"version": 1, "new_file_max_lines": 800,
                        "test_file_max_lines": 1500, "files": {"gone.py": {"lines": 900, "dup": 0, "reason": "x"}}}))):
        commit(path, file, text)
    git(path, "push", "origin", spec["id"])
    for flag in flags:
        git(path, "update-index", f"--{flag}", ".wiki/corpus.json", ".wiki/graph.json", ".omm/description.md",
            ".wiki/ratchet.json")
    return path, looped(spec["id"])


@pytest.mark.parametrize("flags", [("skip-worktree",), ("assume-unchanged",), ("skip-worktree", "assume-unchanged")])
def test_preparation_commits_what_it_wrote_under_hiding_index_flags(world, flags):
    """ai-companion's merge stopped at `add -f` — "matched paths that exist outside of your sparse-checkout
    definition" — because its tracked indexes carried a skip-worktree flag. Under assume-unchanged `add` passes
    silently without them. Every output preparation writes there is committed, the flags off."""

    path, ready = flagged_spec(world, "hidden-indexes", flags)

    def scan(*_a, **_k):
        (path / ".omm/description.md").write_text("After scan.\n", encoding="utf-8")
    with patch.object(maintenance.architecture, "changed", scan):
        prepared = maintenance.prepare(world.repo, path, ready, specs.approved(ready)["head"], "main")
    assert "docs/feature.md" in git(path, "show", f"{prepared}:.wiki/corpus.json")
    assert "After scan." in git(path, "show", f"{prepared}:.omm/description.md")
    assert "gone.py" not in git(path, "show", f"{prepared}:.wiki/ratchet.json")
    assert all(line[:2] == "H " for line in git(path, "ls-files", "-v", ".wiki", ".omm").splitlines())


def test_an_edit_a_hiding_index_flag_covers_stops_preparation_before_anything_is_written(world):
    path, ready = flagged_spec(world, "hidden-edit", ("skip-worktree",))
    commit(path, "docs/NOTES.MD", "# Notes\n")   # a document as Windows collects it
    git(path, "push", "origin", ready["id"])
    ready = looped(ready["id"])
    git(path, "update-index", "--skip-worktree", "docs/NOTES.MD")
    personal = '{"personal": "keep"}'
    (path / ".wiki/graph.json").write_text(personal, encoding="utf-8")
    (path / "docs/NOTES.MD").write_text("# Mine\n", encoding="utf-8")
    with patch.object(maintenance.architecture, "changed"), \
         pytest.raises(ValueError, match="숨긴 변경.*graph.json, docs/NOTES.MD"):
        maintenance.prepare(world.repo, path, ready, specs.approved(ready)["head"], "main")
    assert (path / ".wiki/graph.json").read_text(encoding="utf-8") == personal
    assert git(path, "show", "HEAD:.wiki/corpus.json") == '{"docs": []}'
    assert (path / ".wiki/corpus.json").read_text(encoding="utf-8") == '{"docs": []}', "nothing written"


def test_hidden_outputs_written_before_an_interruption_are_retried(world):
    path, ready = flagged_spec(world, "hidden-interrupted", ("skip-worktree",))
    head = specs.approved(ready)["head"]

    def interrupted(*_a, **_k):
        (path / ".omm/description.md").write_text("After scan.\n", encoding="utf-8")
        raise ValueError("scan interrupted")
    with patch.object(maintenance.architecture, "changed", interrupted), pytest.raises(ValueError, match="interrupted"):
        maintenance.prepare(world.repo, path, ready, head, "main")
    saved = specs.load("proj", ready["id"])
    assert {".wiki/ratchet.json", ".omm/description.md"} <= set(saved["maintenance"]["outputs"]["files"])
    with patch.object(maintenance.architecture, "changed"):
        prepared = maintenance.prepare(world.repo, path, saved, head, "main")
    assert "After scan." in git(path, "show", f"{prepared}:.omm/description.md")
    assert "gone.py" not in git(path, "show", f"{prepared}:.wiki/ratchet.json")


def test_a_failure_while_clearing_hiding_flags_is_retried(world):
    path, ready = flagged_spec(world, "flag-clearing-fails", ("skip-worktree", "assume-unchanged"))
    head = specs.approved(ready)["head"]
    real = maintenance.git

    def second_fails(where, *args):
        if "--no-assume-unchanged" in args:
            raise ValueError("update-index failed")
        return real(where, *args)
    with patch.object(maintenance, "git", second_fails), patch.object(maintenance.architecture, "changed"), \
         pytest.raises(ValueError, match="update-index failed"):
        maintenance.prepare(world.repo, path, ready, head, "main")
    saved = specs.load("proj", ready["id"])
    assert saved["maintenance"]["state"] == "interrupted" and saved["maintenance"]["outputs"] == maintenance.outputs(path)
    with patch.object(maintenance.architecture, "changed"):
        prepared = maintenance.prepare(world.repo, path, saved, head, "main")
    assert "docs/feature.md" in git(path, "show", f"{prepared}:.wiki/corpus.json")


def interrupted_with_staged_outputs(world, name: str):
    """ai-companion's shape: preparation stopped with its outputs staged and the indexes, under
    skip-worktree, still hiding theirs (the flags stayed on before #225)."""
    path, ready = flagged_spec(world, name, ("skip-worktree",))
    real = maintenance.git

    def commit_fails(where, *args):
        if args[:1] == ("commit",):
            raise ValueError("commit interrupted")
        return real(where, *args)

    def scan(*_a, **_k):
        (path / ".omm/description.md").write_text("After scan.\n", encoding="utf-8")
        (path / ".omm/new.md").write_text("New.\n", encoding="utf-8")
    with patch.object(maintenance, "git", commit_fails), patch.object(maintenance.architecture, "changed", scan), \
         pytest.raises(ValueError, match="commit interrupted"):
        maintenance.prepare(world.repo, path, ready, specs.approved(ready)["head"], "main")
    git(path, "update-index", "--skip-worktree", ".wiki/corpus.json", ".wiki/graph.json")
    receipt = specs.load("proj", name)["maintenance"]
    specs.update("proj", name, maintenance={**receipt, "outputs": maintenance.outputs(path)})
    assert git(path, "diff", "--cached", "--name-only")
    return path, specs.load("proj", name)


def test_a_stale_final_proof_regates_around_an_interrupted_preparation(world):
    """The click after it found the final proof stale (the gate command had changed) and kicked the
    gate, which counted those outputs as uncommitted work and stopped twice. The gate puts back HEAD
    under outputs still exactly what was saved; the next click prepares afresh."""
    path, ready = interrupted_with_staged_outputs(world, "stale-after-interruption")
    head = specs.approved(ready)["head"]
    specs.validate("proj", ready["id"], final={**ready["validation"]["final"], "environment_digest": "older gate"})
    with pytest.raises(loop.HTTPException, match="최종 게이트를 다시"):
        loop.merge_spec(world.repo, specs.load("proj", ready["id"]), loop.Merge(head=head))
    waited(lambda: ("proj", ready["id"]) not in loop._loops)
    regated = specs.load("proj", ready["id"])
    assert regated["state"] == "머지 가능" and not regated.get("maintenance"), regated.get("stopped")
    assert not git(path, "status", "--porcelain") and not (path / ".omm/new.md").exists()
    assert "interrupted merge preparation" in git(path, "stash", "list")
    assert all(line[:2] == "H " for line in git(path, "ls-files", "-v", ".wiki").splitlines())
    with patch.object(maintenance.architecture, "changed"):
        prepared = maintenance.prepare(world.repo, path, regated, head, "main")
    assert "docs/feature.md" in git(path, "show", f"{prepared}:.wiki/corpus.json")


def test_an_edit_beside_an_interrupted_preparation_still_stops_the_gate(world):
    path, ready = interrupted_with_staged_outputs(world, "edit-after-interruption")
    (path / ".omm/new.md").write_text("Somebody's edit.\n", encoding="utf-8")
    assert not maintenance.set_aside(path, ready)
    assert (path / ".omm/new.md").read_text(encoding="utf-8") == "Somebody's edit.\n"
    assert specs.load("proj", ready["id"])["maintenance"]["state"] == "interrupted"


def test_an_external_regate_sets_aside_an_interrupted_preparation_before_syncing(world):
    path, ready = interrupted_with_staged_outputs(world, "external-interruption")
    ready = specs.update("proj", ready["id"], implementation_environment="external")
    specs.validate("proj", ready["id"], final={**ready["validation"]["final"], "environment_digest": "older gate"})
    with pytest.raises(loop.HTTPException, match="최종 게이트를 다시"):
        loop.merge_spec(world.repo, specs.load("proj", ready["id"]), loop.Merge(head=specs.approved(ready)["head"]))
    waited(lambda: ("proj", ready["id"]) not in loop._loops)
    regated = specs.load("proj", ready["id"])
    assert regated["state"] == "머지 가능" and not regated.get("maintenance"), regated.get("stopped")


def test_code_edited_while_preparation_ran_is_never_set_aside(world):
    """The interruption fingerprints the whole tree, so a matching tree proves no ownership by itself."""
    path, ready = flagged_spec(world, "edit-during-preparation", ("skip-worktree",))
    before = (path / "gate.py").read_text(encoding="utf-8")

    def person_edits(*_a, **_k):
        (path / "gate.py").write_text(before + "# A person's fix.\n", encoding="utf-8")
        (path / "personal.txt").write_text("Notes.\n", encoding="utf-8")
    with patch.object(maintenance.architecture, "changed", person_edits), pytest.raises(ValueError, match="코드까지"):
        maintenance.prepare(world.repo, path, ready, specs.approved(ready)["head"], "main")
    assert not maintenance.set_aside(path, specs.load("proj", ready["id"]))
    assert "A person's fix." in (path / "gate.py").read_text(encoding="utf-8") and (path / "personal.txt").exists()


def test_a_failure_while_setting_aside_is_retried(world):
    path, ready = interrupted_with_staged_outputs(world, "stash-fails")
    real = maintenance.git

    def stash_fails(where, *args):
        if "stash" in args:
            raise ValueError("stash failed")
        return real(where, *args)
    with patch.object(maintenance, "git", stash_fails), pytest.raises(ValueError, match="stash failed"):
        maintenance.set_aside(path, ready)
    retried = specs.load("proj", ready["id"])
    assert retried["maintenance"]["outputs"] == maintenance.outputs(path)
    assert maintenance.set_aside(path, retried) and not git(path, "status", "--porcelain")


def test_stopping_a_lint_repair_does_not_stop_the_server(world):
    spec = pr_spec(world, "cancel-maintenance", 12)
    path = Path(spec["worktree"])
    from main import runtime

    def cancelled(root, halt):
        halt.set()
        return "Stopped this repair."
    Worker.replies = [cancelled]
    with pytest.raises(ValueError, match="완료되지"):
        maintenance.repair(path, spec, [("lint", "A finding")])
    assert not runtime.stopping.is_set()


def test_refresh_removes_the_last_deleted_document_from_existing_indexes(world):
    document = world.repo / "README.md"
    document.write_text("# Last document\n", encoding="utf-8")
    maintenance.indexes(world.repo)
    document.unlink()
    maintenance.indexes(world.repo)
    corpus = json.loads((world.repo / ".wiki/corpus.json").read_text(encoding="utf-8"))
    graph = json.loads((world.repo / ".wiki/graph.json").read_text(encoding="utf-8"))
    assert not corpus["docs"] and graph["counts"]["docs"] == 0


def test_forward_updates_main_when_it_is_open_in_another_checkout(world):
    spec = pr_spec(world, "shared-base", 12)
    path = Path(spec["worktree"])
    world.hub.squash(12)
    git(world.repo, "fetch", "origin")
    assert loop.forward(path, "main", task_branch=spec["id"]).startswith("원본을")
    assert git(world.repo, "rev-parse", "main") == git(world.origin, "rev-parse", "main")


def test_a_merge_moves_the_maintenance_clone_only_as_far_as_the_main_app_came_up(world, monkeypatch):
    spec = pr_spec(world, "maintenance-merge", 12)
    before = git(world.repo, "rev-parse", "HEAD")
    merge = world.hub.squash(12)
    came_up = {"at": ""}
    monkeypatch.setattr(loop.update.channels, "MAINTENANCE", True)
    monkeypatch.setattr(loop.update, "WIKI", world.repo)
    monkeypatch.setattr(loop.update, "followed", lambda remote: came_up["at"])
    note = loop.forward(world.repo, "main")
    assert "뒤처짐" not in note and git(world.repo, "rev-parse", "HEAD") == before, "the main app came up on none"
    git(world.repo, "worktree", "remove", spec["worktree"])
    assert "확인하지 못했다" in loop.local_pruned(world.repo, spec["id"], spec["pr"]["head"])
    assert "지웠다" in loop.local_pruned(world.repo, spec["id"], spec["pr"]["head"], "origin/main"), \
        "the merge is read on origin, where the clone's HEAD stays behind on purpose"
    came_up["at"] = merge
    assert "뒤처짐" not in loop.forward(world.repo, "main") and git(world.repo, "rev-parse", "HEAD") == merge


def test_forward_preserves_unpublished_main_and_reports_pending(world):
    unpublished = commit(world.repo, "unpublished.txt")
    assert loop.forward(world.repo, "main").startswith("원본이 뒤처짐")
    assert git(world.repo, "rev-parse", "HEAD") == unpublished


def test_merge_preparation_ignores_hook_metadata_and_recovers_legacy_interrupted_eol_state(world):
    """Reproduces realtime-screen-translator PR #12:
    - `.gitattributes` sets `* text=auto eol=lf`
    - `.wiki/.sync` is tracked and updated by the Stop hook (numeric timestamp)
    - `.wiki/.gitignore` is untracked (`trajectory.jsonl`)
    - `.wiki/graph.json` is tracked as LF in HEAD, dirty as CRLF on disk (no semantic diff)
    - legacy `maintenance` receipt is `interrupted` with `.wiki/.sync` inside `outputs.files`
      and raw `git diff HEAD --binary` in `outputs.working`."""
    import hashlib
    from common import indexes

    spec = pr_spec(world, "sync-and-eol", 12, file="docs/feature.md")
    path = Path(spec["worktree"])
    (path / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8", newline="\n")
    (path / ".wiki").mkdir(parents=True, exist_ok=True)
    (path / ".wiki/.sync").write_text("1797386198", encoding="utf-8", newline="\n")
    (path / ".wiki/corpus.json").write_text('{"docs": []}\n', encoding="utf-8", newline="\n")
    (path / ".wiki/graph.json").write_text('{\n "ns": "repo"\n}\n', encoding="utf-8", newline="\n")
    git(path, "add", "-f", ".gitattributes", ".wiki/.sync", ".wiki/corpus.json", ".wiki/graph.json")
    git(path, "commit", "-qm", "seed tracked wiki files")
    git(path, "push", "origin", spec["id"])
    ready = looped(spec["id"])
    head = specs.approved(ready)["head"]

    # Simulate Stop hook writing `.wiki/.sync`, `.wiki/.gitignore`, harvested decision, managed settings, and CRLF `.wiki/graph.json`.
    import apply
    (path / ".wiki/.sync").write_text("1798198870", encoding="utf-8", newline="\n")
    (path / ".wiki/.gitignore").write_text("trajectory.jsonl\n", encoding="utf-8", newline="\n")
    (path / ".wiki/decisions").mkdir(parents=True, exist_ok=True)
    (path / ".wiki/decisions/2026-12-25-001-release.md").write_text("# decision\n", encoding="utf-8", newline="\n")
    (path / ".claude").mkdir(parents=True, exist_ok=True)
    (path / ".claude/settings.json").write_text(json.dumps({"permissions": {"deny": sorted(apply.declared()[0])}}) + "\n", encoding="utf-8")
    (path / ".wiki/graph.json").write_bytes((path / ".wiki/graph.json").read_bytes().replace(b"\n", b"\r\n"))

    # Pre-fix interrupted receipt included `.wiki/.sync` in files and raw diff in working.
    legacy_outputs = {
        "files": {
            ".wiki/.sync": maintenance.outputs_hash(path / ".wiki/.sync"),
            ".wiki/corpus.json": maintenance.outputs_hash(path / ".wiki/corpus.json"),
            ".wiki/graph.json": maintenance.outputs_hash(path / ".wiki/graph.json"),
        },
        "working": hashlib.sha256(maintenance.git(path, "diff", "HEAD", "--binary").encode("utf-8")).hexdigest(),
        "staged": hashlib.sha256(maintenance.git(path, "diff", "--cached", "--binary").encode("utf-8")).hexdigest(),
    }
    specs.update("proj", spec["id"], maintenance={
        "rev": ready["rev"], "base": "main", "pr": 12,
        "source_head": head, "head": head, "state": "interrupted", "outputs": legacy_outputs,
    })

    # (a) set_aside() clears the legacy receipt + CRLF-only graph.json cleanly (no git stash exit 1).
    assert maintenance.set_aside(path, specs.load("proj", spec["id"]))
    assert not (path / ".wiki/graph.json").read_bytes().count(b"\r\n")
    assert not specs.dirty(path)

    # (b) Retry with legacy receipt + Stop hook bumping `.wiki/.sync` mid-repair still prepares & merges cleanly.
    (path / ".wiki/graph.json").write_bytes((path / ".wiki/graph.json").read_bytes().replace(b"\n", b"\r\n"))
    specs.update("proj", spec["id"], maintenance={
        "rev": ready["rev"], "base": "main", "pr": 12,
        "source_head": head, "head": head, "state": "interrupted", "outputs": legacy_outputs,
    })
    (path / ".wiki/.sync").write_text("1798199999", encoding="utf-8", newline="\n")

    def repair_with_hook(_path, _spec, _problems):
        (path / "docs/feature.md").write_text("# Repaired\n\nClean prose.\n", encoding="utf-8")
        (path / ".wiki/.sync").write_text("1798200001", encoding="utf-8", newline="\n")

    with patch.object(maintenance, "findings", side_effect=[[("lint", "fix")], []]), \
         patch.object(maintenance, "repair", repair_with_hook), \
         patch.object(maintenance.architecture, "changed"):
        prepared = maintenance.prepare(world.repo, path, specs.load("proj", spec["id"]), head, "main")

    committed = git(path, "show", "--name-only", "--format=", prepared).splitlines()
    assert "docs/feature.md" in committed
    assert ".wiki/.sync" not in committed
    assert ".wiki/.gitignore" not in committed
    assert ".claude/settings.json" not in committed
    assert b"\r\n" not in (path / ".wiki/graph.json").read_bytes()

    # (c) Hand-edited or staged `.wiki/.sync` is still refused as unexpected.
    (path / ".wiki/.sync").write_text("hand-edited\n", encoding="utf-8")
    with pytest.raises(ValueError, match="코드까지.*\\.wiki/\\.sync"):
        maintenance.commit_documents(path, specs.load("proj", spec["id"]), prepared, list(indexes.INDEXES))
    (path / ".wiki/.sync").write_text("1798200005", encoding="utf-8")
    git(path, "add", "-f", ".wiki/.sync")
    with pytest.raises(ValueError, match="코드까지.*\\.wiki/\\.sync"):
        maintenance.commit_documents(path, specs.load("proj", spec["id"]), prepared, list(indexes.INDEXES))
    git(path, "reset", "-q", "--", ".wiki/.sync")


def test_branch_mode_merge_cleanup_switches_past_hook_sync_stamp(world):
    """In `workspace_mode='branch'`, `loop.forward()` must switch back to `main` even when the Stop hook
    modified a tracked `.wiki/.sync` that differs between branches."""
    (world.repo / ".wiki").mkdir(exist_ok=True)
    (world.repo / ".wiki/.sync").write_text("1700000001", encoding="utf-8")
    git(world.repo, "add", "-f", ".wiki/.sync")
    git(world.repo, "commit", "-qm", "seed main sync")
    git(world.repo, "push", "-q", "origin", "main")

    task = "branch-sync-switch"
    git(world.repo, "switch", "-q", "-c", task)
    (world.repo / "feature.txt").write_text("done\n", encoding="utf-8")
    (world.repo / ".wiki/.sync").write_text("1700000100", encoding="utf-8")
    git(world.repo, "add", "-f", "feature.txt", ".wiki/.sync")
    git(world.repo, "commit", "-qm", "task commit")
    git(world.repo, "push", "-q", "-u", "origin", task)
    # Stop hook updates `.wiki/.sync` again in working tree before cleanup switches to `main`.
    (world.repo / ".wiki/.sync").write_text("1700000200", encoding="utf-8")

    note = loop.forward(world.repo, "main", task_branch=task)
    assert note.startswith("원본을"), note
    assert git(world.repo, "branch", "--show-current") == "main"


def test_sync_review_and_prepare_merge_clear_hook_sync_stamp(world):
    spec = pr_spec(world, "sync-review-stamp", 12, file="docs/a.md")
    path = Path(spec["worktree"])
    (path / ".wiki").mkdir(exist_ok=True)
    (path / ".wiki/.sync").write_text("1700000001", encoding="utf-8")
    git(path, "add", "-f", ".wiki/.sync")
    git(path, "commit", "-qm", "seed sync")
    base_head = git(path, "rev-parse", "HEAD")
    (path / ".wiki/.sync").write_text("1700000100", encoding="utf-8")
    (path / "docs/b.md").write_text("# B\n", encoding="utf-8")
    git(path, "add", "-f", ".wiki/.sync", "docs/b.md")
    git(path, "commit", "-qm", "advance")
    advanced = git(path, "rev-parse", "HEAD")
    git(path, "push", "-q", "origin", spec["id"])

    # Move worktree back to base_head with Stop-hook modified `.wiki/.sync`.
    git(path, "reset", "--hard", "-q", base_head)
    (path / ".wiki/.sync").write_text("1700000200", encoding="utf-8")
    loop.sync_review(spec, path, advanced)
    assert git(path, "rev-parse", "HEAD") == advanced

    # prepare_merge clears hook `.wiki/.sync` before `git merge --no-commit`.
    (path / ".wiki/.sync").write_text("1700000300", encoding="utf-8")
    (world.repo / ".wiki").mkdir(exist_ok=True)
    (world.repo / ".wiki/.sync").write_text("1700000400", encoding="utf-8")
    git(world.repo, "add", "-f", ".wiki/.sync")
    git(world.repo, "commit", "-qm", "main sync")
    main_tip = git(world.repo, "rev-parse", "HEAD")
    loop.prepare_merge(path, spec["id"], {"head": advanced, "base_oid": main_tip})
    assert git(path, "rev-parse", "--verify", "MERGE_HEAD") == main_tip


@pytest.mark.parametrize("environment", ["external", "claude-cloud"])
def test_manual_pr_attachment_preserves_external_implementation_ownership(world, environment):
    spec = pr_spec(world, "external-manual-pr", 11, implementation_environment=environment)
    spec.update(pr=None, state="작업 중", branch=spec["id"])
    specs.save(spec)
    with patch.object(loop, "kick") as dispatch:
        result = client().post("/api/loops", json={"prs": [11]}).json()["results"]
    assert result == [{"number": 11, "id": spec["id"]}]
    assert specs.load("proj", spec["id"])["implementation_environment"] == environment
    dispatch.assert_called_once_with("proj", spec["id"])


def test_review_attach_refuses_a_busy_or_wrong_checkout_without_changing_metadata(world):
    sid = "manual-pr"
    spec = pr_spec(world, sid, 11)
    spec.update(pr=None, state="작업 중", branch=sid)
    specs.save(spec)
    path = spec["worktree"]
    with patch.dict(work._busy, {path: object()}):
        result = client().post("/api/loops", json={"prs": [11]}).json()["results"][0]
    assert "실행 중" in result["error"] and specs.load("proj", sid)["pr"] is None
    git(Path(path), "checkout", "-q", "--detach")
    result = client().post("/api/loops", json={"prs": [11]}).json()["results"][0]
    assert "브랜치" in result["error"] and specs.load("proj", sid)["pr"] is None
    assert not loop._loops


def test_a_published_spec_stuck_in_work_by_a_failed_republish_goes_back_into_review(world):
    """rfg_rag PR #64: a spec-update republished the task, the gate crashed on a
    temp-folder permission and the spec stayed `작업 중` with a fault. The PR list
    said `이미 작업 중` even after a restart, so the PR could never be reviewed.
    rfg_rag PR #66 stayed there with no fault: a spec-update came without a done report."""

    sid = "stuck-republish"
    spec = pr_spec(world, sid, 11)
    spec.update(state="작업 중", fault="판정 실패 — 게이트가 1 로 끝났다")
    specs.save(spec)
    assert loop.refusal({}, specs.load("proj", sid)) == ""
    with patch.dict(work._busy, {spec["worktree"]: object()}):
        assert loop.refusal({}, specs.load("proj", sid)) == "이미 작업 중", "a running turn keeps it"
    specs.save({**specs.load("proj", sid), "fault": None})
    assert loop.refusal({}, specs.load("proj", sid)) == "", "a spec-update without a done report"
    with patch.object(loop, "kick") as dispatch:
        result = client().post("/api/loops", json={"prs": [11]}).json()["results"]
    assert result == [{"number": 11, "id": sid}]
    dispatch.assert_called_once_with("proj", sid)


def looped(name: str, seconds: float = INTEGRATION_WAIT) -> dict:
    """Start the spec's loop and wait until it has stopped driving."""

    loop.kick("proj", name)
    waited(lambda: ("proj", name) not in loop._loops, seconds)
    return specs.load("proj", name)


def order(w, n: int, r: int, what: str = "") -> str:
    return (w.tmp / "review" / "proj" / str(n) / f"round-{r}{what}.md").read_text(encoding="utf-8")


# -- the round's result ---------------------------------------------------------------




def test_the_stop_reasons_are_the_plan_s_table_and_nothing_else():
    plan = (Path(__file__).resolve().parents[1] / "docs/plans/loop/4-review.md").read_text(encoding="utf-8")
    table = plan.split("| Reason for stopping | Restart |")[1].split("\n\n")[0]
    listed = re.findall(r"^\| `([^`]+)` \|", table, re.M)
    assert listed == [w.value for w in loop.Why]
    with pytest.raises(ValueError, match="표에 없는"):
        loop.stop(None, "proj", "x", "승인 대기")


# -- review profiles and finding identity (`docs/plans/reliability/6-review-profiles.md`) ---------


def meta(*entries) -> str:
    """A `finding-meta` block, one `(component, invariant[, existing_id])` per finding."""

    return "```finding-meta\n" + json.dumps(
        [{"ordinal": i, "existing_id": e[2] if len(e) > 2 else None, "component": e[0], "invariant": e[1],
          "trigger": "t", "evidence": "e"} for i, e in enumerate(entries, 1)]) + "\n```"


def denied(findings: list[str], block: str):
    return lambda first, _text: f"{first}\n" + "\n".join(findings) + f"\n{block}\n머지 불가 — 고칠 것이 있다"








def test_the_same_change_reviewed_as_plan_or_code_gets_its_own_criteria(world):
    spec = pr_spec(world, "plan-a", 7, file="docs/plans/a/1-x.md", review_profile="plan", artifact_root="docs/plans/a")
    path, head = Path(spec["worktree"]), spec["pr"]["head"]
    oid = specs.current_merge_base(path, "main", head)
    paths = loop.changed(path, oid, head)
    assert paths == ["docs/plans/a/1-x.md"] and loop.effective(spec, paths) == "plan"
    assert loop.effective({**spec, "review_profile": None}, paths) == "code", "`.md` 만으로 plan 이 되지 않는다"
    for other in (["docs/plans/a/x.py"], ["docs/plans/b/1.md"], None):
        assert loop.effective(spec, other) == "mixed", other
    plan = loop.instruction(spec, path, 1, head, "main", True, "plan", oid)
    assert "## Plan criteria" in plan and "## Code criteria" not in plan
    assert "planned code is not written yet" in " ".join(plan.split())
    assert f"- R1: {GATE}" in plan and "## Source manifest" in plan and f"merge base `{oid}`" in plan
    code = loop.instruction({**spec, "review_profile": "code"}, path, 1, head, "main", True)
    assert "## Code criteria" in code and "## Plan criteria" not in code and "## Requirements" not in code
    mixed = loop.instruction(spec, path, 1, head, "main", True, "mixed", oid)
    assert mixed.count("## Plan criteria") == mixed.count("## Code criteria") == 1
    assert "the change reaches past it" in mixed


def test_a_plan_round_refuses_a_missing_acceptance_under_the_plan_criteria(world):
    pr_spec(world, "plan-b", 7, file="docs/plans/b/1-x.md", review_profile="plan", artifact_root="docs/plans/b")
    finding = "[P1] docs/plans/b/1-x.md:3 — R1 has no observable acceptance"
    Reviewer.replies = [denied([finding], meta(("plan.acceptance", "every requirement has observable acceptance"))),
                        allow, keep()]
    Worker.replies = [fixed((finding, "fixed"), name="docs/plans/b/2-acceptance.md")]
    spec = looped("plan-b")
    assert spec["state"] == "머지 가능"
    assert [(r["profile"], r["verdict"]) for r in spec["rounds"]] == [("plan", "deny"), ("plan", "allow")]
    first = spec["rounds"][0]
    assert first["identity"] == "full" and first["items"][0]["id"] == "F1"
    assert first["items"][0]["disposition"] == "fixed" and first["items"][0]["component"] == "plan.acceptance"
    assert "id: `F1`" in Worker.made[-1].heard[0]
    second = order(world, 7, 2)
    assert "## Code criteria" not in second and "`F1` · P1 · plan.acceptance" in second
    assert "last disposition `fixed`" in second


def test_code_outside_the_plan_root_cannot_skip_the_code_criteria(world):
    spec = pr_spec(world, "plan-c", 7, file="docs/plans/c/1-x.md", review_profile="plan", artifact_root="docs/plans/c")
    path = Path(spec["worktree"])
    commit(path, "tool.py")
    git(path, "push", "-q", "origin", "plan-c")
    Reviewer.replies = [allow, keep()]
    spec = looped("plan-c")
    assert spec["state"] == "머지 가능" and spec["rounds"][0]["profile"] == "mixed"
    text = order(world, 7, 1)
    assert "## Code criteria" in text and "## Plan criteria" in text


def test_an_id_the_server_never_gave_is_sent_back_once_then_stops(world):
    pr_spec(world, "fix-u", 7)
    made_up = denied(["[P1] a.txt:1 — 틀렸다"], meta(("a.txt", "value is right", "F9")))
    Reviewer.replies = [made_up, made_up]
    spec = looped("fix-u")
    assert spec["state"] == "멈춤" and spec["stopped"]["reason"] == "라운드 형식" and "F9" in spec["stopped"]["detail"]
    assert "F9" in Reviewer.made[0].heard[1] and "Known findings" in Reviewer.made[0].heard[1]
    assert not spec.get("rounds"), "형식이 틀린 라운드는 남지 않는다"


def test_a_stale_round_neither_raises_nor_repeats_a_finding(world):
    pr_spec(world, "fix-s", 7)
    finding = "[P1] a.txt:1 — 틀렸다"

    def pushed_meanwhile(first, text):
        world.hub.push_elsewhere(7)
        return denied([finding], meta(("a.txt", "value is right")))(first, text)

    Reviewer.replies = [pushed_meanwhile, denied([finding], meta(("a.txt", "value is right"))),
                        denied([finding], meta(("a.txt", "value is right", "F1"))), allow, keep()]
    # Not "fixed" the first time: a fix repeated in the next round is PR 8's research trigger.
    Worker.replies = ["```disposition\n" + json.dumps([{"finding": finding, "action": "not-reproduced",
                                                         "evidence": "Ran the trigger; output is correct"}]) + "\n```",
                      fixed((finding, "fixed"))]
    # Several reviews and two real Git repair/push cycles take almost 30s
    # on this Windows host; leave startup margin without weakening assertions.
    spec = looped("fix-s")
    assert spec["state"] == "머지 가능"
    assert [r.get("stale", False) for r in spec["rounds"]] == [True, False, False, False]
    assert "items" not in spec["rounds"][0]
    assert loop.seen(spec) == {"F1": [1, 2]}, "버린 라운드는 반복으로 세지 않는다"


def test_a_round_from_before_profiles_still_reads_and_carries_no_identity(world):
    spec = pr_spec(world, "fix-l", 7)
    path, head = Path(spec["worktree"]), spec["pr"]["head"]
    legacy = {"n": 1, "head": head, "base": "main", "verdict": "deny", "findings": {"P0": 0, "P1": 1, "P2": 0},
              "gate": {"ok": True, "cmd": GATE, "head": head}, "ts": 1.0,
              "disposition": [{"finding": "[P1] a.txt:1 — x", "action": "fixed", "evidence": ""}]}
    spec = specs.update("proj", "fix-l", rounds=[legacy])
    assert loop.issues(spec) == {} and loop.seen(spec) == {}
    text = loop.instruction(spec, path, 2, head, "main", True)
    assert "Profile `code`" in text and "(none with an id yet)" in text and '"action": "fixed"' in text
    assert specs.view(world.repo, spec)["review_profile"] == "code"
    Reviewer.replies = [allow, keep()]
    spec = looped("fix-l")
    assert spec["state"] == "머지 가능" and spec["rounds"][0] == legacy, "옛 라운드는 고쳐 쓰지 않는다"
    assert spec["rounds"][1]["profile"] == "code"


def test_guarded_setup_rechecks_settings_and_binds_one_round(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(loop, "review_model", lambda chosen=None: chosen or "opus")
    monkeypatch.setattr(chat_channels, "codex_models", lambda: [])
    started = []
    monkeypatch.setattr(loop, "drive", lambda lp: started.append(lp.sid))
    spec = pr_spec(world, "guarded", 7, author={"model": "opus", "effort": "medium"})
    url = "/api/specs/guarded/review"
    web = client()

    def setup():
        answer = web.get(url + "/setup")
        assert answer.is_success, answer.text
        return answer.json()

    def start(shown):
        return client().post(url, json={"expected_setup": shown["identity"]})

    def save(**fields):
        response = client().post("/api/loop/settings", json={"rounds": 4, "concurrent": 1, "repo": "proj", **fields})
        assert response.is_success, response.text

    first = setup()
    replacement = {**spec, "history": [{"ts": time.time() + 10}]}
    specs.aside_task("proj", spec)
    specs.save(replacement)
    assert start(first).status_code == 409 and specs.load("proj", "guarded") == replacement
    spec = replacement
    original = loop.kick

    def competing_write(*args, **kwargs):
        save(review_model="sonnet")
        original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(loop, "kick", competing_write)
        assert start(first).status_code == 409 and specs.load("proj", "guarded") == spec
    save(review_model="opus")
    assert first["research"]["source"] == "spec_author" and not Reviewer.made
    before_switch = setup()
    chat.chosen("proj", "next", {"model": "sonnet", "effort": "low"})
    assert start(before_switch).status_code == 409 and specs.load("proj", "guarded") == spec
    assert setup()["research"]["source"] == "project_settings"
    for change in (dict(review_model="sonnet"), dict(review_model="sonnet", review_effort="low"),
                   dict(research_model={"model": "sonnet", "effort": "high"})):
        old = setup()
        save(**change)
        assert start(old).status_code == 409 and specs.load("proj", "guarded") == spec
    for change in (dict(pr={**spec["pr"], "head": "other"}), dict(pr={**spec["pr"], "number": 8}),
                   dict(reviewer={"model": "codex:missing", "effort": ""})):
        old = setup()
        specs.update("proj", "guarded", **change)
        assert start(old).status_code == 409
    missing = setup()
    assert missing["reviewer"]["locked"] and missing["reviewer"]["error"] and start(missing).status_code == 409
    specs.update("proj", "guarded", reviewer={"effort": "high"})
    shown = setup()
    assert shown["reviewer"]["effort_locked"] and shown["reviewer"]["effort"] == "high"
    save(repo="elsewhere", review_model="opus")
    assert not started
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(start, [shown, shown]))
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    loop._loops["proj", "guarded"].thread.join(5)
    assert started == ["guarded"]
    save(review_model="opus")
    queued = specs.load("proj", "guarded")
    assert queued["state"] == "리뷰 대기" and not queued.get("research_model")
    loop._loops.pop(("proj", "guarded"))
    recovered = []
    monkeypatch.setattr(loop, "drive", lambda lp: recovered.append(
        loop.cell(specs.load(lp.repo, lp.sid), Path(queued["worktree"])).model))
    loop.kick("proj", "guarded", automatic=True)
    loop._loops["proj", "guarded"].thread.join(5)
    assert recovered == ["sonnet"]
    assert loop.cell({**queued, "review_again": False}, Path(queued["worktree"])).model == "opus"


def test_review_records_the_fallback_in_the_round_and_progress(world):
    pr_spec(world, "fallback", 7)

    def switched(first, text):
        chat = Reviewer.made[-1]
        chat.intended_model, chat.model = "codex:gpt-6.3-astra", "codex:other"
        return allow(first, text)

    Reviewer.replies = [switched, keep()]
    record = looped("fallback")["rounds"][0]["reviewer"]
    progress = (loop.folder("proj", 7) / "progress.jsonl").read_text(encoding="utf-8")
    for row in (record, json.loads(progress.splitlines()[0])):
        assert row["model"] == row["actual_model"] == "codex:other"
        assert row["fallback_from"] == "codex:gpt-6.3-astra"


def test_review_diff_instructions_follow_astra_fallback_and_recovery(world, monkeypatch):
    spec = pr_spec(world, "routed", 7)
    path = Path(spec["worktree"])
    astra = chat_session.ASTRA
    chat = chat_session.ChatSession(path, model=astra, effort="high", tools=loop.REVIEW_TOOLS)
    monkeypatch.setattr(loop, "review_model", lambda: astra)
    monkeypatch.setattr(loop, "ChatSession", lambda *args, **kwargs: chat)
    monkeypatch.setattr(loop, "DIFF_FILE_LIMIT", 1)
    monkeypatch.setattr(chat, "fallback_available", lambda *_: True)
    guard = chat_session.guard
    monkeypatch.setattr(guard, "settings", lambda: dict(enabled=True, mode="fallback", fallback_model="sonnet",
                                                        fallback_effort="high"))
    states = iter(["healthy", "degraded_luna", "degraded_luna", "healthy"])
    monkeypatch.setattr(guard, "ensure_ready", lambda *a, **k: {"status": next(states)})
    finding = "[P1] a.txt:1 — wrong path"
    sent = []

    def attempt(text, *_):
        n = 1 if len(sent) < 2 else 2
        recorded = order(world, 7, n)
        sent.append((chat.model, text.split("Current request:\n")[-1], recorded))
        if len(sent) == 1:
            yield Event("error", "at capacity")
        else:
            first = recorded.splitlines()[0]
            yield Event("done", deny(finding)(first, text) if n == 1 else allow(first))

    monkeypatch.setattr(chat, "_say", attempt)
    Worker.replies = [fixed((finding, "fixed"))]
    result = looped(spec["id"])
    assert result["state"] == "머지 가능", result.get("stopped")
    assert [model for model, _, _ in sent] == [astra, "sonnet", astra]
    for model, text, recorded in sent:
        assert recorded in text
        assert ("read them with `pr_diff`" in text) == (model == astra)
        assert (str(read_tools.diff_file(path).resolve()) in text) == (model == "sonnet")


def test_the_reviewer_is_its_own_read_only_session_and_a_setting_applies_next_round(world):
    pr_spec(world, "fix-w", 7)
    finding, current = "[P1] a.txt:1 — 틀렸다", ["codex:first"]

    def fix_and_change(path, halt):
        current[0] = "codex:second"   # changed while the round's fix runs
        return fixed((finding, "fixed"))(path, halt)

    Reviewer.replies = [deny(finding), allow, keep()]
    Worker.replies = [fix_and_change]
    with patch.object(loop, "review_model", lambda: current[0]):
        spec = looped("fix-w")
    one, two = (r["reviewer"] for r in spec["rounds"])
    assert (one["model"], two["model"]) == ("codex:first", "codex:second"), "판정마다 그때의 모델"
    assert len(Reviewer.made) == 1 and one["cell"] == two["cell"] and one["session_id"]
    assert one["tools"] == loop.REVIEW_TOOLS and not Reviewer.made[0].rest, "리뷰 셀은 쓰기 권한을 받지 않는다"
    assert one["cell"] not in {w.id for w in Worker.made} and one["session_id"] != "cli-1", "작업 셀과 다른 세션"


# -- rounds --------------------------------------------------------------------------------


def test_an_allow_ends_at_mergeable_and_keeps_the_p2_worth_doing(world):
    spec = pr_spec(world, "fix-a", 7)
    Reviewer.replies = [lambda first, _: f"{first}\n[P2] a.txt:1 — 이름이 모호하다\n머지 허용",
                        keep("a.txt:1 — rename the vague name", korean=["`a.txt` 1행의 이름이 모호해 읽는 사람이 헷갈린다"])]
    spec = looped("fix-a")
    assert spec["state"] == "머지 가능" and spec["rounds"][0]["verdict"] == "allow"
    assert spec["rounds"][0]["findings"] == {"P0": 0, "P1": 0, "P2": 1}
    assert spec["p2"] == ["a.txt:1 — rename the vague name"] and "- `a.txt` 1행의 이름이 모호해 읽는 사람이 헷갈린다" in spec["p2_comment"]
    first = order(world, 7, 1)
    assert first.startswith(f"Round 1 · PR #7 · {spec['pr']['head'][:7]}")
    assert "(first round)" in first and "1 file changed" in first and "passed" in first
    assert order(world, 7, 1, "-result").endswith("머지 허용")
    assert Worker.made == [], "허용이면 작업 셀에 보내지 않는다"
    assert specs.view(world.repo, spec)["approved"] == spec["rounds"][0]["head"]


def test_a_spec_start_made_runs_its_first_round(world):
    """`[시작]` makes a spec with no `rounds` (`specs.card`). Read as
    `spec["rounds"]`, round 1 broke the loop — PR #27 stopped at `KeyError`."""

    pr_spec(world, "fix-r", 7)
    spec = specs.load("proj", "fix-r")
    del spec["rounds"]
    specs.save(spec)
    Reviewer.replies = [allow]
    assert looped("fix-r")["state"] == "머지 가능"


def test_a_pr_the_plan_row_left_behind_goes_into_review_from_the_list(world):
    """The row's turn failed after the pull request went up: nothing kicked the
    loop, and it was neither `멈춤` for `[계속]` nor pickable in the list."""

    pr_spec(world, "fix-p", 7, fault="계획 행을 고칠 턴을 보내지 못했다")
    web = client()
    assert next(r for r in web.get("/api/prs").json()["rows"] if r["number"] == 7)["pickable"]
    Reviewer.replies = [allow]
    assert web.post("/api/loops", json={"prs": [7]}).json()["results"] == [{"number": 7, "id": "fix-p"}]
    waited(lambda: not loop._loops)
    spec = specs.load("proj", "fix-p")
    assert spec["state"] == "머지 가능" and spec["fault"] is None
    pr_spec(world, "fix-q", 8)
    assert loop.refusal({}, specs.load("proj", "fix-q")) == "", "a published PR waits for this request (#72)"
    pr_spec(world, "fix-r", 9, fault="계획 행 커밋의 push 실패", plan_commit="asked")
    assert "계획 행 커밋이 아직" in loop.refusal({}, specs.load("proj", "fix-r")), "never the head without the row"


def test_two_prs_from_one_branch_name_the_one_that_owns_the_spec(world):
    """rfg_rag #18 (into dev) and #19 (into main) shared one branch: #19 sat
    at `이미 PR #19`, and #18 was pickable only to fail on the spec's name."""

    pr_spec(world, "fix-twin", 19)
    world.hub.open(18, "fix-twin", base="dev")
    web = client()
    rows = {r["number"]: r for r in web.get("/api/prs").json()["rows"]}
    assert rows[19]["pickable"]
    assert not rows[18]["pickable"] and "PR #19" in rows[18]["why"]
    assert "PR #19" in web.post("/api/loops", json={"prs": [18]}).json()["results"][0]["error"]


def test_deleting_a_worktree_takes_its_unmerged_spec_off_the_rail(world):
    """Kept, the spec stood on the rail with no worktree under it."""

    web = client()
    spec = pr_spec(world, "fix-d", 7)
    specs.update("proj", "fix-d", state="멈춤", stopped={"reason": "사람이 멈춤", "detail": ""})
    web.post("/api/worktrees/remove", json={"path": spec["worktree"], "force": True}).raise_for_status()
    assert specs.load("proj", "fix-d") is None
    assert list((specs.SPECS / "proj" / "dropped").glob("fix-d.*.json")), "지우지 않고 치운다"
    assert "fix-d" not in [s["id"] for s in web.get("/api/specs").json()["specs"]]
    assert next(r for r in web.get("/api/prs").json()["rows"] if r["number"] == 7)["pickable"], "PR 은 남는다"
    merged = pr_spec(world, "fix-e", 8)
    specs.update("proj", "fix-e", state="머지됨")
    web.post("/api/worktrees/remove", json={"path": merged["worktree"], "force": True}).raise_for_status()
    assert specs.load("proj", "fix-e")["state"] == "머지됨", "머지된 명세는 P2 를 들고 남는다"


def test_a_refusal_goes_to_the_work_cell_through_the_gate_and_up(world):
    """The gate fails once after the fix and is sent back with its tail; the
    second run passes, the fix is pushed, and the next round names it all."""

    mapped(world, "*", command="python gate.py round")
    pr_spec(world, "fix-b", 7)
    finding = "[P1] a.txt:1 — 값이 틀렸다"
    Reviewer.replies = [deny(finding, "[P2] b.txt:2 — 이름"), allow, keep()]
    Worker.replies = [fixed((finding, "fixed"), broken=True), unbroken, REPORTED]
    spec = looped("fix-b")
    assert spec["state"] == "머지 가능" and [r["verdict"] for r in spec["rounds"]] == ["deny", "allow"]
    heard = Worker.made[-1].heard
    assert "[P1] a.txt:1" in heard[0] and "b.txt:2" not in heard[0], "P2 는 작업 셀에 보내지 않는다"
    assert "python gate.py" in heard[1] and "failed" in heard[1]
    assert "current-head `done-report`" in heard[1] and "newly committed HEAD" in heard[2] and len(heard) == 3
    assert spec["report_at"]["head"] == spec["rounds"][1]["head"]
    assert world.hub.head(7) == git(Path(spec["worktree"]), "rev-parse", "HEAD"), "고친 것이 올라갔다"
    second = order(world, 7, 2)
    assert '"action": "fixed"' in second and "Since round 1" in second
    assert "- [P2] b.txt:2 — 이름" in second.split("## Deferred P2")[1]
    assert spec["rounds"][0]["disposition"][0]["finding"] == finding


@pytest.mark.parametrize("early", ["", "Tests are still running.", "claimed-fixed", "partial", "unsupported-disagree", "errored"])
def test_the_next_review_waits_for_a_complete_correction_and_published_head(world, monkeypatch, early):
    spec = pr_spec(world, "repair-pending", 7)
    finding = "[P1] a.txt:1 — incomplete repair"
    other = "[P1] b.txt:2 — another pending finding"
    if early == "claimed-fixed":
        early = "```disposition\n" + json.dumps([
            {"finding": f, "action": "fixed", "evidence": "claimed done"} for f in (finding, other)]) + "\n```"
    elif early == "partial":
        early = fixed((finding, "fixed"))
    elif early == "unsupported-disagree":
        early = "```disposition\n" + json.dumps([
            {"finding": f, "action": "disagree", "evidence": ""} for f in (finding, other)]) + "\n```"
    elif early == "errored":
        early = fixed((finding, "fixed"), (other, "fixed"))
        say = Worker.say

        def interrupted(worker, text, halt=None):
            if not worker.heard:
                yield Event("error", "Provider stream interrupted", {}, worker.id)
            yield from say(worker, text, halt)

        monkeypatch.setattr(Worker, "say", interrupted)
    entered, release = threading.Event(), threading.Event()

    def finish_repair(path, halt):
        entered.set()
        assert release.wait(120), "The fixture did not finish the correction"
        return fixed((finding, "fixed"), (other, "fixed"))(path, halt)

    Reviewer.replies = [deny(finding, other), allow]
    Worker.replies = [early, finish_repair]
    loop.kick("proj", spec["id"])
    try:
        waited(lambda: entered.is_set() or not loop._loops, seconds=15)
        assert entered.is_set(), "The loop advanced without continuing the incomplete correction"
        pending = specs.load("proj", spec["id"])
        assert pending["state"] == "고치는 중 R1" and len(pending["rounds"]) == 1
        assert not (loop.folder("proj", 7) / "round-2.md").exists()
        assert world.hub.head(7) == spec["pr"]["head"]
        assert len(Reviewer.made[0].heard) == 1
    finally:
        release.set()
        waited(lambda: not loop._loops)
    complete = specs.load("proj", spec["id"])
    assert complete["state"] == "머지 가능" and len(complete["rounds"]) == 2
    assert complete["rounds"][1]["head"] != complete["rounds"][0]["head"]
    assert complete["rounds"][1]["head"] == world.hub.head(7)


REFUSAL = "This request was blocked by our safety systems. Reason: Potentially unintended activity."


def refusing(monkeypatch, times, shape="error"):
    """`Worker.say` refusing its first `times` turns whole, in either shape the CLI reports: an API
    error, or the parser's failed `done` whose text is its notice alone (an empty result)."""

    say, refusals = Worker.say, [REFUSAL] * times

    def refused(worker, text, halt=None):
        if refusals:
            worker.heard.append(text)
            refusals.pop()
            yield (Event("error", REFUSAL, {}, worker.id) if shape == "error" else
                   Event("done", CUT, {"error": True, "refused": True, "answer": "", "session_id": "cli-1"}, worker.id))
            return
        yield from say(worker, text, halt)

    monkeypatch.setattr(Worker, "say", refused)


@pytest.mark.parametrize("shape", ["error", "done"])
def test_a_refused_repair_goes_once_more_in_a_new_conversation_on_the_same_cell(world, monkeypatch, shape):
    """A cut that a fresh context clears (claude-code #84821) no longer stops the loop; the new
    conversation keeps the spec's model and effort, never the CLI's defaults, and never carries the
    parser's notice (PR #275 R3)."""

    spec = pr_spec(world, f"repair-refused-{shape}", 7)
    specs.update("proj", spec["id"], cell={"model": "opus", "effort": "high", "fast": False})
    finding = "[P0] a.txt:1 — history still holds records"
    refusing(monkeypatch, 1, shape)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"))]
    assert looped(spec["id"])["state"] == "머지 가능"
    first, fresh = Worker.made[0], Worker.made[-1]
    assert sum(len(w.heard) for w in Worker.made) == 2 and fresh is not first
    assert (fresh.model, fresh.effort) == (first.model, first.effort) == ("opus", "high")
    assert fresh.system.startswith(specs.system(Path(spec["worktree"])))
    # A classifier reading the whole context flags talk of an earlier flag: the handoff never repeats it.
    assert "## Why this conversation is new" in fresh.system and "safety" not in fresh.system
    assert "- Asked: Review round 1 refused the merge" in fresh.system
    assert "safety" not in fresh.heard[0] and "previous conversation stopped" in fresh.heard[0]
    # Past the screen's 200 rows the conversation keeps its handoff and its session.
    path = Path(spec["worktree"])
    for _ in range(101):
        work.remember(path, "user", "continue")
        work.remember(path, "assistant", "done", session_id="cli-1", provider="claude")
    assert work.session(path, "claude:default", "") is fresh


def test_a_repair_refused_again_in_its_new_conversation_stops_and_resumes_fresh(world, monkeypatch):
    spec = pr_spec(world, "repair-refused-twice", 7)
    finding = "[P0] a.txt:1 — history still holds records"
    refusing(monkeypatch, 2)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"))]
    stopped = looped(spec["id"])
    assert stopped["state"] == "멈춤" and stopped["stopped"]["reason"] == loop.Why.EXTERNAL.value
    assert "안전 정책" in stopped["stopped"]["detail"] and REFUSAL in stopped["stopped"]["detail"]
    assert sum(len(w.heard) for w in Worker.made) == 2
    last = Worker.made[-1]

    client().post(f"/api/specs/{spec['id']}/resume", json={}).raise_for_status()
    waited(lambda: not loop._loops)
    assert Worker.made[-1] is not last and Worker.made[-1].session_id is None
    assert specs.load("proj", spec["id"])["state"] == "머지 가능"


CUT ="A response was blocked by our safety systems (stop_reason: refusal); the turn went on without it.\n\n"


def cut(monkeypatch, cls):
    """`cls.say` as a provider that cut one response of every turn, which went on to its reply: the
    done event the chat parser makes then."""

    say = cls.say

    def told(cell, text, halt=None):
        for ev in say(cell, text, halt):
            if ev.kind == "done":
                ev.meta = {**ev.meta, "error": True, "refused": True, "answer": ev.text}
                ev.text = CUT + ev.text
            yield ev

    monkeypatch.setattr(cls, "say", told)


QUOTING = 'Committed sample.py as a1b2c3d; the fixture text is "blocked by our safety systems"; push pending.'


@pytest.mark.parametrize("cut,failed,result", [
    (True, False, QUOTING), (False, False, QUOTING),          # an answer, behind the parser's notice or not
    (False, True, REFUSAL), (True, True, REFUSAL),            # a failed result, alone or after a cut
    (False, True, "API Error: 400 " + json.dumps({"error": {"message": REFUSAL}})),
    (False, True, REFUSAL.replace(" Reason:", "\nReason:")),
])
def test_a_handoff_carries_the_answer_and_never_a_failed_result(tmp_path, monkeypatch, cut, failed, result):
    """PR #275 R4–R6: through the real parser and record writer, the handoff keeps an answer even when
    it quotes the notice's words, and carries nothing of a failed result in whatever form it comes."""

    cell = chat_session.ChatSession(tmp_path, model="opus", effort="high")
    if cut:
        cell._events.put({"type": "stream_event", "event": {
            "type": "message_delta", "delta": {"stop_reason": "refusal"}}})
    cell._events.put({"type": "result", "is_error": failed, "result": result, "session_id": "sample"})
    rows = []
    monkeypatch.setattr(work, "remember", lambda path, role, text, **extra: rows.append(
        {"role": role, "text": text, **extra}))
    monkeypatch.setattr(work, "recall", lambda *_: rows[:])
    with patch.object(cell, "say", return_value=iter([list(cell._drain())[-1]])), \
         patch.object(work, "steps", return_value=[]), patch.object(work, "dispatch"), \
         patch.object(work, "notice"), patch.object(work.errorlog, "record"), patch.object(specs, "check"):
        work.run_turn(tmp_path, work.Run(cell), "Complete the sample task.", lambda: None)
    context = work.handoff(rows, "claude")
    assert "stop_reason" not in context and "Reason:" not in context and "Potentially" not in context
    assert ("- Answered: " + QUOTING in context) if not failed else ("safety" not in context)


def test_a_repair_turn_that_went_on_past_a_cut_response_is_judged_by_its_answer(world, monkeypatch):
    """PR #272 R1: one response of the repair turn was cut, the turn went on to a complete
    disposition, and the loop stopped anyway."""

    spec = pr_spec(world, "repair-cut-complete", 7)
    finding = "[P1] a.txt:1 — wrong path"
    cut(monkeypatch, Worker)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"))]
    assert looped(spec["id"])["state"] == "머지 가능"


def test_a_repair_turn_cut_short_of_its_disposition_goes_once_more_then_stops(world, monkeypatch):
    spec = pr_spec(world, "repair-cut-short", 7)
    finding = "[P1] a.txt:1 — wrong path"
    cut(monkeypatch, Worker)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = ["Not repaired.", "Still not repaired."]
    stopped = looped(spec["id"])
    assert stopped["state"] == "멈춤" and stopped["stopped"]["reason"] == loop.Why.EXTERNAL.value
    assert "새 대화로 한 번 더" in stopped["stopped"]["detail"]
    asked = [w for w in Worker.made if w.heard]
    assert [len(w.heard) for w in asked] == [1, 1], "each in its own conversation"
    # PR #275 R3: the answer is carried into the new conversation, the parser's notice is not.
    assert "Not repaired." in asked[1].system and "safety" not in asked[1].system


def test_a_repair_refused_after_it_committed_still_owes_its_cleanup_in_the_retry(world, monkeypatch):
    """PR #275 R3: the first turn committed code and was refused, so the retry measured from the
    repaired HEAD and was let off its cleanup report."""

    from main import sweep

    spec = pr_spec(world, "repair-refused-committed", 7)
    finding = "[P1] a.txt:1 — wrong path"
    say, first = Worker.say, [True]

    def committed_then_refused(worker, text, halt=None):
        if first:
            first.pop()
            worker.heard.append(text)
            commit(worker.path, "partial.txt")
            yield Event("done", CUT, {"error": True, "refused": True, "answer": "", "session_id": "cli-1"}, worker.id)
            return
        yield from say(worker, text, halt)

    monkeypatch.setattr(Worker, "say", committed_then_refused)
    Reviewer.replies = [deny(finding), allow]
    disposed = json.dumps([{"finding": finding, "action": "fixed", "evidence": "test_path passed"}])
    answer = "고쳤다.\n\n```disposition\n" + disposed + "\n```"
    Worker.replies = [answer, CLEANED + answer]   # `OWED` asks for the report and the disposition again
    done = looped(spec["id"])
    heard = [text for w in Worker.made for text in w.heard]
    assert len(heard) == 3 and sweep.OWED in heard[2]
    assert done["state"] == "머지 가능" and done["test_cleanup"]


def test_a_cut_repair_owing_its_cleanup_report_is_never_asked_for_it_in_that_conversation(world, monkeypatch):
    """PR #275 R1: the cleanup follow-up went back to the conversation that was cut."""

    spec = pr_spec(world, "repair-cut-owing", 7)
    finding = "[P1] a.txt:1 — wrong path"
    cut(monkeypatch, Worker)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"), cleanup="")]
    stopped = looped(spec["id"])
    assert stopped["stopped"]["reason"] == loop.Why.EXTERNAL.value
    assert [len(w.heard) for w in Worker.made if w.heard] == [1, 1]
    assert stopped["cleanup_owed"], "PR #275 R2: a resumed repair still owes the report"


def test_a_review_cut_short_of_its_p2_pick_keeps_every_p2_unasked(world, monkeypatch):
    """PR #275 R2: the P2 pick went to the review cell the cut had closed, resuming its conversation."""

    spec = pr_spec(world, "review-cut-p2", 7)
    cut(monkeypatch, Reviewer)
    Reviewer.replies = [lambda first, _: f"{first}\n[P2] a.txt:1 — 이름이 모호하다\n머지 허용"]
    done = looped(spec["id"])
    assert done["state"] == "머지 가능" and done["p2"] == ["[P2] a.txt:1 — 이름이 모호하다"]
    assert sum(len(r.heard) for r in Reviewer.made) == 1


@pytest.mark.parametrize("replies, merged, asked", [([allow], True, [1]), (["Partial review.", allow], True, [1, 1]),
                                                    (["Partial review."] * 2, False, [1, 1])])
def test_a_review_that_went_on_past_a_cut_response_is_read_or_asked_once_more_anew(world, monkeypatch, replies,
                                                                                   merged, asked):
    spec = pr_spec(world, f"review-cut-{len(asked)}{int(merged)}", 7)
    cut(monkeypatch, Reviewer)
    Reviewer.replies = list(replies)
    done = looped(spec["id"])
    assert done["state"] == "머지 가능" if merged else done["stopped"]["reason"] == loop.Why.EXTERNAL.value
    assert [len(r.heard) for r in Reviewer.made if r.heard] == asked, "each in its own conversation"


def test_a_refused_review_goes_once_more_in_a_new_review_conversation_from_its_handoff(world, monkeypatch):
    spec = pr_spec(world, "review-refused", 7)
    finding = "[P1] a.txt:1 — wrong path"
    say, calls = Reviewer.say, []

    def refused(cell, text, halt=None):
        calls.append(text)
        if len(calls) == 2:   # round 2's first turn
            cell.heard.append(text)
            yield Event("error", REFUSAL, {})
            return
        yield from say(cell, text, halt)

    monkeypatch.setattr(Reviewer, "say", refused)
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"))]
    assert looped(spec["id"])["state"] == "머지 가능" and len(calls) == 3
    assert "[.omm] Absent:" in calls[0] and "[.omm] Absent:" not in calls[1]
    assert calls[2].startswith(calls[1] + "\n\n"), "the round's own instruction, in the new conversation"
    assert calls[2].endswith("[.omm] Absent: no .omm/ directory in this repository. Verify structure directly from code."), \
        "the fresh review cell re-anchors .omm once"
    first, fresh = Reviewer.made[0], Reviewer.made[-1]
    stamp, handoff = (loop.folder("proj", 7) / "handoff.md").read_text(encoding="utf-8").split("\n", 1)
    assert stamp == f"<!-- provider: {deepseek.of(first)} -->"
    assert "safety" not in handoff and f'"id": "{spec["id"]}"' in handoff and finding in handoff
    assert fresh is not first and handoff in fresh.system and stamp not in fresh.system and fresh.heard == [calls[2]]
    assert (fresh.model, fresh.effort) == (first.model, first.effort)
    # The same file stamped for another provider never reaches this reviewer: its excerpts stay with whoever refused.
    (loop.folder("proj", 7) / "handoff.md").write_text(f"<!-- provider: other -->\n{handoff}", encoding="utf-8")
    later = specs.load("proj", spec["id"])
    loop.close_cell("proj", 7)   # a fresh conversation reads the file again
    assert handoff not in loop.cell(later, Path(later["worktree"])).system


def test_a_reviewer_lost_on_retry_keeps_the_requested_re_review(world, monkeypatch):
    spec = pr_spec(world, "review-again-lost", 7)
    specs.update("proj", spec["id"], review_again=True)
    built, real = [], loop.cell

    def cell(s, p, *a, **k):   # the retry's fresh cell finds its model gone
        built.append(s["id"])
        if len(built) > 1:
            raise RuntimeError("저장소 리뷰 모델 codex:gone 이 모델 목록에 없다")
        return real(s, p, *a, **k)

    def refused(c, text, halt=None):
        c.heard.append(text)
        yield Event("error", REFUSAL, {})

    monkeypatch.setattr(loop, "cell", cell)
    monkeypatch.setattr(Reviewer, "say", refused)
    after = looped(spec["id"])
    assert len(built) == 2 and after["state"] == "멈춤" and after.get("review_again") is True


def test_a_review_turn_never_goes_to_a_task_another_request_stopped(world):
    spec = pr_spec(world, "review-stopped-meanwhile", 7)
    loop.stop(None, "proj", spec["id"], loop.Why.WRONG_BASE, "fixture", source=re.compile(".*"))
    assert specs.load("proj", spec["id"])["state"] == "멈춤"
    lp, chat = loop.Loop("proj", spec["id"]), Reviewer("fixture")
    with pytest.raises(RuntimeError, match="리뷰 중이 아니다"):
        loop.ask(lp, chat, "Review.")
    assert chat.heard == [] and not loop.work._busy   # nothing sent, the checkout let go


def test_a_restatement_carries_the_server_instruction_never_a_path_from_the_text(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "brief", lambda spec: "SPEC\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)   # the diff file lives in `.git`
    decoy = tmp_path / "round-9.md"
    decoy.write_text("DECOY", encoding="utf-8")
    instruction = "Round 1 · PR #7 · abcdef0\n\n## `gh pr diff 7`\n\n```diff\n+x\n```\n\n## Report\nREPORT\n"
    retry = f"Your answer could not be read: id `{decoy}`. Answer in the shape `{tmp_path / 'round-1.md'}` gives."
    out = loop.restated({}, tmp_path, retry, instruction)
    assert "DECOY" not in out and "Round 1 · PR #7" in out and "REPORT" in out and "```diff" not in out


def test_a_compaction_restates_the_unfinished_spec_into_the_running_turn(world, monkeypatch):
    spec = pr_spec(world, "repair-compacted", 7)
    finding = "[P1] a.txt:1 — wrong path"
    for cls in (Worker, Reviewer):
        def compacting(cell, text, halt=None, say=cls.say):
            yield Event("compaction", "Context compaction completed", {"phase": "completed"}, cell.id)
            yield from say(cell, text, halt)

        monkeypatch.setattr(cls, "say", compacting)
        monkeypatch.setattr(cls, "steer", lambda cell, text: cell.heard.append(text) or True, raising=False)
    Reviewer.replies = ["Not a review.", deny(finding), allow]   # round 1's second attempt is a format retry
    Worker.replies = [fixed((finding, "fixed"))]
    assert looped(spec["id"])["state"] == "머지 가능"
    for made in (Worker.made, Reviewer.made):
        restated = [t for c in made for t in c.heard if t.startswith("The context was just compacted.")]
        assert restated and all(f'"id": "{spec["id"]}"' in t for t in restated)
    # The reviewer cannot read the recorded round file: its instruction comes back, the diff does not,
    # on a format retry too.
    reviews = [t for c in Reviewer.made for t in c.heard if t.startswith("The context was just compacted.")]
    assert len(reviews) == 3 and any("could not be read" in t for t in reviews)
    assert all(re.search(r"Round \d · PR #7", t) and "## Report" in t and "```diff" not in t for t in reviews)


@pytest.mark.parametrize("stored", ["pending", "partial", "stale"])
def test_resume_finishes_the_pending_correction_before_requesting_another_review(world, stored):
    spec = pr_spec(world, "repair-resume", 7)
    finding = "[P1] a.txt:1 — incomplete repair"
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = ["", ""]
    pending = looped(spec["id"])
    assert pending["state"] == "멈춤" and len(pending["rounds"]) == 1
    assert pending["rounds"][0]["disposition"] is None
    assert not (loop.folder("proj", 7) / "round-2.md").exists()
    stale = None
    if stored == "partial":
        specs.update("proj", spec["id"], rounds=[{**pending["rounds"][0], "disposition": []}])
    elif stored == "stale":
        stale = {**pending["rounds"][0], "n": 2, "stale": True}
        specs.update("proj", spec["id"], rounds=[*pending["rounds"], stale])
    Worker.replies = [fixed((finding, "fixed"))]
    client().post(f"/api/specs/{spec['id']}/resume", json={}).raise_for_status()
    waited(lambda: not loop._loops)
    complete = specs.load("proj", spec["id"])
    assert complete["state"] == "머지 가능" and len(loop.counted(complete)) == 2
    assert "round 1" in Worker.made[-1].heard[-1]
    assert loop.counted(complete)[1]["head"] != complete["rounds"][0]["head"]
    if stale:
        assert complete["rounds"][1] == stale and len(complete["rounds"]) == 3


@pytest.mark.parametrize("identity", [False, True])
@pytest.mark.parametrize("ambiguous", [False, True])
def test_same_line_findings_need_separate_correction_reports_before_the_next_review(world, identity, ambiguous):
    spec = pr_spec(world, "same-line-repair", 7)
    findings = ["[P1] a.py:10 — validate input", "[P1] a.py:10 — close connection"]
    Reviewer.replies = [denied(findings, meta(("a", "input"), ("a", "connection"))) if identity else deny(*findings), allow]

    def report(entries):
        return "```disposition\n" + json.dumps([
            {"finding": f, "action": "not-reproduced", "evidence": f"Ran the trigger for {f}"} for f in entries]) + "\n```"

    entered, release = threading.Event(), threading.Event()

    def complete(_path, _halt):
        entered.set()
        assert release.wait(120)
        return report(findings)

    Worker.replies = [report(["[P1] a.py:10 — this location" if ambiguous else findings[0]]), complete]
    loop.kick("proj", spec["id"])
    try:
        waited(lambda: entered.is_set() or not loop._loops)
        assert entered.is_set(), "One location-based disposition incorrectly completed two findings"
        pending = specs.load("proj", spec["id"])
        assert pending["state"] == "고치는 중 R1" and len(pending["rounds"]) == 1
        assert not (loop.folder("proj", 7) / "round-2.md").exists()
        assert world.hub.head(7) == spec["pr"]["head"]
    finally:
        release.set()
        waited(lambda: not loop._loops)
    finished = specs.load("proj", spec["id"])
    assert finished["state"] == "머지 가능" and len(finished["rounds"]) == 2
    assert all(f["disposition"] == "not-reproduced" for f in finished["rounds"][0]["items"])
    assert world.hub.head(7) == spec["pr"]["head"]


def test_a_code_repair_owes_its_test_cleanup_report_before_the_next_review(world):
    spec = pr_spec(world, "repair-cleanup", 7)
    finding = "[P1] a.txt:1 — wrong path"
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [fixed((finding, "fixed"), cleanup=""), fixed((finding, "fixed"))]
    complete = looped(spec["id"])
    assert complete["state"] == "머지 가능" and len(complete["rounds"]) == 2
    assert "test-cleanup" in Worker.made[-1].heard[0], "the repair turn asks for the report"
    assert "test-cleanup" in Worker.made[-1].heard[1], "a missing report is asked for once more"
    assert complete["test_cleanup"] == {"audited": ["test_fix.py"], "removed": []}

    spec = pr_spec(world, "repair-no-cleanup", 8)
    Reviewer.replies = [deny(finding)]
    Worker.replies = [fixed((finding, "fixed"), cleanup=""), fixed((finding, "fixed"), cleanup="")]
    stopped = looped(spec["id"])
    assert stopped["state"] == "멈춤" and "test-cleanup" in stopped["stopped"]["detail"]


@pytest.mark.parametrize("action", ["disagree", "not-reproduced"])
def test_evidence_backed_correction_without_a_code_change_can_be_reviewed(world, action):
    spec = pr_spec(world, "repair-no-change", 7)
    finding = "[P1] a.txt:1 — alleged defect"
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = ["```disposition\n" + json.dumps([
        {"finding": finding, "action": action, "evidence": "Ran the reported trigger; output is correct"}]) + "\n```"]
    complete = looped(spec["id"])
    assert complete["state"] == "머지 가능" and len(complete["rounds"]) == 2
    assert complete["rounds"][0]["disposition"][0]["action"] == action
    assert complete["rounds"][1]["head"] == spec["pr"]["head"] == world.hub.head(7)
    assert len(Worker.made[0].heard) == 1


ASK = ("Which split?\n\n```choices\n" + json.dumps({"question": "Which split?", "options": [
    {"label": "Explicit roles (Recommended)"}, {"label": "Reject ambiguous rows"}]}) + "\n```")


def test_a_repair_turn_that_asks_waits_for_the_person_then_goes_on(world, monkeypatch):
    """Codex asks by ending its turn on `choices`: nothing is sent again until
    the person answers, and the loop goes on by itself once that turn ends."""

    notices = []
    monkeypatch.setattr(work, "notice", lambda title, body: notices.append(title))
    spec = pr_spec(world, "repair-asks", 7)
    finding = "[P1] a.txt:1 — ambiguous rows"
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [ASK, "Explicit roles, then.", fixed((finding, "fixed"))]
    stopped = looped(spec["id"])
    assert stopped["state"] == "멈춤" and stopped["stopped"]["reason"] == "작업 에이전트의 질문"
    assert "에이전트가 답을 기다린다" in notices
    assert len(Worker.made[0].heard) == 1, "the question is not answered by sending the correction again"
    client().post("/api/work/say", json={"model": "claude:default", "path": spec["worktree"], "text": "Explicit roles"}).raise_for_status()
    waited(lambda: specs.load("proj", spec["id"])["state"] == "머지 가능")
    heard = Worker.made[0].heard
    assert heard[1] == "Explicit roles" and finding in heard[2], "after the answer, the same round's correction"


def test_an_answer_that_asks_again_keeps_the_loop_waiting(world):
    spec = pr_spec(world, "repair-asks-again", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK, ASK]
    looped(spec["id"])
    client().post("/api/work/say", json={"model": "claude:default", "path": spec["worktree"], "text": "Neither"}).raise_for_status()
    waited(lambda: not work._turns)   # the answer's thread, past anything it would start
    again = specs.load("proj", spec["id"])
    assert again["state"] == "멈춤" and again["stopped"]["reason"] == "작업 에이전트의 질문"
    assert len(Worker.made[0].heard) == 2 and ("proj", spec["id"]) not in loop._loops


def test_the_question_is_a_stop_before_the_worktree_is_let_go(world):
    """An answer could otherwise start, and end, while the loop has not yet
    written the stop (#193 round 1): the turn's record is kept while it still
    holds the worktree, and the stop is there by then."""

    spec = pr_spec(world, "repair-asks-early", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK]
    seen, real = [], work.remember

    def remember(path, role, text, **kwargs):
        if role == "assistant":
            seen.append((specs.load("proj", spec["id"])["state"], str(path) in work._busy))
        return real(path, role, text, **kwargs)

    with patch.object(work, "remember", side_effect=remember):
        looped(spec["id"])
    assert seen == [("멈춤", True)]


def test_an_answer_stopped_while_it_is_recorded_does_not_go_on(world):
    spec = pr_spec(world, "answer-stopped", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK, "Explicit roles, then."]
    looped(spec["id"])
    entered, go, real = threading.Event(), threading.Event(), work.remember

    def remember(path, role, text, **kwargs):
        if role == "assistant":
            entered.set()
            assert go.wait(15)
        return real(path, role, text, **kwargs)

    with patch.object(work, "remember", side_effect=remember), patch.object(loop, "proceed") as proceed:
        try:
            work.say(work.Order(model="claude:default", path=spec["worktree"], text="Explicit roles"))
            assert entered.wait(15)
            run = work._runs[spec["worktree"]]
            client().post("/api/work/stop", json={"path": spec["worktree"], "turn": run.turn}).raise_for_status()
        finally:
            go.set()
        waited(lambda: not work._turns)
    assert not proceed.called


def test_a_queued_instruction_that_asks_again_keeps_the_loop_waiting(world):
    spec = pr_spec(world, "queued-asks", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK, "First answer accepted.", ASK]
    looped(spec["id"])
    entered, go, real = threading.Event(), threading.Event(), work.remember

    def remember(path, role, text, **kwargs):
        if role == "assistant" and text == "First answer accepted.":
            entered.set()
            assert go.wait(15)
        return real(path, role, text, **kwargs)

    with patch.object(work, "remember", side_effect=remember):
        try:
            work.say(work.Order(model="claude:default", path=spec["worktree"], text="First answer"))
            assert entered.wait(15)
            run = work._runs[spec["worktree"]]
            client().post("/api/work/queue", json={"model": "claude:default", "path": spec["worktree"], "turn": run.turn,
                                                   "text": "Another instruction"}).raise_for_status()
        finally:
            go.set()
        waited(lambda: len(Worker.made[0].heard) == 3 and not work._turns)
    waited(lambda: ("proj", spec["id"]) not in loop._loops)
    again = specs.load("proj", spec["id"])
    assert again["state"] == "멈춤" and again["stopped"]["reason"] == "작업 에이전트의 질문"
    assert len(Worker.made[0].heard) == 3, "no correction is sent past the new question"


def test_an_older_answer_does_not_resume_past_a_newer_question(world):
    """The answer's resume runs after it let the worktree go: a newer turn can
    start, ask again and end before it (#193 round 2)."""

    spec = pr_spec(world, "newer-asks", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK, "First answer accepted.", ASK]
    looped(spec["id"])
    entered, go, real = threading.Event(), threading.Event(), loop.answered

    def answered(*args):
        entered.set()
        assert go.wait(15)
        return real(*args)

    with patch.object(loop, "answered", side_effect=answered):
        try:
            work.say(work.Order(model="claude:default", path=spec["worktree"], text="First answer"))
            assert entered.wait(15)
            work.say(work.Order(model="claude:default", path=spec["worktree"], text="Another instruction"))
            newer = work._runs[spec["worktree"]]
            waited(lambda: newer.done)
        finally:
            go.set()
        waited(lambda: not work._turns)
    waited(lambda: ("proj", spec["id"]) not in loop._loops)
    again = specs.load("proj", spec["id"])
    assert again["state"] == "멈춤" and again["stopped"]["reason"] == "작업 에이전트의 질문"
    assert len(Worker.made[0].heard) == 3


@contextmanager
def leaving(spec: dict):
    """The spec's loop stopped on a question, its halted thread kept from
    leaving until `leave` is set; `joined` lists the threads that wait for it."""

    exiting, leave, joined, real_step, old = threading.Event(), threading.Event(), [], loop.step, None

    def step(lp):
        result = real_step(lp)
        if lp is old and lp.halt.is_set():
            exiting.set()
            assert leave.wait(INTEGRATION_WAIT)
        return result

    with patch.object(loop, "step", side_effect=step):
        try:
            loop.kick("proj", spec["id"])
            old = loop._loops[("proj", spec["id"])]
            assert exiting.wait(INTEGRATION_WAIT)
            real_join = old.thread.join

            def join(timeout=None):
                joined.append(threading.current_thread())
                return real_join(timeout)

            with patch.object(old.thread, "join", side_effect=join):
                yield leave, joined, old
        finally:
            leave.set()


def test_a_question_while_the_halted_loop_is_leaving_is_not_run_past(world):
    """The resume waits for the halted loop to leave; a turn that starts and
    asks during that wait is seen once it holds the worktree (#193 round 3)."""

    spec = pr_spec(world, "asks-during-join", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK, "First answer accepted.", ASK]
    with leaving(spec) as (leave, joined, old):
        work.say(work.Order(model="claude:default", path=spec["worktree"], text="First answer"))
        waited(lambda: joined)
        work.say(work.Order(model="claude:default", path=spec["worktree"], text="Another instruction"))
        newer = work._runs[spec["worktree"]]
        waited(lambda: newer.done)
        leave.set()
        waited(lambda: not old.thread.is_alive() and not work._turns)
    again = specs.load("proj", spec["id"])
    assert again["state"] == "멈춤" and again["stopped"]["reason"] == "작업 에이전트의 질문"
    assert len(Worker.made[0].heard) == 3, "no correction is sent past the newer question"


def test_the_newest_answer_resumes_when_a_stale_one_takes_the_hold_first(world):
    """Two answers wait for the halted loop; the stale one's check holds the
    worktree a moment, and the newest waits it out instead of giving up (#193 round 4)."""

    spec = pr_spec(world, "answers-race", 7)
    finding = "[P1] a.txt:1 — ambiguous rows"
    Reviewer.replies = [deny(finding), allow]
    Worker.replies = [ASK, "First answer accepted.", "Latest answer accepted.", fixed((finding, "fixed"))]
    stale_turn, stale_go, real_hold, real_answered = threading.Event(), threading.Event(), loop.hold, loop.answered

    def hold(*args, **kwargs):
        # The newest tries only once the stale one holds the worktree, or has left.
        me = threading.current_thread()
        if len(joined) == 2 and me is joined[1]:
            assert stale_turn.wait(INTEGRATION_WAIT)
        release = real_hold(*args, **kwargs)
        if joined and me is joined[0]:
            stale_turn.set()
            assert stale_go.wait(INTEGRATION_WAIT)
        return release

    def answered(*args):
        try:
            return real_answered(*args)
        finally:
            if joined and threading.current_thread() is joined[0]:
                stale_turn.set()

    with leaving(spec) as (leave, joined, _), patch.object(loop, "hold", side_effect=hold), \
            patch.object(loop, "answered", side_effect=answered):
        try:
            work.say(work.Order(model="claude:default", path=spec["worktree"], text="First answer"))
            waited(lambda: len(joined) == 1)
            work.say(work.Order(model="claude:default", path=spec["worktree"], text="Latest answer"))
            waited(lambda: len(joined) == 2)
            leave.set()
            assert stale_turn.wait(INTEGRATION_WAIT)
            time.sleep(0.5)   # the newest's first try, against a stale hold if there is one
            stale_go.set()
            waited(lambda: specs.load("proj", spec["id"])["state"] == "머지 가능")
        finally:
            stale_go.set()
    assert len(Worker.made[0].heard) == 4


def test_an_answer_that_revises_the_spec_and_asks_again_waits_for_the_person(world):
    """A revision sends the spec back to `작업 중`, where a missing done report
    is asked for once by itself (#194); a turn that asks is not (#193 round 6)."""

    spec = pr_spec(world, "answer-revises", 7)
    change = {**{k: spec[k] for k in ("goal", "out", "done")}, "rev": spec["rev"],
              "reason": "Clarify the requested split", "goal": spec["goal"] + " with explicit roles"}
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK, "```spec-update\n" + json.dumps(change) + "\n```\n\n" + ASK, "No answer was given."]
    looped(spec["id"])
    client().post("/api/work/say", json={"model": "claude:default", "path": spec["worktree"], "text": "Explicit roles"}).raise_for_status()
    waited(lambda: not work._turns)
    fresh = specs.load("proj", spec["id"])
    assert len(Worker.made[0].heard) == 2, "nothing is sent past the new question"
    assert fresh["state"] == "작업 중" and fresh["rev"] == spec["rev"] + 1 and not fresh.get("fault")


def test_a_loop_that_will_not_leave_is_waited_for_once(world):
    spec = pr_spec(world, "stuck-loop", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — ambiguous rows")]
    Worker.replies = [ASK]
    looped(spec["id"])
    path, joins = spec["worktree"], []
    stuck = SimpleNamespace(thread=SimpleNamespace(join=joins.append, is_alive=lambda: True))
    with patch.dict(loop._loops, {("proj", spec["id"]): stuck}):
        loop.answered(world.repo, spec["id"], work._runs[path], path)
    assert joins == [30] and path not in work._busy, "never a second wait holding the worktree"
    assert specs.load("proj", spec["id"])["stopped"]["reason"] == "작업 에이전트의 질문"


def test_the_gate_failing_twice_in_a_row_stops(world):
    mapped(world, "*", command="python gate.py round")
    pr_spec(world, "fix-c", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — 틀렸다")]
    Worker.replies = [fixed(("[P1] a.txt:1 — 틀렸다", "fixed"), broken=True), "못 고쳤다"]
    spec = looped("fix-c")
    assert spec["state"] == "멈춤" and spec["stopped"]["reason"] == "게이트"
    assert world.hub.head(7) != git(Path(spec["worktree"]), "rev-parse", "HEAD"), "통과하지 못한 것은 올리지 않는다"


def test_review_stop_is_logged_with_round_and_task_identity(world):
    from common import errorlog

    spec = pr_spec(world, "logged-stop", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — failed repair")]
    Worker.replies = ["", ""]
    stopped = looped(spec["id"])
    assert stopped["state"] == "멈춤"
    rows = [json.loads(line) for line in errorlog.FILE.read_text(encoding="utf-8").splitlines()]
    row = next(r for r in rows if r["source"] == "review-stop")
    assert (row["repo"], row["spec"], row["pr"], row["round"]) == ("proj", spec["id"], 7, 1)
    assert row["reason"] == stopped["stopped"]["reason"]
    assert row["error"] == stopped["stopped"]["detail"]


@pytest.mark.parametrize("foreground", [False, True], ids=["collected", "foreground-notifications"])
def test_task_completion_advances_successive_review_rounds_automatically(world, monkeypatch, foreground):
    spec = pr_spec(world, "collected-correction", 7, cell={"model": "opus", "effort": "high"})
    finding = "[P1] a.txt:1 — repair with collected background checks"
    corrections = 3 if foreground else 1
    Reviewer.replies = [deny(finding)] * corrections + [allow]
    fixture = '''import json, subprocess, sys
from pathlib import Path
say = lambda m: print(json.dumps(m), flush=True)
foreground = sys.argv[2] == "True"
for turn in range(int(sys.argv[3])):
    sys.stdin.readline()
    for i in range(3 if foreground else 47):
        task = f"{turn}-{i}"
        say({"type": "system", "subtype": "task_started", "task_id": task,
             **({"task_type": "local_bash", "is_backgrounded": False} if foreground else {})})
        if foreground:
            say({"type": "system", "subtype": "task_notification", "task_id": task, "status": "completed"})
        else:
            say({"type": "system", "subtype": "task_updated", "task_id": task, "patch": {"status": "completed"}})
    Path("repair.txt").write_text(f"Fixed {turn}", encoding="utf-8")
    subprocess.run(["git", "add", "repair.txt"], check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "Repair"], check=True, capture_output=True)
    answer = ("```test-cleanup\\n" + json.dumps({"audited": ["test_repair.py"], "removed": []}) + "\\n```\\n"
              "```disposition\\n" + json.dumps([{"finding": sys.argv[1], "action": "fixed", "evidence": "All checks collected"}]) + "\\n```")
    say({"type": "result", "origin": {"kind": "human"}, "result": answer, "session_id": "fixture-cli"})
sys.stdin.read()
'''
    real_popen = subprocess.Popen

    def spawn(command, **kwargs):
        if command[0] == "claude":
            command = [sys.executable, "-X", "utf8", "-c", fixture, finding, str(foreground), str(corrections)]
        return real_popen(command, **kwargs)

    monkeypatch.setattr(work, "ChatSession", chat_session.ChatSession)
    monkeypatch.setattr(chat_session, "cli_command", lambda name: [name])
    monkeypatch.setattr(chat_session.subprocess, "Popen", spawn)
    monkeypatch.setattr(chat_session, "TURN_TIMEOUT", 20)   # at 2s, a turn's git calls outlasted it on loaded CI
    complete = looped(spec["id"], seconds=30 * (corrections + 1))
    assert complete["state"] == "머지 가능" and len(complete["rounds"]) == corrections + 1
    assert len({r["head"] for r in complete["rounds"]}) == corrections + 1
    assert all(r.get("disposition") for r in complete["rounds"][:-1])
    assert complete["rounds"][-1]["head"] == world.hub.head(7)


def test_the_round_cap_stops_and_continue_adds_four_to_this_spec(world):
    loop.store(rounds=2)
    pr_spec(world, "fix-d", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — 하나"), deny("[P1] a.txt:5 — 둘")]
    Worker.replies = [fixed(("[P1] a.txt:1 — 하나", "fixed")), fixed(("[P1] a.txt:5 — 둘", "fixed"))]
    spec = looped("fix-d")
    assert spec["state"] == "멈춤" and spec["stopped"]["reason"] == "라운드 상한" and len(spec["rounds"]) == 2
    Reviewer.replies = [allow]
    assert client().post("/api/specs/fix-d/resume", json={}).status_code == 200
    waited(lambda: ("proj", "fix-d") not in loop._loops)
    spec = specs.load("proj", "fix-d")
    assert spec["extra"] == 4 and spec["state"] == "머지 가능" and loop.cap(spec) == 6


@pytest.mark.parametrize("limit", [8, 1])
def test_a_commit_after_the_approval_is_reviewed_even_on_the_last_round(world, limit):
    # Loop stage 4 window run: an instruction committed in `머지 가능`, the merge button stayed bound to the
    # approved head, and the merge stopped at prep. PR #295 round 1: an approval on the last round shipped the
    # new head and stopped at the cap without reviewing it.
    loop.store(rounds=limit)
    spec = looped(pr_spec(world, "post-approval", 7)["id"])
    path = Path(spec["worktree"])
    person = work.Run(Worker(path), person=True)
    assert specs.check(path, person, "Explained.") is None, "nothing committed, the approval stands"
    new = commit(path, "late.txt")
    specs.check(path, person, "Committed.")()
    waited(lambda: ("proj", spec["id"]) not in loop._loops)
    fresh = specs.load("proj", spec["id"])
    assert fresh["state"] == "머지 가능", fresh.get("stopped")
    assert len(fresh["rounds"]) == 2 and specs.approved(fresh)["head"] == new == world.hub.head(7)


def test_the_same_finding_disputed_twice_stops_for_a_person(world):
    pr_spec(world, "fix-e", 7)
    finding = "[P1] a.txt:1 — 경계가 틀렸다"
    Reviewer.replies = [deny(finding), deny("[P1] a.txt:1 — 경계가 틀렸다 (다시)")]
    Worker.replies = [fixed((finding, "disagree")), fixed(("[P1] a.txt:1 — 다시", "disagree"))]
    spec = looped("fix-e")
    assert spec["state"] == "멈춤" and spec["stopped"]["reason"] == "반론" and len(spec["rounds"]) == 2
    web = client()
    assert web.post("/api/specs/fix-e/resume", json={}).status_code == 400
    Reviewer.replies = [allow]
    web.post("/api/specs/fix-e/resume", json={"note": "경계는 지금이 맞다 — 반열린 구간"}).raise_for_status()
    waited(lambda: ("proj", "fix-e") not in loop._loops)
    assert specs.load("proj", "fix-e")["state"] == "머지 가능"
    assert "경계는 지금이 맞다" in order(world, 7, 3)


def test_findings_that_do_not_shrink_bring_the_grouping_section(world):
    spec = pr_spec(world, "fix-f", 7)
    path, head = Path(spec["worktree"]), spec["pr"]["head"]

    def rounds(*counts):
        return [{"n": i + 1, "head": head, "base": "main", "verdict": "deny", "disposition": [],
                 "findings": {"P0": 0, "P1": c, "P2": 0}} for i, c in enumerate(counts)]

    assert "Sort the findings by family" in loop.instruction({**spec, "rounds": rounds(2, 2, 3)}, path, 4, head,
                                                              "main", True)
    assert "Sort the findings" not in loop.instruction({**spec, "rounds": rounds(3, 2, 2)}, path, 4, head, "main", True)
    assert "## `gh pr diff 7`" in loop.instruction(spec, path, 1, head, "main", True)
    claude = loop.instruction(spec, path, 1, head, "main", False)
    assert "## `gh pr diff 7`" in claude and "+the diff of #7" in claude


def test_the_reviewer_judges_against_the_spec_and_leaves_what_the_branch_cannot_repair_to_the_person(world):
    # #67: a reviewer that never saw `out` asked for pushed history, then GitHub's copies, to go.
    spec = {**pr_spec(world, "fix-s", 7), "out": ["Rewriting or erasing Git history"]}
    path, head = Path(spec["worktree"]), spec["pr"]["head"]
    text = loop.instruction(spec, path, 1, head, "main", True)
    assert text.index("Rewriting or erasing Git history") < text.index("## `gh pr diff 7`")
    assert "report it once as P2 for the person" in text
    assert text.count("## The spec under review") == loop.restated(spec, path, text).count("## The spec under review")
    assert "is `disagree`" in loop.fixing(2, [{"head": "[P0] a.md:1 — x", "body": ""}], "no")
    # A mixed profile lists the goal and done under `## Requirements`; the spec block does not repeat them.
    mixed = loop.instruction({**spec, "done": ["long acceptance " * 100]}, path, 1, head, "main", True, "mixed")
    assert mixed.count("long acceptance " * 100) == 1 and "Rewriting or erasing Git history" in mixed


def block(name: str, body: str) -> str:
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n{body}\n"


def test_a_diff_over_its_room_shortens_its_largest_files_and_names_their_lines(monkeypatch):
    small, big = block("a.py", "-x\n+y"), block("d.jsonl", "+" + "x" * 200)
    monkeypatch.setattr(loop, "DIFF_FILE_LIMIT", 150)
    monkeypatch.setattr(loop, "DIFF_KEPT", 60)
    out = loop.trimmed(small + big, [(1, 6), (7, 11)], "read them with `pr_diff`", 10_000)
    assert out.startswith(small) and "+++ b/d.jsonl\n@@ -1 +1 @@\n" in out and "x" * 200 not in out
    assert "lines 7–11 of the whole diff; read them with `pr_diff`" in out
    # Each file under the per-file limit, together over the room: the largest go first.
    monkeypatch.setattr(loop, "DIFF_FILE_LIMIT", 100_000)
    parts = [block(f"f{i}.txt", "+" + "y" * (1000 * (i + 1))) for i in range(4)]
    spans = [(i * 10 + 1, i * 10 + 5) for i in range(4)]
    out = loop.trimmed("".join(parts), spans, "how", 4_000)
    assert len(out) <= 4_000 and out.startswith(parts[0] + parts[1]) and "lines 31–35" in out
    # Over the room even then: headers alone.
    assert len(loop.trimmed("".join(parts), spans, "how", 1_000)) <= 1_000


def test_the_instruction_stays_inside_the_model_input_and_saves_the_whole_diff(world, monkeypatch):
    spec = pr_spec(world, "fix-g", 7)
    path, head = Path(spec["worktree"]), spec["pr"]["head"]
    diff = "".join(block(f"file-{i}.txt", "+" + "x" * 90_000) for i in range(12))
    real = specs.sh
    monkeypatch.setattr(specs, "sh", lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, diff, "")
                        if cmd[:3] == ["gh", "pr", "diff"] else real(cmd, *a, **k))
    for codex in (True, False):
        message = loop.instruction(spec, path, 1, head, "main", codex)
        assert len(message) <= loop.DIFF_ROOM and "of the whole diff" in message
    saved = read_tools.call(path, "pr_diff", {"offset": 1, "limit": 3})
    lines = [line for f in read_tools.files(diff) for line in read_tools.wrapped(f)]
    assert saved.startswith("1: diff --git a/file-0.txt b/file-0.txt") and f"전체 {len(lines)}줄" in saved
    assert "".join(lines[4:]).replace("~", "").startswith("+" + "x" * 90_000)   # the long line, whole across pieces
    # Cloud verification's Codex has no pr_diff: it is told the file.
    monkeypatch.setattr(loop.verification, "cloud", lambda spec: True)
    cloud = loop.instruction(spec, path, 1, head, "main", True)
    assert "`pr_diff`" not in cloud and str(read_tools.diff_file(path).resolve()) in cloud
    monkeypatch.undo()
    # A round whose diff cannot be had leaves no earlier round's diff to read.
    monkeypatch.setattr(specs, "sh", lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 1, "", "gh is down")
                        if cmd[:3] == ["gh", "pr", "diff"] else real(cmd, *a, **k))
    assert "(failed:" in loop.instruction(spec, path, 2, head, "main", True)
    with pytest.raises(ValueError):
        read_tools.call(path, "pr_diff", {})


def test_four_loops_with_three_seats_leave_the_fourth_waiting(world):
    let_go = threading.Event()

    def held(first, _text):
        let_go.wait(20)
        return allow(first)

    for i in range(4):
        pr_spec(world, f"seat-{i}", 10 + i)
    Reviewer.replies = [held] * 4
    for i in range(4):
        loop.kick("proj", f"seat-{i}")
    # A read that meets a save on Windows is `None`: read again.
    waited(lambda: sorted(str((specs.load("proj", f"seat-{i}") or {}).get("state")) for i in range(4))
           == ["리뷰 R1", "리뷰 R1", "리뷰 R1", "리뷰 대기"])
    time.sleep(0.3)
    assert sum(specs.load("proj", f"seat-{i}")["state"] == "리뷰 대기" for i in range(4)) == 1
    let_go.set()
    waited(lambda: not loop._loops)
    for i in range(4):
        name = f"seat-{i}"
        spec = specs.load("proj", name)
        if spec["state"] == "멈춤":
            assert spec["stopped"]["reason"] == loop.Why.PREPARATION.value
            assert spec["validation"]["final"]["pending"] and not Worker.made
            spec = looped(name)
        assert spec["validation"]["final"]["ok"] and len(spec["rounds"]) == 1
    assert {specs.load("proj", f"seat-{i}")["state"] for i in range(4)} == {"머지 가능"}


def test_a_head_that_moved_while_it_was_read_throws_the_round_away(world):
    pr_spec(world, "fix-g", 7)

    def pushed_meanwhile(first, _text):
        world.hub.push_elsewhere(7)
        return allow(first)

    Reviewer.replies = [pushed_meanwhile, allow]
    spec = looped("fix-g")
    assert spec["state"] == "머지 가능"
    assert [r.get("stale", False) for r in spec["rounds"]] == [True, False]
    assert spec["rounds"][1]["n"] == 1 and spec["rounds"][1]["head"] == world.hub.head(7)
    assert git(Path(spec["worktree"]), "rev-parse", "HEAD") == world.hub.head(7), "작업트리도 새 머리로"
    assert (world.tmp / "review/proj/7" / f"round-1-stale-{spec['rounds'][0]['head'][:7]}-result.md").exists()


def test_a_base_that_moved_throws_the_round_away_and_merge_refuses_it(world):
    git(world.origin, "branch", "dev", "main")
    pr_spec(world, "fix-h", 7)

    def rebased(first, _text):
        world.hub.prs[7]["base"] = "dev"
        return allow(first)

    Reviewer.replies = [rebased, allow]
    spec = looped("fix-h")
    assert [r.get("stale", False) for r in spec["rounds"]] == [True, False] and spec["rounds"][1]["base"] == "dev"
    world.hub.prs[7]["base"] = "main"
    answer = client().post("/api/specs/fix-h/merge", json={"head": spec["rounds"][1]["head"]})
    assert answer.status_code == 409 and "base" in answer.json()["detail"]
    assert not any(c[1:3] == ["pr", "merge"] for c in world.hub.calls)
    waited(lambda: ("proj", "fix-h") not in loop._loops)


def test_a_stop_that_loses_the_race_to_the_loop_writes_nothing(world):
    """`[멈춤]` read a running state, and the loop reached `머지 가능` before
    the stop was written. The stop must not write over it."""

    pr_spec(world, "fix-t", 7)
    specs.update("proj", "fix-t", state="리뷰 R1")

    class Finishing:
        def stop(self):
            specs.update("proj", "fix-t", state="머지 가능")

    loop._loops[("proj", "fix-t")] = Finishing()
    answer = client().post("/api/specs/fix-t/halt")
    del loop._loops[("proj", "fix-t")]
    assert answer.status_code == 409
    assert specs.load("proj", "fix-t")["state"] == "머지 가능" and specs.load("proj", "fix-t")["stopped"] is None
    # The same guard for every writer outside a loop: a stop from a state it
    # was not meant for writes nothing.
    loop.stop(None, "proj", "fix-t", loop.Why.RESTART)
    assert specs.load("proj", "fix-t")["state"] == "머지 가능"


def test_a_restart_stops_every_running_loop(world):
    pr_spec(world, "fix-i", 7)
    specs.update("proj", "fix-i", state="리뷰 R2")
    pr_spec(world, "fix-j", 8)
    specs.update("proj", "fix-j", state="머지 가능")
    assert loop.recover() == [("proj", "fix-i")]
    assert specs.load("proj", "fix-i")["stopped"] == {"reason": "서버 재시작", "detail": ""}
    assert specs.load("proj", "fix-j")["state"] == "머지 가능"


@pytest.mark.parametrize("interrupted", ["running", "restart-stop", "correction"])
def test_server_start_resumes_reviews_without_another_button_click(world, interrupted):
    spec = pr_spec(world, "restart-automatic", 7)
    finding = "[P1] a.txt:1 — pending repair at restart"
    if interrupted == "correction":
        Reviewer.replies, Worker.replies = [deny(finding)], ["", ""]
        pending = looped(spec["id"])
        assert pending["state"] == "멈춤" and len(pending["rounds"]) == 1
        specs.update("proj", spec["id"], state="고치는 중 R1", stopped=None)
        Worker.replies = [fixed((finding, "fixed"))]
    elif interrupted == "restart-stop":
        specs.update("proj", spec["id"], state="멈춤", stopped={"reason": loop.Why.RESTART.value, "detail": ""})
    else:
        specs.update("proj", spec["id"], state="리뷰 R1")
    for number, reason in ((8, loop.Why.PERSON), (9, loop.Why.GATE)):
        paused = pr_spec(world, f"paused-{number}", number)
        specs.update("proj", paused["id"], state="멈춤", stopped={"reason": reason.value, "detail": "preserve"})
    Reviewer.replies = [allow]

    async def exercise():
        with patch.object(loop, "poll", lambda *_: None), \
             patch.object(main_app.planning, "recover", lambda: None), patch.object(main_app.survey, "recover", lambda: None):
            async with main_app.lifespan(main_app.app):
                waited(lambda: not loop._loops)
                complete = specs.load("proj", spec["id"])
                assert complete["state"] == "머지 가능"
                if interrupted == "correction":
                    assert len(complete["rounds"]) == 2
                    assert complete["rounds"][1]["head"] != complete["rounds"][0]["head"]
                    assert "round 1" in Worker.made[-1].heard[-1]
                for number in (8, 9):
                    assert specs.load("proj", f"paused-{number}")["stopped"]["detail"] == "preserve"
                    assert not (loop.folder("proj", number) / "round-1.md").exists()

    asyncio.run(exercise())


def test_automatic_dispatch_preserves_a_new_user_stop_and_a_start_failure_can_be_retried(world):
    spec = pr_spec(world, "dispatch-recovery", 7)
    specs.update("proj", spec["id"], state="리뷰 R1")
    restart = loop.recover()
    specs.update("proj", spec["id"], state="멈춤", stopped={"reason": loop.Why.PERSON.value, "detail": "new user stop"})
    for repo, sid in restart:
        loop.kick(repo, sid, automatic=True)
    assert not loop._loops and not Reviewer.made
    assert specs.load("proj", spec["id"])["stopped"]["reason"] == loop.Why.PERSON.value
    with patch.object(loop.threading, "Thread", side_effect=RuntimeError("Cannot start thread")), \
         pytest.raises(RuntimeError, match="Cannot start thread"):
        loop.kick("proj", spec["id"])
    assert not loop._loops
    assert "Cannot start thread" in specs.load("proj", spec["id"])["stopped"]["detail"]
    Reviewer.replies = [allow]
    assert looped(spec["id"])["state"] == "머지 가능"


@pytest.mark.parametrize("merging", [False, True])
def test_poller_reattaches_an_active_loop_without_a_driver_and_stops_on_shutdown(world, merging):
    spec = pr_spec(world, "orphaned-review", 7)
    specs.update("proj", spec["id"], state="리뷰 R1")
    Reviewer.replies = [allow]
    halt, holding, release = threading.Event(), threading.Event(), threading.Event()
    if merging:
        # A clicked merge holds `_landing` through its `.omm` analysis; the poller waited
        # on it at a newer merged spec's cleanup and reattached no loop. Released only after;
        # the holder's own bound outlasts the completion wait so a blocked poller cannot pass.
        time.sleep(.01)
        merged = pr_spec(world, "merged-cleanup", 8)
        specs.update("proj", merged["id"], state="머지됨", cleanup_complete=False, merge={"base": "main", "commit": ""})
        threading.Thread(target=lambda: (loop._landing.acquire(), holding.set(), release.wait(3 * INTEGRATION_WAIT),
                                         loop._landing.release()), daemon=True).start()
        assert holding.wait(5)
    with patch.object(loop, "POLL", .02):
        thread = threading.Thread(target=loop.poll, args=(halt,), daemon=True)
        thread.start()
        try:
            waited(lambda: specs.load("proj", spec["id"])["state"] == "머지 가능")
            assert len(Reviewer.made) == 1 and len(Reviewer.made[0].heard) == 1
        finally:
            halt.set()
            release.set()
            thread.join(5)
        assert not thread.is_alive()
        waited(lambda: not loop._loops)


@pytest.mark.parametrize("producer", ["planning", "work"])
def test_shutdown_keeps_late_review_handoffs_pending_for_the_next_owner(world, producer):
    spec = pr_spec(world, "late-shutdown-review", 7)
    entered, release = threading.Event(), threading.Event()

    def held_step(_loop):
        entered.set()
        assert release.wait(120)
        return False

    async def shutdown():
        async with main_app.lifespan(main_app.app):
            pass

    try:
        with patch.object(loop, "step", held_step), patch.object(loop, "poll", lambda *_: None), \
             patch.object(main_app.planning, "recover", lambda: None), \
             patch.object(main_app.survey, "recover", lambda: None), \
             patch.object(getattr(main_app, producer), "close_all",
                          lambda wait=True: [loop.kick("proj", spec["id"])][:0]):
            asyncio.run(shutdown())
        assert not loop._loops and not entered.is_set(), "A shutdown handoff started a late review driver"
        assert specs.load("proj", spec["id"])["state"] == "리뷰 대기"
    finally:
        release.set()
        loop.close_all()
    Reviewer.replies = [allow]
    with patch.object(loop, "poll", lambda *_: None), \
         patch.object(main_app.planning, "recover", lambda: None), patch.object(main_app.survey, "recover", lambda: None):
        async def restarted():
            async with main_app.lifespan(main_app.app):
                waited(lambda: not loop._loops)
                assert specs.load("proj", spec["id"])["state"] == "머지 가능"
        asyncio.run(restarted())


def test_shutdown_drains_an_accepted_work_callback_before_releasing_ownership(world):
    from main.runtime import server_owner

    spec = pr_spec(world, "accepted-shutdown-review", 7)
    entered, requested, closing, release, finished = (threading.Event() for _ in range(5))
    errors, runs = [], []

    def callback():
        entered.set()
        assert release.wait(120)
        loop.kick("proj", spec["id"])

    original_close = work.close_all

    def close(wait=True):
        closing.set()
        return original_close(wait)

    async def server():
        async with main_app.lifespan(main_app.app):
            path = Path(spec["worktree"])
            runs.append(work.begin(path, work.session(path, "codex:test", "high"), "accepted", lambda: None))
            assert requested.wait(120)

    def own():
        try:
            asyncio.run(server())
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    Worker.replies = ["accepted"]
    with patch.object(specs, "check", lambda *_: callback), patch.object(loop, "poll", lambda *_: None), \
         patch.object(main_app.planning, "recover", lambda: None), patch.object(main_app.survey, "recover", lambda: None), \
         patch.object(work, "close_all", close):
        owner = threading.Thread(target=own, daemon=True)
        owner.start()
        try:
            assert entered.wait(120) and runs[0].done
            requested.set()
            assert closing.wait(120)
            assert not finished.wait(.2), "Ownership was released before the accepted callback finished"
            with pytest.raises(RuntimeError, match="이미 실행 중"):
                with server_owner(specs.SPECS.parent):
                    pytest.fail("A replacement owner overlapped the accepted callback")
        finally:
            requested.set()
            release.set()
            owner.join(15)
    assert not owner.is_alive() and not errors and not loop._loops and not work._turns
    assert specs.load("proj", spec["id"])["state"] == "리뷰 대기"
    with server_owner(specs.SPECS.parent):
        pass


def test_a_second_server_cannot_stop_another_servers_live_review(world):
    entered, release = threading.Event(), threading.Event()

    def reviewing(first, text):
        entered.set()
        assert release.wait(120), "The fixture did not release the reviewer"
        return allow(first, text)

    child = '''import asyncio, sys
from pathlib import Path
from main import app, specs, loop, planning, survey, architecture, query
specs.SPECS = Path(sys.argv[1])
query.LOGS = specs.SPECS.parent / "chat"
loop.poll = lambda *_: None
planning.recover = survey.recover = lambda: None
async def run():
    async with app.lifespan(app.app):
        print("second server started")
asyncio.run(run())
'''

    async def exercise():
        with patch.object(loop, "poll", lambda *_: None), \
             patch.object(main_app.planning, "recover", lambda: None), patch.object(main_app.survey, "recover", lambda: None):
            async with main_app.lifespan(main_app.app):
                spec = pr_spec(world, "server-owned", 7)
                Reviewer.replies = [reviewing]
                loop.kick("proj", spec["id"])
                assert entered.wait(120)
                before = specs.load("proj", spec["id"])
                try:
                    duplicate = subprocess.run([sys.executable, "-X", "utf8", "-c", child, str(specs.SPECS)],
                                               cwd=Path(__file__).parent, capture_output=True, text=True,
                                               encoding="utf-8", timeout=20)
                    assert duplicate.returncode != 0, duplicate.stdout + duplicate.stderr
                    assert "second server started" not in duplicate.stdout
                    assert specs.load("proj", spec["id"]) == before
                finally:
                    release.set()
                    waited(lambda: not loop._loops)
                assert specs.load("proj", spec["id"])["state"] == "머지 가능"

    asyncio.run(exercise())


# -- the pull requests ---------------------------------------------------------------------


def test_a_fork_cannot_be_picked_and_a_pr_without_a_spec_gets_a_minimal_one(world):
    for branch in ("feat/login", "from-fork"):
        git(world.repo, "push", "-q", "origin", f"main:refs/heads/{branch}")
    world.hub.open(21, "feat/login", title="로그인 뒤 돌아간다",
                   body="## 변경 요약\n\n무엇\n\n## 변경 이유\n\n- 서버에서 한다 — 화면은 모른다\n\n## 확인\n")
    world.hub.open(22, "from-fork", cross=True)
    world.hub.push_elsewhere(21, "login.txt")
    web = client()
    rows = {r["number"]: r for r in web.get("/api/prs").json()["rows"]}
    assert rows[21]["pickable"] and not rows[22]["pickable"] and rows[22]["why"].startswith("포크")
    results = web.post("/api/loops", json={"prs": [21, 22]}).json()["results"]
    assert results[0] == {"number": 21, "id": "feat-login"} and results[1]["error"].startswith("포크")
    waited(lambda: not loop._loops)
    spec = specs.load("proj", "feat-login")
    assert spec["goal"] == "로그인 뒤 돌아간다" and spec["done"] == [GATE]
    assert spec["decisions"] == [{"what": "서버에서 한다 — 화면은 모른다", "why": "", "rejected": ""}]
    assert spec["state"] == "머지 가능" and git(Path(spec["worktree"]), "rev-parse", "HEAD") == world.hub.head(21)
    assert spec["pr"]["branch"] == "feat/login"
    assert web.get("/api/prs").json()["rows"][0]["pickable"] is True, "An allowed PR can request another review round"


def test_adopt_takes_the_branch_as_it_is_and_refuses_what_it_would_have_to_move(world):
    repo, hub = world.repo, world.hub
    for branch in ("a1", "a2", "a3", "a4", "a5"):
        hub.open(len(hub.prs) + 30, branch)
        git(repo, "push", "-q", "origin", f"main:refs/heads/{branch}")
    oid = {b: git(world.origin, "rev-parse", f"refs/heads/{b}") for b in ("a1", "a2", "a3", "a4", "a5")}

    # No local branch: a new one tracking the remote.
    path = adopt(repo, "a1", oid["a1"])
    assert git(path, "rev-parse", "HEAD") == oid["a1"] and git(path, "rev-parse", "--abbrev-ref", "@{u}") == "origin/a1"
    # A local branch at the head: used as it is.
    git(repo, "branch", "a2", oid["a2"])
    assert git(adopt(repo, "a2", oid["a2"]), "rev-parse", "HEAD") == oid["a2"]
    # A local branch elsewhere: refused, and neither moved nor removed.
    git(repo, "branch", "a3", "HEAD~1")
    before = git(repo, "rev-parse", "a3")
    with pytest.raises(RuntimeError, match="PR 머리와 다르다"):
        adopt(repo, "a3", oid["a3"])
    assert git(repo, "rev-parse", "a3") == before and not (repo.parent / "proj-worktrees/a3").exists()
    # Checked out in another worktree: `test_loop_progress`. A new branch that does not land on the pull request's head: taken away.
    with pytest.raises(RuntimeError, match="PR 머리에 서지 않았다"):
        adopt(repo, "a5", git(repo, "rev-parse", "main~1"))
    assert not (repo.parent / "proj-worktrees/a5").exists()
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "refs/heads/a5"],
                          capture_output=True).returncode != 0


# -- merging -------------------------------------------------------------------------------------


def test_merge_is_bound_to_the_allowed_head_and_cleans_up_after(world):
    pr_spec(world, "fix-k", 7)
    Reviewer.replies = [lambda first, _: f"{first}\n[P2] a.txt:1 — 이름\n머지 허용", keep("a.txt:1 — 이름을 바꾼다")]
    spec = looped("fix-k")
    approved, path = spec["rounds"][0]["head"], Path(spec["worktree"])
    done = client().post("/api/specs/fix-k/merge", json={"head": approved})
    assert done.status_code == 200, done.text
    merge = next(c for c in world.hub.calls if c[1:3] == ["pr", "merge"])
    assert merge[merge.index("--match-head-commit") + 1] == approved and "--squash" in merge
    spec = specs.load("proj", "fix-k")
    assert spec["state"] == "머지됨" and spec["merge"]["base"] == "main"
    assert world.hub.comments == [(7, spec["p2_comment"])]
    assert git(world.repo, "rev-parse", "HEAD") == git(world.origin, "rev-parse", "main"), "원본이 앞으로 갔다"
    assert not path.exists() and not git(world.repo, "branch", "--list", "fix-k"), "작업트리와 브랜치를 지웠다"
    assert not git(world.origin, "branch", "--list", "fix-k"), "원격 브랜치도"
    assert loop._cells == {} and not (world.tmp / "review/proj/7").exists()
    told = [r["text"] for r in chat.recall("next") if r["role"] == "result"]
    assert told[-1] == "PR #7 머지됨 — 라운드 1, 남은 P2 1"


def test_a_draft_pr_is_made_ready_by_the_merge_click(world):
    # ai-coding-wiki #153: the work agent opened its PR with `--draft`, and the merge failed on GitHub.
    pr_spec(world, "draft-k", 8)
    world.hub.prs[8]["draft"] = True
    Reviewer.replies = [lambda first, _: f"{first}\n머지 허용"]
    approved = looped("draft-k")["rounds"][0]["head"]
    done = client().post("/api/specs/draft-k/merge", json={"head": approved})
    assert done.status_code == 200, done.text
    asked = [c[1:3] for c in world.hub.calls if c[1:3] in (["pr", "ready"], ["pr", "merge"])]
    assert asked == [["pr", "ready"], ["pr", "merge"]], asked
    assert specs.load("proj", "draft-k")["state"] == "머지됨"


def test_legacy_cleanup_preserves_a_local_commit_added_after_review(world):
    spec = looped(pr_spec(world, "late-local", 7)["id"])
    path = Path(spec["worktree"])
    commit = world.hub.squash(7)
    git(path, "commit", "--allow-empty", "-m", "local after review")
    newer = git(path, "rev-parse", "HEAD")
    loop.finish(world.repo, spec, "main", commit, "Merged fixture")
    assert not path.exists()
    assert git(world.repo, "rev-parse", "late-local") == newer
    assert not specs.load("proj", "late-local")["cleanup_complete"]


def test_merge_refuses_a_head_the_review_did_not_allow(world):
    pr_spec(world, "fix-l", 7)
    spec = looped("fix-l")
    newer = commit(Path(spec["worktree"]), "late.txt")
    answer = client().post("/api/specs/fix-l/merge", json={"head": newer})
    assert answer.status_code == 409 and "새 커밋" in answer.json()["detail"]
    assert not any(c[1:3] == ["pr", "merge"] for c in world.hub.calls)
    waited(lambda: ("proj", "fix-l") not in loop._loops)
    spec = specs.load("proj", "fix-l")
    assert spec["state"] == "머지 가능" and len(spec["rounds"]) == 2, "새 라운드를 받았다"


def base_onto_first(w, name: str, n: int) -> tuple[str, dict]:
    """A two-commit pull request made mergeable; then the base fast-forwards
    onto its first commit, which moves the merge base. Only a fetch shows it."""

    first = pr_spec(w, name, n)["pr"]["head"]
    path = Path(specs.load("proj", name)["worktree"])
    commit(path, "second.txt")
    git(path, "push", "-q", "origin", name)
    spec = looped(name)
    assert spec["state"] == "머지 가능"
    git(w.hub.elsewhere(), "push", "-q", "origin", f"{first}:refs/heads/main")
    return first, spec


def conflicting_base(w, filename="collision.txt"):
    path = w.hub.elsewhere()
    git(path, "checkout", "-q", "-B", "main", "origin/main")
    head = commit(path, filename, "upstream behavior\n")
    git(path, "push", "-q", "origin", "main")
    return head


def integrate_conflict(path, halt):
    result = subprocess.run(["git", "merge", "--no-commit", "origin/main"], cwd=path, capture_output=True)
    assert result.returncode == 1
    (path / "collision.txt").write_text("upstream behavior\ntask behavior\n", encoding="utf-8")
    git(path, "add", "collision.txt")
    git(path, "commit", "-qm", "Integrate both behaviors")
    return CLEANED + "Integrated the current base; ready for new checks and review."


def test_conflicting_base_is_repaired_before_review_and_preserves_both_sides(world):
    spec = pr_spec(world, "base-conflict", 7, file="collision.txt")
    old_base = git(Path(spec["worktree"]), "merge-base", "HEAD", "origin/main")
    tip = conflicting_base(world)
    preview = loop.merge_preview(Path(spec["worktree"]), spec["pr"]["head"], "main")
    assert not preview["ok"] and preview["base_oid"] == tip
    assert git(Path(spec["worktree"]), "merge-base", "HEAD", "origin/main") == old_base
    assert not git(Path(spec["worktree"]), "status", "--porcelain")
    assert git(Path(spec["worktree"]), "rev-parse", "HEAD") == spec["pr"]["head"]
    Worker.replies = [integrate_conflict, REPORTED]
    fresh = looped(spec["id"])
    assert fresh["state"] == "머지 가능", fresh
    assert len(fresh["rounds"]) == 1 and fresh["rounds"][0]["head"] != spec["pr"]["head"]
    assert len(Worker.made) == 1 and "git merge-tree" in Worker.made[0].heard[0]
    initial, follow = Worker.made[0].heard
    assert "current-head `done-report`" in initial and "newly committed HEAD" in follow
    assert fresh["report_at"]["head"] == fresh["rounds"][0]["head"]
    assert fresh["validation"]["final"]["head"] == fresh["rounds"][0]["head"]
    assert (Path(spec["worktree"]) / "collision.txt").read_text(encoding="utf-8") == "upstream behavior\ntask behavior\n"


def test_host_merge_refuses_changed_heads_and_preserves_pending_work(world):
    spec = pr_spec(world, "stale-conflict", 7, file="collision.txt")
    tip = conflicting_base(world)
    path = Path(spec["worktree"])
    preview = loop.merge_preview(path, spec["pr"]["head"], "main")
    with pytest.raises(ValueError, match="병합을 시작하지 않았다"):
        loop.prepare_merge(path, spec["id"], {**preview, "head": tip})
    (path / "collision.txt").write_bytes(b"owner")
    git(path, "add", "collision.txt")
    with pytest.raises(ValueError, match="병합을 시작하지 않았다"):
        loop.prepare_merge(path, spec["id"], preview)
    assert git(path, "show", ":collision.txt") == "owner"
    assert git_command(["git", "rev-parse", "--verify", "MERGE_HEAD"], path).returncode


@pytest.mark.skipif(os.name != "nt", reason="Gemini coding broker requires Windows")
def test_gemini_retries_old_unprepared_conflict_and_publishes_both_parents(world):
    from agent import antigravity_coding, antigravity_commands

    spec = pr_spec(world, "gemini-conflict", 7, file="collision.txt", cell={"model": "agy:test"})
    tip = conflicting_base(world)
    path = Path(spec["worktree"])
    head = spec["pr"]["head"]
    spec["merge_repair"] = loop.merge_preview(path, head, "main")
    specs.save(spec)

    def resolve(path, halt):
        shadow = world.tmp / "shadow"
        shadow.mkdir()
        antigravity_coding.git_view(path, shadow, world.tmp / "metadata", dict(os.environ), lambda: 30)
        assert git(shadow, "rev-parse", "MERGE_HEAD") == tip != git(shadow, "rev-parse", "main")
        assert not git(shadow, "remote")
        assert git(shadow, "show", ":3:collision.txt") == "upstream behavior"
        assert git(shadow, "show", f"{tip}:collision.txt") == "upstream behavior"
        (path / "collision.txt").write_text("upstream behavior\ntask behavior\n", encoding="utf-8")
        code, output = antigravity_commands.run(
            {"write": True, "repo": str(path)}, 'git add collision.txt && git commit -m "Integrate both behaviors"',
            path, 60, extra_env=None, permit=lambda action=None: action() if action else None)
        assert not code, output
        return CLEANED + "Resolved."

    Worker.replies = [resolve]
    fresh = looped(spec["id"])
    assert fresh["state"] == "머지 가능", fresh.get("stopped")
    assert fresh["merge_repair"]["prepared"] and "Do not run merge, fetch or push" in Worker.made[0].heard[0]
    assert git(path, "log", "-1", "--format=%P") == f"{head} {tip}"
    assert not git(path, "status", "--porcelain")
    assert git_command(["git", "rev-parse", "--verify", "MERGE_HEAD"], path).returncode
    assert world.hub.head(7) == fresh["rounds"][0]["head"] == git(path, "rev-parse", "HEAD")


def test_merge_rechecks_conflict_when_base_moves_without_changing_merge_base(world):
    spec = looped(pr_spec(world, "approved-conflict", 7, file="collision.txt")["id"])
    conflicting_base(world)
    Worker.replies = [integrate_conflict]
    response = client().post(f"/api/specs/{spec['id']}/merge", json={"head": spec["pr"]["head"]})
    assert response.status_code == 409 and "병합 충돌" in response.json()["detail"]
    assert not any(args[:3] == ["gh", "pr", "merge"] for args in world.hub.calls)
    waited(lambda: ("proj", spec["id"]) not in loop._loops)
    fresh = specs.load("proj", spec["id"])
    assert fresh["state"] == "머지 가능" and len(fresh["rounds"]) == 2
    assert fresh["rounds"][0]["head"] != fresh["rounds"][1]["head"]


def test_failed_merge_repair_stops_once_and_persists_across_resume(world):
    spec = pr_spec(world, "failed-integration", 7, file="collision.txt")
    conflicting_base(world)
    Worker.replies = [lambda path, halt: "Could not resolve the conflict."]
    fresh = looped(spec["id"])
    assert fresh["state"] == "멈춤" and "포함되지 않았다" in fresh["stopped"]["detail"]
    assert not fresh["rounds"] and not fresh.get("auto_merge_pending")
    assert len(Worker.made[0].heard) == 1
    resumed = looped(spec["id"])
    assert resumed["state"] == "멈춤" and "충돌이 남아 있다" in resumed["stopped"]["detail"]
    assert len(Worker.made[0].heard) == 1


def test_external_merge_conflict_never_dispatches_local_implementation(world):
    spec = pr_spec(world, "external-conflict", 7, file="collision.txt", implementation_environment="external")
    conflicting_base(world)
    fresh = looped(spec["id"])
    assert fresh["state"] == "멈춤" and fresh["stopped"]["reason"] == loop.Why.EXTERNAL.value
    assert not Worker.made and not Reviewer.made


def test_conflict_created_during_final_gate_requires_new_head_and_review(world):
    spec = pr_spec(world, "gate-base-race", 7, file="collision.txt")
    original = specs.judge
    advanced = []
    def gate(path, cmds, halt, noted=lambda text: None, **kwargs):
        if cmds == [FINAL] and not advanced:
            advanced.append(conflicting_base(world))
        return original(path, cmds, halt, noted, **kwargs)
    Worker.replies = [integrate_conflict]
    with patch.object(specs, "judge", gate):
        fresh = looped(spec["id"])
    assert fresh["state"] == "머지 가능" and len(fresh["rounds"]) == 2
    assert fresh["rounds"][0]["head"] != fresh["rounds"][1]["head"]
    assert fresh["validation"]["final"]["head"] == fresh["rounds"][1]["head"]


def test_conflict_created_between_preview_and_github_merge_returns_to_repair(world):
    sid = pr_spec(world, "github-base-race", 7, file="collision.txt")["id"]

    def reviewed(number):
        # Wait separately for the review answer and for verification of that revision.
        answer = world.tmp / "review" / "proj" / "7" / f"round-{number}-result.md"
        waited(lambda: answer.exists() or ("proj", sid) not in loop._loops)
        waited(lambda: ("proj", sid) not in loop._loops)
        current = specs.load("proj", sid)
        assert current["state"] == "머지 가능" and len(current["rounds"]) == number, current.get("stopped")
        assert current["rounds"][-1]["head"] == current["validation"]["final"]["head"]
        return current

    loop.kick("proj", sid)
    spec = reviewed(1)
    original = world.hub
    attempts = []
    def race(args, cwd, timeout=60):
        if args[:3] == ["gh", "pr", "merge"]:
            attempts.append(args)
            conflicting_base(world)
            return subprocess.CompletedProcess(args, 1, "", "Merge commit cannot be cleanly created")
        return original(args, cwd, timeout)
    Worker.replies = [integrate_conflict]
    with patch.object(specs, "sh", race):
        response = client().post(f"/api/specs/{spec['id']}/merge", json={"head": spec["pr"]["head"]})
        assert response.status_code == 409 and "머지 직전" in response.json()["detail"]
        # Repair and renewed review are separate operations. Observe the real push before
        # waiting for review, and fail promptly if the loop stops without publishing it.
        old_head = spec["pr"]["head"]
        waited(lambda: ("proj", spec["id"]) not in loop._loops or original.head(7) != old_head)
        repaired = original.head(7)
        assert repaired != old_head, specs.load("proj", spec["id"]).get("stopped")
        fresh = reviewed(2)
    assert len(attempts) == 1 and fresh["rounds"][-1]["head"] == repaired


def test_merge_preview_failure_cannot_be_reported_as_a_clean_merge(world):
    spec = pr_spec(world, "preview-error", 7)
    original = world.hub
    def fail(args, cwd, timeout=60):
        if args[:3] == ["git", "merge-tree", "--write-tree"]:
            return subprocess.CompletedProcess(args, 2, "", "Fixture unsupported merge-tree")
        return original(args, cwd, timeout)
    with patch.object(specs, "sh", fail), pytest.raises(ValueError, match="검사하지 못했다"):
        loop.merge_preview(Path(spec["worktree"]), spec["pr"]["head"], "main")


def test_merge_reads_the_base_as_it_stands_now_not_as_last_fetched(world):
    first, spec = base_onto_first(world, "fix-mb", 7)
    answer = client().post("/api/specs/fix-mb/merge", json={"head": spec["rounds"][0]["head"]})
    assert answer.status_code == 409 and "base" in answer.json()["detail"]
    assert not any(c[1:3] == ["pr", "merge"] for c in world.hub.calls)
    waited(lambda: ("proj", "fix-mb") not in loop._loops)
    assert specs.load("proj", "fix-mb")["validation"]["final"]["base_oid"] == first, "the final gate ran again"


def test_a_standing_final_result_is_reused_only_for_the_base_as_it_stands_now(world):
    first, _ = base_onto_first(world, "fix-mc", 7)
    with judged(calls := []):
        spec = looped("fix-mc")   # the screen asks again
    assert calls == [[FINAL]] and spec["validation"]["final"]["base_oid"] == first


def test_a_merge_that_only_queued_cleans_nothing_until_it_lands(world):
    pr_spec(world, "fix-m", 7)
    spec = looped("fix-m")
    path = Path(spec["worktree"])
    world.hub.merge_as = "queued"
    client().post("/api/specs/fix-m/merge", json={"head": spec["rounds"][0]["head"]}).raise_for_status()
    assert specs.load("proj", "fix-m")["state"] == "머지 대기"
    assert path.exists() and git(world.repo, "branch", "--list", "fix-m") and git(world.origin, "branch", "--list", "fix-m")
    world.hub.prs[7].update(state="MERGED", merged=world.hub.squash(7), queue=False)
    client().get("/api/specs")   # the window comes back into focus
    assert specs.load("proj", "fix-m")["state"] == "머지됨" and not path.exists()


@pytest.mark.parametrize("queue_read", [False, True])
def test_failed_merge_observation_is_logged_without_advancing_cleanup(tmp_path, queue_read):
    from common import errorlog

    repo = tmp_path / "fixture"
    spec = {"id": "status-error", "repo": repo.name, "state": "머지 대기",
            "pr": {"number": 70, "base": "main", "head": "a" * 40}, "rounds": []}

    def observation(*_args):
        if queue_read:
            return {"state": "OPEN"}
        raise RuntimeError("Fixture status failure")

    with patch.object(specs, "load", return_value=spec), patch.object(loop, "gh_json", observation), \
         patch.object(loop, "in_queue", side_effect=RuntimeError("Fixture queue failure")), \
         patch.object(loop, "finish") as finish:
        loop.landed(repo, spec)
    finish.assert_not_called()
    assert spec["state"] == "머지 대기"
    rows = [json.loads(line) for line in errorlog.FILE.read_text(encoding="utf-8").splitlines()]
    row = next(row for row in rows if row["source"] == "merge-status")
    assert (row["repo"], row["spec"], row["pr"]) == ("fixture", "status-error", 70)
    assert row["type"] == "RuntimeError" and "Fixture" in row["error"]


def test_every_row_of_the_after_merge_table(world):
    """One `state` and one condition per row; a read that fails changes nothing."""

    cases = [("MERGED", {}, "머지됨", None), ("MERGED", {"base": "dev"}, "멈춤", "검토하지 않은 base 에 머지됨"),
             ("OPEN", {"queue": True}, "머지 대기", None), ("OPEN", {"auto": {"enabledAt": "x"}}, "머지 대기", None),
             ("OPEN", {}, "멈춤", "머지 대기에서 빠짐"), ("CLOSED", {}, "멈춤", "머지 대기에서 빠짐")]
    for i, (state, extra, after, reason) in enumerate(cases):
        name, n = f"row-{i}", 40 + i
        spec = pr_spec(world, name, n)
        head = spec["pr"]["head"]
        specs.update("proj", name, state="머지 대기", rounds=[{"n": 1, "head": head, "base": "main", "verdict": "allow",
                                                             "findings": {"P0": 0, "P1": 0, "P2": 0}}])
        world.hub.prs[n].update(state=state, **extra)
        loop.landed(world.repo, spec)
        got = specs.load("proj", name)
        assert (got["state"], (got["stopped"] or {}).get("reason")) == (after, reason), (state, extra)
        # Only `머지됨` cleans up; the merge commit may be empty and still is.
        assert Path(spec["worktree"]).exists() == (after != "머지됨"), (state, extra)
        if after == "머지됨":
            assert got["merge"] == {"commit": "", "base": "main"}
    assert world.hub.comments and "dev" in world.hub.comments[-1][1]

    spec = pr_spec(world, "row-broken", 60)
    specs.update("proj", "row-broken", state="머지 대기")
    world.hub.broken = True
    loop.landed(world.repo, spec)
    assert specs.load("proj", "row-broken")["state"] == "머지 대기" and Path(spec["worktree"]).exists()


# -- the gate contract: targeted rounds, one final gate on the allowed head ------------------------


def judged(calls: list):
    """`specs.judge` as it is, noting the commands of every run."""

    real = specs.judge

    def run(path, cmds, halt, noted=lambda text: None, **kwargs):
        calls.append(list(cmds))
        return real(path, cmds, halt, noted, **kwargs)
    return patch.object(specs, "judge", run)


def allowed_spec(w, name: str, n: int, **validation) -> dict:
    """A spec whose one round allowed its head, in `머지 가능`."""

    spec = pr_spec(w, name, n)
    specs.update("proj", name, state="머지 가능", rounds=[{"n": 1, "head": spec["pr"]["head"], "base": "main",
                                                         "verdict": "allow", "findings": {"P0": 0, "P1": 0, "P2": 0}}])
    if validation:
        specs.validate("proj", name, **validation)
    return specs.load("proj", name)


def final_of(w, spec: dict, **extra) -> dict:
    path, head = Path(spec["worktree"]), spec["pr"]["head"]
    cmd = specs.required(w.repo, spec)
    return {"head": head, "base_oid": specs.merge_base(path, "main", head), "command": cmd,
            "environment_digest": specs.digest(w.repo, path, cmd), "ok": True, "code": 0, "reason": "",
            "finished_at": 1.0, **extra}


def round_of(w, spec: dict) -> dict:
    path, head = Path(spec["worktree"]), spec["pr"]["head"]
    return {"head": head, **specs.for_round(w.repo, path, spec, "main"), "ok": True, "finished_at": 1.0}


@pytest.mark.parametrize("change", ["restart", "registered", "queued", "merged", "local", "preservation"])
def test_skip_ci_rechecks_ownership_after_waiting_for_admission(world, change):
    spec = allowed_spec(world, "ci-admission", 7)
    sid, head = spec["id"], spec["pr"]["head"]
    final = {"head": head, "backend": "ci", "ok": False, "verification": {"backend": "ci"}}
    specs.validate("proj", sid, final=final)
    admitted = loop.admitted

    @contextmanager
    def raced(repo, sid):
        state = {"restart": "리뷰 R1", "queued": "머지 대기", "merged": "머지됨"}.get(change, "머지 가능")
        if change == "local":
            final["backend"] = "local"
        specs.validate(repo, sid, phase="final_running", final=final)
        specs.update(repo, sid, state=state)
        specs.merge_progress(repo, sid, "another request", "queued" if change == "queued" else "running")
        active = {(repo, sid): loop.Loop(repo, sid)} if change in ("restart", "registered") else {}
        with patch.dict(loop._loops, active), admitted(repo, sid), patch.object(
                loop.review_contract, "preservation_command", return_value="preserve" if change == "preservation" else ""):
            before = specs.load(repo, sid)
            try:
                yield
            finally:
                assert specs.load(repo, sid) == before

    with patch.object(loop, "admitted", raced), patch.object(maintenance, "prepare") as prepare:
        response = client().post(f"/api/specs/{sid}/merge", json={"head": head, "skip_ci": True})
    assert response.status_code == 409, response.text
    prepare.assert_not_called()


def test_skip_ci_does_not_stop_a_loop_reserved_for_deletion(world):
    spec = allowed_spec(world, "ci-delete", 7)
    sid, head = spec["id"], spec["pr"]["head"]
    specs.update("proj", sid, state="리뷰 R1")
    before = specs.validate("proj", sid, phase="final_running", final={"head": head, "backend": "ci", "ok": False})
    with patch.dict(loop._deleting, {("proj", sid): threading.get_ident()}), patch.object(loop, "stop") as stop:
        response = client().post(f"/api/specs/{sid}/merge", json={"head": head, "skip_ci": True})
    assert response.status_code == 409 and specs.load("proj", sid) == before
    stop.assert_not_called()


@pytest.mark.parametrize("reason", [loop.Why.WRONG_BASE, loop.Why.LEFT_QUEUE, loop.Why.NO_REPO, loop.Why.NO_WORKTREE,
                                    None])
def test_skip_ci_refuses_unavailable_or_closed_pr_before_preparation(world, reason):
    spec = allowed_spec(world, "ci-unavailable", 7)
    sid, head = spec["id"], spec["pr"]["head"]
    specs.validate("proj", sid, final={"head": head, "backend": "ci", "ok": False})
    if reason:
        specs.update("proj", sid, state="멈춤", stopped={"reason": reason.value})
    else:
        world.hub.prs[7]["state"] = "CLOSED"
    with patch.object(maintenance, "prepare") as prepare, patch.object(loop, "kick") as kick:
        response = client().post(f"/api/specs/{sid}/merge", json={"head": head, "skip_ci": True})
    assert response.status_code == 409, response.text
    prepare.assert_not_called()
    kick.assert_not_called()
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)


@pytest.mark.parametrize("dirty_on_stop", [False, True])
def test_skip_ci_joins_the_active_loop_without_attesting_or_changing_the_next_gate(world, dirty_on_stop):
    spec = allowed_spec(world, "ci-once", 7)
    head = spec["pr"]["head"]
    entered = threading.Event()
    web = client()
    url = "/api/specs/ci-once/merge"
    world.hub.merge_as = "queued"
    settings = loop.settings()

    def waiting(repo, path, base, command, halt, **kwargs):
        kwargs["on_update"]({"backend": "ci", "status": "in_progress"})
        entered.set()
        waited(halt.is_set)
        if dirty_on_stop:
            (path / "unfinished.txt").write_text("unfinished", encoding="utf-8")
        return {"ok": False, "backend": "ci", "reason": "interrupted", "tail": "", "pending": True}

    with patch.object(specs.verify, "verdict", waiting), patch.object(specs.verify, "confirm") as confirm:
        loop.kick("proj", spec["id"])
        assert entered.wait(INTEGRATION_WAIT)
        active = loop._loops["proj", spec["id"]]
        assert web.post(url, json={"head": head}).status_code == 409
        assert web.post(url, json={"head": head, "skip_ci": "true"}).status_code == 422
        assert web.post(url, json={"head": "a" * 40, "skip_ci": True}).status_code == 409
        assert not active.halt.is_set()
        response = web.post(url, json={"head": head, "skip_ci": True})
        assert active.halt.is_set() and not active.thread.is_alive()
        confirm.assert_not_called()
    if dirty_on_stop:
        assert response.status_code == 409 and not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)
        return
    assert response.status_code == 200, response.text
    done = specs.load("proj", spec["id"])
    assert not done["validation"]["final"]["ok"] and not done["validation"]["phase"]
    assert not done["merge_request"] and loop.settings() == settings
    assert any("이번 머지만" in step["text"] for step in done["merge_progress"]["steps"])
    assert [c[-3:] for c in world.hub.calls if c[:3] == ["gh", "pr", "merge"]] == [["--squash", "--match-head-commit", head]]
    other = allowed_spec(world, "ci-next", 8)
    specs.validate("proj", "ci-next", final=final_of(world, other, ok=False, backend="ci"))
    with patch.object(loop, "kick") as kick:
        assert web.post("/api/specs/ci-next/merge", json={"head": other["pr"]["head"]}).status_code == 409
        kick.assert_called_once()


@pytest.mark.parametrize("backend", ["ci", "local"])
def test_skip_ci_only_after_a_hosted_confirmation_was_deferred(world, backend):
    spec = allowed_spec(world, "deferred-merge", 7)
    head = spec["pr"]["head"]
    specs.validate("proj", spec["id"], final=final_of(world, spec, verification={"backend": backend}))
    with pytest.raises(loop.Deferred):
        loop.defer_ci(world.repo, spec, specs.verify.TransientPending("timeout"))
    paused = specs.load("proj", spec["id"])
    assert loop.paused_for_ci(paused) and not (paused["validation"]["final"] or {}).get("ok")
    response = client().post("/api/specs/deferred-merge/merge", json={"head": head, "skip_ci": True})
    assert response.status_code == (200 if backend == "ci" else 409), response.text
    assert any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls) == (backend == "ci")


def test_skip_ci_prepared_request_expires_on_another_review_even_of_the_same_commit():
    approved = {"head": "h", "base": "main", "verdict": "allow"}
    spec = {"rev": 1, "pr": {"number": 7}, "rounds": [approved],
            "merge_request": {"head": "h", "base": "main", "pr": 7, "rev": 1, "round": 1, "skip_ci": True}}
    assert loop.skip_requested(spec, "h", "main")
    for change in ({"rev": 2}, {"pr": {"number": 8}}, {"rounds": [approved, approved]}):
        assert not loop.skip_requested({**spec, **change}, "h", "main")
    assert not loop.skip_requested(spec, "h", "other")


@pytest.mark.parametrize("block", ["dirty", "moved", "remote", "conflict", "deny", "cloud", "local", "contract"])
def test_skip_ci_preserves_other_merge_guards(world, block):
    spec = allowed_spec(world, "ci-blocked", 7)
    path = Path(spec["worktree"])
    specs.validate("proj", spec["id"], final=final_of(world, spec, ok=False, backend="local" if block == "local" else "ci"))
    if block == "dirty":
        (path / "dirty.txt").write_text("dirty", encoding="utf-8")
    elif block == "moved":
        commit(path, "moved.txt")
    elif block == "remote":
        world.hub.push_elsewhere(7)
    elif block == "conflict":
        conflicting_base(world, "ci-blocked.txt")
    elif block == "deny":
        specs.update("proj", spec["id"], rounds=[{**spec["rounds"][0], "verdict": "deny"}])
    elif block == "cloud":
        specs.update("proj", spec["id"], implementation_environment="claude-cloud")
    with patch.object(loop.review_contract, "merge_problem", return_value="blocked" if block == "contract" else ""):
        response = client().post("/api/specs/ci-blocked/merge", json={"head": spec["pr"]["head"], "skip_ci": True})
    assert response.status_code == 409, response.text
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in world.hub.calls)


def test_a_targeted_pass_cannot_merge_and_the_loop_runs_only_the_final_gate(world):
    """Every other reason `specs.proven` refuses is its own unit test
    (`test_specs.py`); `merge` asks it, and each refusal takes this path."""

    web = client()
    spec = allowed_spec(world, "fix-u", 7)
    specs.validate("proj", "fix-u", round=round_of(world, spec))
    with judged(calls := []):
        answer = web.post("/api/specs/fix-u/merge", json={"head": spec["pr"]["head"]})
        assert answer.status_code == 409 and "최종 게이트" in answer.json()["detail"]
        assert not any(c[1:3] == ["pr", "merge"] for c in world.hub.calls)
        waited(lambda: ("proj", "fix-u") not in loop._loops)
    assert calls == [[FINAL]], "the round result is reused; only the final gate runs"
    spec = specs.load("proj", "fix-u")
    assert spec["state"] == "머지 가능" and spec["validation"]["final"]["ok"] and len(spec["rounds"]) == 1
    assert not any(r.heard for r in Reviewer.made), "the review was not asked again"
    web.post("/api/specs/fix-u/merge", json={"head": spec["pr"]["head"]}).raise_for_status()
    assert specs.load("proj", "fix-u")["state"] == "머지됨"


def test_the_screen_is_told_the_server_s_proof_not_the_saved_pass(world):
    spec = allowed_spec(world, "fix-v", 7)
    specs.validate("proj", "fix-v", final=final_of(world, spec))

    def shown() -> str | None:
        return next(s for s in client().get("/api/specs").json()["specs"] if s["id"] == "fix-v")["unproven"]

    assert shown() == ""
    adapter = world.repo / ".wiki/adapter.toml"
    adapter.write_text(adapter.read_text(encoding="utf-8").replace(GATE, GATE + " && git --version"), encoding="utf-8")
    assert "환경" in shown(), "a changed gate_cmd leaves the saved pass standing for nothing"
    specs.update("proj", "fix-v", state="리뷰 R2")
    assert shown() is None


def test_a_worktree_gone_from_disk_is_unproven_and_the_rest_still_list(world):
    healthy, gone = allowed_spec(world, "fix-w", 7), allowed_spec(world, "fix-x", 8)
    for spec in (healthy, gone):
        specs.validate("proj", spec["id"], final=final_of(world, spec))
    Path(gone["worktree"]).rename(world.tmp / "moved-away")
    listed = client().get("/api/specs")
    assert listed.status_code == 200, listed.text
    shown = {s["id"]: s["unproven"] for s in listed.json()["specs"]}
    assert shown["fix-w"] == "" and "작업트리" in shown["fix-x"]


def test_a_restart_during_the_final_gate_stays_blocked_and_resume_reruns_only_it(world):
    spec = allowed_spec(world, "fix-y", 7)
    specs.update("proj", "fix-y", state="리뷰 R1")
    specs.validate("proj", "fix-y", round=round_of(world, spec), phase="final_running",
                   final=final_of(world, spec, ok=False, code=None, reason="끝나지 않았다", finished_at=None))
    loop.recover()
    spec = specs.load("proj", "fix-y")
    assert spec["stopped"]["reason"] == "서버 재시작" and spec["validation"]["phase"] is None
    assert not spec["validation"]["final"]["ok"]
    assert client().post("/api/specs/fix-y/merge", json={"head": spec["pr"]["head"]}).status_code == 409
    with judged(calls := []):
        client().post("/api/specs/fix-y/resume", json={}).raise_for_status()
        waited(lambda: ("proj", "fix-y") not in loop._loops)
    assert calls == [[FINAL]], "the unchanged round result is reused; the final gate runs again"
    spec = specs.load("proj", "fix-y")
    assert spec["state"] == "머지 가능" and spec["validation"]["final"]["finished_at"]


def mapped(w, *globs: str, command="git --version") -> None:
    """Register a scoped check for `globs` in the adapter."""

    adapter = w.repo / ".wiki/adapter.toml"
    adapter.write_text(adapter.read_text(encoding="utf-8") + '\n[checks.text]\ncmd = ' + json.dumps(command) + '\npaths = '
                       + json.dumps(list(globs)) + "\n", encoding="utf-8")


def test_a_mapped_round_then_the_full_gate_once_and_the_same_identity_reuses_both(world):
    mapped(world, "*.txt")
    pr_spec(world, "fix-z", 7, gate=None)
    with judged(calls := []):
        spec = looped("fix-z")
        assert calls == [["git --version"], [FINAL]] and spec["state"] == "머지 가능"
        v = spec["validation"]
        assert v["round"]["selection"] == "mapped" and v["final"]["ok"] and v["final"]["head"] == spec["pr"]["head"]
        assert "the checks this change maps to" in order(world, 7, 1)
        # The screen asks again: nothing changed, so nothing runs.
        spec = looped("fix-z")
    assert calls == [["git --version"], [FINAL]] and spec["state"] == "머지 가능" and len(spec["rounds"]) == 1


def test_a_failed_final_gate_goes_to_repair_and_a_new_review(world):
    """The round's mapped check passes; the full gate on the allowed head
    does not. The repair's commit gets its own round checks and review. A clicked merge
    waiting on that gate is told at once, and cancelled by a code repair (ai-generation #60)."""

    mapped(world, "*")
    spec = pr_spec(world, "fix-f2", 7, gate=None)
    path = Path(spec["worktree"])
    broken = commit(path, "broken")
    git(path, "push", "-q", "origin", "fix-f2")
    specs.update("proj", "fix-f2", merge_request={"head": broken, "base": "main", "rev": spec["rev"], "pr": 7})
    seen = []
    Reviewer.replies = [allow, allow]
    Worker.replies = [lambda path, halt: seen.append(specs.load("proj", "fix-f2")["merge_progress"])
                      or unbroken(path, halt) + "\n\n" + REPORTED]
    spec = looped("fix-f2")
    assert "python gate.py" in Worker.made[-1].heard[0] and "failed" in Worker.made[-1].heard[0]
    assert spec["state"] == "머지 가능" and spec["rounds"][0]["head"] == broken and len(spec["rounds"]) == 2
    assert spec["validation"]["final"]["ok"] and spec["validation"]["final"]["head"] == world.hub.head(7) != broken
    assert "test-cleanup" in Worker.made[-1].heard[0], "a gate repair is asked for its cleanup too"
    assert len(Worker.made[-1].heard) == 1 and spec["report_at"]["head"] == world.hub.head(7)
    assert seen[0]["state"] == "waiting_review" and seen[0]["stage"].startswith("최종 검증 실패 — 고치는 중 R1 · ")
    assert "\n" not in seen[0]["stage"], "the gate's tail stays out of the merge screen"
    assert not spec["merge_request"] and spec["merge_progress"]["state"] == "blocked"
    assert "머지 요청 취소" in spec["merge_progress"]["stage"]


def test_maintenance_ci_failure_returns_to_worker_and_merges_after_automatic_checks(world, monkeypatch):
    mapped(world, "*")
    spec = pr_spec(world, "fix-ci", 7, gate=None, source={"kind": "problem"}, review={"evidence": ["api"]})
    path = Path(spec["worktree"])
    broken = commit(path, "broken")
    git(path, "push", "-q", "origin", "fix-ci")
    specs.update("proj", "fix-ci", report_at={"head": broken, "rev": 1}, report=[{"item": GATE, "pass": True}])
    verify = specs.verify.verdict
    checked = []
    live = {"backend": "ci", "status": "in_progress", "url": "https://example.test/run", "run_id": 10,
            "jobs": [{"name": "web", "status": "in_progress", "conclusion": ""}]}
    failed = {**live, "status": "completed", "conclusion": "failure",
              "jobs": [{"name": "web", "status": "completed", "conclusion": "failure"}]}

    def verdict(*args, **kwargs):
        checked.append(git(path, "rev-parse", "HEAD"))
        if checked[-1] == broken:
            with patch.object(specs, "validate", wraps=specs.validate) as saved:
                kwargs["on_update"](live)
                kwargs["on_update"](live.copy())
                assert saved.call_count == 1
            current = specs.load("proj", "fix-ci")
            validation = current["validation"]
            assert validation["phase"] == "final_running" and validation["final"]["verification"] == live
            assert specs.proven(current, broken, validation["final"]["base_oid"], validation["final"]["environment_digest"])
            return {"ok": False, "code": 1, "backend": "ci", "reason": "CI failure",
                    "verification": failed,
                    "tail": "[web]\nAssertionError: wrong label\n[tests]\nFAILED test_app"}
        return verify(*args, **kwargs)

    def fix(path, halt):
        current = specs.load("proj", "fix-ci")
        final = current["validation"]["final"]
        assert not final["ok"] and final["verification"] == failed
        assert specs.proven(current, broken, final["base_oid"], final["environment_digest"])
        return unbroken(path, halt)

    monkeypatch.setattr(specs.verify, "verdict", verdict)
    Reviewer.replies = [allow, allow]
    Worker.replies = [CLEANED + "gh login unavailable", fix, REPORTED]
    spec = looped("fix-ci")
    initial, prompt, follow = Worker.made[-1].heard
    assert "current-head `done-report` block for revision 1" in initial and "newly committed HEAD" in follow
    assert "HEAD did not change" in prompt
    assert "wrong label" in prompt and "FAILED test_app" in prompt and "server checks and pushes" in prompt
    head = world.hub.head(7)
    assert checked == [broken, head] and head != broken
    assert [r["head"] for r in spec["rounds"]] == checked
    assert spec["report_at"]["head"] == head
    assert "focused check passed at HEAD" in order(world, 7, 2)
    assert "automated regression check" in order(world, 7, 2)
    monkeypatch.setattr(chat_channels, "MAINTENANCE", True)
    assert spec["state"] == "머지 가능" and specs.view(world.repo, spec)["unproven"] == ""
    client().post("/api/specs/fix-ci/merge", json={"head": head}).raise_for_status()
    assert specs.load("proj", "fix-ci")["state"] == "머지됨"


def test_repair_report_waits_for_prerequisite_review(tmp_path):
    task = loop.Loop("proj", "fix")
    spec = {"done": [GATE], "rev": 1, "prerequisite_review": True}
    with patch.object(specs, "load", return_value=spec), patch.object(loop, "told") as sent:
        assert not loop.report_request(spec)
        assert loop.refresh_report(task, tmp_path, "new")
        sent.assert_not_called()
        spec["prerequisite_review_result"] = {"completed": True}
        assert loop.refresh_report(task, tmp_path, "new")
        sent.assert_called_once()


def test_repair_report_request_is_local_and_bounded(tmp_path):
    task = SimpleNamespace(repo="proj", sid="fix", halt=threading.Event())
    spec = {"done": [GATE], "rev": 2, "report_at": {"head": "new", "rev": 2},
            "report": [{"item": GATE, "pass": False}]}
    for change in ({"planning": True}, {"done": []}, {"implementation_environment": "claude-cloud"},
                   {"implementation_environment": "external"}):
        assert not loop.report_request({**spec, **change})
    with patch.object(specs, "load", return_value=spec), patch.object(loop, "told", return_value="No evidence") as sent:
        assert loop.refresh_report(task, tmp_path, "new")
        assert sent.call_count == 1 and "revision 2" in sent.call_args.args[-1]
        assert spec["report"][0]["pass"] is False
        spec["report"][0]["pass"] = True
        assert loop.refresh_report(task, tmp_path, "new") and sent.call_count == 1
        spec["report_at"]["rev"] = 1
        assert loop.refresh_report(task, tmp_path, "new") and sent.call_count == 2


def test_a_gate_repair_without_its_test_cleanup_stops_the_loop(world):
    mapped(world, "*")
    path = Path(pr_spec(world, "fix-f3", 7, gate=None)["worktree"])
    commit(path, "broken")
    git(path, "push", "-q", "origin", "fix-f3")
    Reviewer.replies = [allow, allow]
    Worker.replies = [lambda p, h: unbroken(p, h, cleanup=""), "아직 없다"]
    spec = looped("fix-f3")
    assert "test-cleanup" in Worker.made[-1].heard[1], "asked for once more"
    assert spec["state"] == "멈춤" and "test-cleanup" in spec["stopped"]["detail"]
    assert spec["state"] != "머지 가능"

    def resumed():
        client().post("/api/specs/fix-f3/resume", json={}).raise_for_status()
        waited(lambda: not loop._loops)
        return specs.load("proj", "fix-f3")
    Worker.replies = ["다 했다", "그래도 없다"]
    spec = resumed()
    assert "stopped because" in Worker.made[-1].heard[-2], "the resumed loop asks before it checks anything"
    assert spec["state"] == "멈춤" and spec["cleanup_owed"], "the commits from before the stop still owe it"
    Worker.replies = [CLEANED + "정리했다"]
    spec = resumed()
    assert spec["state"] == "머지 가능" and not spec["cleanup_owed"] and spec["test_cleanup"]["audited"]


def test_the_original_moves_only_when_clean_on_the_base(world):
    (world.repo / "mine.txt").write_text("사람의 것", encoding="utf-8")
    assert loop.forward(world.repo, "main").startswith("원본이 뒤처짐")
    assert not any(c[:2] == ["git", "merge"] for c in world.hub.calls)
    (world.repo / "mine.txt").unlink()
    git(world.repo, "checkout", "-q", "-b", "elsewhere")
    assert loop.forward(world.repo, "main").startswith("원본이 뒤처짐")


def test_the_remote_branch_goes_only_while_it_stands_on_the_merged_commit(world):
    spec = pr_spec(world, "fix-n", 7)
    approved = spec["pr"]["head"]
    world.hub.push_elsewhere(7)
    assert loop.pruned(world.repo, "fix-n", approved).startswith("원격 브랜치에 새 커밋 — 남김")
    assert git(world.origin, "branch", "--list", "fix-n")
    assert loop.pruned(world.repo, "fix-n", world.hub.head(7)) == "원격 브랜치 `fix-n` 를 지웠다"
    assert not git(world.origin, "branch", "--list", "fix-n")


def wrong_base(world, name: str, n: int) -> dict:
    spec = pr_spec(world, name, n)
    specs.update("proj", name, state="머지 대기", rounds=[{"n": 1, "head": spec["pr"]["head"], "base": "main",
                                                         "verdict": "allow", "findings": {"P0": 0, "P1": 0, "P2": 0}}])
    loop._cells[("proj", n)] = Reviewer(spec["worktree"], model="codex:test")
    world.hub.prs[n].update(state="MERGED", base="dev")
    loop.landed(world.repo, spec)
    return specs.load("proj", name)


def test_settle_accepts_or_opens_a_new_pr_with_a_fresh_review(world):
    web = client()
    pr_spec(world, "fix-o", 7)
    assert web.post("/api/specs/fix-o/settle", json={"choice": "accept"}).status_code == 409

    spec = wrong_base(world, "fix-p", 8)
    assert spec["stopped"]["reason"] == "검토하지 않은 base 에 머지됨" and Path(spec["worktree"]).exists()
    web.post("/api/specs/fix-p/settle", json={"choice": "accept"}).raise_for_status()
    spec = specs.load("proj", "fix-p")
    assert spec["state"] == "머지됨" and not spec["cleanup_complete"]
    assert Path(spec["worktree"]).exists(), "No refs are deleted before the accepted base is synchronized"
    git(world.repo, "push", "origin", "main:refs/heads/dev")
    merged = world.hub.squash(8)
    git(world.repo, "fetch", "origin")
    git(world.repo, "switch", "--track", "-c", "dev", "origin/dev")
    loop.finish(world.repo, spec, "dev", merged, "")
    spec = specs.load("proj", "fix-p")
    assert spec["cleanup_complete"] and not Path(spec["worktree"]).exists()
    assert [r["text"] for r in chat.recall("next") if r["role"] == "result"][-1] == \
        "검토하지 않은 base `dev` 로 머지됨 — 받아들임"

    old = wrong_base(world, "fix-q", 9)
    specs.update("proj", "fix-q", extra=4)
    web.post("/api/specs/fix-q/settle", json={"choice": "reopen"}).raise_for_status()
    spec = specs.load("proj", "fix-q")
    assert spec["state"] == "작업 중" and spec["pr"] is None and spec["rounds"] == [] and spec["extra"] == 0
    assert spec["history"][-2]["pr"] == 9 and spec["history"][-2]["rounds"] == old["rounds"]
    assert spec["base"] == "main" and spec["branch"] == "fix-q"
    assert Path(spec["worktree"]).exists() and git(world.repo, "branch", "--list", "fix-q"), "지우지 않는다"
    assert ("proj", 9) not in loop._cells
    assert web.post("/api/specs/fix-q/settle", json={"choice": "reopen"}).status_code == 409

    # Stage 3's check opens the new pull request; the loop starts over at R1.
    world.hub.open(10, "fix-q")
    specs.update("proj", "fix-q", state="PR #10", pr={"number": 10, "url": "u", "base": "main",
                                                      "head": world.hub.head(10), "branch": "fix-q"})
    made = len(Reviewer.made)
    spec = looped("fix-q")
    assert spec["state"] == "머지 가능" and [r["n"] for r in spec["rounds"]] == [1]
    assert len(Reviewer.made) == made + 1 and order(world, 10, 1).startswith("Round 1 · PR #10")


def test_a_claude_review_cell_has_no_shell(world):
    """The evidence is the CLI's own arguments."""

    spec = pr_spec(world, "fix-r", 7)
    commands, real_popen = [], subprocess.Popen

    def spawn(command, **kwargs):
        if command[0] != "claude":
            return real_popen(command, **kwargs)
        commands.append(command)
        return real_popen(["python", "-c", "import sys; sys.stdin.read()"], **kwargs)

    with patch.object(loop, "ChatSession", chat_session.ChatSession), patch.object(loop, "review_model", lambda: "sonnet"), \
         patch.object(chat_session.subprocess, "Popen", spawn), \
         patch.object(chat_session, "cli_command", side_effect=lambda name: [name]):
        cell = loop.cell(spec, Path(spec["worktree"]))
        cell.ensure()
        cell.close()
    tools = commands[0][commands[0].index("--tools") + 1]
    allowed = commands[0][commands[0].index("--allowedTools") + 1]
    assert tools == allowed == "Read,Glob,Grep" and "Bash" not in tools
    assert commands[0][commands[0].index("--effort") + 1] == "high"


def test_each_repository_keeps_its_own_review_model(world, tmp_path):
    """The settings held one reviewer: picking one in a repository's review tab changed every repository's."""

    spec = pr_spec(world, "own-reviewer", 7)
    codex = [{"id": "codex:a", "is_default": True, "efforts": [{"id": ""}, {"id": "high"}, {"id": "low"}]},
             {"id": "codex:b", "efforts": [{"id": "high"}]}]
    body = {"rounds": 3, "concurrent": 1, "review_model": "codex:b", "review_effort": "high"}
    web = client()
    with patch.object(loop, "_file", return_value=tmp_path / "loop.json"), \
         patch.object(chat_channels, "codex_models", return_value=codex), \
         patch.object(loop, "review_model", lambda chosen=None: chosen or loop.settings()["review_model"] or "codex:a"):
        assert web.post("/api/loop/settings", json=body).status_code == 200
        saved = web.post("/api/loop/settings", json={**body, "review_model": "codex:a", "review_effort": "low",
                                                    "repo": "proj"}).json()
        # The default every other repository takes is left as it was.
        assert saved["review_model"] == "codex:b" and saved["review_models"] == {"proj": {"model": "codex:a", "effort": "low"}}
        cell = loop.cell(spec, Path(spec["worktree"]))
        assert (cell.model, cell.effort) == ("codex:a", "low")
        loop.close_cell("proj", 7)
        # Saves for other repositories at once each keep theirs, and leave the round limits as they were.
        saves = [threading.Thread(target=loop.set_settings, args=(loop.Settings(
            **{**body, "rounds": 9, "repo": f"r{n}"}),)) for n in range(12)]
        for t in saves:
            t.start()
        for t in saves:
            t.join()
        kept = loop.settings()
        assert set(kept["review_models"]) == {"proj", *(f"r{n}" for n in range(12))} and kept["rounds"] == 3
        # The model's default effort stands as saved; one the model no longer takes falls to its default, never sent.
        assert web.post("/api/loop/settings", json={**body, "review_model": "codex:a", "review_effort": "",
                                                    "repo": "proj"}).status_code == 200
        with patch.object(chat_channels, "efforts_of", return_value={"", "low"}):
            assert loop.cell(spec, Path(spec["worktree"])).effort == ""
        loop.close_cell("proj", 7)
        loop.close_cell("proj", 7)
        web.post("/api/loop/settings", json={**body, "review_model": "codex:a", "review_effort": "low", "repo": "proj"})
        with patch.object(chat_channels, "efforts_of", return_value={"", "high"}):
            assert loop.cell(spec, Path(spec["worktree"])).effort == ""
        loop.close_cell("proj", 7)
        # A plan naming only an effort runs on the repository's model, checked against it.
        with patch.object(chat_channels, "efforts_of", return_value={"", "low"}):
            assert loop.cell({**spec, "reviewer": {"model": "", "effort": "high"}}, Path(spec["worktree"])).effort == ""
        loop.close_cell("proj", 7)
        with patch.object(chat_channels, "efforts_of", return_value=set()), pytest.raises(RuntimeError, match="모델 목록에 없다"):
            loop.cell(spec, Path(spec["worktree"]))   # a listed catalogue without the model: no review runs on it
        # A model list that does not answer leaves the saved pair: it never stops the round.
        with patch.object(chat_channels, "efforts_of", side_effect=TimeoutError("model/list")):
            assert loop.cell(spec, Path(spec["worktree"])).effort == "low"
            loop.close_cell("proj", 7)   # and a plan's unchecked effort gives way to it
            assert loop.cell({**spec, "reviewer": {"model": "", "effort": "high"}}, Path(spec["worktree"])).effort == "low"
        loop.close_cell("proj", 7)
        # A pinned reviewer's default effort is its own, never the repository's.
        pinned = {**spec, "reviewer": {"model": "codex:b", "effort": ""}}
        assert (loop.cell(pinned, Path(spec["worktree"])).model, loop.cell(pinned, Path(spec["worktree"])).effort) \
            == ("codex:b", "")


def test_codex_review_migrates_old_tools_but_resumes_the_readonly_profile(world):
    spec = pr_spec(world, "read-profile", 7)
    kept = loop.folder("proj", 7) / "session.json"
    kept.parent.mkdir(parents=True, exist_ok=True)
    with patch.object(loop, "review_model", return_value="codex:test"):
        kept.write_text(json.dumps({"provider": "codex", "session_id": "old-shell-thread"}), encoding="utf-8")
        assert loop.cell(spec, Path(spec["worktree"])).session_id is None
        loop.close_cell("proj", 7)
        kept.write_text(json.dumps({"provider": "codex", "session_id": "other-profile",
                                    "tools_profile": loop.READ_PROFILE, "overlay_id": "codex-gpt6"}), encoding="utf-8")
        assert loop.cell(spec, Path(spec["worktree"])).session_id is None
        loop.close_cell("proj", 7)
        kept.write_text(json.dumps({"provider": "codex", "session_id": "safe-thread",
                                    "tools_profile": loop.READ_PROFILE}), encoding="utf-8")
        assert loop.cell(spec, Path(spec["worktree"])).session_id == "safe-thread"
        cloud_spec = {**spec, "implementation_environment": "claude-cloud"}
        cloud = loop.cell(cloud_spec, Path(spec["worktree"]))
        assert cloud.session_id is None and cloud.verification and cloud.tools == loop.CLOUD_TOOLS
        loop.close_cell("proj", 7)
        kept.write_text(json.dumps({"provider": "codex", "session_id": "cloud-thread",
                                    "tools_profile": loop.CLOUD_PROFILE}), encoding="utf-8")
        assert loop.cell(cloud_spec, Path(spec["worktree"])).session_id == "cloud-thread"
        ordinary = loop.cell(spec, Path(spec["worktree"]))
        assert ordinary.session_id is None and ordinary.verification is None and ordinary.tools == loop.REVIEW_TOOLS


@pytest.mark.parametrize("model", ["codex:test", "sonnet"])
@pytest.mark.parametrize("field", ["environment_id", "test_scope", "browser_tool"])
def test_cloud_review_refreshes_changed_environment_but_keeps_the_conversation(world, model, field):
    spec = pr_spec(world, "review-context", 7, implementation_environment="claude-cloud")
    context = {"environment_id": "test-api", "test_scope": "fixture-a", "browser_tool": "browser-a"}
    marker = {"environment_id": "WIKI_VERIFICATION_ENVIRONMENT", "test_scope": "WIKI_VERIFICATION_SCOPE",
              "browser_tool": "WIKI_VERIFICATION_BROWSER"}[field]
    with patch.object(loop, "ChatSession", chat_session.ChatSession), \
         patch.object(loop, "review_model", return_value=model), \
         patch.object(loop.verification, "local", side_effect=lambda repo: dict(context)):
        first = loop.cell(spec, Path(spec["worktree"]))
        assert loop.cell(spec, Path(spec["worktree"])) is first
        saved = loop.folder("proj", 7) / "session.json"
        saved.write_text(json.dumps({"provider": "codex" if first.is_codex else "claude",
                                     "overlay_id": first.overlay_id,
                                     "session_id": "same-review-thread", "tools_profile": loop.CLOUD_PROFILE}),
                         encoding="utf-8")
        context[field] = "updated-context"
        with patch.object(first, "close", wraps=first.close) as closed:
            fresh = loop.cell(spec, Path(spec["worktree"]))
            closed.assert_called_once()
        assert fresh is not first and fresh._env[marker] == "updated-context"
        assert fresh.session_id == "same-review-thread" and fresh.verification == first.verification
        assert loop.cell(spec, Path(spec["worktree"])) is fresh


# -- the loop carries its repository ------------------------------------------------------------------


class Asking(Worker):
    """A work cell whose fix asks a person once, and waits for the answer."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.answered = threading.Event()

    def say(self, text, halt=None):
        self.heard.append(text)
        if "Review round" not in text:
            yield Event("done", "알겠다", {"session_id": "cli-1", "error": False}, self.id)
            return
        yield Event("approval", "Write · fix.txt", {"id": "r1", "tool": "Write", "input": {}}, self.id)
        self.answered.wait(20)
        yield Event("done", fixed(("[P1] a.txt:1 — 틀렸다", "fixed"))(self.path, halt),
                    {"session_id": "cli-1", "error": False}, self.id)

    def answer(self, rid, allow, scope="once", answers=None):
        self.answered.set()
        return True


def test_a_switch_leaves_the_loop_and_its_approvals_where_they_are(world, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    other = _repo(other)
    repos = {"proj": world.repo, "other": other}
    web = client()
    pr_spec(world, "fix-s", 7)
    Reviewer.replies = [deny("[P1] a.txt:1 — 틀렸다"), allow]
    seen = len(work.feed.events)
    with patch.object(chat_channels, "repo_for", side_effect=repos.get), patch.object(work, "ChatSession", Asking):
        loop.kick("proj", "fix-s")
        spec = specs.load("proj", "fix-s")
        path = spec["worktree"]
        waited(lambda: work.waiting(path))
        web.post("/api/config/wiki", json={"repo": "other"}).raise_for_status()
        # The approval reaches the screens as the spec's `waiting`.
        waited(lambda: any(e.get("kind") == "spec" and e["id"] == "fix-s" and e["waiting"]
                           for e in work.feed.events[seen:]))
        assert web.get("/api/work/log", params={"path": path}).status_code == 200
        assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "새 지시"}).status_code == 409
        session = work._sessions[path].id
        web.post("/api/work/answer", json={"path": path, "session_id": session, "id": "r1",
                                           "allow": True}).raise_for_status()
        waited(lambda: ("proj", "fix-s") not in loop._loops)
        # Idle now, and still not the selected project's: a new instruction is refused.
        assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "새 지시"}).status_code == 404
    spec = specs.load("proj", "fix-s")
    assert spec["state"] == "머지 가능" and [r["verdict"] for r in spec["rounds"]] == ["deny", "allow"]


def test_the_rail_reads_again_only_the_spec_files_that_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "SPECS", tmp_path)
    monkeypatch.setattr(loop, "_rows", {})
    def put(repo: str, sid: str, state: str, ts: float) -> None:
        (tmp_path / repo).mkdir(exist_ok=True)
        (tmp_path / repo / f"{sid}.json").write_text(json.dumps(
            {"repo": repo, "id": sid, "state": state, "history": [{"ts": ts}], "worktree": None}), encoding="utf-8")
    put("a", "fix-old", "리뷰 R1", 1.0)
    put("a", "fix-new", "머지 가능", 2.0)
    put("b", "fix-done", "머지됨", 3.0)
    read = []
    real = specs.load
    monkeypatch.setattr(specs, "load", lambda repo, sid: read.append(sid) or real(repo, sid))

    assert [(r["repo"], r["id"]) for r in loop.looping()] == [("a", "fix-new"), ("a", "fix-old")]
    assert sorted(read) == ["fix-done", "fix-new", "fix-old"]
    read.clear()
    assert [r["id"] for r in loop.looping()] == ["fix-new", "fix-old"] and read == []

    put("b", "fix-done", "리뷰 대기", 3.0)
    (tmp_path / "a" / "fix-old.json").unlink()
    assert [(r["repo"], r["id"]) for r in loop.looping()] == [("a", "fix-new"), ("b", "fix-done")]
    assert read == ["fix-done"] and len(loop._rows) == 2

    # A refused read (Windows mid-replace) is asked again, and a known row stays shown meanwhile.
    put("a", "fix-new", "멈춤", 2.0)
    monkeypatch.setattr(specs, "load", lambda repo, sid: None)
    assert [r["id"] for r in loop.looping()] == ["fix-new", "fix-done"]
    put("c", "fix-late", "리뷰 R1", 4.0)
    assert [r["id"] for r in loop.looping()] == ["fix-new", "fix-done"]
    monkeypatch.setattr(specs, "load", real)
    assert [(r["id"], r["state"]) for r in loop.looping()] == [
        ("fix-new", "멈춤"), ("fix-done", "리뷰 대기"), ("fix-late", "리뷰 R1")]


def test_empty_denial_retries_format_without_repair(world):
    spec = pr_spec(world, "empty-denial", 7)
    Reviewer.replies = [deny(), deny()]
    with patch.object(loop, "corrected") as repair:
        result = looped(spec["id"])
    assert result["stopped"]["reason"] == loop.Why.FORMAT.value
    assert len(Reviewer.made[0].heard) == 2 and not repair.called


@pytest.mark.parametrize("recover", [True, False, "format"])
def test_resumed_reviewer_runtime_failure_gets_one_fresh_attempt(world, monkeypatch, recover):
    spec = pr_spec(world, "broken-review", 7)
    saved = loop.folder("proj", 7) / "session.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps({"provider": "codex", "tools_profile": loop.READ_PROFILE,
                                 "session_id": "broken"}), encoding="utf-8")
    say, calls = Reviewer.say, []

    def broken(cell, text, halt=None):
        calls.append(cell.session_id)
        if recover and len(calls) >= 2:
            yield from say(cell, text, halt)
        else:
            cell.session_id = None
            yield Event("error", "workspace_mismatch", {})

    monkeypatch.setattr(Reviewer, "say", broken)
    if recover == "format":
        Reviewer.replies = ["missing header", allow]
    with patch.object(loop, "corrected") as repair:
        result = looped(spec["id"])
    assert calls[:2] == ["broken", None] and not repair.called
    assert len(calls) == (3 if recover == "format" else 2)
    if recover:
        assert result["state"] == "머지 가능"
    else:
        assert result["stopped"]["reason"] == loop.Why.EXTERNAL.value and not saved.exists()


@pytest.mark.parametrize("disposition", [None, []])
def test_saved_empty_denial_cannot_repeat_same_head(world, disposition):
    spec = pr_spec(world, "empty-saved", 7)
    record = {"n": 1, "head": spec["pr"]["head"], "base": "main", "verdict": "deny",
              "items": [], "disposition": disposition, "findings": {"P0": 0, "P1": 0, "P2": 0}}
    specs.update("proj", spec["id"], rounds=[record])
    result = looped(spec["id"])
    assert result["stopped"]["reason"] == loop.Why.FORMAT.value
    assert not Reviewer.made and not Worker.made


@pytest.mark.parametrize("deleted", [False, True])
def test_inactive_review_keeps_session_on_runtime_error(world, monkeypatch, deleted):
    spec = pr_spec(world, "inactive-review", 7)
    saved = loop.folder("proj", 7) / "session.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps({"provider": "codex", "tools_profile": loop.READ_PROFILE,
                                 "session_id": "valid"}), encoding="utf-8")

    def interrupted(*args):
        specs.update("proj", spec["id"], state="멈춤")
        if deleted:
            monkeypatch.setattr(specs, "load", lambda *args: None)
        raise RuntimeError("review stopped")

    with patch.object(loop, "ask", side_effect=interrupted) as ask, patch.object(loop, "refused_cell") as discard:
        looped(spec["id"])
    assert ask.call_count == 1 and not discard.called and len(Reviewer.made) == 1
    assert saved.exists() and not saved.with_name("handoff.md").exists()


@pytest.mark.parametrize("case", ["transient", "twice", "format"])
def test_transient_review_errors_preserve_the_cell_and_session(world, monkeypatch, case):
    spec = pr_spec(world, "temporary-error", 7)
    say, calls = Reviewer.say, []
    Reviewer.replies = ["missing header"] if case == "format" else [allow]

    def unstable(cell, text, halt=None):
        calls.append(cell.id)
        if (case == "format" and len(calls) == 1) or (case == "transient" and len(calls) == 2):
            yield from say(cell, text, halt)
        else:
            yield Event("error", "timeout", {})

    monkeypatch.setattr(Reviewer, "say", unstable)
    result = looped(spec["id"])
    assert len(calls) == 2 and calls[0] == calls[1]
    folder = loop.folder("proj", 7)
    assert not (folder / "handoff.md").exists()
    if case == "transient":
        assert result["state"] == "머지 가능"
    else:
        assert result["stopped"]["reason"] == loop.Why.EXTERNAL.value
    if case == "format":
        assert json.loads((folder / "session.json").read_bytes())["session_id"] == Reviewer.made[0].session_id


def test_resolve_merge_not_killed_by_local_verification_deadline(world, monkeypatch):
    spec = pr_spec(world, "merge-past-deadline", 7, file="collision.txt")
    conflicting_base(world)
    monkeypatch.setattr(loop.runtime, "LOCAL_SECONDS", 0.15)
    budget_in_worker = []
    budget_in_resolve = []
    real_told = loop.told

    def slow_resolve(path, halt):
        budget_in_worker.append(loop.runtime.verification_budget.get())
        time.sleep(0.35)
        monkeypatch.setattr(loop.runtime, "LOCAL_SECONDS", 60.0)
        return integrate_conflict(path, halt)

    def capture_budget(loop_, saved, path, prompt):
        budget_in_resolve.append(loop.runtime.verification_budget.get())
        return real_told(loop_, saved, path, prompt)

    Worker.replies = [slow_resolve]
    with patch.object(loop, "told", side_effect=capture_budget):
        fresh = looped(spec["id"])
    assert budget_in_resolve and all(b is None for b in budget_in_resolve)
    assert budget_in_worker == [None]
    assert fresh["state"] == "머지 가능", fresh.get("stopped")
    assert fresh["merge_repair"]["status"] == "done"


def test_interrupted_merge_repair_can_retry_and_committed_unpushed_resumes(world):
    # Case A: interrupted with no commit leaves merge_repair retryable.
    spec = pr_spec(world, "merge-retry-after-interrupt", 7, file="collision.txt")
    conflicting_base(world)

    def interrupt_without_commit(loop_, saved, path, prompt):
        loop.stop(loop_, loop_.repo, loop_.sid, loop.Why.PERSON, "interrupted")
        return None

    with patch.object(loop, "told", side_effect=interrupt_without_commit):
        paused = looped(spec["id"])
    assert paused["merge_repair"]["status"] == "interrupted"
    Worker.replies = [integrate_conflict]
    done = looped(spec["id"])
    assert done["state"] == "머지 가능", done.get("stopped")

    # Case B: committed locally without push resumes cleanly through the round gate.
    spec2 = pr_spec(world, "merge-committed-unpushed", 8, file="collision2.txt")
    tip = conflicting_base(world, "collision2.txt")
    path2 = Path(spec2["worktree"])

    def commit_without_push(loop_, saved, path, prompt):
        git_command(["git", "merge", "--no-commit", "-X", "ours", tip], path)
        (path / "collision2.txt").write_text("upstream behavior\ntask behavior\n", encoding="utf-8")
        git(path, "add", "collision2.txt")
        git(path, "commit", "-m", "Integrate both behaviors")
        loop.stop(loop_, loop_.repo, loop_.sid, loop.Why.PERSON, "interrupted")
        return None

    with patch.object(loop, "told", side_effect=commit_without_push):
        interrupted = looped(spec2["id"])
    assert interrupted["merge_repair"]["status"] == "committed"
    resumed = looped(spec2["id"])
    assert resumed["state"] == "머지 가능", resumed.get("stopped")
    assert world.hub.head(8) == git(path2, "rev-parse", "HEAD")


def test_merge_succeeds_after_untracked_harvested_memory_and_raw_md_change(world):
    spec = pr_spec(world, "merge-harvested-safe", 7)
    path = Path(spec["worktree"])
    (path / "verification.toml").write_text(
        '[verification]\nmode = "local"\nround = "ok"\nlocal = "ok"\n', encoding="utf-8")
    head = commit(path, "add policy")
    git(path, "push", "origin", specs.branch_of(spec))
    world.hub.prs[7]["headRefOid"] = head
    specs.update("proj", spec["id"], pr={**spec["pr"], "head": head})
    with patch.object(specs, "judge", lambda p, cmds, halt, noted=lambda t: None, **kw: {
        "ok": True, "reason": "", "cmd": " && ".join(cmds), "commands": cmds, "code": 0,
        "tail": "", "head": git(p, "rev-parse", "HEAD"), "ts": time.time(), "elapsed_seconds": 0.1,
    }):
        ready = looped(spec["id"])
        assert ready["state"] == "머지 가능", ready.get("stopped")
        (path / ".wiki" / "memory").mkdir(parents=True, exist_ok=True)
        (path / ".wiki" / "decisions").mkdir(parents=True, exist_ok=True)
        (path / ".wiki" / "memory" / "2026-12-25-next.raw.md").write_text(
            "# Raw\n\n**PR #22** **PR #23** **PR #40**\n", encoding="utf-8")
        (path / ".wiki" / "decisions" / "2026-12-25-001.md").write_text(
            "# Note\n\n**one** **two** **three**\n", encoding="utf-8")
        res = client().post(f"/api/specs/{spec['id']}/merge", json={"head": head})
        assert res.status_code == 200, res.text


def test_merge_proof_mismatch_auto_recovers_instead_of_permanent_409_deadlock(world):
    spec = pr_spec(world, "merge-proof-recover", 7)
    path = Path(spec["worktree"])
    (path / "verification.toml").write_text(
        '[verification]\nmode = "local"\nround = "ok"\nlocal = "ok"\n', encoding="utf-8")
    head = commit(path, "add policy")
    git(path, "push", "origin", specs.branch_of(spec))
    world.hub.prs[7]["headRefOid"] = head
    specs.update("proj", spec["id"], pr={**spec["pr"], "head": head})
    with patch.object(specs, "judge", lambda p, cmds, halt, noted=lambda t: None, **kw: {
        "ok": True, "reason": "", "cmd": " && ".join(cmds), "commands": cmds, "code": 0,
        "tail": "", "head": git(p, "rev-parse", "HEAD"), "ts": time.time(), "elapsed_seconds": 0.1,
    }):
        ready = looped(spec["id"])
        assert ready["state"] == "머지 가능", ready.get("stopped")
        # Plain Pending (e.g. lock contention from another final run) must not trigger recovery.
        with patch.object(specs.verify, "confirm", side_effect=specs.verify.Pending(
                "이 저장소의 다른 최종 검증이 진행 중입니다")), patch.object(loop, "kick") as not_kicked:
            busy = client().post(f"/api/specs/{spec['id']}/merge", json={"head": head})
        assert busy.status_code == 409
        not_kicked.assert_not_called()
        assert specs.load("proj", spec["id"])["state"] == "머지 가능"

        # Remove the local receipt file to trigger a real confirm() ProofMismatch.
        common = Path(git(path, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        for receipt in common.glob("wiki-verification-*.json"):
            receipt.unlink()
        with patch.object(loop, "kick") as kicked:
            res = client().post(f"/api/specs/{spec['id']}/merge", json={"head": head})
        assert res.status_code == 409 and "최종 검사를 자동으로 다시 시작합니다" in res.json()["detail"]
        kicked.assert_called_once_with("proj", spec["id"])
        after = specs.load("proj", spec["id"])
        assert after["state"] == "리뷰 대기"
        final = after["validation"]["final"]
        assert final["head"] == head and final["ok"] is False and final["pending"] is True
        assert after.get("continued")

        # The kicked re-verification reaches mergeable state again.
        recovered = looped(spec["id"])
        assert recovered["state"] == "머지 가능", recovered.get("stopped")

        # A stale incomplete receipt on disk also auto-recovers via final_retry() and merges cleanly.
        receipts = list(common.glob("wiki-verification-*.json"))
        assert len(receipts) == 1
        data = json.loads(receipts[0].read_text(encoding="utf-8"))
        data["status"] = "incomplete"
        data.pop("proof", None)
        receipts[0].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with patch.object(loop, "kick") as kicked_stale:
            stale = client().post(f"/api/specs/{spec['id']}/merge", json={"head": head})
        assert stale.status_code == 409 and "최종 검사를 자동으로 다시 시작합니다" in stale.json()["detail"]
        kicked_stale.assert_called_once_with("proj", spec["id"])
        retried = looped(spec["id"])
        assert retried["state"] == "머지 가능", retried.get("stopped")
        merged = client().post(f"/api/specs/{spec['id']}/merge", json={"head": head})
        assert merged.status_code == 200, merged.text
