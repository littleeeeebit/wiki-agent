"""Offline pre-measurement admission, execution, keeping and review on a temporary Git HEAD."""

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import gpu_profile

from main import (oneshot, oneshot_budget, oneshot_kept, oneshot_measure as measure, oneshot_needs as needs,
                  oneshot_pre_measure as pre, oneshot_review, oneshot_sheet, oneshot_slice, oneshot_spec, specs)
from oneshot_fixtures import git, o, spec, write
from test_main import client, no_machine_settings  # noqa: F401
from test_oneshot_build import measure_plan
from test_oneshot_spec import DESIGN, REQS, world  # noqa: F401

URL = "/api/oneshot/spec/budget/pre-measure"
KEYS = {"OPENAI_API_KEY": "test-openai-secret", "GEMINI_API_KEY": "test-gemini-secret"}
ENTRY = dict(id="M8", what="검색 평가", command="python score.py {out}", env=list(KEYS), minutes=2,
             calls=["X10"], requirements=["R29"], artifacts=[
                 dict(id="golden-dataset", kind="jsonl", path="data/golden.jsonl"),
                 dict(id="eval-report", kind="json", path="eval.json", required=True)])
SCRIPT = '''import json, os, sys
from pathlib import Path
out = Path(sys.argv[1])
a, b = os.environ["OPENAI_API_KEY"], os.environ["GEMINI_API_KEY"]
assert a == "test-openai-secret" and b == "test-gemini-secret"
assert not set(os.environ) & set("GOOGLE_API_KEY OTHER_KEY FROM_DOTENV ONESHOT_MEASURE ONESHOT_EPISODE ONESHOT_DEV_UI ONESHOT_FEEDBACK_TOKEN".split())
assert out.name == ".raw"
print(a, b)
(out / "data").mkdir()
(out / "data/golden.jsonl").write_text(json.dumps({"q":a}) + "\\n" + json.dumps({"answer":b}), encoding="utf-8")
(out / "eval.json").write_text(json.dumps({a:b}), encoding="utf-8")
(out / "report.json").write_text(json.dumps(dict(ok=True, dataset_version="r29-v1",
    summary="evaluated " + a + " " + str(out), metrics={"score":0.9, "detail":b, "file":"C:/private/eval"})), encoding="utf-8")
'''


def declared():
    plan = measure_plan(8123)
    ids = ["core", "portal_sync", "langfuse"]
    plan["episodes"] = [dict(id=k, what=k, metrics=[k], minutes=1) for k in ids]
    plan["metrics"] = [dict(plan["metrics"][0], id=k) for k in ids]
    plan["excluded_calls"] = [dict(call="X10", basis=["R29"], why="별도 평가", checked_by="M8")]
    plan["pre_measure"] = [ENTRY.copy()]
    return plan


@pytest.fixture
def candidate(world, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("ONESHOT_RUNTIME_ROOT", str(tmp_path / "runtime"))
    monkeypatch.setenv("ONESHOT_SHARED_RUNTIME", "host-only")
    keys = {needs.name("budget", k): v for k, v in dict(KEYS, OTHER_KEY="unused-project-secret").items()}
    monkeypatch.setattr(pre.release, "secret_read", keys.get)
    monkeypatch.setattr(pre.release, "secret_write", keys.__setitem__)
    monkeypatch.setattr(needs, "kept", lambda repo: [])
    monkeypatch.setattr(needs, "CHANGES", {})
    monkeypatch.setattr(pre.disk_guard, "shared_cache_roots", lambda: [])
    for k in [*KEYS, "GOOGLE_API_KEY", "OTHER_KEY", "FROM_DOTENV", "ONESHOT_MEASURE", "ONESHOT_EPISODE", *oneshot_kept.DEV_ENV]:
        monkeypatch.setenv(k, "host-only")
    design = oneshot_sheet.parsed(DESIGN)
    design["outside"] = [dict(id="X10", target="judge", does="평가", failure="중단", depends_on=["R29"],
                              needs=[dict(id=f"N{i}", kind="secret", what=k, env=k)
                                     for i, k in enumerate([*KEYS, "OTHER_KEY"], 8)])]
    write(world, ".wiki/measure.json", json.dumps(declared()))
    write(world, "score.py", SCRIPT)
    write(world, ".env", "FROM_DOTENV=host-only")
    git(world, "add", "-A")
    git(world, "commit", "-m", "candidate")
    head = git(world, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", requirements=[*REQS, dict(REQS[0], id="R29")],
                       oneshot=dict(stage="measure", built_head=head, design=design, pr1=dict(head=head, number=1),
                                    measures=[dict(n=1, head=head, status="owner", mode="owner", metrics=[])]))
    oneshot_spec.saved("budget", oneshot={"budget": oneshot_budget.approve_for_test(spec(), declared())})
    return keys


def start():
    return client().post(URL + "/start", json=dict(id="M8", head=o()["built_head"]))


def finish():
    store = oneshot_spec.store("budget")
    worker = oneshot._workers[store.key]
    worker.join(30)
    assert not worker.is_alive()
    run = store.get()["pre_measures"][-1]
    folder = store.folder / "pre-measure" / str(run["n"])
    assert not (folder / ".raw").exists()
    assert {"pre-measure.log", "pre-measure.log.times", "report.json", "manifest.json"} <= {p.name for p in folder.iterdir()}
    assert json.loads((folder / "manifest.json").read_text(encoding="utf-8")) == run
    for path in folder.rglob("*"):
        if path.is_file():
            assert not any(v in path.read_text(encoding="utf-8") for v in KEYS.values())
    return run, folder


def test_r29_separate_from_episodes_and_validated(candidate):
    plan = declared()
    tree = Path(spec()["worktree"])
    checked = measure.checked(plan, spec(), tree)
    assert checked["excluded_calls"] == plan["excluded_calls"]
    assert [e["id"] for e in checked["episodes"]] == ["core", "portal_sync", "langfuse"]
    assert checked["measure"] == plan["measure"] and checked["smoke"]["input"] == plan["smoke"]["input"]
    assert "resources" not in checked["pre_measure"][0]   # an older plan needs no declaration and stays valid
    merged = measure.checked(dict(plan, resources={"ram_gb": 12, "compute": "none"},
                                  pre_measure=[dict(ENTRY, resources={"vram_peak_gb": 2})]), spec(), tree)
    assert merged["pre_measure"][0]["resources"] == {"ram_gb": 12, "vram_peak_gb": 2, "compute": "none"}
    for change in [dict(command="python score.py"), dict(command="python score.py {out} && echo x"),
                   dict(env=["FROM_DOTENV"]), dict(env=["BUDGET_URL"]), dict(requirements=["R100"]),
                   dict(calls=["X11"]), dict(artifacts=[]), dict(minutes=True), dict(resources={"ram_gb": -1}),
                   dict(resources={"compute": "sometimes"}), dict(resources={"ram_peak_gb": float("inf")}),
                   *[dict(artifacts=[dict(id="file", kind="txt", path=p)]) for p in ("../x", "/x", "C:/x", "a\\x", "x:stream")]]:
        with pytest.raises(ValueError):
            measure.checked(dict(plan, pre_measure=[dict(ENTRY, **change)]), spec(), tree)
    for key in ("WIKI_AGENT_ROLE", "PATH", "ONESHOT_DEV_UI", "PLAN_KEY"):
        source = dict(plan, inputs=[dict(plan["inputs"][0], kind="secret", env=key)], pre_measure=[dict(ENTRY, env=[key])])
        if key == "PLAN_KEY":
            assert measure.checked(source, spec(), tree)["pre_measure"][0]["env"] == [key]
        else:
            with pytest.raises(ValueError):
                measure.checked(source, spec(), tree)


@pytest.fixture
def book_plan():
    plan = declared()
    plan["metrics"][0].update(id="book_metadata_filled", calls=["X1", "X3"])
    plan["episodes"][0]["metrics"] = ["book_metadata_filled"]
    plan["metrics"][1].update(requirements=["R2"], calls=["X2", "X4", "X5"])
    plan["metrics"][2].update(requirements=["R2"], calls=["X6", "X7", "X8"])
    plan["excluded_calls"][0].update(basis=["R29", "A1"], checked_by="rag-evaluation")
    plan["pre_measure"][0]["id"] = "rag-evaluation"
    calls = [dict(id=x, depends_on=[m["requirements"][0], "A1"]) for m in plan["metrics"] for x in m["calls"]]
    calls.append(dict(id="X10", depends_on=["R29", "A1"],
                      needs=[dict(id=f"N{i}", kind="secret", env=k) for i, k in enumerate(KEYS, 8)]))
    design = dict(modules=[dict(id="M1", calls=[], depends_on=["R1"]),
                           dict(id="M8", calls=["X10"], depends_on=["R2", "R29"])],
                  outside=calls, assumptions=[dict(id="A1", depends_on=["R29"])],
                  tests=[dict(id="T8", depends_on=["M8"], test_name="test_rag",
                              after_measure=dict(episode="later", classname="rag", file="test_rag.py"))])
    first = dict(id="S1", branch="oneshot-initial-s1", status="measure", stage="measure", modules=["M1"],
                 requirements=["R1"], verify=dict(measure=["R1"], smoke=["total"]))
    later = dict(id="S10", status="queued", modules=["M8"], requirements=["R2", "R29"], tests=["T8"])
    run = dict(design=design, active_slice="S1", slices=[first, later], rescue=dict(from_head="checkpoint"))
    return plan, dict(requirements=[dict(id=r) for r in ["R1", "R2", "R29"]], oneshot=run)


def test_rescued_book_plan_keeps_full_membership_and_requires_only_s1(book_plan, tmp_path):
    plan, raw = book_plan
    checked = measure.checked(plan, raw, tmp_path)
    assert [m["calls"] for m in checked["metrics"]] == [m["calls"] for m in plan["metrics"]]
    assert checked["excluded_calls"] == plan["excluded_calls"]
    assert checked["pre_measure"][0]["env"] == list(KEYS)
    # Queued calls need no coverage yet, even when the plan includes their evaluation.
    local = dict(plan, metrics=plan["metrics"][:1], episodes=plan["episodes"][:1], excluded_calls=[])
    assert measure.checked(local, raw, tmp_path)["pre_measure"][0]["calls"] == ["X10"]
    with pytest.raises(ValueError, match="verify.measure"):
        measure.checked(dict(local, metrics=[dict(local["metrics"][0], requirements=["R2"])]), raw, tmp_path)
    oneshot_slice.current(raw)["verify"]["smoke"] = ["missing"]
    with pytest.raises(ValueError, match="verify.smoke"):
        measure.checked(plan, raw, tmp_path)


@pytest.mark.parametrize("rescued", [False, True])
def test_book_slice_refuses_unknown_ids_and_missing_required_calls(book_plan, tmp_path, rescued):
    plan, raw = book_plan
    if not rescued:
        del raw["oneshot"]["rescue"]
    metric = plan["metrics"][0]
    local = dict(plan, metrics=[metric], episodes=plan["episodes"][:1], excluded_calls=[], pre_measure=[])
    omitted = dict(local, metrics=[dict(metric, calls=["X1"])])
    exclusion = dict(call="X3", basis=["R1"], why="Separate check", checked_by="Contract test")
    assert measure.checked(dict(omitted, excluded_calls=[exclusion]), raw, tmp_path)["excluded_calls"] == [exclusion]
    with pytest.raises(ValueError, match="X3"):
        measure.checked(omitted, raw, tmp_path)
    for change, reason in [(dict(calls=["X1", "X3", "X99"]), "calls"),
                           (dict(requirements=["R99"]), "requirements")]:
        with pytest.raises(ValueError, match=reason):
            measure.checked(dict(local, metrics=[dict(metric, **change)]), raw, tmp_path)
    if not rescued:
        with pytest.raises(ValueError, match="requirements"):
            measure.checked(plan, raw, tmp_path)
        with pytest.raises(ValueError, match="calls"):
            measure.checked(dict(local, metrics=[dict(metric, calls=["X1", "X3", "X10"])]), raw, tmp_path)
        with pytest.raises(ValueError, match="excluded_calls"):
            measure.checked(dict(local, excluded_calls=plan["excluded_calls"]), raw, tmp_path)
        with pytest.raises(ValueError, match="pre_measure.env"):
            measure.checked(dict(local, pre_measure=plan["pre_measure"]), raw, tmp_path)


def test_rescued_s1_review_requires_its_own_evaluation_of_the_checkpoint(candidate, book_plan, monkeypatch):
    plan, raw = book_plan
    tree = Path(spec()["worktree"])
    write(tree, ".wiki/measure.json", json.dumps(plan))
    git(tree, "commit", "-am", "Book evaluation")
    head = git(tree, "rev-parse", "HEAD")
    first = oneshot_slice.current(raw)
    first.update(head=head, worktree=str(tree), measures=[dict(o()["measures"][0], head=head)])
    oneshot_spec.saved("budget", **raw)
    with oneshot_slice.at("S1"):
        oneshot_spec.saved("budget", oneshot={"budget": oneshot_budget.approve_for_test(oneshot_spec.spec_of("budget"), plan)})
    monkeypatch.setattr(oneshot_spec, "view", lambda spec: {})  # The fixture omits the design sheet's display fields.
    decision = measure.Decision(head=head, approve=True, n=1)
    with pytest.raises(HTTPException, match="rag-evaluation"):
        measure.decide("budget", decision)
    response = client().post(URL + "/start", json=dict(id="rag-evaluation", head=head))
    assert response.is_success, response.text
    with oneshot_slice.at("S1"):
        run, _ = finish()
        assert run["status"] == "passed" and run["head"] == head
    reviewed = []
    monkeypatch.setattr(measure, "commented", lambda *_: "")
    monkeypatch.setattr(oneshot_review, "begin", oneshot_review.review)
    monkeypatch.setattr(oneshot_review, "verdict", lambda store, spec, tree: reviewed.append(store.get()["stage"]))
    measure.decide("budget", decision)
    assert reviewed == ["review"] and o()["slices"][1]["status"] == "queued"


def test_active_slice_owns_the_run_and_key_rotation(candidate):
    head = o()["built_head"]
    lane = dict(id="S1", title="첫 조각", head=head, worktree=spec()["worktree"], stage="measure", modules=["P1"],
                requirements=["R1", "R29"], verify={"measure": ["R1"]}, status="measure")
    oneshot_spec.saved("budget", oneshot={"active_slice": "S1", "slices": [lane]})
    with oneshot_slice.at("S1"):
        oneshot_spec.saved("budget", oneshot={"budget": oneshot_budget.approve_for_test(oneshot_spec.spec_of("budget"), declared())})
    assert client().post(URL + "/start", json=dict(id="M8", head="old")).status_code == 409
    response = start()
    assert response.is_success, response.text
    with oneshot_slice.at("S1"):
        run, _ = finish()
        assert run["status"] == "passed"
        assert oneshot_spec.store("budget").folder == oneshot_spec.existing_folder(spec())
    assert client().get(URL + "/1/artifacts/golden-dataset").is_success
    needs.stored("budget", "OPENAI_API_KEY", "rotated")
    assert o()["slices"][0]["pre_measures"][0]["status"] == "stale" and "pre_measures" not in o()


def test_missing_credentials_cannot_use_host_or_launch(candidate):
    candidate.clear()
    answer = start()
    assert answer.status_code == 409 and all(k in answer.text for k in KEYS)
    assert not o().get("pre_measures") and not o().get("measure_fails") and not o().get("working")
    assert oneshot_kept.shown(spec())["measure"]["pre_measure"][0]["missing"] == list(KEYS)


def test_repaired_build_needs_new_evidence_even_after_owner_approval(candidate, monkeypatch):
    old = dict(head="prior", status="owner", owner={"approve": True}, n=1)
    oneshot_spec.saved("budget", oneshot={"measures": [old], "pre_measures": [
        dict(id="M8", status="passed", head="prior", n=1)]})
    record = dict(n=2, head=o()["built_head"], mode="auto", status="passed")
    assert measure.result("budget", oneshot_spec.store("budget"), record) is None
    assert o()["stage"] == "measure" and "M8" in o()["stopped"]["detail"]
    with pytest.raises(HTTPException, match="M8"):
        measure.start("budget", measure.Start(head=record["head"], n=2))
    reviewed = []
    monkeypatch.setattr(oneshot_review, "begin", lambda repo: reviewed.append(repo))
    assert start().is_success
    assert finish()[0]["status"] == "passed"
    assert reviewed == ["budget"] and o()["stage"] == "review"
    measure.continue_review("budget")
    assert reviewed == ["budget"]


def test_real_script_isolation_preservation_and_review(candidate, monkeypatch):
    head = o()["built_head"]
    decision = measure.Decision(head=head, approve=True, n=1)
    with pytest.raises(HTTPException, match="M8"):
        measure.decide("budget", decision)
    oneshot_review.review("budget")
    assert o()["stage"] == "measure" and "M8" in o()["stopped"]["detail"]
    response = start()
    assert response.is_success, response.text
    run, folder = finish()
    assert run["status"] == "passed", (run, (folder / "pre-measure.log").read_text(encoding="utf-8"))
    assert run["env_names"] == list(KEYS) and run["calls"] == ["X10"] and run["requirements"] == ["R29"]
    assert len(run["artifacts"]) == 2 and (folder / "pre-measure.log.times").stat().st_size
    assert "OPENAI_API_KEY" in (folder / "pre-measure.log").read_text(encoding="utf-8")
    shown = json.dumps(oneshot_kept.shown(spec())["measure"]["pre_measure"])
    assert not o()["stopped"]
    assert "r29-v1" in shown and ".raw" not in shown and "private" not in shown and not any(v in shown for v in KEYS.values())
    for item in run["artifacts"]:
        response = client().get(f"{URL}/1/artifacts/{item['id']}")
        assert response.is_success and len(response.content) == item["bytes"]
        assert hashlib.sha256(response.content).hexdigest() == item["sha256"]
        assert all(json.loads(line) for line in response.text.splitlines())
    assert client().get(URL + "/1/artifacts/unknown").status_code == 404
    for file in (folder / "files/eval.json", folder / "report.json"):
        data = file.read_bytes()
        file.write_bytes(b"{}")
        with pytest.raises(HTTPException, match="M8"):
            measure.decide("budget", decision)
        file.write_bytes(data)
    with monkeypatch.context() as refused:
        def deny(*args):
            raise OSError("locked")

        refused.setattr(pre.release, "secret_write", deny)
        with pytest.raises(HTTPException):
            needs.stored("budget", "OPENAI_API_KEY", "replacement")
        assert o()["pre_measures"] == [run] and o()["measures"][-1]["status"] == "owner"
    posts = []
    original = specs.sh

    def github(cmd, *a, **kw):
        if cmd[0] != "gh":
            return original(cmd, *a, **kw)
        if cmd[2] == "comment":
            posts.append(Path(cmd[-1]).read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=0, stdout=head)

    monkeypatch.setattr(specs, "sh", github)
    monkeypatch.setattr(oneshot_review, "begin", lambda repo: None)
    measure.decide("budget", decision)
    assert o()["stage"] == "review"
    for text in (posts[0], oneshot_kept.measured_text(o(), head)):
        assert all(x in text for x in ("evaluated", "r29-v1", "0.9", item["sha256"]))
        assert not any(v in text for v in KEYS.values())
    needs.stored("budget", "OTHER_KEY", "unrelated")
    assert o()["pre_measures"][0]["status"] == "passed"
    needs.stored("budget", "GEMINI_API_KEY", "rotated")
    assert o()["pre_measures"][0]["status"] == "stale"
    oneshot_review.review("budget")
    assert o()["stage"] == "measure"


@pytest.mark.parametrize("previous", [None, {"reason": "measure", "state": "measure", "detail": "other"}])
def test_pre_measure_queue_failure_preserves_the_masked_host_stop(candidate, monkeypatch, previous):
    def denied(*args, **kwargs):
        raise pre.gpu_queue.QueueError("denied " + KEYS["OPENAI_API_KEY"])

    launch = pre.gpu_queue.launched
    oneshot_spec.saved("budget", oneshot={"stopped": previous})
    monkeypatch.setattr(pre.gpu_queue, "launched", denied)
    assert start().status_code == 200
    store = oneshot_spec.store("budget")
    oneshot._workers[store.key].join(30)
    record = store.get()["pre_measures"][-1]
    assert record["status"] == "stopped" and record["source"] == "gpu_queue"
    assert "denied" in record["error"] and KEYS["OPENAI_API_KEY"] not in record["error"]

    def unavailable(*folders):
        raise PermissionError()

    monkeypatch.setattr(pre.gpu_queue, "check_storage", unavailable)
    assert start().status_code == 409 and store.get()["pre_measures"][-1] == record
    if previous:
        assert store.get()["stopped"] == previous
    logged, continued = [], []
    monkeypatch.setattr(pre.gpu_queue, "check_storage", lambda *folders: None)
    monkeypatch.setattr(pre.gpu_queue, "launched", launch)
    monkeypatch.setattr(gpu_profile.Watch, "confirm", denied)
    monkeypatch.setattr(pre.errorlog, "record", lambda name, exc, **kw: logged.append(str(exc)))
    monkeypatch.setattr(pre, "continue_review", continued.append)
    assert start().is_success
    retried, _ = finish()
    assert retried["status"] == "passed" and store.get()["stopped"] == previous
    assert logged and KEYS["OPENAI_API_KEY"] not in logged[0] and continued == ["budget"]


def test_a_pre_measure_run_profiles_its_own_workload(candidate, monkeypatch, tmp_path):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.01)
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: list(roots))
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 3 * 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])
    launched = {}

    def gate(cmd, tree, halt, *, log, env, **kw):
        launched.update(env)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.4)"])
        gpu_profile.root(child.pid)   # the runtime gate reports the process it started, as production does
        write(log.parent, "report.json", json.dumps(dict(ok=True, dataset_version="v1", summary="evaluated")))
        write(log.parent, "data/golden.jsonl", "{}")
        write(log.parent, "eval.json", "{}")
        time.sleep(0.1)
        child.wait(30)
        return 0, "", ""

    monkeypatch.setattr(pre.specs, "gate", gate)
    real_watch, granted = gpu_profile.watch, []

    def watch(*args, **kwargs):
        granted.append(kwargs.get("holder"))
        return real_watch(*args, **kwargs)

    monkeypatch.setattr(gpu_profile, "watch", watch)
    assert start().is_success
    run, _ = finish()
    assert run["status"] == "passed", run.get("error")
    assert granted and hasattr(granted[0], "require_exclusive")   # the live grant, for a downgrade to promote
    files = list(gpu_profile.folder("budget", "pre_measure.M8").glob("*.json"))
    assert len(files) == 1
    profile = json.loads(files[0].read_text(encoding="utf-8"))
    assert profile["repo"] == "budget" and profile["phase"] == "pre_measure.M8"
    assert profile["compute"] == "none" and profile["mismatch"] is None
    assert profile["ram_peak_gb"] == gpu_profile.budget(3.0) and profile["vram_peak_gb"] == 0
    worktree = str(Path(spec()["worktree"]))
    assert profile["fingerprint"] == gpu_profile.fingerprint(
        command=ENTRY["command"], head=o()["built_head"], cwd=worktree, tree=worktree, env=launched,
        tools=gpu_profile.tools(o()))
    assert gpu_profile.request({}, "budget", "pre_measure.M8", profile["fingerprint"]).compute == "none"


@pytest.mark.parametrize("report", [{"ok": False, "error": "X10 평가 실패"},
                                    {"ok": True, "input_error": "평가 입력 없음"}])
def test_a_pre_measure_run_without_a_passing_report_promotes_no_profile(candidate, monkeypatch, tmp_path, report):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.01)
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: list(roots))
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 3 * 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])

    def gate(cmd, tree, halt, *, log, env, **kw):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
        gpu_profile.root(child.pid)
        write(log.parent, "report.json", json.dumps(report))
        write(log.parent, "data/golden.jsonl", "{}")
        write(log.parent, "eval.json", "{}")
        time.sleep(0.1)
        child.wait(30)
        return 0, "", ""

    monkeypatch.setattr(pre.specs, "gate", gate)
    assert start().is_success
    run, _ = finish()
    assert run["status"] == "failed"
    assert list(gpu_profile.folder("budget", "pre_measure.M8").glob("*.json")) == []


def test_report_failure_keeps_exit_and_unverified_files_separate(candidate, monkeypatch):
    def gate(cmd, tree, halt, *, log, env, **kw):
        error = "X10 GENERATE 실패 (SocketTimeoutException) " + env["GEMINI_API_KEY"]
        write(log.parent, "report.json", json.dumps(dict(ok=False, error=error)))
        return 1, "", ""

    monkeypatch.setattr(specs, "gate", gate)
    assert start().is_success
    run, _ = finish()
    assert run["status"] == "failed" and run["exit_code"] == 1
    assert run["error"].startswith("X10 GENERATE 실패 (SocketTimeoutException)")
    assert "필수 파일" not in run["error"]
    assert run["unverified_artifacts"] == ["golden-dataset", "eval-report"]


@pytest.mark.parametrize("failure", ["false", "missing", "link", "json", "jsonl", "utf8", "exit", "timeout", "exception",
                                     "input_error"])
def test_failed_runs_keep_partial_masked_evidence(candidate, monkeypatch, failure, tmp_path):
    def gate(cmd, tree, halt, *, log, env, idle, **kw):
        assert idle == 120 and env.keys() - pre.RUNTIME_ENV == KEYS.keys() | {"ONESHOT_SHARED_RUNTIME"}
        assert env["ONESHOT_SHARED_RUNTIME"] == str(tmp_path / "runtime/budget")
        secret = env["GEMINI_API_KEY"]
        log.write_text(secret, encoding="utf-8")
        raw = log.parent
        report = dict(ok=failure != "false", summary=secret)
        if failure == "input_error":
            report["input_error"] = secret
        write(raw, "report.json", json.dumps(report))
        write(raw, "data/golden.jsonl", json.dumps([secret]) + ("\n{" if failure == "jsonl" else ""))
        if failure == "link":
            try:
                (raw / "eval.json").symlink_to(raw / "report.json")
            except OSError:
                write(raw, "source.json", "{}")
                os.link(raw / "source.json", raw / "eval.json")
        elif failure != "missing":
            (raw / "eval.json").write_bytes({"json": b"{", "utf8": b"\xff"}.get(failure, b"{}"))
        if failure == "exception":
            raise RuntimeError(secret)
        return int(failure == "exit"), "", "timeout" if failure == "timeout" else ""

    monkeypatch.setattr(specs, "gate", gate)
    assert start().is_success
    run, folder = finish()
    assert run["status"] == "failed" and run["error"]
    assert (folder / "files/data/golden.jsonl").exists() == (failure != "jsonl")
    if failure in ("link", "json", "missing", "utf8"):
        assert not (folder / "files/eval.json").exists()
        assert run["error"] == "필수 파일을 확인할 수 없습니다."
        assert run["unverified_artifacts"] == ["eval-report"]
    if failure == "exit":
        assert run["error"] == "명령 종료 코드 1"


@pytest.mark.parametrize("trip, halted, reason", [
    ("disk_floor", True, "디스크 여유 공간이 부족하다"),
    ("amplification", True, "로컬 디스크 쓰기가 과도하다"),
    ("owner_data", True, "주인의 실제 데이터 폴더가 바뀌었다"),
    ("owner_data", False, "주인의 실제 데이터 폴더가 바뀌었다"),
    ("audit", False, "남겨진 임시 파일"),
])
def test_protection_failure_outweighs_halt_and_keeps_masked_reason(candidate, monkeypatch, trip, halted, reason):
    usage = SimpleNamespace(free=100 * 1024**3)
    disk_watch = pre.disk_guard.DiskWatch
    disk = stopped = None

    def watch(*args, **kwargs):
        nonlocal disk
        extra = {"max_local_amplification_bytes": 100} if trip == "amplification" else {}
        disk = disk_watch(*args, **kwargs, disk_usage_fn=lambda path: usage, net_bytes_fn=lambda: 0,
                          orphan_tmp_bytes=10, **extra)
        return disk

    def gate(cmd, tree, halt, *, log, **kw):
        nonlocal stopped
        write(log.parent, "report.json", '{"ok":true}')
        write(log.parent, "data/golden.jsonl", "{}")
        write(log.parent, "eval.json", "{}")
        if trip == "audit":
            write(log.parent, "partial.tmp", "incomplete")
        elif trip == "owner_data" and halted:
            halt.flag()
        elif halted:
            if trip == "amplification":
                write(log.parent, "dup-weights.safetensors", "x" * 200)
            usage.free = 0 if trip == "disk_floor" else 50 * 1024**3
            disk.poll()
        stopped = halt.is_set()
        return (None, "", "stopped") if stopped else (0, "", "")

    monkeypatch.setattr(pre.disk_guard, "DiskWatch", watch)
    if trip == "owner_data":
        changed = dict(state="changed", roots=[], paths=[KEYS["GEMINI_API_KEY"]])
        monkeypatch.setattr(pre.oneshot_owner_data, "measured", lambda tree: SimpleNamespace(close=lambda: changed))
    monkeypatch.setattr(specs, "gate", gate)
    assert start().is_success
    run, folder = finish()
    assert stopped is halted and run["status"] == "failed" and reason in run["error"]
    assert (folder / "files/data/golden.jsonl").is_file()
    if trip == "owner_data":
        assert "GEMINI_API_KEY" in run["error"]
    assert oneshot_kept.shown(spec())["measure"]["pre_measure"][0]["run"] == run


@pytest.mark.parametrize("rotate", [False, True])
def test_stop_or_key_change_supersedes_only_the_active_worker(candidate, monkeypatch, rotate):
    entered, release = threading.Event(), threading.Event()

    def gate(cmd, tree, halt, *, log, **kw):
        entered.set()
        assert release.wait(15)
        if halt.is_set():
            superseded.set()
        return None, "", "stopped"

    superseded = threading.Event()
    monkeypatch.setattr(specs, "gate", gate)
    assert start().is_success and entered.wait(15)
    try:
        assert start().status_code == 409
        if rotate:
            needs.stored("budget", "OPENAI_API_KEY", "replacement")
        else:
            assert client().post(URL + "/stop", json=dict(head="old", n=1)).status_code == 409
            assert client().post(URL + "/stop", json=dict(head=o()["built_head"], n=1)).is_success
    finally:
        release.set()
    run, _ = finish()
    assert superseded.is_set()
    assert run["status"] == ("stale" if rotate else "stopped")


def test_pre_measure_recover_transitions_stuck_running_on_unsliced_and_sliced_runs(candidate):
    store = oneshot_spec.store("budget")
    stuck = dict(n=1, id="M8", head=o()["built_head"], ts=time.time(), status="running",
                 env_names=[], calls=1, requirements=[], artifacts=[])
    store.put(pre_measures=[stuck], working="pre_measure")
    pre.recover_pre_measures("budget", store.get())
    after = store.get()["pre_measures"][0]
    assert after["status"] == "stopped" and "서버 재시작" in after["error"]

    # Also test sliced lane recovery.
    from main import oneshot_slice
    slice_id = "s1"
    lane = {"id": slice_id, "pre_measures": [dict(stuck, status="running")], "working": "pre_measure"}
    store.put(slices=[lane])
    pre.recover_pre_measures("budget", store.get())
    with oneshot_slice.at(slice_id):
        recovered = store.get()["pre_measures"][0]
    assert recovered["status"] == "stopped" and "서버 재시작" in recovered["error"]


def test_pre_measure_canceled_while_queued_never_runs_gate(candidate, monkeypatch, tmp_path):
    halt = pre.Halted()
    halt.flag()
    called = []
    monkeypatch.setattr(pre.specs, "gate", lambda *a, **kw: called.append(1) or (0, "", ""))
    raw = tmp_path / "raw-pre-cancel"
    raw.mkdir(exist_ok=True)
    tree = Path(spec()["worktree"])
    with pytest.raises(ValueError, match="사람이 멈췄다"):
        pre.execute(tree, o(), raw, ENTRY, halt, {}, {}, {}, repo="budget", state_key="budget")
    assert not called

    halt2 = pre.Halted()
    halt2.superseded = lambda: True
    with pytest.raises(ValueError, match="사람이 멈췄다"):
        pre.execute(tree, o(), raw, ENTRY, halt2, {}, {}, {}, repo="budget", state_key="budget")
    assert not called
