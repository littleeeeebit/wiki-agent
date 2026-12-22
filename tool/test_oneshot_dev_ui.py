"""Step 28. Product sessions, retained evidence and one-click defect routing."""

import asyncio
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from common import masked
from fastapi import FastAPI
from fastapi.testclient import TestClient

import lint
import setup_agents
from main import oneshot_dev_ui as ui, oneshot_measure as measure, oneshot_tell as tell, oneshot_spec
from main import oneshot_dev_session as sessions, oneshot_chapters as chapters, oneshot_stage_cache as cache
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import SERVE, free_port, measure_plan
from test_oneshot_chapters import api  # noqa: F401
from test_oneshot_fix_rescue import (REPO, active, dependent, oneshot_slice, project, save_slice,  # noqa: F401
                                     slice_checkout, sliced)
from test_oneshot_measure import at_measure, built_world, world  # noqa: F401

BASE = "/api/oneshot/spec/demo"


def test_originals_and_install_targets(tmp_path, monkeypatch):
    root = Path(__file__).parents[1]
    old = tmp_path / "old"
    (old / "tool").mkdir(parents=True)
    (old / "tool/hook.py").touch()
    folder = tmp_path / "links"
    folder.mkdir()
    names = "interface-design dashboard-design web-design-guidelines shadcn happy-path-audit unhappy-paths".split()
    for name in names:
        skill = root / "skills" / name
        assert (skill / "SKILL.md").is_file() and (skill / "LICENSE").is_file()
        data = json.loads((skill / "UPSTREAM.json").read_bytes())
        assert len(data["commit"]) == 40 and data["license"] == "MIT"
        for path, digest in data["sha256"].items():
            assert hashlib.sha256((skill / path).read_bytes()).hexdigest() == digest
        (folder / name).mkdir()
    monkeypatch.setattr(setup_agents, "_is_link", lambda p: True)
    monkeypatch.setattr(setup_agents, "_pointed", lambda p: old / "skills" / p.name)
    assert {t.name for _, _, t in setup_agents._skill_links(folder)} == set(names)
    own, original = "skills/own/SKILL.md", "skills/interface-design/SKILL.md"
    for name in (own, original):
        dest = tmp_path / name
        dest.parent.mkdir(parents=True)
        dest.write_bytes((root / original).read_bytes())
    manifest = Path(original).with_name("UPSTREAM.json")
    (tmp_path / manifest).write_bytes((root / manifest).read_bytes())
    assert lint.pinned_originals(tmp_path, [own, original]) == {original}
    (tmp_path / original).write_text("**edited**", encoding="utf8")
    assert not lint.pinned_originals(tmp_path, [own, original])


@pytest.mark.parametrize("running,cut", [(True, False), (False, False), (False, True)])
def test_feedback_session(api, monkeypatch, running, cut):  # noqa: F811
    _, folder, spec, plan = api
    spec["oneshot"].update(stage="measure", working="measure" if running else None, stopped=None)
    if cut:
        spec["oneshot"]["cut_measures"] = [dict(n=3, head="abc", folder="run", ts=1)]
    plan["dev_ui"] = dict(mode="embedded")
    app = FastAPI()
    app.include_router(ui.router)
    halt = measure.Halted()
    monkeypatch.setitem(measure.HALTS, "demo", halt)
    sent = []
    monkeypatch.setattr(tell.oneshot_build, "unstuck", lambda repo: None)
    monkeypatch.setattr(oneshot_spec, "supported", lambda o: None)
    monkeypatch.setattr(oneshot_spec, "view", lambda s: {})
    monkeypatch.setattr(oneshot_spec, "saved", lambda repo, oneshot: spec["oneshot"].update(oneshot) or spec)
    monkeypatch.setattr(tell, "mend", lambda repo: lambda: sent.append(repo))
    env, hide = {}, {}
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 3210)) as client:
        url = BASE + "/chapters/feedback"
        data = dict(symptom="stem leaks", chapter_id="parse", episode_id="main", slice=dict(start_s=1, end_s=2))
        with sessions.session(spec, plan, env, hide, folder, running, folder.parent.parent):
            token = env[sessions.TOKEN]
            assert client.get(BASE + "/dev-ui").json()["attached_to_measurement"] is False
            assert token not in masked(token, hide) and token not in client.get(BASE + "/dev-ui").text
            assert client.post(url, json=data).status_code == 401
            client.headers["Authorization"] = "Bearer " + token
            invalid = client.post(url, json={"unknown": token})
            assert invalid.status_code == 422 and token not in invalid.text
            assert client.post(url, json=data, headers={"x-forwarded-for": "127.0.0.1"}).status_code == 403
            for bad in (dict(artifact_ref="../escape"), dict(extra=True), dict(slice=dict(start_s=2, end_s=1)),
                        dict(chapter_id="missing"), dict(symptom=token)):
                assert client.post(url, json=data | bad).status_code == 422
            response = client.post(url, json=data)
            assert response.status_code == 200, response.text
            assert response.json()["action"] == ("interrupting_measure" if running else "repair_started")
            board = chapters.load_workbench("demo")
            assert board["focus_cases"][0]["id"] == response.json()["focus_case_id"]
            if running or cut:
                assert not board["pinned_causes"]
            else:
                assert board["pinned_causes"]["2"] == dict(chapter_id="parse", head="abc", note="stem leaks")
            assert spec["oneshot"]["defects_pending"][0]["source"] == "dev_ui"
            assert spec["oneshot"]["dev_ui_repair"] == dict(source="dev_ui", chapter_id="parse")
            assert bool(getattr(halt, "told", False)) == halt.is_set() == running
            assert sent == ([] if running else ["demo"])
        assert client.post(url, json=data).status_code == 401


def test_live_and_cut(api, monkeypatch, tmp_path):  # noqa: F811
    client, _, spec, plan = api
    spec["oneshot"]["working"] = "measure"
    raw, out = tmp_path / "raw", tmp_path / "kept"
    out.mkdir()
    checkpoint = raw / "stages/parse/intermediate/value.txt"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text("private-key first", encoding="utf8")
    plan["chapters"][0]["artifacts"] = [dict(kind="text", path=checkpoint.relative_to(raw).as_posix())]
    (raw / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id="parse", ok=True)])), encoding="utf8")
    capture = chapters.engine.Capture()
    live = dict(n=3, head="abc", raw_dir=raw, capture=capture)
    monkeypatch.setitem(chapters.RUNNING, "demo", live)
    for n in (0, 3):
        assert client.get(BASE + f"/chapters/{n}/parse/artifact/value.txt").text == "[hidden] first"
    assert client.get(BASE + "/chapters").json()["chapters"][0]["artifacts"]
    capture.collect(raw, plan, "main", {"private-key": "[hidden]"})
    assert not capture.finish(out, "")
    entry = chapters.results(out)["parse"]["artifacts"][0]
    assert (out / entry["path"]).read_text(encoding="utf8") == "[hidden] first"
    root = tmp_path / "stage-cache"
    cache.completed(dict(root=root, rows=plan["chapters"], keys={"parse": "abc"}), raw, "main", {})
    assert (root / "checkpoints/abc/intermediate/value.txt").is_file()
    assert not cache.cached(root / "abc", "abc")
    archive = cache.with_checkpoints(None, plan, tmp_path, {})
    cache.completed(archive, raw, "main", {"private-key": "[hidden]"})
    assert any(p.read_text(encoding="utf8") == "[hidden] first"
               for p in (root / "checkpoints").glob("*/intermediate/value.txt"))


def test_standalone_artifacts_follow_the_current_chain(api, tmp_path, monkeypatch):  # noqa: F811
    client, folder, spec, plan = api
    o = spec["oneshot"]
    o["stage_tests"] = []
    for ts, key in enumerate(("parse", "summarize"), 2):
        base = folder.parent / key
        (base / "intermediate").mkdir(parents=True)
        (base / "intermediate/value.txt").write_text("private-key " + key, encoding="utf8")
        item = dict(name="sample", kind="text", path="intermediate/value.txt")
        row = dict(id=key, ok=True, artifacts=[item, dict(item, name="escape", path="../value.txt")])
        (base / "chapters.json").write_text(json.dumps(dict(chapters=[row])), encoding="utf8")
        o["stage_tests"].append(dict(ts=ts, head="abc", manual=True, chapter_id=key, folder=key, n=3,
                                     cached_chapters=["parse"] if ts == 3 else []))
    o["stage_tests"].append(dict(ts=4, head="other", folder="run"))
    board = client.get(BASE + "/chapters").json()
    assert board["run_n"] is None
    assert [r["state"] for r in board["chapters"][:2]] == ["resolved", "resolved"]
    for row in board["chapters"][:2]:
        assert [a["name"] for a in row["artifacts"]] == ["sample"]
        url = BASE + "/chapters/0/" + row["id"] + "/artifact/"
        assert client.get(url + "sample").text == "[hidden] " + row["id"]
        assert client.get(url + "escape").status_code == 404
    assert client.get(BASE + "/chapters/2/parse/artifact/sample").status_code == 404
    assert chapters.validate_target("demo", None, "parse")[2] is None
    o["stage_tests"].append(dict(ts=4, head="abc", chapter_id="parse", manual=True, status="failed"))
    env = {}
    with sessions.session(spec, plan | {"app": {}}, env, {}, folder, False, tmp_path):
        assert env["ONESHOT_LATEST_MEASURE_DIR"] == str(base)
    with monkeypatch.context() as blocked:
        def missing_mask(*args):
            raise ValueError("no secrets")
        blocked.setattr(chapters, "env_of", missing_mask)
        assert client.get(BASE + "/chapters/0/parse/artifact/sample").status_code == 404
    o["cut_measures"] = [dict(head="abc", ts=2.5, folder="run", n=3)]
    assert client.get(BASE + "/chapters/0/parse/artifact/sample").status_code == 404
    o["measures"][-1]["ts"] = 5
    assert client.get(BASE + "/chapters").json()["run_n"] == 2


def test_owned_web_inspection(at_measure):  # noqa: F811
    tree, _ = at_measure
    app = FastAPI()
    app.include_router(ui.router)
    url = "/api/oneshot/spec/budget/dev-ui"
    with TestClient(app) as client:
        try:
            opened = client.post(url + "/open")
            assert opened.status_code == 200, opened.text
            address = opened.json()["url"]
            assert address.endswith("/dev") and measure.product.answers(address) == 200
            assert client.post(url + "/open").json()["already_running"]
        finally:
            assert not client.post(url + "/close").json()["open"]
        assert not measure.product.answers(address) and "budget" not in sessions.sessions


def test_backend_log_never_contains_a_session_token(tmp_path):
    token = "unique-test-session-token"
    path = tmp_path / "serve.log"
    with measure.product.backend_log(path, {token: "[hidden]"}, {sessions.TOKEN: token}) as (output, _):
        output.write(("before " + token[:4]).encode())
        output.write((token[4:] + " after").encode())
        assert not path.exists()
    assert path.read_text(encoding="utf8") == "before [hidden] after"


def test_crashing_backend_reports_masked_output_before_teardown(tmp_path):
    token = "unique-test-session-token"
    path = tmp_path / "serve.log"
    (tmp_path / "crash.py").write_text(
        'import os, sys\nprint("startup failed")\nprint(os.environ["ONESHOT_FEEDBACK_TOKEN"], file=sys.stderr)\n'
        'raise SystemExit(9)\n', encoding="utf8")
    with pytest.raises(ValueError) as error, measure.product.served(
            "python crash.py", tmp_path, {**os.environ, sessions.TOKEN: token},
            f"http://127.0.0.1:{free_port()}/health", 15, measure.Halted(), path, {token: "[hidden]"}):
        pytest.fail("the backend never starts")
    for text in (str(error.value), path.read_text(encoding="utf8")):
        assert "startup failed" in text and "[hidden]" in text and token not in text


def test_desktop_inspection_reuses_only_data_and_survives_session_removal(api, monkeypatch):  # noqa: F811
    _, folder, spec, _ = api
    persistent = measure.product.folder(spec)
    original = persistent / "app" / "passed"
    original.parent.mkdir(parents=True)
    original.touch()
    roots = []

    @contextmanager
    def running(*args, data_dir):
        root = args[-1]
        assert root != persistent and data_dir == persistent / "data"
        launch = dict(program="app.exe", args=["{data}"], env={"MODEL_HOME": "{data}"}, cwd=".")
        build = dict(folder=str(root / "app"), launch=launch)
        data, argv, cwd, env = measure.product.desktop_command(spec, {"inputs": []}, build, root, data_dir, {}, "dev")
        assert data.is_dir() and data == data_dir and cwd == root / "app"
        assert argv[1] == env["MODEL_HOME"] == str(data_dir)
        roots.append(root)
        sessions.sessions.pop("demo")
        yield

    monkeypatch.setattr(measure.product, "running", running)
    window = dict(ready=threading.Event(), halt=measure.Halted(), base=folder.parent.parent)
    monkeypatch.setitem(ui.windows, "demo", window)
    ui.inspect_product(spec, {"app": {}}, {}, {}, window)
    assert "error" not in window and "demo" not in ui.windows
    assert original.exists() and len(roots) == 1 and not roots[0].exists()


def test_close_releases_the_registry_lock_before_join(monkeypatch):
    halt, acquired = measure.Halted(), threading.Event()

    def finish():
        if halt.wait(5):
            with ui.oneshot._lock, sessions.registry:
                acquired.set()

    thread = threading.Thread(target=finish)
    thread.start()
    monkeypatch.setitem(ui.windows, "demo", dict(thread=thread, halt=halt))
    closer = threading.Thread(target=ui.dismiss, args=("demo",), daemon=True)
    closer.start()
    closer.join(10)
    assert acquired.is_set() and not closer.is_alive() and "demo" not in ui.windows


def test_failed_live_artifacts_are_unique_and_disappearing_files_return_404(api, monkeypatch, tmp_path):  # noqa: F811
    client, _, spec, plan = api
    spec["oneshot"]["working"] = "measure"
    raw = tmp_path / "raw"
    checkpoint = raw / "stages/parse/intermediate/value.txt"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text("private-key result", encoding="utf8")
    plan["chapters"][0]["artifacts"] = [dict(kind="text", path=checkpoint.relative_to(raw).as_posix())]
    (raw / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id="parse", ok=False)])), encoding="utf8")
    capture = chapters.engine.Capture()
    capture.collect(raw, plan, "main", {"private-key": "[hidden]"})
    monkeypatch.setitem(chapters.RUNNING, "demo", dict(n=3, head="abc", raw_dir=raw, capture=capture))
    url = BASE + "/chapters/0/parse/artifact/value.txt"
    for _ in range(2):
        items = client.get(BASE + "/chapters").json()["chapters"][0]["artifacts"]
        assert len(items) == 1 and items[0]["name"] == "value.txt" and "captured" not in items[0]
        assert client.get(url).text == "[hidden] result"
        checkpoint.unlink(missing_ok=True)
    safe = chapters.safe_file

    def finalize(base, path):
        file = safe(base, path)
        capture.temp.cleanup()
        return file

    monkeypatch.setattr(chapters, "safe_file", finalize)
    assert client.get(url).status_code == 404


def test_workbench_redirect_accepts_only_the_same_route():
    from urllib.error import HTTPError
    from unittest.mock import Mock

    from main.oneshot_serve_check import route, static_page

    url = "http://127.0.0.1:8000/dev"
    expected = route(url)
    opener = Mock()
    opener.open.side_effect = HTTPError(url, 307, "", {"Location": "/dev/"}, None)
    assert not static_page(url, {}, opener)
    opener.open.side_effect = HTTPError(url, 307, "", {"Location": "/login"}, None)
    with pytest.raises(ValueError):
        static_page(url, {}, opener)
    assert route("http://127.0.0.1:8000/dev/") == expected
    for url in ("http://127.0.0.1:8000/login", "http://127.0.0.1:8001/dev/", "https://127.0.0.1:8000/dev"):
        assert route(url) != expected


def test_live_media_can_move_between_stat_and_streaming(api, monkeypatch, tmp_path):  # noqa: F811
    client, _, spec, plan = api
    spec["oneshot"]["working"] = "measure"
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.png").write_bytes(b"PNG")
    result = dict(id="parse", ok=False, artifacts=[dict(kind="image", path="a.png")])
    (raw / "chapters.json").write_text(json.dumps(dict(chapters=[result])), encoding="utf8")
    capture = chapters.engine.Capture()
    capture.collect(raw, plan, "main", {})
    monkeypatch.setitem(chapters.RUNNING, "demo", dict(n=3, head="abc", raw_dir=raw, capture=capture))
    url = BASE + "/chapters/0/parse/artifact/a.png"
    response = client.get(url, headers={"Range": "bytes=0-1"})
    assert response.status_code == 206 and response.content == b"PN"
    original = chapters.FileResponse.__call__

    async def finish(response, scope, receive, send):
        capture.temp.cleanup()
        await original(response, scope, receive, send)

    monkeypatch.setattr(chapters.FileResponse, "__call__", finish)
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("phase", ["pending", "wrapped", "message", "unrelated", "streaming"])
def test_live_media_only_replaces_missing_files_before_streaming(monkeypatch, phase):
    messages = []

    async def send(message):
        messages.append(message)

    async def fail(response, scope, receive, forward):
        if phase == "wrapped":
            try:
                raise FileNotFoundError
            except FileNotFoundError:
                raise RuntimeError("Could not open media")
        if phase == "message":
            raise RuntimeError("File at path clip.png does not exist.")
        if phase == "unrelated":
            raise RuntimeError("Invalid response")
        await forward({"type": "http.response.start", "status": 200, "headers": []})
        if phase == "streaming":
            await forward({"type": "http.response.body", "body": b"data", "more_body": True})
        raise FileNotFoundError

    monkeypatch.setattr(chapters.FileResponse, "__call__", fail)
    response = chapters.LiveMedia("clip.png")({"type": "http"}, None, send)
    if phase == "unrelated":
        with pytest.raises(RuntimeError, match="Invalid response"):
            asyncio.run(response)
        assert not messages
    elif phase == "streaming":
        with pytest.raises(FileNotFoundError):
            asyncio.run(response)
        assert len(messages) == 2 and messages[0]["status"] == 200
    else:
        asyncio.run(response)
        assert len(messages) == 2 and messages[0]["status"] == 404


@pytest.mark.parametrize("live", [False, True])
def test_feedback_hands_a_merged_owner_its_case(dependent, monkeypatch, tmp_path, live):  # noqa: F811
    build = tell.oneshot_build
    save_slice(REPO, "S3", stage="measure", built_head=active()["head"], working="measure" if live else None)
    monkeypatch.setattr(build, "unstuck", lambda repo: None)
    monkeypatch.setattr(chapters, "validate_target", lambda *args: (None, None, None))
    halt = measure.Halted()
    monkeypatch.setitem(measure.HALTS, REPO, halt)
    app = FastAPI()
    app.include_router(ui.router)
    env = {}
    with oneshot_slice.at("S3"):
        spec = oneshot_spec.spec_of(REPO)
    data = dict(symptom="R1 is broken in app_s1.py", chapter_id="parse", episode_id="main", artifact_ref="clip.wav")
    with sessions.session(spec, {"dev_ui": {"mode": "embedded"}}, env, {}, tmp_path, live, tmp_path):
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 3210)) as client:
            response = client.post(f"/api/oneshot/spec/{REPO}/chapters/feedback", json=data,
                                   headers={"Authorization": "Bearer " + env[sessions.TOKEN]})
    assert response.status_code == 200, response.text
    case = chapters.load_workbench(REPO)["focus_cases"][0]
    assert response.json()["focus_case_id"] == case["id"]
    assert response.json()["action"] == ("upstream_fix_queued" if live else "upstream_fix_started")
    assert not active().get("dev_ui_repair")
    metadata = dict(source="dev_ui", focus_case_id=case["id"], feedback=case,
                    chapter_id="parse", episode_id="main", artifact_ref="clip.wav")
    if live:
        assert halt.is_set() and not dependent.sent
        assert active()["defects_pending"][-1] | metadata == active()["defects_pending"][-1]
        save_slice(REPO, "S3", working=None)
        with oneshot_slice.at("S3"):
            build.pending_fix(REPO)()
    assert active()["slice"] == "S1" and dependent.sent == [("F1", "build")]
    for word in (active()["implicated_by"], oneshot_spec.raw(REPO)["oneshot"]["told"][-1]):
        assert word | metadata == word


@pytest.mark.parametrize("after", ["idle", "moved", "busy", "timeout"])
def test_inspection_waits_for_measurement_outside_lock(api, monkeypatch, after):  # noqa: F811
    from types import SimpleNamespace

    _, _, spec, plan = api
    o = spec["oneshot"]
    o.update(stage="measure", working="measure")
    halt = measure.Halted()
    done = threading.Event()
    events = []

    def joined(timeout):
        assert timeout == 60 and halt.owner_stop and halt.is_set()
        assert not ui.oneshot._lock._is_owned()
        events.append("join")
        if after != "timeout":
            done.set()
            o.update(working="build" if after == "busy" else None)
            if after == "moved":
                o["built_head"] = "new"

    def start(current, checked):
        assert not o["working"] and done.is_set() and checked == plan
        events.append("open")
        monkeypatch.setitem(ui.sessions, "demo", dict(public=dict(open=True, attached_to_measurement=False)))
        return dict(ready=done)

    def settled():
        assert not ui.oneshot._lock._is_owned()
        events.append("settled")

    monkeypatch.setattr(halt, "settled", settled)
    monkeypatch.setitem(measure.HALTS, "demo", halt)
    monkeypatch.setattr(oneshot_spec, "store", lambda _: SimpleNamespace(key="demo"))
    monkeypatch.setitem(ui.oneshot._workers, "demo", SimpleNamespace(join=joined, is_alive=lambda: not done.is_set()))
    plan["app"] = {}
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    monkeypatch.setattr(measure.specs, "dirty", lambda tree: False)
    monkeypatch.setattr(ui.release, "git", lambda *a: "abc")
    monkeypatch.setattr(ui, "start", start)
    app = FastAPI()
    app.include_router(ui.router)
    with TestClient(app) as client:
        result = client.post(BASE + "/dev-ui/open", json={"head": "abc"})
    if after == "idle":
        assert result.json() == dict(open=True, attached_to_measurement=False)
        assert events == ["settled", "join", "open"]
    else:
        assert result.status_code == 409 and events == ["settled", "join"]


@pytest.mark.parametrize("working", ["retell", "build"])
def test_inspection_rejects_other_workers(api, working):  # noqa: F811
    _, _, spec, _ = api
    spec["oneshot"]["working"] = working
    app = FastAPI()
    app.include_router(ui.router)
    with TestClient(app) as client:
        assert client.post(BASE + "/dev-ui/open").status_code == 409


@pytest.mark.parametrize("success", [False, True])
def test_staged_checkpoint_is_kept_once_and_pruned(tmp_path, success):
    root = tmp_path / "stage-cache"
    raw = tmp_path / "raw"
    clip = raw / "stages/parse/intermediate/file.txt"
    clip.parent.mkdir(parents=True)
    clip.write_text("test", encoding="utf8")
    (raw / "chapters.json").write_text('{"chapters":[{"id":"parse","ok":true}]}', encoding="utf8")
    name = "a" * 64
    state = dict(root=root, dev_ui=True, rows=[dict(id="parse", episode="one")], keys={"parse": name})
    halt = threading.Event()
    with cache.pending(state, {"ok": success}, halt, True) as pending:
        cache.publish(pending["root"], name, raw, "parse", halt)
        cache.completed(pending, raw, "one", {})
        assert not (root / "checkpoints" / name).exists()
    assert (root / name).exists() == success
    assert (root / "checkpoints" / name).exists() != success
    if not success:
        checkpoint = root / "checkpoints" / name
        cache.discard(checkpoint)
        cache.completed(state, raw, "one", {})
        assert not cache.cached(checkpoint, name, reusable_only=True)
        with cache.pending(state, {"ok": False}, halt, False) as pending:
            cache.publish(pending["root"], name, raw, "parse", halt)
        assert cache.cached(checkpoint, name, reusable_only=True) and not (root / name).exists()
        with cache.pending(state, {"ok": True}, halt, True) as pending:
            cache.publish(pending["root"], name, raw, "parse", halt)
        assert not (root / "checkpoints" / name).exists()
    cache.with_checkpoints(None, {"chapters": state["rows"]}, tmp_path, {})
    assert (root / name).exists()
    cache.publish(root / "checkpoints", "b" * 64, raw, "parse", None)
    cache.prune(root, set())
    assert not list(root.rglob(".stage-done"))


def test_legacy_only_trusts_verified_full_runs(tmp_path):
    root, raw, name = tmp_path / "stage-cache", tmp_path / "raw", "a" * 64
    dest = root / "checkpoints"
    output = raw / "stages/parse/intermediate/value.txt"
    output.parent.mkdir(parents=True)
    output.write_text("old", encoding="utf8")
    (raw / "chapters.json").write_text('{"chapters":[{"id":"parse","ok":true}]}', encoding="utf8")
    row = dict(id="parse", metrics=[], depends_on=[])
    state = dict(root=root, rows=[row], target=row, manual=True, person=set(), keys={"parse": name})
    cache.publish(root, name, raw, "parse", None)
    marker = root / name / ".stage-done"
    old = json.loads(marker.read_text(encoding="utf8"))
    del old["reusable"]
    marker.write_text(json.dumps(old), encoding="utf8")
    assert cache.resolve_input(state, name) == name
    output.write_text("new", encoding="utf8")
    cache.publish(root, name, raw, "parse", None)
    assert "reusable" not in json.loads(marker.read_text(encoding="utf8"))
    dest.mkdir()
    (root / name).replace(dest / name)
    assert not cache.resolve_input(state, name, allow_checkpoints=True)
    cache.save(state, raw, None, threading.Event(), {"metrics": []}, cut=False, code=0, tasks=[])
    assert cache.resolve_input(state, name, allow_checkpoints=True) == f"checkpoints/{name}"
    assert (dest / name / "intermediate/value.txt").read_text(encoding="utf8") == "new"


@pytest.mark.parametrize("entry", ["file", "link", "broken"])
def test_cache_install_replaces_files_and_links_without_following(tmp_path, entry):
    target, stage, other = tmp_path / "key", tmp_path / "stage", tmp_path / "other"
    stage.mkdir()
    if entry == "file":
        target.write_text("old", encoding="utf8")
    else:
        if entry == "link":
            other.write_text("untouched", encoding="utf8")
        try:
            target.symlink_to(other)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # Windows without file symlink privilege still supports directory junctions.
            import _winapi
            other = tmp_path / "folder"
            other.mkdir()
            _winapi.CreateJunction(str(other), str(target))
            if entry == "broken":
                other.rmdir()
            else:
                (other / "value").write_text("untouched", encoding="utf8")
    cache.install(stage, tmp_path, target.name, True)
    assert target.is_dir() and not stage.exists() and not list(target.iterdir())
    if entry == "link":
        assert (other / "value" if other.is_dir() else other).read_text(encoding="utf8") == "untouched"
    elif entry == "broken":
        assert not other.exists()


def test_manual_cache_only_reuses_verified_checkpoints(api, tmp_path, monkeypatch):  # noqa: F811
    from test_oneshot_chapters import pipeline

    _, _, spec, _ = api
    plan = pipeline("parse", "render", "export")
    plan.update(inputs=[], dev_ui=True)
    files = {}
    raw = tmp_path / "raw"
    for row in plan["chapters"]:
        key = row["id"]
        files[key + "/step.py"] = "a"
        path = f"stages/{key}/intermediate/result.txt"
        row.update(stage_command="run {out}", cache_key_inputs=["v1"], artifacts=[dict(path=path, kind="text")])
        (raw / path).parent.mkdir(parents=True)
        (raw / path).write_text("data", encoding="utf8")
    assert not chapters.engine.checkpoints(raw, plan, "main", None, {})
    assert chapters.engine.checkpoints(raw, plan, "main", "parse", {})
    manifest = dict(chapters=[dict(id=k, ok=True) for k in ("parse", "render", "export")])
    (raw / "chapters.json").write_text(json.dumps(manifest), encoding="utf8")
    assert not chapters.engine.checkpoints(raw, plan, "main", "parse", {})
    keys = cache.keys(files, plan, {}, {})
    root = tmp_path / "stage-cache"
    dest = root / "checkpoints"
    halt = threading.Event()
    full = cache.prepare(plan, tmp_path, keys, None)
    cache.completed(full, raw, "main", {})
    first = dest / keys["parse"]
    assert cache.cached(first, first.name) and not cache.cached(first, first.name, reusable_only=True)
    assert not cache.prepare(plan, tmp_path, keys, "render", manual=True).get("target")
    passed = dict(metrics=[dict(id=m["id"], ok=True) for m in plan["metrics"]])
    for key in keys:
        state = cache.prepare(plan, tmp_path, keys, key, manual=True)
        assert state["target"]["id"] == key
        cache.save(state, raw, "main", halt, passed, cut=False, code=0, tasks=[])
        assert cache.cached(dest / keys[key], keys[key], reusable_only=True)
        assert not (root / keys[key]).exists()
    assert not cache.prepare(plan, tmp_path, keys, "render").get("target")
    assert cache.prepare(plan, tmp_path, keys, "render", manual=True)["inputs"] == {"parse": f"checkpoints/{first.name}"}
    files["render/step.py"] = "b"
    changed = cache.keys(files, plan, {}, {})
    state = cache.prepare(plan, tmp_path, changed, "render", manual=True)
    assert list(dest.iterdir()) == [first] and state["target"]["id"] == "render"
    cache.prune(root)
    assert first.is_dir()
    cache.completed(state, raw, "main", {})
    for report, cut, code, tasks in [(passed, True, 0, []), (passed, False, 1, []), ({}, False, 0, []),
                                     (passed, False, 0, [dict(state="failed")]),
                                     (dict(metrics=[dict(id="render_ok", ok=False)]), False, 0, [])]:
        cache.save(state, raw, "main", halt, report, cut=cut, code=code, tasks=tasks)
    assert list(dest.iterdir()) == [first]
    (raw / "stages/parse/intermediate/result.txt").unlink()
    assert chapters.engine.checkpoints(raw, plan, "main", "parse", {})
    assert not chapters.engine.checkpoints(raw, plan, "main", None, {})
    verify_feedback_continuation(monkeypatch, spec, plan, files)


def feedback_store(monkeypatch, spec):
    store = oneshot_spec.store(spec["repo"])
    store.key, store.get = "spec:demo", lambda: spec["oneshot"]
    monkeypatch.setattr(oneshot_spec, "store", lambda repo: store)
    monkeypatch.setattr(oneshot_spec, "saved", lambda repo, oneshot: spec["oneshot"].update(oneshot) or spec)
    monkeypatch.setattr(measure.oneshot_publish, "published", lambda repo: {"number": 7})


def verify_feedback_continuation(monkeypatch, spec, plan, files):
    publish = measure.oneshot_publish
    o = spec["oneshot"]
    o.update(stage="measure", measures=[])
    launched, notes = [], []
    feedback_store(monkeypatch, spec)

    def unlocked(value):
        assert not publish.oneshot._lock._is_owned()
        return value

    monkeypatch.setattr(cache, "prune", lambda *a: pytest.fail("readiness must not prune"))
    monkeypatch.setattr(measure, "planned", lambda *args: unlocked(plan))
    monkeypatch.setattr(measure, "env_of", lambda *args: unlocked(({}, {})))
    monkeypatch.setattr(measure.specs, "tracked_blobs", lambda *args: unlocked(files))
    plan["inputs"] = [dict(id="key", kind="secret", env="TOKEN")]
    monkeypatch.setattr(measure.oneshot_needs, "has_secret", lambda *a: unlocked(True))
    monkeypatch.setattr(measure, "HALTS", {})
    monkeypatch.setattr(publish.oneshot, "start_worker", lambda store, work, fn, args, fields: launched.append(args[-1]))
    monkeypatch.setattr(measure, "start", lambda *args: launched.append("full"))
    monkeypatch.setattr(publish.work, "notice", lambda title, detail: notes.append(unlocked(title)))
    for key in ("render", "export", None, "missing"):
        o.update(working="publish", dev_ui_repair=dict(source="dev_ui", chapter_id=key))
        publish.publish("demo")
        assert o["dev_ui_repair"] is None and o["working"] is None
        assert launched == ["render"]
        assert ("단독 재검증" if key == "render" else "점검 대기") in notes[-1]
    plan["inputs"] = [dict(id="source", kind="text", env="SOURCE", what="input")]
    o["dev_ui_repair"] = dict(source="dev_ui", chapter_id="parse")
    publish.publish("demo")
    assert "점검 대기" in notes[-1] and not o["dev_ui_repair"]
    publish.publish("demo")
    assert launched == ["render", "full"]
    assert "dev_ui_repair" in oneshot_slice.SLICE_FIELDS
    repair = dict(source="dev_ui", chapter_id="parse")
    o.update(slices=[dict(id="S1", dev_ui_repair=repair), dict(id="S2")], active_slice="S1")
    assert oneshot_slice.reading(spec)["dev_ui_repair"] == repair
    assert not oneshot_slice.view(spec, "S2").get("dev_ui_repair")


@pytest.mark.parametrize("when,change", [(when, change) for when in ("publish", "checking")
                                         for change in ("tell", "dev_ui", "defect", "pause", "stop")]
                         + [("checking", "head"), ("checking", "busy")])
def test_retest_yields_to_queued_work(api, monkeypatch, when, change):  # noqa: F811
    _, _, spec, _ = api
    feedback_store(monkeypatch, spec)
    publish = measure.oneshot_publish
    o = spec["oneshot"]
    o.update(stage="measure", working="publish", dev_ui_repair=dict(source="dev_ui", chapter_id="parse"))
    events = []

    def queue():
        if change == "tell":
            o.update(tell_pending=[dict(stage="measure", text="new design")])
        elif change in ("dev_ui", "defect"):
            o.update(defects_pending=[dict(source=change, chapter_id=k) for k in ("first", "latest")])
        elif change == "pause":
            o.update(paused=True)
        elif change == "head":
            o.update(built_head="changed")
        elif change == "stop":
            o.update(stopped={"reason": "owner"})
        else:
            o.update(working="build")

    def checking(*args):
        assert not publish.oneshot._lock._is_owned() and o["dev_ui_repair"] is None
        queue()
        return {"inputs": []}

    def mend(repo):
        assert publish.oneshot._lock._is_owned()
        return lambda: events.append(("mend", publish.oneshot._lock._is_owned()))

    monkeypatch.setattr(tell, "start", lambda store: events.append("retell"))
    monkeypatch.setattr(tell, "mend", mend)
    monkeypatch.setattr(publish, "retest_plan", checking)
    monkeypatch.setattr(measure, "launch", lambda *a, **kw: pytest.fail("unexpected retest"))
    monkeypatch.setattr(publish.work, "notice", lambda *a: pytest.fail("misleading notice"))
    if when == "publish":
        queue()
    publish.publish("demo")
    if change in ("defect", "dev_ui"):
        assert events == [("mend", False)]
        assert o["dev_ui_repair"] == (dict(source="dev_ui", chapter_id="latest") if change == "dev_ui" else None)
    else:
        assert events == (["retell"] if change == "tell" else [])


def test_web_inspection_retires_when_the_server_exits(api, monkeypatch, tmp_path):  # noqa: F811
    _, _, spec, _ = api
    plan = measure_plan(free_port())
    server = SERVE.replace('if self.path == "/dev":', 'if self.path == "/dev":\n            raise SystemExit(2)')
    (tmp_path / "serve.py").write_text(server, encoding="utf8")
    monkeypatch.setattr(measure.oneshot_build, "run_as", lambda command, *args: command)
    window = dict(ready=threading.Event(), halt=measure.Halted(), base=tmp_path)
    monkeypatch.setitem(ui.windows, "demo", window)
    thread = threading.Thread(target=ui.inspect_product, args=(spec, plan, dict(os.environ), {}, window))
    thread.start()
    try:
        assert window["ready"].wait(25) and "error" not in window
        assert measure.product.answers(plan["serve"]["health"].replace("/health", "/dev")) == 200
        thread.join(10)
        assert not thread.is_alive() and "demo" not in sessions.sessions and "demo" not in ui.windows
    finally:
        window["halt"].flag()
        thread.join(10)
