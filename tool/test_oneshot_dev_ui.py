"""Step 28. Product sessions, retained evidence and one-click defect routing."""

import hashlib
import json
from pathlib import Path

import pytest
from common import masked
from fastapi import FastAPI
from fastapi.testclient import TestClient

import lint
import setup_agents
from main import oneshot_dev_ui as ui, oneshot_measure as measure, oneshot_tell as tell, oneshot_spec
from main import oneshot_dev_session as sessions, oneshot_chapters as chapters, oneshot_stage_cache as cache
from test_oneshot_chapters import api  # noqa: F401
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


@pytest.mark.parametrize("running", [True, False])
def test_feedback_session(api, monkeypatch, running):  # noqa: F811
    _, folder, spec, plan = api
    spec["oneshot"].update(stage="measure", working="measure" if running else None, stopped=None)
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
            assert board["pinned_causes"]["2"]["chapter_id"] == "parse"
            assert spec["oneshot"]["defects_pending"][0]["source"] == "dev_ui"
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
    with measure.product.backend_log(path, {token: "[hidden]"}, {sessions.TOKEN: token}) as output:
        output.write(("before " + token[:4]).encode())
        output.write((token[4:] + " after").encode())
        assert not path.exists()
    assert path.read_text(encoding="utf8") == "before [hidden] after"
