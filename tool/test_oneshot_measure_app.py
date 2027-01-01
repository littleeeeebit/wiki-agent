"""oneshot step 13: the server measures by itself until every machine metric passes, then the owner once; a run that
builds a PC app measures its program, never a headless server.

See `docs/plans/oneshot/13-measure-the-product.md`. The backend and script are `test_oneshot_measure`'s stand-ins;
the program's desktop is replaced, since a look opens a real one.
"""

import contextlib
import json
import os
import shutil
import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import patch

import gpu_queue
import owned_job
import pytest
from fastapi import HTTPException

from main import oneshot_logs, oneshot_measure as measure, oneshot_measure_app as product, oneshot_publish, oneshot_spec
from main.oneshot_serve_check import private_desktop
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_build import check, git, o, report, spec, write
from test_oneshot_measure import ENV, KEY, SCRIPT, at_measure, given, plan_only  # noqa: F401 — fixtures
from http_fixture import serving

# The stand-in script, also reporting a metric only a person reaches: the sign-in the owner's measurement makes.
PERSON = SCRIPT.replace(
    'report = {"metrics": {"total_ok": os.environ.get("BUDGET_URL") == "https://example.test/live"},',
    'report = {"metrics": {"total_ok": os.environ.get("BUDGET_URL") == "https://example.test/live",\n'
    '                      "signed_in": os.environ.get("ONESHOT_MEASURE") == "owner"},')
STEP = {"window": "브라우저 — Google 로그인", "do": "계정을 고른다", "see": "연결됐다고 보인다"}


@pytest.fixture
def with_person(at_measure):  # noqa: F811 — the imported fixture, by its name
    tree, sent = at_measure
    assert PERSON != SCRIPT
    write(tree, "measure.py", PERSON + """
status = out / "stages/login/intermediate"
status.mkdir(parents=True)
(status / "status.json").write_text(json.dumps(report.get("metrics", {}).get("signed_in")))
(out / "chapters.json").write_text(json.dumps(dict(chapters=[dict(id=k, ok=True) for k in ("total", "login")])))
""")
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    plan["metrics"].append({"id": "signed_in", "what": "Google 로그인이 됐다", "requirements": ["R1"], "person": True,
                            "pass": {"op": "==", "value": True}})
    plan["during"] = [{**STEP, "metrics": ["signed_in"]}]
    plan["episodes"][0]["metrics"].append("signed_in")
    plan["chapters"].append(dict(id="login", title="로그인", owns=["measure.py"], episode="total", metrics=["signed_in"],
                                 artifacts=[dict(path="stages/login/intermediate/status.json", kind="json")]))
    write(tree, ".wiki/measure.json", json.dumps(plan, ensure_ascii=False))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "person")
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build"})   # the build turn that wrote it
    check(tree, "만들었다.\n" + report())
    assert o()["stage"] == "measure" and o()["built_head"] == git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"working": None})
    return tree, sent


def started_once() -> None:
    from main import oneshot
    measure.start("budget", measure.Start(head=o()["built_head"]))
    oneshot._workers["spec:budget"].join(120)


def test_the_server_measures_first_and_calls_the_owner_once_every_machine_metric_passed(with_person, monkeypatch):
    real = product.started
    modes = []
    for key in ("ONESHOT_DEV_UI", "ONESHOT_FEEDBACK_TOKEN", "ONESHOT_FEEDBACK_URL", "ONESHOT_DEV_LOCK_HASH"):
        monkeypatch.setenv(key, "inherited")

    def isolated(now, plan, tree, env, *args, **kwargs):
        assert not (product.DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"}) & env.keys()
        assert now["repo"] not in measure.oneshot_dev_session.sessions
        modes.append(env[product.MODE])
        return real(now, plan, tree, env, *args, **kwargs)

    monkeypatch.setattr(product, "started", isolated)
    oneshot_spec.saved("budget", oneshot={"dev_ui_repair": {"source": "dev_ui"}})
    given()
    assert measure.shown(spec())["measure"]["next"] == "auto"
    started_once()
    run = o()["measures"][-1]
    assert modes == ["auto"] and o()["dev_ui_repair"] is None
    by = {m["id"]: m for m in run["metrics"]}
    assert run["mode"] == "auto" and run["status"] == "passed" and not o().get("measure_fails")
    assert by["total_ok"]["ok"] and not by["signed_in"]["ok"]   # the person metric is not judged without a person
    assert o()["stage"] == "measure" and measure.shown(spec())["measure"]["next"] == "owner"
    assert measure.RUNNING["budget"]["n"] == run["n"] and measure.shown(spec())["measure"]["running"] is None   # saved
    oneshot_spec.saved("budget", oneshot={"working": "measure"})   # as while the next one runs
    measure.HALTS["budget"] = halt = measure.Halted()
    measure.RUNNING["budget"] = {"n": run["n"] + 1, "head": run["head"], "ts": 7.0, "mode": "owner", "cut": 9.0,
                                 "ended": False, "halt": halt}
    current = {"n": run["n"] + 1, "mode": "owner", "ts": 7.0, "cut": 9.0, "ended": False}
    assert measure.shown(spec())["measure"]["running"] == current
    details = {"gpu": 0, "episode": "first", "approval": {"key": "confirm"}}
    measure.RUNNING["budget"].update(details, files={"watch": "private.mp4"})
    assert measure.shown(spec())["measure"]["running"] == {**current, **details}
    measure.HALTS["budget"] = measure.Halted()   # a retry's own, before its worker launches: the earlier one is aside
    assert measure.shown(spec())["measure"]["running"] is None
    oneshot_spec.saved("budget", oneshot={"working": None})
    started_once()   # the owner's one measurement, on their screen
    assert modes == ["auto", "owner"]
    run = o()["measures"][-1]
    assert run["mode"] == "owner" and run["status"] == "owner" and all(m["ok"] for m in run["metrics"])
    with pytest.raises(HTTPException) as e:   # waits for the owner's verdict
        measure.start("budget", measure.Start(head=o()["built_head"]))
    assert e.value.status_code == 409


def test_a_failed_machine_metric_goes_back_alone_and_the_server_measures_again(with_person):
    tree, sent = with_person
    given(url="https://example.test/other")
    started_once()
    run = o()["measures"][-1]
    assert run["mode"] == "auto" and run["status"] == "failed" and o()["stage"] == "measure" and o()["fix"] == "measure"
    text = sent[-1][2]
    # The pipeline index includes all metric bindings. Only failed machine metrics enter the failure report.
    report_text, index = text.split(".omm/pipeline/bindings.json", 1)
    assert "total_ok=False" in report_text and "signed_in" not in report_text and "signed_in" in index
    assert [m["id"] for m in measure.failed_metrics(run)] == ["total_ok"]
    git(tree, "commit", "--allow-empty", "-m", "fix")
    check(tree, "고쳤다.\n" + report())
    oneshot_spec.saved("budget", oneshot={"working": None})
    assert measure.shown(spec())["measure"]["next"] == "auto"   # a new build: the server's own again
    given()
    started_once()
    assert o()["measures"][-1]["status"] == "passed" and not o().get("measure_fails")


def test_each_person_metric_names_the_step_it_needs_and_each_step_its_metrics(with_person):
    tree, _ = with_person
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    s = spec()
    assert measure.checked(plan, s, tree)["metrics"][1]["person"] is True
    with pytest.raises(ValueError, match="metrics"):
        measure.checked({**plan, "during": [STEP]}, s, tree)
    with pytest.raises(ValueError, match="total_ok"):   # a step naming a metric any machine reaches
        measure.checked({**plan, "during": [{**STEP, "metrics": ["signed_in", "total_ok"]}]}, s, tree)
    alone = {**plan, "during": [], "metrics": plan["metrics"]}
    with pytest.raises(ValueError, match="signed_in"):   # a person metric no step reaches
        measure.checked(alone, s, tree)
    with pytest.raises(ValueError, match="person"):
        measure.checked({**plan, "metrics": [{**plan["metrics"][0], "person": "yes"}, plan["metrics"][1]]}, s, tree)


def program(tree: Path) -> dict:
    """A built program in the worktree, a real Windows executable the look could start, and its `app` block."""

    (tree / "build").mkdir(exist_ok=True)
    shutil.copyfile(sys.executable, tree / "build" / "app.exe")
    return {"run": {"folder": "build", "program": "app.exe", "args": ["--data", "{data}"], "cwd": ".", "env": {}},
            "health": "http://127.0.0.1:47999/api/link/info", "seconds": 20}


def test_desktop_build_command_is_optional_and_checked_like_serve(plan_only):  # noqa: F811
    tree, plan, s = plan_only
    s["oneshot"].update(intent={"kinds": ["desktop"]}, stack=[{"part": "build", "tools": [{"name": "python"}]}])
    plan.pop("serve")
    plan["dev_ui"]["mode"] = "embedded"
    plan["measure"]["command"] = "python measure.py {out}"
    app = plan["app"] = program(tree)
    assert "build" not in measure.checked(plan, s, tree)["app"]
    app["build"] = "  python compile.py && python package.py  "
    assert measure.checked(plan, s, tree)["app"]["build"] == app["build"].strip()
    for bad in (None, 7, "", "  ", "python compile.py || python package.py"):
        app["build"] = bad
        with pytest.raises(ValueError, match="app.build"):
            measure.checked(plan, s, tree)
    app["build"] = "python compile.py && undeclared package"
    with pytest.raises(ValueError, match="undeclared"):
        measure.checked(plan, s, tree)
    app["build"] = "python package.py --source forbidden"
    s["oneshot"]["source_exclusions"] = [{"terms": ["forbidden"]}]
    with pytest.raises(ValueError, match="제외 규칙"):
        measure.checked(plan, s, tree)


def test_a_run_that_builds_a_pc_app_measures_its_program_never_a_server(at_measure):  # noqa: F811 — the imported fixture
    tree, _ = at_measure
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    s = spec()
    app = program(tree)
    with pytest.raises(ValueError, match="`app` 은 적지 않는다"):   # no PC app: the backend headless, as step 12
        measure.checked({**plan, "app": app}, s, tree)
    s["oneshot"]["intent"] = {"kinds": ["desktop"]}
    with patch.object(measure.oneshot_build, "tools", lambda o: None):   # the PC app's toolchain is 9e's
        with pytest.raises(ValueError, match="`serve` 는 적지 않는다"):
            measure.checked({**plan, "app": app}, s, tree)
        served = {k: v for k, v in plan.items() if k != "serve"}
        served["dev_ui"]["mode"] = "embedded"
        assert measure.checked({**served, "app": app}, s, tree)["app"]["run"]["program"] == "app.exe"
        scoped = measure.checked({**served, "resources": {"ram_gb": 6}, "app": {**app, "resources": {"vram_peak_gb": 2}}},
                                 s, tree)
        assert scoped["app"]["resources"] == {"ram_gb": 6, "vram_peak_gb": 2, "compute": "unknown"}
        with pytest.raises(ValueError, match="app.resources.compute"):
            measure.checked({**served, "app": {**app, "resources": {"compute": "maybe"}}}, s, tree)
        with pytest.raises(ValueError, match="ONESHOT_MEASURE"):   # the server's to set
            measure.checked({**served, "app": {**app, "run": {**app["run"], "env": {"ONESHOT_MEASURE": "owner"}}}}, s, tree)
        with pytest.raises(ValueError, match="data"):   # the data it keeps goes under `{data}`
            measure.checked({**served, "app": {**app, "run": {**app["run"], "args": []}}}, s, tree)
        with pytest.raises(ValueError, match=r"\.exe"):
            measure.checked({**served, "app": {**app, "run": {**app["run"], "program": "app.msix"}}}, s, tree)
        with pytest.raises(ValueError, match="app.health"):
            measure.checked({**served, "app": {**app, "health": "http://example.com/x"}}, s, tree)


class Job:
    def __init__(self, done=False):
        self.done, self.ended = done, []

    def finished(self):
        return self.done

    def members(self):
        return [{"pid": 4242}]

    def end(self, wait):
        self.ended.append(wait)
        return {"clean": True, "reasons": []}


def session(tmp_path: Path, job: Job, seen: dict):
    """A stand-in for `desktop_session`: its look records what it was asked to start, and starts nothing; with
    `refuse` in `seen`, `owned_job` refuses as Windows would, the program itself or the host. `log` is what the
    program writes."""

    refused = owned_job.Refused

    class Look:
        def __init__(self, root, name, disposable, own):
            self.folder, self.jobs, self.record = Path(root) / name, {}, {"jobs": {}}
            self.record["desktop"] = "wiki-look-test" if own else None
            (self.folder / "evidence").mkdir(parents=True)
            seen.update(disposable=disposable, own=own)

        def start(self, key, argv, cwd, extra, halt=None, output=None, gate=None, ready=None):
            if seen.get("refuse"):
                raise (owned_job.Unrunnable if seen["refuse"] == "program" else refused)("refused")
            output.write(seen.get("log", "app started").encode())   # what the program prints, to its pipe
            seen["evidence"] = self.folder / "evidence"
            seen.update(key=key, argv=argv, cwd=cwd, extra=extra)
            self.jobs[key] = job
            if "--data" in argv and not seen.get("stateless"):   # a program up keeps its state file (`oneshot_state`)
                (Path(argv[argv.index("--data") + 1]) / "oneshot-state.json").write_text(
                    '{"ready": true, "tasks": []}', encoding="utf-8")
            if ready is not None and seen.get("ready"):   # the root suspended: what runs before it does
                self.record["jobs"].setdefault(key, {"root": {"pid": 4242}, "members": []})
                ready()

        def observe(self):
            pass

    from contextlib import contextmanager

    @contextmanager
    def look(root, name, disposable=False, own=False):   # as `desktop_session.look`, its desktop only noted
        yield Look(root, name, disposable, own)

    return types.SimpleNamespace(look=look, Halted=type("Halted", (Exception,), {}), Refused=refused)


def test_the_frozen_program_starts_with_its_data_the_inputs_and_whose_measurement_it_is(at_measure, tmp_path):  # noqa: F811 — the imported fixture
    tree, _ = at_measure
    s = spec()
    plan = {"app": program(tree), "inputs": [{"env": "BUDGET_URL"}, {"env": ENV}]}
    env = {"BUDGET_URL": "https://example.test/live", ENV: KEY, "PATH": "C:/gate", "GATE_ONLY_TOKEN": "g"}
    halt, job, seen = measure.Halted(), Job(), {}
    answers = iter([None, 200])
    with patch.dict(sys.modules, desktop_session=session(tmp_path, job, seen)), \
            patch.dict(os.environ, {"SERVER_ONLY_TOKEN": "s3cret"}), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: pids == {4242}):
        with product.running(private_desktop, s, plan, tree, env, halt, tmp_path / "out" / "serve.log", {}, "auto") as build:
            assert not job.ended and halt.measure_desktop == "wiki-look-test"
    assert halt.measure_desktop is None
    data = product.folder(s) / "data"
    assert seen["disposable"] and seen["own"] and seen["key"] == "app"
    assert Path(seen["argv"][0]).name == "app.exe" and product.folder(s) in Path(seen["argv"][0]).parents
    assert seen["argv"][1:] == ["--data", str(data)] and data.is_dir()
    assert seen["extra"]["ONESHOT_MEASURE"] == "auto" and seen["extra"]["BUDGET_URL"] == "https://example.test/live"
    assert seen["extra"][ENV] == KEY and seen["extra"]["PATH"] == "C:/gate"   # what the script gets, no more
    assert seen["extra"]["SERVER_ONLY_TOKEN"] is None   # dropped by `Look.start`: no server secret reaches it
    assert "GATE_ONLY_TOKEN" not in seen["extra"]   # nor one the gate's environment carries that no input names
    assert job.ended == [product.END_SECONDS] and (tmp_path / "out" / "serve.log").read_text() == "app started"
    (data / "kept.txt").write_text("sign-in", encoding="utf-8")
    (tree / "build" / "app.exe").write_bytes(b"rebuilt since the pass")   # the owner never opens a new build
    seen.clear()
    answers = iter([None, 200])
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), seen)), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: True):
        with product.running(measure.episode_desktop, s, plan, tree, env, halt, tmp_path / "out" / "serve.log", {}, "owner", build) as same:
            assert same == build
    assert seen["disposable"] and not seen["own"] and seen["extra"]["ONESHOT_MEASURE"] == "owner"   # the owner's screen
    assert seen["argv"][0] == str(Path(build["folder"]) / "app.exe")   # the copy that passed
    assert (data / "kept.txt").read_text(encoding="utf-8") == "sign-in"   # one data folder for the whole run
    (Path(build["folder"]) / "app.exe").write_bytes(b"changed")   # the frozen copy itself changed
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {})), \
            patch.object(product, "answers", lambda url: None):
        with pytest.raises(RuntimeError, match="자동 실측부터|자동 실측 시작"), \
                product.running(measure.episode_desktop, s, plan, tree, env, halt, tmp_path / "o.log", {}, "owner", build):
            pass
    assert product.changed(None) and product.changed({"identity": ""})


class Watch:
    """A stand-in for `look_watch.Watch`: `start` notes the job it got while the root is suspended, and with
    `failing` set the muting fails then, or, with `later`, once the program answers."""

    made: list = []
    closed = False   # the look's desktop closed by then

    def __init__(self, look):
        self.look, self.job, self.failure, self.stopped = look, None, "", None
        Watch.made.append(self)

    def start(self, job):
        self.job = job
        if Watch.failing == "start":
            raise ValueError("프로그램의 소리를 막지 못해 띄우지 않았다 — 출력 장치에 알림을 걸지 못했다")
        if Watch.failing == "later":
            self.failure = "프로세스 4242 의 소리 세션이 음소거되기 전에 이미 소리를 내고 있었다"

    def stop(self):   # first stop: (the program's job ended by then, the look's desktop closed by then)
        self.stopped = self.stopped or (bool(self.job and self.job.ended), Watch.closed)


def test_the_servers_own_launch_is_muted_only_by_the_owners_setting_and_a_failed_mute_ends_it(at_measure, tmp_path,  # noqa: F811
                                                                                                   monkeypatch):
    tree, _ = at_measure
    s, plan = spec(), {"app": program(tree), "inputs": []}
    fake = types.SimpleNamespace(Watch=Watch)
    monkeypatch.setenv("WIKI_AGENT_MEASURE_HOME", str(tmp_path / "settings"))
    assert product.muted() is False   # heard until the owner turns the sound off (owner, 2026-12-01)

    def launch(mode, failing=None, passed=None, *, desktop=measure.episode_desktop, quiet=None):
        Watch.made, Watch.failing, Watch.closed, seen, job = [], failing, False, {"ready": True}, Job()
        answers = iter([None, 200])
        stand_in = session(tmp_path, job, seen)
        opened = stand_in.look

        @contextlib.contextmanager
        def look(*args, **options):   # the desktop closes as the look ends
            with opened(*args, **options) as inner:
                yield inner
            Watch.closed = True
        stand_in.look = look
        with patch.dict(sys.modules, desktop_session=stand_in, look_watch=fake), \
                patch.object(product, "answers", lambda url: next(answers)), \
                patch.object(product, "vouched", lambda pids, url, status=False: True):
            with product.started(s, plan, tree, {}, measure.Halted(), tmp_path / f"{mode}.log", {}, mode,
                                 passed, desktop=desktop, quiet=quiet) as build:
                pass
        return seen, job, build

    seen, job, build = launch("auto", desktop=private_desktop)   # serve_check stays private even when sound is enabled
    assert seen["own"] and Watch.made == []
    assert product.save_muted(True) is True and product.muted() is True
    seen, job, build = launch("auto")
    assert not seen["own"] and Watch.made[0].job is job
    assert Watch.made[0].stopped == (True, False)   # after the program ended, before the look closes
    seen, _, _ = launch("owner", passed=build)   # the owner's round: always heard, whatever the setting
    assert not seen["own"] and Watch.made == []
    launch("dev")
    assert not Watch.made
    seen, job, _ = launch("dev", desktop=private_desktop, quiet=True)
    assert seen["own"] and Watch.made[0].job is job
    with pytest.raises(ValueError, match="소리를 막지 못해 띄우지 않았다"):
        launch("auto", "start")   # before the program ran: it never runs
    with pytest.raises(ValueError, match="소리를 막지 못해 멈췄다 — .*이미 소리를 내고"):
        launch("auto", "later")   # found playing: the launch ends with that reason, whatever the program did
    assert Watch.made[0].stopped
    assert product.save_muted(False) is False and product.muted() is False


def test_no_wait_edge_prefers_deep_product_frames_in_one_sample(tmp_path, monkeypatch):
    from main import oneshot_startup_timeout as timeout

    member = {"pid": 42, "created": 1, "exe": "python.exe"}
    monkeypatch.setattr(timeout.process_identity, "identity", lambda pid, tree: member)

    def frame(file, line, name):
        return {"filename": str(file), "line": line, "name": name}

    imports = [frame("<frozen importlib._bootstrap>", 1, "load")] * 117
    imports[85] = frame(tmp_path / "audio.py", 79, "load_voice")
    sample = [{"pid": 42, "os_thread_id": 10, "frames": [frame("C:/lib/thread.py", 90, "_worker")]},
              {"pid": 42, "os_thread_id": 20, "frames": [frame(tmp_path / "main.py", 450, "watch_parent")]},
              {"pid": 42, "os_thread_id": 30, "frames": imports},
              {"pid": 99, "os_thread_id": 40, "frames": [frame(tmp_path / "foreign.py", 1, "other")]}]
    with patch.object(timeout, "_sample", return_value=sample) as dump, patch.object(timeout, "_waits", return_value=[]):
        text = timeout._stack(types.SimpleNamespace(members=lambda: [member]), [], (tmp_path,))
    dump.assert_called_once_with(42)
    assert text.index("thread 20 main.py:450 watch_parent") < text.index("thread 10")
    assert text.index("thread 30 audio.py:79 load_voice") < text.index("thread 10")
    assert "thread 40" not in text and "foreign" not in text and "waits" not in text


def test_desktop_timeout_reports_owned_lock_before_cleanup(tmp_path, monkeypatch):
    from main import oneshot_startup_timeout as timeout
    from main.oneshot_gate_failure import escalation_key

    job, seen = Job(), {}
    member = {"pid": 42, "created": 1, "exe": "python.exe"}
    job.members = lambda: [member]
    monkeypatch.setattr(timeout, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(timeout.process_identity, "identity", lambda pid, tree: member if pid == 42 else None)
    monkeypatch.setattr(product, "desktop_build", lambda *a: {"folder": str(tmp_path)})
    monkeypatch.setattr(product, "desktop_command", lambda *a, **kw: (tmp_path, ["stand-in"], tmp_path, {}))
    state = {"tasks": [{"id": "voice:imports", "state": "running", "progress": 7, "pid": 42, "error": "private text"},
                       {"id": "model:onnx/model.onnx", "state": "running", "progress": 0, "pid": 99},
                       {"id": "C:/private/file", "state": "running", "progress": 1},
                       {"id": "load/hidden", "state": "failed", "progress": 3}]}

    def health(url):
        if seen:
            write(tmp_path, "oneshot-state.json", json.dumps(state))

    def frame(name, file, line):
        return {"filename": str(file), "line": line, "name": name, "locals": "private text"}

    sample = [
        {"pid": 42, "os_thread_id": 10, "thread_id": 1, "frames": [
            frame("load", "<frozen importlib._bootstrap>", 5),
            frame("exec_module", "<frozen importlib._bootstrap_external>", 6),
            frame("<module>", "C:/private/blas.py", 247), frame("start", tmp_path / "worker.py", 27)]},
        {"pid": 42, "os_thread_id": 20, "thread_id": 2, "frames": [
            frame("load", "<frozen importlib._bootstrap>", 5), frame("read", tmp_path / "reader.py", 16)]},
        {"pid": 99, "os_thread_id": 30, "thread_id": 3, "frames": [frame("foreign", "other.py", 32)]},
    ]
    monkeypatch.setattr(product, "answers", health)
    monkeypatch.setattr(timeout, "_waits", lambda pid, tids: [(10, 99, 30), (10, 42, 20)])
    plan = {"app": {"health": "local", "seconds": 0}}
    with patch.dict(sys.modules, desktop_session=session(tmp_path, job, seen)), \
            patch.object(timeout, "_sample", side_effect=lambda pid: [] if job.ended else sample) as dump, \
            pytest.raises(ValueError, match="200 으로 답하지 않았다") as exc, \
            product.running(measure.episode_desktop, {}, plan, tmp_path, {}, measure.Halted(), tmp_path / "out.log",
                            {"hidden": "[masked]"}, "auto", root=tmp_path, quiet=False):
        pytest.fail("Timed out")
    dump.assert_called_once_with(42)
    message = str(exc.value)
    original = "PC 프로그램이 0초 안에 `local` 에 200 으로 답하지 않았다 — app started"
    assert job.ended and message.startswith(original) and escalation_key(message) == escalation_key(original)
    assert "voice:imports running progress=7" in message and "model:onnx/model.onnx" in message
    assert "load/[masked] failed progress=3" in message
    assert "thread 10 blas.py:247 <module> via worker.py:27 start" in message
    assert "critical section held by thread 20 reader.py:16 read" in message
    assert not any(text in message for text in ("foreign", "other.py", "private", "hidden", str(tmp_path)))


def test_the_program_must_answer_from_its_own_job_and_not_end(at_measure, tmp_path):  # noqa: F811 — the imported fixture
    tree, _ = at_measure
    s, plan = spec(), {"app": program(tree), "inputs": []}
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {})), \
            patch.object(product, "answers", lambda url: 200):
        with pytest.raises(ValueError, match="이미 다른 프로그램"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "a.log", {}, "auto"):
            pass
    answers = iter([None, 200])
    with patch.dict(sys.modules, desktop_session=session(tmp_path, job := Job(), {})), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: False):
        with pytest.raises(ValueError, match="띄운 PC 프로그램이 아니다"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "b.log", {}, "auto"):
            pass
    assert job.ended
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(done=True), {})), \
            patch.object(product, "answers", lambda url: None):
        with pytest.raises(ValueError, match="떠 있지 않고 끝났다"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "c.log", {}, "auto"):
            pass
    answers, statuses = iter([None, 200, 200]), iter([False, True])   # its own socket, ready on the second read
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {})), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: next(statuses) if status else True), \
            patch.object(product.time, "sleep", lambda s: None):
        with product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "e.log", {}, "auto") as build:
            pass
    (product.folder(s) / "data" / "oneshot-state.json").unlink()
    answers = iter([None, 200])   # up and answering, but keeping no state file: refused, the build's to fix
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {"stateless": True})), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: True), \
            patch.object(product.time, "sleep", lambda s: None):
        with pytest.raises(ValueError, match="oneshot-state.json"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "e2.log", {}, "auto"):
            pass
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {"refuse": "program"})), \
            patch.object(product, "answers", lambda url: None):
        with pytest.raises(ValueError, match="띄우지 못했다"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "f.log", {}, "auto"):
            pass   # Windows would not run it: the build's to fix, never a desktop stop
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {"refuse": "host"})), \
            patch.object(product, "answers", lambda url: None):
        with pytest.raises(RuntimeError, match="데스크톱"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "f2.log", {}, "auto"):
            pass   # the host could not make the job: the owner's, never a repair spent
    answers = iter([None, 200])
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {})), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: True), \
            patch.object(product.oneshot_desktop, "altered", lambda build: (_ for _ in ()).throw(PermissionError())):
        with pytest.raises(RuntimeError, match="다시 읽지 못했다"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "f3.log", {}, "auto"):
            pass   # a copy the host cannot read is never shown as one the program changed
    answers = iter([None, 200])
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {})), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: True):
        with pytest.raises(ValueError, match="자기 사본을 바꿨다"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "g.log", {}, "auto") as build:
            (Path(build["folder"]) / "cache.bin").write_bytes(b"beside itself")
    refusing = session(tmp_path, Job(), {})

    def refused(*a, **k):
        raise refusing.Refused("evidence not removed")
    refusing.look = refused   # a desktop that cannot be opened or cleaned is never charged to the build
    with patch.dict(sys.modules, desktop_session=refusing), patch.object(product, "answers", lambda url: None):
        with pytest.raises(RuntimeError, match="데스크톱"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "d.log", {}, "auto"):
            pass


@pytest.mark.parametrize("clean", [True, False])
def test_only_the_looks_final_exit_proof_reaches_the_holder(at_measure, tmp_path, clean):  # noqa: F811
    tree, _ = at_measure
    job, proofs = Job(), []
    member = {"pid": 4242, "created": 1, "exe": "app.exe"}
    late = {"clean": False, "reasons": ["no exit proven for pid 4242"], "held_left": 1}
    final = {"clean": clean, "reasons": [] if clean else late["reasons"], "members": [member]}
    stand_in = session(tmp_path, job, {"ready": True})
    opened = stand_in.look

    @contextlib.contextmanager
    def look(*args, **kwargs):
        with opened(*args, **kwargs) as inner:
            try:
                yield inner
            finally:
                assert not proofs
                inner.record["jobs"]["app"].update(proof=job.end(30), members=[member])
                if not clean:
                    raise stand_in.Refused(late["reasons"][0])

    stand_in.look = look
    holder = types.SimpleNamespace(root=lambda identity: None, ended=lambda proof, members: proofs.append((proof, members)))
    with patch.dict(sys.modules, desktop_session=stand_in), patch.object(job, "end", side_effect=[late, final]), \
            patch.object(product, "answers", side_effect=[None, 200]), patch.object(product, "vouched", return_value=True), \
            (contextlib.nullcontext() if clean else pytest.raises(RuntimeError, match="no exit proven")), \
            product.running(measure.episode_desktop, spec(), {"app": program(tree), "inputs": []}, tree, {}, measure.Halted(),
                            tmp_path / "app.log", {}, "auto", holder=holder):
        pass
    assert proofs == [(final, [member])]


def test_a_look_whose_record_cannot_be_written_still_leaves_its_members_noted(at_measure, tmp_path):  # noqa: F811
    tree, _ = at_measure
    s, plan = spec(), {"app": program(tree), "inputs": []}
    stand_in, member = session(tmp_path, Job(), {}), {"pid": 4242, "created": 1, "exe": "app.exe"}
    opened = stand_in.look

    @contextlib.contextmanager
    def look(root, name, disposable=False, own=False):   # its record write fails as the cleanup observes it
        with opened(root, name, disposable, own) as inner:
            inner.record = {"jobs": {"app": {"root": member, "members": [member], "proof": None}}}
            inner.observe = lambda: (_ for _ in ()).throw(OSError("record not written"))
            yield inner
    stand_in.look, proofs = look, []
    holder = types.SimpleNamespace(proof=None, root=lambda identity: None,
                                   ended=lambda proof, members=None: proofs.append((proof, members)))
    answers = iter([None, 200])   # nothing on the port before the start, then the program
    with patch.dict(sys.modules, desktop_session=stand_in), patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: True):
        with pytest.raises(OSError, match="record not written"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "o.log", {}, "auto", holder=holder):
            pass
    assert proofs == [(gpu_queue.UNREAD, [member])]
    proofs.clear()   # a desktop refused before any job was made: nothing to account for, nothing noted
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), {"refuse": "host"})), \
            patch.object(product, "answers", lambda url: None):
        with pytest.raises(RuntimeError, match="데스크톱"), \
                product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "r.log", {}, "auto", holder=holder):
            pass
    assert proofs == []


def test_the_status_and_the_process_answering_it_are_read_on_one_connection():
    import http.server

    class Health(http.server.BaseHTTPRequestHandler):
        code = 200

        def do_GET(self):   # an endpoint that speaks only HTTP/1.1, as `answers`' urllib does
            self.send_response(Health.code if self.request_version == "HTTP/1.1" else 505)
            self.end_headers()

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Health)
    with serving(server):
        url = f"http://127.0.0.1:{server.server_port}/api/link/info"
        assert product.vouched({os.getpid()}, url, status=True)   # this process accepted the very connection that said 200
        assert not product.vouched({os.getpid() + 1}, url, status=True)   # another process's socket
        Health.code = 503
        assert not product.vouched({os.getpid()}, url, status=True)   # its own socket, but not ready
    assert not product.vouched({os.getpid()}, url, status=True)   # nothing answers


def test_a_result_from_before_the_server_measured_first_is_measured_again_never_judged(with_person):
    given()
    old = {"n": 1, "head": o()["built_head"], "ts": 1, "folder": "m1", "status": "owner", "metrics": []}
    oneshot_spec.saved("budget", oneshot={"measures": [old]})
    with pytest.raises(HTTPException) as e:   # no verdict on a measurement the server never passed
        measure.decide("budget", measure.Decision(head=o()["built_head"], n=1, approve=True, note=""))
    assert e.value.status_code == 409
    started_once()   # the button measures, the server's own first
    assert o()["measures"][-1]["mode"] == "auto" and o()["measures"][-1]["status"] == "passed"


def test_an_input_changed_after_the_servers_pass_sends_it_back_to_the_servers_measurement(with_person):
    given()
    started_once()
    assert measure.shown(spec())["measure"]["next"] == "owner"
    measure.give("budget", "M1", measure.Value(value="https://example.test/live2", head=o()["built_head"],
                                               env="BUDGET_URL", kind="text"))
    assert o()["measures"][-1]["status"] == "stale" and measure.shown(spec())["measure"]["next"] == "auto"


def test_the_build_agent_gets_the_reports_notes_and_the_end_of_the_measured_log(with_person):
    tree, sent = with_person
    given(url="https://example.test/other")
    started_once()
    text = sent[-1][2]
    assert "The report's notes" in text and "로 불렀다" in text and KEY not in text   # masked, as kept
    assert "The end of the log of what it measured" in text


def test_pull_request_one_starts_the_servers_own_measurement_at_once(at_measure):  # noqa: F811 — the imported fixture
    pr = {"number": 1, "url": "https://github.test/pull/1"}
    calls, notes = [], []
    with patch.object(oneshot_publish, "published", lambda repo: pr), \
            patch.object(measure, "start", lambda repo, s: calls.append((repo, s.head))), \
            patch.object(oneshot_publish.work, "notice", lambda *a: notes.append(a)):
        oneshot_publish.publish("budget")
    assert calls == [("budget", o()["built_head"])] and not notes

    def missing(repo, s):
        raise HTTPException(400, "아직 넣지 않은 값: M1")
    with patch.object(oneshot_publish, "published", lambda repo: pr), patch.object(measure, "start", missing), \
            patch.object(oneshot_publish.work, "notice", lambda *a: notes.append(a)):
        oneshot_publish.publish("budget")
    assert "M1" in notes[-1][1]   # an input not given yet: the owner's press starts it


def test_the_owners_measurement_is_chosen_with_the_values_it_measures(with_person):
    given()
    started_once()
    assert measure.shown(spec())["measure"]["next"] == "owner"
    first = measure.planned

    def moved_meanwhile(*a, **k):   # a secret changed after the worker's first read, before the values' read
        plan = first(*a, **k)
        with measure.oneshot._lock:
            measure.retire(spec(), "비밀 값이 바뀌었다")
        return plan
    with patch.object(measure, "planned", moved_meanwhile):
        started_once()
    assert o()["measures"][-1]["mode"] == "auto"   # the server's own again, never the owner's on new values


def test_desktop_environment_keeps_the_release_lock_out_of_every_launch(plan_only):  # noqa: F811
    _, _, s = plan_only
    env = dict(ONESHOT_DEV_LOCK_HASH="release", ONESHOT_DEV_UI="1", ONESHOT_FEEDBACK_URL="loopback",
               ONESHOT_FEEDBACK_TOKEN="local")
    for mode in ("auto", "owner", "dev"):
        result = product.environment(s, {"inputs": []}, {}, env, mode)
        assert result.get("ONESHOT_DEV_LOCK_HASH") is None
        for name in product.DEV_ENV & env.keys():
            assert result.get(name) == (env[name] if mode == "dev" else None)
        with pytest.raises(ValueError):
            product.environment(s, {"inputs": []}, {"oneshot_dev_lock_hash": "wrong"}, {}, mode)


def test_web_check_visits_the_workbench_only_in_dev(plan_only, monkeypatch):  # noqa: F811
    from main import oneshot_serve_check as check

    tree, plan, s = plan_only
    starts, probes = [], []
    halt = measure.Halted()

    @contextlib.contextmanager
    def started(now, plan, tree, env, stop, log, hide, mode, **options):
        assert stop is halt and options["desktop"] is private_desktop
        assert "ONESHOT_DEV_LOCK_HASH" not in env and env[product.MODE] == mode
        assert not (product.DEV_ENV - {"ONESHOT_DEV_UI"}) & env.keys()
        starts.append((mode, env.get("ONESHOT_DEV_UI"), options.get("quiet")))
        yield

    monkeypatch.setattr(product, "started", started)
    monkeypatch.setattr(check, "static_page", lambda url, *a: probes.append((url, starts[-1][0])) or True)
    specs = types.SimpleNamespace(dirty=lambda _: False, note=lambda *a: None)
    env = dict.fromkeys(product.DEV_ENV | {"ONESHOT_DEV_LOCK_HASH"}, "inherited")
    assert not check.serving(tree, None, s, plan, env, {}, halt, product=product, specs=specs)
    assert starts == [("auto", None, None), ("dev", "1", True)]
    assert probes == [("http://127.0.0.1:8123/dev", "dev")]


def test_pc_route_uses_the_application_origin(plan_only):  # noqa: F811
    from main.oneshot_serve_check import dev_url

    tree, plan, spec = plan_only
    ui = plan["dev_ui"]
    ui["route"] = "/inspect/pipeline"
    assert dev_url(measure.checked(plan, spec, tree)) == "http://127.0.0.1:8123/inspect/pipeline"
    ui["mode"] = "embedded"
    with pytest.raises(ValueError, match="dev_ui.mode"):
        measure.checked(plan, spec, tree)
    ui["mode"] = "route"
    spec["oneshot"]["intent"]["kinds"] = ["webapp", "desktop"]
    plan.pop("serve")
    plan["app"] = program(tree)
    with patch.object(measure.oneshot_build, "tools", lambda o: None):
        assert dev_url(measure.checked(plan, spec, tree)) == "http://127.0.0.1:47999/inspect/pipeline"
        for bad in (None, "//example.org", "/../dev", "/dev?next=/"):
            with pytest.raises(ValueError, match="dev_ui.route"):
                measure.checked({**plan, "dev_ui": {**ui, "route": bad}}, spec, tree)
        for health in (None, "https://localhost/", "http://example.org", "http://127.0.0.1:65536/"):
            app = {"run": plan["app"]["run"]}
            if health:
                app["health"] = health
            with pytest.raises(ValueError, match="app.health"):
                measure.checked({**plan, "app": app}, spec, tree)
        ui["mode"] = "embedded"
        assert dev_url(measure.checked(plan, spec, tree)) is None


@pytest.mark.parametrize("measure_boot", [False, True])
def test_pc_route_checks_isolation_dom_and_lock(plan_only, monkeypatch, measure_boot):  # noqa: F811
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from main import oneshot_serve_check as check

    tree, plan, spec = plan_only
    route = plan["dev_ui"]["route"] = "/tools/inspect"
    plan["app"] = plan.pop("serve")
    launches = []
    markers = ''.join(f'<div id="{k}">visible</div>' for k in plan["dev_ui"]["skeleton"].values())

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != route or self.server.mode == "auto":
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(self.server.content.encode())

    @contextlib.contextmanager
    def started(now, plan, tree, env, halt, log, hide, mode, **options):
        probe = options.get("probe_hash")
        assert "ONESHOT_DEV_LOCK_HASH" not in env
        assert not probe or (probe.startswith("pbkdf2_sha256$") and probe in hide)
        launches.append((mode, bool(probe)))
        server.mode = mode
        server.content = '<main data-dev-ui="dev-ui:lock">PIN</main>' if probe else markers
        halt.started, halt.members, halt.finished, halt.data = time.time(), lambda: [], lambda: False, tree
        (tree / check.oneshot_state.STATE).write_text('{"ready":true,"tasks":[]}', encoding="utf8")
        yield

    monkeypatch.setattr(product, "started", started)
    monkeypatch.setattr(product, "folder", lambda *_: tree)
    monkeypatch.setattr(product, "desktop_build", lambda *args: launches.append(("build", False)))
    specs = types.SimpleNamespace(dirty=lambda _: False, note=lambda *a: None)
    with serving(HTTPServer(("127.0.0.1", 0), Page)) as server:
        plan["app"]["health"] = f"http://127.0.0.1:{server.server_port}/api/health"
        halt = measure.Halted()
        why = check.serving(tree, None, spec, plan, {"ONESHOT_DEV_LOCK_HASH": "old"}, {},
                            halt, product=product, specs=specs, measure_boot=measure_boot)
        assert not why, why
        prep = [("build", False)] if measure_boot else [("auto", False), ("auto", False)]
        assert launches == [*prep, ("dev", False), ("dev", True)]
        with pytest.raises(ValueError, match="404"):
            check.verify_auto(plan, halt, product)
        server.content += markers
        with pytest.raises(ValueError, match="PIN"):
            check.skeleton(plan, halt, locked=True)


@pytest.mark.parametrize("bind", [True, False])
def test_dev_check_requires_a_fresh_desktop_state(plan_only, monkeypatch, bind):  # noqa: F811
    from main import oneshot_serve_check as check

    tree, plan, spec = plan_only
    plan["app"] = {}
    plan.pop("serve")
    plan["dev_ui"]["mode"] = "embedded"
    path = tree / check.oneshot_state.STATE
    stale = dict(ready=True, tasks=[], dev_ui=dict(ready=True, skeleton=dict(stages=True, artifacts=True, feedback=True)))
    path.write_text(json.dumps(stale), encoding="utf8")
    starts = []

    @contextlib.contextmanager
    def started(now, plan, tree, env, halt, log, hide, mode, **options):
        starts.append(mode)
        if mode == "auto":
            halt.started, halt.members, halt.finished, halt.data = time.time(), lambda: [], lambda: False, tree
        else:
            assert halt.data is None and not path.exists()
            if bind:
                halt.data = tree
                path.write_text('{"ready":true,"tasks":[]}', encoding="utf8")
        yield

    monkeypatch.setattr(product, "started", started)
    monkeypatch.setattr(check, "SKELETON_WAIT", 0)
    specs = types.SimpleNamespace(dirty=lambda _: False, note=lambda *a: None)
    why = check.serving(tree, None, spec, plan, {}, {}, measure.Halted(), product=product, specs=specs)
    assert starts == ["auto", "auto", "dev"]
    assert ("dev_ui.ready" if bind else "상태 폴더") in why


def test_a_gate_log_that_cannot_be_removed_stops_for_the_owner(at_measure):  # noqa: F811 — the imported fixture
    tree, _ = at_measure
    run = types.SimpleNamespace(halt=measure.Halted(), put=lambda *a, **k: None,   # a gate run's note goes nowhere
                                chat=types.SimpleNamespace(id="c", parent_id=None))
    with patch.object(measure.shutil, "rmtree", lambda *a, **k: None), patch.object(measure.time, "sleep", lambda s: None), \
            pytest.raises(RuntimeError, match="임시 로그"):
        measure.serve_check(tree, run, spec())
    tries, removed = [], shutil.rmtree   # `measure.shutil` is this module: the real one, kept before the patch

    def busy_once(path, *a, **k):   # a file the ended backend held a moment ago, then let go
        tries.append(path)
        if len(tries) == 1:
            raise PermissionError("in use")
        removed(path)
    with patch.object(measure.shutil, "rmtree", busy_once), patch.object(measure.time, "sleep", lambda s: None):
        assert measure.serve_check(tree, run, spec()) == "" and len(tries) == 2


def test_the_builds_check_starts_a_set_up_program_again_and_refuses_setup_done_twice(at_measure, tmp_path):  # noqa: F811
    """Owner, 2026-12-02: every first-run setup removed and installed six Python environments again (50 minutes).
    The check starts the program a second time on the folder the first start set up; that start must set up
    nothing. A start that writes its log and state is fine; one that installs again is refused, naming where."""

    tree, _ = at_measure
    data, starts = tmp_path / "data", []
    data.mkdir()
    run = types.SimpleNamespace(halt=measure.Halted(), put=lambda *a, **k: None,
                                chat=types.SimpleNamespace(id="c", parent_id=None))

    def program_that(reinstalls: bool):
        @contextlib.contextmanager
        def started(now, plan, tree, env, halt, log, hide, mode, *a, **k):   # as `running` leaves it on `halt`
            plan["app"] = {}
            plan["dev_ui"]["mode"] = "embedded"
            halt.started, halt.members, halt.finished, halt.data = time.time(), lambda: [], lambda: False, data
            starts.append(mode)
            assert env[product.MODE] == mode and "ONESHOT_DEV_LOCK_HASH" not in env
            assert env.get("ONESHOT_DEV_UI") == ("1" if mode == "dev" else None)
            assert k.get("quiet") is (True if mode == "dev" else None)
            (data / "app.log").write_text(f"start {len(starts)}\n", encoding="utf-8")
            if len(starts) == 1 or reinstalls:   # first-run setup: an environment of many files
                venv = data / "runtime" / "venv" / "Lib"
                shutil.rmtree(data / "runtime", ignore_errors=True)
                venv.mkdir(parents=True)
                for i in range(1200):
                    (venv / f"m{i}.py").write_text("x", encoding="utf-8")
            state = dict(ready=True, tasks=[])
            if mode == "dev":
                state["dev_ui"] = dict(ready=True, skeleton=dict(stages=True, artifacts=True, feedback=True))
            (data / "oneshot-state.json").write_text(json.dumps(state), encoding="utf-8")
            yield None
        return started

    with patch.object(product, "started", program_that(reinstalls=False)):
        assert measure.serve_check(tree, run, spec()) == "" and starts == ["auto", "auto", "dev"]
    starts.clear()
    time.sleep(0.05)   # what the first check wrote is older than any start that follows
    with patch.object(product, "started", program_that(reinstalls=True)):
        why = measure.serve_check(tree, run, spec())
    assert "준비를 또 했다" in why and "`runtime/venv/Lib`" in why and starts == ["auto", "auto"]


def test_only_the_real_episode_requests_a_visible_launch_and_keeps_the_logs(
        with_person, tmp_path, monkeypatch):
    """The two auto paths differ by purpose, even when they launch the same binary."""

    tree, sent = with_person
    monkeypatch.setattr(oneshot_logs.tempfile, "gettempdir", lambda: str(tmp_path))
    run = types.SimpleNamespace(halt=measure.Halted(), put=lambda *a, **k: None,
                                chat=types.SimpleNamespace(id="c", parent_id=None))
    modes, real = [], measure.planned

    @contextlib.contextmanager
    def started(now, plan, tree, env, halt, log, hide, mode, *a, **k):
        modes.append((mode, k["desktop"]))
        halt.data = tmp_path
        state = dict(ready=True, tasks=[])
        if mode == "dev":
            state["dev_ui"] = dict(ready=True, skeleton=dict(stages=True, artifacts=True, feedback=True))
        (tmp_path / "oneshot-state.json").write_text(json.dumps(state), encoding="utf8")
        if k["desktop"] == measure.episode_desktop:   # the measurement's launch (the check's would move the test's tree)
            data = product.folder(now) / "data"
            data.mkdir(parents=True, exist_ok=True)
            (data / "app.log").write_text(f"measured, key={KEY}\n", encoding="utf-8")   # the program's own log
        yield None
    app = program(tree)
    shutil.rmtree(tree / "build")   # its launch is the stand-in's: the tree stays as committed
    def desktop_plan(*args):
        plan = real(*args)
        plan.pop("serve")
        plan["dev_ui"]["mode"] = "embedded"
        return {**plan, "app": app}

    with patch.object(measure, "planned", desktop_plan), \
            patch.object(product, "started", started):
        assert measure.serve_check(tree, run, spec()) == ""
        given(url="https://example.test/other")   # the measurement fails: the repair goes to the build
        started_once()
    assert modes == [("auto", private_desktop), ("dev", private_desktop), ("auto", measure.episode_desktop)]
    last = o()["measures"][-1]
    copy = oneshot_logs.root("budget") / f"measurement-{last['n']}-{int(last['ts'])}" / "app.log"
    assert KEY not in copy.read_text(encoding="utf-8") and str(copy) in sent[-1][2]
    kept = oneshot_spec.store("budget").folder / "measure" / last["folder"] / "program-logs" / "app.log"
    assert KEY not in kept.read_text(encoding="utf-8")   # the record's own copy stays with the measurement


def test_the_programs_output_reaches_the_disk_only_masked(at_measure, tmp_path):  # noqa: F811 — the imported fixture
    tree, _ = at_measure
    s, plan, seen = spec(), {"app": program(tree), "inputs": []}, {"log": f"printed {KEY} by mistake"}
    answers = iter([None, 200])
    with patch.dict(sys.modules, desktop_session=session(tmp_path, Job(), seen)), \
            patch.object(product, "answers", lambda url: next(answers)), \
            patch.object(product, "vouched", lambda pids, url, status=False: True):
        with product.running(measure.episode_desktop, s, plan, tree, {}, measure.Halted(), tmp_path / "k.log", {KEY: "[M2]"}, "auto"):
            pass
    assert not any(seen["evidence"].iterdir())   # never a raw log a failed cleanup could leave behind
    assert (tmp_path / "k.log").read_text(encoding="utf-8") == "printed [M2] by mistake"


def test_a_launch_setting_wins_over_the_runtime_default_and_no_input_takes_its_name(at_measure):  # noqa: F811 — the imported fixture
    tree, _ = at_measure
    s = spec()
    plan = {"inputs": [{"env": "BUDGET_URL"}]}
    env = {"USERPROFILE": "C:/Users/owner", "BUDGET_URL": "https://example.test/live"}
    got = product.environment(s, plan, {"USERPROFILE": "D:/run/data"}, env, "auto")
    assert got["USERPROFILE"] == "D:/run/data" and got["BUDGET_URL"] == "https://example.test/live"
    measured = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    served = {k: v for k, v in measured.items() if k != "serve"}
    app = program(tree)
    s["oneshot"]["intent"] = {"kinds": ["desktop"]}
    with patch.object(measure.oneshot_build, "tools", lambda o: None), \
            pytest.raises(ValueError, match="입력값이나 비밀값"):
        measure.checked({**served, "app": {**app, "run": {**app["run"], "env": {"BUDGET_URL": "{data}"}}}}, s, tree)


def test_a_stop_accepted_before_the_outcome_is_saved_holds(with_person):
    given()
    before = len(o().get("measures") or [])
    measure.HALTS["budget"] = measure.Halted()
    measure.stop("budget")
    record = {"n": before + 1, "head": o()["built_head"], "ts": 1, "folder": "m", "mode": "auto", "status": "passed"}
    try:
        assert measure.decided("budget", oneshot_spec.store("budget"), record, ({ENV}, 0)) is None
    finally:
        measure.HALTS.pop("budget", None)   # one process's tests share it: the next run starts unstopped
    assert len(o().get("measures") or []) == before and o()["stopped"]["reason"] == "measure"


def test_a_value_the_server_holds_under_a_credentials_name_is_masked():
    key, token = "UNRELATED_API_TOKEN", "tok-unrelated-123456"
    current = {"oneshot": {"intent": {"kind": "webapp"}, "design": {}}}
    with patch.dict(os.environ, {key: token}), patch.object(measure.colab_runner, "env_vars", return_value={}):
        env, hide = measure.env_of(current, {"inputs": []})
    assert env[key] == token
    assert measure.masked(f"env: {env[key]}", hide) == f"env: [{key}]"


def test_the_measurement_mode_is_never_a_design_secrets_name(plan_only):  # noqa: F811 — the imported fixture
    tree, plan, current = plan_only
    measure.checked(plan, current, tree)
    assert measure.oneshot_needs.STARTED.fullmatch("ONESHOT_MEASURE")   # refused at R1 for a new design
    with patch.object(measure.oneshot_needs, "secret_needs", lambda s: [("N9", {"env": "ONESHOT_MEASURE", "kind": "secret"})]), \
            pytest.raises(ValueError, match="ONESHOT_MEASURE"):   # a design saved before: its plan names the clash
        measure.checked(plan, current, tree)


def drained(captured, part):
    """Wait until the reader has shown `part`."""
    deadline = time.monotonic() + 10
    while part not in captured.text() and time.monotonic() < deadline:
        time.sleep(0.01)
    if part not in captured.text():
        captured.writer.close()
        pytest.fail(f"reader never showed {part!r} while the pipe was open")


def test_a_value_the_program_prints_with_windows_line_endings_is_masked():
    secret = "first-line-of-it\nsecond-line-of-it"
    captured = product.Captured({secret: "[M3]"})
    captured.writer.write(secret.replace("\n", "\r\n").encode() + b" done\r\n")
    assert captured.text(5) == "[M3] done\n"


def test_no_piece_of_a_value_survives_the_cut_that_trims_the_output():
    secret = "AAAA-first-line\nBBBB-second-line"
    # Move the cut through every character of the original secret. Moving the prefix
    # alone leaves the same suffix in the ring even if masking is entirely disabled.
    with patch.object(product.Captured, "LIMIT", 64):
        for tail in range(64 - len(secret) - 1, 66):
            captured = product.Captured({secret: "[M4]"})
            prefix, suffix = "x" * (64 + tail % 7), "y" * tail
            data = (prefix + secret + suffix).encode()
            for i in range(0, len(data), 7):
                captured.writer.write(data[i:i + 7])
            assert captured.text(5) == (prefix + "[M4]" + suffix)[-64:], tail


def test_a_look_while_the_program_still_writes_leaves_out_a_half_written_value():
    secret = "CCCC-half-written-value"
    captured = product.Captured({secret: "[M5]"})
    captured.writer.write(b"started " + secret[:12].encode())
    drained(captured, "started")
    assert "CCCC" not in captured.text()   # the rest may still come
    captured.writer.write(secret[12:].encode() + b" ok")
    assert captured.text(5) == "started [M5] ok"


def test_a_value_the_program_was_cut_off_writing_is_never_shown():
    secret = "first-line-of-it\nsecond-line-of-it"
    captured = product.Captured({secret: "[M6]"})
    captured.writer.write(b"ready\nfirst-line-of-it\n")   # the job ends here
    assert captured.text(5) == "ready\n"


def test_a_value_cut_off_inside_a_character_is_never_shown():
    secret = "üñ-value-é"
    captured = product.Captured({secret: "[M8]"})
    captured.writer.write(b"start " + secret.encode()[:-1])   # half of `é`, then the job ends
    assert captured.text(5) == "start "


def test_a_value_half_written_in_json_escapes_is_never_shown():
    secret = "DDDDvalue"
    captured = product.Captured({secret: "[M7]"})
    escaped = "".join(f"\\u{ord(c):04x}" for c in secret)
    captured.writer.write(f'{{"key": "{escaped[:30]}'.encode())
    drained(captured, '{"key"')
    assert "\\u0044" not in captured.text()   # five of its letters, each written as six characters
    captured.writer.write(f'{escaped[30:]}"}}'.encode())
    assert captured.text(5) == '{"key": "[M7]"}'


class Backend:
    """An `owned_job.Job` stand-in for the Windows backend: its start calls both callbacks before the resume, as
    the real one does under its gate."""

    def __init__(self, clean: bool = True, paused: threading.Event | None = None,
                 release: threading.Event | None = None):
        self.clean, self.resumed, self.paused, self.release = clean, False, paused, release
        self.roots, self.stray, self.refuse = [], [], False

    def start(self, argv, cwd, env, desktop, log, before_resume=None, last=None, gate=None):
        if self.refuse:   # created, its identity unread, rolled back with its exit unconfirmed
            self.stray.append({"pid": 1, "handle": None})
            raise owned_job.Refused("cannot read the identity of serve before it runs")
        root = {"pid": 1, "created": 1, "exe": "serve.exe"}
        self.roots.append({"pid": 1, "identity": root, "handle": None})
        before_resume(root)
        with gate if gate is not None else contextlib.nullcontext():
            last()
            if self.paused is not None:   # between the last look at the stop and the resume
                self.paused.set()
                self.release.wait(10)
            self.resumed = True
        return root

    def code(self, root):
        return None

    def members(self):
        return []

    def end(self, seconds):
        return {"clean": self.clean, "reasons": ["a process outlived the job"], "members": []}

    def close(self):
        pass


def backend(tmp_path: Path, job: Backend, halt, holder) -> None:
    with patch.object(owned_job, "Job", lambda: job), patch.object(product, "answers", lambda health: 200), \
            patch.object(product, "vouched", lambda *a, **k: True), \
            contextlib.contextmanager(product.owned_backend)(["serve"], tmp_path, {}, "http://127.0.0.1:9/h", 5,
                                                             halt, tmp_path / "serve.log", {}, holder):
        pass


def test_a_start_rolled_back_unconfirmed_still_gives_the_holder_its_end_proof(tmp_path):
    job, proofs = Backend(clean=False), []
    job.refuse = True
    holder = types.SimpleNamespace(root=lambda identity: None, ended=proofs.append)
    with pytest.raises(ValueError, match="묶어 둘 수 없었다"):
        backend(tmp_path, job, measure.Halted(), holder)
    assert len(proofs) == 1 and not proofs[0]["clean"]   # the next holder waits on it, never takes the lease over it
    job, proofs, closed = Backend(clean=False), [], []
    job.refuse, job.close = True, lambda: closed.append(True)
    job.end = lambda seconds: (_ for _ in ()).throw(KeyboardInterrupt())   # interrupted while its end is read
    with pytest.raises(KeyboardInterrupt):
        backend(tmp_path, job, measure.Halted(),
                types.SimpleNamespace(root=lambda identity: None, ended=proofs.append))
    assert proofs == [gpu_queue.UNREAD] and closed == [True]


def test_a_stop_accepted_while_the_backend_is_prepared_never_resumes_it(tmp_path):
    halt, job = measure.Halted(), Backend()
    holder = types.SimpleNamespace(root=lambda identity: halt.set(), ended=lambda proof: None)
    with pytest.raises(ValueError, match="사람이 멈췄다"):
        backend(tmp_path, job, halt, holder)
    assert not job.resumed


@pytest.mark.parametrize("stop", ["measurement", "build"])   # the measurement's stop, and a build turn's (`serve_check`)
def test_a_stop_pressed_between_the_last_look_and_the_resume_returns_after_the_resume(tmp_path, stop):
    from common import process
    from main import work

    halt = measure.Halted() if stop == "measurement" else work.Run(types.SimpleNamespace(id="c")).halt
    assert stop == "measurement" or isinstance(halt, process.Halt)
    paused, release = threading.Event(), threading.Event()
    job, raised = Backend(paused=paused, release=release), []
    holder = types.SimpleNamespace(root=lambda identity: None, ended=lambda proof: None)

    def launch():
        try:
            backend(tmp_path, job, halt, holder)
        except ValueError as error:
            raised.append(str(error))
    launcher = threading.Thread(target=launch)
    launcher.start()
    try:
        assert paused.wait(10)
        stopper = threading.Thread(target=halt.set)   # the stop endpoint, accepting the owner's stop now
        stopper.start()
        stopper.join(0.5)
        assert stopper.is_alive()   # it returns only after the resume: never while the launch may still go on
    finally:
        release.set()   # the launch holds this module's patches until it ends
        launcher.join(10)
    stopper.join(10)
    assert not stopper.is_alive() and job.resumed and raised == ["사람이 멈췄다"]   # the launch's own wait saw it


def test_a_stop_waits_on_a_resuming_launch_outside_the_shared_lock(monkeypatch):
    halt = measure.Halted()
    monkeypatch.setitem(measure.HALTS, "budget", halt)
    monkeypatch.setattr(measure.oneshot_spec, "spec_of", lambda repo: {})
    monkeypatch.setattr(measure.oneshot_spec, "view", lambda spec: {})
    with halt.gate:   # a launch between its last look at the stop and its resume
        stopper = threading.Thread(target=measure.stop, args=("budget",))
        stopper.start()
        deadline = time.monotonic() + 10
        while not halt.is_set():
            assert time.monotonic() < deadline, "the stop was never taken"
            time.sleep(0.01)
        assert measure.oneshot._lock.acquire(timeout=5)   # every other oneshot call goes on meanwhile
        measure.oneshot._lock.release()
        assert stopper.is_alive()   # the stop itself returns only after the resume
    stopper.join(10)
    assert not stopper.is_alive()


def test_a_launch_resuming_in_one_turn_holds_up_no_other_turns_shutdown(monkeypatch):
    from main import work

    stopped = []
    runs = [work.Run(types.SimpleNamespace(id=str(i), stop=lambda halt, i=i: stopped.append(i))) for i in range(2)]
    monkeypatch.setattr(work, "_turns", {threading.Thread(): run for run in runs})
    monkeypatch.setattr(work, "_sessions", {})
    monkeypatch.setattr(work, "_queued", {})
    with runs[0].halt.gate:   # the first turn's health launch, between its last look and its resume
        closer = threading.Thread(target=work.close_all, kwargs={"wait": False})
        closer.start()
        closer.join(10)   # nothing waits on the launch: its turn's thread is what the shutdown joins after
        assert not closer.is_alive() and stopped == [0, 1] and all(run.halt.is_set() for run in runs)


def test_a_backend_that_did_not_end_fails_its_caller_after_the_holder_is_told(tmp_path, monkeypatch):
    told = []
    holder = types.SimpleNamespace(root=lambda identity: None, ended=told.append)
    with pytest.raises(RuntimeError, match="백엔드를 끝내지 못했다"):
        backend(tmp_path, Backend(clean=False), measure.Halted(), holder)
    assert [proof["clean"] for proof in told] == [False]
    told.clear()   # a launch that failed already: the unended backend is still what the caller hears, with its cause
    monkeypatch.setattr(product, "answering", lambda *a: (_ for _ in ()).throw(ValueError("백엔드가 답하지 않았다")))
    with pytest.raises(RuntimeError, match="백엔드를 끝내지 못했다") as stopped:
        backend(tmp_path, Backend(clean=False), measure.Halted(), holder)
    assert [proof["clean"] for proof in told] == [False] and "답하지 않았다" in str(stopped.value.__context__)
