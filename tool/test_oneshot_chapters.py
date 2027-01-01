"""Step 27: generic pipelines, retained evidence and a workbench outside the design."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import loop, oneshot, oneshot_chapters as chapters, oneshot_measure as measure, specs
from main.oneshot_chapters import engine
from test_oneshot_measure import plan_only  # noqa: F401

BASE = "/api/oneshot/spec/demo/chapters"


def pipeline(*keys):
    return dict(chapters=[dict(id=k, title=k, metrics=[k+"_ok"], owns=[k+"/**"], episode="main",
                               depends_on=[keys[i-1]] if i else []) for i, k in enumerate(keys)],
                smoke={"stages": [dict(id=k, owns=[k + "/**"]) for k in keys]},
                episodes=[dict(id="main", what="Main", metrics=[k + "_ok" for k in keys])],
                metrics=[dict(id=k + "_ok") for k in keys])


def test_live_snapshot_is_shared_and_closed_before_parsing(tmp_path, monkeypatch):
    from common.file_lock import shared_reader
    from main import oneshot_state as state

    data = tmp_path / "data"
    data.mkdir()
    value = {"ready": False, "tasks": []}
    (data / state.STATE).write_text(json.dumps(value), encoding="utf-8")
    streams, parse = [], json.loads

    def observe(*args, **kwargs):
        assert kwargs["opener"] is shared_reader
        streams.append(open(*args, **kwargs))
        return streams[-1]

    def after_close(*args, **kwargs):
        assert streams[-1].closed
        return parse(*args, **kwargs)

    monkeypatch.setattr(state, "open", observe, raising=False)
    monkeypatch.setattr(json, "loads", after_close)
    assert state.read(data) == (value, "")
    assert engine.document(tmp_path, "data/" + state.STATE) == value
    assert len(streams) == 2


def test_checked_and_cycle_path(plan_only):  # noqa: F811
    path, plan, spec = plan_only
    assert measure.checked(plan, spec, path)["chapters"]
    spec["oneshot"]["stage"] = "done"
    plan.pop("dev_ui")
    plan.pop("chapters")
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
    del plan["chapters"]
    result = chapters.analyze_chapters(chapters.derive_chapters(plan, {}), plan,
                                       dict(metrics=[dict(id=keys[0] + "_ok", ok=False)]))
    assert result["root_cause"] == "final-verify"
    assert result["chapters"][0]["episode"] == "main" and result["derived"]


def test_isolation_and_prompt(tmp_path):
    plan = pipeline("draft", "paint", "render")
    rows = chapters.derive_chapters(plan, {})
    record = dict(n=2, mode="auto", metrics=[dict(id=m["id"], ok=m['id'] == 'draft_ok') for m in plan["metrics"]])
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
    load = specs.load
    monkeypatch.setattr(specs, "load", lambda repo, sid: spec if (repo, sid) == ("demo", oneshot.BRANCH)
                        else load(repo, sid))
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


@pytest.mark.parametrize("route", ["pin-cause", "focus"])
@pytest.mark.parametrize("first", ["parse", "extract"])
def test_chapter_pins_belong_to_the_slice_that_measured_the_run(api, route, first):
    client, folder, spec, plan = api
    o = spec["oneshot"]
    s1 = dict(id="S1", head="abc", measures=[dict(n=1, head="abc", folder="run")])
    s2 = dict(id="S2", head="def", measures=[dict(n=1, head="def", folder="run",
                                                metrics=[dict(id="summarize_ok", ok=False)])])
    o.update(run="example", active_slice="S1", slices=[s1, s2])
    plan.update(pipeline(first, "summarize"))
    body = (dict(run_n=1) if route == "pin-cause" else
            dict(source_run_n=1, title="Example", symptom="Missing", pin_as_root_cause=True))
    pinned = client.post(BASE + "/" + route, json=dict(body, chapter_id=first))
    assert pinned.status_code == 200 and pinned.json()["pinned_cause"] == first
    first_pins = chapters.load_workbench("demo")["pinned_causes"]

    s1["status"] = "merged"
    o["active_slice"] = "S2"
    plan.update(pipeline("parse", "summarize"))
    board = client.get(BASE + "?run_n=1")
    assert board.status_code == 200 and board.json()["head"] == "def"
    assert board.json()["pinned_cause"] is None and board.json()["root_cause"] == "summarize"
    view = chapters.oneshot_spec.lane_view(spec, "S2")

    def repair():
        return engine.repair_note(view, s2["measures"][0], folder, specs.SPECS, chapters.planned)

    assert repair().startswith("Repair this upstream chapter first: summarize")
    for chapter, expected in (("parse", "parse"), (None, "summarize")):
        changed = client.post(BASE + "/pin-cause", json=dict(run_n=1, chapter_id=chapter))
        assert changed.status_code == 200 and changed.json()["pinned_cause"] == chapter
        assert repair().startswith(f"Repair this upstream chapter first: {expected}")
        pins = chapters.load_workbench("demo")["pinned_causes"]
        assert all(pins[key] == value for key, value in first_pins.items())
    assert pins == first_pins
    o.update(run="next", active_slice="S1", slices=[dict(s1, status="measure")])
    assert client.get(BASE + "?run_n=1").json()["pinned_cause"] is None


@pytest.mark.parametrize("legacy", [{"pinned_causes": {"2": "parse"}}, {"pinned_root_cause": "parse"}])
def test_only_unsliced_runs_read_legacy_chapter_pins(api, legacy):
    client, _, spec, _ = api
    chapters.save_workbench("demo", chapters.load_workbench("demo") | legacy)
    assert client.get(BASE).json()["pinned_cause"] == "parse"
    o = spec["oneshot"]
    o.update(active_slice="S1", slices=[dict(id="S1", head="abc", measures=o["measures"])])
    assert client.get(BASE).json()["pinned_cause"] is None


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


def test_shared_output_preserves_verdict_and_first_copy(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    plan = {"chapters": [dict(id="global", title="Global", artifact=dict(kind="text", path="one.txt")),
                         dict(id="second", title="Second", episode="two")]}
    (raw / "one.txt").write_text("sample", encoding="utf8")
    manifest = raw / "chapters.json"
    manifest.write_text('{"chapters":[{"id":"global","ok":false,"summary":"first","error":"why"}]}', encoding="utf8")
    capture = engine.Capture()
    capture.collect(raw, plan, "one", {})
    manifest.write_text('{"chapters":[{"id":"second","ok":true}]}', encoding="utf8")
    capture.collect(raw, plan, "two", {})
    assert capture.finish(tmp_path, "") == ""
    rows = engine.results(tmp_path)
    assert rows["second"]["ok"] is True
    first = rows["global"]
    assert (first["ok"], first["summary"], first["error"]) == (False, "first", "why")
    assert len(first["artifacts"]) == len(list((tmp_path / "intermediate").iterdir())) == 1


def test_capture_bounds_media_and_skips_io_failures(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    monkeypatch.setattr(engine, "MAX_CLIP", 5)
    monkeypatch.setattr(engine, "MAX_CLIPS", 2)
    plan = {"chapters": []}
    results = []
    for key in ("large", "locked", "one", "two", "over"):
        (raw / f"{key}.png").write_bytes(b"123456" if key == "large" else b"12345")
        plan["chapters"].append(dict(id=key, title=key, artifact=dict(kind="image", path=f"{key}.png")))
        results.append(dict(id=key, ok=True))
    (raw / "chapters.json").write_text(json.dumps(dict(chapters=results)), encoding="utf8")
    copy_media = engine.copy_media

    def copy(source, part, size):
        if source.stem == "locked":
            part.write_bytes(b"1")
            raise PermissionError
        copy_media(source, part, size)

    monkeypatch.setattr(engine, "copy_media", copy)
    capture = engine.Capture()
    capture.collect(raw, plan, "main", {})
    assert capture.finish(tmp_path, "") == ""
    assert all(row["ok"] for row in capture.rows.values())
    assert [key for key, row in capture.rows.items() if row["artifacts"]] == ["one", "two"]
    assert len(list((tmp_path / "intermediate").iterdir())) == 2


def test_collection_error_does_not_abort_the_episode_report(api, tmp_path, monkeypatch):
    _, _, spec, plan = api
    runner = measure.oneshot_measure_episodes
    plan["measure"] = {"command": "run {out}"}
    plan["episodes"][0]["minutes"] = 1
    for metric in plan["metrics"]:
        metric.update({"pass": {"op": "==", "value": True}, "person": False})

    def unavailable(*args):
        raise OSError("locked")

    def gate(*args, **kwargs):
        (tmp_path / "report.json").write_text('{"metrics":{"parse_ok":true,"summarize_ok":true}}', encoding="utf8")
        return 0, "", None

    monkeypatch.setitem(runner.RUNNING, "demo", {"capture": engine.Capture()})
    monkeypatch.setattr(engine.Capture, "collect", unavailable)
    monkeypatch.setattr(specs, "gate", gate)
    monkeypatch.setattr(runner.oneshot_build, "run_as", lambda command, *args: command)
    record = spec["oneshot"]["measures"][0]
    runner.episodes_run("demo", plan, {}, tmp_path, tmp_path, {}, threading.Event(), {}, "auto", record)
    assert record["episodes"][0]["ok"] is True


@pytest.mark.parametrize("pin, cause", [(None, "b"), ("c", "c"), ("d", "d")])
def test_failure_priority_is_stable_across_independent_branches(pin, cause):
    rows = [dict(id=k, depends_on={"b": ["a"], "d": ["c"]}.get(k, []), metrics=[k]) for k in "abcd"]
    record = dict(n=4, metrics=[dict(id=k, ok=k not in "bc") for k in "abcd"])
    board = {"pinned_causes": {"4": pin}}
    for order in (rows, rows[2:] + rows[:2]):
        analysis = chapters.analyze_chapters(order, {}, record, workbench=board)
        states = {c["id"]: (c["state"], c.get("blocked_by")) for c in analysis["chapters"]}
        assert analysis["root_cause"] == cause
        assert states["a"] == ("resolved", None)
        for key in "bcd":
            assert states[key] == (("root_cause", None) if key == cause else ("cascaded", cause))


@pytest.mark.parametrize("as_string", [True, False])
def test_app_and_run_paths_retain_masked_task_error(tmp_path, as_string):
    logs = tmp_path / "program-logs"
    logs.mkdir()
    task = {"id": "worker/parse", "state": "failed", "error": "bad private-key"}
    state = {"tasks": [task]}
    (logs / "oneshot-state.json").write_text(json.dumps(state), encoding="utf8")
    plan = pipeline("parse", "summarize")
    app, run = (str(logs), str(tmp_path)) if as_string else (logs, tmp_path)
    for rows, live in [(chapters.derive_chapters(plan, {"app_data": app}), None),
                       (chapters.derive_chapters(plan, {}, run_dir=run), None),
                       (chapters.derive_chapters(plan, {}), state)]:
        analysis = chapters.analyze_chapters(rows, plan, live_state=live, hide={"private-key": "[K]"})
        assert analysis["chapters"][0]["error"] == "bad [K]"
        assert "private-key" not in json.dumps(analysis)
        assert "bad [K]" in chapters.repair_focus_text(analysis)


@pytest.mark.parametrize("invalid", [None, "", "..", "run/..", "missing", 3])
def test_repair_never_reads_the_parent_measure_directory(api, invalid, monkeypatch):
    _, folder, spec, plan = api
    record = spec["oneshot"]["measures"][0]
    record.update(status="failed", error="No result", folder=invalid)
    (folder.parent / "chapters.json").write_text('{"chapters":[{"id":"parse","ok":false}]}', encoding="utf8")
    (folder.parent / "serve.log").write_text("wrong run", encoding="utf8")
    monkeypatch.setattr(measure, "planned", lambda *args: plan)
    monkeypatch.setattr(measure.oneshot_build, "build_text", lambda spec: "Build instructions")
    assert chapters.directory("demo", record) is None
    message = measure.fixing(spec)
    assert "wrong run" not in message and "Repair this upstream chapter first: final-verify" in message


def test_loop_caches_workbench_miss_and_load_rejects_non_objects(api, monkeypatch):
    chapters.save_workbench("demo", chapters.load_workbench("demo"))
    monkeypatch.setattr(loop, "_rows", {})
    calls = []
    real = specs.load
    monkeypatch.setattr(specs, "load", lambda repo, sid: calls.append(sid) or real(repo, sid))
    assert loop.looping() == loop.looping() == []
    assert calls == ["eval-workbench"]
    file = specs.file_of("demo", "eval-workbench")
    for text in ("null", "[]", "5"):
        file.write_text(text, encoding="utf8")
        assert real("demo", "eval-workbench") is None
    file.write_text('{"repo":"demo","id":"eval-workbench","state":"리뷰 R1","history":[{"ts":1}],"worktree":null}',
                    encoding="utf8")
    assert loop.looping()[0]["id"] == "eval-workbench"


def test_open_media_does_not_interrupt_capture(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "one.txt").write_text("sample", encoding="utf8")
    plan = {"chapters": [dict(id="parse", title="Parse", artifact=dict(kind="text", path="one.txt"))]}
    capture = engine.Capture()
    capture.collect(raw, plan, "one", {})
    source = Path(capture.temp.name)
    replace = Path.replace

    def busy(path, dest):
        if path == source:
            raise PermissionError("media in use")
        return replace(path, dest)

    monkeypatch.setattr(Path, "replace", busy)
    with next(source.iterdir()).open("rb"):
        assert capture.finish(tmp_path, "") == ""
    entry = engine.results(tmp_path)["parse"]["artifacts"][0]
    assert (tmp_path / entry["path"]).read_text(encoding="utf8") == "sample"
