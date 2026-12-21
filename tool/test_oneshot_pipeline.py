"""Pipeline snapshots, real measurement shapes and stage-only execution."""

import json
import subprocess
import threading
from types import SimpleNamespace

import pytest

from main import oneshot_chapter_engine as engine, oneshot_pipeline as pipeline, oneshot_stage_cache as cache
from agent import read_tools
from agent.chat_session import ChatSession
from main import oneshot_chapters as chapters, oneshot_measure as measure, specs, oneshot_front, oneshot_eval_view
from test_oneshot_chapters import BASE, api, pipeline as example, plan_only  # noqa: F401


def video():
    return dict(episodes=[dict(id="video", metrics=[f"score_{i}" for i in range(43)])],
                metrics=[dict(id=f"score_{i}") for i in range(43)],
                smoke=dict(stages=[dict(id=s) for s in ("receive", "dub", "build")]))


@pytest.mark.parametrize("n, expected", [(44, "separating"), (47, "final-verify"), (48, None)])
def test_video_runtime_precedes_smoke(tmp_path, n, expected):
    plan = video()
    tasks = [dict(id="video:receiving", state="done"),
             dict(id="video:separating", state="failed" if n == 44 else "done", error="failure"),
             dict(id="stage:separate_tiger", state="done"), dict(id="stage:separate_bsrnn", state="done")]
    if n != 44:
        tasks.append(dict(id="video:converting", state="running" if n == 48 else "done", progress=3, total=4))
    record = dict(n=n, head="abcd", tasks=tasks, status="failed" if n != 48 else "running")
    if n == 47:
        record["metrics"] = [dict(id="score_22", ok=False)]
    rows = engine.derive_chapters(plan, {}, record)
    data = engine.analyze_chapters(rows, plan, record)
    assert data["root_cause"] == expected
    assert data["resolved_count"] < data["total_count"]
    if expected:
        spec = dict(oneshot=dict(built_head="abcd"), worktree=str(tmp_path), repo="vtuber-ko-dub")
        assert expected in engine.repair_note(spec, record, tmp_path, tmp_path, lambda *a: plan)
    else:
        assert next(r for r in data["chapters"] if r["id"] == "converting")["percent"] == 75
    detail = next(p for p in pipeline.pages(data["chapters"], plan) if p["parent"] == "separating")
    assert "separate-tiger -->" in detail["diagram"]


@pytest.mark.parametrize("channel", ["ear", "eye"])
@pytest.mark.parametrize("n", [20, 21])
def test_library_major_overrides_three_green_stages(channel, n):
    plan = example("core", "sync", "show")
    record = dict(n=n, status="failed", metrics=[dict(id=m["id"], ok=True) for m in plan["metrics"]],
                  episodes=[dict(id="main", ok=False)], **{channel: dict(majors=2, major=[
                      dict(kind="layout", watched="잘린 제목"), dict(stage="read", heard="누락")])})
    rows = engine.derive_chapters(plan, {}, record)
    data = engine.analyze_chapters(rows, plan, record)
    assert data["root_cause"] == "final-verify" and data["resolved_count"] < data["total_count"]
    assert "잘린 제목" in engine.repair_focus_text(data)
    rows[0].update(ai_stages=["read"])
    assert engine.analyze_chapters(rows, plan, record)["root_cause"] == "core"


@pytest.mark.parametrize("error", [dict(contract_error="계약 검사"), dict(disk_error="용량 부족"),
                                   dict(input_error=dict(why="입력 누락")),
                                   dict(tasks=[dict(id="unknown", state="failed")]),
                                   dict(metrics=[dict(id="unbound", ok=False)])])
def test_tagger_unbound_failure_survives(error):
    plan = example("screen", "tagging", "samples")
    data = engine.analyze_chapters(engine.derive_chapters(plan, {}), plan, error)
    assert data["root_cause"] == "final-verify"
    assert engine.repair_focus_text(data)


def test_ad_history_does_not_check_new_contract(api, monkeypatch):  # noqa: F811
    client, _, spec, plan = api
    spec["oneshot"].update(built_head="1ef5a0bc", design=dict(tests=[dict(after_measure=dict(episode="new"))]))
    spec["oneshot"]["measures"][0].update(n=11, head="2c6aab0e", status="failed", error="old")
    def read(path, current, head):
        if current["oneshot"]["design"]["tests"]:
            raise ValueError("New contract")
        return plan
    monkeypatch.setattr(chapters, "planned", read)
    assert client.get(BASE + "?run_n=11").json()["root_cause"] == "final-verify"
    monkeypatch.setattr(chapters, "planned", lambda *a: (_ for _ in ()).throw(ValueError("gone")))
    assert client.get(BASE + "?run_n=11").status_code == 200


def test_snapshot_incremental_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "SPECS", tmp_path / "raw")
    tree = tmp_path / "product"
    tree.mkdir()
    spec = dict(worktree=str(tree), repo="video", oneshot=dict(built_head="a"*40, models={"spec": {"model": "spec"}}))
    plan = video()
    rows = [dict(id=k, title=t, description="단계별 처리", flow="원본 데이터", episode="video", owns=[k+".py"],
                 task_patterns=[k+":*"], metrics=[f"score_{i}"], depends_on=["input"] if i else [])
            for i, (k, t) in enumerate([("input", "소리 받기"), ("split", "분리"), ("detail", "소음 제거")])]
    rows[2].update(parent="split", depends_on=["split"], artifact=dict(kind="text", path="undeclared.txt"))
    def unpack(root, into, rev, *, include):
        assert root == tree and into != root and rev == spec["oneshot"]["built_head"]
        assert not include(root / ".env") and include(root / "split.py")
    monkeypatch.setattr(oneshot_front, "unpacked", unpack)
    calls = []
    def answer(root, model, effort, halt, ask, prompt):
        assert root != tree
        calls.append((model, effort, json.loads(ask)))
        return {"nodes": rows if len(calls) == 1 else [dict(rows[1], title="음원 분리")], "removed": None}
    monkeypatch.setattr(pipeline.architecture, "answered", answer)
    monkeypatch.setattr(pipeline.architecture, "settings", lambda: dict(omm_model="" if calls else "chosen", omm_effort="high"))
    diff = SimpleNamespace(returncode=0, stdout="split.py\0")
    monkeypatch.setattr(specs, "sh", lambda args, root: diff)
    event = threading.Event()
    original = pipeline.generate
    def done(*args):
        try:
            original(*args)
        finally:
            event.set()
    monkeypatch.setattr(pipeline, "generate", done)
    for head in ("a"*40, "b"*40, "c"*40):
        if head.startswith("c"):
            diff.stdout = "README.md\0"
        event.clear()
        spec["oneshot"]["built_head"] = head
        assert pipeline.ensure(spec, head, plan) == "generating"
        assert event.wait(10)
        assert pipeline.ensure(spec, head, plan) == "ready"
        spec["oneshot"]["measures"] = [dict(head=head)]
    target = pipeline.snapshot(spec, head)
    assert not list(tree.iterdir())
    assert "artifact" not in pipeline.bound(spec, head, plan)["chapters"][2]
    assert len(calls) == 2 and calls[0][:2] == ("chosen", "high")
    assert calls[1][:2] == ("spec", None)
    assert [r["id"] for r in calls[1][2]["affected"]] == ["split", "detail"]
    assert "음원 분리" in (target / "video/diagram.mmd").read_text(encoding="utf8")
    assert "소음 제거" in (target / "video/split/description.md").read_text(encoding="utf8")
    assert "title: 음원 분리" in (target / "video/split/meta.yaml").read_text(encoding="utf8")
    assert '.omm/pipeline/' in pipeline.sync(spec)
    docs = pipeline.architecture.read_existing(tree)["nodes"]
    assert [d["title"] for d in docs if d["path"] == "pipeline/video/split"] == ["음원 분리"]
    copied = tree / '.omm/pipeline/video/description.md'
    assert copied.read_bytes() == (target / 'video/description.md').read_bytes()
    copied.write_text('owner', encoding='utf8')
    assert not pipeline.sync(spec) and copied.read_text(encoding='utf8') == 'owner'
    assert pipeline.bound(spec, head, plan)["chapters"][1]["title"] == "음원 분리"
    for bad in ("end", "bad_id", "subgraph"):
        with pytest.raises(ValueError):
            pipeline.validate([dict(rows[0], id=bad)], plan)


def test_commands_require_a_checked_plan(plan_only):  # noqa: F811
    path, plan, spec = plan_only
    plan["chapters"] = [dict(id="total", title="합계 확인", episode="total", owns=["app.py"],
                             stage_command="run", cache_key_inputs=["version-1"])]
    with pytest.raises(ValueError, match="stage_command"):
        measure.checked(plan, spec, path)
    plan["chapters"][0].update(stage_command=plan["measure"]["command"])
    assert measure.checked(plan, spec, path)["chapters"][0]["id"] == "total"


def test_explicit_binding_and_isolated_verdict():
    plan = example("read", "split", "mix")
    row = plan["chapters"][1]
    row["task_patterns"] = ["video:separating", "stage:separate_*"]
    rows = engine.derive_chapters(plan, {})
    for task in ("video:separating", "stage:separate_tiger"):
        assert engine.analyze_chapters(rows, plan, dict(tasks=[dict(id=task, state="failed")]))["root_cause"] == "split"
    rows[2].update(parent="split", task_patterns=["stage:separate_tiger"])
    failed = dict(tasks=[dict(id="stage:separate_tiger", state="failed")])
    assert engine.analyze_chapters(rows, plan, failed)["root_cause"] == "mix"
    record = {}
    cache.narrow(plan, record, {"target": dict(row, stage_command="run {out}")}, True)
    record.update(status="stage", episodes=[dict(id="main", ok=True)], metrics=[dict(id="split_ok", ok=True)])
    stages = engine.analyze_chapters(rows, plan, record)["chapters"]
    assert [s["state"] for s in stages] == ["resolved", "resolved", "pending"]
    record.update(episodes=[dict(id="main", ok=False)], code=1, stage_passed=False)
    assert engine.analyze_chapters(rows, plan, record)["root_cause"] == "split"


def test_stage_handoff_content_and_invalidation(tmp_path):
    plan = example("parse", "render")
    plan["inputs"] = [dict(env="SOURCE", kind="text")]
    files = {"parse/a": "abc", "render/b": "def"}
    for row in plan["chapters"]:
        row.update(stage_command="measure {out}", cache_key_inputs=["SOURCE"])
    keys = cache.keys(files, plan, {}, {"SOURCE": "one"})
    assert len(keys) == 2
    assert cache.keys(files, plan, {}, {"SOURCE": "two"})["parse"] != keys["parse"]
    assert cache.keys({**files, "parse/a": "new"}, plan, {}, {"SOURCE": "one"})["render"] != keys["render"]
    changed = cache.keys({**files, "render/b": "new"}, plan, {}, {"SOURCE": "one"})
    assert changed["parse"] == keys["parse"] and changed["render"] != keys["render"]
    path = tmp_path / "stages/parse/intermediate"
    path.mkdir(parents=True)
    (path / "data").write_bytes(b"real")
    (tmp_path / "chapters.json").write_text('{"chapters":[{"id":"parse","ok":true}]}', encoding="utf8")
    state = cache.prepare(plan, tmp_path, keys, None)
    (tmp_path / "report.json").write_text('{"metrics":{"parse_ok":true},"error":"bad"}', encoding="utf8")
    assert measure.report_of(tmp_path, plan, {}) == {"error": "bad"}
    (tmp_path / "report.json").unlink()
    valid = dict(metrics=[dict(id="parse_ok", ok=True)])
    def save(report, cut=None, code=0, tasks=()):
        cache.save(state, tmp_path, "main", threading.Event(), report, cut=cut, code=code, tasks=tasks)
    for bad in ({}, {"metrics": []}, dict(valid, error="bad"), dict(valid, input_error={}),
                dict(metrics=[dict(id="parse_ok", ok=False)])):
        save(bad)
    save(valid, cut="interrupted")
    save(valid, code=1)
    save(valid, tasks=[dict(id="setup", state="failed")])
    assert not (state["root"] / keys["parse"]).exists()
    folder = state["root"] / keys["parse"]
    halt = threading.Event()
    for approved in (False, True):
        episode = dict(ok=True)
        with cache.pending(state, episode, halt, episodic=True) as pending:
            cache.save(pending, tmp_path, "main", halt, valid, cut=None, code=0, tasks=[])
            assert not folder.exists()
            episode["ok"] = approved
        assert folder.exists() == approved
    assert cache.cached(folder, keys["parse"])
    extra = folder / "intermediate/extra"
    extra.write_bytes(b"unexpected")
    assert not cache.cached(folder, keys["parse"])
    extra.unlink()
    (folder / "intermediate/data").write_bytes(b"corrupt")
    assert not cache.cached(folder, keys["parse"])
    cache.prepare(plan, tmp_path, changed, None)
    assert folder.exists()
    cache.prepare(plan, tmp_path, cache.keys(files, plan, {}, {"SOURCE": "new"}), None)
    assert not folder.exists()


def test_stage_route_rechecks_idle_and_build(api, monkeypatch):  # noqa: F811
    client, _, spec, plan = api
    spec["oneshot"].update(stage="measure")
    spec["oneshot"]["measures"][0].update(status="failed")
    plan["chapters"][0].update(stage_command="run {out}")
    monkeypatch.setattr(measure.oneshot_spec, "supported", lambda *a: None)
    monkeypatch.setattr(measure.oneshot_spec, "view", lambda *a: {})
    monkeypatch.setattr(measure, "planned", lambda *a: plan)
    sent = []
    monkeypatch.setattr(measure, "launch", lambda *a, chapter_id: sent.append(chapter_id))
    body = dict(head="abc", chapter_id="parse")
    assert client.post(BASE + "/test", json=body).is_success and sent == ["parse"]
    assert client.post(BASE + "/test", json=dict(head="old")).status_code == 409
    monkeypatch.setattr(measure, "repair", lambda repo, fields, fix: lambda: sent.append(fix))
    assert client.post(BASE + "/test", json=dict(head="abc")).is_success and sent[-1] == "plan"
    spec["oneshot"]["working"] = "measure"
    assert client.post(BASE + "/test", json=body).status_code == 409


def test_codex_reads_only_sources_in_an_archived_build(tmp_path):
    repo, extracted = tmp_path / "repo", tmp_path / "snapshot"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "hello.py").write_text("pipeline_sample", encoding="utf8")
    subprocess.run(["git", "add", "hello.py"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "snapshot"], cwd=repo, check=True)
    oneshot_front.unpacked(repo, extracted, "HEAD", include=lambda p: not read_tools.private(p))
    assert not (extracted / ".git").exists()
    (extracted / ".env").write_text("private", encoding="utf8")
    chat = ChatSession(extracted, model="codex:test", tools="Read,Glob,Grep")
    for tool, args, expected in [("repo_read", {"path": "hello.py"}, "pipeline_sample"),
                                 ("repo_glob", {"pattern": "*"}, "hello.py"),
                                 ("repo_grep", {"text": "pipeline_sample"}, "hello.py")]:
        item, ok = read_tools.dynamic(chat, tool, args)
        assert ok and expected in item["text"] and ".env" not in item["text"]
    assert not read_tools.dynamic(chat, "repo_read", {"path": ".env"})[1]
    assert not read_tools.dynamic(chat, "repo_read", {"path": str(repo / "hello.py")})[1]
    (repo / "draft").write_text("untracked", encoding="utf8")
    tracked = ChatSession(repo, model="codex:test", tools="Read")
    assert not read_tools.dynamic(tracked, "repo_read", {"path": "draft"})[1]


def test_stage_cache_uses_only_public_values_and_tracks_contracts():
    plan = example("parse", "render")
    plan.update(inputs=[dict(env="TOKEN", kind="secret")])
    files = {"parse/a": "abc", "render/b": "def"}
    for row in plan["chapters"]:
        row.update(stage_command="run {out}", cache_key_inputs=["TOKEN", "version1"])
    def keys(token="secret", revision=1):
        return cache.keys(files, plan, {"smoke_revision": revision}, {"TOKEN": token})
    first = keys()
    assert keys("changed") == first and keys(revision=2) != first
    assert cache.keys(files, plan, {"smoke_revision": 1, "ai_eval": "off"}, {}) != first
    for change in (dict(serve={"command": "start"}), dict(app={"run": {"args": ["a"]}})):
        plan.update(change)
        assert first["parse"] != keys()["parse"]
        first = keys()
    plan["episodes"][0]["evaluation"] = {"target": "text"}
    assert keys()["parse"] != first["parse"]
    first = keys()
    plan["metrics"][0]["pass"] = {"op": ">", "value": 2}
    assert all(keys()[k] != v for k, v in first.items())


def test_child_progress_and_auxiliary_tasks():
    plan = video()
    tasks = [dict(id="video:receiving", state="done"), dict(id="video:separating", state="running"),
             dict(id="stage:separate_tiger", state="done"), dict(id="stage:separate_bsrnn", state="running"),
             dict(id="setup:heartbeat", state="running")]
    def run():
        record = dict(tasks=tasks)
        return engine.analyze_chapters(engine.derive_chapters(plan, {}, record), plan, record)
    assert [r["state"] for r in run()["chapters"]] == ["resolved", "running", "resolved", "running", "pending"]
    tasks[1]["state"] = tasks[3]["state"] = "failed"
    assert run()["root_cause"] == "separate-bsrnn"


def test_generation_failure_retries_on_model_change_or_cooldown(tmp_path, monkeypatch):
    monkeypatch.setattr(specs, "SPECS", tmp_path)
    settings = dict(omm_model="first", omm_effort="")
    monkeypatch.setattr(pipeline.architecture, "settings", lambda: settings)
    spec = dict(worktree=str(tmp_path), repo="demo", oneshot={})
    head = "a"*40
    errors, done = [], threading.Event()
    def fail(*args):
        raise ValueError("temporary outage")
    def log(context, error, **kw):
        errors.append(str(error))
        done.set()
    monkeypatch.setattr(pipeline, "generate", fail)
    monkeypatch.setattr(pipeline.errorlog, "record", log)
    assert pipeline.ensure(spec, head, dict(display_only=True)) == "fallback"
    for i in range(3):
        done.clear()
        assert pipeline.ensure(spec, head, video()) == "generating"
        assert done.wait(5) and errors[-1] == "temporary outage"
        assert pipeline.ensure(spec, head, video()) == "failed"
        if not i:
            settings["omm_model"] = "second"
        else:
            target = pipeline.snapshot(spec, head)
            with pipeline.lock:
                state, model, _ = pipeline.states[target]
                pipeline.states[target] = (state, model, 0)
    assert len(errors) == 3
    assert not pipeline.snapshot(spec, head).exists()


@pytest.mark.parametrize("status", ["failed", "episodes", "input", "stale"])
@pytest.mark.parametrize("prior", ["passed", "approved", "failed"])
def test_manual_result_cannot_change_regular_verdict(api, monkeypatch, status, prior):  # noqa: F811
    _, folder, spec, plan = api
    o = spec["oneshot"]
    last = o["measures"][-1]
    last.update(mode="auto", status="failed" if prior == "failed" else "passed", ts=20,
                metrics=[dict(id="parse_ok", ok=True), dict(id="summarize_ok", ok=True)])
    if prior == "approved":
        o["measures"].insert(0, dict(n=1, ts=10, head="old", status="owner", owner=dict(approve=True)))
    o.update(stage="measure", episode_from="main")
    plan["episodes"][0]["minutes"] = 10
    for m in plan["metrics"]:
        m["cost_tier"] = "free"
    store = SimpleNamespace(get=lambda: o, folder=folder.parent.parent)
    monkeypatch.setattr(measure.oneshot_spec, "saved", lambda repo, oneshot: o.update(oneshot) or spec)
    monkeypatch.setattr(measure.oneshot_spec, "store", lambda repo: store)
    monkeypatch.setattr(measure.oneshot_build, "build_text", lambda spec: "build")
    monkeypatch.setattr(measure, "planned", lambda *args: plan)
    def evidence():
        return (measure.next_mode(o), measure.measured(o, "abc"), measure.ready_for_review(o),
                measure.fixing(spec), oneshot_eval_view.tracks(o, plan, None))
    before = evidence()
    o.update(working="measure")
    test = dict(n=3, manual=True, chapter_id="parse", status=status, head="abc", ts=30,
                metrics=[dict(id="parse_ok", ok=False)], episodes=[dict(id="main", ok=False)])
    if status == "input":
        test.update(input_error=dict(input="source", why="missing"))
    assert measure.result("demo", store, test) is None
    assert o["stage_tests"][-1]["stage_passed"] == (status == "episodes")
    assert not o["working"] and not o.get("stopped") and o["episode_from"] == "main"
    assert o["measures"][-1] == last and evidence() == before
    if prior == "passed":
        measure.retire(spec, "input changed")
        assert o["measures"][-1]["status"] == "stale" and test["status"] == status
    if prior == "failed":
        repairs = []
        monkeypatch.setattr(measure.oneshot_spec, "supported", lambda *a: None)
        monkeypatch.setattr(measure.oneshot_spec, "view", lambda spec: spec)
        monkeypatch.setattr(measure.oneshot, "diverted", lambda *a: False)
        monkeypatch.setattr(measure, "repair", lambda repo, fields: repairs.append(fields))
        measure.start("demo", measure.Start(head="abc", n=2))
        assert repairs == [{"measure_fails": 0}]
        last.update(error="failed", metrics=[dict(id="parse_ok", ok=False)])
        o["built_head"] = "new"
        assert measure.repair_target(spec, store.folder) == "parse"


def test_manual_cache_miss_restores_stop_and_cannot_pin_future_run(api, monkeypatch):  # noqa: F811
    client, folder, spec, plan = api
    o = spec["oneshot"]
    o.update(working="measure")
    record = dict(n=3, head="abc", mode="auto", manual=True, chapter_id="parse")
    monkeypatch.setitem(chapters.RUNNING, "demo", record)
    assert client.get(BASE + "?run_n=3").json()["run_n"] is None
    assert client.post(BASE + "/pin-cause", json=dict(run_n=3, chapter_id="parse")).status_code == 422
    store = SimpleNamespace(get=lambda: o, folder=folder.parent.parent)
    monkeypatch.setitem(measure.HALTS, "demo", SimpleNamespace(previous_stop="waiting for input"))
    monkeypatch.setattr(measure.oneshot_spec, "saved", lambda repo, oneshot: o.update(oneshot))
    assert measure.prepare_stages(spec, store.folder, store, {}, plan, record, "parse") is None
    assert o["stopped"] == "waiting for input" and not o["working"]
    assert o["stage_tests"][-1]["status"] == "failed" and o["measures"][-1]["n"] == 2
