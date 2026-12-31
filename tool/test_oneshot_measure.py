"""oneshot step 12: the real measurement between the backend's build and its review.

See `docs/plans/oneshot/12-review-converges-on-measurement.md`. The backend and its measuring script are small
stand-ins the test commits, started for real by the server; GitHub is not reached (`published` is replaced).
"""

import contextlib
import json
import math
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import gpu_profile
import native_process

from main import oneshot_measure as measure, oneshot_measure_plan, oneshot_needs, oneshot_spec, release, specs
from main.oneshot_eval_view import SMOKE_KEYS, evaluation_view
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_build import (APP, build_turns, built_world, check, free_port, git, measure_plan, o,  # noqa: F401
                                prepare_design, report, sheet, spec, to_build, write)
from test_oneshot_spec import DESIGN, PROFILE, REQS, budget_world, world  # noqa: F401 — `world` is a fixture
from http_fixture import serving

APP_ROOT = Path(__file__).resolve().parent.parent
ENV = f"BUDGET_KEY_{os.getpid()}"   # each test process its own Credential Manager entry
SCRIPT = '''import json, os, pathlib, sys

out = pathlib.Path(sys.argv[1])
key = os.environ.get("ENV", "")'''.replace("ENV", ENV) + '''
if not os.environ.get("BUDGET_URL", "").startswith("https://"):
    report = {"input_error": {"input": "M1", "why": "주소가 아니다"}}
elif key.startswith("wrong"):
    report = {"input_error": {"input": "M2", "why": "the service refused key " + key}}
    if pathlib.Path(__file__).with_name("checked.txt").exists():   # what a build turn adds once a check shows it
        report["input_error"]["checked"] = {"how": "서비스에 직접 물었다", "answer": "키 " + key + " 를 모른다고 했다"}
else:
    report = {"metrics": {"total_ok": os.environ.get("BUDGET_URL") == "https://example.test/live"},
              "notes": "키 " + key + " 로 불렀다"}
(out / "clips").mkdir()
(out / "clips" / "sample.wav").write_bytes(b"RIFF")
(out / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
print("used", key)
'''
CHAPTER_REPORT = '''
eid = os.environ["ONESHOT_EPISODE"]
stage = out / "stages" / eid / "intermediate"
stage.mkdir(parents=True, exist_ok=True)
(stage / "sample.json").write_text(json.dumps(eid))
(out / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id=eid, ok=True)])))
'''
SCRIPT += CHAPTER_REPORT
KEY = "sk-measure-" + "7" * 20
WRONG = "wrong-" + "8" * 16   # a key the stand-in's service refuses


def debugging(plan):
    plan["dev_ui"] = dict(mode="route", route="/dev", skeleton={k: "dev-ui:" + k for k in ("stages", "artifacts", "feedback")},
                          lock=dict(feature_id="dev-debug", release_hash_env="ONESHOT_DEV_LOCK_HASH"))
    plan["chapters"] = [dict(id=e["id"], title=e["what"], episode=e["id"], owns=["measure.py"], metrics=e["metrics"],
                             artifacts=[dict(kind="json", path=f"stages/{e['id']}/intermediate/sample.json")])
                        for e in plan["episodes"]]
    return plan


def prepare_plan(plan):
    step = plan["inputs"][0]["guide"][0]
    plan["inputs"].append({"id": "M2", "what": "서비스 키", "kind": "secret", "env": ENV,
                           "guide": [step, step, {**step, "copy": "키"}]})
    plan["clips"] = True
    plan["listen"] = {"silent": "이 대역의 클립은 소리 없는 머리글뿐이다"}   # plan 23: a plan with clips says what is heard
    return debugging(plan)


@pytest.fixture
def plan_only(tmp_path):
    # The plan parser reads a design and commands. No build, port reservation or Git history is needed.
    run = {"intent": {"kind": "webapp"}, "profile": PROFILE, "design": sheet.parsed(DESIGN)}
    return tmp_path, prepare_plan(measure_plan(8123)), {"oneshot": run, "requirements": REQS}


BUILT = pytest.StashKey[tuple[Path, dict, tuple, int]]()


def copy_stages(source, target):
    shutil.copytree(source, target)
    SMOKE_KEYS[target / "smoke"] = deepcopy(SMOKE_KEYS[source / "smoke"])


@pytest.fixture
def at_measure(tmp_path, tmp_path_factory, oneshot_base, request):
    """Build once per worker, then isolate the checked commit and its stage outputs for each test."""
    seed = request.session.stash.get(BUILT, None)
    if seed:
        # A different process can claim the committed port between cases. Rebuild on a fresh one if so.
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", seed[3]))
            except OSError:
                seed = None
    base = (seed[0] / "tree", oneshot_base[1]) if seed else oneshot_base
    with budget_world(tmp_path, base) as tree, build_turns() as sent:
        folder = oneshot_spec.store("budget").folder
        if seed is None:
            prepare_design(tree, 8123)  # The contract tests never start the backend.
            to_build(tree, sent)
            assert git(tree, "rev-parse", "HEAD") == o()["tests_head"] and not specs.dirty(tree)
            port = free_port()
            build_for_measurement(tree, port)
            root = tmp_path_factory.mktemp("built")
            shutil.copytree(tree, root / "tree", ignore=shutil.ignore_patterns("__pycache__"))
            copy_stages(folder, root / "stages")
            request.session.stash[BUILT] = root, spec(), tuple(sent), port
        else:
            root, record, turns, _ = seed
            copy_stages(root / "stages", folder)
            specs.save({**record, "worktree": str(tree)})
            sent.extend(turns)
        assert git(tree, "rev-parse", "HEAD", "HEAD^").splitlines() == [o()["built_head"], o()["tests_head"]]
        assert not specs.dirty(tree)
        pr = {"number": 1, "url": "https://github.test/pull/1", "branch": "b", "base": "main"}
        # Direct measure() calls bypass launch(), which normally replaces the previous run's stop.
        with patch.dict(measure.HALTS, {"budget": measure.Halted()}), \
                patch.object(measure.oneshot_publish, "published", lambda repo: oneshot_spec.saved(repo, oneshot={
                    "pr1": {**pr, "head": o()["built_head"]}})):
            yield tree, sent
        oneshot_needs.stored("budget", ENV, None)


def build_for_measurement(tree, port):
    write(tree, "app.py", APP)
    write(tree, "measure.py", SCRIPT)
    plan = prepare_plan(measure_plan(port))
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    assert check(tree, "만들었다.\n" + report()) is not None and o()["stage"] == "measure"
    oneshot_spec.saved("budget", oneshot={"working": None})


@pytest.mark.parametrize("matches", [True, False])
def test_measurement_only_case_runs_against_the_current_episode_before_approval(built_world, matches, tmp_path, monkeypatch):  # noqa: F811
    from test_oneshot_build import RUNNER, TESTS, told
    tree, _ = built_world
    design = o()["design"]
    test = next(t for t in design["tests"] if t["test_name"] == "test_a_month_lists_its_spendings")
    test["after_measure"] = {"episode": "total", "classname": "test_budget", "file": "test_budget.py"}
    oneshot_spec.saved("budget", oneshot={"design": design})
    body = ('    import json, os, pathlib, pytest, subprocess\n'
            '    if "ONESHOT_EVIDENCE_DIR" not in os.environ: pytest.skip("after total")\n'
            '    assert os.environ["ONESHOT_EPISODE"] == "total"\n'
            '    assert json.loads(os.environ["ONESHOT_CONTRACT_PINS"]) == '
            '[["test_budget", "test_a_month_lists_its_spendings", "test_budget.py"]]\n'
            '    assert os.environ["ONESHOT_EVIDENCE_HEAD"] == subprocess.check_output('
            '["git", "rev-parse", "HEAD"], text=True).strip()\n'
            '    data = pathlib.Path(os.environ["ONESHOT_EVIDENCE_DIR"]) / "report.json"\n'
            '    assert json.loads(data.read_text())["metrics"]["total_ok"]\n'
            f'    assert {matches!r}, "candidate evidence mismatch"\n')
    unrelated = '    import os\n    assert "ONESHOT_EVIDENCE_DIR" not in os.environ, "unrelated case ran"\n'
    tests = TESTS.replace("    from app import add", unrelated + "    from app import add")
    write(tree, "test_budget.py", tests.replace("    from app import month", body + "    from app import month"))
    check(tree, told(command=RUNNER + " -o junit_family=xunit1"))
    assert o()["stage"] == "build"
    write(tree, "app.py", APP)
    write(tree, "measure.py", 'import sys,pathlib\n(pathlib.Path(sys.argv[1]) / "report.json").write_text('
          '\'{"metrics":{"total_ok":true}}\')')
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    check(tree, report())
    assert o()["stage"] == "measure"
    built = o()["built_head"]
    oneshot_spec.saved("budget", oneshot={"working": None, "pr1": {"head": built}})
    measure.give("budget", "M1", measure.Value(value="url", head=built, env="BUDGET_URL", kind="text"))
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: [{"pid": 1}])
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    measure.measure("budget", "auto")
    run = o()["measures"][-1]
    assert run["episodes"][0]["contracts_passed"] is matches
    assert bool(list(gpu_profile.folder("budget", "measure.total").glob("*.json"))) is matches
    if matches:
        assert run["status"] == "passed" and measure.next_mode(o()) == "owner"
        only_skipped = {**run, "episodes": []}
        assert measure.next_mode({**o(), "measures": [only_skipped]}) == "auto"
    else:
        assert run["status"] == "failed" and run["episode"] == "total"
        assert o()["fix"] == "measure" and "실측 후 계약 검사" in run["error"]


def given(key=KEY, url="https://example.test/live"):
    head = o()["built_head"]
    measure.give("budget", "M1", measure.Value(value=url, head=head, env="BUDGET_URL", kind="text"))
    measure.give("budget", "M2", measure.Value(value=key, head=head, env=ENV, kind="secret"))


def test_only_server_smoke_uses_the_measurement_key_instead_of_host_keys(at_measure, monkeypatch):
    from common import host
    from main import oneshot_smoke
    from test_oneshot_build import Turn

    tree, _ = at_measure
    gemini, google = "GEMINI_API_KEY", "GOOGLE_API_KEY"
    monkeypatch.setenv(gemini, "AL-host-test")
    monkeypatch.setenv(google, "other-host-test")
    store = {}
    monkeypatch.setattr(release, "secret_read", store.get)
    monkeypatch.setattr(release, "secret_write", store.__setitem__)
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["inputs"][-1].update(id="M3", env=gemini)
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    write(tree, "smoke.py", '''import os
assert os.environ["GEMINI_API_KEY"] == "AQ.synthetic-replacement"
assert "GOOGLE_API_KEY" not in os.environ
assert os.environ["BUDGET_URL"] == "https://example.test/smoke"
print(os.environ["BUDGET_URL"])
''')
    git(tree, "commit", "-am", "check the key supplied to smoke")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build", "built_head": None})
    value = "AQ.synthetic-replacement"
    measure.give("budget", "M3", measure.Value(value=value, head=git(tree, "rev-parse", "HEAD"), env=gemini, kind="secret"))
    shell = host.environment(oneshot_needs.agent(spec())[0])
    assert not {gemini, google}.intersection(shell)
    gate = measure.oneshot_build.build_gate_env(spec(), plan)
    assert gate is not None and not {gemini, google}.intersection(gate)
    assert oneshot_needs.server_only({gemini}, plan["inputs"]) == {google}
    assert not oneshot_needs.server_only({gemini, google}, plan["inputs"])
    text = measure.Value(head=git(tree, "rev-parse", "HEAD"), env="BUDGET_URL", kind="text",
                         value="https://example.test/smoke")
    with pytest.raises(HTTPException) as active:
        measure.give("budget", "M1", text)
    assert active.value.status_code == 409
    oneshot_spec.saved("budget", oneshot={"working": None, "stopped": {"reason": "block", "detail": "input"}})
    with pytest.raises(HTTPException) as stale:
        measure.give("budget", "M1", text.model_copy(update={"head": "0" * 40}))
    assert stale.value.status_code == 409
    view = measure.give("budget", "M1", text)
    assert view["measure"]["plan"]["inputs"][0]["given"] and view["stopped"] and not view.get("working")
    assert measure.env_of(spec(), plan)[0][text.env] == text.value
    turn = Turn()
    assert oneshot_smoke.smoked(tree, turn, spec()) == ""
    stage, = measure.shown(spec())["measure"]["smoke_status"]
    assert stage["verified"] and stage["cached"]
    assert "M3" in str(turn.events) and value not in str(turn.events)
    assert "server-only" in measure.oneshot_build.build_text(spec())
    assert text.value not in str(turn.events)
    view = measure.take_back("budget", "M1", text.head, text.env, text.kind)
    assert not view["measure"]["plan"]["inputs"][0]["given"]
    assert not view["measure"]["smoke_status"][0]["cached"]


def test_live_key_replacement_restarts_the_blocked_smoke_and_measurement(at_measure):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from main import oneshot, oneshot_smoke
    from test_main import client
    from test_oneshot_build import SERVE, Turn

    tree, _ = at_measure
    given(WRONG)
    blocked = threading.Event()
    calls = []

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            status = 200 if self.headers.get("X-Key") == KEY else 402
            calls.append((self.path, status, self.headers["X-Pid"]))
            self.send_response(status)
            self.end_headers()
            if status == 402:
                blocked.set()

    with serving(HTTPServer(("127.0.0.1", 0), Service)) as server:
        probe = f'''import os, sys, time, urllib.request, urllib.error
req = urllib.request.Request("http://127.0.0.1:{server.server_port}/" + sys.argv[0],
                             headers={{"X-Key": os.environ["{ENV}"], "X-Pid": str(os.getpid())}})
try:
    urllib.request.urlopen(req, timeout=5).close()
except urllib.error.HTTPError:
    time.sleep(60)
    sys.exit(1)
'''
        indented = "".join("    " + line for line in probe.splitlines(True))
        write(tree, "smoke.py", "import sys\nif len(sys.argv) > 2:\n" + indented)
        write(tree, "serve.py", f'import os\nif not os.environ["{ENV}"].startswith("wrong-"):\n' + indented + SERVE)
        write(tree, "measure.py", probe + SCRIPT)
        git(tree, "commit", "-am", "run the service probe")
        head = git(tree, "rev-parse", "HEAD")
        oneshot_spec.saved("budget", oneshot={"built_head": None, "stage": "build", "working": "build"})
        ui = client()
        route = "/api/oneshot/spec/budget/measure/inputs/"
        box = ui.get("/api/oneshot/spec/budget").json()["measure_secrets"]
        assert box["head"] == head and [x["id"] for x in box["inputs"]] == ["M2"]
        body = {"head": head, "env": ENV, "kind": "secret", "value": KEY}
        for stale in ({"head": "0" * 40}, {"env": "OTHER_KEY"}, {"kind": "text"}):
            assert ui.post(route + "M2", json={**body, **stale}).status_code == 409
        assert ui.post(route + "M1", json={**body, "env": "BUDGET_URL"}).status_code == 409

        def replace():
            assert blocked.wait(30)
            blocked.clear()
            answer = ui.post(route + "M2", json=body)
            assert answer.status_code == 200 and KEY not in answer.text and WRONG not in answer.text

        for check, old in [(measure.serve_check, "preparing"), (oneshot_smoke.smoked, WRONG)]:
            assert ui.post(route + "M2", json={**body, "value": old}).status_code == 200
            results = []
            child = threading.Thread(target=lambda: results.append(check(tree, Turn(), spec())))
            child.start()
            replace()
            child.join(30)
            assert results == [""], results
        oneshot_spec.saved("budget", oneshot={"working": None, "stopped": {"reason": "block", "detail": "402"}})
        assert ui.post(route + "M2", json={**body, "value": WRONG}).status_code == 200
        assert o()["stopped"]["reason"] == "block"
        oneshot_spec.saved("budget", oneshot={"built_head": head, "stage": "measure", "stopped": None})
        measure.start("budget", measure.Start(head=head))
        worker = oneshot._workers["spec:budget"]
        replace()
        worker.join(30)
        oneshot._workers["spec:budget"].join(30)
        assert [m["status"] for m in o()["measures"]] == ["stale", "passed"], o().get("stopped")
        assert not o().get("measure_fails") and not o().get("working")
        # The successful startup probe now runs once in auto and once in dev.
        assert [status for _, status, _ in calls] == [402, 200, 200, 402, 200, 402, 200, 200]
        assert all(calls[a][2] != calls[b][2] for a, b in [(0, 1), (1, 2), (3, 4), (5, 7)])


def test_queue_failure_during_measurement_requires_a_probe_before_relaunch(at_measure):
    given()
    with patch.object(measure.gpu_queue, "launched", side_effect=measure.gpu_queue.QueueError(f"denied {KEY}")):
        measure.measure("budget")
    stop = o()["stopped"]
    assert stop["source"] == "gpu_queue" and stop["reason"] == "measure" and KEY not in stop["detail"]
    with patch.object(measure.gpu_queue, "check_storage", side_effect=PermissionError()), \
            patch.object(measure, "launch") as launch:
        with pytest.raises(HTTPException, match="GPU"):
            measure.start("budget", measure.Start(head=o()["built_head"]))
        with pytest.raises(HTTPException, match="GPU"):
            oneshot_spec.resume("budget")
        assert o()["stopped"] == stop and not launch.called


def test_rotation_in_the_queue_honours_a_manual_stop_before_relaunch(at_measure):
    given(WRONG)
    halt = measure.HALTS["budget"] = measure.Halted()

    def queued(*args, **kwargs):
        measure.give("budget", "M2", measure.Value(value=KEY, head=o()["built_head"], env=ENV, kind="secret"))
        assert halt.is_set()
        raise ValueError("cancelled while queued")

    restart = measure.restart_changed

    def stopping(repo, store):
        measure.stop(repo)
        restart(repo, store)

    try:
        with patch.object(measure.gpu_queue, "launched", queued), patch.object(measure, "restart_changed", stopping), \
                patch.object(measure, "launch") as launch:
            measure.measure("budget")
            launch.assert_not_called()
        assert o()["measures"][-1]["status"] == "stale" and "사람이" in o()["stopped"]["detail"]
    finally:
        measure.HALTS.pop("budget", None)


def test_replacing_the_maintenance_target_allows_retrying_the_stopped_build(at_measure):
    from main import oneshot_stuck
    given(WRONG)
    head = o()["built_head"]
    entry = {"ts": time.time(), "escalation": {"target": "M2"},
             "answer": {"kind": "person", "proposed": "spec-update", "value": {
                 "scope": "maintenance", "kind": "server", "reason": "replace measurement key"}}}
    oneshot_spec.saved("budget", escalations=[entry], oneshot={"stage": "build", "working": None,
                                                              "stopped": {"reason": "block", "detail": "402"}})
    for key, blocked in [(WRONG, True), (KEY, False)]:
        view = measure.give("budget", "M2", measure.Value(head=head, kind="secret", env=ENV, value=key))
        assert view["proposal"]["blocks_resume"] is blocked and view["stopped"]["reason"] == "block"
    assert "Measurement input M2" in measure.oneshot_build.build_text(spec())
    with patch.object(oneshot_needs, "has_secret", return_value=False):
        assert oneshot_stuck.proposal(spec())["blocks_resume"]
    entry["escalation"]["target"] = "other"
    assert oneshot_stuck.proposal({**spec(), "escalations": [entry]})["blocks_resume"]
    oneshot_spec.resume("budget")
    assert o()["working"] == "build" and not o()["stopped"]


@pytest.mark.parametrize("approve", [True, False])
def test_owner_can_decide_on_the_complete_automated_pass_without_another_launch(at_measure, approve):
    tree, sent = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    del plan["clips"], plan["listen"]
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    write(tree, "measure.py", "\n".join(line for line in SCRIPT.splitlines() if not line.startswith('(out / "clips"')))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "automated checks only")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "만들었다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    given()
    measure.measure("budget")
    view = measure.shown(spec())["measure"]
    run, = view["runs"]
    assert view["next"] == "decide" and view["tracks"][0]["owner_total"] == 0
    assert run["mode"] == "auto" and run["status"] == "passed" and not run.get("owner")
    assert measure.next_mode(o()) == "owner"  # a manual rerun is still available
    with patch.object(measure, "planned", return_value={**view["plan"], "clips": True}), \
            pytest.raises(HTTPException, match="판정할 실측이 없다"):
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"], approve=approve))
    with pytest.raises(HTTPException, match="판정할 실측이 없다"):
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"] + 1, approve=approve))
    with patch.object(measure, "commented", return_value=""), patch("main.oneshot_review.begin") as review, \
            patch.object(measure.product, "started", side_effect=AssertionError("unexpected second launch")):
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"], approve=approve, note="결과 확인"))
    decided, = o()["measures"]
    assert decided["owner"]["approve"] is approve and decided["mode"] == "auto" and decided["metrics"] == run["metrics"]
    if approve:
        review.assert_called_once_with("budget")
        assert o()["stage"] == "review" and measure.measured(o(), run["head"]) == decided
    else:
        review.assert_not_called()
        assert o()["working"] == "build" and "결과 확인" in sent[-1][2]


def test_direct_verdict_requires_current_complete_evidence_and_no_live_owner_actions():
    plan = measure_plan(8123)
    run = {"n": 1, "head": "h", "mode": "auto", "status": "passed", "episodes": [{"id": "total", "ok": True}],
           "metrics": [{"id": "total_ok", "ok": True}]}
    state = {"built_head": "h", "measures": [run]}
    assert measure.next_step(state, plan) == "decide"
    for item in ({"person": True}, {"cost_tier": "owner"}):
        assert measure.next_step(state, {**plan, "metrics": [{**plan["metrics"][0], **item}]}) == "owner"
    for item in ({"during": [{}]}, {"clips": True}, {"listen": {"output": "audio"}}, {"watch": {"output": "video"}}):
        assert measure.next_step(state, {**plan, **item}) == "owner"
    for item in ({"listen": {"output": "audio"}}, {"evaluation": {"gate": "owner"}}, {"evaluation": {"gate": "ai_owner"}}):
        assert measure.next_step(state, {**plan, "episodes": [{**plan["episodes"][0], **item}]}) == "owner"
    for item in ({"head": "old"}, {"status": "stale"}, {"status": "episodes"}, {"partial": True}, {"code": 1},
                 {"violations": ["bad"]}, {"clips": ["clip.wav"]}, {"episodes": []}, {"metrics": []},
                 {"episodes": [{"id": "total", "ok": False}]}, {"metrics": [{"id": "total_ok", "ok": False}]}):
        assert measure.next_step({**state, "measures": [{**run, **item}]}, plan) != "decide"
    assert measure.next_step({**state, "measure_restart_after": 1}, plan) != "decide"


def test_direct_verdict_for_silent_text_only_plan_requires_no_actual_media(plan_only):
    tree, plan, s = plan_only
    plan = measure.checked({**plan, "clips": True, "listen": {"silent": "글만 출력한다"},
                            "watch": {"no_video": "영상이 없다"}}, s, tree)
    run = {"n": 1, "head": "h", "mode": "auto", "status": "passed", "clips": [],
           "episodes": [{"id": "total", "ok": True}], "metrics": [{"id": "total_ok", "ok": True}]}
    state = {"built_head": "h", "measures": [run]}
    assert measure.next_step(state, plan) == "decide"
    for key, output in (("listen", "listen/audio.mp3"), ("watch", "watch/video.mp4")):
        assert measure.next_step(state, {**plan, key: {"output": output}}) == "owner"
        other = {k: v for k, v in plan.items() if k != key}
        assert measure.next_step(state, other) == "owner"
        assert measure.next_step(state, {**other, "clips": False}) == "decide"
    assert measure.next_step({**state, "measures": [{**run, "clips": ["audio.wav"]}]}, plan) == "owner"


def test_review_repair_requires_a_fresh_auto_pass_but_no_second_owner_round(at_measure):
    from main import oneshot_review
    tree, _ = at_measure
    given()
    measure.measure("budget")
    assert measure.next_mode(o()) == "owner"
    measure.measure("budget")
    first = o()["measures"][-1]
    with patch.object(measure, "commented", return_value=""), patch.object(oneshot_review, "begin") as begin:
        measure.decide("budget", measure.Decision(head=first["head"], n=first["n"], approve=True))
        begin.assert_called_once_with("budget")
    git(tree, "commit", "--allow-empty", "-m", "review repair")
    head = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"stage": "measure", "built_head": head, "working": None})
    assert not oneshot_review.measured_text(o(), head)
    with patch.object(oneshot_review, "begin") as begin, patch.object(measure.work, "notice") as notice:
        measure.measure("budget")
        begin.assert_called_once_with("budget")
        notice.assert_not_called()
    assert o()["stage"] == "review" and o()["working"] == "review"
    last = o()["measures"][-1]
    assert last["mode"] == "auto" and last["status"] == "passed" and not last.get("owner")
    assert first["head"] in oneshot_review.measured_text(o(), head)
    assert "m3 자동 통과" in measure.oneshot_publish.measure_line(spec(), head)
    for status in ("episodes", "failed", "stale"):
        assert not measure.measured({**o(), "measures": [*o()["measures"], {**last, "status": status}]}, head)
    oneshot_spec.saved("budget", oneshot={"stage": "measure", "working": None})
    assert measure.shown(spec())["measure"]["next"] == "review"
    with patch.object(oneshot_review, "begin") as begin:
        measure.start("budget", measure.Start(head=head, n=last["n"]))
        begin.assert_called_once_with("budget")
    assert o()["stage"] == "review" and len(o()["measures"]) == 3
    oneshot_spec.saved("budget", oneshot={"stage": "measure", "working": None})
    with patch.object(oneshot_review, "begin") as begin:
        for _ in range(2):
            assert oneshot_spec.status("budget")["stage"] == "review"
        begin.assert_called_once_with("budget")
    oneshot_spec.saved("budget", oneshot={"stage": "measure", "working": None, "stopped": {"reason": "owner"}})
    with patch.object(oneshot_review, "begin") as begin:
        measure.continue_review("budget")
        begin.assert_not_called()
        oneshot_spec.saved("budget", oneshot={"stopped": None})
        oneshot_spec.recover()
        begin.assert_called_once_with("budget")
    assert o()["stage"] == "review" and len(o()["measures"]) == 3


def test_resources_merge_field_by_field_and_keep_older_files_valid(at_measure, monkeypatch):
    from main import oneshot_smoke
    from test_oneshot_build import Turn
    # The declarations here are larger than a small runner's memory: the PC is the test's, not the host's.
    monkeypatch.setattr(oneshot_measure_plan, "CAPACITY", {"ram_gb": 64.0, "vram_gb": 24.0, "cpu_slots": 16})
    tree, _ = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    s = spec()
    legacy = measure.checked(plan, s, tree)
    assert "resources" not in legacy and "resources" not in legacy["episodes"][0]   # older files stay valid
    assert gpu_profile.request({}, "budget", "serve", "x").compute == "unknown"
    plan["resources"] = {"ram_gb": 20, "compute": "none"}
    checked = measure.checked(plan, s, tree)
    assert checked["resources"] == {"ram_gb": 20, "compute": "none"}
    assert checked["episodes"][0]["resources"] == {"ram_gb": 20, "compute": "none"}
    plan["episodes"][0]["resources"] = {"ram_gb": 24.5, "vram_peak_gb": 3}
    plan["smoke"]["resources"] = {"ram_gb": 8}
    plan["smoke"]["input"]["resources"] = {"cpu_slots": 2}
    plan["smoke"]["stages"][0]["resources"] = {"compute": "exclusive"}
    checked = measure.checked(plan, s, tree)
    # A nearer scope replaces only the fields it names; an omitted `compute` is the conservative `unknown`.
    assert checked["episodes"][0]["resources"] == {"ram_gb": 24.5, "vram_peak_gb": 3, "compute": "none"}
    assert checked["smoke"]["resources"] == {"ram_gb": 8, "compute": "none"}
    assert checked["smoke"]["input"]["resources"] == {"ram_gb": 8, "cpu_slots": 2, "compute": "none"}
    assert checked["smoke"]["stages"][0]["resources"] == {"ram_gb": 8, "compute": "exclusive"}
    assert checked["serve"]["resources"] == {"ram_gb": 20, "compute": "none"}
    given()
    with patch.object(measure, "planned", return_value=checked), \
            patch.object(measure.gpu_queue, "launched", side_effect=ValueError("cut before launch")) as launch:
        assert measure.serve_check(tree, Turn(), s) == "cut before launch"
        assert oneshot_smoke.smoked(tree, Turn(), s) == "cut before launch"
        measure.measure("budget", "auto")
        assert [c.kwargs["request"].ram_gb for c in launch.call_args_list] == [20, 8, 24.5]


def test_resources_refuse_bad_and_impossible_values(plan_only, monkeypatch):
    tree, plan, s = plan_only
    base = json.loads(json.dumps(plan))
    scopes = {
        "top": lambda p, v: p.update(resources=v),
        "smoke": lambda p, v: p["smoke"].update(resources=v),
        "input": lambda p, v: p["smoke"]["input"].update(resources=v),
        "stage": lambda p, v: p["smoke"]["stages"][0].update(resources=v),
        "episode": lambda p, v: p["episodes"][0].update(resources=v),
    }
    bad_values = [None, [], {}, {"unknown": 1}, {"compute": "maybe"},
                  *({"ram_gb": v} for v in (0, -1, True, "1", float("inf"), float("nan"))),
                  *({"ram_peak_gb": v} for v in (0, -0.5, "2", float("inf"), float("nan"))),
                  *({"vram_peak_gb": v} for v in (0, -1, False, float("nan"))),
                  *({"cpu_slots": v} for v in (0, -1, 1.5, True, "2"))]
    for apply in scopes.values():
        for bad in bad_values:
            trial = json.loads(json.dumps(base))
            apply(trial, bad)
            with pytest.raises(ValueError, match="resources"):
                measure.checked(trial, s, tree)
    # Impossible on this PC: above its own RAM, GPU memory or CPU cores; the limits are the host's, not a guess.
    monkeypatch.setattr(oneshot_measure_plan, "CAPACITY", {"ram_gb": 16.0, "vram_gb": 8.0, "cpu_slots": 4})
    for apply in scopes.values():
        for bad in ({"ram_gb": 16}, {"ram_gb": 20}, {"ram_peak_gb": 16}, {"vram_peak_gb": 8}, {"cpu_slots": 5}):
            trial = json.loads(json.dumps(base))
            apply(trial, bad)
            with pytest.raises(ValueError, match="resources"):
                measure.checked(trial, s, tree)
    for good in ({"ram_gb": 15.5}, {"ram_peak_gb": 7.5}, {"vram_peak_gb": 7.9}, {"cpu_slots": 4}):
        trial = json.loads(json.dumps(base))
        trial.update(resources=good)
        assert measure.checked(trial, s, tree)["resources"] == {"compute": "unknown", **good}


def test_measurement_requires_every_actual_episode_to_qualify_for_cpu_admission(tmp_path, monkeypatch):
    from main import oneshot_measure_episodes as episodes

    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: [{"pid": 1}])
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    env = {"ONESHOT_MEASURE": "auto"}
    plan = {"serve": {"command": "serve"}, "measure": {"command": "check {out}"},
            "episodes": [{"id": "first"}, {"id": "second", "listen": {}}]}
    tree = tmp_path / "tree"
    tree.mkdir()

    def request(head, how="auto"):
        return measure._measure_request(plan, plan["episodes"], "demo", head, tree, env,
                                        {"built_head": head}, how, None)

    assert not request("a").cpu_probe
    prod = gpu_profile.product(plan, "a", tree=str(tree), env=env)
    gpu_profile.Watch("demo", "serve", prod).stop(bounded=True)
    for e in plan["episodes"]:
        assert request("b").compute == "unknown" and not request("b").cpu_probe
        launch = episodes.episode_env("demo", plan, e, env, tmp_path / "output", "a")
        key = episodes.episode_key(plan, {"built_head": "a"}, e, str(tree), launch)
        gpu_profile.Watch("demo", f"measure.{e['id']}", key).stop(bounded=True)
    assert request("a").compute == "none"
    assert request("b").compute == "none" and not request("b").cpu_probe
    assert request("b").ram_peak_gb == 2 * gpu_profile.budget(1)
    assert request("b", "owner").compute == "unknown" and request("b", "owner").cpu_probe
    assert request("a", "owner").compute == "none"
    plan["measure"]["command"] = "changed {out}"
    assert request("b").compute == "unknown" and not request("b").cpu_probe
    plan["measure"]["command"] = "check {out}"
    plan["episodes"][1]["resources"] = {"compute": "exclusive"}
    assert request("b").compute == "exclusive" and not request("b").cpu_probe


def test_rebuilt_desktop_and_episode_keep_only_the_monitored_budget(tmp_path, monkeypatch):
    from main import oneshot_measure_episodes as episodes

    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "profiles")
    tree = tmp_path / "project"
    tree.mkdir()
    binary, lock = tree / "viewer.exe", tree / "Cargo.lock"
    binary.write_bytes(b"MZ1")
    lock.write_text("graphics", encoding="utf-8")
    episode = {"id": "core"}
    plan = {"app": {"run": {"program": binary.name}}, "measure": {"command": "check {out}"}, "episodes": [episode]}

    def keys(head):
        env = episodes.episode_env("demo", plan, episode, {}, tree, head)
        return (gpu_profile.product(plan, head, tree=str(tree)),
                episodes.episode_key(plan, {"built_head": head}, episode, str(tree), env))

    def request(head):
        return measure._measure_request(plan, [episode], "demo", head, tree, {}, {"built_head": head}, "auto", None)

    original = keys("a")
    assert not request("a").cpu_probe
    for phase, fp in zip(("serve", "measure.core"), original):
        gpu_profile.save({"repo": "demo", "phase": phase, "fingerprint": fp, "compute": "none",
                          "ram_peak_gb": 1, "vram_peak_gb": 0.32, "measured": {"vram_gb": 0.056, "samples": 3}})
    binary.write_bytes(b"MZ-rebuilt")
    for head in ("a", "b"):
        for old, new in zip(original, keys(head)):
            assert old != new and gpu_profile.runtime_key(old) == gpu_profile.runtime_key(new)
        req = request(head)
        assert req.cpu_probe and req.compute == "unknown" and req.vram_peak_gb == 0.64
    episode["resources"] = {"vram_peak_gb": 0.2}
    assert not request("b").cpu_probe
    del episode["resources"]
    lock.write_text("other graphics", encoding="utf-8")
    assert not request("b").cpu_probe
    plan["app"]["run"]["args"] = ["--device=cuda"]
    assert not any(gpu_profile.CPU_KEY.fullmatch(key) for key in keys("b"))


def test_a_workload_profile_is_promoted_invalidated_and_downgraded(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.01)
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: list(roots))
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 * 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {4242: 512 * 2 ** 20})
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll", "d3d11.dll"])
    process = {"pid": 4242, "created": 100, "exe": "c:/windows/system32/notepad.exe"}

    def run(fingerprint, *, bounded=True, modules=None):
        with monkeypatch.context() as m:
            if modules is not None:
                m.setattr(gpu_profile, "modules", modules)
            with gpu_profile.watch("budget", "serve", fingerprint, resources={"compute": "none"}) as prof:
                prof.root(dict(process))
                time.sleep(0.05)
                prof.bounded = bounded
        return prof

    # Unprofiled: a declaration cannot admit non-exclusive work, and the bounded clean run is promoted.
    fp = gpu_profile.fingerprint(command="serve", head="a")
    assert gpu_profile.request({"compute": "none"}, "budget", "serve", fp).compute == "unknown"
    run(fp)
    profile = gpu_profile.load("budget", "serve", fp)
    assert profile["compute"] == "none" and profile["measured"]["ram_gb"] == 2.0
    assert profile["ram_peak_gb"] == gpu_profile.budget(2.0) and profile["vram_peak_gb"] == gpu_profile.budget(0.5)
    kept = gpu_profile.path("budget", "serve", fp)
    assert kept.is_relative_to(tmp_path / "raw") and "artifacts" not in kept.parts
    request = gpu_profile.request({"compute": "none", "ram_gb": 4, "cpu_slots": 2}, "budget", "serve", fp)
    assert request.cpu_probe
    assert (request.compute, request.ram_gb, request.ram_peak_gb, request.vram_peak_gb, request.cpu) == (
        "unknown", 4, profile["ram_peak_gb"], profile["vram_peak_gb"], 2)
    # An unbounded run is never promoted, and a changed fingerprint invalidates the older profile.
    run("fp2", bounded=False)
    assert gpu_profile.load("budget", "serve", "fp2") is None
    run("fp3")
    assert gpu_profile.load("budget", "serve", "fp3") is not None and not kept.exists()
    # A run over its recorded peak budget records the mismatch and downgrades the profile to `unknown`.
    gpu_profile.save({"repo": "budget", "phase": "serve", "fingerprint": "fp4", "compute": "none",
                      "ram_peak_gb": 0.5, "vram_peak_gb": 4.0, "measured": {}, "at": 0, "mismatch": None})
    run("fp4")
    downgraded = gpu_profile.load("budget", "serve", "fp4")
    assert downgraded["compute"] == "unknown" and "RAM" in downgraded["mismatch"]["reason"]
    assert gpu_profile.request({"compute": "none"}, "budget", "serve", "fp4").compute == "unknown"
    assert "fp4" in (gpu_profile.ROOT / gpu_profile.MISMATCHES).read_text(encoding="utf-8")
    # A compute runtime in the owned tree does the same at once.
    gpu_profile.save({"repo": "budget", "phase": "serve", "fingerprint": "fp5", "compute": "none",
                      "ram_peak_gb": 8.0, "vram_peak_gb": 8.0, "measured": {}, "at": 0, "mismatch": None})
    run("fp5", modules=lambda pid: ["nvcuda.dll"])
    assert gpu_profile.load("budget", "serve", "fp5")["compute"] == "unknown"
    assert "nvcuda.dll" in gpu_profile.load("budget", "serve", "fp5")["mismatch"]["reason"]


def test_an_existing_plan_qualifies_on_the_hosts_own_verified_profile(tmp_path, monkeypatch):
    """A plan that declares nothing, or only a RAM floor, still gets the verified profile's budgets."""

    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    fp = gpu_profile.fingerprint(command="serve", head="a")
    gpu_profile.save({"repo": "budget", "phase": "serve", "fingerprint": fp, "compute": "none",
                      "ram_peak_gb": 3.0, "vram_peak_gb": 1.0, "measured": {"samples": 2, "vram_gb": 0.6}})
    for resources in ({}, {"ram_gb": 4}, {"ram_gb": 4, "cpu_slots": 2}, {"compute": "unknown"},
                      {"compute": "none"}):
        request = gpu_profile.request(resources, "budget", "serve", fp)
        assert request.cpu_probe and (request.compute, request.ram_peak_gb, request.vram_peak_gb) == ("unknown", 3.0, 1.0)
    assert gpu_profile.request({"compute": "exclusive"}, "budget", "serve", fp).compute == "exclusive"
    assert gpu_profile.request({}, "budget", "serve", "elsewhere").compute == "unknown"


def test_a_run_seen_loading_compute_leaves_its_fingerprint_unknown_for_good(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.01)
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: list(roots))
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 * 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {4242: 512 * 2 ** 20})
    process = {"pid": 4242, "created": 100, "exe": "c:/windows/system32/notepad.exe"}

    def run(fingerprint, modules, bounded=True):
        with monkeypatch.context() as m:
            m.setattr(gpu_profile, "modules", modules)
            with gpu_profile.watch("budget", "serve", fingerprint, resources={"compute": "none"}) as prof:
                prof.root(dict(process))
                time.sleep(0.05)
                prof.bounded = bounded

    # A first run that loads a compute runtime records `unknown`: a later clean run of it promotes nothing.
    run("fp1", lambda pid: ["nvcuda.dll"])
    assert gpu_profile.load("budget", "serve", "fp1")["compute"] == "unknown"
    run("fp1", lambda pid: ["kernel32.dll"])
    assert gpu_profile.load("budget", "serve", "fp1")["compute"] == "unknown"
    # A verified profile a run contradicts stays unknown when the next run is clean again.
    gpu_profile.save({"repo": "budget", "phase": "serve", "fingerprint": "fp2", "compute": "none",
                      "ram_peak_gb": 8.0, "vram_peak_gb": 8.0, "measured": {}, "at": 0, "mismatch": None})
    run("fp2", lambda pid: ["cudart64_12.dll"])
    assert gpu_profile.load("budget", "serve", "fp2")["compute"] == "unknown"
    run("fp2", lambda pid: ["kernel32.dll"])
    assert gpu_profile.load("budget", "serve", "fp2")["compute"] == "unknown"
    assert gpu_profile.request({}, "budget", "serve", "fp2").compute == "unknown"
    # A changed fingerprint is a new key, and it is profiled afresh.
    run("fp3", lambda pid: ["kernel32.dll"])
    assert gpu_profile.load("budget", "serve", "fp3")["compute"] == "none"


def test_a_workload_fingerprint_covers_installed_dependencies_tools_and_the_built_program(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    tree = tmp_path / "tree"
    site = tree / ".venv" / "Lib" / "site-packages"
    (site / "alpha-1.0.dist-info").mkdir(parents=True)
    (tree / ".venv" / "pyvenv.cfg").write_text("home = tools\n", encoding="utf-8")
    (tree / "requirements.txt").write_text("alpha==1.0\n", encoding="utf-8")
    (tree / "bin").mkdir()
    (tree / "bin" / "app.exe").write_bytes(b"MZ" + b"0" * 8)
    plan = {"app": {"run": {"folder": "bin", "program": "app.exe", "args": [], "cwd": ".", "env": {"APP_MODE": "1"}}}}
    first = gpu_profile.product(plan, "head", tree=str(tree))
    assert first == gpu_profile.product(plan, "head", tree=str(tree))
    (site / "bravo-2.0.dist-info").mkdir()   # another package downloaded at the same HEAD
    second = gpu_profile.product(plan, "head", tree=str(tree))
    assert gpu_profile.runtime_key(second) != gpu_profile.runtime_key(first)
    (tree / "bin" / "app.exe").write_bytes(b"MZ" + b"1" * 40)   # the program rebuilt at the same HEAD
    third = gpu_profile.product(plan, "head", tree=str(tree))
    assert third != second
    (tree / "requirements.txt").write_text("alpha==1.0\nbravo==2.0\n", encoding="utf-8")
    fourth = gpu_profile.product(plan, "head", tree=str(tree))
    assert gpu_profile.runtime_key(fourth) != gpu_profile.runtime_key(third)
    tool = tmp_path / "tools" / "worker.exe"
    tool.parent.mkdir()
    tool.write_bytes(b"MZ" + b"0" * 4)
    with_tool = gpu_profile.fingerprint(command="run", head="head", tree=str(tree), tools=[str(tool)])
    assert with_tool == gpu_profile.fingerprint(command="run", head="head", tree=str(tree), tools=[str(tool)])
    assert with_tool != gpu_profile.fingerprint(command="run", head="head", tree=str(tree))
    tool.write_bytes(b"MZ" + b"9" * 12)   # the resolved tool replaced at the same HEAD
    replaced = gpu_profile.fingerprint(command="run", head="head", tree=str(tree), tools=[str(tool)])
    assert gpu_profile.runtime_key(with_tool) != gpu_profile.runtime_key(replaced)
    assert gpu_profile.tools({"toolpaths": {"paths": {"ffmpeg": str(tool)}}}) == [str(tool)]


def test_an_unreadable_observation_downgrades_a_verified_profile(tmp_path, monkeypatch):
    """What the host could not see is never evidence for `compute: none`: the profile fails closed to `unknown`."""

    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.01)
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: list(roots))
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 * 2 ** 30)
    live = native_process.identity(os.getpid())
    process = {k: live[k] for k in ("pid", "created", "exe")}

    def run(fingerprint, *, modules, dedicated):
        with monkeypatch.context() as m:
            m.setattr(gpu_profile, "modules", modules)
            m.setattr(gpu_profile.machine, "dedicated_usage", dedicated)
            with gpu_profile.watch("budget", "serve", fingerprint, resources={"compute": "none"}) as prof:
                prof.root(dict(process))
                time.sleep(0.05)
                prof.bounded = True

    readings = (("fp1", {"modules": lambda pid: None, "dedicated": lambda: {live["pid"]: 512 * 2 ** 20}}),
                ("fp2", {"modules": lambda pid: ["kernel32.dll"], "dedicated": lambda: None}))
    for fingerprint, options in readings:
        gpu_profile.save({"repo": "budget", "phase": "serve", "fingerprint": fingerprint, "compute": "none",
                          "ram_peak_gb": 8.0, "vram_peak_gb": 8.0, "measured": {}, "at": 0, "mismatch": None})
        run(fingerprint, **options)
        profile = gpu_profile.load("budget", "serve", fingerprint)
        assert profile["compute"] == "unknown", (fingerprint, profile)
        assert profile["mismatch"]["reason"]


def test_the_measured_launch_reserves_the_products_own_ram_floor():
    plan = {"serve": {"resources": {"ram_gb": 6}}, "app": {"resources": {"ram_gb": 4}},
            "episodes": [{"id": "E1", "resources": {"ram_gb": 2}}, {"id": "E2"}]}
    assert measure.ram_floor(plan, plan["episodes"]) == 6
    assert measure.ram_floor({"app": {"resources": {"ram_gb": 4}}}, [{"id": "E1"}]) == 4
    assert measure.ram_floor({"serve": {}}, [{"id": "E1", "resources": {"ram_gb": 2}}]) == 2
    assert measure.ram_floor({}, [{"id": "E1"}]) == 0


def test_an_episode_script_defers_its_profile_until_the_episode_is_complete(tmp_path, monkeypatch):
    from main import oneshot_measure_episodes as episodes

    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.01)
    monkeypatch.setattr(gpu_profile, "owned", lambda roots: list(roots))
    monkeypatch.setattr(gpu_profile.machine, "resident_ram", lambda pid: 2 * 2 ** 30)
    monkeypatch.setattr(gpu_profile.machine, "dedicated_usage", lambda: {})
    monkeypatch.setattr(gpu_profile, "modules", lambda pid: ["kernel32.dll"])
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
    try:
        def gate(command, tree, halt, **kw):
            gpu_profile.root(child.pid)
            time.sleep(0.05)
            return 0, "", ""

        monkeypatch.setattr(episodes.specs, "gate", gate)

        def run(fingerprint):
            key = {"repo": "budget", "phase": "measure.E1", "fingerprint": fingerprint, "holder": None,
                   "resources": {"compute": "none"}}
            profiles = []
            assert episodes.scripted("cmd", tmp_path, threading.Event(), {}, 1.0, {}, tmp_path / "log", {}, key,
                                     profiles) == (0, "", "")
            return profiles

        profiles = run("fp1")
        assert len(profiles) == 1 and gpu_profile.load("budget", "measure.E1", "fp1") is None   # still pending
        episodes.decide_profiles(profiles, True)
        assert gpu_profile.load("budget", "measure.E1", "fp1")["compute"] == "none"
        dropped = run("fp2")   # an episode the caller finds incomplete leaves nothing behind
        episodes.decide_profiles(dropped, False)
        assert gpu_profile.load("budget", "measure.E1", "fp2") is None
        assert gpu_profile.verified("budget", "measure.E1", "fp1")
    finally:
        child.wait(15)


@pytest.mark.skipif(os.name != "nt", reason="Windows module inspection and PDH counters")
def test_a_real_child_tree_is_profiled_through_windows_apis(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_profile, "ROOT", tmp_path / "raw" / "profiles")
    monkeypatch.setattr(gpu_profile, "INTERVAL", 0.05)
    child = subprocess.Popen([sys.executable, "-c",
                              "import time; hold = bytearray(16 * 1024 * 1024); time.sleep(5)"])
    try:
        fingerprint = gpu_profile.fingerprint(command="sleep", head="head")
        with gpu_profile.watch("budget", "serve", fingerprint, resources={"compute": "none"}) as prof:
            prof.root(native_process.identity(child.pid))
            deadline = time.monotonic() + 10
            while prof.samples < 3 and time.monotonic() < deadline:
                time.sleep(0.1)
            prof.bounded = True
        names = gpu_profile.modules(child.pid)
        assert names and any(name.lower() == "ntdll.dll" for name in names)
    finally:
        child.kill()
        child.wait(15)
    profile = gpu_profile.load("budget", "serve", fingerprint)
    assert profile["compute"] == "none" and profile["measured"]["ram_gb"] >= 0.015
    assert profile["ram_peak_gb"] >= profile["measured"]["ram_gb"]
    assert profile["vram_peak_gb"] >= profile["measured"]["vram_gb"]


def test_metric_cost_tiers(plan_only):
    tree, plan, s = plan_only
    metric = plan["metrics"][0]

    def tier():
        return measure.checked(plan, s, tree)["metrics"][0]["cost_tier"]

    assert tier() == "free_deterministic"
    s["oneshot"]["design"]["outside"] = [{"id": "X1"}]
    metric["calls"] = ["X1"]
    assert tier() == "paid_external"
    metric["person"] = True
    plan["during"] = [{**plan["inputs"][0]["guide"][0], "metrics": [metric["id"]]}]
    assert tier() == "owner"
    metric["cost_tier"] = "free_local"
    assert tier() == "free_local"
    metric["cost_tier"] = "unknown"
    with pytest.raises(ValueError, match="cost_tier"):
        tier()


def test_evaluation_view_during_build_and_repair(plan_only, monkeypatch):
    tree, plan, s = plan_only
    s.update(repo="fixture", worktree=str(tree))
    o = s["oneshot"]
    o.update(stage="build", working="build", cases=[["x", "y", "z"]], contract=["tests.py"])
    monkeypatch.setattr(measure.oneshot, "WORK", tree)
    monkeypatch.setattr(measure.oneshot, "RUNS", tree / "old")
    monkeypatch.setattr(measure, "input_plan", lambda _: ("new", measure.checked(plan, s, tree)))
    monkeypatch.setattr(measure, "has", lambda *_: False)
    smoke = tree / "old/spec-fixture/smoke/total/0123456789abcdef"
    smoke.mkdir(parents=True)
    monkeypatch.setitem(SMOKE_KEYS, smoke.parents[1], ("new", None, {"total": smoke.name}))
    (smoke / "smoke.log").write_text("unmasked launch secret", encoding="utf-8")
    assert measure.shown(s)["measure"]["smoke_status"][0]["log_tail"] == ""
    (smoke / "smoke.log").write_text("x" * 1_100_000 + " password=private 완료", encoding="utf-8")
    (smoke / ".smoke-done").touch()
    view = measure.shown(s)["measure"]
    assert view["plan"]["metrics"][0]["cost_tier"] == "free_deterministic"
    stage = view["smoke_status"][0]
    assert stage["cached"] and stage["verified"] and smoke.exists()
    assert len(stage["log_tail"]) == 400 and "private" not in stage["log_tail"] and stage["log_tail"].endswith("완료")
    (smoke / ".smoke-done").unlink()
    eye = {"usd": 0.25}
    o.update(stage="measure", built_head="new", fix="measure", spend={"usd": 2.0},
             measures=[{"n": 1, "head": "old", "owner": {"approve": True, "ts": 12, "note": "ok"}},
                       {"n": 2, "head": "new", "status": "failed", "episode": "total",
                        "episodes": [{"id": "total", "eye": eye, "ear": {"usd": 0.1}}],
                        "eye": {**eye, "episode": "total"}, "metrics": [{"id": "total_ok", "ok": True}]}],
             cut_measures=[{"n": 3, "why": "password=private", "folder": "private", "episodes": [{"id": "total"}]}])
    view = measure.shown(s)["measure"]
    assert not view["smoke_status"][0]["cached"]
    assert view["tracks"][0]["status"] == "failed" and view["tracks"][0]["free_passed"] == 1
    assert view["owner_approval"] == {"n": 1, "head": "old", "ts": 12, "note": "ok", "stale": True}
    assert view["contract_summary"] == {"cases": 1, "files": 1, "after_measure": {}}
    assert view["eval_spend"]["eval_usd"] == 0.35 and view["eval_spend"]["measured_usd"] == 2
    assert view["cut_measures"][0]["episode"] == "total" and "private" not in str(view["cut_measures"])


def test_ai_policy_applies_to_existing_plan_and_retires_pending_pass(at_measure):
    head = o()["built_head"]
    oneshot_spec.saved("budget", oneshot={"measures": [{"n": 1, "mode": "auto", "status": "passed", "head": head}]})
    with pytest.raises(HTTPException) as stale:
        measure.ai_evaluation("budget", measure.AiEvaluation(head="old", policy="off"))
    assert stale.value.status_code == 409
    for policy in ("off", "on", "auto"):
        view = measure.ai_evaluation("budget", measure.AiEvaluation(head=head, policy=policy))
        assert view["oneshot"]["ai_eval"] == o()["ai_eval"] == policy
        assert view["measure"]["runs"][-1]["status"] == "stale" and view["measure"]["next"] == "auto"
    oneshot_spec.saved("budget", oneshot={"working": "measure"})
    with pytest.raises(HTTPException) as busy:
        measure.ai_evaluation("budget", measure.AiEvaluation(head=head, policy="off"))
    assert busy.value.status_code == 409


def test_ai_policy_resets_failed_measurement_budget_only_on_change(at_measure):
    head = o()["built_head"]
    oneshot_spec.saved("budget", oneshot={"measures": [{"n": 3, "mode": "auto", "status": "failed", "head": head}],
                                         "measure_fails": 3, "measure_fails_seen": ["previous"], "episode_from": "total"})
    measure.ai_evaluation("budget", measure.AiEvaluation(head=head, policy="auto"))
    assert o()["measure_fails"] == 3 and o()["measure_fails_seen"] == ["previous"]
    measure.ai_evaluation("budget", measure.AiEvaluation(head=head, policy="off"))
    assert o()["measure_fails"] == 0 and o()["measure_fails_seen"] == []
    assert o()["measure_restart_after"] == 3 and o()["episode_from"] is None


def test_repair_board_uses_the_plan_revision_and_falls_back_to_the_last_build(at_measure):
    tree, _ = at_measure
    built = o()["built_head"]
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["episodes"][0]["minutes"] = 2
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    git(tree, "commit", "-am", "revise the running time")
    oneshot_spec.saved("budget", oneshot={"fix": "measure", "working": "build"})
    view = measure.shown(spec())
    assert view["measure"]["head"] == view["measure_secrets"]["head"] == git(tree, "rev-parse", "HEAD") != built
    assert view["measure"]["tracks"][0]["minutes"] == 2
    write(tree, ".wiki/measure.json", "{")
    git(tree, "commit", "-am", "unfinished plan")
    view = measure.shown(spec())
    assert "measure_secrets" not in view and view["measure"]["head"] == built
    assert view["measure"]["tracks"][0]["minutes"] == 1 and view["measure"]["smoke_status"][0]["id"] == "total"
    updated = measure.ai_evaluation("budget", measure.AiEvaluation(head=view["measure"]["head"], policy="off"))
    assert updated["oneshot"]["ai_eval"] == "off" and updated["measure"]["head"] == built


@pytest.mark.parametrize("state, expected", [
    ({}, "ready"),
    ({"cut_measures": [{"n": 1}], "stopped": {"reason": "measure"}}, "stopped"),
    ({"measures": [{"status": "stale"}], "stopped": {"reason": "measure"}}, "stale"),
    ({"stage": "build", "stopped": {"reason": "gate"}}, "stopped"),
    ({"working": "measure"}, "running"),
])
def test_track_status_before_and_between_runs(plan_only, state, expected):
    tree, plan, s = plan_only
    view = evaluation_view({"stage": "measure", "working": None, **state}, measure.checked(plan, s, tree), None)
    assert view["tracks"][0]["status"] == expected


def test_track_approvals_follow_each_owner_decision_in_order(plan_only):
    tree, plan, s = plan_only
    plan = measure.checked(plan, s, tree)
    first = {"id": "total", "owner": {"approve": True}}
    runs = [{"head": "a", "episodes": [first]},
            {"head": "b", "episodes": [{"id": "total"}], "owner": {"approve": False}}]
    o = {"stage": "measure", "built_head": "b", "measures": runs}
    track, = evaluation_view(o, plan, None)["tracks"]
    assert track["approved_head"] is None and track["status"] == "failed"
    first["owner"]["approve"] = False
    runs[1] = {"head": "b", "owner": {"approve": True, "note": None}, "metrics": [{"id": "total_ok", "ok": True}]}
    view = evaluation_view(o, plan, None)
    assert view["owner_approval"]["note"] == ""
    track, = view["tracks"]
    assert track["approved_head"] == "b" and track["status"] == "approved" and track["metrics_passed"] == 1


def test_partial_rerun_keeps_prior_tracks_latest_passes():
    plan = {"episodes": [{"id": "video", "what": "video", "minutes": 1, "metrics": ["frames", "judge"]},
                         {"id": "live", "what": "live", "minutes": 1, "metrics": ["delay"]}],
            "metrics": [{"id": "frames", "cost_tier": "free_local"}, {"id": "judge", "cost_tier": "paid_external"},
                        {"id": "delay", "cost_tier": "free_local"}]}
    runs = [{"head": "a", "episodes": [{"id": "video"}], "metrics": [{"id": "frames", "ok": False}]},
            {"head": "b", "episodes": [{"id": "video", "owner": {"approve": True}}, {"id": "live"}],
             "metrics": [{"id": "frames", "ok": True}, {"id": "judge", "ok": True}, {"id": "delay", "ok": False}]},
            {"head": "c", "from": "live", "status": "partial", "episodes": [{"id": "live"}],
             "metrics": [{"id": "delay", "ok": True}]}]
    video, live = evaluation_view({"stage": "measure", "measures": runs}, plan, None)["tracks"]
    assert video["status"] == "approved" and video["metrics_passed"] == 2
    assert video["free_passed"] == video["paid_passed"] == live["metrics_passed"] == 1


def test_owner_decision_stays_on_the_only_measured_track():
    plan = {"episodes": [{"id": key, "what": key, "minutes": 1, "metrics": [key]} for key in ("first", "last")],
            "metrics": [{"id": key, "cost_tier": "free_local"} for key in ("first", "last")]}
    run = {"head": "a", "status": "owner", "episodes": [{"id": "last"}], "metrics": [{"id": "last", "ok": True}]}
    o = {"stage": "measure", "built_head": "a", "measures": [run]}
    assert [t["status"] for t in evaluation_view(o, plan, None)["tracks"]] == ["queued", "needs_owner"]
    run.update(status="passed", owner={"approve": True})
    o.update(stage="review", working="review")
    first, last = evaluation_view(o, plan, None)["tracks"]
    assert (first["status"], first["metrics_passed"]) == ("queued", 0)
    assert (last["status"], last["approved_head"]) == ("approved", "a")


def test_ordered_tracks_follow_the_running_approval_and_preserve_prior_approval():
    plan = {"episodes": [{"id": key, "what": key, "minutes": 1, "metrics": [key]}
                         for key in ("video", "sound", "live")],
            "metrics": [{"id": "video", "cost_tier": "free_local"}, {"id": "sound", "cost_tier": "paid_external"},
                        {"id": "live", "cost_tier": "owner", "person": True}]}
    o = {"stage": "measure", "working": "measure", "built_head": "new",
         "design": {"tests": [{"test_name": "test_sync", "after_measure": {
             "classname": "video", "file": "test.py", "episode": "sound"}}]},
         "measures": [{"head": "old", "status": "failed", "episode": "sound", "mode": "auto",
                       "metrics": [{"id": "video", "ok": True}, {"id": "sound", "ok": False}],
                       "episodes": [{"id": "video", "owner": {"approve": True}}, {"id": "sound", "ok": False}]}]}
    live = {"episode": "sound"}
    view = evaluation_view(o, plan, live)
    assert [t["status"] for t in view["tracks"]] == ["approved", "running", "queued"]
    assert view["tracks"][0]["approved_head"] == "old" and view["tracks"][0]["free_passed"] == 1
    assert view["tracks"][1]["paid_total"] == 1 and view["tracks"][2]["owner_total"] == 1
    assert view["contract_summary"]["after_measure"] == {"sound": ["test_sync"]}
    live["approval"] = {"key": "pending"}
    assert evaluation_view(o, plan, live)["tracks"][1]["status"] == "needs_owner"


def test_measurement_cannot_delegate_runtime_setup_to_the_owner(plan_only):
    tree, plan, s = plan_only
    tool = {"kind": "tool", "id": "N1", "what": "FFmpeg 및 FFprobe 실행 파일"}
    s["oneshot"]["design"]["outside"] = [{"id": "X1", "needs": [tool]}]
    for name in ("FFMPEG_PATH", "AUDIO_VENV", "MODEL_DIR", "RENDERER_EXE"):
        with pytest.raises(ValueError, match="에이전트"):
            measure.checked({**plan, "inputs": [{**plan["inputs"][0], "env": name}]}, s, tree)


def test_the_plan_names_each_step_its_copied_value_and_every_outside_call(plan_only):
    tree, plan, s = plan_only
    assert measure.checked(plan, s, tree)["inputs"][1]["env"] == ENV
    short = {**plan, "inputs": [{**plan["inputs"][0], "guide": plan["inputs"][0]["guide"][:2]}]}
    with pytest.raises(ValueError, match="셋 이상"):
        measure.checked(short, s, tree)
    uncopied = {**plan, "inputs": [{**plan["inputs"][0], "guide": [plan["inputs"][0]["guide"][0]] * 3}]}
    with pytest.raises(ValueError, match="copy"):
        measure.checked(uncopied, s, tree)
    blind = {**plan, "inputs": [{**plan["inputs"][0], "guide": [{"window": "브라우저", "do": "누른다"}] * 3}]}
    with pytest.raises(ValueError, match="see"):
        measure.checked(blind, s, tree)
    with pytest.raises(ValueError, match="health"):
        measure.checked({**plan, "serve": {**plan["serve"], "health": "http://example.com/health"}}, s, tree)
    for name in ("PATH", "TMP", "TEMP", "TMPDIR", "PYTHONUNBUFFERED", "PSMODULEPATH", "ONESHOT_RUNTIME_TOOLS",
                 "PWD", "IFS", "OPTIND", "PPID", "SHLVL", "POSIXLY_CORRECT", "BASH_ENV", "BASH_VERSION"):   # and sh's
        with pytest.raises(ValueError, match="띄우는 쪽이 정하는"):
            measure.checked({**plan, "inputs": [{**plan["inputs"][1], "env": name}]}, s, tree)
    s["oneshot"]["design"]["outside"] = [{"id": "X1"}]
    with pytest.raises(ValueError, match="X1"):   # a real call the measurement never reaches
        measure.checked(plan, s, tree)


def test_excluded_calls_allows_design_backed_exclusions_and_rejects_unbacked_or_missing_calls(plan_only):
    tree, plan, s = plan_only
    s["requirements"] = [{"id": "R1"}, {"id": "R4"}]
    s["oneshot"]["design"]["outside"] = [{"id": "X1"}, {"id": "X2"}, {"id": "X3"}, {"id": "X4"}]
    s["oneshot"]["design"]["assumptions"] = [{"id": "A2"}]
    metrics = [{**plan["metrics"][0], "calls": ["X1", "X4"]}]
    exclusions = [
        {"call": "X2", "basis": ["R4", "A2"], "why": "이번 검증은 기본 모델 X1만 실측한다", "checked_by": "계약 테스트 T4"},
        {"call": "X3", "basis": ["R4", "A2"], "why": "유료 Anthropic 실측 제외", "checked_by": "계약 테스트 T4"},
    ]
    valid = {**plan, "metrics": metrics, "excluded_calls": exclusions}
    (tree / ".wiki").mkdir()
    (tree / ".wiki/measure.json").write_text(json.dumps(valid, ensure_ascii=False), encoding="utf-8")
    parsed = measure.planned(tree, s)
    assert [e["call"] for e in parsed["excluded_calls"]] == ["X2", "X3"]

    # Even a separately executed evaluation cannot authorize an episode exclusion.
    evaluation = dict(id="score", what="평가", env=[], command="python score.py {out}", calls=["X3"],
                      minutes=5, artifacts=[dict(id="score", path="score.json", kind="json")])
    assert measure.checked(dict(valid, pre_measure=[evaluation]), s, tree)["excluded_calls"] == parsed["excluded_calls"]
    with pytest.raises(ValueError, match="X3"):
        measure.checked(dict(valid, pre_measure=[evaluation], excluded_calls=exclusions[:1]), s, tree)

    # Missing required live call (X4) or undeclared exclusion (X3) is still rejected.
    with pytest.raises(ValueError, match="X4"):
        measure.checked({**valid, "metrics": [{**plan["metrics"][0], "calls": ["X1"]}]}, s, tree)
    with pytest.raises(ValueError, match="X3"):
        measure.checked({**valid, "excluded_calls": [exclusions[0]]}, s, tree)

    # Unbacked, unknown, empty, duplicate, or overlapping exclusions are rejected.
    bad_cases = [
        ([{**exclusions[0], "basis": []}], "basis"),
        ([{**exclusions[0], "basis": ["R99"]}], "basis"),
        ([{**exclusions[0], "why": "   "}], "why"),
        ([{**exclusions[0], "checked_by": ""}], "checked_by"),
        ([{**exclusions[0], "call": "X9"}], "call"),
        ([exclusions[0], exclusions[0]], "중복"),
        ([{**exclusions[0], "call": "X1"}], "이미"),
    ]
    for bad, pat in bad_cases:
        with pytest.raises(ValueError, match=pat):
            measure.checked({**valid, "excluded_calls": bad}, s, tree)


@pytest.mark.skipif(not all(shutil.which(n) for n in ("ffmpeg", "ffprobe")), reason="requires FFmpeg and FFprobe")
def test_measurement_uses_discovered_binaries_without_owner_paths(at_measure):
    tree, _ = at_measure
    design = o()["design"]
    design["outside"] = [{"id": "X1", "needs": [{"id": "N1", "kind": "tool", "what": "FFmpeg 및 FFprobe 실행 파일"}]}]
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["inputs"] = []
    plan["metrics"][0]["calls"] = ["X1"]
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    write(tree, "measure.py", '''
import json, os, pathlib, subprocess, sys
out = pathlib.Path(sys.argv[1])
tools = {pathlib.Path(p).stem.lower(): p for p in json.loads(os.environ["ONESHOT_RUNTIME_TOOLS"])["N1"]}
wav = out / "clips" / "sample.wav"
wav.parent.mkdir()
subprocess.run([tools["ffmpeg"], "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=1", str(wav)], check=True)
probe = subprocess.check_output([tools["ffprobe"], "-v", "error", "-show_entries", "stream=duration", "-of", "json", str(wav)])
duration = float(json.loads(probe)["streams"][0]["duration"])
(out / "report.json").write_text(json.dumps({"metrics": {"total_ok": duration == 1}}))
''' + CHAPTER_REPORT)
    git(tree, "commit", "-am", "exercise runtime tools")
    oneshot_spec.saved("budget", oneshot={"built_head": git(tree, "rev-parse", "HEAD"), "design": design})
    measure.measure("budget", "owner")
    run = o()["measures"][-1]
    assert run["status"] == "owner" and run["metrics"][0]["ok"]


def test_a_measurement_runs_the_backend_and_its_script_with_the_inputs_and_the_owner_approves(at_measure):
    tree, sent = at_measure
    with pytest.raises(HTTPException, match="M1, M2"):
        measure.start("budget", measure.Start(head=o()["built_head"]))
    given()
    plan = measure.planned(tree, spec(), o()["built_head"])
    plan["episodes"][0]["resources"] = {"ram_gb": 1000}
    with patch.object(measure, "planned", return_value=plan), \
            patch.object(measure.gpu_queue, "launched", wraps=measure.gpu_queue.launched) as launch:
        measure.measure("budget", "owner")
    assert launch.call_args.kwargs["ram_gb"] is None and not launch.call_args.kwargs["floor"]
    run = o()["measures"][-1]
    assert run["status"] == "owner" and run["metrics"][0]["ok"] and run["clips"] == ["sample.wav"]
    assert KEY not in json.dumps(o(), ensure_ascii=False) and f"[{ENV}]" in run["notes"]
    assert release.secret_read(oneshot_needs.name("budget", ENV)) == KEY
    folder = oneshot_spec.store("budget").folder / "measure" / run["folder"]   # what is kept shows no secret
    assert sorted(p.name for p in folder.iterdir()) == ["chapters.json", "clips", "intermediate", "oneshot-script-total.log",
                                                         "oneshot-script-total.log.times", "report.json", "serve.log"]
    assert sorted(p.name for p in folder.parent.iterdir()) == [run["folder"]]   # the script's own folder is gone
    assert not any(KEY in p.read_text(encoding="utf-8", errors="replace") for p in folder.rglob("*.*"))
    assert " ended 0" in (folder / "oneshot-script-total.log.times").read_text(encoding="utf-8")
    assert o()["measure_given"]["BUDGET_URL"]["value"] == "https://example.test/live"
    assert str(measure.clip("budget", run["n"], "sample.wav").path).endswith("sample.wav")
    shown = oneshot_spec.view(spec())["measure"]
    assert [x["given"] for x in shown["plan"]["inputs"]] == [True, True] and "value" not in json.dumps(shown["plan"]["inputs"])
    with pytest.raises(HTTPException, match="판정"):   # the owner listens before another run
        measure.start("budget", measure.Start(head=o()["built_head"]))
    with pytest.raises(HTTPException, match="적는다"):
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"], approve=False))
    with pytest.raises(HTTPException, match="판정할 실측이 없다"):   # a screen showing another run
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"] + 1, approve=True))
    with patch.object(measure.release, "secret_read", lambda name: (_ for _ in ()).throw(OSError("locked"))), \
            pytest.raises(HTTPException, match="읽지 못했다"):   # no note kept behind a mask missing a secret
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"], approve=True, note=f"자연스럽다 {KEY}"))
    assert not o()["measures"][-1].get("owner") and not any(k == spec()["worktree"] for k in measure.work._busy)
    begun, held, save = [], [], measure.oneshot_spec.saved

    def saving(repo, **kw):   # the worktree stays held through the verdict's save: no turn moves HEAD meanwhile
        held.append(any(k == spec()["worktree"] for k in measure.work._busy))
        return save(repo, **kw)
    with patch.object(measure, "commented", lambda *a: f"PR #1 에 실측 기록을 달지 못했다 — 401 {KEY}"), \
            patch("main.oneshot_review.begin", begun.append), patch.object(measure.oneshot_spec, "saved", saving), \
            patch.object(measure.oneshot_build, "built_env", lambda *a: (_ for _ in ()).throw(ValueError("no SDK"))):
        # the note's mask is read apart from the launch toolchain: a toolchain gone since never blocks the verdict
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"], approve=True, note=f"자연스럽다 {KEY}"))
    assert held[0] and not any(k == spec()["worktree"] for k in measure.work._busy)
    assert o()["stage"] == "review" and begun == ["budget"] and o()["measures"][-1]["owner"]["approve"]
    assert "승인한 HEAD" in measure.commented({**spec(), "oneshot": {**o(), "pr1": {"number": 1, "head": "old"}}},
                                          o()["measures"][-1])
    calls = []

    def github(cmd, *a, **k):   # GitHub's PR #1 shows a newer HEAD pushed from elsewhere
        calls.append(cmd[:3])
        return subprocess.CompletedProcess(cmd, 0, "f" * 40 + "\n", "")
    with patch.object(measure.specs, "sh", github):
        assert "승인한 HEAD" in measure.commented(spec(), o()["measures"][-1])
    assert calls == [["gh", "pr", "view"]]   # never commented
    with patch.object(measure.oneshot_publish.tempfile, "NamedTemporaryFile", lambda *a, **k: (_ for _ in ()).throw(
            OSError("temp volume full"))):   # a failed body file is a failed comment, never a stranded review
        assert "달지 못했다" in measure.commented(spec(), o()["measures"][-1])
    assert KEY not in json.dumps(o(), ensure_ascii=False) and "401" in o()["measures"][-1]["comment_error"]
    from main import oneshot_review
    assert "자연스럽다" in oneshot_review.measured_text(o(), run["head"])


EPISODES = '''import json, os, pathlib, sys

if sys.platform == "win32" and os.environ["ONESHOT_MEASURE"] == "auto":
    import ctypes
    u, name = ctypes.windll.user32, ctypes.create_unicode_buffer(256)
    u.GetUserObjectInformationW(u.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId()), 2, name, 512, None)
    assert name.value.startswith("wiki-look-"), name.value
out, episode = pathlib.Path(sys.argv[1]), os.environ["ONESHOT_EPISODE"]
eid = os.environ["ONESHOT_EPISODE"]
stage = out / "stages" / eid / "intermediate"
stage.mkdir(parents=True, exist_ok=True)
(stage / "sample.json").write_text(json.dumps(eid))
(out / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id=eid, ok=True)])))
live = os.environ.get("BUDGET_URL") == "https://example.test/live"
metrics = {"total_ok": True} if episode == "first" else {episode + "_ok": live}
(out / "clips").mkdir(exist_ok=True)
(out / "clips" / f"{episode}.wav").write_bytes(b"RIFF")
(out / "report.json").write_text(json.dumps({"metrics": metrics, "notes": "에피소드 " + episode}), encoding="utf-8")
'''


def test_report_validates_latency_and_masks_scenario_evidence(tmp_path):
    from main.oneshot_kept import measured_text

    ep = {"id": "core", "what": "응답", "metrics": ["ok"], "minutes": 1, "max_step_seconds": 2}
    for bad in (0, -1, True, None, "1", math.inf, math.nan):
        with pytest.raises(ValueError, match="max_step_seconds"):
            oneshot_measure_plan.episodes_of([{**ep, "max_step_seconds": bad}], ["ok"])
    plan = {"episodes": oneshot_measure_plan.episodes_of([ep], ["ok"]),
            "metrics": [{"id": "ok", "pass": {"op": "==", "value": True}}]}

    def read(**extra):
        write(tmp_path, "report.json", json.dumps({"metrics": {"ok": True}, **extra}))
        return oneshot_measure_plan.report_of(tmp_path, plan, {"private": "[key]", "1324": "[pin]"})

    assert read()["violations"][0]["kind"] == "contract"
    for bad in (-1, True, None, "2", math.inf, math.nan, 1324):
        assert "error" in read(timings={"a": bad})
    assert "error" in read(timings={"a": 2}, violations=[{}])
    for stop in ({"input_error": {"input": "M2", "why": "invalid"}}, {"error": "failed"}):
        violation = read(**stop, timings={"a": 3}, violations=["pollution"])
        assert violation["error"] and "input_error" not in violation
        assert violation["violations"][0] == "pollution" and violation["violations"][1]["kind"] == "latency"
    ok = read(timings={"private": 2, "b": 0}, violations=[])
    assert ok["timings"] == {"[key]": 2, "b": 0} and "error" not in ok
    record = {**ok, "mode": "owner", "head": "h", "status": "owner", "owner": {"approve": True}}
    assert '"timings"' in measured_text({"measures": [record]}, "h")
    bad = read(timings={"private": 3}, violations=["private", {
        "scenario": "private", "kind": "pollution", "detail": "private"}])
    assert bad["error"] and bad["metrics"][0]["ok"] and "private" not in str(bad)
    assert len(bad["violations"]) == 3 and bad["violations"][-1]["kind"] == "latency"


def test_real_episodes_reject_violations_and_latency_despite_passing_metrics(at_measure):
    tree, sent = at_measure
    write(tree, "measure.py", EPISODES.replace('"metrics": metrics,', '''
        "metrics": metrics, "timings": {"query": 2.5},
        "violations": (["recall_collapse"] if episode == "second" else []),'''))
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["metrics"].append({"id": "second_ok", "what": "두 번째", "requirements": ["R1"], "pass": {"op": "==", "value": True}})
    plan["episodes"] = [{"id": "first", "what": "첫째", "metrics": ["total_ok"], "minutes": 1, "max_step_seconds": 3},
                        {"id": "second", "what": "둘째", "metrics": ["second_ok"], "minutes": 1, "max_step_seconds": 2}]
    write(tree, ".wiki/measure.json", json.dumps(debugging(plan), ensure_ascii=False))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "measure every step")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "만들었다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    given()
    measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "failed" and run["episode"] == "second" and all(m["ok"] for m in run["metrics"])
    assert run["timings"] == {"first.query": 2.5, "second.query": 2.5}
    assert run["timing_limits"] == {"first.query": 3, "second.query": 2}
    assert measure.rrsi.measured_score(run)["worst_latency_ratio"] == 1.25
    assert run["violations"][0] == "recall_collapse" and run["violations"][1]["kind"] == "latency"
    assert all(key in sent[-1][2] for key in ("recall_collapse", "max_step_seconds", "second.query"))


def test_a_failed_episode_stops_there_the_next_measurement_starts_from_it_and_a_whole_pass_follows(at_measure):
    tree, sent = at_measure   # the owner, 2026-12-01: fix the failed episode and run again from it, never all of it
    write(tree, "measure.py", EPISODES)
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["metrics"].append({"id": "second_ok", "what": "두 번째", "requirements": ["R1"], "pass": {"op": "==", "value": True}})
    plan["episodes"] = [{"id": "first", "what": "첫째", "metrics": ["total_ok"], "minutes": 1},
                        {"id": "second", "what": "둘째", "metrics": ["second_ok"], "minutes": 1}]
    write(tree, ".wiki/measure.json", json.dumps(debugging(plan), ensure_ascii=False))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "episodes")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})
    check(tree, "만들었다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    given(url="https://example.test/other")
    gate, bounds = specs.gate, []   # the owner, 2026-12-01: no clock on the work, only a silent command is a hang
    with patch.object(specs, "gate", lambda *a, **k: bounds.append((k["timeout"], k.get("idle"))) or gate(*a, **k)):
        measure.measure("budget")
    assert bounds == [(math.inf, 60), (math.inf, 60)]
    run = o()["measures"][-1]
    assert run["mode"] == "auto" and run["status"] == "failed" and run["from"] == "first" and run["episode"] == "second"
    assert run["episodes"] == [{"id": "first", "ok": True}, {"id": "second", "ok": False}]
    assert {m["id"]: m["value"] for m in run["metrics"]} == {"total_ok": True, "second_ok": False}
    assert o()["episode_from"] == "second" and "stopped in `second`" in sent[-1][2]

    wholes = []   # fixed (here: the input): the next measurement runs from `second` only
    oneshot_spec.saved("budget", oneshot={"working": None, "fix": None})
    given()
    with patch.object(measure, "whole", wholes.append):
        measure.measure("budget")
    run = o()["measures"][-1]
    assert run["status"] == "episodes" and run["from"] == "second" and run["episodes"] == [{"id": "second", "ok": True}]
    assert [m["id"] for m in run["metrics"]] == ["second_ok"] and not o()["episode_from"] and wholes == ["budget"]

    measure.measure("budget")   # the whole pass, from the first episode
    run = o()["measures"][-1]
    assert run["status"] == "passed" and run["from"] == "first" and [e["ok"] for e in run["episodes"]] == [True, True]
    assert sorted(run["clips"]) == ["first.wav", "second.wav"] and measure.next_mode(o()) == "owner"


def test_manual_stages_chain_before_any_full_measurement(at_measure):
    tree, _ = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf8"))
    stages = ["read", "parse", "check"]
    plan["chapters"] = [dict(id=k, title="단계 확인", owns=[k+".txt"], episode="total",
                             artifacts=[dict(kind="text", path=f"stages/{k}/intermediate/value.txt")],
                             stage_command=plan["measure"]["command"], cache_key_inputs=["BUDGET_URL"],
                             metrics=["total_ok"] if i == 2 else [], depends_on=stages[max(i-1, 0):i])
                        for i, k in enumerate(stages)]
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    for k in stages:
        write(tree, k + ".txt", k)
    write(tree, "measure.py", SCRIPT.split('eid =')[0] + """
key = os.environ["ONESHOT_CHAPTER_ID"]
inputs = json.loads(os.environ["ONESHOT_STAGE_IN"])
upstream = {"parse": "read", "check": "parse"}.get(key)
if upstream:
    entry = inputs[upstream]
    assert entry.startswith("checkpoints/")
    folder = pathlib.Path(os.environ["ONESHOT_STAGE_CACHE_DIR"]) / entry
    assert (folder / "intermediate/value.txt").read_text() == upstream
stage = pathlib.Path(os.environ["ONESHOT_STAGE_OUT"]) / key / "intermediate"
stage.mkdir(parents=True)
(stage / "value.txt").write_text(key)
(out / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id=key, ok=True)])))
(out / "report.json").write_text(json.dumps(dict(metrics={"total_ok": True} if key == "check" else {})))
""")
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "Isolate stages")
    head = git(tree, "rev-parse", "HEAD").strip()
    oneshot_spec.saved("budget", oneshot={"built_head": head})
    given()
    for key in stages:
        measure.measure("budget", "auto", key)
        test = o()["stage_tests"][-1]
        assert test["chapter_id"] == key and test["stage_passed"], test
    assert not o().get("measures") and not measure.measured(o(), head) and not measure.ready_for_review(o())
    root = oneshot_spec.store("budget").folder / "stage-cache"
    assert len(list((root / "checkpoints").glob("*/.stage-done"))) == 3
    assert not list(root.glob("*/.stage-done"))


def test_isolated_stage_runs_real_script_before_whole_regression(at_measure):
    tree, sent = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf8"))
    plan["chapters"] = [dict(id=k, title="결과 확인", owns=[k+".txt"], episode="total",
                             artifacts=[dict(kind="text", path=f"stages/{k}/intermediate/data.txt")],
                             stage_command=plan["measure"]["command"], cache_key_inputs=["BUDGET_URL"],
                             metrics=["total_ok"] if i else [], depends_on=["read"] if i else [])
                        for i, k in enumerate(("read", "check"))]
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    write(tree, "read.txt", "immutable")
    write(tree, "measure.py", SCRIPT + """
isolated = os.getenv("ONESHOT_CHAPTER_ID")
if isolated:
    assert isolated == 'check'
    source = pathlib.Path(os.environ["ONESHOT_STAGE_CACHE_DIR"]) / json.loads(os.environ["ONESHOT_STAGE_IN"])["read"]
    assert (source / 'intermediate/data').read_text() == "cached"
else:
    path = pathlib.Path(os.environ["ONESHOT_STAGE_OUT"]) / "read/intermediate"
    path.mkdir(parents=True)
    (path / "data").write_text("cached")
    (path / "data.txt").write_text("cached")
stage = out / "stages/check/intermediate"
stage.mkdir(parents=True)
(stage / "data.txt").write_text("checked")
ok = pathlib.Path("check.txt").read_text().strip() == "fixed"
rows = [] if isolated else [dict(id="read", ok=True)]
rows.append(dict(id="check", ok=ok))
(out / "chapters.json").write_text(json.dumps(dict(chapters=rows)))
(out / "report.json").write_text(json.dumps(dict(metrics=dict(total_ok=ok))))
""")
    whole = []
    # Seed the automatic handoff with a passing episode before breaking the dependent stage.
    for i, content in enumerate(("fixed", "bad", "still bad", "fixed")):
        write(tree, "check.txt", content)
        git(tree, "add", "-A")
        git(tree, "commit", "-m", content)
        head = git(tree, "rev-parse", "HEAD").strip()
        oneshot_spec.saved("budget", oneshot={"working": None, "fix": None, "built_head": head})
        if not i:
            given()
        with patch.object(measure, "whole", whole.append):
            measure.measure("budget", "auto")
        last = o()["measures"][-1]
        assert last.get("chapter_id") == ("check" if i >= 2 else None), last
        if not i:
            assert last["status"] == "passed"
        elif i < 3:
            assert last["status"] == "failed" and not whole and "Repair this upstream chapter first: check" in sent[-1][2]
        else:
            assert last["status"] == "episodes" and whole == ["budget"]
    measure.measure("budget")
    assert o()["measures"][-1]["status"] == "passed" and measure.next_mode(o()) == "owner"
    measure.measure("budget", "auto", "check")
    assert o()["stage_tests"][-1]["stage_passed"] and len(o()["measures"]) == 5
    assert measure.next_mode(o()) == "owner"


def test_approved_checkpoint_restart_keeps_failure_and_rechecks_fresh_evidence(at_measure):
    from main import oneshot_stuck, update
    tree, sent = at_measure
    ids = ["packaged_food", "domains", "food"]
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["metrics"] = [{**plan["metrics"][0], "id": eid + "_ok"} for eid in ids]
    plan["episodes"] = [{"id": eid, "what": eid, "metrics": [eid + "_ok"], "minutes": 1} for eid in ids]
    write(tree, ".wiki/measure.json", json.dumps(debugging(plan)))
    write(tree, "measure.py", EPISODES)
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "episodes")
    head = git(tree, "rev-parse", "HEAD")
    state = o()
    case = state["design"]["tests"][0]
    case["after_measure"] = {"episode": "food", "classname": "test_budget", "file": "test_budget.py"}
    pin = ("test_budget", case["test_name"], "test_budget.py")
    failed = dict(n=1, head=head, tests_head=state["tests_head"], mode="auto", episode="food", status="failed",
                  ts=1, folder="m1-old", episodes=[{"id": "domains", "ok": True}, {"id": "food", "ok": False}])
    old = oneshot_spec.store("budget").folder / "measure" / failed["folder"]
    write(old, "proof.txt", "original")
    value = dict(scope="maintenance", changes=[dict(id="measurement_checkpoint_restart", before="", after="restart")])
    entry = dict(ts=2, conflict_key=[case["id"], "plan", head, state["tests_head"], state["design_head"]],
                 answer=dict(kind="person", proposed="spec-update", value=value))
    oneshot_spec.saved("budget", escalations=[entry], oneshot=dict(
        built_head=head, design=state["design"], pr1={"head": head}, measures=[failed], episode_from="food",
        measure_fails=1, fix="measure", stopped={"reason": "block"}, told=[]))
    given()
    oneshot_stuck.apply("budget", oneshot_stuck.Shown(ts=2))
    assert not oneshot_stuck.maintenance_state(spec())["can_confirm_ready"]
    with pytest.raises(HTTPException, match="유지보수"):
        oneshot_spec.resume("budget", oneshot_spec.Resume(confirm_ready=True))
    with pytest.raises(HTTPException, match="유지보수"):
        oneshot_spec.resume("budget")
    with patch.object(update, "STARTED", "updated"):
        oneshot_spec.saved("budget", oneshot={"tests_head": "different"})
        with pytest.raises(HTTPException, match="고정 검사"):
            oneshot_spec.resume("budget")
        oneshot_spec.saved("budget", oneshot={"tests_head": state["tests_head"]})
        with patch.object(measure, "measure", lambda repo: oneshot_spec.store(repo).stop("measure", "cut")):
            oneshot_spec.resume("budget")
            measure.oneshot._workers["spec:budget"].join(60)
    assert not o()["episode_from"] and not o()["fix"] and not o()["measure_fails"]

    def check_fresh(tree, run, spec, runner, evidence):
        folder = Path(evidence["ONESHOT_EVIDENCE_DIR"])
        assert not (folder / "proof.txt").exists()
        assert {p.stem for p in (folder / "clips").glob("*.wav")} == set(ids)
        assert evidence["ONESHOT_EPISODE"] == "food" and evidence["ONESHOT_EVIDENCE_HEAD"] == head
        assert json.loads(evidence["ONESHOT_CONTRACT_PINS"]) == [list(pin)]
        return [(*pin, "failed")]

    with patch.object(measure.oneshot_build, "junit", check_fresh):
        measure.start("budget", measure.Start(head=head))
        measure.oneshot._workers["spec:budget"].join(60)
    previous, fresh = o()["measures"]
    assert previous == failed and (old / "proof.txt").read_text(encoding="utf-8") == "original"
    assert fresh["n"] == 2 and fresh["mode"] == "auto" and fresh["status"] == "failed"
    assert [e["id"] for e in fresh["episodes"]] == ids and not fresh["episodes"][-1]["contracts_passed"]
    assert o()["episode_from"] == "food" and sent[-1][:2] == ("budget", "build")


def test_bound_ad_plan_keeps_the_repair_first_and_all_following_scenarios_in_order(plan_only):
    tree, plan, s = plan_only
    ads = ["packaged_food", "game", "prepared_food", "franchise", "cosmetics"]
    s["oneshot"]["design"]["tests"] = [{"test_name": k, "depends_on": ["M10"], "after_measure": {
        "episode": k, "classname": "contract", "file": "test.py"}} for k in ads]
    plan["watch"] = {"what": "ad", "output": "watch/ad.mp4", "reference": "watch/photo.jpg"}
    for k in ads:
        plan["metrics"].append({**plan["metrics"][0], "id": k})
        plan["episodes"].append({"id": k, "what": k, "minutes": 1, "metrics": [k],
                                 "evaluation": {"target": "video", "inspection": "ad"}})
    assert measure.checked(debugging(plan), s, tree)["episodes"][-1]["id"] == "cosmetics"
    plan["episodes"].reverse()
    with pytest.raises(ValueError, match="M10"):
        measure.checked(plan, s, tree)


def test_every_metric_sits_in_exactly_one_episode_whose_minutes_only_guard_a_hang(plan_only):
    tree, plan, s = plan_only
    assert measure.checked(plan, s, tree)["episodes"][0]["minutes"] == 1
    for episodes, said in (([], "episodes"), ([{**plan["episodes"][0], "metrics": []}], "metrics"),
                           ([{**plan["episodes"][0], "minutes": 241}], "minutes"),
                           ([plan["episodes"][0], {**plan["episodes"][0], "id": "again"}], "함께"),
                           ([{**plan["episodes"][0], "metrics": ["total_ok", "nothing"]}], "nothing"),
                           ([{**plan["episodes"][0], "metrics": ["total_ok"], "what": " "}], "what")):
        with pytest.raises(ValueError, match=said):
            measure.checked({**plan, "episodes": episodes}, s, tree)
    with pytest.raises(ValueError, match="재는 에피소드가 없다"):
        measure.checked({**plan, "metrics": [*plan["metrics"], {**plan["metrics"][0], "id": "left"}]}, s, tree)


def test_a_failure_at_the_round_cap_goes_to_the_build_agent_when_the_owner_starts_again(at_measure):
    tree, sent = at_measure
    given(url="https://example.test/other")
    from main import oneshot_escalate, oneshot_research, oneshot_review
    measure.measure("budget", "owner")   # the first failure: a reason new since the count started
    assert o()["measure_fails"] == 1 and len(o()["measure_fails_seen"]) == 1
    oneshot_spec.saved("budget", oneshot={"measure_fails": oneshot_review.cap() - 1, "fix": None, "working": None})
    begun = []
    with patch.object(oneshot_research, "begin", lambda repo, check, **kw: begun.append(check(o()))):
        measure.measure("budget", "owner")   # the same failure at the cap: its cause researched, never parked
    assert begun and o()["working"] == "research" and not o().get("stopped")
    assert o()["auto_research"]["auto"]["kind"] == "measure" and "total_ok" in o()["auto_research"]["direction"]
    oneshot_spec.saved("budget", oneshot={"auto_research": {**o()["auto_research"], "state": "done", "rounds": [
        {"n": 1, "word": "원인: 주소가 방송이 아니다"}]}})
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        oneshot_escalate.resumed("budget")   # the answer goes to the build, the count started again
    assert sent[-1][1] == "build" and "원인: 주소가 방송이 아니다" in sent[-1][2] and o()["measure_fails"] == 0
    oneshot_spec.saved("budget", oneshot={"measure_fails": oneshot_review.cap() - 1, "fix": None, "working": None})
    with patch.object(oneshot_research, "begin", lambda *a: pytest.fail("researched twice")):
        measure.measure("budget", "owner")   # the same failure after its research: the owner's, with the evidence
    assert o()["stage"] == "measure" and "딥서칭 뒤에도" in o()["stopped"]["detail"]
    assert o()["measures"][-1]["status"] == "failed"
    assert oneshot_escalate.counted({"x": 2, "x_seen": ["a"]}, "x", "b") == {"x": 1, "x_seen": ["a", "b"]}
    assert oneshot_escalate.counted({"x": 2, "x_seen": ["a #"]}, "x", "a 7")["x"] == 3   # digits are no progress
    runs = len(o()["measures"])
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        measure.start("budget", measure.Start(head=o()["built_head"], n=runs))
    assert len(o()["measures"]) == runs, "the failed HEAD is never measured again as it is"
    # The build repairs it inside the measurement: the stage, and so the owner's screen, never goes back (plan 13).
    assert o()["stage"] == "measure" and o()["fix"] == "measure" and o()["measure_fails"] == 0 and not o()["stopped"]
    assert o()["working"] == "build" and measure.oneshot_build.turn_stage(o()) == "build"
    assert sent[-1][1] == "build" and "total_ok=False" in sent[-1][2]
    # That failure still last and an input taken back: the one lock scope that would launch a worker reads the
    # failure first, so Start hands it to the build agent and measures nothing. The run is put back at the cap's
    # stop, no repair owed: one owed refuses every press (`[재개]` sends it on).
    oneshot_spec.saved("budget", oneshot={"working": None, "stopped": None, "fix": None})
    measure.take_back("budget", "M1", head=o()["built_head"], env="BUDGET_URL", kind="text")   # an input taken back
    started = []
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)), \
            patch.object(measure.oneshot, "start_worker", lambda *a, **k: started.append(a)):
        measure.start("budget", measure.Start(head=o()["built_head"], n=runs))
    assert not started and o()["stage"] == "measure" and o()["working"] == "build"


def test_a_failed_measurement_or_a_refusal_is_repaired_by_the_build_agent_inside_the_measurement(at_measure):
    tree, sent = at_measure
    given(url="https://example.test/other")
    measure.measure("budget", "owner")
    assert o()["stage"] == "measure" and o()["fix"] == "measure" and o()["measures"][-1]["status"] == "failed"
    assert sent[-1][1] == "build" and "total_ok=False" in sent[-1][2] and "measure.json" in sent[-1][2]
    # The owner, 2026-12-01: every repair fixes the cause, logs everything and rebuilds only what changed, unasked.
    assert all(rule in sent[-1][2] for rule in ("Fix the cause, never the watch", "Every record in the log",
                                                "Rebuild only what changed"))
    # The same HEAD comes back with no commit: refused before any gate, by the build's own check.
    then = check(tree, "고쳤다.\n" + report())
    assert o()["stage"] == "measure" and not o()["attempts"] and then is not None   # sent back, never counted
    then()
    assert "커밋이 하나도 늘지 않았다" in sent[-1][2]
    git(tree, "commit", "--allow-empty", "-m", "fix")
    check(tree, "고쳤다.\n" + report())
    assert o()["stage"] == "measure" and o()["fix"] is None   # passed: the new HEAD is measured, no turn owed
    oneshot_spec.saved("budget", oneshot={"working": None})
    given()
    measure.measure("budget", "owner")
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        measure.decide("budget", measure.Decision(head=o()["built_head"], n=o()["measures"][-1]["n"], note="목소리가 끊긴다"))
    assert o()["stage"] == "measure" and o()["working"] == "build" and "목소리가 끊긴다" in sent[-1][2]
    # A repair stopped on the way (a restart) resumes as a build turn, still at the measurement.
    oneshot_spec.saved("budget", oneshot={"working": None, "stopped": {"reason": "restart", "detail": "x", "state": "measure"}})
    runs = len(o()["measures"])   # another window's Start, of the pass before the refusal, measures nothing
    with pytest.raises(HTTPException) as owed:
        measure.start("budget", measure.Start(head=o()["built_head"], n=runs - 1))
    assert owed.value.status_code == 409 and len(o()["measures"]) == runs and o()["fix"] == "measure"
    turns = len(sent)
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        oneshot_spec.resume("budget")
    assert len(sent) == turns + 1, "[재개] sends the repair's build turn again, never only clears the stop"
    assert o()["stage"] == "measure" and sent[-1][1] == "build" and "목소리가 끊긴다" in sent[-1][2]


def test_a_sentence_the_owner_keeps_in_a_text_input_reaches_the_build_in_their_words(at_measure):
    _, sent = at_measure
    words = "주소는 프로그램이 스스로 찾아야 한다."
    given(url=words)
    measure.measure("budget", "owner")
    last = o()["measures"][-1]
    assert o()["stopped"]["reason"] == "measure-input" and last["input_error"]["input"] == "M1"
    measure.start("budget", measure.Start(head=o()["built_head"], n=last["n"]))
    assert o()["working"] == "build" and f"> {words}" in sent[-1][2], "the owner's sentence, not only the script's why"
    # A repair stopped on the way, the text changed meanwhile: `[재개]` quotes the words that were measured.
    oneshot_spec.saved("budget", oneshot={"working": None, "stopped": {"reason": "restart", "detail": "x", "state": "measure"}})
    measure.give("budget", "M1", measure.Value(value="나중에 바꾼 문장", head=o()["built_head"], env="BUDGET_URL", kind="text"))
    turns = len(sent)
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        oneshot_spec.resume("budget")
    assert len(sent) == turns + 1 and f"> {words}" in sent[-1][2] and "나중에 바꾼 문장" not in sent[-1][2]


def test_a_text_dispute_saved_before_its_words_were_kept_is_measured_once_more(at_measure):
    _, sent = at_measure
    words = "주소는 프로그램이 스스로 찾아야 한다."
    given(url=words)
    measure.measure("budget", "owner")
    runs = o()["measures"]
    old = {k: v for k, v in runs[-1]["input_error"].items() if k != "given"}   # what an earlier version saved
    oneshot_spec.saved("budget", oneshot={"measures": [*runs[:-1], {**runs[-1], "input_error": old}]})
    turns = len(sent)
    with patch.object(measure, "launch", lambda *a: oneshot_spec.saved("budget", oneshot={"measured": True}) and None):
        measure.start("budget", measure.Start(head=o()["built_head"], n=runs[-1]["n"]))
    assert o().get("measured") and len(sent) == turns and o()["working"] != "build", "measured, not sent quoteless"


def test_a_repair_an_earlier_version_sent_quoteless_goes_back_to_the_owners_question_at_start_up(at_measure):
    _, sent = at_measure
    given(url="주소는 프로그램이 스스로 찾아야 한다.")
    measure.measure("budget", "owner")
    runs = o()["measures"]
    old = {k: v for k, v in runs[-1]["input_error"].items() if k != "given"}
    oneshot_spec.saved("budget", oneshot={"measures": [*runs[:-1], {**runs[-1], "input_error": old}], "fix": "measure",
                                          "stopped": {"reason": "restart", "detail": "x", "state": "measure"}})
    question = {"reason": "asked", "detail": "어느 쪽인가?", "state": "measure", "turn": "t1"}
    oneshot_spec.saved("budget", oneshot={"stopped": question})
    measure.earlier_text_dispute("budget", o())   # a question the build put to the owner stays theirs to answer
    assert o()["fix"] == "measure" and o()["stopped"] == question
    oneshot_spec.saved("budget", oneshot={"stopped": {"reason": "restart", "detail": "x", "state": "measure"}})
    measure.earlier_text_dispute("budget", o())
    assert o()["fix"] is None and o()["stopped"]["reason"] == "measure-input" and o()["stopped"]["detail"] == old["asked"]


def test_a_kept_words_file_that_is_not_utf8_sends_the_repair_without_the_quote(at_measure):
    _, sent = at_measure
    given(url="주소는 프로그램이 스스로 찾아야 한다.")
    measure.measure("budget", "owner")
    last = o()["measures"][-1]
    (oneshot_spec.store("budget").folder / "measure" / last["folder"] / measure.GIVEN).write_bytes(b"\xff\xfe\xfa")
    turns = len(sent)
    measure.start("budget", measure.Start(head=o()["built_head"], n=last["n"]))
    assert o()["working"] == "build" and len(sent) == turns + 1 and "kept the input as it is" in sent[-1][2]


def test_the_kept_words_live_beside_the_measurement_never_in_its_record(at_measure):
    words = "주소는 프로그램이 스스로 찾아야 한다."
    given(url=words)
    measure.measure("budget", "owner")
    last = o()["measures"][-1]
    assert last["input_error"]["given"] is True and words not in json.dumps(last, ensure_ascii=False)
    folder = oneshot_spec.store("budget").folder / "measure" / last["folder"]
    assert (folder / measure.GIVEN).read_text(encoding="utf-8") == words


def test_a_text_input_whose_name_looks_like_a_credential_is_not_masked_as_one(at_measure):
    words = "작성자는 프로그램이 스스로 찾아야 한다"
    oneshot_spec.saved("budget", oneshot={"measure_given": {"AUTHOR_NAME": {"value": words, "what": "작성자"}}})
    plan = {"inputs": [{"id": "M1", "what": "작성자", "kind": "text", "env": "AUTHOR_NAME"}]}
    env, hide = measure.env_of(spec(), plan, {"OTHER_TOKEN": "t" * 12})
    assert env["AUTHOR_NAME"] == words and words not in hide and "t" * 12 in hide
    # A text input the owner has not given leaves what the name held a credential, masked as before.
    unsupplied = {"inputs": [*plan["inputs"], {"id": "M2", "what": "토큰", "kind": "text", "env": "OTHER_TOKEN"}]}
    assert "t" * 12 in measure.env_of(spec(), unsupplied, {"OTHER_TOKEN": "t" * 12})[1]


def test_a_secret_inside_the_owners_sentence_stays_masked_on_its_way_to_the_build(at_measure):
    _, sent = at_measure
    given(url=f"키는 {KEY} 이다")
    measure.measure("budget", "owner")
    measure.start("budget", measure.Start(head=o()["built_head"], n=o()["measures"][-1]["n"]))
    turn = sent[-1][2]
    assert KEY not in turn, turn[turn.find(KEY) - 300:turn.find(KEY) + 50]
    assert f"> 키는 [{ENV}] 이다" in turn and KEY not in json.dumps(o()["measures"], ensure_ascii=False)


def test_an_input_the_script_calls_wrong_stops_for_the_owner_and_a_new_value_measures_again_at_once(at_measure):
    from main import oneshot

    tree, sent = at_measure
    given(key=WRONG)
    turns = len(sent)
    measure.measure("budget", "owner")
    last = o()["measures"][-1]
    # The owner's input: the measurement stops and asks them, on its own screen. No build turn, no failure counted.
    assert o()["stage"] == "measure" and o()["stopped"]["reason"] == "measure-input" and len(sent) == turns
    assert last["status"] == "input" and not o().get("measure_fails") and not o().get("fix")
    detail = o()["stopped"]["detail"]
    assert detail.startswith("실측 스크립트가 주인이 넣은 입력 M2(서비스 키)이 틀렸다고 했다")
    assert "한국어로 적지 않았다" in detail and "새 값을 넣으면 바로 다시 잰다" in detail   # the reason was English
    assert WRONG not in json.dumps(o(), ensure_ascii=False)
    # A screen that still shows the start before this result (another window) never answers the question for the owner.
    with pytest.raises(HTTPException) as stale:
        measure.start("budget", measure.Start(head=o()["built_head"], n=last["n"] - 1))
    assert stale.value.status_code == 409 and o()["stopped"]["reason"] == "measure-input" and not o().get("fix")
    # The same value kept: `[실측 시작]` hands the report to the build, which repairs inside the measurement.
    measure.start("budget", measure.Start(head=o()["built_head"], n=last["n"]))
    assert o()["stage"] == "measure" and o()["working"] == "build" and o()["fix"] == "measure"
    assert "kept the input as it is" in sent[-1][2] and "the service refused" in sent[-1][2] and WRONG not in sent[-1][2]
    then = check(tree, "확인했다.\n" + report())   # the kept dispute's HEAD with no commit: sent back, never measured
    assert o()["stage"] == "measure" and o()["working"] == "build" and then is not None
    then()
    assert "커밋이 하나도 늘지 않았다" in sent[-1][2]
    write(tree, "checked.txt", "")
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "check")
    check(tree, "확인했다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    measure.measure("budget", "owner")
    detail = o()["stopped"]["detail"]
    assert o()["stopped"]["reason"] == "measure-input" and "빌드가 확인한 것: 서비스에 직접 물었다 — 서비스의 답: 키 [" in detail
    assert f"[{ENV}]" in detail and WRONG not in json.dumps(o(), ensure_ascii=False)
    # A new value: measured again at once, with no press and no build between.
    turns = len(sent)
    measure.give("budget", "M1", measure.Value(value="https://example.test/live", head=o()["built_head"],
                                               env="BUDGET_URL", kind="text"))   # the same value: still a question
    assert o()["stopped"]["reason"] == "measure-input" and not o().get("working")
    measure.give("budget", "M2", measure.Value(value=KEY, head=o()["built_head"], env=ENV, kind="secret"))
    oneshot._workers["spec:budget"].join(60)
    assert len(sent) == turns and o()["measures"][-1]["status"] == "passed" and o()["measures"][-1]["mode"] == "auto"


def test_a_stop_or_a_set_aside_result_shows_the_owner_its_sentence_masked_whole(at_measure, monkeypatch):
    store, head, hide = oneshot_spec.store("budget"), o()["built_head"], {"비밀 값이": "[K]"}
    measure.decided("budget", store, {"n": 1, "head": head, "mode": "auto", "status": "passed"}, ({ENV}, -1), hide)
    assert o()["measures"][-1]["status"] == "stale" and "비밀 값이" not in json.dumps(o(), ensure_ascii=False)
    monkeypatch.setitem(measure.HALTS, "budget", halted := measure.Halted())
    halted.set()
    measure.decided("budget", store, {"n": 2, "head": head, "mode": "auto", "status": "passed"}, ({ENV}, 0), {"실측을 멈췄다": "[K]"})
    assert "실측을 멈췄다" not in o()["stopped"]["detail"]


def test_a_report_naming_no_declared_input_is_failed_and_the_owner_reads_only_korean_accounts(tmp_path):
    plan = {"inputs": [{"id": "M2", "env": "K", "what": "키", "kind": "secret"}],
            "metrics": [{"id": "ok", "person": False, "pass": {"op": "==", "value": True}}]}

    def read(bad, hide=None):
        (tmp_path / "report.json").write_text(json.dumps({"input_error": bad, "metrics": {"ok": True}}), encoding="utf-8")
        return measure.report_of(tmp_path, plan, hide or {})

    long = "sk-" + "5" * 60   # a secret longer than any cut: none of the script's words is repeated
    assert read({"input": long, "why": "x"}, {long: "[K]"}) == read({"input": "M9", "why": "x"}) and "error" in read({})
    assert "error" in read({"input": "M2"}) and "error" in read(None)   # never a passing report around it
    assert "error" in read({"input": "M2", "why": " \n"})   # no reason is no dispute
    told = {"how": "서비스에 직접 물었다", "answer": "그런 키는 없다고 했다"}
    for checked in ("서비스가 모른다고 했다", {"how": "  ", "answer": " "}, {"how": "asked the API 가", "answer": "no 나"},
                    {"how": "확인", "answer": "없다"}, {"how": told["how"]}, {**told, "how": "가나다라 サービスに直接問い合わせた"},
                    {**told, "how": "서비스에 직접 물었다" * 60}):   # no Korean account of a check and its answer, whole
        asked = read({"input": "M2", "why": "x", "checked": checked})["input_error"]["asked"]
        assert "빌드가 확인한 것" not in asked and "한국어로 적지 않았다" in asked and "새 값을 넣으면" in asked
    assert "스크립트가 적은 이유: 방송이 지금 켜져 있지 않다" in read({"input": "M2", "why": "방송이 지금 켜져 있지 않다"})[
        "input_error"]["asked"]   # a Korean reason the owner reads as written
    secret = "M2(키)이 틀렸다고"   # a secret spanning the server's words and the input's id
    shown = read({"input": "M2", "why": "x", "checked": told}, {secret: "[K]"})["input_error"]
    assert secret not in shown["asked"] and "[K]" in shown["asked"] and shown["kind"] == "secret"
    assert "빌드가 확인한 것: 서비스에 직접 물었다 — 서비스의 답: 그런 키는 없다고 했다" in shown["asked"]


def test_a_metric_passes_only_on_a_value_of_its_own_kind_and_an_empty_clip_is_none(tmp_path):
    plan = {"metrics": [{"id": "gaps", "pass": {"op": "==", "value": 0}},
                        {"id": "voice", "pass": {"op": "==", "value": True}}]}

    def oks(values):
        (tmp_path / "report.json").write_text(json.dumps({"metrics": values}), encoding="utf-8")
        return [row["ok"] for row in measure.report_of(tmp_path, plan, {})["metrics"]]

    assert oks({}) == oks({"gaps": None, "voice": None}) == [False, False]   # nothing observed fails
    assert oks({"gaps": False, "voice": 1}) == [False, False]   # `False == 0` and `1 == True` pass nothing
    assert oks({"gaps": 0, "voice": True}) == [True, True]
    (tmp_path / "clips").mkdir()
    (tmp_path / "clips" / "empty.wav").write_bytes(b"")
    (tmp_path / "clips" / "said.wav").write_bytes(b"RIFF")
    assert measure.clips_of(tmp_path, {}) == ["said.wav"]   # a clip with nothing in it is none


def test_the_backend_that_never_answers_fails_the_measurement(at_measure):
    tree, sent = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["serve"]["command"] = f'"{sys.executable}" -c "pass"'
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    git(tree, "commit", "-am", "broken serve")
    oneshot_spec.saved("budget", oneshot={"built_head": git(tree, "rev-parse", "HEAD")})
    given()
    measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "failed" and "떠 있지 않고 끝났다" in o()["measures"][-1]["error"]


def test_the_end_of_a_startup_log_is_cut_only_after_its_secrets_are_masked(tmp_path):
    (log := tmp_path / "serve.log").write_text("start sk-secret-value end", encoding="utf-8")
    assert measure.tail(log, {"sk-secret-value": "[K]"}, size=8) == "[K] end"   # never a fragment of the value
    log.write_text(json.dumps({"key": 'sk-"q\\uote'}), encoding="utf-8")   # logged as JSON: its escaped spelling
    hide = measure.spelled({'sk-"q\\uote': "[K]"})   # as `env_of` gives it
    assert "uote" not in measure.tail(log, hide) and "[K]" in measure.tail(log, hide)
    for written in (b"start sk-line\r\nend-part done", b"start sk-line\r\r\nend-part done"):   # read as text; and
        log.write_bytes(written)                                    # a Windows text-mode write before the read
        assert "end-part" not in measure.tail(log, measure.spelled({"sk-line\r\nend-part": "[K]"}))


def test_the_running_card_drops_the_cut_off_once_the_script_returns_or_raises(at_measure):
    given()
    seen = []

    def gate(*a, **k):
        seen.append(dict(measure.RUNNING["budget"]))
        if len(seen) > 1:
            raise OSError("the script could not start")
        return 0, "", ""

    with patch.object(measure.specs, "gate", gate):
        for _ in range(2):   # returned, then raised
            measure.measure("budget", "owner")
            assert measure.RUNNING["budget"]["cut"] is None and measure.RUNNING["budget"]["ended"]
    assert all(s["cut"] and not s["ended"] for s in seen)   # while it ran, its cut-off was shown


def test_the_scripts_output_is_masked_in_the_same_spellings_as_the_backend_log(at_measure, tmp_path):
    given()
    seen = []
    with patch.object(measure, "spelled", lambda hide: {**hide, "escaped-form": "[E]"}), \
            patch.object(measure.specs, "gate", lambda *a, **k: seen.append(k["hide"]) or (1, "", "")):
        measure.measure("budget", "owner")
    assert seen and seen[0].get("escaped-form") == "[E]" and KEY in seen[0]
    secret = 'sk-"q\\uote'   # a diagnostic serialized inside the report's notes keeps its escape
    (tmp_path / "report.json").write_text(json.dumps({"metrics": {}, "notes": json.dumps({"key": secret})}),
                                          encoding="utf-8")
    found = json.dumps(measure.report_of(tmp_path, {"metrics": []}, measure.spelled({secret: "[K]"})))
    assert "uote" not in found and "[K]" in found


def test_an_input_goes_only_into_the_box_the_owner_saw_and_a_design_secret_is_never_text(at_measure):
    tree, _ = at_measure
    head = o()["built_head"]
    with pytest.raises(HTTPException, match="바뀌었다"):   # a screen from before the plan renamed M2
        measure.give("budget", "M2", measure.Value(value=KEY, head=head, env="BUDGET_URL", kind="text"))
    with pytest.raises(HTTPException, match="바뀌었다"):
        measure.take_back("budget", "M2", head=head, env=ENV, kind="text")
    with pytest.raises(HTTPException, match="바뀌었다"):   # the same box, from the plan of an earlier build
        measure.give("budget", "M2", measure.Value(value=KEY, head="0" * 40, env=ENV, kind="secret"))
    # The plan shown is the built HEAD's, whatever the tree holds now.
    write(tree, ".wiki/measure.json", "{")
    assert oneshot_spec.view(spec())["measure"]["plan"]["inputs"][1]["env"] == ENV
    git(tree, "checkout", "--", ".wiki/measure.json")
    assert "measure_given" not in o() or ENV not in o()["measure_given"]
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    s = spec()
    with patch.object(measure.oneshot_needs, "secret_needs", lambda spec: [("N1", {"env": ENV, "kind": "secret"})]):
        text = {**plan, "inputs": [plan["inputs"][0], {**plan["inputs"][1], "kind": "text"}]}
        with pytest.raises(ValueError, match="비밀 값"):
            measure.checked(text, s, tree)
    with pytest.raises(ValueError, match="목록"):
        measure.checked({**plan, "metrics": {"x": 1}}, s, tree)
    bad_op = {**plan, "metrics": [{**plan["metrics"][0], "pass": {"op": [], "value": 1}}]}
    with pytest.raises(ValueError, match="pass"):
        measure.checked(bad_op, s, tree)
    # The one command given `{out}` is the measurement (plan 15b): it is the chain's last.
    command = plan["measure"]["command"]
    early = {**plan, "measure": {**plan["measure"], "command": f"{command} && {command.replace('{out}', 'done')}"}}
    with pytest.raises(ValueError, match="마지막 명령"):
        measure.checked(early, s, tree)


def test_a_tree_that_moves_while_it_is_measured_is_repaired_at_the_measurement_and_resumes_with_its_reason(at_measure):
    tree, sent = at_measure
    given()
    calls = []

    def moved(*a):   # the tree held still before the run, and moved during it
        calls.append(1)
        return "" if len(calls) == 1 else "stray.txt 가 새로 생겼다"

    from main import oneshot_review

    passed = {"n": 1, "head": o()["built_head"], "mode": "auto", "status": "passed", "results": {}}   # the server's own
    oneshot_spec.saved("budget", oneshot={"measures": [passed]})
    assert measure.next_mode(o()) == "owner"
    with patch.object(oneshot_review, "moved", moved), \
            patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        measure.measure("budget", "owner")
    assert o()["stage"] == "measure" and o()["fix"] == "moved" and o()["working"] == "build"   # never back a stage
    # The pass of the tree that moved stands for nothing: a repair that keeps the HEAD is measured by the machine.
    assert o()["measures"][-1]["status"] == "stale" and measure.next_mode(o()) == "auto"
    assert sent[-1][1] == "build" and "stray.txt" in sent[-1][2] and "worktree moved" in sent[-1][2]
    oneshot_spec.saved("budget", oneshot={"working": None, "stopped": {"reason": "restart", "detail": "x", "state": "measure"}})
    turns = len(sent)
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        oneshot_spec.resume("budget")
    assert len(sent) == turns + 1 and "stray.txt" in sent[-1][2]   # the resumed turn is told why, as the first was
    for pressed in (1, 2):   # a stop before the worker's first check, or while its last one runs, holds
        oneshot_spec.saved("budget", oneshot={"working": None, "fix": None, "stopped": None})
        calls.clear()
        measure.HALTS["budget"] = measure.Halted()

        def stopping(*a, pressed=pressed):
            calls.append(1)
            if len(calls) == pressed:
                measure.stop("budget")
            return "stray.txt 가 새로 생겼다" if len(calls) == pressed else ""

        turns = len(sent)
        try:
            with patch.object(oneshot_review, "moved", stopping), \
                    patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
                measure.measure("budget", "owner")
        finally:
            measure.HALTS.pop("budget", None)
        assert len(sent) == turns and o()["stopped"]["reason"] == "measure" and "멈췄다" in o()["stopped"]["detail"]
        assert o()["working"] != "build" and not o().get("fix")


def test_an_input_question_waits_for_its_measurement_to_end_and_counts_only_what_the_measurement_reads(at_measure):
    from main import oneshot

    given()
    head, n = o()["built_head"], len(o().get("measures") or []) + 1
    bad = {"input": "M2", "env": ENV, "what": "서비스 키", "kind": "secret", "why": "no", "asked": "물음"}
    asked = {"n": n, "head": head, "mode": "auto", "status": "input", "input_error": bad}
    stop = {"reason": "measure-input", "detail": "물음", "state": "measure"}
    oneshot_spec.saved("budget", oneshot={"measures": [*(o().get("measures") or []), asked], "input_since": 0,
                                          "working": None, "stopped": stop})
    # A credential no measurement reads, forgotten: the owner's question stands as it was.
    unused = f"UNUSED_KEY_{os.getpid()}"
    release.secret_write(oneshot_needs.name("budget", unused), "x" * 12)
    oneshot_needs.forget("budget", unused)
    assert measure.kept_input(o(), o()["measures"][-1]) and o()["stopped"]["reason"] == "measure-input"
    # A new value while the measurement that asked still lets the tree go: measured once that one has ended.
    oneshot_spec.saved("budget", oneshot={"input_since": n})
    ending = threading.Thread(target=threading.Event().wait, args=(0.5,))
    ending.start()
    oneshot._workers[oneshot_spec.store("budget").key] = ending
    started = []
    with patch.object(measure.oneshot, "start_worker", lambda *a: started.append(ending.is_alive())):
        measure.remeasure("budget")
    assert started == [False]
    # A second answer that waited too finds the first one's measurement running: nothing more, and no refusal.
    oneshot_spec.saved("budget", oneshot={"working": "measure"})
    with patch.object(measure.oneshot, "start_worker", lambda *a: started.append("again")):
        measure.remeasure("budget")
    assert started == [False]
    # An input an earlier version disputed at its cap (`failed` with `input_error`) is measured again first, its
    # count, the disputes', cleared: the first metric that fails after it is one failure.
    oneshot_spec.saved("budget", oneshot={"measures": [*o()["measures"][:-1], {**asked, "status": "failed"}],
                                          "stopped": None, "working": None, "measure_fails": 3})
    launched = []
    with patch.object(measure, "launch", lambda *a: launched.append(1)), \
            patch.object(measure.oneshot_build, "send", lambda *a: launched.append("build")):
        measure.start("budget", measure.Start(head=head))
    assert launched == [1] and o()["stage"] == "measure" and not o().get("fix") and o()["measure_fails"] == 0


def test_a_result_set_aside_when_its_inputs_change_or_the_tree_moves_never_strands_the_run(at_measure):
    tree, sent = at_measure
    given()
    measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "owner"
    head = o()["built_head"]
    routes = (lambda: oneshot_needs.forget("budget", ENV),   # every route: the general one and the boxes
              lambda: measure.give("budget", "M2", measure.Value(value="sk-new", head=head, env=ENV, kind="secret")),
              lambda: measure.take_back("budget", "M2", head=head, env=ENV, kind="secret"))
    for n, change in enumerate(routes):
        with patch.object(measure, "retire", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))), \
                pytest.raises(HTTPException, match="바꾸지 않았다"):   # the result set aside first, or the store kept
            change()
        assert release.secret_read(oneshot_needs.name("budget", ENV)) == KEY and o()["measures"][-1]["status"] == "owner"
        load, reads = measure.specs.load, iter(range(99))
        leading = 1 if n == 0 else 2   # the measure routes read once more to enter the active slice's lane

        def refused(*a, **k):   # the caller's read passes, the set-aside's reread is refused as `specs.load` does
            return None if next(reads) >= leading else load(*a, **k)
        with patch.object(measure.specs, "load", refused), pytest.raises(HTTPException, match="바꾸지 않았다"):
            change()
        assert release.secret_read(oneshot_needs.name("budget", ENV)) == KEY and o()["measures"][-1]["status"] == "owner"
    url = o()["measure_given"]["BUDGET_URL"]["value"]
    for nothing in (lambda: measure.give("budget", "M2", measure.Value(value=KEY, head=head, env=ENV, kind="secret")),
                    lambda: oneshot_needs.forget("budget", "NEVER_GIVEN_KEY"),   # changes nothing: never set aside
                    lambda: measure.give("budget", "M1", measure.Value(value=f" {url} ", head=head, env="BUDGET_URL",
                                                                        kind="text"))):
        with patch.object(measure, "retire", lambda *a, **k: (_ for _ in ()).throw(AssertionError("set aside"))):
            nothing()
        assert o()["measures"][-1]["status"] == "owner"
    with patch.object(measure.release, "secret_read", lambda name: (_ for _ in ()).throw(OSError("locked"))), \
            patch.object(measure, "retire", lambda *a, **k: (_ for _ in ()).throw(AssertionError("set aside"))), \
            pytest.raises(HTTPException, match="읽지 못해") as e:   # whether it would change is unknown: retry
        oneshot_needs.forget("budget", "NEVER_GIVEN_KEY")
    assert e.value.status_code == 409 and o()["measures"][-1]["status"] == "owner"
    with patch.object(measure, "retire", lambda *a, **k: (_ for _ in ()).throw(AssertionError("set aside"))), \
            pytest.raises(HTTPException, match="너무 길다") as e:   # too long for the store: refused before anything
        measure.give("budget", "M2", measure.Value(value="k" * 1281, head=head, env=ENV, kind="secret"))
    assert e.value.status_code == 400 and o()["measures"][-1]["status"] == "owner"
    for refused_by_store in (lambda: measure.give("budget", "M2", measure.Value(value="sk-new", head=head, env=ENV,
                                                                                 kind="secret")),
                             lambda: oneshot_needs.forget("budget", ENV)):   # set aside, then put back
        with patch.object(measure.release, "secret_write", lambda *a: (_ for _ in ()).throw(OSError("denied"))), \
                patch.object(measure.release, "secret_delete", lambda *a: (_ for _ in ()).throw(OSError("denied"))), \
                pytest.raises(HTTPException, match="고치지 못했다"):
            refused_by_store()
        assert release.secret_read(oneshot_needs.name("budget", ENV)) == KEY and o()["measures"][-1]["status"] == "owner"
    with patch.object(oneshot_needs, "written", lambda repo: (_ for _ in ()).throw(PermissionError("busy"))), \
            pytest.raises(HTTPException, match="확인하지 못해") as e:   # the set-aside's file unknown: undone first
        measure.give("budget", "M2", measure.Value(value="sk-new", head=head, env=ENV, kind="secret"))
    assert e.value.status_code == 409 and o()["measures"][-1]["status"] == "owner"
    assert release.secret_read(oneshot_needs.name("budget", ENV)) == KEY and not oneshot_needs.BACK.get("budget")
    with patch.object(measure.release, "secret_write", lambda *a: (_ for _ in ()).throw(OSError("denied"))), \
            patch.object(oneshot_needs, "saved", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))), \
            pytest.raises(HTTPException, match="되돌리지 못했다"):   # nor can the result be put back yet
        measure.give("budget", "M2", measure.Value(value="sk-new", head=head, env=ENV, kind="secret"))
    assert release.secret_read(oneshot_needs.name("budget", ENV)) == KEY and o()["measures"][-1]["status"] == "stale"
    with patch.object(oneshot_needs, "written", lambda repo: (_ for _ in ()).throw(PermissionError("busy"))), \
            pytest.raises(HTTPException, match="되돌리지 못했다"):   # which write the file is, unknown: kept for a retry
        measure.give("budget", "M2", measure.Value(value=KEY, head=head, env=ENV, kind="secret"))
    assert o()["measures"][-1]["status"] == "stale" and oneshot_needs.BACK.get("budget")
    measure.give("budget", "M2", measure.Value(value=KEY, head=head, env=ENV, kind="secret"))   # the retry puts it back
    assert o()["measures"][-1]["status"] == "owner" and not oneshot_needs.BACK.get("budget")
    with patch.object(measure.release, "secret_write", lambda *a: (_ for _ in ()).throw(OSError("denied"))), \
            patch.object(oneshot_needs, "saved", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))), \
            pytest.raises(HTTPException, match="되돌리지 못했다"):
        measure.give("budget", "M2", measure.Value(value="sk-new", head=head, env=ENV, kind="secret"))
    for value in ("https://example.test/other", url):   # saved over it, even back to the same record: never put back
        measure.give("budget", "M1", measure.Value(value=value, head=head, env="BUDGET_URL", kind="text"))
    measure.give("budget", "M2", measure.Value(value=KEY, head=head, env=ENV, kind="secret"))
    assert o()["measures"][-1]["status"] == "stale" and not oneshot_needs.BACK.get("budget")
    oneshot_needs.BACK["budget"] = [(oneshot_needs.written("budget"), {"measures": [*o()["measures"][:-1],
                                                                                 {**o()["measures"][-1], "status": "owner"}]})]
    measure.specs.save(spec())   # the same record saved by another route, as the task editor does: a new file
    measure.give("budget", "M2", measure.Value(value=KEY, head=head, env=ENV, kind="secret"))
    assert o()["measures"][-1]["status"] == "stale" and not oneshot_needs.BACK.get("budget")
    given(key="sk-other-" + "8" * 20)   # a new value while the verdict waits: that result no longer stands
    assert o()["measures"][-1]["status"] == "stale"
    measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "owner"
    shown = oneshot_needs.forget("budget", ENV)   # the general route that removes a secret at any stage
    assert o()["measures"][-1]["status"] == "stale" and shown["measure"]["runs"][-1]["status"] == "stale"
    gate = measure.specs.gate

    def refused(*args, **kwargs):   # a removal refused while the script runs changes nothing it ran with
        with patch.object(measure, "retire", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))), \
                pytest.raises(HTTPException, match="바꾸지 않았다"):
            oneshot_needs.forget("budget", ENV)
        oneshot_needs.forget("budget", "NEVER_GIVEN_KEY")   # nothing there to remove
        oneshot_needs.stored("budget", ENV, KEY)   # the value it ran with, given again
        return gate(*args, **kwargs)
    given()
    with patch.object(measure.specs, "gate", refused):
        measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "owner"

    def changing(*args, **kwargs):   # the value removed while the script runs
        oneshot_needs.forget("budget", ENV)
        return gate(*args, **kwargs)
    given()
    with patch.object(measure.specs, "gate", changing):
        measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "stale" and o()["stage"] == "measure" and not o().get("measure_fails")
    unused = f"UNUSED_KEY_{os.getpid()}"

    def elsewhere(*args, **kwargs):   # a credential no measurement reads, written and removed while the script runs
        oneshot_needs.stored("budget", unused, "x" * 12)
        oneshot_needs.forget("budget", unused)
        return gate(*args, **kwargs)
    given()
    with patch.object(measure.specs, "gate", elsewhere):
        measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "owner", "only what the measurement reads sets its result aside"
    given()
    read = measure.report_of

    def late(*args):   # the value removed after the script, before the result is saved
        oneshot_needs.forget("budget", ENV)
        return read(*args)
    with patch.object(measure, "report_of", late):
        measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "stale"
    given()
    runs = len(o()["measures"])
    oneshot_spec.saved("budget", oneshot={"pr1": {**o()["pr1"], "head": "old"}})   # PR #1 is published first
    with patch.object(measure.oneshot_publish, "published", lambda repo: oneshot_needs.forget("budget", ENV)):
        measure.measure("budget", "owner")   # the value taken back meanwhile: a stop for the owner, no failed run
    assert len(o()["measures"]) == runs and not o().get("measure_fails") and "M2" in o()["stopped"]["detail"]
    assert not list((oneshot_spec.store("budget").folder / "measure").glob("*.raw"))   # no folder made for it
    oneshot_spec.saved("budget", oneshot={"pr1": {**o()["pr1"], "head": o()["built_head"]}})
    given()
    measure.measure("budget", "owner")
    run = o()["measures"][-1]
    write(tree, "stray.txt", "x")   # the tree moved since it was measured
    with patch.object(measure.oneshot_build, "send", lambda *a: sent.append(a)):
        measure.decide("budget", measure.Decision(head=run["head"], n=run["n"], approve=True))
    assert o()["stage"] == "measure" and o()["fix"] == "moved" and o()["working"] == "build"   # never back a stage
    assert o()["measures"][-1]["status"] == "stale" and "moved" in sent[-1][2] and not o()["measures"][-1].get("owner")


def wrote(tmp_path, files: dict) -> Path:
    """A script's own folder holding `files` (a path and its text or bytes)."""

    raw = tmp_path / "m1.raw"
    for name, data in files.items():
        (raw / name).parent.mkdir(parents=True, exist_ok=True)
        (raw / name).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return raw


def kept(raw: Path, hide: dict) -> Path:
    """What a measurement keeps of `raw`, in a new folder; `raw` is gone."""

    out = raw.with_name("m1")
    shutil.rmtree(out, ignore_errors=True)
    assert measure.kept_from(raw, out, hide) == "" and not raw.exists()
    return out


def test_a_kept_report_and_the_clips_folder_show_no_secret_in_any_spelling(tmp_path):
    canary = 'sk-"canary\\' + "9" * 12
    hide = {canary: "[KEY]", "sk-": "[K]"}
    out = kept(wrote(tmp_path, {"report.json": json.dumps({"notes": canary}), "clips/sk-named.wav": b"RIFF",
                                "clips/ok.wav": b"RIFF", "clips/debug.txt": canary, "debug.txt": canary,
                                "serve.log": f"key={json.dumps(canary)}"}), hide)
    assert canary not in json.loads((out / "report.json").read_text(encoding="utf-8"))["notes"]
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == ["clips", "clips/ok.wav", "report.json",
                                                                            "serve.log"]   # nothing else is copied
    assert json.dumps(canary)[1:-1] not in (out / "serve.log").read_text(encoding="utf-8")   # its JSON spelling too
    spelled = "".join(f"\\u{ord(c):04x}" for c in canary)   # every character escaped: decoding brings it back
    out = kept(wrote(tmp_path, {"report.json": '{"notes": "' + spelled + '"}'}), hide)
    assert canary not in json.loads((out / "report.json").read_text(encoding="utf-8"))["notes"]
    raw = wrote(tmp_path, {"report.json": "[" * 5000 + "]" * 5000})   # too deep for the reader
    assert "error" in measure.report_of(raw, {"metrics": []}, hide)
    assert not (kept(raw, hide) / "report.json").exists()
    raw = wrote(tmp_path, {"report.json": b'{"metrics": {}, "notes": "\xb0C"}'})   # a code page, not UTF-8
    assert "error" in measure.report_of(raw, {"metrics": []}, hide)
    assert not (kept(raw, hide) / "report.json").exists()   # never kept after a repair the reader refused
    assert not (kept(wrote(tmp_path, {"clips": canary}), hide) / "clips").exists()   # a file at the folder's path


def test_a_measurement_keeps_no_linked_file_and_one_read_only_file_never_stops_the_cleanup(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "theirs.wav").write_bytes(b"RIFF")
    raw = wrote(tmp_path, {"clips/x": b""})
    (raw / "clips" / "x").unlink()
    os.link(outside / "theirs.wav", raw / "clips" / "linked.wav")   # a second name for a file it did not write
    assert not (kept(raw, {}) / "clips").exists() and (outside / "theirs.wav").exists()
    if sys.platform == "win32":   # a junction needs no privilege on Windows
        raw = wrote(tmp_path, {"report.json": "{}"})
        subprocess.run(["cmd", "/c", "mklink", "/J", str(raw / "clips"), str(outside)], check=True, capture_output=True)
        assert not (kept(raw, {}) / "clips").exists() and (outside / "theirs.wav").exists()   # never followed
    raw = wrote(tmp_path, {"a-debug.txt": "x", "z-debug.txt": "x", "serve.log": "key=sk-1"})
    for name in ("a-debug.txt", "z-debug.txt"):
        os.chmod(raw / name, stat.S_IREAD)
    assert (kept(raw, {"sk-1": "[K]"}) / "serve.log").read_text(encoding="utf-8") == "key=[K]"
    raw = wrote(tmp_path, {})
    raw.mkdir()
    os.link(outside / "theirs.wav", raw / "report.json")   # the report too is never read through a second name
    assert "error" in measure.report_of(raw, {"metrics": []}, {})
    shutil.rmtree(raw)
    if sys.platform == "win32":   # the script's whole folder a junction: never read through, the link removed
        (outside / "report.json").write_text('{"metrics": {}}', encoding="utf-8")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(raw), str(outside)], check=True, capture_output=True)
        assert "error" in measure.report_of(raw, {"metrics": []}, {})
        assert not (kept(raw, {}) / "report.json").exists() and (outside / "report.json").exists()
    held = tmp_path / "served" / "clips"
    held.mkdir(parents=True)
    (held / "ok.wav").write_bytes(b"RIFF")
    os.link(outside / "theirs.wav", held / "other.wav")
    assert measure.plain(held / "ok.wav") and not measure.plain(held / "other.wav")   # what the clip route serves


def test_a_failed_copy_still_removes_the_scripts_folder_and_leaves_no_partial_report(tmp_path):
    from main import oneshot_kept
    raw = wrote(tmp_path, {"report.json": '{"metrics": {}}', "serve.log": "sk-1", "clips/ok.wav": b"RIFF"})
    def partly(src, dst, **_):   # some bytes written, then the disk is full
        Path(dst).write_bytes(b"RI")
        raise OSError("disk full")

    with patch.object(oneshot_kept.shutil, "copyfile", partly):
        why = measure.kept_from(raw, tmp_path / "m1", {"sk-1": "[K]"})
    assert "보관하지 못했다" in why and not raw.exists()   # the copy failed: the raw folder goes all the same
    assert sorted(p.name for p in (tmp_path / "m1" / "clips").iterdir()) == []   # no partial clip, no `.part`
    raw = wrote(tmp_path, {"report.json": '{"metrics": {}}'})
    with patch.object(oneshot_kept.Path, "read_text", lambda *a, **k: (_ for _ in ()).throw(OSError("read fault"))):
        why = measure.kept_from(raw, tmp_path / "m3", {})
    assert "보관하지 못했다" in why   # a failed read is no invalid report: the run stops for the owner
    looked = oneshot_kept.plain

    def unlooked(p, *a):   # the report's own look fails: never taken for a missing report
        if p.name == "report.json":
            raise PermissionError("look")
        return looked(p, *a)

    raw = wrote(tmp_path, {"report.json": '{"metrics": {}}'})
    with patch.object(oneshot_kept, "plain", unlooked):
        why = measure.kept_from(raw, tmp_path / "m5", {})
    assert "보관하지 못했다" in why and not raw.exists()
    raw = wrote(tmp_path, {"serve.log": "sk-1"})
    with patch.object(oneshot_kept, "masked", lambda *a: (_ for _ in ()).throw(MemoryError())):
        why = measure.kept_from(raw, tmp_path / "m6", {"sk-1": "[K]"})
    assert "MemoryError" in why and not raw.exists()   # anything unforeseen: the raw folder goes all the same
    raw = wrote(tmp_path, {"serve.log": "sk-1"})
    with patch.object(oneshot_kept, "spelled", lambda *a: (_ for _ in ()).throw(MemoryError())):
        why = measure.kept_from(raw, tmp_path / "m7", {"sk-1": "[K]"})
    assert "MemoryError" in why and not raw.exists()   # the mask's own setup too
    raw = wrote(tmp_path, {"serve.log": "sk-1"})
    real = oneshot_kept.os.lstat

    def denied(p, *a, **k):   # the raw folder cannot be looked at: never taken for gone
        if Path(p) == raw:
            raise PermissionError("look")
        return real(p, *a, **k)

    with patch.object(oneshot_kept.os, "lstat", denied), patch.object(oneshot_kept.shutil, "rmtree", lambda *a, **k: None):
        assert "지우지 못했다" in oneshot_kept.removed(raw)
    (tmp_path / "measure").mkdir()
    with patch.object(oneshot_kept.os, "scandir", lambda *a: (_ for _ in ()).throw(PermissionError("listing"))):
        why = oneshot_kept.fresh(tmp_path / "measure" / "m4", tmp_path / "measure" / "m4.raw", {})
    assert "읽지 못했다" in why and not (tmp_path / "measure" / "m4.raw").exists()   # never taken for no leftover
    raw = wrote(tmp_path, {"report.json": '{"metrics": {}}'})
    with patch.object(oneshot_kept.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full"))):
        why = measure.kept_from(raw, tmp_path / "m2", {})
    assert why and sorted(p.name for p in (tmp_path / "m2").iterdir()) == []   # no report and no `.part` left


@pytest.mark.parametrize("clean", [True, False])
def test_a_stalled_episode_survives_product_teardown(at_measure, clean):
    given()
    cut = "video:separating stalled for five minutes"

    @contextlib.contextmanager
    def started(*args, **kwargs):
        yield None
        if not clean:
            raise RuntimeError(f"no exit proven for pid 40484 {KEY}")

    with patch.object(measure.product, "started", started), patch.object(measure.oneshot_build, "send"), \
            patch.object(measure.oneshot_measure_episodes, "episodes_run", return_value=(None, "", cut, [])):
        measure.measure("budget", "auto")
    if clean:
        last = o()["measures"][-1]
        assert last["status"] == "failed" and cut in last["error"] and o()["fix"] == "measure"
    else:
        last = o()["cut_measures"][-1]
        assert cut in last["error"]
        for reason in (last["why"], o()["stopped"]["detail"]):
            assert cut in reason and "no exit proven" in reason and KEY not in reason


def test_a_defect_reported_mid_measurement_reaches_the_repair_even_when_the_teardown_fails(at_measure):
    # vtuber-ko-dub 12-01 14:47: the owner's defect stopped the run, its program's end was not proven, the run
    # stopped on that error, and the next start measured the same build again with the defect still waiting.
    from main import oneshot_tell
    given()
    halt = measure.Halted()

    def told_then_failed(*a):
        halt.told = True
        halt.flag()
        raise RuntimeError("PC 프로그램을 끝내지 못했다 — no exit proven for pid 8360")

    handed = []
    with patch.dict(measure.HALTS, {"budget": halt}), patch.object(measure.product, "served", told_then_failed), \
            patch.object(oneshot_tell, "handoff", lambda store: handed.append(store.key) or True):
        measure.measure("budget", "owner")
    assert handed and not o().get("stopped")
    oneshot_spec.saved("budget", oneshot={"working": None, "defects_pending": [{"text": "원음이 들린다"}]})
    sent = []
    with patch.object(measure.oneshot_build, "send", lambda repo, stage, text, held=None: sent.append(stage)):
        measure.start("budget", measure.Start(head=o()["built_head"]))   # never the same build measured again
    assert sent == ["build"] and o()["fix"] == "measure" and o()["working"] == "build"


def test_every_end_without_a_verdict_keeps_what_the_script_printed(at_measure):
    # vtuber-ko-dub 12-02 10:03–10:19: a defect report cut the run, its script's output was dropped and the same
    # number's next run replaced its folder: what those 16 minutes did could not be read.
    from main import oneshot_tell
    given()
    real = measure.oneshot_measure_episodes.specs.gate

    def cut_mid(*a, **k):   # the script runs and prints, then the owner reports a defect
        said = real(*a, **k)
        measure.HALTS["budget"].told = True
        measure.HALTS["budget"].flag()
        return said

    handed = []
    for _ in range(2):   # the same build cut twice: two numbers' worth of folders, neither replaced
        with patch.dict(measure.HALTS, {"budget": measure.Halted()}), \
                patch.object(measure.oneshot_measure_episodes.specs, "gate", cut_mid), \
                patch.object(oneshot_tell, "handoff", lambda store: handed.append(store.key) or True):
            measure.measure("budget", "owner")
    cuts, root = o()["cut_measures"], oneshot_spec.store("budget").folder / "measure"
    assert len(handed) == 2 and not o().get("measures") and [c["n"] for c in cuts] == [1, 1]
    assert cuts[0]["why"] == measure.TOLD and cuts[0]["tail"] and cuts[0]["folder"] != cuts[1]["folder"]
    for c in cuts:
        log = root / c["folder"] / "oneshot-script-total.log"
        output = log.read_text(encoding="utf-8")
        assert output.strip() and KEY not in output
        assert " ended 0" in (root / c["folder"] / "oneshot-script-total.log.times").read_text(encoding="utf-8")
    text = measure.cut_text(oneshot_spec.spec_of("budget"))   # the repair reads why, and what the script printed
    assert measure.TOLD in text and cuts[-1]["tail"][-200:] in text
    # A server that died mid-run left the script's own folder: the next run keeps it, masked, never removes it.
    left = root / "m1-dead.raw"
    left.mkdir()
    (left / "oneshot-script-total.log").write_text(f"10:03 setup failed {KEY}\n", encoding="utf-8")
    assert measure.fresh(root / "m1-x", root / "m1-x.raw", {KEY: "[K]"}) == ""
    kept = next(root.glob("m1-dead-left-*")) / "oneshot-script-total.log"
    assert kept.read_text(encoding="utf-8") == "10:03 setup failed [K]\n" and not left.exists()


def test_a_program_and_script_doing_nothing_are_cut_and_slow_work_never_is(monkeypatch, tmp_path):
    # vtuber-ko-dub 12-02 10:53: setup failed three times, the program kept saying `running` and sat still, and the
    # script waited on it with no bound: half an hour of nothing, ended only by the owner.
    from main import oneshot_state as state
    monkeypatch.setattr(state, "SAMPLE_SECONDS", 0.2)
    monkeypatch.setattr(state, "QUIET_SECONDS", 1.0)
    asleep = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    busy = subprocess.Popen([sys.executable, "-c", "while True: pass"])

    def wrote(ready=False, *tasks):
        (tmp_path / state.STATE).write_text(json.dumps({"ready": ready, "tasks": [
            {"id": i, "state": s, "attempt": 1, "pid": p, "progress": 0, **({"error": "ImportError: umap"} if s ==
                                                                            "failed" else {})}
            for i, s, p in tasks]}), encoding="utf-8")

    def first(watch, script=None, seconds=5.0):   # the first reason within `seconds`, or empty
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if why := watch(script):
                return why
            time.sleep(0.05)
        return ""

    try:
        wrote(False, ("setup/dbs", "done", None))
        members = lambda: [{"pid": asleep.pid}]   # noqa: E731 — the program's job, sitting still
        code, out, cut = specs.gate(f'"{sys.executable}" -c "import time; time.sleep(120)"', tmp_path,
                                    threading.Event(), timeout=60, log=tmp_path / "script.log",
                                    stalled=state.Watch(members, tmp_path, tree=True))
        assert code is None and "아무 일도 하지 않았다" in cut   # cut long before the script's own end
        assert "cut: PC 프로그램과" in (tmp_path / "script.log.times").read_text(encoding="utf-8")
        wrote(False, ("setup/runner-speaker3d", "failed", None))   # a step the program gave up on: at once
        assert "ImportError: umap" in first(state.Watch(members, tmp_path, tree=False), seconds=1)
        # Step A stands still while step B works hard: A is the stop, however busy the program is.
        wrote(False, ("setup/a", "running", asleep.pid), ("setup/b", "running", busy.pid))
        assert "`setup/a`" in first(state.Watch(lambda: [{"pid": busy.pid}], tmp_path, tree=True))
        wrote(False, ("setup/b", "running", busy.pid))   # a step at work, however long, is never a stop
        assert first(state.Watch(lambda: [{"pid": busy.pid}], tmp_path, tree=True), seconds=3) == ""
        wrote(False, ("setup/c", "running", 999_999_9))   # its process is gone
        racing = state.Watch(members, tmp_path, tree=False)
        assert first(racing, seconds=0.1) == ""   # one sample: the installer just ended, the step not yet moved on
        wrote(False, ("setup/c", "done", None))
        assert first(racing, seconds=1) == ""   # and it did move on: never a stop
        wrote(False, ("setup/c", "running", 999_999_9))   # still named a sample later: gone
        assert "없다" in first(state.Watch(members, tmp_path, tree=False), seconds=1)
        (tmp_path / state.STATE).write_text("{", encoding="utf-8")   # torn once is forgiven, twice is not
        assert "읽지 못했다" in first(state.Watch(members, tmp_path, tree=False), seconds=2)
        wrote(True)
        state.ready(threading.Event(), members, lambda: False, tmp_path)   # ready: the build check goes on
        wrote(False)
        with pytest.raises(ValueError, match="끝났다"):
            state.ready(threading.Event(), members, lambda: True, tmp_path)
        with pytest.raises(ValueError, match="아무 일도"):   # not ready and doing nothing waits for nothing
            state.ready(threading.Event(), members, lambda: False, tmp_path)
        # A step named by the path of what it sets up is any length: 123 characters once refused a setup mid-install.
        wrote(False, ("setup:item:" + "models--facebook--w2v-bert-2.0/snapshots/" * 6 + "config.json", "done", None))
        assert state.problem(tmp_path) == ""
        (tmp_path / state.STATE).unlink()
        assert "쓰지 않았다" in state.problem(tmp_path)
    finally:
        asleep.kill()
        busy.kill()


def test_an_unforeseen_failure_of_the_run_still_says_why_its_folder_remains(at_measure, tmp_path):
    given()
    with patch.object(measure.product, "served", lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))), \
            patch.object(measure, "kept_from", lambda *a: "실측 원본 폴더 `x` 를 지우지 못했다"):
        measure.measure("budget", "owner")
    assert "지우지 못했다" in o()["stopped"]["detail"] and not o().get("measures")
    oneshot_spec.saved("budget", oneshot={"stopped": None})
    with patch.object(measure.product, "served", lambda *a: (_ for _ in ()).throw(FileNotFoundError(f"{KEY}\\gate"))):
        measure.measure("budget", "owner")   # a launch error naming an input: the folder goes, and the text is masked
    assert "FileNotFoundError" in o()["stopped"]["detail"] and KEY not in json.dumps(o(), ensure_ascii=False)
    oneshot_spec.saved("budget", oneshot={"stopped": None})
    with patch.object(measure, "has", lambda *a: True), \
            patch.object(measure.release, "secret_read", lambda name: (_ for _ in ()).throw(OSError("locked"))):
        measure.measure("budget", "owner")   # present a moment ago, the read for the launch failed: a stop, before any folder
    assert "읽지 못했다" in o()["stopped"]["detail"] and not o().get("measures")
    assert not list((oneshot_spec.store("budget").folder / "measure").glob("*.raw"))
    oneshot_spec.saved("budget", oneshot={"stopped": None})
    read = set()

    def once(now, x):   # the early check reads the store; a second read of the same secret fails
        if x["kind"] == "secret" and x["id"] in read:
            return False
        read.add(x["id"])
        return True

    with patch.object(measure, "has", once), \
            patch.object(measure.product, "served", lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))):
        measure.measure("budget", "owner")   # a secret's presence is the launch read's, never a second read of the store
    assert "예상하지 못한" in o()["stopped"]["detail"]
    oneshot_spec.saved("budget", oneshot={"stopped": None})
    with patch.object(measure, "report_of", lambda *a: {"io": "실측 보고서를 읽지 못했다 (PermissionError)"}):
        measure.measure("budget", "owner")   # the disk, not the build: no failure counted
    assert "읽지 못했다" in o()["stopped"]["detail"] and not o().get("measures") and not o().get("measure_fails")
    raw = tmp_path / "m1.raw"
    (raw / "report.json").parent.mkdir()
    (raw / "report.json").write_text("{}", encoding="utf-8")
    with patch.object(measure.Path, "read_text", lambda *a, **k: (_ for _ in ()).throw(PermissionError("locked"))):
        assert "io" in measure.report_of(raw, {"metrics": []}, {})
    assert "error" in measure.report_of(tmp_path / "none", {"metrics": []}, {})   # no report: the build's
    told = []
    with patch.object(measure.oneshot_spec, "saved", lambda *a, **k: (_ for _ in ()).throw(OSError("locked"))), \
            patch.object(measure.work, "notice", lambda *a: told.append(a)):
        measure.noted_comment("budget", "PR #1 에 실측 기록을 달지 못했다")   # never raises into the review's start
    assert "저장하지도 못했다" in told[-1][1]
    with patch.object(measure.release, "secret_read", lambda name: (_ for _ in ()).throw(OSError("locked"))), \
            patch.object(oneshot_needs, "secret_needs", lambda s: [("N1", {"env": "DESIGN_KEY"})]):
        with pytest.raises(ValueError, match="읽지 못했다"):   # a design secret for the verdict: never taken for none
            oneshot_needs.gate_env(spec(), None, True)
        assert oneshot_needs.gate_env(spec(), {}) == {}   # the gates' own read still treats it as not given
        with pytest.raises(ValueError, match="DESIGN_KEY"):   # the measurement's launch: a design-only secret too
            measure.env_of(spec(), {"inputs": []})
    reads = []
    with patch.object(measure.release, "secret_read", lambda name: reads.append(name) or "tok"), \
            patch.object(oneshot_needs, "secret_needs", lambda s: [("N1", {"env": "A_TOKEN"})]):
        env, _ = measure.env_of(spec(), {"inputs": [{"id": "M1", "kind": "secret", "env": "A_TOKEN"}]})
    assert env["A_TOKEN"] == "tok" and len(reads) == 1   # named by the design and the plan: read once
    with patch.object(measure.release, "secret_read", lambda name: None), \
            patch.object(oneshot_needs, "secret_needs", lambda s: [("N1", {"env": "A_TOKEN"})]), \
            patch.dict(measure.os.environ, {"A_TOKEN": "server's own"}, clear=True):   # filtered down to nothing
        assert "A_TOKEN" not in measure.env_of(spec(), {"inputs": [{"id": "M1", "kind": "secret", "env": "A_TOKEN"}]})[0]
        assert oneshot_needs.gate_env(spec(), dict(measure.os.environ), True) == {}   # the verdict's base: never None
    plan = {"inputs": [{"id": "M1", "kind": "secret", "env": "A_TOKEN"}, {"id": "M2", "kind": "secret", "env": "B_TOKEN"}]}
    with patch.object(measure.release, "secret_read", lambda name: "same-token"):   # two inputs, one value
        env, hide = measure.env_of(spec(), plan, {"A_TOKEN": "server's own"})
    assert env["A_TOKEN"] == env["B_TOKEN"] == "same-token" and "same-token" in hide
    with patch.object(measure.release, "secret_read", lambda name: None):   # not held: never the server's variable
        assert "A_TOKEN" not in measure.env_of(spec(), plan, {"A_TOKEN": "server's own"})[0]


def test_a_kept_report_masks_numbers_and_punctuation_and_stays_json(tmp_path):
    hide = {"424242": "[PIN]", '"}': "[P]"}
    plan = {"metrics": [{"id": "rate", "pass": {"op": ">=", "value": 1}}]}

    def masked_report(raw, h=hide):
        return json.loads((kept(raw, h) / "report.json").read_text(encoding="utf-8"))

    raw = wrote(tmp_path, {"report.json": json.dumps({"metrics": {"rate": 424242}, "notes": 'a"}b'})})
    assert measure.report_of(raw, plan, hide)["metrics"][0]["value"] is None   # never shown as a measurement
    assert masked_report(raw) == {"metrics": {"rate": "[PIN]"}, "notes": "a[P]b"}
    dot = measure.spelled({"·": "[D]", "%C2%B7": "[D]"})   # two keys that mask alike, the mark itself a secret
    raw = wrote(tmp_path, {"report.json": json.dumps({"metrics": {}, "extra": {"·": 1, "%C2%B7": 2}})})
    assert sorted(masked_report(raw, dot)["extra"]) == ["[D]", "[D][D]"]
    raw = wrote(tmp_path, {"report.json": json.dumps({"metrics": {"rate": 424242.0}})})
    assert measure.report_of(raw, plan, hide)["metrics"][0]["value"] is None   # the same number, spelled as a float
    assert masked_report(raw) == {"metrics": {"rate": "[PIN]"}}
    raw = wrote(tmp_path, {"report.json": f'{{"metrics": {{"rate": {2 ** 53 + 3}}}}}'})
    assert measure.report_of(raw, plan, {str(2 ** 53 + 4): "[S]"})["metrics"][0]["value"] == 2 ** 53 + 3   # distinct
    raw = wrote(tmp_path, {"report.json": '{"metrics": {"rate": 1e309}}'})
    assert "1e309" not in json.dumps(measure.report_of(raw, plan, {"1e309": "[S]"}))   # refused, its token not shown
    big = {str(2 ** 53 + 1): "[BIG]"}   # past a float's precision: exact as an integer, rounded as a float
    for text in (f'{{"metrics": {{"rate": {2 ** 53 + 1}}}}}', f'{{"metrics": {{"rate": {2 ** 53 + 1}.0}}}}'):
        raw = wrote(tmp_path, {"report.json": text})
        assert measure.report_of(raw, plan, big)["metrics"][0]["value"] is None
        assert masked_report(raw, big) == {"metrics": {"rate": "[BIG]"}}
    raw = wrote(tmp_path, {"report.json": '{"metrics": {}, "notes": "\\ud800"}'})   # a lone surrogate
    assert "error" in measure.report_of(raw, plan, hide)


def test_a_number_that_is_not_finite_is_refused_in_a_report_and_a_plan(tmp_path):
    for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": 1e999}'):
        with pytest.raises(ValueError):
            measure.strict(text)
    (tmp_path / "report.json").write_text('{"metrics": {"rate": Infinity}}', encoding="utf-8")
    assert "error" in measure.report_of(tmp_path, {"metrics": []}, {})
    (tmp_path / ".wiki").mkdir()
    (tmp_path / ".wiki" / "measure.json").write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    with pytest.raises(ValueError, match="읽지 못했다"):   # too deep: the plan error, with its recovery button
        measure.planned(tmp_path, {})


def test_the_health_check_never_goes_through_a_proxy():
    import urllib.request
    # The empty handler stands in for the default one, which would read the machine's proxy settings.
    assert not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in measure.product.NO_REDIRECT.handlers)
    assert any(isinstance(h, urllib.request.ProxyHandler) for h in urllib.request.build_opener().handlers) \
        or not urllib.request.getproxies()


def test_a_redirect_from_the_health_address_is_its_status_never_followed():
    import http.server

    class Moved(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Moved)
    with serving(server):
        assert measure.product.answers(f"http://127.0.0.1:{server.server_port}/health") == 302


def test_only_the_started_backend_vouches_for_the_health_address():
    import socket
    from types import SimpleNamespace as NS
    import threading
    with socket.socket() as listener:   # this test's own process answers on a loopback port, accepting as a server
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        accepted = []
        threading.Thread(target=lambda: [accepted.append(listener.accept()[0]) for _ in range(2)], daemon=True).start()
        assert measure.product.owned(NS(pid=os.getpid()), f"http://127.0.0.1:{port}/health")   # it accepted the connection
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:   # a process that started nothing answering there
            assert not measure.product.owned(other, f"http://127.0.0.1:{port}/health")
        finally:
            other.kill()
            other.wait()
            for c in accepted:
                c.close()
    assert not measure.product.owned(NS(pid=os.getpid()), f"http://127.0.0.1:{port}/health")   # nothing answers
    row = lambda pid, here, there: NS(pid=pid, laddr=NS(ip=here[0], port=here[1]),   # noqa: E731
                                      raddr=NS(ip=there[0], port=there[1]))
    table = NS(net_connections=lambda kind: [row(99, ("::1", 8000), ("::1", 50000)),   # IPv6, the same two ports
                                             row(11, ("::ffff:127.0.0.1", 8000), ("::ffff:127.0.0.1", 50000))])
    assert measure.product.accepted_by(table, ("127.0.0.1", 8000), ("127.0.0.1", 50000)) == 11   # both ends, mapped read
    queued = iter([[row(None, ("127.0.0.1", 8000), ("127.0.0.1", 50000))]] * 2 + [[row(11, ("127.0.0.1", 8000),
                                                                                       ("127.0.0.1", 50000))]])
    assert measure.product.accepted_by(NS(net_connections=lambda kind: next(queued)), ("127.0.0.1", 8000),
                               ("127.0.0.1", 50000)) == 11   # no owner while queued, then the one accepting


def test_the_app_starts_without_psutil_which_the_install_declares():
    root = APP_ROOT
    assert "psutil==" in (root / "requirements-chat.txt").read_text(encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", "import sys; sys.modules['psutil'] = None; from main import app"],
                          cwd=root / "tool", capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


def test_a_port_something_else_answers_is_refused_before_the_backend_starts(at_measure):
    import http.server
    tree, _ = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    port = int(plan["serve"]["health"].split(":")[2].split("/")[0])
    other = http.server.HTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler)
    with serving(other):
        given()
        measure.measure("budget", "owner")
        assert o()["measures"][-1]["status"] == "failed" and "이미 다른 프로그램" in o()["measures"][-1]["error"]


def test_a_stop_pressed_before_the_worker_starts_still_stops_it(at_measure):
    given()
    measure.HALTS["budget"] = measure.Halted()
    measure.stop("budget")   # pressed between `[실측 시작]` and the worker's first line
    measure.measure("budget", "owner")
    assert o()["stopped"]["reason"] == "measure" and "멈췄다" in o()["stopped"]["detail"]
    assert not o().get("measures")


def test_a_plan_that_no_longer_holds_is_fixed_by_the_build_agent_inside_the_measurement(at_measure):
    tree, sent = at_measure
    write(tree, ".wiki/measure.json", "{")
    git(tree, "commit", "-am", "broken plan")
    built = git(tree, "rev-parse", "HEAD")   # an older run's refusal of it still stands in the history
    finding = {"location": "app.py:2", "severity": "P1", "reason": "음수", "evidence": "add(-1)", "area": "a"}
    oneshot_spec.saved("budget", oneshot={"built_head": built,
                                          "reviews": [{"verdict": "refuse", "head": built, "findings": [finding]}]})
    assert oneshot_spec.view(spec())["measure"]["plan"] is None
    measure.start("budget", measure.Start(head=o()["built_head"]))
    assert o()["stage"] == "measure" and o()["fix"] == "plan" and sent[-1][1] == "build" and "no longer holds" in sent[-1][2]
    from main import oneshot_review
    again = oneshot_review.build_turn(spec())   # what `[재개]` sends after that turn stopped
    assert "no longer holds" in again and "review refused HEAD" not in again and not getattr(again, "refusal", None)
    oneshot_spec.saved("budget", oneshot={"fix": None})   # a recheck of a moved tree, or an older plan repair
    again = oneshot_review.build_turn(spec())
    assert "review refused HEAD" not in again and not getattr(again, "refusal", None)   # only `fix: review` resends it


def test_the_worker_measures_with_the_built_heads_plan_whatever_the_tree_holds(at_measure):
    tree, _ = at_measure
    given()
    git(tree, "update-index", "--skip-worktree", ".wiki/measure.json")   # an edit git status does not show
    write(tree, ".wiki/measure.json", "{")
    measure.HALTS["budget"] = measure.Halted()   # as `start` makes it: no stop pressed in an earlier run holds
    measure.measure("budget", "owner")
    assert o()["measures"][-1]["status"] == "owner"
    assert measure.committed(tree, "HEAD", ".wiki/no-such-file") is None


def test_a_committed_plan_that_is_not_utf_8_is_fixed_by_the_build_agent_inside_the_measurement(at_measure):
    tree, sent = at_measure   # a code-page byte in a step: never repaired into a plan the worker cannot read
    plan = tree / ".wiki/measure.json"
    plan.write_bytes(plan.read_bytes().replace(b'"what": "', b'"what": "\x97', 1))
    git(tree, "commit", "-am", "plan in a code page")
    oneshot_spec.saved("budget", oneshot={"built_head": git(tree, "rev-parse", "HEAD")})
    assert oneshot_spec.view(spec())["measure"]["plan"] is None
    measure.start("budget", measure.Start(head=o()["built_head"]))
    assert o()["stage"] == "measure" and o()["fix"] == "plan" and sent[-1][1] == "build" and "no longer holds" in sent[-1][2]
