"""The release card and its buttons (`main.release_api`): what a press would publish, the press, and the test build."""

from __future__ import annotations

import shutil
import subprocess
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import release, release_api, release_publish as rp
from test_github_release import FakeGitHub


def git(repo, *args) -> str:
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr + done.stdout
    return done.stdout.strip()


def commit(repo, n):
    for _ in range(n):
        git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def release_history(tmp_path_factory):
    repo = tmp_path_factory.mktemp("release-history")
    git(repo, "init", "-q", "-b", "main")
    first = commit(repo, 1)
    return repo, first, commit(repo, 2)


@pytest.fixture
def project(monkeypatch, tmp_path, release_history):
    """Give every card its own writable copy of the three real commits."""

    template, first, head = release_history
    repo = shutil.copytree(template, tmp_path / "app")
    fake = FakeGitHub("o/r", main=head).install(monkeypatch)
    monkeypatch.setattr(rp, "LEDGER", tmp_path / "ledger")
    monkeypatch.setattr(release_api.channels, "repo_for", lambda name: repo if name == "app" else None)
    monkeypatch.setattr(release, "remote", lambda repo: "github.com/o/r")
    monkeypatch.setattr(release, "pin", lambda repo, ref: head if ref == "origin/main" else pytest.fail(ref))
    monkeypatch.setattr(release, "settings", lambda repo, sha: {"version_source": "v.json", "android": {}})
    monkeypatch.setattr(release, "seed", lambda repo, sha, source: "0.1.0")
    monkeypatch.setattr(release_api, "_runs", {})
    monkeypatch.setattr(release_api, "_presses", {})
    monkeypatch.setattr(release_api, "_sweep", [])
    monkeypatch.setattr(release, "KEYS", tmp_path / "keys")
    monkeypatch.setattr(release_api, "_deadline", [])
    monkeypatch.setattr(release_api, "_revs", {})
    monkeypatch.setattr(release_api, "_boot", ["one"])
    monkeypatch.setattr(release_api.runtime, "stopping", threading.Event())
    app = FastAPI()
    app.include_router(release_api.router)
    return TestClient(app), fake, first


def test_before_a_first_release_the_card_shows_the_seed_and_offers_no_choice(project):
    client, fake, _ = project
    fake.add("android-test-1721b04", prerelease=True)   # a test prerelease never counts
    card = client.get("/api/release/app").json()

    assert card["last"] is None and card["versions"] == {"first": "0.1.0"}
    assert card["ahead"] == 3 and card["press"]["state"] == "none" and card["key"] is None and card["rehearsal"]["state"] == "idle"
    assert card["kinds"] == ["android"] and card["first_apk"]   # what a press ships, read from the pinned commit


def test_the_card_shows_each_choice_from_the_last_production_release_and_the_commits_since(project):
    client, fake, first = project
    fake.add("v0.1.0", target=first)
    fake.add("v0.1.1")
    fake.refs["v0.1.1"] = first
    fake.refs["v0.1.2"] = first   # a taken version is skipped, as the attempt skips it
    card = client.get("/api/release/app").json()

    assert card["last"] == "v0.1.1" and card["ahead"] == 2
    assert card["versions"] == {"patch": "0.1.3", "minor": "0.2.0", "major": "1.0.0"} and card["refused"] == {}


@pytest.mark.parametrize("preparing", [True, False])
def test_opening_the_card_during_a_press_skips_the_remote_preview(project, monkeypatch, preparing):
    client, fake, _ = project
    started = threading.Event()
    finish = threading.Event()
    original = release.pin
    monkeypatch.setattr(release, "pin", lambda *args: pytest.fail("fetched main during a release"))

    def work(*args, progress=None, **kwargs):
        if progress:
            progress("building")
        started.set()
        finish.wait(30)
        return {"state": "prepared" if preparing else "published"}

    if preparing:
        monkeypatch.setattr(release_api.release_package, "prepare", work)
        action, params = "prepare", {"platform": "both"}
    else:
        monkeypatch.setattr(rp, "publish", work)
        action, params = "publish", {"bump": "patch"}
    response = client.post(f"/api/release/app/{action}", params={**SEEN, "version": "0.1.11", **params})
    assert response.status_code == 200
    worker = release_api._presses["app"]["thread"]
    try:
        assert started.wait(5)
        card = client.get("/api/release/app").json()
        if preparing:
            assert card["press"]["stage"] == "building" and card["press"]["platform"] == "both"
        assert card["deferred"] and card["press"]["state"] == "running"
        assert card["press"]["preparing"] is preparing and not fake.calls
        assert client.get("/api/release/app/rehearsal").json()["press"] == card["press"]
    finally:
        monkeypatch.setattr(release, "pin", original)
        finish.set()
        worker.join(5)
    refreshed = client.get("/api/release/app").json()
    assert refreshed["settled"] > card["settled"] and refreshed["sha"]


def test_a_transient_tag_lookup_failure_only_loses_the_commit_count(project, monkeypatch):
    client, fake, _ = project
    fake.add("v0.1.10")
    fake.refs["v0.1.11"] = "a" * 40

    def timeout(*args):
        raise release_api.gh.Failed("TLS handshake timeout", None)

    monkeypatch.setattr(release_api.gh, "tag", timeout)
    card = client.get("/api/release/app").json()
    assert card["ahead"] is None and card["versions"]["patch"] == "0.1.12"
    monkeypatch.setattr(release_api.gh, "tags", timeout)
    assert "TLS handshake timeout" in client.get("/api/release/app").json()["error"]


def test_a_choice_android_cannot_carry_leaves_the_others_and_a_lost_tag_counts_nothing(project):
    client, fake, first = project
    fake.add("v1.999.0", target=first)
    del fake.refs["v1.999.0"]   # listed, but its tag is gone
    card = client.get("/api/release/app").json()

    assert card["versions"] == {"patch": "1.999.1", "major": "2.0.0"} and "versionCode" in card["refused"]["minor"]
    assert card["last"] == "v1.999.0" and card["ahead"] is None   # unknown, never the whole history


def test_a_project_without_managed_builds_can_share_its_last_release(project, monkeypatch):
    client, fake, first = project

    def missing(repo, sha):
        raise release.NoReleaseSettings()

    monkeypatch.setattr(release, "settings", missing)
    monkeypatch.setattr(release, "seed", lambda *args: pytest.fail("read a build version"))
    fake.add("v0.1.11", prerelease=True)
    card = client.get("/api/release/app").json()
    assert card["unconfigured"] and card["last"] is None and "versions" not in card
    assert "guide" not in card and "error" not in card
    fake.add("v0.1.10", target=first)
    card = client.get("/api/release/app").json()
    assert card["last"] == "v0.1.10" and card["ahead"] == 2
    assert card["unconfigured"] and card["press"]["state"] == "none"
    assert all(method == "GET" for method, *_ in fake.calls)


def test_an_unknown_project_cannot_read_or_stop_a_build(project):
    client, *_ = project
    assert client.get("/api/release/elsewhere").status_code == 404
    release_api._runs["elsewhere"] = {"state": "failed", "rev": 1, "left": ["C:/kept"]}   # an unresolved project's
    gone = client.post("/api/release/elsewhere/stop", params={"run_id": "x"})
    assert gone.status_code == 404 and "C:/kept" not in gone.text


def test_source_version_and_approval_are_bound_to_the_package_on_main(project, monkeypatch):
    client, fake, _ = project
    monkeypatch.setattr(release, "settings", lambda *_: {"version_source": "package.json", "package": {}})
    card = client.get("/api/release/app").json()
    assert card["package"] is True and card["versions"] == {"first": "0.1.0"}
    args = {"remote": card["remote"], "sha": card["sha"], "version": card["versions"]["first"]}
    assert client.post("/api/release/app/prepare", params={**args, "platform": "other"}).status_code == 400
    assert client.post("/api/release/app/approve", params={**args, "attempt": "../x"}).status_code == 400
    rp.reserve(card["remote"], {**args, "repo": str(release_api.channels.repo_for("app")), "id": "a"*24,
        "state": "prepared", "platform": "windows", "tag": "v0.1.0", "notes": "notes",
        "manifest": [{"name": "setup.exe", "path": "private", "size": 7, "sha256": "1"*64}]})
    reviewed = client.get("/api/release/app").json()["candidate"]
    assert reviewed["version"] == "0.1.0" and reviewed["notes"] == "notes" and "path" not in reviewed["files"][0]
    fake.add("v0.1.0")
    card = client.get("/api/release/app").json()
    assert card["versions"]["patch"] == "0.1.1" and "candidate" not in card


def test_package_bumps_past_unchanged_seed_and_rechecks_tags(project, monkeypatch):
    client, fake, first = project
    fake.add("v0.1.11", target=first)
    monkeypatch.setattr(release, "settings", lambda *_: {"version_source": "package.json", "package": {}})
    monkeypatch.setattr(release, "seed", lambda *_: "0.1.11")
    card = client.get("/api/release/app").json()
    assert card["versions"] == {"patch": "0.1.12", "minor": "0.2.0", "major": "1.0.0"}
    assert "unavailable" not in card and card["notes_draft"].count("- change") == 2
    params = dict(remote=card["remote"], sha=card["sha"], version="0.1.12", platform="windows", bump="patch")
    path = "/api/release/app/prepare"
    assert client.post(path, params={**params, "bump": "unknown"}).status_code == 400
    monkeypatch.setattr(release, "pin", lambda *_: card["sha"])
    fake.refs["v0.1.12"] = first
    assert client.post(path, params=params).status_code == 200
    assert "0.1.13" in pressed_end(client)["error"] and not rp.ledger(card["remote"])["attempts"]
    received = {}

    def prepare(*args, **kwargs):
        received.update(kwargs)
        return {"state": "prepared"}

    monkeypatch.setattr(release_api.release_package, "prepare", prepare)
    notes = "## Features\n" + "edited\n" * 2000
    assert client.post(path, params={**params, "version": "0.1.13"}, json={"notes": notes}).status_code == 200
    assert pressed_end(client)["outcome"] == "prepared"
    assert received["notes"] == notes and received["bump"] == "patch"


def ended(client):
    for _ in range(200):
        run = client.get("/api/release/app/rehearsal").json()["rehearsal"]   # the state alone, no GitHub read
        if run["state"] != "running":
            return run
        threading.Event().wait(0.05)
    raise AssertionError("the test build never ended")


def stop(client):
    """A stop of the build the card shows, as the card sends it: by that build's ID."""

    run = client.get("/api/release/app/rehearsal").json()["rehearsal"]
    return client.post("/api/release/app/stop", params={"run_id": run.get("id", "")})


def test_the_button_runs_one_unpublished_rehearsal_of_the_cards_commit_that_a_stop_ends(project, monkeypatch):
    client, fake, _ = project
    entered, asked = threading.Event(), []

    def rehearse(repo, ref, halt, repair=None, expect=None):
        asked.append(ref)
        entered.set()
        halt.wait(10)
        return {"ok": False, "rounds": [{"version": "0.1.0", "failed": "cannot find symbol", "facts": {"x": 1}}],
                "refusals": {}, "repair": {"needed": "cannot find symbol", "error": "멈춤"}}

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    assert client.post("/api/release/app/rehearse").json()["rehearsal"]["state"] == "running"
    assert entered.wait(5)
    assert client.post("/api/release/app/rehearse").status_code == 409   # one at a time
    assert stop(client).status_code == 200
    run = ended(client)

    assert run["state"] == "done" and run["stopped"] and "halt" not in run and "thread" not in run
    assert run["rounds"] == [{"version": "0.1.0", "failed": "cannot find symbol", "refused": []}]   # no facts
    assert asked == ["origin/main"]   # the commit the card pinned, never a stale local `main`
    assert not fake.rels and not [c for c in fake.calls if c[0] != "GET"]   # nothing written to GitHub
    assert stop(client).status_code == 409


@pytest.mark.parametrize("first", ["stop", "repair"])
def test_a_stop_and_the_start_of_a_repair_never_both_happen(project, monkeypatch, first):
    client, *_ = project
    building, go, starting, release_it, started = (threading.Event() for _ in range(5))

    def rehearse(repo, ref, halt, repair=None, expect=None):
        building.set()
        assert go.wait(5)
        try:   # past `release.handed`'s own check: the decision under the run's lock is what remains
            task = repair(repo, {"repair": {"needed": "boom"}})
        except RuntimeError as exc:
            return {"ok": False, "rounds": [], "refusals": {}, "repair": {"needed": "boom", "error": str(exc)}}
        return {"ok": False, "rounds": [], "refusals": {}, "repair": {"needed": "boom", "task": task}}

    def start(repo, record):
        starting.set()
        assert release_it.wait(5)
        return started.set() or "release-fix-0-1-0"

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    monkeypatch.setattr(release_api.release_repair, "start", start)
    client.post("/api/release/app/rehearse")
    assert building.wait(5)
    if first == "stop":
        assert stop(client).status_code == 200
        go.set()
        run = ended(client)
        assert not started.is_set() and "멈춤" in run["repair"]["error"] and run["stopped"]
    else:
        go.set()
        assert starting.wait(5)
        assert client.get("/api/release/app/rehearsal").json()["rehearsal"]["repairing"]
        assert stop(client).status_code == 409   # too late to stop
        release_it.set()
        run = ended(client)
        assert run["repair"]["task"] == "release-fix-0-1-0" and not run["stopped"] and "repairing" not in run


def test_a_rehearsal_that_raises_is_shown_and_the_next_press_runs_again(project, monkeypatch):
    client, *_ = project

    def broken(repo, ref, halt, repair=None, expect=None):
        raise ValueError("`main` 는 origin 의 브랜치가 아니다")

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", broken)
    client.post("/api/release/app/rehearse")
    run = ended(client)
    assert run["state"] == "failed" and "origin" in run["error"]
    assert client.post("/api/release/app/rehearse").status_code == 200
    # The retry still writes to the fixture's run table after the request returns.
    retry = ended(client)
    assert retry["state"] == "failed"
    assert retry["id"] != run["id"]


def test_server_shutdown_stops_a_running_test_build_and_waits_for_its_cleanup(project, monkeypatch):
    client, *_ = project
    building, cleaned = threading.Event(), threading.Event()

    def rehearse(repo, ref, halt, repair=None, expect=None):
        building.set()
        halt.wait(10)
        threading.Event().wait(0.2)   # removing the checkout and the keys takes a moment
        cleaned.set()
        raise ValueError("빌드 실패 — 사람이 멈춤")

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    client.post("/api/release/app/rehearse")
    assert building.wait(5)
    release_api.close_all()
    assert cleaned.is_set() and release_api.shown("app")["stopped"]


def test_once_shutdown_begins_no_test_build_starts(project, monkeypatch):
    client, *_ = project
    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", lambda *a, **k: pytest.fail("started"))
    release_api.runtime.stopping.set()   # `app.close_turns` sets it before `close_all` takes its snapshot
    release_api.close_all()
    assert client.post("/api/release/app/rehearse").status_code == 503 and release_api.shown("app")["state"] == "idle"


def test_a_thread_the_os_refuses_leaves_the_project_free_and_shutdown_whole(project, monkeypatch):
    def refused(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:   # the route alone: a test client starts threads of its own
        m.setattr(threading.Thread, "start", refused)
        with pytest.raises(release_api.HTTPException) as answer:
            release_api.rehearse("app")
    assert answer.value.status_code == 503 and release_api.shown("app")["state"] == "idle"
    release_api.close_all()   # no unstarted thread to join


def test_shutdown_lets_a_started_repair_finish_and_records_a_build_it_could_not_wait_for(project, monkeypatch):
    client, *_ = project
    starting, release_it, recorded = threading.Event(), threading.Event(), []

    def rehearse(repo, ref, halt, repair=None, expect=None):
        task = repair(repo, {"repair": {"needed": "boom"}})
        return {"ok": False, "rounds": [], "refusals": {}, "repair": {"needed": "boom", "task": task}}

    def start(repo, record):
        starting.set()
        assert release_it.wait(5)
        return "release-fix-0-1-0"

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    monkeypatch.setattr(release_api.release_repair, "start", start)
    monkeypatch.setattr(release_api, "SHUTDOWN_WAIT", 0.2)
    monkeypatch.setattr(release_api.errorlog, "record", lambda source, exc, **k: recorded.append(source))
    client.post("/api/release/app/rehearse")
    assert starting.wait(5)
    release_api.close_all()   # the repair is past the point of stopping: it is waited for, never stopped
    assert recorded == ["release-rehearse-shutdown"] and release_api.shown("app")["state"] == "running"
    release_it.set()
    run = ended(client)
    assert run["repair"]["task"] == "release-fix-0-1-0" and not run["stopped"]


def runs_until_stopped(monkeypatch) -> threading.Event:
    """A test build that runs until it is stopped; the event is set once it runs."""

    entered = threading.Event()

    def rehearse(repo, ref, halt, repair=None, expect=None):
        entered.set()
        halt.wait(10)
        raise release.Stopped("멈춤")

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    return entered


def test_every_change_of_a_run_carries_a_later_rev_so_an_older_answer_never_wins(project, monkeypatch):
    client, *_ = project
    entered = runs_until_stopped(monkeypatch)
    idle = client.get("/api/release/app/rehearsal").json()["rehearsal"]
    started = client.post("/api/release/app/rehearse").json()["rehearsal"]
    assert entered.wait(5)
    stopping = stop(client).json()["rehearsal"]
    done = ended(client)
    assert idle["state"] == "idle" and stopping["stopping"] and "stopping" not in done
    assert idle["rev"] < started["rev"] < stopping["rev"] < done["rev"]
    assert {idle["boot"], started["boot"], done["boot"]} == {"one"}   # one lifespan's


def test_every_server_lifespan_has_a_name_of_its_own(project, monkeypatch):
    client, *_ = project
    monkeypatch.setattr(release_api.release_publish, "recover", lambda halt: [])
    seen = set()
    for _ in range(3):
        release_api.recover()   # the next lifespan: its snapshots name another server, so the card starts over
        seen.add(client.get("/api/release/app/rehearsal").json()["rehearsal"]["boot"])
    assert len(seen) == 3 and "one" not in seen


def test_a_stop_meant_for_an_ended_build_never_stops_the_next(project, monkeypatch):
    client, *_ = project
    entered = runs_until_stopped(monkeypatch)
    first = client.post("/api/release/app/rehearse").json()["rehearsal"]
    assert entered.wait(5)
    client.post("/api/release/app/stop", params={"run_id": first["id"]})
    ended(client)
    entered.clear()
    second = client.post("/api/release/app/rehearse").json()["rehearsal"]
    assert entered.wait(5) and second["id"] != first["id"]
    late = client.post("/api/release/app/stop", params={"run_id": first["id"]})   # the first build's, delayed
    assert late.status_code == 409 and not release_api._runs["app"]["halt"].is_set()
    assert late.json()["rehearsal"]["id"] == second["id"]   # the refusal names the build this server has
    unnamed = client.post("/api/release/app/stop")   # an old card's, naming no build
    assert unnamed.status_code == 409 and not release_api._runs["app"]["halt"].is_set()
    client.post("/api/release/app/stop", params={"run_id": second["id"]})
    ended(client)


def test_the_card_says_when_its_reading_began_apart_from_the_run_it_carries(project, monkeypatch):
    client, *_ = project
    began = []

    def card(repo):   # a build ends while the card is still reading GitHub
        with release_api._lock:
            began.append(release_api._revs.get("app", 0))
            release_api._rev("app")
        return {"sha": "b" * 40}

    monkeypatch.setattr(release_api, "card", card)
    got = client.get("/api/release/app").json()
    assert got["read"] == began[0] < got["rehearsal"]["rev"]   # so the card knows to read itself again


def test_a_new_server_lifespan_gets_its_own_whole_shutdown_wait(project, monkeypatch):
    client, *_ = project
    monkeypatch.setattr(rp, "recover", lambda halt: [])
    release_api._deadline.append(0.0)   # an earlier lifespan in this process spent its wait long ago
    release_api.recover()   # the lifespan's start, once it owns the server
    release_api._sweep[0]["thread"].join(5)
    building, cleaned = threading.Event(), threading.Event()

    def rehearse(repo, ref, halt, repair=None, expect=None):
        building.set()
        halt.wait(10)
        threading.Event().wait(0.2)
        cleaned.set()
        raise release.Stopped("멈춤")

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    assert client.post("/api/release/app/rehearse").status_code == 200
    assert building.wait(5)
    release_api.close_all()
    assert cleaned.is_set()   # waited for, not cut off by the old deadline


def test_the_start_carries_the_cards_commit_and_a_failure_carries_what_it_left(project, monkeypatch):
    client, *_ = project
    got = []

    def rehearse(repo, ref, halt, repair=None, expect=None):
        got.append(expect)
        exc = ValueError("`origin/main` 가 카드를 읽은 뒤 움직였다")
        exc.left = ["C:/work/x/rehearsal.jks: locked"]
        raise exc

    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    client.post("/api/release/app/rehearse", params={"sha": "a" * 40})
    run = ended(client)
    assert got == ["a" * 40] and run["state"] == "failed" and run["left"] == ["C:/work/x/rehearsal.jks: locked"]


def test_server_start_carries_pending_attempts_on_without_waiting_for_them(monkeypatch):
    swept, recorded = threading.Event(), []

    def recover(halt=None):
        swept.set()
        return [{"remote": "github.com/o/r", "state": "pending", "last_error": "Failed: HTTP 502"}]

    monkeypatch.setattr(rp, "recover", recover)
    monkeypatch.setattr(release_api.errorlog, "record", lambda source, exc, **k: recorded.append((source, str(exc), k)))
    release_api.recover()
    assert swept.wait(5)
    for _ in range(100):
        if recorded:
            break
        threading.Event().wait(0.02)
    assert recorded == [("release-recover", "Failed: HTTP 502", {"remote": "github.com/o/r"})]


SEEN = {"remote": "github.com/o/r", "sha": "a" * 40}   # what the card read


def pressed_end(client):
    for _ in range(200):
        press = client.get("/api/release/app").json()["press"]
        if press["state"] == "ended":
            return press
        threading.Event().wait(0.05)
    raise AssertionError("the press never ended")


def test_the_publish_button_publishes_the_shown_version_and_holds_the_test_build_off_meanwhile(project, monkeypatch):
    client, *_ = project
    inside, go, asked = threading.Event(), threading.Event(), []

    def publish(repo, shown, bump, halt=None, repair=None, **seen):
        asked.append((shown, bump, repair is release_api.release_repair.start, seen))
        inside.set()
        assert go.wait(5)
        return {"tag": f"v{shown}", "state": "published"}

    monkeypatch.setattr(release_api.release_publish, "publish", publish)
    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", lambda *a, **k: pytest.fail("rehearsed"))
    answer = client.post("/api/release/app/publish", params={"version": "0.1.1", "bump": "patch", **SEEN})
    assert answer.status_code == 200 and answer.json()["press"]["state"] == "running"
    assert "halt" not in answer.json()["press"]
    assert inside.wait(5)
    assert client.post("/api/release/app/publish", params={"version": "0.1.1", "bump": "patch", **SEEN}).status_code == 409
    assert client.post("/api/release/app/rehearse").status_code == 409   # one of the two at a time
    go.set()
    press = pressed_end(client)
    assert press["tag"] == "v0.1.1" and press["outcome"] == "published" and "error" not in press
    assert asked == [("0.1.1", "patch", True, {"remote": "github.com/o/r", "expect": "a" * 40})]


def test_a_first_release_press_names_no_bump_and_a_bad_bump_or_a_closing_server_starts_none(project, monkeypatch):
    client, *_ = project
    asked = []
    monkeypatch.setattr(release_api.release_publish, "publish",
                        lambda repo, shown, bump, halt=None, repair=None, **seen: asked.append((shown, bump)) or {"state": "published"})
    assert client.post("/api/release/app/publish", params={"version": "0.1.0", "bump": "huge", **SEEN}).status_code == 400
    release_api.runtime.stopping.set()
    assert client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN}).status_code == 503
    release_api.runtime.stopping.clear()
    client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN})
    pressed_end(client)
    assert asked == [("0.1.0", None)]


def test_a_press_refused_before_its_reservation_shows_why_and_a_rehearsal_blocks_a_press(project, monkeypatch):
    client, *_ = project
    building, go = threading.Event(), threading.Event()

    def refused(repo, shown, bump, halt=None, repair=None, **seen):
        raise ValueError("카드가 보여 준 0.1.1 이 지금은 0.1.2 다 — 카드를 다시 읽는다")

    def rehearse(repo, ref, halt, repair=None, expect=None):
        building.set()
        go.wait(5)
        return {"ok": True, "rounds": [], "refusals": {}}

    monkeypatch.setattr(release_api.release_publish, "publish", refused)
    monkeypatch.setattr(release_api.release_rehearsal, "rehearse", rehearse)
    client.post("/api/release/app/publish", params={"version": "0.1.1", "bump": "patch", **SEEN})
    assert "0.1.2" in pressed_end(client)["error"]
    client.post("/api/release/app/rehearse")
    assert building.wait(5)
    assert client.post("/api/release/app/publish", params={"version": "0.1.1", "bump": "patch", **SEEN}).status_code == 409
    go.set()
    ended(client)


def test_server_shutdown_stops_a_running_press_and_waits_for_it(project, monkeypatch):
    client, *_ = project
    inside, stopped = threading.Event(), threading.Event()

    def publish(repo, shown, bump, halt=None, repair=None, **seen):
        inside.set()
        halt.wait(10)
        stopped.set()
        return {"tag": "v0.1.0", "state": "failed"}

    monkeypatch.setattr(release_api.release_publish, "publish", publish)
    client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN})
    assert inside.wait(5)
    release_api.close_all()
    assert stopped.is_set() and release_api.pressed("app")["outcome"] == "failed"


def test_the_card_names_where_an_established_key_is_and_never_its_password(project, monkeypatch, tmp_path):
    client, *_ = project
    folder = tmp_path / "keys" / "github.com/o/r"
    folder.mkdir(parents=True)
    assert client.get("/api/release/app").json()["key"] is None   # a creation that never finished is not a key
    (folder / "certificate.sha256").write_text("a" * 64, encoding="utf-8")
    key = client.get("/api/release/app").json()["key"]
    assert key == {"keystore": str(folder / "release.jks"), "credential": "wiki-agent release key github.com/o/r"}


def test_a_press_left_pending_is_carried_on_from_the_card_and_never_builds_again(project, monkeypatch):
    client, *_ = project
    shown = {"remote": "github.com/o/r", "attempt": "a1"}
    assert client.post("/api/release/app/resume", params=shown).status_code == 409   # nothing to carry on
    record = rp.reserve("github.com/o/r", {"id": "a1", "remote": "github.com/o/r", "sha": "a" * 40,
                                           "repo": str(release_api.channels.repo_for("app")),
                                           "version": "0.1.0", "tag": "v0.1.0", "state": "pending"})
    asked = []

    def finish(name, attempt, halt=None):
        asked.append((name, attempt, halt is not None))
        return {"tag": "v0.1.0", "state": "published"}

    monkeypatch.setattr(release_api.release_publish, "finish", finish)
    monkeypatch.setattr(release_api.release_publish, "publish", lambda *a, **k: pytest.fail("built again"))
    rp.reserve("github.com/o/other", {"id": "b1", "remote": "github.com/o/other", "repo": "x", "sha": "a" * 40,
                                      "version": "0.2.0", "tag": "v0.2.0", "state": "pending"})
    assert client.post("/api/release/app/resume", params={**shown, "attempt": "zz"}).status_code == 409
    assert client.post("/api/release/app/resume", params={**shown, "remote": "github.com/o/other"}).status_code == 409
    assert client.post("/api/release/app/resume", params={**shown, "attempt": ""}).status_code == 400
    assert client.post("/api/release/app/resume", params=shown).json()["press"]["version"] == record["version"]
    press = pressed_end(client)
    assert press["outcome"] == "published" and asked == [("github.com/o/r", "a1", True)]


def test_the_card_shows_diagnostics_without_tokens_or_credentials(project, monkeypatch):
    client, *_ = project

    def leaky(repo, shown, bump, halt=None, repair=None, **seen):
        raise release_api.gh.Failed("upload: fatal: https://u:hunter2secret@github.com/o/r "
                                    "https://h/x?X-Amz-Signature=abc123&a=1 ghp_" + "a" * 36, 502)

    monkeypatch.setattr(release_api.release_publish, "publish", leaky)
    client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN})
    error = pressed_end(client)["error"]
    assert "hunter2secret" not in error and "abc123" not in error and "ghp_" not in error and "a=1" in error
    rp.reserve("github.com/o/r", {"id": "a2", "remote": "github.com/o/r", "repo": "C:/secret/path", "sha": "a" * 40,
                                  "version": "0.1.0", "tag": "v0.1.0", "state": "pending",
                                  "release_url": "https://u:tok@github.com/x", "manifest": [{"path": "C:/k"}],
                                  "last_error": "token=abcdef123456 502"})
    attempt = client.get("/api/release/app").json()["attempt"]
    assert set(attempt) == {"id", "tag", "state", "reason", "last_error", "repair"} and "abcdef123456" not in attempt["last_error"]


def test_the_state_read_carries_the_press_so_an_open_card_sees_one_started_elsewhere(project, monkeypatch):
    client, *_ = project
    go = threading.Event()
    monkeypatch.setattr(release_api.release_publish, "publish", lambda *a, **k: go.wait(5) and {"state": "published"})
    client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN})
    state = client.get("/api/release/app/rehearsal").json()
    assert state["press"]["state"] == "running" and state["press"]["boot"] == "one" and state["press"]["rev"] > 0
    go.set()
    assert pressed_end(client)["rev"] > state["press"]["rev"]


def test_a_press_without_what_the_card_showed_is_refused(project, monkeypatch):
    client, *_ = project
    monkeypatch.setattr(release_api.release_publish, "publish", lambda *a, **k: pytest.fail("published"))
    for blank in ({"remote": ""}, {"sha": " "}, {"version": ""}):
        assert client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN, **blank}).status_code == 400


def test_the_startup_sweep_holds_presses_off_and_shutdown_halts_it(project, monkeypatch):
    client, *_ = project
    inside, halted = threading.Event(), []

    def recover(halt=None):
        inside.set()
        halt.wait(10)
        halted.append(halt.is_set())
        return []

    monkeypatch.setattr(rp, "recover", recover)
    monkeypatch.setattr(release_api.release_publish, "publish", lambda *a, **k: pytest.fail("published"))
    release_api.recover()
    assert inside.wait(5)
    assert client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN}).status_code == 409
    assert client.post("/api/release/app/rehearse").status_code == 409
    release_api.close_all()
    assert halted == [True]


def test_a_preview_that_fails_keeps_the_pending_attempt_and_shows_no_secret(project, monkeypatch):
    client, *_ = project
    rp.reserve("github.com/o/r", {"id": "a1", "remote": "github.com/o/r", "repo": "x", "sha": "a" * 40,
                                  "version": "0.1.0", "tag": "v0.1.0", "state": "pending"})

    def broken(repo, sha):
        raise ValueError("fatal: https://u:hunter2secret@github.com/o/r Authorization: Basic dXNlcjpwYXNz")

    monkeypatch.setattr(release, "settings", broken)
    card = client.get("/api/release/app").json()
    assert "hunter2secret" not in card["error"] and "dXNlcjpwYXNz" not in card["error"]
    assert card["remote"] == "github.com/o/r" and card["attempt"]["state"] == "pending"


def test_no_github_write_launches_once_a_stop_is_signalled(monkeypatch):
    ran = []
    real = subprocess.Popen

    def popen(args, **k):
        ran.append(args[5])
        return real(["cmd", "/c", "exit 0"] if release_api.os.name == "nt" else ["true"], **k)

    monkeypatch.setattr(release_api.gh.specs, "sh", lambda args, cwd, timeout, run=None: run(args, timeout=timeout)
                        if run else ran.append(args[5]) or subprocess.CompletedProcess(args, 0, "{}", ""))
    monkeypatch.setattr(release_api.gh.subprocess, "Popen", popen)
    halt = threading.Event()
    with release_api.gh.stopping(halt):
        release_api.gh.api("GET", "repos/o/r/releases/1")
        release_api.gh.stop(halt)
        with pytest.raises(release_api.gh.Halted):
            release_api.gh.api("PATCH", "repos/o/r/releases/1", {"draft": False})
        release_api.gh.api("GET", "repos/o/r/releases/1")   # reading back is still allowed
    release_api.gh.api("PATCH", "repos/o/r/releases/1", {"draft": False})   # outside the block, no stop applies
    assert ran == ["GET", "GET", "PATCH"]


def test_a_stop_waits_for_a_write_being_launched_by_the_real_runner(monkeypatch):
    creating, go, order = threading.Event(), threading.Event(), []
    real = subprocess.Popen

    def popen(args, **k):   # the runner's own process creation, held open until the stop has tried
        creating.set()
        go.wait(5)
        order.append("created")
        return real(["cmd", "/c", "exit 0"] if release_api.os.name == "nt" else ["true"], **k)

    monkeypatch.setattr(release_api.gh.subprocess, "Popen", popen)
    halt = threading.Event()

    def write():
        with release_api.gh.stopping(halt):
            release_api.gh.api("PATCH", "repos/o/r/releases/1", {"draft": False})

    writer = threading.Thread(target=write)
    writer.start()
    assert creating.wait(5)
    stopper = threading.Thread(target=lambda: (release_api.gh.stop(halt), order.append("stopped")))
    stopper.start()
    stopper.join(0.3)
    assert stopper.is_alive()   # the stop waits for the creation under way
    go.set()
    writer.join(5)
    stopper.join(5)
    assert order == ["created", "stopped"]
    with release_api.gh.stopping(halt), pytest.raises(release_api.gh.Halted):
        release_api.gh.api("PATCH", "repos/o/r/releases/1", {"draft": False})


def test_resume_refuses_an_attempt_of_another_project(project, monkeypatch):
    client, *_ = project
    rp.reserve("github.com/o/r", {"id": "a9", "remote": "github.com/o/r", "repo": "C:/elsewhere", "sha": "a" * 40,
                                  "version": "0.1.0", "tag": "v0.1.0", "state": "pending"})
    monkeypatch.setattr(release_api.release_publish, "finish", lambda *a, **k: pytest.fail("carried on"))
    answer = client.post("/api/release/app/resume", params={"remote": "github.com/o/r", "attempt": "a9"})
    assert answer.status_code == 409 and "것이 아니다" in answer.json()["detail"]


def test_a_test_builds_result_reaches_the_card_redacted():
    out = release_api.summary({"ok": False, "refusals": {}, "repair": {"needed": "clone https://u:pw12345678@h/r"},
                               "left": ["C:/w/token=abcdef123456: in use"],
                               "rounds": [{"version": "0.1.0", "failed": "fetch https://u:pw12345678@h/r failed",
                                           "refused": ["token=abcdef123456"]}]})
    assert "pw12345678" not in str(out) and "abcdef123456" not in str(out) and "h/r failed" in str(out)


def test_every_ended_press_or_sweep_is_counted_for_the_card_to_read_again(project, monkeypatch):
    client, *_ = project
    before = client.get("/api/release/app/rehearsal").json()["settled"]
    monkeypatch.setattr(release_api.release_publish, "publish", lambda *a, **k: {"state": "published"})
    client.post("/api/release/app/publish", params={"version": "0.1.0", **SEEN})
    pressed_end(client)
    monkeypatch.setattr(rp, "recover", lambda halt=None: [])
    release_api.recover()
    release_api._sweep[0]["thread"].join(5)
    assert client.get("/api/release/app/rehearsal").json()["settled"] == before + 2


def test_configure_pins_the_card_and_reuses_the_active_task(project, monkeypatch, tmp_path):
    client, *_ = project
    repo = tmp_path / "app"
    setup = release_api.release_setup
    monkeypatch.setattr(setup.specs, "SPECS", tmp_path / "specs")
    (repo / "src-tauri").mkdir()
    for name in ("tauri.conf.json", "Cargo.toml"):
        (repo / "src-tauri" / name).write_text("{}", encoding="utf-8")
    git(repo, "add", ".")
    head = commit(repo, 1)
    monkeypatch.setattr(release, "pin", lambda repo, ref: head)

    def missing(*args):
        raise release.NoReleaseSettings()

    monkeypatch.setattr(release, "settings", missing)
    saved = []
    (setup.specs.SPECS / repo.name).mkdir(parents=True)
    monkeypatch.setattr(setup.specs, "load", lambda name, sid: saved[0])

    def pinned(path, sid, at, fields, source, base, *, cell):
        assert (path, at, base) == (repo, head, "main")
        assert cell == worker
        (setup.specs.SPECS / repo.name / (sid + ".json")).touch()
        saved.append({**fields("check"), "source": source, "id": sid, "state": "작업 중"})
        return sid

    monkeypatch.setattr(setup.release_repair, "pinned", pinned)
    url = "/api/release/app"
    card = client.get(url).json()
    assert card["detection"]["status"] == "unconfigured_detectable" and not card["setup_task"]
    assert client.post(url + "/configure?sha=old").status_code == 409
    worker = {"model": "opus", "effort": "high", "fast": True}
    task = client.post(url + "/configure?sha=" + head, json={"worker": worker}).json()["setup_task"]
    assert task["id"] == "release-setup" and saved[0]["adapter"] == "release"
    assert client.post(url + "/configure").json()["setup_task"] == task and len(saved) == 1
    saved[0]["pr"] = {"number": 7}
    assert client.get(url).json()["setup_task"]["pr"] == 7
    assert client.get(url + "/rehearsal").json()["setup_task"]["pr"] == 7
    saved[0]["state"] = "머지됨"
    assert client.get(url + "/rehearsal").json()["setup_task"] is None


def test_prepare_hands_drift_to_setup_once_and_preview_is_read_only(project, monkeypatch):
    client, *_ = project
    setup = release_api.release_setup
    tasks = []

    def start(repo, sha, halt, worker):
        assert worker == {"model": "sonnet"}
        assert sha == card["sha"] and repo == release_api.channels.repo_for("app")
        tasks.append({"id": "release-setup", "state": "작업 중", "fault": None})
        return tasks[-1]

    monkeypatch.setattr(setup, "start", start)
    monkeypatch.setattr(setup, "active", lambda name: tasks[-1] if tasks else None)
    repo = release_api.channels.repo_for("app")
    (repo / "scripts").mkdir()
    (repo / "scripts/package-release.ps1").write_text("node scripts/release.mjs", encoding="utf-8")
    (repo / ".wiki").mkdir()
    (repo / ".wiki/adapter.toml").write_text('[release]\nversion_source = "package.json"\n[release.package]', encoding="utf-8")
    (repo / "package.json").write_text('{"version":"0.1.0"}', encoding="utf-8")
    git(repo, "add", ".")
    head = commit(repo, 1)
    monkeypatch.setattr(release, "pin", lambda *_: head)
    monkeypatch.setattr(release, "settings", lambda *_: {"version_source": "package.json", "package": {}})
    monkeypatch.setattr(release_api.release_package, "prepare", lambda *a, **kw: pytest.fail("ran legacy packager"))
    url = "/api/release/app"
    card = client.get(url).json()
    assert not tasks and not card["setup_task"] and card["package"]
    assert "package.contract" in card["detection"]["mismatches"]
    params = dict(sha=card["sha"], remote=card["remote"], platform="both", version="0.1.0")
    for _ in range(2):
        result = client.post(url + "/prepare", params=params, json={"worker": {"model": "sonnet"}}).json()
        assert result["handoff"] == "release-setup" and result["setup_task"] == tasks[0]
        assert result["press"]["state"] == "none" and len(tasks) == 1


def test_missing_notes_template_keeps_sync_and_active_task(project, monkeypatch):
    client, *_ = project
    task = {"id": "release-setup", "state": "작업 중"}
    monkeypatch.setattr(release_api.release_setup, "active", lambda name: task)
    monkeypatch.setattr(release_api.release_detect, "detect", lambda *_: {"status": "partial_drift"})
    monkeypatch.setattr(release, "settings", lambda *_: {"version_source": "package.json",
                                                        "package": {"notes_template": "missing.md"}})
    card = client.get("/api/release/app").json()
    assert card["unconfigured"] and card["detection"]["status"] == "partial_drift"
    assert card["sha"] and card["setup_task"]["id"] == task["id"] and "error" not in card


@pytest.mark.parametrize("error", [ValueError, OSError, subprocess.SubprocessError])
@pytest.mark.parametrize("target", ["remote", "detect"])
def test_prepare_setup_errors_are_conflicts(project, monkeypatch, target, error):
    client, *_ = project

    def fail(*args):
        raise error("unavailable")

    monkeypatch.setattr(release if target == "remote" else release_api.release_detect, target, fail)
    result = client.post("/api/release/app/prepare", params={**SEEN, "version": "0.1.0", "platform": "both"})
    assert result.status_code == 409 and result.json()["detail"] == "unavailable"


def test_missing_local_tree_rechecks_drift_after_pin(project, monkeypatch):
    client, *_ = project
    detect = release_api.release_detect
    original = detect.detect
    pinned = []

    def inspect(repo, sha):
        if not pinned:
            return original(repo, sha)
        assert sha == SEEN["sha"]
        return {"status": "partial_drift"}

    monkeypatch.setattr(detect, "detect", inspect)
    monkeypatch.setattr(release, "pin", lambda *_: pinned.append(True) or SEEN["sha"])
    monkeypatch.setattr(release_api.release_package, "_build", lambda *_: pytest.fail("ran legacy packager"))
    result = client.post("/api/release/app/prepare", params={**SEEN, "version": "0.1.0", "platform": "both"})
    assert result.status_code == 200
    worker = release_api._presses["app"].get("thread")
    if worker:
        worker.join(10)
    assert pinned and "정비 PR" in release_api.pressed("app")["error"]
    assert not rp.ledger(SEEN["remote"])["attempts"]


def test_partial_drift_keeps_setup_available_when_settings_fail(project, monkeypatch):
    client, *_ = project
    info = {"status": "partial_drift", "missing_kinds": ["desktop"]}
    monkeypatch.setattr(release_api.release_detect, "detect", lambda *args: info)

    def broken(*args):
        raise ValueError("invalid settings")

    monkeypatch.setattr(release, "settings", broken)
    card = client.get("/api/release/app").json()
    assert card["unconfigured"] and card["detection"] == info and card["sha"] and "error" not in card


def test_shutdown_stops_configure_during_pin(project, monkeypatch, tmp_path):
    client, *_ = project
    monkeypatch.setattr(release_api.release_setup.specs, "SPECS", tmp_path / "specs")

    def pin(repo, ref):
        release_api.runtime.stopping.set()
        release_api.close_all()
        return release.git(repo, "rev-parse", "HEAD")

    monkeypatch.setattr(release, "pin", pin)
    response = client.post("/api/release/app/configure")
    assert response.status_code == 503
    assert response.json()["detail"] == "서버가 종료 중입니다."
    assert not release_api._configures


def test_shutdown_refuses_setup_before_start(project, monkeypatch):
    client, *_ = project
    monkeypatch.setattr(release_api.release_setup, "start", lambda *args: pytest.fail("started"))
    release_api.runtime.stopping.set()
    assert client.post("/api/release/app/configure").status_code == 503
