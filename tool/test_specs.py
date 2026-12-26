"""The task spec: its checks, the `next` focus's blocks, `[시작]`, the server's
own completion check, and the pull request with the result coming back.

`gh` and `git push` are stood in for through `specs.sh`. The write session is
a stand-in object, except where the CLI's own arguments are the evidence.
"""

import json
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

import harvest
from agent import chat_session
from agent.chat_session import Event
from main import channels as chat_channels
from main import query as chat
from main import loop, pr_text, specs, sweep, work
from test_main import _repo, client, no_machine_settings, parse, settled, until  # noqa: F401 — the fixture is autouse

PASS = "git --version"
FAIL = "git definitely-not-a-command"


def _adapter(repo: Path, gate: str | None) -> None:
    (repo / ".wiki").mkdir(exist_ok=True)
    slots = f'gate_cmd = "{gate}"\n' if gate else 'review_dir = "x"\n'
    (repo / ".wiki/adapter.toml").write_text(f"[slots]\n{slots}", encoding="utf-8")


KICKED: list = []


def test_adopted_worktree_uses_registered_branch_and_history(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    checkout = tmp_path / "workspaces" / repo.name / "penguin"
    checkout.parent.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "add-agent", str(checkout)], check=True)
    monkeypatch.setattr(specs, "SPECS", tmp_path / "specs")
    monkeypatch.setattr(work, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(specs, "publish", lambda *_: None)
    spec = {"repo": repo.name, "id": "add-agent", "history": [{"ts": 1}], "worktree": str(repo),
            "workspace_mode": "worktree"}
    specs.save(spec)
    assert specs.owner(checkout) is None
    specs.update(repo.name, "add-agent", worktree=str(checkout))
    assert specs.owner(checkout)["id"] == "add-agent"
    assert work.record(checkout) == work.LOGS / repo.name / "add-agent.jsonl"
    work.remember(checkout, "user", "existing turn")
    assert [row["text"] for row in work.recall(checkout)] == ["existing turn"]
    subprocess.run(["git", "-C", str(checkout), "switch", "-c", "another-task"], check=True)
    assert specs.owner(checkout) is None and work.recall(checkout) == []


def test_corrupt_spec_logs_once_until_changed_or_read_successfully(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "SPECS", tmp_path)
    path = specs.file_of("fixture", "broken")
    path.parent.mkdir()
    with patch.object(specs.errorlog, "record") as log:
        assert specs.load("fixture", "broken") is None
        log.assert_not_called()
        for count, bad in enumerate(("", "{"), 1):
            path.write_text(bad, encoding="utf-8")
            for _ in range(3):
                assert specs.load("fixture", "broken") is None
            assert log.call_count == count
        path.unlink()
        assert specs.load("fixture", "broken") is None
        assert ("fixture", "broken") not in specs._read_errors
        path.write_text("{", encoding="utf-8")
        assert specs.load("fixture", "broken") is None and log.call_count == 3
        path.write_text("{}", encoding="utf-8")
        assert specs.load("fixture", "broken") == {}
        assert ("fixture", "broken") not in specs._read_errors


def test_spec_read_waits_for_its_atomic_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "SPECS", tmp_path)
    monkeypatch.setattr(specs, "publish", lambda *_: None)
    initial = {"repo": "fixture", "id": "review", "state": "review", "history": [{"ts": 1}]}
    specs.save(initial)
    file = specs.file_of("fixture", "review")
    replacing, release, reading, finished = (threading.Event() for _ in range(4))
    original_replace, original_read = Path.replace, Path.read_text
    result, errors = [], []

    def replace(path, target):
        if target == file:
            replacing.set()
            assert release.wait(120)
        try:
            return original_replace(path, target)
        finally:
            replacing.clear()

    def read(path, *args, **kwargs):
        if path == file and replacing.is_set():
            raise PermissionError("Windows sharing violation during replacement")
        return original_read(path, *args, **kwargs)

    def save():
        try:
            specs.save({**initial, "state": "ready"})
        except BaseException as exc:
            errors.append(exc)

    def load():
        reading.set()
        result.append(specs.load("fixture", "review"))
        finished.set()

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(Path, "read_text", read)
    writer, reader = threading.Thread(target=save), threading.Thread(target=load)
    writer.start()
    try:
        assert replacing.wait(120)
        reader.start()
        assert reading.wait(120)
        assert not finished.wait(.2), "A spec being replaced was reported as missing"
    finally:
        release.set()
        writer.join(10)
        if reader.ident is not None:
            reader.join(10)
    assert not errors and not writer.is_alive() and not reader.is_alive()
    assert result and result[0]["state"] == "ready"
    assert specs.load("fixture", "absent") is None


@pytest.fixture
def repo(tmp_path):
    """A project named `proj` with a gate that passes, selected. The review
    loop is not started here — `test_loop.py` drives it — only noted."""

    repo = _repo(tmp_path)
    # Connected projects keep per-machine runtime wiring outside Git.
    (repo / ".git/info/exclude").write_text(".wiki/adapter.toml\n", encoding="utf-8")
    _adapter(repo, PASS)
    KICKED.clear()
    with patch.object(chat_channels, "repo_for", side_effect=lambda name: repo if name == "proj" else None), \
         patch.object(chat, "_project", "proj"), \
         patch.object(loop, "kick", side_effect=lambda name, sid: KICKED.append((sid, specs.load(name, sid)))):
        yield repo


def test_map_approval_is_scoped_atomic_and_replayable(repo, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    docs = [repo / name for name in ("README.md", "routing.md", "sessions.md", "metrics.md")]
    for path, text in zip(docs, ("routing sessions metrics", "Route tables", "Session owner", "Measurement")):
        path.write_text(text, encoding="utf8")
    before = [p.read_bytes() for p in docs]
    web = client()
    route = "/api/specs/orphan-links"
    pairs = web.get("/api/graph/orphan-links").json()["pairs"]
    assert len(pairs) == 3
    ids = [p["id"] for p in pairs[:2]]
    unclaimed = {"X-Project": ""}
    assert web.get("/api/graph/orphan-links", headers=unclaimed).status_code == 400
    assert web.post(route, headers=unclaimed, json={"ids": ids}).status_code == 400

    def submit(selection):
        return client().post(route, json={"ids": selection})

    for selection in ([], ids * 2, ["../outside.md"], [*ids, "invalid"]):
        assert submit(selection).status_code in (409, 422)
    other = tmp_path / "other"
    other.mkdir()
    _adapter(other, PASS)
    for doc in docs:
        (other / doc.name).write_bytes(doc.read_bytes())
    with patch.object(chat_channels, "repo_for", side_effect=lambda n: other if n == "other" else repo):
        assert web.post(route, headers={"X-Project": "other"}, json={"ids": ids}).status_code == 409
    _adapter(repo, None)
    assert submit(ids).status_code == 409
    _adapter(repo, PASS)
    assert not list(specs.SPECS.glob("*/*.json"))
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, (ids, ids[::-1])))
    assert all(r.is_success for r in results), [r.text for r in results]
    sid = results[0].json()["id"]
    assert results[1].json()["id"] == sid
    draft = specs.load(repo.name, sid)
    assert draft["rev"] == 1 and draft["worktree"] is None and draft["state"] == "정리됨"
    assert draft["source"]["focus"] == "map" and not draft.get("attachments") and not draft.get("original")
    assert "session" not in draft["source"] and not KICKED
    assert {p["id"] for p in draft["source"]["pairs"]} == set(ids)
    assert {p["ref"] for p in draft["precedence"]} == {"README.md", *(p["target"] for p in pairs[:2])}
    assert [p.read_bytes() for p in docs] == before
    assert submit(ids).json()["id"] == sid and specs.load(repo.name, sid) == draft
    extra = pairs[2]
    (repo / extra["target"]).write_text("changed", encoding="utf8")
    assert submit([extra["id"]]).status_code == 409
    docs[0].write_text("routing sessions metrics [linked](" + extra["target"] + ")", encoding="utf8")
    assert submit([extra["id"]]).status_code == 409
    assert len(list(specs.SPECS.glob("*/*.json"))) == 1


def spec_block(**extra) -> dict:
    return {"slug": "Fix Login!", "goal": "로그인 뒤 원래 페이지로 돌아간다", "out": ["세션 만료"],
            "done": ["돌아오는 테스트가 있다"], "grounds": {"pages": ["craft/x"], "files": ["a.txt:1", "nope.py"]},
            "decisions": [{"what": "서버에서 돌린다", "why": "화면은 기록을 모른다", "rejected": "history"}],
            "task": {"kind": "fix", "what": "로그인 뒤 원래 페이지로 돌려보낸다"},
            "precedence": [{"ref": "a.txt", "role": "current"}], **extra}


def made(repo: Path, block: dict, session: str = "s1") -> list[dict]:
    return specs.answered(repo, [{"name": "spec", "value": block}], {"focus": "next", "turn": 1.0, "session": session})


class Remote:
    """GitHub and the remote, as `specs.sh` sees them. Everything else runs."""

    def __init__(self, merged=False, ready=True, draft=True):
        self.calls, self.body, self.merged, self.real, self.ready = [], "", merged, specs.sh, ready
        self.draft = draft   # what `gh pr view` says of the open pull request
        self.on_push = lambda: None   # what else happens while a push runs

    def __call__(self, args, cwd, timeout=60):
        self.calls.append(args)
        ok = lambda out="": subprocess.CompletedProcess(args, 0, out, "")  # noqa: E731
        if args[:2] == ["git", "push"]:
            self.on_push()
            return ok()
        if args[:3] == ["gh", "repo", "view"]:
            return ok("main\n")
        if args[:3] == ["gh", "pr", "create"]:
            self.body = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
            return ok("https://github.com/o/proj/pull/7\n")
        if args[:3] == ["gh", "pr", "edit"]:
            self.body = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
            return ok()
        if args[:3] == ["gh", "pr", "view"]:
            return ok(json.dumps({"state": "MERGED" if self.merged else "OPEN", "mergedAt": None, "isDraft": self.draft,
                                  "baseRefName": "main", "mergeCommit": {"oid": "fixture-merge"}}))
        if args[:3] == ["gh", "pr", "list"] and "--head" in args:
            return ok("[]")
        if args[:3] == ["gh", "pr", "ready"] and self.ready:
            self.draft = "--undo" in args   # what a later `gh pr view` reads
            return ok()
        if args[0] == "gh":
            return subprocess.CompletedProcess(args, 1, "", "gh 가 로그인되어 있지 않다\n")
        return self.real(args, cwd, timeout)

    def pushes(self) -> int:
        return sum(1 for c in self.calls if c[:2] == ["git", "push"])

    def created(self) -> bool:
        return any(c[:3] == ["gh", "pr", "create"] for c in self.calls)


TOLD = {"title": "로그인 뒤 원래 페이지로 돌아간다", "context": "로그인이 필요한 페이지는 로그인 화면을 거친다.",
        "changes": [{"what": "로그인 뒤 원래 열려던 페이지로 돌려보낸다.", "where": []}], "behavior": "전에는 첫 화면으로 갔다.",
        "why": "공유받은 링크를 다시 찾아야 했다.", "verify": ["돌아가는 경우를 테스트했다."]}
# The answer to the server's request for the PR's text, right before the PR (`specs.pr_turn`).
SUMMARIZED = "```pr-summary\n" + json.dumps(TOLD, ensure_ascii=False) + "\n```\n"
SWEPT = "```test-cleanup\n" + json.dumps({"audited": ["test_a.py"], "removed": []}) + "\n```\n\n"
WRITE_ASKS = (pr_text.WRITE[:60], "The pull request's title and summary come only")


def report(*passes: bool, sweep: str = SWEPT) -> str:
    items = [{"item": f"항목 {i}", "pass": p, "evidence": f"ran {i} · ok"} for i, p in enumerate(passes)]
    return "다 했다.\n\n" + sweep + "```done-report\n" + json.dumps(items, ensure_ascii=False) + "\n```"


class Worker:
    """A write session that answers each turn with the next of `replies`, and
    the server's request for the PR's text with the next of `summaries` (else
    `SUMMARIZED`). A callable reply is called with the worktree and the turn's
    stop first."""

    replies: list = []
    summaries: list = []
    made: list = []

    def __init__(self, path, model="", effort="", write=False, system="", bypass=False, read_roots=(), local_reads=False,
                 parent_id=None):
        self.write = write
        self.local_reads = local_reads
        self.read_roots = read_roots
        self.path, self.system, self.model, self.effort = Path(path), system, model or None, effort or None   # as `ChatSession` keeps them
        self.id, self.session_id, self.alive, self.parent_id = uuid.uuid4().hex, None, True, parent_id
        self.is_codex, self.rules, self.heard, self.bypass = False, [], [], bypass
        Worker.made.append(self)

    def say(self, text, halt=None):
        self.heard.append(text)
        if text.startswith(WRITE_ASKS):
            reply = Worker.summaries.pop(0) if Worker.summaries else SUMMARIZED
        else:
            reply = Worker.replies.pop(0) if Worker.replies else "알겠다"
        if callable(reply):
            reply = reply(self.path, halt)
        yield Event("done", reply, {"session_id": "cli-1", "error": False}, self.id)

    def reconfigure(self, model, effort):
        pass

    def stop(self, halt):
        pass

    def close(self):
        self.alive = False


@pytest.fixture(autouse=True)
def fresh_workers():
    Worker.replies, Worker.summaries, Worker.made = [], [], []
    yield
    work.close_all()


def started(web, sid: str) -> str:
    """`[시작]` and wait for its first turn to end; the worktree's path."""

    answer = web.post(f"/api/specs/{sid}/start", json={"model": "claude:default"})
    assert answer.status_code == 200, answer.text
    path = answer.json()["path"]
    settled(path)
    return path


# -- the checks ----------------------------------------------------------------


def test_the_checks_refuse_an_empty_goal_keep_the_gate_first_and_want_an_adapter(repo):
    assert made(repo, spec_block(goal="  "))[0]["error"] == "`goal` 이 비었다"

    [entry] = made(repo, spec_block(done=["돌아오는 테스트가 있다", PASS]))
    spec = specs.load("proj", entry["id"])
    assert spec["done"] == [PASS, "돌아오는 테스트가 있다"], "게이트는 늘 첫 항목, 한 번만"
    assert spec["state"] == "정리됨" and spec["rev"] == 1
    assert spec["grounds"]["files"] == ["a.txt:1", "nope.py"]
    assert specs.view(repo, spec)["missing"] == ["nope.py"], "없는 경로는 지우지 않고 표시한다"

    assert not spec.get("adapter"), "게이트가 있는 저장소의 명세는 adapter 를 열지 않는다"


def test_a_spec_in_a_repository_with_no_gate_fills_the_slots_under_the_survey_checks(repo):
    """loop step 7: refusing every spec until `gate_cmd` was filled left the candidate that fills it unrunnable."""

    _adapter(repo, None)
    spec = specs.load("proj", made(repo, spec_block(slug="slots", done=[specs.FILL_GATE]))[0]["id"])
    assert spec["adapter"] is True, "이 명세의 세션은 adapter 를 고칠 수 있다 (guard_grant)"
    assert spec["done"] == [specs.stand_in(repo), specs.FILL_GATE], "조사의 위키 검사가 게이트 자리에, 채우기는 한 번"
    assert "lint.py" in spec["done"][0] and "repo_lint.py" in spec["done"][0]
    assert "명세는 JSON 객체" in made(repo, ["not a spec"])[0]["error"]


def test_the_gate_a_slot_spec_fills_in_its_linked_worktree_is_the_one_the_server_runs(repo, tmp_path):
    """PR #297 round 1: `gate_of(repo, path)` read the original's adapter, so the linked worktree's filled gate
    never replaced the stand-in."""

    _adapter(repo, None)
    sid = made(repo, spec_block(slug="slots"))[0]["id"]
    linked = tmp_path / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-qb", sid, str(linked)], check=True)
    spec = specs.update(repo.name, sid, worktree=str(linked), branch=sid, return_branch="main")
    assert specs.gate_of(repo, linked) == "", "채우기 전에는 원본도 작업 폴더도 비었다"
    _adapter(linked, FAIL)
    assert specs.gate_of(repo, linked) == FAIL and specs.gate_of(repo) == ""
    assert FAIL in specs.local_required(repo, spec)
    specs.revise(repo, spec, {"rev": spec["rev"], "reason": "filled", "goal": spec["goal"], "out": [],
                              "done": [FAIL, specs.FILL_GATE]})
    assert specs.load(repo.name, sid)["done"] == [FAIL, specs.FILL_GATE], "명세 수정도 작업 폴더의 게이트를 앞에 둔다 (#314)"


def test_a_spec_names_its_review_profile_and_an_old_one_is_code(repo):
    """`docs/plans/reliability/6-review-profiles.md`: the spec names the
    profile, the code checks it, and nothing infers a plan from a suffix."""

    spec = specs.load("proj", made(repo, spec_block(grounds={"files": ["docs/x.md"]}))[0]["id"])
    assert (spec["review_profile"], spec["review_profile_version"], spec["artifact_root"]) == ("code", 1, None), \
        "`.md` 근거만 있어도 plan 으로 짐작하지 않는다"
    plan = specs.load("proj", made(repo, spec_block(slug="plan-a", review_profile="plan",
                                                    artifact_root="docs\\plans\\a/"))[0]["id"])
    assert (plan["review_profile"], plan["artifact_root"]) == ("plan", "docs/plans/a")
    for extra, why in (({"review_profile": "plan"}, "artifact_root"), ({"review_profile": "docs"}, "plan · code"),
                       ({"review_profile": "plan", "artifact_root": "../elsewhere"}, "저장소 안"),
                       ({"review_profile": "mixed", "artifact_root": 3}, "저장소 안")):
        assert why in made(repo, spec_block(slug="bad", **extra))[0]["error"]
    old = {k: v for k, v in spec.items() if not k.startswith(("review_profile", "artifact_root"))}
    assert specs.view(repo, old)["review_profile"] == "code", "필드가 없던 명세는 code 로 읽는다"


def test_a_slug_is_tidied_and_a_taken_one_gets_a_number(repo):
    first = made(repo, spec_block())[0]["id"]
    assert first == "fix-login"
    # Another conversation with the same slug: a new card, not an overwrite.
    assert made(repo, spec_block(), session="s2")[0]["id"] == "fix-login-2"
    subprocess.run(["git", "-C", str(repo), "branch", "fix-login-3"], check=True)
    assert made(repo, spec_block(), session="s3")[0]["id"] == "fix-login-4", "브랜치 이름도 겹침이다"
    assert made(repo, spec_block(slug="한글만"))[0]["error"].startswith("`slug`")


def test_the_same_slug_in_the_same_conversation_replaces_the_card(repo):
    sid = made(repo, spec_block())[0]["id"]
    again = made(repo, spec_block(goal="새 목표"))[0]["id"]
    spec = specs.load("proj", sid)
    assert again == sid and spec["rev"] == 2 and spec["goal"] == "새 목표"


def test_the_persons_words_stay_as_first_stored_through_every_path(repo):
    chat.remember("next", "user", "Keep my drafts, verbatim  please.", repo=repo)
    sid = made(repo, spec_block(slug="drafts"))[0]["id"]
    assert specs.load("proj", sid)["original"] == "Keep my drafts, verbatim  please."
    # The same card emitted again after the person said more, the screen's edit, and a plain save rewriting it.
    chat.remember("next", "user", "And something else.", repo=repo)
    assert made(repo, spec_block(slug="drafts"))[0]["id"] == sid
    assert client().put(f"/api/specs/{sid}", json={"rev": 2, "goal": "New goal", "out": [], "done": []}).status_code == 200
    specs.save({**specs.load("proj", sid), "original": "rewritten"})
    spec = specs.load("proj", sid)
    assert spec["original"] == "Keep my drafts, verbatim  please."
    # A spec-update cannot carry it.
    change = {"rev": spec["rev"], "reason": "r", "goal": spec["goal"], "out": [], "done": [], "original": "changed"}
    with pytest.raises(ValueError, match="original"):
        specs.revise(repo, spec, change)


def test_the_persons_words_hold_every_turn_of_a_conversation_past_the_replay_limit(repo):
    chat.remember("next", "user", "The first request.", repo=repo)
    for n in range(chat.MAX_REPLAY + 10):
        chat.remember("next", "assistant" if n % 2 else "user", f"turn {n}", repo=repo)
    original = specs.load("proj", made(repo, spec_block(slug="long"))[0]["id"])["original"]
    assert original.startswith("The first request.\n\nturn 0\n\n")
    assert original.count("turn ") == (chat.MAX_REPLAY + 10 + 1) // 2


def test_a_saved_spec_reaches_the_disk_before_it_replaces_the_old_one(repo):
    sid = made(repo, spec_block())[0]["id"]
    spec, order, real_replace = specs.load("proj", sid), [], Path.replace

    def fsync(fd):
        order.append("fsync")

    def replace(self, target):
        order.append("replace")
        return real_replace(self, target)

    with patch("common.os.fsync", fsync), patch.object(Path, "replace", replace):
        specs.save({**spec, "goal": "디스크에 먼저"})
    assert order == ["fsync", "replace"] and specs.load("proj", sid)["goal"] == "디스크에 먼저"


def test_a_save_from_a_stale_card_is_refused(repo):
    web = client()
    sid = made(repo, spec_block())[0]["id"]
    body = {"rev": 1, "goal": "고친 목표", "out": [], "done": ["게이트 없이 쓴 줄"]}
    saved = web.put(f"/api/specs/{sid}", json=body).json()
    assert saved["rev"] == 2 and saved["done"] == [PASS, "게이트 없이 쓴 줄"]
    assert web.put(f"/api/specs/{sid}", json=body).status_code == 409
    assert web.put(f"/api/specs/{sid}", json={**body, "rev": 2, "goal": ""}).status_code == 400
    renamed = web.put(f"/api/specs/{sid}", json={**body, "rev": 2, "slug": "Other Name"}).json()
    assert renamed["id"] == "other-name" and specs.load("proj", sid) is None


def test_an_id_from_the_screen_is_a_task_name_never_a_path(repo, tmp_path):
    outside = tmp_path / "specs" / "x.json"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("{}", encoding="utf-8")
    web = client()
    for sid in ("..%5Cx", "..%2Fx", "X"):
        assert web.post(f"/api/specs/{sid}/drop").status_code == 404
    assert outside.exists()
    (tmp_path / "specs" / "proj").mkdir(exist_ok=True)
    (tmp_path / "specs" / "proj" / "Stray.json").write_text("{}", encoding="utf-8")
    assert web.get("/api/specs").json()["specs"] == []


def test_the_listing_leaves_out_what_no_screen_reads(repo):
    # Each round's frozen contract and the shadow attempts were 25 of 30 MB in one repository's listing.
    sid = made(repo, spec_block())[0]["id"]
    rounds = [{"n": 1, "head": "a" * 40, "verdict": "deny", "review_contract": {"big": "x" * 1000}}]
    specs.update("proj", sid, rounds=rounds, review_shadow_attempts=[{"attempt_id": "1"}])
    row = next(s for s in client().get("/api/specs").json()["specs"] if s["id"] == sid)
    assert row["rounds"] == [{"n": 1, "head": "a" * 40, "verdict": "deny"}] and "review_shadow_attempts" not in row
    whole = specs.view(repo, specs.load("proj", sid))
    assert whole["rounds"][0]["review_contract"] and whole["review_shadow_attempts"]


# -- blocks ----------------------------------------------------------------------


def test_blocks_leave_the_answer_and_a_broken_one_is_an_error():
    text = ("고를 것이 둘이다.\n\n```choices\n{\"question\": \"범위?\", \"options\": [{\"label\": \"좁게\"}]}\n```\n"
            "```spec\n{not json\n```\n```retro-candidates\n그대로\n```\n")
    body, found = specs.blocks(text)
    assert body == "고를 것이 둘이다.\n\n```retro-candidates\n그대로\n```"
    assert found[0] == {"name": "choices", "value": {"question": "범위?", "options": [{"label": "좁게"}]}}
    assert found[1]["name"] == "spec" and found[1]["error"].startswith("JSON 이 아니다")
    broken = specs.answered(Path("."), [{"name": "candidates", "value": [{"why": "x"}]}], {})
    assert broken[0]["error"] == "후보마다 `title` 이 있어야 한다"


def test_the_next_focus_sends_blocks_apart_and_records_them(repo):
    answer = "후보는 하나다.\n\n```spec\n" + json.dumps(spec_block(), ensure_ascii=False) + "\n```"

    class Next:
        def say(self, text, halt=None):
            yield Event("done", answer, {"session_id": "cli-9", "error": False})

    def plain(source, model, effort, halt=None):
        assert "```" not in source
        yield Event("done", "쉬운 설명")

    with patch.object(chat, "session", return_value=Next()), patch.object(chat, "explain", plain):
        events = parse(client().post("/api/say/next", json={"text": "다음은?"}).text)
    done = next(e for e in events if e["kind"] == "done")
    assert done["text"] == "후보는 하나다."
    assert "simple_done" in [e["kind"] for e in events]   # the stand-in ran: an error here hides its assert
    assert next(e for e in events if e["kind"] == "blocks")["blocks"] == [{"name": "spec", "id": "fix-login"}]
    assert chat.recall("next")[-1]["blocks"] == [{"name": "spec", "id": "fix-login"}]
    assert specs.load("proj", "fix-login")["source"]["session"] == "cli-9"


def test_codexs_spec_waits_for_an_answer_and_a_first_one_comes_back_once(repo):
    spec = {"name": "spec", "value": spec_block()}
    asked = {"name": "choices", "value": {"question": "Scope?", "options": [{"label": "A"}, {"label": "B"}]}}
    empty = {"name": "choices", "value": {"question": "Scope?", "options": []}}
    with patch.object(chat, "recall", return_value=[]):
        assert chat.asked_first("next", [spec], "codex:m") == [{"name": "spec", "error": chat.ASK_FIRST}]
        assert chat.asked_first("next", [spec], "claude-opus") == [spec]
        # Asking and deciding in one answer: the spec waits, and no card is made from it.
        held = chat.asked_first("refactor", [asked, spec], "codex:m")
        assert held == [asked, {"name": "spec", "error": chat.WAIT_ANSWER}]
        assert [b["name"] for b in specs.answered(repo, held, {"focus": "next"}) if "id" in b] == []
        # A question with no options is no question: still the first unasked spec.
        assert chat.asked_first("next", [empty, spec], "codex:m") == [empty, {"name": "spec", "error": chat.ASK_FIRST}]
    for prior in (asked, {"name": "spec", "error": chat.ASK_FIRST}):
        with patch.object(chat, "recall", return_value=[{"role": "assistant", "blocks": [prior]}]):
            assert chat.asked_first("next", [spec], "codex:m") == [spec]
    with patch.object(chat, "recall", return_value=[{"role": "assistant", "blocks": [empty]}]):
        assert chat.asked_first("next", [spec], "codex:m") == [{"name": "spec", "error": chat.ASK_FIRST}]


def test_asking_for_candidates_sends_the_materials_and_shows_one_line(repo):
    heard = []

    class Next:
        def say(self, text, halt=None):
            heard.append(text)
            yield Event("done", "후보", {"session_id": "cli-9", "error": False})

    with patch.object(chat, "session", return_value=Next()), \
         patch.object(chat, "explain", lambda *a: iter([Event("done", "쉬운")])), \
         patch.object(specs, "sh", Remote()), patch.object(specs, "_warnings", lambda repo: "- 경고 하나"):
        web = client()
        assert web.post("/api/say/wiki", json={"propose": True}).status_code == 400
        web.post("/api/say/next", json={"propose": True})
    assert "## Open pull requests\n\n(could not read: gh 가 로그인되어 있지 않다)" in heard[0]
    assert "- 경고 하나" in heard[0] and "## Review P2 left\n\n(none)" in heard[0]
    row = chat.recall("next")[0]
    assert row["text"] == heard[0] and row["said"] == "(후보 요청)" and row["propose"]


def test_a_result_goes_in_front_of_the_next_thing_said_once(repo):
    heard = []

    class Next:
        def say(self, text, halt=None):
            heard.append(text)
            yield Event("done", "알았다", {"session_id": "cli-9", "error": False})

    specs.told(repo, {"id": "fix-login"}, "PR #7 — 로그인. 완료 조건 2개 통과")
    with patch.object(chat, "session", return_value=Next()), \
         patch.object(chat, "explain", lambda *a: iter([Event("done", "쉬운")])):
        web = client()
        web.post("/api/say/next", json={"text": "첫 말"})
        web.post("/api/say/next", json={"text": "둘째 말"})
    assert heard[0] == "Since your last turn:\n- PR #7 — 로그인. 완료 조건 2개 통과\n\n첫 말"
    assert heard[1] == "둘째 말"
    rows = web.get("/api/log/next").json()
    assert [r["role"] for r in rows] == ["result", "user", "assistant", "user", "assistant"]
    assert rows[1]["said"] == "첫 말"


# -- `[시작]` and the work session ---------------------------------------------------


def test_start_makes_the_worktree_first_and_a_failure_leaves_the_spec_as_it_was(repo):
    web = client()
    sid = made(repo, spec_block())[0]["id"]
    # Someone took the name after the card was made.
    assert web.post(f"/api/specs/{sid}/start", json={"model": "  "}).status_code == 400
    subprocess.run(["git", "-C", str(repo), "branch", sid], check=True)
    with patch.object(work, "ChatSession", Worker):
        assert web.post(f"/api/specs/{sid}/start", json={"model": "claude:default"}).status_code == 409
    spec = specs.load("proj", sid)
    assert spec["state"] == "정리됨" and spec["worktree"] is None and len(spec["history"]) == 1
    assert not work._busy


def test_the_work_session_gets_the_spec_as_its_system_prompt(repo):
    """The stand-in is the CLI itself: the evidence is the argument it got."""

    fake = '''import json, sys
sys.stdin.readline()
print(json.dumps({"type": "result", "result": "saw it", "session_id": "cli-1"}), flush=True)
sys.stdin.read()
'''
    commands, prompts, real_popen = [], [], subprocess.Popen

    def spawn(command, **kwargs):
        # `subprocess` is one module: `git` goes through here too.
        if command[0] != "claude":
            return real_popen(command, **kwargs)
        commands.append(command)
        prompts.append(Path(command[command.index("--append-system-prompt-file") + 1]).read_text(encoding="utf-8"))
        return real_popen([sys.executable, "-X", "utf8", "-c", fake], **kwargs)

    sid = made(repo, spec_block())[0]["id"]
    try:
        with patch.object(chat_session.subprocess, "Popen", spawn), \
             patch.object(chat_session, "cli_command", side_effect=lambda name: [name]):
            path = started(client(), sid)
    finally:
        work.close_all()
    system = prompts[0]
    # A spec-sized prompt on the command line overran Windows' limit (WinError 206).
    assert not any("Task: carry out" in arg for arg in commands[0])
    assert not Path(commands[0][commands[0].index("--append-system-prompt-file") + 1]).exists()
    # The task, the documents' order and the stop conditions come first, with each file's length.
    assert system.startswith("## Read this first\n\n**Task (fix):** 로그인 뒤 원래 페이지로 돌려보낸다")
    assert "1. `a.txt` (1 lines) — **current**" in system and "Stop and hand back" in system
    assert system.index("Task: carry out the current spec") > system.index("Stop and hand back")
    assert "로그인 뒤 원래 페이지로 돌아간다" in system
    assert json.loads(system.split("```json\n")[1].split("```")[0])["done"][0] == PASS
    spec = specs.load("proj", sid)
    assert spec["state"] == "작업 중" and spec["worktree"] == path
    rows = work.recall(Path(path))
    assert [(r["role"], r["text"].split("\n")[0]) for r in rows] == [("user", "Start."), ("assistant", "saw it")]


def test_a_passing_report_is_not_believed_over_a_failing_gate_or_an_uncommitted_change(repo, monkeypatch):
    web = client()
    remote = Remote()
    monkeypatch.setattr(specs, "selected", lambda *_: {"selection": "mapped", "commands": [FAIL], "reason": "fixture"})

    def dirty(path, halt):
        (path / "left.txt").write_text("x", encoding="utf-8")
        return report(True, True)

    Worker.replies = [report(True, True)]
    with patch.object(work, "ChatSession", Worker), patch.object(specs, "sh", remote):
        _adapter(repo, FAIL)
        sid = made(repo, spec_block(slug="gate"))[0]["id"]
        path = started(web, sid)
        spec = specs.load("proj", sid)
        assert spec["state"] == "작업 중" and not spec["gate"]["ok"] and "로 끝났다" in spec["gate"]["reason"]
        assert spec["gate"]["tail"], "게이트 출력의 꼬리가 명세에 남는다"
        assert not remote.created() and remote.pushes() == 0

        _adapter(repo, PASS)
        sid = made(repo, spec_block(slug="dirty"))[0]["id"]
        Worker.replies = [dirty]
        path = started(web, sid)
        spec = specs.load("proj", sid)
        assert spec["gate"]["reason"] == "커밋 안 된 변경" and not remote.created()

        # A report with an item not passed is not judged at all.
        subprocess.run(["git", "-C", str(repo), "add", "left.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "preserve previous task changes"], check=True)
        sid = made(repo, spec_block(slug="half"))[0]["id"]
        Worker.replies = [report(True, False)]
        path = started(web, sid)
        assert specs.load("proj", sid)["gate"] is None and not remote.created()
        assert any('통과하지 못한 항목: 2번 "항목 1"' in s["text"] for s in work.recall(Path(path))[-1]["steps"])


def test_a_revision_drops_a_gate_gate_cmd_replaced_and_a_short_report_names_what_is_missing(repo):
    """#310: the old gate an agent copied back stayed as an item, and `7 < 8` stopped with no reason."""

    _adapter(repo, PASS)
    spec = specs.load("proj", made(repo, spec_block(slug="moved", done=["a", "b"]))[0]["id"])
    _adapter(repo, "git status")
    specs.revise(repo, spec, {"rev": 1, "reason": "split b", "goal": spec["goal"], "out": [], "done": [PASS, "a", "b", "c"]})
    spec = specs.load("proj", spec["id"])
    assert spec["done"] == ["git status", "a", "b", "c"], "옛 게이트는 항목으로 남지 않는다"
    specs.revise(repo, spec, {"rev": 2, "reason": "again", "goal": spec["goal"], "out": [], "done": ["a", PASS, "b", "c"]})
    spec = specs.load("proj", spec["id"])
    assert spec["done"] == ["git status", "a", "b", "c"], "지난 판들의 게이트도 지운다"

    items = [{"item": d, "pass": True} for d in spec["done"]]
    assert specs.shortfall(items, spec) == "", "같은 개수의 통과 보고는 받아들여진다"
    assert specs.shortfall(items[:3], spec) == '완료 보고 3개 / 명세 판 3 의 완료 조건 4개 — 빠진 항목: 4번 "c". 판정하지 않는다'
    items[1]["pass"] = False
    assert specs.shortfall(items, spec) == '통과하지 못한 항목: 2번 "a". 판정하지 않는다'
    middle = [i for i in items if i["item"] != "a"]
    assert '빠진 항목: 2번 "a"' in specs.shortfall(middle, spec), "중간 누락은 그 항목을 짚는다"
    worded = [{"item": f"항목 {k}", "pass": True} for k in range(3)]
    assert specs.shortfall(worded, spec) == "완료 보고 3개 / 명세 판 3 의 완료 조건 4개. 판정하지 않는다", "대조 못 하면 개수만"
    twice = {"rev": 1, "done": ["gate", "a", "a", "b"]}
    said = [{"item": t, "pass": True} for t in ("gate", "a", "other")]
    assert "빠진 항목" not in specs.shortfall(said, twice), "중복 하나와 모르는 항목이 상쇄돼도 이름을 확정하지 않는다"
    said[2]["item"] = "b"
    assert "빠진 항목" not in specs.shortfall(said, twice), "중복 중 하나만 빠지면 어느 자리인지 모른다"
    assert '빠진 항목: 2번 "a", 3번 "a"' in specs.shortfall(said[:1] + said[2:], twice)


def test_a_draft_emitted_again_or_edited_drops_the_gate_gate_cmd_replaced(repo):
    _adapter(repo, PASS)
    sid = made(repo, spec_block(slug="redo", done=["a"]))[0]["id"]
    _adapter(repo, "git status")
    assert made(repo, spec_block(slug="redo", done=[PASS, "a"]))[0]["id"] == sid
    assert specs.load("proj", sid)["done"] == ["git status", "a"], "같은 카드를 다시 내도 옛 게이트는 남지 않는다"
    _adapter(repo, PASS)
    saved = client().put(f"/api/specs/{sid}", json={"rev": 2, "goal": "g", "out": [], "done": ["git status", "a"]}).json()
    assert saved["done"] == [PASS, "a"], "초안 편집도 옛 게이트를 지운다"


def test_a_code_task_is_asked_once_for_its_test_cleanup_then_stopped(repo):
    web = client()
    remote = Remote()
    removed = {"audited": ["test_a.py"], "removed": [{"test": "test_a.py::test_v1", "reason": "v1 route is gone"}]}
    Worker.replies = [report(True, True, sweep=""), report(True, True, sweep="```test-cleanup\n" + json.dumps(removed) + "\n```\n")]
    with patch.object(work, "ChatSession", Worker), patch.object(specs, "sh", remote):
        sid = made(repo, spec_block(slug="swept"))[0]["id"]
        path = started(web, sid)
        until(lambda: specs.load("proj", sid)["state"].startswith("PR #"))
        settled(path)
        main, cleanup, summary = Worker.made
        assert len(cleanup.heard) == 1 and cleanup.heard[0].startswith(sweep.PROMPT)
        assert json.loads(cleanup.heard[0].splitlines()[-1])[0]["pass"] and summary.heard[0].startswith(WRITE_ASKS)
        assert cleanup.write and not summary.write
        assert all(w.parent_id == main.id and w.effort == "low" and not w.alive for w in (cleanup, summary))
        assert work._sessions[path] is main and main.alive
        assert specs.load("proj", sid)["test_cleanup"] == removed
        assert "test_a.py::test_v1" in remote.body and "v1 route is gone" in remote.body

        Worker.replies = [report(True, True, sweep=""), report(True, True, sweep="")]
        sid = made(repo, spec_block(slug="unswept"))[0]["id"]
        started(web, sid)
        until(lambda: specs.load("proj", sid).get("fault"))
        spec = specs.load("proj", sid)
        assert "test-cleanup" in spec["fault"] and spec["state"] == "작업 중" and not spec["sweep_asked"]
    assert sweep.valid({"audited": [], "removed": [], "reason": "docs only"})
    assert not sweep.valid({"audited": [], "removed": []})
    assert not sweep.valid({"audited": ["t.py"], "removed": [{"test": "t.py::x"}]})


def test_a_repair_owes_its_cleanup_through_renames_and_an_unreadable_head(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(tmp_path), *args],
                              check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()
    git("init", "-q")
    git("config", "core.quotePath", "true")
    (tmp_path / "docs").mkdir()
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "docs" / "메모.md").write_text("# 메모\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "app")
    base = git("rev-parse", "HEAD")
    git("mv", "docs/메모.md", "docs/notes.md")
    git("commit", "-qm", "rename a document")
    assert not sweep.owed(tmp_path, base), "a quoted non-ASCII document name is still a document"
    git("mv", "app.py", "docs/retired.md")
    git("commit", "-qm", "retire")
    assert sweep.owed(tmp_path, base), "the deleted source side of a rename still owes the report"

    kept, stopped = {}, []
    def held(answer, owing=""):
        return sweep.held(tmp_path, "Repair", lambda text: answer, lambda a: a if isinstance(a, dict) else None,
                          stopped.append, kept.update, owing)
    with patch.object(sweep.subprocess, "run", side_effect=OSError("HEAD unreadable")):
        assert held("committed, no report") is None and kept["cleanup_owed"] == sweep.UNKNOWN
        assert held("disposition only", kept["cleanup_owed"]) is None and len(stopped) == 2, "still owed on resume"
        cleaned = {"audited": ["test_app.py"], "removed": []}
        assert held(cleaned, kept["cleanup_owed"]) == cleaned
    assert kept == {"cleanup_owed": "", "test_cleanup": cleaned}


def test_a_stop_publishes_nothing_even_after_a_fast_gate_passed(repo):
    import threading

    # The stop comes while a gate shorter than the one-second wait runs.
    halt = threading.Event()
    threading.Timer(0.2, halt.set).start()
    code, _, cut = specs.gate('python -c "import time; time.sleep(0.6)"', repo, halt)
    assert (code, cut) == (None, "사람이 멈춤")

    # The stop comes after the gate passed: neither the push nor the PR.
    def stopped(path, halt):
        halt.set()
        return report(True, True)

    web, remote = client(), Remote()
    passed = {"ok": True, "reason": "", "cmd": PASS, "tail": "ok", "head": "", "ts": 0}
    Worker.replies = [stopped]
    with patch.object(work, "ChatSession", Worker), patch.object(specs, "sh", remote), \
         patch.object(specs, "judge", return_value=passed):
        sid = made(repo, spec_block(slug="stop"))[0]["id"]
        path = started(web, sid)
        spec = specs.load("proj", sid)
        assert spec["state"] == "작업 중" and spec["fault"].startswith("사람이 멈춤")
        assert remote.pushes() == 0 and not remote.created() and path

        # The stop comes while the push runs: the pull request is not made.
        halts = []

        def passing(path, halt):
            halts.append(halt)
            return report(True, True)

        remote.on_push = lambda: halts[-1].set()
        Worker.replies = [passing]
        Worker.summaries = [lambda path, halt: halts.append(halt) or SUMMARIZED]   # the push follows this turn
        sid = made(repo, spec_block(slug="stop-late"))[0]["id"]
        started(web, sid)
        until(lambda: specs.load("proj", sid)["fault"])
        assert remote.pushes() == 1 and not remote.created()
        assert "PR 은 만들지 않았다" in specs.load("proj", sid)["fault"]


ENGLISH_PLAN = ("# Plan\n\n## Requirements\n\n| # | Need | Status |\n| --- | --- | --- |\n"
                "| 2 | Other table | Complete — PR #7 |\n\n"
                "## Steps\n\n| # | Step | Status |\n| --- | --- | --- |\n| 2 | Login | Not started |\n"
                "| 3 | Logout | Not started |\n")


@pytest.mark.parametrize("cell, row, n, done", [
    ("Complete — PR #7", "2", 7, True),
    ("Done — PR #7", "2", 7, True),          # English plans from before `Complete`
    ("완료 — PR #7", "2", 7, True),           # a Korean status cell
    ("Complete — PR #71", "2", 7, False),     # another pull request
    ("Complete — PR #7", "3", 7, False),      # another row
    ("Not completed — PR #7", "2", 7, False),
])
def test_an_english_plan_row_is_bound_to_its_steps_row_and_pr(tmp_path, cell, row, n, done):
    """The requirements table's row `2` already says `Complete — PR #7`, and it
    is not the step: only the steps table counts."""

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    plan = tmp_path / "docs/plans/p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text(ENGLISH_PLAN.replace("| 2 | Login | Not started |", f"| 2 | Login | {cell} |"),
                    encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "plan"], check=True)
    ref = {"path": "docs/plans/p.md", "row": row}
    assert specs.row_done(tmp_path, ref, n) is done
    assert specs.marker(tmp_path, ref) == "Complete"


def test_the_marker_follows_the_plan_language_and_rows_come_from_steps(tmp_path):
    plans = tmp_path / "docs/plans"
    plans.mkdir(parents=True)
    (plans / "ko.md").write_text("## 단계\n\n| # | 무엇 | 상태 |\n| --- | --- | --- |\n| 1 | 로그인 | 미착수 |\n",
                                 encoding="utf-8")
    (plans / "en.md").write_text(ENGLISH_PLAN, encoding="utf-8")
    assert specs.marker(tmp_path, {"path": "docs/plans/ko.md"}) == "완료"
    assert specs.marker(tmp_path, {"path": "docs/plans/missing.md"}) == "Complete"
    assert specs.plan_row(tmp_path, {"path": "docs/plans/en.md", "row": "3"})
    # Row `9` exists only in the requirements table.
    (plans / "en.md").write_text(ENGLISH_PLAN.replace("| 2 | Other table", "| 9 | Other table"), encoding="utf-8")
    assert specs.plan_row(tmp_path, {"path": "docs/plans/en.md", "row": "9"}) is None


def test_a_passing_gate_opens_the_pr_and_the_plan_row_follows(repo):
    plan = repo / "docs/plans/p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("## 단계\n\n| # | 무엇 | 상태 |\n| --- | --- | --- |\n| 2 | 로그인 | 미착수 |\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "plan"], check=True)
    web = client()
    remote = Remote()

    def commit_row(path, halt):
        row = path / "docs/plans/p.md"
        row.write_text(row.read_text(encoding="utf-8").replace("| 미착수 |", "| 완료 — PR #7 |"), encoding="utf-8")
        subprocess.run(["git", "-C", str(path), "commit", "-qam", "row"], check=True)
        return "행을 고쳤다"

    def commit_row_then_stop(path, halt):
        said = commit_row(path, halt)
        halt.set()
        return said

    # The row's turn first answers without the edit; the next commits it but
    # is stopped before the push; the one after pushes what is committed.
    Worker.replies = [report(True, True), "행을 고쳤다", commit_row_then_stop, "다시"]
    with patch.object(work, "ChatSession", Worker), patch.object(specs, "sh", remote):
        sid = made(repo, spec_block(plan={"path": "docs/plans/p.md", "row": "2"}))[0]["id"]
        assert made(repo, spec_block(slug="x", plan={"path": "docs/plans/p.md", "row": "9"}))[0]["id"]
        assert specs.load("proj", "x")["source"]["plan"] is None, "없는 행은 출처가 아니다"
        first = web.post(f"/api/specs/{sid}/start", json={"model": "claude:default"}).json()
        path = first["path"]
        until(lambda: specs.load("proj", sid)["fault"])   # the row's turn follows the PR text's turn
        settled(path)

        spec = specs.load("proj", sid)
        assert spec["state"] == "PR #7" and spec["pr"]["number"] == 7 and spec["pr"]["base"] == "main"
        assert spec["gate"]["ok"] and spec["plan_commit"] == "asked" and "완료 — PR #7" in spec["fault"]
        assert KICKED == [], "계획 행 커밋 전에는 리뷰 루프가 받지 않는다"
        assert remote.pushes() == 1, "행을 고치지 않은 턴은 push 도, 닫기도 하지 않는다"
        create = next(c for c in remote.calls if c[:3] == ["gh", "pr", "create"])
        assert create[create.index("--head") + 1] == sid and create[create.index("--title") + 1] == spec["goal"]
        asked = work._sessions[path].heard[-1]
        assert "`docs/plans/p.md`" in asked and "`2`" in asked and "`완료 — PR #7`" in asked

        parse(web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "행을 고쳐라"}).text)
        settled(path)
        spec = specs.load("proj", sid)
        assert spec["plan_commit"] == "asked" and spec["fault"].startswith("사람이 멈춤")
        assert remote.pushes() == 1

        parse(web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "다시"}).text)
        settled(path)
        spec = specs.load("proj", sid)
        assert spec["plan_commit"] == "pushed" and spec["fault"] is None
        assert remote.pushes() == 2, "PR 을 올릴 때, 계획 행 커밋 뒤에"
        # The loop takes the pull request only once the row's commit is up —
        # after the turn let go of the worktree, so it is waited for.
        assert KICKED == [], "Publication pauses before independent review"

        result = [r for r in chat.recall("next") if r["role"] == "result"]
        assert [r["text"] for r in result] == [f"PR #7 — {spec['goal']}. 완료 조건 2개 통과"]

        # Merged on GitHub: noticed when the list is read, and told once.
        remote.merged = True
        listed = web.get("/api/specs").json()
        assert next(s for s in listed["specs"] if s["id"] == sid)["state"] == "머지됨"
        web.get("/api/specs")
        result = [r["text"] for r in chat.recall("next") if r["role"] == "result"]
        assert result[-1].startswith("PR #7 머지됨") and len(result) == 2


# -- which checks a head needs ------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_round_checks_follow_changed_paths_and_defer_uncertain_scope_to_the_final_owner(repo):
    (repo / ".wiki/adapter.toml").write_text(
        f'[slots]\ngate_cmd = "{PASS}"\n[checks.a]\ncmd = "check a"\npaths = ["src/a/**"]\n'
        '[checks.b]\ncmd = "check b"\npaths = ["src/b/**", "src/shared.py"]\n'
        '[checks.c]\ncmd = "check c"\npaths = ["src/shared.py"]\n', encoding="utf-8")
    (repo / ".git/info/exclude").write_text(".wiki/\n", encoding="utf-8")   # the adapter stays uncommitted
    for name in ("src/a/x.py", "src/b/z.py", "src/shared.py", "requirements.txt"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    def after(*changes) -> tuple[str, list[str]]:
        _git(repo, "reset", "-q", "--hard", "origin/main")
        for change in changes:
            change()
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "change", "--allow-empty")
        got = specs.selected(repo, repo, "main", PASS)
        assert got["base_oid"] == subprocess.run(["git", "-C", str(repo), "rev-parse", "origin/main"],
                                                 capture_output=True, text=True).stdout.strip()
        return got["selection"], got["commands"]

    edit = lambda name: lambda: (repo / name).write_text("y\n", encoding="utf-8")  # noqa: E731
    deferred = ("deferred", ['git -c "core.whitespace=cr-at-eol" diff --check ' + subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "origin/main"], capture_output=True, text=True).stdout.strip()
        + ' HEAD -- . ":(exclude).wiki/decisions/" ":(exclude).wiki/memory/"'])
    assert after(edit("src/a/x.py")) == ("mapped", ["check a"])
    assert after(edit("src/shared.py")) == ("mapped", ["check b", "check c"]), "every consumer of a shared file"
    assert after(lambda: _git(repo, "mv", "src/a/x.py", "src/b/y.py")) == ("mapped", ["check a", "check b"]), \
        "both names of a rename"
    assert after(lambda: (repo / "src/b/z.py").unlink()) == ("mapped", ["check b"]), "a deletion"
    assert after(edit("src/a/x.py"), edit("notes.txt")) == deferred, "an unmapped path never starts the full gate"
    assert after(edit("requirements.txt")) == deferred, "shared configuration waits for final verification"
    assert after() == deferred, "no changed path does not authorize a full run"
    assert specs.selected(repo, repo, "no-such-base", PASS)["selection"] == "deferred", "no merge base"
    adapter = repo / ".wiki/adapter.toml"
    adapter.write_text(adapter.read_text(encoding="utf-8").replace('["src/a/**"]', '"src/a"'), encoding="utf-8")
    assert after(edit("src/a/x.py")) == deferred, "a malformed map never starts the full gate"
    adapter.write_text(f'[slots]\ngate_cmd = "{PASS}"\n[checks.whole]\ncmd = "{PASS}"\npaths = ["*"]\n', encoding="utf-8")
    assert after(edit("src/a/x.py")) == deferred, "mapping the final command does not authorize it during repair"


def test_only_a_passing_final_gate_on_the_same_identity_stands():
    head, oid, env = "a" * 40, "b" * 40, "d"
    final = {"head": head, "base_oid": oid, "environment_digest": env, "ok": True}

    def why(**validation) -> str:
        return specs.proven({"validation": validation}, head, oid, env)

    assert why(final=final) == ""
    assert "결과가 없다" in why(round={"head": head, "base_oid": oid, "ok": True}), "a targeted pass is not proof"
    assert "통과하지 않았다" in why(final={**final, "ok": False})
    assert "아직 돌고" in why(final=final, phase="final_running")
    assert "다른 커밋" in why(final={**final, "head": "c" * 40}), "a pass on head A does not merge B"
    assert "base" in why(final={**final, "base_oid": "c" * 40})
    assert "환경" in why(final={**final, "environment_digest": "e"})
    assert "결과가 없다" in specs.proven({}, head, oid, env), "a spec from before `validation`"
    unread = {**final, "base_oid": ""}
    assert "base" in specs.proven({"validation": {"final": unread}}, head, "", env), "an unread base proves nothing"


@pytest.mark.parametrize("cmd, why", [
    ('python -c "open(\'left.txt\', \'w\').write(\'x\')"', "작업트리를 바꿨다"),
    ("git -c user.name=c -c user.email=c@c commit -q --allow-empty -m gate", "HEAD 를 바꿨다"),
])
def test_a_gate_that_changes_what_it_checked_fails_whatever_it_exits_with(repo, cmd, why):
    import threading

    (repo / ".git/info/exclude").write_text(".wiki/\n", encoding="utf-8")
    verdict = specs.judge(repo, [cmd], threading.Event())
    assert not verdict["ok"] and verdict["code"] == 0 and why in verdict["reason"]
    assert specs.judge(repo, [PASS, FAIL, PASS], threading.Event())["commands"] == [PASS, FAIL, PASS]


def test_a_gate_whose_head_is_not_the_expected_commit_runs_nothing(repo):
    import threading

    (repo / ".git/info/exclude").write_text(".wiki/\n", encoding="utf-8")
    ran = 'python -c "open(\'ran.txt\', \'w\')"'
    verdict = specs.judge(repo, [ran], threading.Event(), expect="0" * 40)
    assert not verdict["ok"] and "확인한 커밋 000000000000 가 아니다" in verdict["reason"] and verdict["code"] is None
    assert not (repo / "ran.txt").exists()
    head = specs.sh(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    assert specs.judge(repo, [PASS], threading.Event(), expect=head)["ok"]


def test_a_harvested_decision_record_is_not_uncommitted_work_but_anything_else_is(repo):
    # The start hook (`tool/sync.py`) left a record that waits for a person's batch commit.
    (repo / ".git/info/exclude").write_text(".wiki/*\n!.wiki/decisions/\n", encoding="utf-8")
    (repo / ".wiki/decisions").mkdir(parents=True, exist_ok=True)
    (repo / ".wiki/decisions/2026-10-22-246-fix-x.md").write_text("# fix x\n", encoding="utf-8")
    assert specs.sh(["git", "status", "--porcelain"], repo).stdout == "?? .wiki/\n", "Git folds the folder"
    assert not specs.dirty(repo) and specs.judge(repo, [PASS], threading.Event())["ok"]
    # A cleared conversation's memory pair (`main/memory.py`), unignored: it failed a refactor card's
    # freeze as "tests not committed" after every test was committed.
    (repo / ".git/info/exclude").write_text(".wiki/*\n!.wiki/decisions/\n!.wiki/memory/\n", encoding="utf-8")
    (repo / ".wiki/memory").mkdir()
    (repo / ".wiki/memory/2026-10-24-070333-next.raw.md").write_text("# said\n", encoding="utf-8")
    assert not specs.dirty(repo)
    (repo / "left.txt").write_text("x", encoding="utf-8")
    assert specs.dirty(repo) and specs.judge(repo, [PASS], threading.Event())["reason"] == "커밋 안 된 변경"
    plain = repo.parent / "plain"
    plain.mkdir()
    assert specs.dirty(plain), "a status Git cannot give is never clean"


def test_every_other_reader_of_the_checkout_leaves_the_harvested_record_out_too(repo):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import verify
    from main import maintenance, refactor, verification

    (repo / ".git/info/exclude").write_text(".wiki/*\n!.wiki/decisions/\n", encoding="utf-8")
    record = ".wiki/decisions/2026-10-22-246-fix-x.md"
    (repo / ".wiki/decisions").mkdir(parents=True, exist_ok=True)
    (repo / record).write_text("# fix x\n", encoding="utf-8")
    head = specs.sh(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    # Merge preparation and refactor finishing never take a person's record into their own commit.
    assert maintenance.changes(repo) == set() and verification.checkout_proven(repo, head) == ""
    # Live (ai-companion-voice-agent #257): records harvested from merged PRs stopped merge preparation's
    # final gate with `커밋하지 않은 변경이 있어 최종 검증 결과를 사용할 수 없습니다`.
    real_run = verify.run
    offline = patch.object(verify, "run", side_effect=lambda a, r: "" if a[1] in ("fetch", "merge-base") else real_run(a, r))
    with offline:
        assert verify.identity(repo, "main")[0] == head
        # Untracked harvested records are ignored by lint and excluded from the proof signature (#683).
        proof = verify.final(repo, "main", local_command="check", local_only=True, judge=lambda *_: {"ok": True, "head": head})
        verify.confirm(repo, repo, "main", "check", proof, local_only=True)
        (repo / record).write_text("# fix x, as a check reads it\n", encoding="utf-8")
        verify.confirm(repo, repo, "main", "check", proof, local_only=True)
        (repo / record).write_text("# fix x\n", encoding="utf-8")
    assert maintenance.indexes(repo) == [], "nor index what it leaves out"
    specs.sh(["git", "add", "-f", "--", record], repo)
    assert maintenance.changes(repo) == {record} and specs.dirty(repo), "a staged record is a change"
    specs.sh(["git", "reset", "-q", "--", record], repo)
    (repo / "left.txt").write_text("x", encoding="utf-8")
    assert verification.checkout_proven(repo, head), "anything else still is"
    with offline, pytest.raises(RuntimeError, match="커밋하지 않은 변경"):
        verify.identity(repo, "main")

    # A read-only turn whose status Git cannot read stops; two failed reads are not "unchanged".
    real = specs.sh
    broken = lambda args, cwd, timeout=60: subprocess.CompletedProcess(args, 128, "", "fatal: index file corrupt") \
        if "status" in args else real(args, cwd, timeout)  # noqa: E731
    with patch.object(specs, "sh", broken), pytest.raises(refactor.Stop) as stopped:
        refactor.turn(SimpleNamespace(repo=repo, budget=Mock(), halt=threading.Event()),
                      {"role": {"model": "", "effort": ""}}, "Audit", "", repo)
    assert stopped.value.reason == "git" and "index file corrupt" in stopped.value.detail


def test_the_deferred_gate_leaves_committed_harvested_records_out_of_its_whitespace_check(repo):
    """ai-companion-voice-agent's plan #248 stopped twice on `git diff --check`: the records it
    committed were CRLF, as most there are from when that repository ran autocrlf."""

    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / ".wiki/decisions").mkdir(parents=True, exist_ok=True)
    (repo / ".wiki/decisions/2026-10-22-238-fix-x.md").write_bytes(b"---\r\nscope: project\r\n---\r\n\r\n# fix x\r\n")
    _git(repo, "add", "-f", ".wiki/decisions")
    _git(repo, "commit", "-qm", "records")
    gate = specs.selected(repo, repo, "main", PASS)
    assert gate["selection"] == "deferred" and specs.judge(repo, gate["commands"], threading.Event())["ok"]
    (repo / "code.py").write_text("x = 1 \n", encoding="utf-8")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-qm", "code")
    failed = specs.judge(repo, specs.selected(repo, repo, "main", PASS)["commands"], threading.Event())
    assert not failed["ok"] and "code.py" in failed["tail"], "the task's own whitespace still fails"


def test_the_deferred_gate_reads_a_cr_before_the_line_end_as_a_line_end(repo):
    """ai-companion-voice-agent #248's merge preparation rewrote `graph.json` and `.omm`, which that repository
    commits as CRLF, and its own commit failed `git diff --check` twice on every changed line's CR."""

    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / "graph.json").write_bytes(b'{\r\n "a": 1\r\n}\r\n')
    _git(repo, "add", "graph.json")
    _git(repo, "commit", "-qm", "crlf index")
    assert specs.judge(repo, specs.selected(repo, repo, "main", PASS)["commands"], threading.Event())["ok"]
    _git(repo, "config", "core.whitespace", "tab-in-indent")
    (repo / "code.py").write_bytes(b"if x:\r\n\ty = 1\r\n")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-qm", "code")
    failed = specs.judge(repo, specs.selected(repo, repo, "main", PASS)["commands"], threading.Event())
    assert not failed["ok"] and "code.py" in failed["tail"], "the repository's own rules still apply"
    real = specs.sh

    def unreadable(args, cwd, timeout=60):
        if args[:3] == ["git", "config", "--get"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: unable to read config")
        return real(args, cwd, timeout)
    with patch.object(specs, "sh", unreadable):
        chosen = specs.selected(repo, repo, "main", PASS)
    assert not specs.judge(repo, chosen["commands"], threading.Event())["ok"], "a failed read never weakens the rules"


def test_indexes_the_start_hook_rebuilt_are_not_uncommitted_work_while_they_match_its_receipt(repo):
    """Every review in ai-coding-wiki began with a repair turn that only committed `corpus.json` and
    `graph.json`, which the start hook had rebuilt after the implementer pushed new documents."""

    import importlib

    from common import indexes
    worktrees = importlib.import_module("workspace.worktrees")   # the package re-exports a function of that name

    for name in indexes.INDEXES:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text('{"docs": []}', encoding="utf-8")
    _git(repo, "add", "-f", *indexes.INDEXES)
    _git(repo, "commit", "-qm", "indexes")
    import verify
    from main import verification

    def hook(text: str) -> None:   # as `tool/sync.py`: HEAD first, then the files, then what it wrote
        at = indexes.head(repo)
        for name in indexes.INDEXES:
            (repo / name).write_text(text, encoding="utf-8")
        indexes.record(repo, {name: text for name in indexes.INDEXES}, at)

    for name in indexes.INDEXES:
        (repo / name).write_text('{"docs": ["rebuilt"]}', encoding="utf-8")
    assert specs.dirty(repo), "without a receipt nobody can say whose they are"
    hook('{\n "docs": ["rebuilt"]\n}\n')
    assert specs.judge(repo, [PASS], threading.Event())["ok"]
    head = specs.sh(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    real_run = verify.run
    offline = patch.object(verify, "run", side_effect=lambda a, r: "" if a[1] in ("fetch", "merge-base") else real_run(a, r))
    with offline:
        assert verify.identity(repo, "main")[0] == head and verification.checkout_proven(repo, head) == "", \
            "the final gate and the live checks agree"
    assert (repo / ".wiki/corpus.json").read_text(encoding="utf-8") == '{\n "docs": ["rebuilt"]\n}\n', "nothing put back"
    branch = specs.sh(["git", "branch", "--show-current"], repo).stdout.strip()
    with patch.object(worktrees, "_git", side_effect=lambda r, *a: specs.sh(["git", *a], r) if a[0] != "fetch"
                      else subprocess.CompletedProcess(a, 0, "", "")):
        assert worktrees.adopt(repo, branch, head) == repo.resolve(), "nor does adopting the PR's checkout stop"
    (repo / ".wiki/corpus.json").write_text('{"docs": ["edited by hand"]}', encoding="utf-8")
    assert specs.judge(repo, [PASS], threading.Event())["reason"] == "커밋 안 된 변경", "an edit after the hook counts"
    with offline, pytest.raises(RuntimeError, match="커밋하지 않은 변경"):
        verify.identity(repo, "main")
    assert verification.checkout_proven(repo, head)
    # The receipt is the bytes the hook wrote, never the file read back: an edit made meanwhile is not certified.
    at = indexes.head(repo)
    (repo / ".wiki/corpus.json").write_text('{"docs": ["edited while the graph was built"]}', encoding="utf-8")
    indexes.record(repo, {".wiki/corpus.json": '{"docs": ["hook output"]}'}, at)
    assert specs.dirty(repo)
    # A receipt from before a document commit certifies nothing, even for the same bytes.
    hook('{"docs": ["old"]}')
    _git(repo, "checkout", "--", *indexes.INDEXES)
    (repo / "next.md").write_text("# Next\n", encoding="utf-8")
    _git(repo, "add", "next.md")
    _git(repo, "commit", "-qm", "next")
    (repo / ".wiki/corpus.json").write_text('{"docs": ["old"]}', encoding="utf-8")
    assert specs.dirty(repo), "restored by hand on a later commit"
    _git(repo, "checkout", "--", ".wiki/corpus.json")
    hook('{"docs": ["rebuilt"]}')
    _git(repo, "add", "-f", ".wiki/graph.json")
    assert specs.dirty(repo), "a staged copy is somebody's"


def test_a_code_only_commit_after_the_hook_rebuilt_the_indexes_leaves_them_the_hooks(repo, monkeypatch):
    """A review repair that commits only code moves HEAD past the receipt, and no newer document makes the hook
    rebuild, so the next round began with the same repair turn. No document changed, so the output is still the
    hook's; adopting the PR held by another checkout does not stop on it either. Nothing is rewritten: an
    unrecorded edit and a restore chosen after a document commit stay somebody's."""

    import importlib
    import importlib.util

    from common import indexes
    worktrees = importlib.import_module("workspace.worktrees")
    loaded = importlib.util.spec_from_file_location("start_hook", Path(__file__).parent / "sync.py")
    hook = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(hook)
    monkeypatch.setattr(hook, "due", lambda *_: False)
    monkeypatch.setattr(sys, "argv", ["sync.py", "--project", str(repo), "--quiet"])

    (repo / "docs").mkdir()
    (repo / "docs/guide.md").write_text("# Guide\n", encoding="utf-8")
    for name in indexes.INDEXES:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text('{"docs": []}', encoding="utf-8")
    _git(repo, "add", "-f", *indexes.INDEXES, "docs/guide.md")
    _git(repo, "commit", "-qm", "document and old indexes")
    hook.main()
    assert not specs.dirty(repo)
    (repo / "code.py").write_text("fixed = True\n", encoding="utf-8")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-qm", "code-only review repair")
    assert not specs.dirty(repo), "still the hook's at the repair's HEAD"
    head =specs.sh(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    branch = specs.sh(["git", "branch", "--show-current"], repo).stdout.strip()
    held = repo.parent / "held"
    _git(repo, "switch", "-q", "--detach")
    _git(repo, "worktree", "add", "-q", str(held), branch)
    (held / ".wiki/corpus.json").unlink()
    monkeypatch.setattr(sys, "argv", ["sync.py", "--project", str(held), "--quiet"])
    hook.main()   # a checkout of its own: its own rebuild and receipt
    assert specs.sh(["git", "status", "--porcelain"], held).stdout.strip()
    with patch.object(worktrees, "_git", side_effect=lambda r, *a: specs.sh(["git", *a], r) if a[0] != "fetch"
                      else subprocess.CompletedProcess(a, 0, "", "")), \
         patch.object(worktrees, "worktree_home", lambda r: repo.parent / "trees"):
        assert worktrees.adopt(repo, branch, head) == repo.parent / "trees" / worktrees.folder_for(branch)
    monkeypatch.setattr(sys, "argv", ["sync.py", "--project", str(repo), "--quiet"])
    old = {name: (repo / name).read_bytes() for name in indexes.INDEXES}
    personal = '{"personal": "keep this graph edit"}'
    (repo / ".wiki/graph.json").write_text(personal, encoding="utf-8")
    _git(repo, "commit", "-qm", "another repair", "--allow-empty")
    hook.main()
    assert (repo / ".wiki/graph.json").read_text(encoding="utf-8") == personal and specs.dirty(repo)
    _git(repo, "checkout", "--", *indexes.INDEXES)
    (repo / "docs/guide.md").write_text("# Guide, revised\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "a document")
    for name, body in old.items():
        (repo / name).write_bytes(body)
    hook.main()
    assert all((repo / name).read_bytes() == body for name, body in old.items()), "a chosen restore stays"
    assert specs.dirty(repo), "and is somebody's after a document commit"
    # Everything else the indexes are built from: a document Windows collects in capitals, an ignore rule,
    # a tree with a symbolic link or submodule, which can bring documents in through any path. Code alone is not.
    for changed in ("docs/NOTES.MD", "docs/.gitignore", "code.py", "docs/link", "docs/vendor", "more.py"):
        at = indexes.head(repo)
        if changed in ("docs/link", "docs/vendor"):
            _git(repo, "update-index", "--add", "--cacheinfo",
                 f"120000,{specs.sh(['git', 'hash-object', '-w', 'code.py'], repo).stdout.strip()},{changed}"
                 if changed == "docs/link" else f"160000,{at},{changed}")
        else:
            (repo / changed).write_text("y\n", encoding="utf-8")
            _git(repo, "add", "-f", changed)
        _git(repo, "commit", "-qm", changed)
        assert indexes._same_sources(repo, at, indexes.head(repo)) == (changed == "code.py"), changed


def test_the_pr_body_gives_harvest_its_what_and_why():
    spec = {"id": "fix-login", "repo": "proj", "goal": "Return to the page after login",
            "summary": dict(TOLD, changes=[{"what": "로그인 뒤 원래 페이지로 돌아간다", "where": []}], why="화면은 기록을 모른다."),
            "decisions": [{"what": "Run it on the server", "why": "The screen has no history", "rejected": "history"}],
            "report": [{"item": PASS, "pass": True, "evidence": "git version 2"}],
            "gate": {"cmd": PASS, "tail": "git version 2"},
            "grounds": {"pages": ["craft/x"], "files": ["a.txt:1"], "rules": []}}
    _, text = harvest.record({"number": 7, "title": "로그인 뒤 원래 페이지로", "body": specs.body_of(spec),
                              "headRefName": "fix-login", "mergedAt": "2026-09-25"}, 0)
    assert "What. 로그인 뒤 원래 페이지로 돌아간다" in text and "Why. 로그인이 필요한 페이지는" in text
    assert "화면은 기록을 모른다." in text


def test_the_pr_goes_up_as_the_worker_wrote_it_for_a_reader_new_to_the_code(repo):
    """#262 went up with its spec's goal as the summary, translated: orders to
    the worker (`헬퍼를 추가하십시오`), none of it what the change did. Its
    worker's own summary then passed every check and still read as a list of
    function names. Right before the PR the server asks for the text in a turn
    of its own, with a guide and spec → PR examples; code names stay out of
    the prose; a summary that fails goes back once with the reasons."""

    goal = "Add one private helper. Replace both duplicated sequences."
    told = dict(TOLD, changes=[{"what": "돌아갈 주소를 기억한다.", "where": ["`code.py`"]}])
    # The first answer narrated code, as #262's worker did, and cited a name the diff lacks.
    narrated = dict(told, changes=[{"what": "`login_done`이 `remember_target`을 부른다", "where": ["`nope.py`"]}])

    def committed(path, halt):
        (path / "code.py").write_text("back = True\n", encoding="utf-8")
        _git(path, "add", "code.py")
        _git(path, "commit", "-qm", "redirect")
        return report(True, True)

    remote = Remote()
    Worker.replies = [committed]
    Worker.summaries = ["```pr-summary\n" + json.dumps(s, ensure_ascii=False) + "\n```" for s in (narrated, told)]
    with patch.object(work, "ChatSession", Worker), patch.object(specs, "sh", remote):
        sid = made(repo, spec_block(goal=goal))[0]["id"]
        started(client(), sid)
        until(lambda: specs.load("proj", sid)["state"].startswith("PR #") or specs.load("proj", sid)["fault"])
    saved = specs.load("proj", sid)
    assert not saved["fault"] and not saved["writing"] and not Worker.summaries
    heard = [text for w in Worker.made if w.parent_id for text in w.heard]
    assert len(heard) == 2 and not any(w.alive for w in Worker.made if w.parent_id)
    assert heard[-2].startswith(pr_text.WRITE[:60]), "the guide"
    assert "## Form: feature-with-behaviour-change" in heard[-2] and "## Form: fix" not in heard[-2], \
        "the one form code reads off a one-file code change, with its example"
    assert "a code name in prose (`login_done`)" in heard[-1] and "`nope.py` is not in this branch's diff" in heard[-1]
    create = next(c for c in remote.calls if c[:3] == ["gh", "pr", "create"])
    assert create[create.index("--title") + 1] == TOLD["title"]
    assert ("## 배경\n\n로그인이 필요한 페이지는 로그인 화면을 거친다.\n\n## 바뀐 점\n\n- 돌아갈 주소를 기억한다.\n"
            "  - 위치: `code.py`\n\n## 동작 변화\n\n전에는 첫 화면으로 갔다.\n\n## 변경 이유\n\n") in remote.body
    assert "## 확인\n\n- 돌아가는 경우를 테스트했다.\n\n<details>" in remote.body
    assert "Add one private helper" not in remote.body and "서버에서 돌린다" not in remote.body, "no spec sentence"
    assert saved["goal"] == goal and KICKED == []

    assert pr_text.problems(dict(told, why="헬퍼를 추가하십시오"), "code.py") == [
        "an order, not a description: 헬퍼를 추가하십시오"]
    assert pr_text.problems(dict(told, title="Share wiring"), "code.py") == ["not Korean: Share wiring"]
    assert [p.split(")")[0] for p in pr_text.problems(dict(told, changes=[{"what": w, "where": []} for w in (
        "판정은 routes_proactive.py 에 있다", "eval_once 를 부른다", "src/api/routes 아래로 옮겼다", "_helper 를 부른다",
        "A/B 실험과 HTTP/2 연결은 그대로다")]), "code.py")] == [   # review round 1: `A/B` is prose, `_helper` is not
        "a code name in prose (routes_proactive", "a code name in prose (eval_once",
        "a code name in prose (src/api/routes", "a code name in prose (_helper"]
    assert pr_text.problems(dict(told, changes=[{"what": "고쳤다", "where": ["설명만 있다"]}]), "code.py") == [
        "a `where` entry names nothing in backticks: 설명만 있다"]
    spec = {"id": "x", "repo": "proj", "goal": goal, "decisions": [], "report": [],
            "gate": {"cmd": "pytest", "tail": "1 passed"}, "grounds": {"pages": [], "files": []},
            "refactor": {"detail": {"title": "Share wiring", "problem": "Both repeat it.", "keep": ["Gate order"]}}}
    body = specs.body_of(spec, "3\t1\tsrc/a.py\n-\t-\tlogo.png\n")
    assert "확인된 사실만" in body and goal not in body and "Both repeat it." not in body and "Gate order" not in body
    assert "2개 파일 · +3 −1\n\n- `src/a.py` +3 −1\n- `logo.png` 바이너리" in body
    assert pr_text.title_of(spec) == "x — PR 요약이 검사를 통과하지 못했습니다"
    # A summary saved before this shape is none: facts only, never a `KeyError` (review round 1).
    legacy = dict(spec, summary={"title": "옛 제목", "changes": ["옛 줄"], "why": "옛 이유", "review": []})
    assert "확인된 사실만" in specs.body_of(legacy) and pr_text.title_of(legacy).startswith("x — ")
    capped = Remote()   # its own recorder: the earlier turn's worker may still be writing to `remote`'s
    with patch.object(specs, "sh", capped):
        specs.pull_request(repo, "b", "main", "가" * 300, "body")
    sent = next(c for c in capped.calls if c[:3] == ["gh", "pr", "create"])
    assert sent[sent.index("--title") + 1] == "가" * 255 + "…", "GitHub caps titles at 256"


def test_a_stopped_pr_text_turn_or_a_stale_summary_never_keeps_a_task_from_its_text(repo):
    """Review round 1 of #242: a writing turn that failed never reached the
    check, left `writing` set, and every later turn was ignored; a summary
    kept from an earlier head, or saved in the previous shape, went up as is."""

    def stopped(path, halt):
        raise RuntimeError("cancelled writing turn")

    remote, web = Remote(), client()
    Worker.replies, Worker.summaries = [report(True, True)], [stopped]
    with patch.object(work, "ChatSession", Worker), patch.object(specs, "sh", remote):
        sid = made(repo, spec_block())[0]["id"]
        path = started(web, sid)
        until(lambda: specs.load("proj", sid).get("writing") and work._runs[path].done and path not in work._busy)
        assert not remote.created()
        # A person's plain talk is no answer; their own report is a new completion.
        Worker.replies = ["Looking.", report(True, True)]
        for text in ("Where are we?", "Finish it"):
            assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": text}).status_code == 200
            settled(path)
            if text == "Where are we?":
                assert specs.load("proj", sid)["writing"], "plain talk leaves the request standing"
        until(lambda: specs.load("proj", sid)["state"].startswith("PR #"))
        heard = [h for w in Worker.made for h in w.heard]
        assert sum(h.startswith(WRITE_ASKS) for h in heard) == 2, "the text is asked again for the new report"
        # A summary from an earlier head, or in the earlier shape, is not reused for the next report.
        for stale in (dict(TOLD, title="옛 제목"), {"title": "옛 제목", "changes": ["옛 줄"], "why": "y", "review": []}):
            specs.update("proj", sid, summary=stale, state="작업 중", pr=None)
            assert specs.check(repo, work.Run(Worker(repo), task=True), report(True, True)) is not None
            assert specs.load("proj", sid)["summary"] is None and specs.load("proj", sid)["writing"]
            specs.update("proj", sid, writing=None)
    work.close_all()


def test_a_spec_attached_to_a_pr_into_a_non_default_base_is_republished_there(tmp_path):
    """rfg_rag PR #64 was published by hand into `dev` and attached to its spec.
    A spec-update republished it against the default `main`, and `existing_pr`
    refused a second PR from the same branch, so the task could not return to
    review. The attached PR's base must win over the default, without asking GitHub."""

    spec = {"pr": {"number": 64, "base": "dev", "branch": "review-kiwi-bm25-tokenizer"}}
    with patch.object(specs, "sh", side_effect=AssertionError("asked for the default branch")):
        assert specs.base_of(spec, tmp_path).stdout == "dev"
        assert specs.local_base(spec, tmp_path) == "dev"
    assert specs.own_base({**spec, "base": "release"}) == "release", "`[다시 PR]`'s base still wins"


@pytest.mark.parametrize("explicit, expected", [("", "dev"), ("release", "release")])
def test_legacy_final_debt_check_uses_the_attached_pr_base(tmp_path, monkeypatch, explicit, expected):
    monkeypatch.setattr(specs.verify, "policy", lambda *_a, **_k: None)
    monkeypatch.setattr(specs, "gate_of", lambda *_: PASS)
    spec = {"base": explicit, "pr": {"base": "dev"}, "done": [PASS]}
    assert specs.required(tmp_path, spec) == f"{PASS} && {specs.debt.command(expected)}"


def test_sync_touch_writes_git_dir_and_nested_md_keeps_index_receipt(repo):
    import importlib.util
    from common import indexes

    loaded = importlib.util.spec_from_file_location("start_hook_sync", Path(__file__).parent / "sync.py")
    hook = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(hook)

    (repo / ".wiki").mkdir(exist_ok=True)
    (repo / ".wiki/.sync").write_text("1700000001", encoding="utf-8")
    _git(repo, "add", "-f", ".wiki/.sync")
    _git(repo, "commit", "-qm", "seed sync")

    assert hook.due(repo, 3600)
    hook.touch(repo)
    assert not hook.due(repo, 3600)
    assert (repo / ".wiki/.sync").read_text(encoding="utf-8") == "1700000001"
    assert not specs.sh(["git", "status", "--porcelain"], repo).stdout.strip()
    assert (indexes.git_dir(repo) / hook.GIT_STAMP).is_file()

    # Nested markdown outside docs/ and .wiki/ never invalidates a receipted index.
    at = indexes.head(repo)
    (repo / "crates/core").mkdir(parents=True)
    (repo / "crates/core/README.md").write_text("# crate\n", encoding="utf-8")
    _git(repo, "add", "crates/core/README.md")
    _git(repo, "commit", "-qm", "nested readme")
    assert indexes._same_sources(repo, at, indexes.head(repo))

    # Root *.md, docs/*.md, and .wiki/*.md still invalidate.
    for path in ("NOTES.md", "docs/new.md", ".wiki/page.md"):
        prev = indexes.head(repo)
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("# doc\n", encoding="utf-8")
        _git(repo, "add", "-f", path)
        _git(repo, "commit", "-qm", path)
        assert not indexes._same_sources(repo, prev, indexes.head(repo)), path
