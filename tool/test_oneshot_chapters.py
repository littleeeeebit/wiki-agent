"""Step 27: generic pipelines, retained evidence and a workbench outside the design."""

import json
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import oneshot_chapters as chapters, oneshot_measure as measure, specs
from main.oneshot_chapters import engine
from test_oneshot_measure import plan_only  # noqa: F401

BASE = "/api/oneshot/spec/demo/chapters"


def pipeline(*keys):
    return dict(smoke={"stages": [dict(id=k, owns=[k + "/**"]) for k in keys]},
                episodes=[dict(id="main", what="Main", metrics=[k + "_ok" for k in keys])],
                metrics=[dict(id=k + "_ok") for k in keys])


def test_checked_and_cycle_path(plan_only):  # noqa: F811
    path, plan, spec = plan_only
    assert "chapters" not in measure.checked(plan, spec, path)
    plan["chapters"] = [dict(id="b", title="Finish", depends_on=["a"]),
                        dict(id="a", title="First", episode="total", smoke_stage="total", metrics=["total_ok"])]
    assert [r["id"] for r in measure.checked(plan, spec, path)["chapters"]] == ["a", "b"]
    plan["chapters"][1]["depends_on"] = ["b"]
    with pytest.raises(ValueError, match="b → a → b|a → b → a"):
        measure.checked(plan, spec, path)


@pytest.mark.parametrize("bad", [dict(id="Bad"), dict(title=" "), dict(title="a"*81), dict(episode="bad"),
                                 dict(smoke_stage="bad"), dict(metrics=["other"]), dict(depends_on=["other"]),
                                 dict(owns=["../outside"]), dict(artifact=dict(kind="text", path="C:/x.txt")),
                                 dict(artifact=dict(kind="text", path="../x.txt")), dict(id="b")])
def test_invalid(bad):
    with pytest.raises(ValueError):
        chapters.declared_chapters([dict(id="a", title="A") | bad, dict(id="b", title="B")], [], [], {})


@pytest.mark.parametrize("keys", [("split", "mix", "export"), ("search", "check"), ("save",)])
def test_derived(keys, tmp_path):
    plan = pipeline(*keys)
    logs = tmp_path / "program-logs"
    logs.mkdir()
    (logs / "oneshot-state.json").write_text('{"tasks":[{"id":"worker/split","state":"running"}]}', encoding="utf8")
    rows = chapters.derive_chapters(plan, {}, run_dir=tmp_path)
    assert all(r["derived"] and r["metrics"] for r in rows)
    if len(keys) == 1:
        assert rows[0]["title"] == "Main" and rows[0]["id"] == "main"
    else:
        assert [r["id"] for r in rows] == list(keys)
        assert rows[-1]["depends_on"] == [keys[-2]]
    if keys[0] == "split":
        assert rows[0]["task_state"] == "running"
        initial = chapters.derive_chapters(plan, {})
        analysis = chapters.analyze_chapters(initial, plan, run_dir=tmp_path)
        assert analysis["chapters"][0]["state"] == "running"


def test_isolation_and_prompt(tmp_path):
    plan = pipeline("draft", "paint", "render")
    rows = chapters.derive_chapters(plan, {})
    record = dict(n=2, mode="auto", metrics=[dict(id=m["id"], ok=False) for m in plan["metrics"]])
    (tmp_path / "chapters.json").write_text('{"chapters":[{"id":"draft","ok":true}]}', encoding="utf8")
    result = chapters.analyze_chapters(rows, plan, record, tmp_path)
    assert [r["state"] for r in result["chapters"]] == ["resolved", "root_cause", "cascaded"]
    assert result["chapters"][2]["blocked_by"] == "paint"
    prompt = chapters.repair_focus_text(result)
    assert all(x in prompt for x in ["paint/**", "paint_ok", "Ignore cascaded", "render"])
    board = {"pinned_causes": {"2": "draft"}}
    assert chapters.analyze_chapters(rows, plan, record, tmp_path, workbench=board)["root_cause"] == "draft"
    plan["metrics"][1]["person"] = True
    assert chapters.analyze_chapters(rows, plan, record, tmp_path)["root_cause"] == "render"
    live = dict(tasks=[dict(id="draft", state="done"), dict(id="paint", state="running")])
    assert [c["state"] for c in chapters.analyze_chapters(rows, plan, live_state=live)["chapters"]] == [
        "resolved", "running", "pending"]


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "SPECS", tmp_path / "specs")
    folder = tmp_path / "measure" / "run"
    folder.mkdir(parents=True)
    record = dict(n=2, folder="run", head="abc")
    spec = dict(repo="demo", worktree=str(tmp_path), oneshot=dict(built_head="abc", measures=[record],
                design={"x": 1}, design_head="x", tests_head="y", contract=["z"], retell_to=None))
    plan = pipeline("parse", "summarize")
    monkeypatch.setattr(chapters.oneshot_spec, "spec_of", lambda repo: spec)
    monkeypatch.setattr(chapters.oneshot_spec, "store", lambda repo: SimpleNamespace(folder=tmp_path))
    monkeypatch.setattr(chapters, "planned", lambda *args: plan)
    monkeypatch.setattr(chapters, "env_of", lambda *args: ({}, {"private-key": "[hidden]"}))
    app = FastAPI()
    app.include_router(chapters.router)
    with TestClient(app) as client:
        yield client, folder, spec, plan


def test_workbench(api):
    client, _, spec, _ = api
    before = json.dumps(spec)
    body = dict(chapter_id="parse", episode_id="main", source_run_n=2, title="Example", symptom="Missing",
                pin_as_root_cause=True, slice={"start_s": 1, "end_s": 5})
    assert client.post(BASE + "/focus", json=body | {"chapter_id": "unknown"}).status_code == 422
    data = client.post(BASE + "/focus", json=body).json()
    assert data["root_cause"] == "parse" and not specs.listing("demo")
    path = BASE + "/focus/" + data["focus_cases"][0]["id"]
    env = {}
    engine.focus_env(specs.SPECS, "demo", "other", env)
    assert not env
    engine.focus_env(specs.SPECS, "demo", "main", env)
    assert env[engine.FOCUS].endswith("eval-workbench.json")
    assert client.patch(path, json={"slice": {"start_s": 3, "end_s": 1}}).status_code == 422
    assert client.patch(path, json={"status": "passed"}).json()["focus_cases"][0]["status"] == "passed"
    engine.focus_env(specs.SPECS, "demo", "main", env)
    assert not env
    assert client.delete(path).json()["focus_cases"] == []
    assert client.post(BASE + "/pin-cause", json={"run_n": 2, "chapter_id": None}).json()["root_cause"] is None
    assert json.dumps(spec) == before


def test_artifacts(api, tmp_path):
    client, folder, _, plan = api
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.log").write_text("private-key" + "x"*300000, encoding="utf8")
    (raw / "b.png").write_bytes(b"PNG")
    files = [dict(name="log", path="a.log", kind="text"), dict(name="picture", path="b.png", kind="image"),
             dict(name="outside", path="../x.txt", kind="text"), dict(name="wrong", path="a.log", kind="image")]
    info = {"chapters": [dict(id="parse", ok=False, error="private-key", artifacts=files)]}
    (raw / "chapters.json").write_text(json.dumps(info), encoding="utf8")
    capture = engine.Capture()
    capture.collect(raw, plan, "main", {"private-key": "[hidden]"})
    capture.finish(folder, "")
    data = client.get(BASE).json()["chapters"][0]
    assert data["error"] == "[hidden]" and len(data["artifacts"]) == 2
    url = BASE + "/2/parse/artifact/"
    log = client.get(url + "log")
    assert len(log.content) <= engine.LIMIT and log.text.startswith("[hidden]")
    assert client.get(url + "picture").headers["content-type"] == "image/png"
    assert client.get(url + "outside").status_code == 404
    kept = folder / data["artifacts"][0]["path"]
    kept.write_text("private-key", encoding="utf8")
    assert client.get(url + "log").text == "[hidden]"
    kept.unlink()
    kept.hardlink_to(raw / "a.log")
    assert client.get(url + "log").status_code == 404


def test_episode_capture_precedes_reuse_of_the_output_directory(api, tmp_path, monkeypatch):
    client, folder, spec, plan = api
    runner = measure.oneshot_measure_episodes
    raw = tmp_path / "episode.raw"
    raw.mkdir()
    keys = ["parse", "summarize"]
    plan.update(measure={"command": "run {out}"},
                episodes=[dict(id=k, what=k, minutes=1, metrics=[k]) for k in keys],
                metrics=[{"id": k, "person": False, "pass": {"op": "==", "value": True}} for k in keys],
                chapters=[dict(id=k, title=k, episode=k, artifact=dict(kind="text", path="sample.txt")) for k in keys])
    assert client.post(BASE + "/focus", json=dict(chapter_id="parse", episode_id="parse",
                                                  title="Focus", symptom="Check first")).is_success
    capture = engine.Capture()
    live = {"capture": capture}
    monkeypatch.setitem(runner.RUNNING, "demo", live)
    monkeypatch.setattr(runner.oneshot_build, "run_as", lambda command, *args: command)

    def gate(command, tree, halt, env, **kwargs):
        key = env[runner.product.EPISODE]
        assert (engine.FOCUS in env) == (key == "parse")
        (raw / "report.json").write_text(json.dumps({"metrics": {key: True}}), encoding="utf8")
        (raw / "sample.txt").write_text(key, encoding="utf8")
        return 0, "", None

    monkeypatch.setattr(specs, "gate", gate)
    record = spec["oneshot"]["measures"][0]
    runner.episodes_run("demo", plan, {}, tmp_path, raw, {}, threading.Event(), {}, "auto", record)
    assert capture.finish(folder, "") == ""
    assert client.get(BASE).json()["resolved_count"] == 2
    for key in keys:
        assert client.get(BASE + f"/2/{key}/artifact/sample.txt").text == key


def test_pins_only_change_the_selected_run_and_feed_the_repair(api, monkeypatch):
    client, folder, spec, plan = api
    record = spec["oneshot"]["measures"][0]
    record.update(status="failed", error="No result", metrics=[dict(id="summarize_ok", ok=False, person=False)])
    (folder / "chapters.json").write_text('{"chapters":[{"id":"parse","ok":true}]}', encoding="utf8")
    assert client.get(BASE).json()["root_cause"] == "summarize"
    assert client.post(BASE + "/pin-cause", json={"run_n": 2, "chapter_id": "parse"}).json()["root_cause"] == "parse"
    assert client.get(BASE + "?run_n=1").status_code == 404
    monkeypatch.setattr(measure, "planned", lambda *args: plan)
    monkeypatch.setattr(measure.oneshot_build, "build_text", lambda spec: "Build instructions")
    assert measure.fixing(spec).startswith("Repair this upstream chapter first: parse")


def test_dependent_pass_is_untrusted_and_an_unrelated_branch_stays_pending():
    rows = [dict(id="a"), dict(id="b", depends_on=["a"]), dict(id="c"), dict(id="d", depends_on=["c"])]
    live = dict(tasks=[dict(id="a", state="failed"), dict(id="b", state="done")])
    result = chapters.analyze_chapters(rows, {}, live_state=live)
    assert [c["state"] for c in result["chapters"]] == ["root_cause", "cascaded", "pending", "pending"]


def test_preexisting_task_with_the_workbench_name_survives(api):
    client, _, _, _ = api
    path = specs.file_of("demo", "eval-workbench")
    path.parent.mkdir(parents=True)
    original = '{"id":"eval-workbench","history":[{"ts":1}]}'
    path.write_text(original, encoding="utf8")
    env = {}
    engine.focus_env(specs.SPECS, "demo", "main", env)
    assert env == {}
    assert client.post(BASE + "/focus", json=dict(chapter_id="parse", title="Case", symptom="No rows")).status_code == 409
    assert path.read_text(encoding="utf8") == original
    assert specs.listing("demo") == [json.loads(original)]
