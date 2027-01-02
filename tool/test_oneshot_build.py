"""oneshot step 3b: the contract tests first, then the build, checked by the server.

See `docs/plans/oneshot/3-spec-backend.md` ("S4") and `6-free-stack.md`. The work turns are stand-ins:
each test writes what a session would have written, then hands the turn to the
check. Git and the project's test tool, pytest writing a JUnit report here, run for real in a temporary worktree.
"""

from contextlib import contextmanager
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

import oneshot_guard_hook as guard
from main import oneshot, oneshot_build, oneshot_logs, oneshot_review, oneshot_sheet as sheet, oneshot_spec, \
    runtime as runtime_mod, specs, work
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import DESIGN, GLOSSARY, REQS, fenced, world  # noqa: F401 — `world` is a fixture

RUNNER = f'"{sys.executable}" -m pytest -p no:cacheprovider -q --junitxml={{report}}'
GATE = RUNNER.replace("{report}", oneshot_build.REPORT)
SEND = oneshot_build.send   # the fixture replaces it; one test sends for real
TESTS = '''
def test_spending_adds_to_the_total():
    from app import add
    assert add(3000) == 3000


def test_a_month_lists_its_spendings():
    from app import month
    assert month("2026-10") == []
'''
APP = '''
def add(amount):
    return amount


def month(name):
    return []
'''


class Turn:
    def __init__(self, person=False):
        self.events, self.halt, self.person, self.token, self.turn = [], threading.Event(), person, "turn", "t1"
        self.chat = SimpleNamespace(id="c", parent_id=None)

    def put(self, payload):
        self.events.append(payload)


def elsewhere(fn):
    """As `work.run_turn` ends a turn: on the turn's own thread, never the one that sent it."""

    thread = threading.Thread(target=fn)
    thread.start()
    thread.join()


SERVE = '''import http.server, sys


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path in ("/health", "/dev") else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if self.path == "/dev":
            self.wfile.write(b'<ul id="dev-ui:stages"><li>Total</li></ul><output id="dev-ui:artifacts">0</output><button id="dev-ui:feedback">Report</button>')

    def log_message(self, *args):
        pass


http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Health).serve_forever()
'''


# A stage of the smoke: writes a file into its `{out}`, the last argument.
SMOKE = '''import pathlib, sys
pathlib.Path(sys.argv[-1], "made").write_text("ok", encoding="utf-8")
print("stage ran")
'''


def free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def measure_plan(port: int) -> dict:
    """The product's `.wiki/measure.json`: its own small server, and a script that reports one metric."""

    step = {"window": "브라우저", "do": "「키 만들기」를 누른다", "see": "키가 보인다"}
    return {"serve": {"command": f'"{sys.executable}" serve.py {port}', "health": f"http://127.0.0.1:{port}/health",
                      "seconds": 20},
            "measure": {"command": f'"{sys.executable}" measure.py {{out}}'},
            "episodes": [{"id": "total", "what": "합계를 받아 맞는지 본다", "metrics": ["total_ok"], "minutes": 1}],
            "smoke": {"input": {"command": f'"{sys.executable}" smoke.py {{out}}'},
                      "stages": [{"id": "total", "owns": ["serve.py"], "minutes": 1,
                                  "command": f'"{sys.executable}" smoke.py {{in}} {{data}} {{out}}'}]},
            "inputs": [{"id": "M1", "what": "합계를 받을 주소", "kind": "text", "env": "BUDGET_URL",
                        "guide": [step, step, {**step, "copy": "주소"}]}],
            "metrics": [{"id": "total_ok", "what": "합계가 맞다", "requirements": ["R1"], "pass": {"op": "==", "value": True}}]}


@pytest.fixture
def built_world(world):  # noqa: F811 — the imported fixture, requested by name
    prepare_design(world, free_port())
    with build_turns() as sent:
        yield world, sent


def prepare_design(tree, port):
    write(tree, ".gitignore", "__pycache__/\nartifacts/\n")
    write(tree, "serve.py", SERVE)
    write(tree, "smoke.py", SMOKE)
    write(tree, ".wiki/measure.json", json.dumps(measure_plan(port)))
    git(tree, "add", ".gitignore", "serve.py", "smoke.py", ".wiki/measure.json")
    git(tree, "commit", "-m", "design")
    oneshot_spec.saved("budget", requirements=REQS, oneshot={
        "glossary": GLOSSARY, "stage": "tests", "design": sheet.parsed(DESIGN), "design_head": git(tree, "rev-parse", "HEAD"),
        "working": "tests"})


@contextmanager
def build_turns():
    sent = []
    def send(*args):
        oneshot_spec.saved("budget", oneshot={"last_build_retry": getattr(args[2], "retry", None)})
        sent.append(args)
    with patch.object(oneshot_build, "send", send):
        yield sent


def told(contract=("test_budget.py",), config=(), command=RUNNER, **more) -> str:
    """A tests turn's answer: its `oneshot-runner` block."""

    return "썼다.\n" + fenced("oneshot-runner", {"command": command, "contract": list(contract), "config": list(config), **more})


def check(tree, final=None):
    return oneshot_build.checked(tree, Turn(), spec(), told() if final is None else final)


def report() -> str:
    done = oneshot_spec.spec_of("budget")["done"]
    return fenced("done-report", [{"item": item, "pass": True, "evidence": "pytest"} for item in done])


def to_build(tree, sent):
    write(tree, "test_budget.py", TESTS)
    run = Turn()
    then = oneshot_build.checked(tree, run, spec(), told())
    # The refusal it got, if any: it stayed at `tests` on CI's runner twice (2026-11-30, 2026-12-01) and never locally.
    assert then is not None and o()["stage"] == "build", getattr(run, "stop_detail", None)
    then()
    assert sent[-1][:2] == ("budget", "build")


# -- Tests first --------------------------------------------------------------------


def test_preflight_runs_the_pinned_suite_before_contacting_the_author(built_world):
    from main import handoff, oneshot_build, oneshot_preflight
    from test_handoff import ESCALATION

    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    current = spec()
    tid = current["oneshot"]["design"]["tests"][0]["id"]
    raw = fenced("escalation", {**ESCALATION, "target": tid, "scope": "fixtures"})
    with patch.object(handoff, "ask", side_effect=AssertionError("already passing")), \
            patch.object(handoff, "applied", return_value="redirect") as applied:
        assert handoff.escalated(tree, tree, Turn(), current, raw) == "redirect"
    evidence = applied.call_args.args[-2]["preflight"]
    assert evidence["cases"] == 2 and evidence["failed"] == [] and evidence["plan_valid"] and evidence["dirty"]
    assert tid in evidence["passed"] and evidence["serve_check"] == "not_run"
    assert "route" in evidence["dev_ui_modes"]["app"]
    assert json.loads(json.dumps(evidence)) == evidence
    write(tree, "app.py", APP.replace("return amount", "return 0"))
    failed = oneshot_build.probe(tree, Turn(), current)
    assert len(failed["failed"]) == 1
    value = dict(scope="fixtures", changes=[dict(id=failed["failed"][0], before="wrong input", after="valid input")])
    assert oneshot_preflight.problem(current, value, failed)
    value["impact"] = dict(verification="check input", next_stage="rerun gate", remaining_risks="verify startup")
    assert not oneshot_preflight.problem(current, value, failed)
    assert oneshot_preflight.problem(current, value, evidence)


@pytest.mark.parametrize("stage,stop,second", [
    ("tests", False, "done"), ("build", False, "error"), ("build-front", True, None), ("pr", False, None),
])
def test_only_interrupted_build_prompts_reconnect_once(stage, stop, second):
    from agent.chat_events import Event

    prompts, closed = [], []

    def say(text, halt):
        assert len(closed) == len(prompts)
        prompts.append(text)
        if stop:
            halt.set()
        if len(prompts) == 2 and second == "done":
            yield Event("done", "finished")
        else:
            yield Event("error", "timeout", {"acp_prompt_timeout": True})
        closed.append(True)

    run = object.__new__(oneshot_build.Turn)
    run.chat, run.halt, run.stage = SimpleNamespace(say=say), threading.Event(), stage
    events = list(run.reply("original stage and contract"))
    assert [e.kind for e in events] == (["progress", second] if second else ["error"])
    assert len(prompts) == (2 if second else 1)
    assert prompts[-1].endswith(prompts[0])

def test_missing_outcome_cannot_pass_in_done_report(built_world):
    tree, _ = built_world
    run = Turn()
    oneshot_build.checked(tree, run, spec(), told() + fenced("done-report", [{"evidence": "No provider bypass was added."}]))
    assert "미충족" in run.stop_detail and not getattr(run, "passed", False)


def test_the_tests_turns_gate_write_keeps_every_other_adapter_table(built_world):
    tree, sent = built_world
    adapter = tree / ".wiki/adapter.toml"
    table = '# what the release button reads\r\n[release]\r\nversion_source = "version.json"\r\n'
    (tree / ".wiki").mkdir(exist_ok=True)
    adapter.write_bytes(table.encode("utf-8"))   # a Windows editor's line endings, kept as they are
    git(tree, "add", ".wiki/adapter.toml")
    git(tree, "commit", "-qm", "release table")
    to_build(tree, sent)
    assert adapter.read_bytes().decode("utf-8") == f"{table}\r\n[slots]\r\ngate_cmd = {json.dumps(GATE)}\r\n"


def test_the_tests_turn_never_replaces_an_adapter_it_cannot_read(built_world):
    tree, sent = built_world
    broken = '[slots]\ngate_cmd =\n\n[release]\nversion_source = "version.json"\n'
    write(tree, ".wiki/adapter.toml", broken)
    write(tree, "test_budget.py", TESTS)
    check(tree)()
    assert sent[-1][1] == "tests" and "`.wiki/adapter.toml` 를 읽지 못했다" in sent[-1][2] and o()["stage"] == "tests"
    assert (tree / ".wiki/adapter.toml").read_text(encoding="utf-8") == broken   # left as it was, for the turn

def test_failing_planned_tests_are_committed_pinned_and_followed_by_the_build_turn(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    assert o()["tests_head"] == git(tree, "rev-parse", "HEAD") and o()["contract"] == ["test_budget.py"]
    assert git(tree, "status", "--porcelain") == "" and o()["runner"] == RUNNER and o()["gate"] == GATE
    assert f"gate_cmd = {json.dumps(GATE)}" in (tree / ".wiki/adapter.toml").read_text(encoding="utf-8")
    assert spec()["done"] == [GATE, "R1: 지출을 적으면 이번 달 합계에 더해진다", "R2: 지난 달 지출을 고르면 그 달 목록이 보인다"]
    assert o()["tests_head"] in sent[-1][2] and "`test_budget.py`" in sent[-1][2]


def test_a_retold_tests_turn_that_kept_the_contract_moves_on_from_head_past_an_untracked_app_file(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    first = o()["tests_head"]
    write(tree, "app.py", APP)   # the build's own file, not committed yet: the planned tests pass now
    oneshot_spec.saved("budget", oneshot={"stage": "tests", "working": "tests"})   # the owner's rewrite kept the contract
    then = check(tree)
    assert then is not None and o()["stage"] == "build" and o()["tests_head"] == first
    assert git(tree, "status", "--porcelain") == "?? app.py"   # left for the build turn after


def test_a_build_turn_that_asks_the_owner_waits_for_the_answer_with_no_retry(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    before = len(sent)
    asked = fenced("choices", {"question": "합계는 세금 포함인가?", "options": [{"label": "포함"}, {"label": "제외"}]})
    assert check(tree, "물어본다.\n\n" + asked) is None and len(sent) == before   # no retry replaces the question
    assert o()["stopped"]["reason"] == "asked" and o()["attempts"] == 0 and not o()["working"]
    assert o()["stopped"]["turn"]   # whose question it is: only that turn's form answers it (`oneshot_tell.tell`)
    oneshot_spec.saved("budget", oneshot={"stopped": None, "working": "build"})
    turn, real = Turn(), oneshot.Store.stop

    def refused(self, reason, *a, **k):
        if reason == "asked":
            raise OSError("disk")
        return real(self, reason, *a, **k)

    with patch.object(oneshot.Store, "stop", refused), pytest.raises(OSError):   # the question's stop is not saved
        oneshot_build.checked(tree, turn, spec(), "물어본다.\n\n" + asked)
    assert not getattr(turn, "checked", False)   # so the turn's end still stops the stage: never `working` with no turn and no stop
    oneshot_spec.saved("budget", oneshot={"stage": "pr", "stopped": None})   # the README turn: no work-log answer there
    check(tree, "물어본다.\n\n" + asked)   # its own check refuses the question, as a README turn may ask nothing
    assert (o().get("stopped") or {}).get("reason") != "asked"


@pytest.mark.parametrize("files, final, said", [
    ({"test_budget.py": TESTS}, "썼다.", "`oneshot-runner` 블록이 하나 있어야 한다"),
    ({"test_budget.py": TESTS}, told(command=GATE), "`{report}`"),
    # the published gate appends ` && …`, which a comment, a separator or a shell's exit here would skip
    ({"test_budget.py": TESTS}, told(command=RUNNER + " # contract suite"), "` && ` 로만 잇는다"),
    ({"test_budget.py": TESTS}, told(command=RUNNER + "\r"), "` && ` 로만 잇는다"),
    ({"test_budget.py": TESTS}, told(command=RUNNER + "; exit $LASTEXITCODE"), "` && ` 로만 잇는다"),
    ({"test_budget.py": TESTS}, told(command="exec " + RUNNER), "` && ` 로만 잇는다"),
    ({"test_budget.py": TESTS}, told(command=RUNNER + " && exit 0"), "` && ` 로만 잇는다"),
    ({"test_budget.py": TESTS}, told(command=RUNNER + " | Out-Null"), "` && ` 로만 잇는다"),
    ({"test_budget.py": TESTS}, told(contract=["tests/test_budget.py"]), "작업트리에 없다"),
    ({"test_budget.py": TESTS}, told(contract=["../outside.py"]), "작업트리에 없다"),
    ({"test_budget.py": TESTS}, told(command=f'"{sys.executable}" -c "pass" {{report}}'), "JUnit 보고서를 쓰지 않았다"),
    ({"test_budget.py": TESTS.replace('assert month("2026-10") == []', "assert True")
      .replace("from app import month", "pass")}, None, "아무것도 확인하지 않는다"),
    ({"test_budget.py": TESTS.split("\n\n\ndef test_a_month")[0]}, None, "test_a_month_lists_its_spendings"),
    ({"test_budget.py": "import pytest\n" + TESTS.replace("def test_a_month", "@pytest.mark.skip\ndef test_a_month")},
     None, "건너뛴"),
    ({"test_budget.py": "import app\n" + TESTS}, None, "JUnit 보고서에 없는"),   # a module that cannot be collected
])
def test_a_tests_turn_is_refused_with_the_reason_and_sent_back(built_world, files, final, said):
    tree, sent = built_world
    (tree.parent / "outside.py").write_text(TESTS, encoding="utf-8")
    for name, text in files.items():
        write(tree, name, text)
    then = check(tree, final)
    assert o()["stage"] == "tests" and o()["attempts"] == 1
    then()
    assert sent[-1][:2] == ("budget", "tests") and said in sent[-1][2]


def test_fixture_repin_uses_its_starting_commit_and_preserves_the_pinned_inventory(built_world):
    tree, _ = built_world
    write(tree, "test_budget.py", TESTS)
    assert check(tree, told()) is not None
    pinned = o()
    write(tree, "docs/handoff.json", json.dumps({"example": "test_a_month_lists_its_spendings"}))
    git(tree, "add", "docs/handoff.json")
    git(tree, "commit", "-m", "document the earlier build")
    base = git(tree, "rev-parse", "HEAD")
    write(tree, "unfinished.py", "changed = True\n")
    work = oneshot_build.fixture_work(tree, oneshot_build.changed(tree, base), pinned["contract"])
    oneshot_spec.saved("budget", oneshot={"stage": "tests", "working": "tests", "retell_to": "build",
                                         "fixture_from": base, "fixture_work": work})
    write(tree, "test_budget.py", TESTS + "\n# corrected fixture\n")
    write(tree, "unfinished.py", "changed = False\n")
    assert "unfinished.py" in oneshot_build.tested(tree, None, spec())
    (tree / "unfinished.py").unlink()
    assert "unfinished.py" in oneshot_build.tested(tree, None, spec())
    write(tree, "unfinished.py", "changed = True\n")
    write(tree, "extra.py", "changed = True\n")
    assert "extra.py" in oneshot_build.tested(tree, None, spec())
    (tree / "extra.py").unlink()
    assert check(tree, told(contract=["test_budget.py", "docs/handoff.json"])) is not None
    result = o()
    assert result["stage"] == "build" and result["tests_head"] != base and not result.get("fixture_from")
    assert all(result[k] == pinned[k] for k in ("runner", "gate", "contract", "cases"))
    assert not result.get("fixture_work") and git(tree, "status", "--short", "--", "unfinished.py") == "?? unfinished.py"


def test_each_parameter_case_is_pinned_and_only_the_turns_files_are_committed(built_world):
    tree, sent = built_world
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    (tree / "app.py").unlink()   # staged, but gone from the worktree: not a change the turn may commit
    write(tree, "test_budget.py", "import pytest\n" + TESTS.replace(
        "def test_a_month", '@pytest.mark.parametrize("m", ["2026-10", "2026-11"])\ndef test_a_month')
        .replace('month("2026-10")', "month(m)").replace("spendings():", "spendings(m):"))
    # xunit1 names each case's file; the default xunit2 does not, and the file is then empty
    assert check(tree, told(command=RUNNER + " -o junit_family=xunit1")) is not None and o()["cases"] == [
        ["test_budget", "test_a_month_lists_its_spendings[2026-10]", "test_budget.py"],
        ["test_budget", "test_a_month_lists_its_spendings[2026-11]", "test_budget.py"],
        ["test_budget", "test_spending_adds_to_the_total", "test_budget.py"]]
    assert git(tree, "show", "--name-only", "--format=", "HEAD").split() == [".wiki/adapter.toml", "test_budget.py"]


def test_a_case_from_another_file_or_reported_twice_does_not_stand_in_for_a_pinned_one(built_world):
    pin = ["tests.a.b.test_total", "test_spending_adds_to_the_total"]
    other = (*pin, "tests/a/b/test_total.py", "passed")
    assert "돌지 않음" in oneshot_build.green([[*pin, "tests/a.b/test_total.py"]], [other])
    # with no file in the report the two cannot be told apart: only both running shows it
    assert "두 번 이상" in oneshot_build.green([[*pin, ""]], [(*pin, "", "passed")] * 2)
    assert oneshot_build.green([[*pin, ""]], [(*pin, "", "passed")]) == ""
    month = ("tests.a.b.test_total", "test_a_month_lists_its_spendings", "", "failure")
    assert "구별하지 못하는" in oneshot_build.red(spec(), [month, (*pin, "", "failure"), (*pin, "", "failure")])


def test_a_planned_name_matches_in_any_case_and_with_a_parameter_but_not_as_a_prefix():
    assert oneshot_build.named("test_add", "Test_Add") and oneshot_build.named("test_add", "test_add[1]")
    assert oneshot_build.named("test_add", "test_add (one)")
    assert not oneshot_build.named("test_add", "test_add_more") and not oneshot_build.named("test_add", "test_ad")
    for other in ("test_add unrelated scenario", "test_add (one", "test_add[1", "test_add.extra", "test_add/sub"):
        assert not oneshot_build.named("test_add", other), other


def test_the_report_path_reaches_the_runner_as_written(tmp_path):
    shown = tmp_path / "it's $HOME, $(x) and it’s ‘quoted’ ‚so‛" / "run.xml"
    command = f'"{sys.executable}" -c "import sys; print(ascii(sys.argv[1]))" ' + oneshot_build.literal(shown.as_posix())
    _, text, cut = specs.gate(command, tmp_path, threading.Event(), timeout=60)
    assert not cut and ascii(shown.as_posix()) in text, text


def test_a_reports_relative_file_is_read_from_the_runners_declared_root_and_nothing_else(tmp_path):
    for f in ("web/tests/test_budget.py", "api/tests/test_budget.py", "tests/test_budget.py"):
        write(tmp_path, f, "")   # the same ending three times: none is guessed
    assert oneshot_build.source(tmp_path, "tests\\test_budget.py", "web") == "web/tests/test_budget.py"   # `cd web`
    assert oneshot_build.source(tmp_path, "tests/test_budget.py", "") == "tests/test_budget.py"
    assert oneshot_build.source(tmp_path, "./web/tests/test_budget.py", "") == "web/tests/test_budget.py"
    assert oneshot_build.source(tmp_path, "../api/tests/test_budget.py", "web") == "api/tests/test_budget.py"
    assert oneshot_build.source(tmp_path, str(tmp_path / "web/tests/test_budget.py"), "api") == "web/tests/test_budget.py"


@pytest.mark.parametrize("more, ok", [({"root": "web"}, True), ({}, False)])
def test_a_runner_below_the_root_pins_its_cases_only_from_the_folder_it_declares(built_world, more, ok):
    tree, sent = built_world
    write(tree, "web/test_budget.py", TESTS)
    # pytest names each case's file from its rootdir, as a runner started with `cd web` would
    command = RUNNER + " -o junit_family=xunit1 --rootdir web web"
    check(tree, told(contract=["web/test_budget.py"], command=command, **more))()
    if ok:
        assert o()["stage"] == "build" and {c[2] for c in o()["cases"]} == {"test_budget.py"}
    else:
        assert o()["stage"] == "tests" and "`contract` 에 없는 파일" in sent[-1][2] and "— test_budget.py" in sent[-1][2]


@pytest.mark.parametrize("root", ["..", "missing", "web/test_budget.py", 3])
def test_a_root_outside_the_worktree_or_not_a_folder_is_refused(built_world, root):
    tree, sent = built_world
    write(tree, "web/test_budget.py", TESTS)
    check(tree, told(contract=["web/test_budget.py"], root=root))()
    assert "`root` 는" in sent[-1][2] and o()["stage"] == "tests"


@pytest.mark.parametrize("name, fields", [("backend.md", {}), ("core.md", {"modules": []})])
def test_only_the_generated_sheet_is_exempt_in_the_rescued_core(built_world, name, fields):
    tree, _ = built_world
    current = spec()
    record = current["oneshot"]
    record["design"].update(fields)
    text = sheet.sheet(current)
    assert "test_spending_adds_to_the_total" in text
    for file in ("backend.md", "core.md", "notes.md"):
        write(tree, "docs/design/" + file, text)
    git(tree, "add", "docs/design")
    git(tree, "commit", "-m", "Record design sheets")
    head = git(tree, "rev-parse", "HEAD")
    record.update(active_slice="S1", rescue={"core": "S1", "from_head": head, "adopt_drift": True})
    assert oneshot_build.checkpoint_sheets(tree, record) == {"docs/design/" + name}
    assert not oneshot_build.checkpoint_sheets(tree, {**record, "active_slice": "S2"})
    assert not oneshot_build.checkpoint_sheets(tree, {**record, "rescue": None})


def test_a_planned_case_from_a_file_left_out_of_the_contract_is_refused(built_world):
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS)
    generated = [("tests.generated", n, "tests/generated.py", "failure")
                 for n in ("test_a_month_lists_its_spendings", "test_spending_adds_to_the_total")]
    with patch.object(oneshot_build, "junit", lambda *a: generated):
        check(tree)()
    assert "`contract` 에 없는 파일" in sent[-1][2] and "tests/generated.py" in sent[-1][2] and o()["stage"] == "tests"


def test_a_run_from_before_version_2_that_reaches_the_tests_turn_records_version_2(built_world):
    tree, sent = built_world
    oneshot_spec.saved("budget", oneshot={"version": 1})
    write(tree, "test_budget.py", TESTS)
    assert check(tree) is not None and o()["stage"] == "build" and o()["version"] == 2
    with pytest.raises(HTTPException, match="스택"):   # but it left S2 before version 3: its stack is the card's
        oneshot_spec.supported(o())


def test_a_test_file_changed_while_its_run_is_checked_is_refused(built_world):
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS)
    real = oneshot_build.junit

    def junit(path, *a):
        write(path, "test_budget.py", TESTS + "\n# changed\n")
        return real(path, *a)

    with patch.object(oneshot_build, "junit", junit):
        check(tree)()
    assert "바뀌었다" in sent[-1][2] and o()["stage"] == "tests" and git(tree, "log", "-1", "--format=%s") == "design"


@pytest.mark.parametrize("when", ["during the commit", "after the check, while the turn is recorded"])
def test_a_halt_before_the_next_turn_stops_instead_of_sending_it(built_world, when):
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS)
    real, run = oneshot_build.tested, Turn()

    def tested(path, run, spec, final):
        why = real(path, run, spec, final)
        if when == "during the commit":
            run.halt.set()
        return why

    with patch.dict(oneshot_build.STAGES, {"tests": (tested, *oneshot_build.STAGES["tests"][1:])}):
        then = oneshot_build.checked(tree, run, spec(), told())
    run.halt.set()   # either way, set by the time `work.run_turn` calls `then`
    then()
    assert not sent and o()["stage"] == "build" and o()["stopped"]["reason"] == "block"
    oneshot_spec.resume("budget")
    assert sent[-1][:2] == ("budget", "build")


def test_each_case_is_pinned_by_its_class_through_inheritance_and_any_parameter_id(built_world):
    tree, sent = built_world
    write(tree, "tests/helpers.py", "import pytest\n\n\nclass Base:\n"
                                    "    @pytest.mark.parametrize('case', [pytest.param(3000, id='lookup::empty')])\n"
                                    "    def test_spending_adds_to_the_total(self, case):\n"
                                    "        from app import add\n        assert add(case) == case\n")
    write(tree, "tests/test_budget.py", "from helpers import Base\n\n\nclass TestApi(Base):\n    pass\n\n\n"
                                        "def test_a_month_lists_its_spendings():\n"
                                        "    from app import month\n    assert month('2026-10') == []\n")
    check(tree, told(contract=["tests/test_budget.py", "tests/helpers.py"]))()
    (month, month_case, _), (add, add_case, _) = o()["cases"]
    assert (month_case, add_case) == ("test_a_month_lists_its_spendings", "test_spending_adds_to_the_total[lookup::empty]")
    assert add == month + ".TestApi"
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "build")
    assert check(tree, "만들었다.\n" + report()) is not None and o()["stage"] == "measure"


def test_existing_local_plan_gets_schema_on_demand_but_keeps_the_measurement_rules(tmp_path):
    spec = {"worktree": str(tmp_path), "oneshot": {}}
    chat = SimpleNamespace(is_codex=True, bypass=True)
    def prompt():
        return oneshot_build.scoped_turn("build", {}, oneshot_build.MEASURE_CONTRACT, spec, chat=chat)
    original = prompt()
    plan = tmp_path / ".wiki/measure.json"
    plan.parent.mkdir()
    plan.write_text("{}", encoding="utf-8")
    compact = prompt()
    assert len(compact) < len(original) / 2 and str(oneshot_build.MEASURE_GUIDE) in compact
    assert all(x in compact for x in ("Never run pre_measure", "ONESHOT_MEASURE", "smoke", "oneshot-answers"))
    chat.bypass = False
    assert prompt() == original


def test_automatic_restart_only_resumes_an_unchanged_interrupted_trial_once(built_world):
    tree, sent = built_world
    run = SimpleNamespace(stage="tests", experiment=oneshot_build.rrsi.plan(o(), "tests", "base", 3),
                          verify_head="", chat=SimpleNamespace(repo=tree))
    stop = {"stopped": {"state": "tests", "reason": "restart", "detail": "restart"}}
    assert not oneshot_build.restart_point(o(), {"stopped": {"reason": "block"}}, run)
    assert not oneshot_build.restart_point({**o(), "owner_watch": {"turn": "x"}}, stop, run)
    assert not oneshot_build.restart_point({**o(), "rrsi": {"history": [{"verdict": "interrupted"}]}}, stop, run)
    write(tree, "app.py", APP)
    checkpoint = oneshot_build.restart_point(o(), stop, run)
    oneshot_spec.saved("budget", oneshot={"working": None, "stopped": checkpoint, "attempts": 2})
    assert ("budget", "") in oneshot_spec.recover()
    write(tree, "app.py", APP + "# changed")
    oneshot_spec.continue_interrupted("budget", "")
    assert not sent and o()["stopped"] == checkpoint
    write(tree, "app.py", APP)
    oneshot_spec.continue_interrupted("budget", "")
    oneshot_spec.continue_interrupted("budget", "")
    assert len(sent) == 1 and "server restarted" in sent[0][2] and o()["attempts"] == 2


def test_restart_after_test_contract_before_dispatch_can_resume_build(built_world):
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS)
    assert check(tree) is not None and not sent   # dispatch was lost after the contract was saved
    assert o()["stage"] == "build" and not o().get("working")
    pinned = o()["tests_head"]
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart" and o()["tests_head"] == pinned
    oneshot_spec.resume("budget")
    assert [item[:2] for item in sent] == [("budget", "build")]


def test_a_restart_between_a_refusal_and_its_resend_leaves_the_stage_resumable(built_world):
    tree, sent = built_world
    oneshot_spec.saved("budget", oneshot={"working": "tests"})
    write(tree, "app.py", APP)
    assert check(tree) is not None and not sent   # the resend is returned; the server stops before it goes
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart"


def test_the_same_refusal_at_the_cap_is_researched_then_stops_only_if_it_holds_after(built_world):
    from main import oneshot_research
    tree, sent = built_world
    # The contract-test turn is counted on the HEAD it started on too: only the backend build is exempt.
    oneshot_spec.saved("budget", oneshot={"turn_head": git(tree, "rev-parse", "HEAD")})
    write(tree, "app.py", APP)
    begun = []
    with patch.object(oneshot_research, "begin", lambda repo, chk, **kw: begun.append(chk(o()))):
        for n in range(1, oneshot_build.MAX_ATTEMPTS + 1):   # the same reason, counted on
            assert check(tree) is None or n < oneshot_build.MAX_ATTEMPTS
            assert o()["attempts"] == n
    assert begun and o()["working"] == "research" and not o().get("stopped") and not sent
    assert o()["auto_research"]["auto"]["stage"] == "tests" and o()["auto_research"]["auto"]["stop"] == "tests"
    oneshot_spec.saved("budget", oneshot={"attempts": oneshot_build.MAX_ATTEMPTS - 1, "working": "tests"})
    with patch.object(oneshot_research, "begin", lambda *a: pytest.fail("researched twice")):
        assert check(tree) is None and not sent   # the same reason after its research: the owner's stop
    assert o()["stopped"]["reason"] == "tests" and "딥서칭 뒤에도" in o()["stopped"]["detail"]


def test_only_the_exact_approved_case_waits_for_its_episode():
    from main import oneshot_contract as contract
    binding = {"episode": "dub13", "classname": "contract", "file": "tests/audio.rs"}
    spec = {"oneshot": {"design": {"tests": [{"test_name": "test_audio", "after_measure": binding},
                                             {"test_name": "test_input"}]}}}
    deferred = ("contract", "test_audio", "tests/audio.rs", "skipped")
    ordinary = ("contract", "test_input", "tests/input.rs", "failure")
    assert contract.red(spec, [deferred, ordinary]) == ""
    for rows in ([ordinary], [deferred, deferred, ordinary], [("wrong", *deferred[1:]), ordinary],
                 [deferred, (*ordinary[:3], "skipped")]):
        assert contract.red(spec, rows)
    pins = [deferred[:3]]
    for rows in ([], [deferred], [(*deferred[:3], "passed")] * 2, [("wrong", *deferred[1:3], "passed")]):
        assert contract.green(pins, rows)
    assert not contract.green(pins, [(*deferred[:3], "passed")])


@pytest.mark.parametrize("tails", [("same stage smoke failure", "same stage smoke failure"),
                                  ("gate failed\n1 failed in 0.11s", "gate failed\n1 failed in 0.12s")])
def test_a_build_repeating_the_same_refusal_on_the_same_head_goes_to_research(built_world, tails):
    tree, sent = built_world
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build", "turn_head": git(tree, "rev-parse", "HEAD")})
    reasons = iter(tails)
    def refused():
        return oneshot_build.judged_turn(tree, Turn(), spec(), "", "build", {}, next(reasons))
    with patch.object(oneshot_build.oneshot_escalate, "stuck") as research:
        refused()()
        assert len(sent) == 1 and not research.called
        assert refused() is None and len(sent) == 1 and research.call_count == 1


@pytest.mark.parametrize("cap", [True, False])
def test_rescue_pause_prevents_automatic_research(built_world, cap):
    from main import oneshot_research
    tree, sent = built_world
    why = "Missing output"
    retry = [git(tree, "rev-parse", "HEAD"), oneshot_build.oneshot_escalate.key(why), None, None]
    turn = oneshot_build.Turn(SimpleNamespace(id="c", parent_id=None), "budget", "build", False)
    oneshot_spec.saved("budget", oneshot={"stage": "build", "working": "build", "pause_for_rescue": True,
        "inflight": {"role": "build", "turn": turn.token}, "last_build_retry": None if cap else retry,
        "attempts": oneshot_build.MAX_ATTEMPTS - 1 if cap else 0, "attempts_seen": [retry[1]]})
    with patch.object(oneshot_research, "begin") as begin:
        following = oneshot_build.judged_turn(tree, turn, spec(), "", "build", {}, why)
        pending = o()
        elsewhere(turn.finish)
        if following:
            following()
        begin.assert_not_called()
    assert pending["pause_for_rescue"] and pending["working"] == "build" and not pending.get("stopped")
    assert not sent and not o()["working"] and o()["stopped"]["reason"] == "rescue"


def test_frontend_changes_cannot_reuse_evidence_for_the_previous_candidate(built_world):
    from main.oneshot_contract import Remeasure, candidate_changed
    tree, sent = built_world
    to_build(tree, sent)
    measured = git(tree, "rev-parse", "HEAD")
    design = o()["design"]
    test = design["tests"][0]
    pin = next(p for p in o()["cases"] if p[1] == test["test_name"])
    test["after_measure"] = {"episode": "total", "classname": pin[0], "file": pin[2]}
    record = {"head": measured, "tests_head": o()["tests_head"], "owner": {"approve": True},
              "episodes": [{"id": "total", "ok": True, "contracts_passed": True, "contracts": [pin]}]}
    oneshot_spec.saved("budget", oneshot={"design": design, "stage": "build-front", "built_head": measured,
                                          "measures": [record], "working": "build-front"})
    write(tree, "docs/design/front.md", "approved screen")
    git(tree, "add", "docs/design/front.md")
    git(tree, "commit", "-m", "screen design")
    assert not candidate_changed(tree, measured, git(tree, "rev-parse", "HEAD"))
    write(tree, "app.py", "changed backend")
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "changed implementation")
    new = git(tree, "rev-parse", "HEAD")
    with patch.object(oneshot_build, "junit") as runner:
        why = oneshot_build.held(tree, Turn(), spec(), {"head": new})
    assert isinstance(why, Remeasure) and not runner.called
    with patch.object(oneshot_build, "build_text", return_value="Rebuild before measuring"):
        follow = oneshot_build.judged_turn(tree, Turn(), spec(), "", "build-front", {}, why)
        follow()
    assert o()["stage"] == "build" and sent[-1][:2] == ("budget", "build")


def test_a_restart_before_evidence_refresh_dispatch_leaves_a_resumable_build(built_world):
    from main.oneshot_contract import Remeasure
    tree, sent = built_world
    oneshot_spec.saved("budget", oneshot={"stage": "pr", "working": "pr"})
    follow = oneshot_build.judged_turn(tree, Turn(), spec(), "", "pr", {}, Remeasure("new candidate"))
    assert follow is not None and not sent and o()["working"] == "build"
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart" and not o()["working"]
    with patch.object(oneshot_build, "build_text", return_value="resume evidence build"):
        oneshot_spec.resume("budget")
    assert sent[-1][:2] == ("budget", "build")


# -- The build ----------------------------------------------------------------------

@pytest.mark.parametrize("repair", [False, True])
def test_a_build_with_a_full_report_a_green_gate_and_every_planned_test_passing_moves_to_the_measurement(built_world, repair):
    tree, sent = built_world
    to_build(tree, sent)
    if repair:
        oneshot_spec.saved("budget", oneshot={"stage": "measure", "fix": "measure", "episode_from": "video"})
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "build")
    then = check(tree, "만들었다.\n" + report())
    assert o()["stage"] == "measure" and o()["built_head"] == git(tree, "rev-parse", "HEAD")
    assert o()["working"] == "publish"   # pull request #1 goes up first
    made = list((oneshot_spec.store("budget").folder / "smoke" / "total").glob("*/made"))   # the smoke's stage ran
    if repair:
        assert not made and o()["episode_from"] == "video" and not o()["fix"]
    else:
        assert len(made) == 1 and made[0].read_text(encoding="utf-8") == "ok"
    begun = []
    with patch("main.oneshot_publish.begin", begun.append):
        then()
    assert begun == ["budget"]   # the real measurement follows, then the review


@pytest.mark.parametrize("fix", ["measure", "review"])
def test_repair_scope_freezes_live_checks_until_an_active_gap_or_targeted_finding(built_world, fix):
    tree, _ = built_world
    script = "tools/live check.ps1"
    plan = measure_plan(8000)
    plan["measure"]["command"] = r'pwsh -File ".\tools\live check.ps1" {out}'
    write(tree, script, "original")
    write(tree, ".wiki/measure.json", json.dumps(plan))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "baseline")
    base = git(tree, "rev-parse", "HEAD")
    s = spec()
    state = s["oneshot"]
    state.update(fix=fix, tests_head=base, built_head=base, gate="pytest", contract=[],
                 measures=[{"head": base, "status": "failed", "ts": 20}])
    def prompt():
        return oneshot_build.build_text(s)

    text = prompt()
    assert all(item in text for item in ("minimal diff", "Preserve working architecture", "external timeout",
                                         "fast offline test suite", "Do not edit or expand", "Do not add live"))
    brief = {"measure_gap": {"missed_scenario": "uncovered step"}}
    state["last_defect_brief"] = {"brief": brief, "raw": ["missed"], "ts": 12}
    assert "Do not edit or expand" in prompt()  # An audit record by itself no longer grants permission.
    state["told"] = [{"text": "missed", "defect": True, "ts": 10, "brief": brief}]
    assert "active `measure_gap`" in prompt() and "Do not edit or expand" not in prompt()
    state["measures"].append({"head": base, "status": "passed", "ts": 30})
    text = prompt()
    assert "Do not edit or expand" in text and "uncovered step" not in text and f"last passing build `{base}`" in text
    if fix == "review":
        state["reviews"] = [{"head": base, "verdict": "refuse", "findings": [
            {"severity": "P1", "location": script + ":42"}, {"severity": "P2", "location": ".wiki/measure.json"}]}]
    else:
        issue = {"kind": "contract", "scenario": "query", "detail": f"broken `{script}`"}
        state["measures"].append({"head": base, "status": "failed", "ts": 40, "violations": [issue]})
    assert "explicit measurement finding" in prompt()
    assert oneshot_build._repair_scope(s) == (base, {Path(".wiki/measure.json")}, {Path(script)})
    state["fix"] = "plan"
    assert "Do not edit or expand" not in prompt()


def test_repair_scope_rejects_committed_measurement_edits_before_running_the_gate(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "measure.py", "original")
    git(tree, "add", "measure.py")
    git(tree, "commit", "-m", "measured")
    base = git(tree, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"stage": "measure", "fix": "measure", "built_head": base})
    write(tree, "measure.py", "more live calls")
    write(tree, ".wiki/measure.json", "{}")
    git(tree, "commit", "-am", "unsolicited")
    check(tree, report())()
    assert all(p in sent[-1][2] for p in ("실측 범위", "measure.py", "measure.json", base))
    assert "Do not edit or expand" in sent[-1][2]
    assert o()["built_head"] == base


@pytest.mark.parametrize("mode", ["boot", "app", "empty", "display", "missing_input"])
def test_review_fast_path_retains_standalone_health_when_measure_cannot_boot(built_world, mode):
    from main import oneshot_measure
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "app")
    plan = measure_plan(8000)
    if mode != "missing_input":
        plan["inputs"] = []
    if mode == "empty":
        plan["episodes"] = []
    if mode == "display":
        plan["display_only"] = True
    if mode == "app":
        plan["app"] = {"run": {"folder": "dist", "program": "check.exe"}, "health": plan.pop("serve")["health"]}
    with patch.object(oneshot_measure, "planned", return_value=plan), \
            patch.object(oneshot_measure.product, "desktop_build") as freeze, \
            patch.object(oneshot_measure.product, "started", side_effect=AssertionError("duplicate boot")), \
            patch.object(oneshot_measure, "serve_check", return_value="") as health:
        check(tree, report())
    assert o()["stage"] == "measure"
    assert health.call_count == (mode not in ("boot", "app"))
    assert freeze.call_count == (mode == "app")
    assert list((oneshot_spec.store("budget").folder / "smoke/total").glob("*/made"))


@pytest.mark.parametrize("reason", ["disabled", "empty", "display", "missing_input", "unassigned"])
def test_desktop_keeps_the_full_startup_check_without_immediate_measurement(tmp_path, reason):
    from main import oneshot_measure
    plan = measure_plan(8000)
    plan["app"] = plan.pop("serve")
    active = {"id": "S2", "verify": {"measure": [] if reason == "unassigned" else ["R1"]}}
    current = {"oneshot": {"active_slice": "S2", "slices": [active]}}
    if reason != "missing_input":
        plan["inputs"] = []
    if reason == "display":
        plan["display_only"] = True
    if reason == "empty":
        plan["episodes"] = []
    with patch.object(oneshot_measure, "serve_check", return_value="checked") as check:
        assert oneshot_measure.check_startup(tmp_path, None, current, plan, reason != "disabled") == "checked"
        check.assert_called_once_with(tmp_path, None, current)


def test_review_fast_path_locks_unrelated_source_before_gate(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    base = git(tree, "rev-parse", "HEAD")
    findings = [{"severity": "P1", "location": p} for p in ("service/price.py:1", "client/start.py:3")]
    oneshot_spec.saved("budget", oneshot={"fix": "review", "built_head": base,
        "reviews": [{"head": base, "verdict": "refuse", "findings": findings}]})
    for p in ("service/price.py", "client/start.py", "tests/test_price.py", "unrelated/store.py"):
        write(tree, p, "value = 1")
    write(tree, "views/ui.py", "from service.price import value")
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "wide edit")
    with patch.object(oneshot_build, "_run_build_gate") as gate:
        check(tree, report())()
        gate.assert_not_called()
    assert "리뷰 지적" in sent[-1][2] and "store.py" in sent[-1][2] and "views/ui.py" not in sent[-1][2]


@pytest.mark.parametrize("revision", [False, True])
def test_review_fast_path_reuses_ancestor_only_for_covered_automated_repairs(built_world, revision):
    from main import oneshot_measure_scope as scope
    tree, _ = built_world
    base = git(tree, "rev-parse", "HEAD")
    write(tree, "core/api.py", "x = 2")
    git(tree, "add", "core/api.py")
    git(tree, "commit", "-m", "localized")
    head = git(tree, "rev-parse", "HEAD")
    ids = ["seed", "parse", "lookup", "shared"]
    plan = {"episodes": [{"id": i, "metrics": [i]} for i in ids], "metrics": [{"id": i} for i in ids],
            "chapters": [{"id": "api", "owns": ["core/**"], "episode": "lookup", "depends_on": ["parse"]},
                         {"id": "parse", "episode": "parse"}]}
    plan["episodes"][1]["evaluation"] = {"retry": ["seed"]}
    def passed(names):
        return {"status": "passed", "head": head, "mode": "auto", "episodes": [{"id": i, "ok": True} for i in names],
                "metrics": [{"id": i, "ok": True} for i in names]}
    approval = {**passed(ids), "head": base, "n": 3, "owner": {"approve": True, "ts": 10}}
    state = {"fix": "review", "built_head": head, "active_slice": "S1", "measures": [approval],
             "slices": [{"id": "S1", "revision": revision, "verify": {}}]}
    spec = {"oneshot": state}
    repair = state["build_repair"] = oneshot_build._build_repair(tree, state, head)
    assert [e["id"] for e in scope.slice_episodes(spec, plan)] == ids[:3]
    assert scope.inherited_fix_approval(spec, plan, passed(ids[:3]))["reused_from"] == {
        "head": base, "n": 3, "reason": "review_fix_pass"}
    assert not scope.inherited_fix_approval(spec, plan, passed(["lookup"]))
    for shared in ("common.py", ".wiki/measure.json", "pic.png"):
        repair["files"] = [shared]
        assert scope.slice_episodes(spec, plan) == plan["episodes"]
    assert not scope.inherited_fix_approval(spec, plan, passed(ids))
    repair["files"] = ["common.py"]
    plan["metrics"][0]["person"] = True
    assert not scope.inherited_fix_approval(spec, plan, passed(ids))
    plan["metrics"][0]["person"] = False
    state["told"] = [{"defect": True, "ts": 11}]
    assert not scope.inherited_fix_approval(spec, plan, passed(ids))
    state["told"] = []
    approval["owner"]["approve"] = False
    assert not scope.inherited_fix_approval(spec, plan, passed(ids))


@pytest.mark.parametrize("regression", ["lost", "improved", "faster", "dirty", "unobserved"])
def test_measurement_ratchet_restores_only_verified_regressions(built_world, regression):
    from main import oneshot_measure as measure
    tree, _ = built_world
    first = git(tree, "rev-parse", "HEAD")
    write(tree, "api.py", "price = 4")
    git(tree, "add", "api.py")
    git(tree, "commit", "-m", "repair")
    head = git(tree, "rev-parse", "HEAD")
    if regression == "dirty":
        write(tree, "api.py", "owner")
    def run(n, commit, ok, seconds):
        threshold = {"op": "==", "value": True}
        return {"n": n, "head": commit, "mode": "auto", "status": "failed", "timings": {"a": seconds},
                "metrics": [{"id": "a", "ok": ok, "value": ok, "pass": threshold},
                            {"id": "b", "ok": False, "value": False, "pass": threshold},
                            {"id": "c", "ok": False, "value": False, "pass": threshold}]}
    prior = run(1, first, True, 5)
    current = run(2, head, regression in ("improved", "faster"), 4)
    if regression == "improved":
        current["metrics"][1].update(ok=True, value=True)
    if regression == "unobserved":
        current["metrics"][0]["value"] = None
    oneshot_spec.saved("budget", oneshot={"stage": "measure", "built_head": head, "measures": [prior],
                                          "build_repair": {"kind": "measure", "head": head}})
    store = oneshot_spec.store("budget")
    with patch.object(measure, "repair", return_value="sent") as repair:
        then = measure.result("budget", store, current)
    state = store.get()
    assert state["best_measured"]["head"] == (head if regression == "improved" else first)
    if regression in ("improved", "faster"):
        assert state["stalled_cycles"] == (1 if regression == "faster" else 0)
    if regression == "dirty":
        assert then is None and state["stopped"] and (tree / "api.py").read_text(encoding="utf-8") == "owner"
        repair.assert_not_called()
        return
    assert then == "sent"
    assert git(tree, "rev-parse", "HEAD") == state["built_head"] == (first if regression == "lost" else head)
    if regression == "lost":
        assert git(tree, "rev-parse", f"refs/oneshot/rejected/{head}") == head
        assert state["rrsi"]["rollbacks"][-1]["files"] == ["api.py"]
        assert "MUST NOT regress a" in state["rrsi"]["forbidden_paths"][-1]["rule"]
        assert "MUST NOT regress a" in oneshot_build._repair_prompt({"oneshot": {**state, "fix": "measure"}})


def test_a_server_that_dies_before_pull_request_1_waits_at_the_measurement(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "build")
    check(tree, "만들었다.\n" + report())   # its push never started: the server went down
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart"
    oneshot_spec.resume("budget")   # the owner's start button pushes it again before measuring
    assert o()["stage"] == "measure" and not o()["stopped"] and not o()["working"]


def test_a_build_sent_back_by_the_review_commits_and_answers_with_a_test_it_committed(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "build")
    refused = git(tree, "rev-parse", "HEAD")
    finding = {"location": "app.py:2", "severity": "P1", "reason": "음수를 받는다", "evidence": "add(-1)",
               "area": "amount validation", "breaks": ["R1"]}
    oneshot_spec.saved("budget", oneshot={"stage": "build", "fix": "review", "attempts": 0, "built_head": refused,
                                          "reviews": [{"verdict": "refuse", "head": refused, "findings": [finding]}]})
    due = oneshot_review.replacing("budget", o(), o()["reviews"][-1])   # as the turn's text is composed
    oneshot_spec.saved("budget", oneshot={"sent_refusal": {**due, "turn": "turn"}})   # as `send` begins it
    answer ={"area": "Amount validation", "location": "app.py:2", "evidence": "음수는 환불이다", "breaks": ["R1"],
              "test": "test_refund.py::test_a_refund_is_negative"}
    said = "답했다.\n" + report() + fenced("oneshot-answers", [answer])
    for _ in range(2):   # no-commit turns do not spend attempts, but still count as stalled repairs
        check(tree, said)()
        assert "커밋이 하나도 늘지 않았다" in sent[-1][2] and "attempt" not in sent[-1][2]   # the refused HEAD itself
    assert not o().get("attempts") and o()["stage"] == "build" and not o().get("stopped")
    assert check(tree, said) is None
    assert not o().get("attempts") and o()["stopped"]["reason"] == "convergence"
    oneshot_spec.resume("budget")
    write(tree, "test_refund.py", "def test_a_refund_is_negative():\n    from app import add\n    assert add(-1) == -1\n")
    git(tree, "add", "test_refund.py")
    git(tree, "commit", "-m", "pin the refund")
    check(tree, said.replace("test_a_refund_is_negative", "test_missing"))()
    assert "test_missing(돌지 않음)" in sent[-1][2]   # its file was committed; the test run has no such case
    assert sent[-1][2].refusal["head"] == refused and "음수를 받는다" in sent[-1][2]   # the retry carries it, findings and all
    assert o()["attempts"] == 1   # HEAD moved, and the gate still refused it: counted
    # Turns that start on this HEAD (`send` records it), a resumed one included, and end on it without a commit.
    oneshot_spec.saved("budget", oneshot={"turn_head": git(tree, "rev-parse", "HEAD")})
    with patch.object(oneshot_build.oneshot_escalate, "stuck") as research:
        assert check(tree, said.replace("test_a_refund_is_negative", "test_missing")) is None
        assert research.call_args.args[3] == "build" and "test_missing" in research.call_args.args[4]
    assert o()["attempts"] == 1   # identical missing evidence is investigated without charging a commit
    oneshot_spec.saved("budget", oneshot={"attempts": 0, "stalled_cycles": 0})   # fresh budget for the evidence cases below
    write(tree, "ghost.py", "def test_ghost():\n    pass\n")   # a definition the test command never collects
    check(tree, said.replace("test_refund.py::test_a_refund_is_negative", "ghost.py::test_ghost"))()
    assert "새로 더한 테스트" in sent[-1][2]   # an uncommitted file never counts
    git(tree, "add", "ghost.py")
    git(tree, "commit", "-m", "ghost")
    check(tree, said.replace("test_refund.py::test_a_refund_is_negative", "ghost.py::test_ghost"))()
    assert "돌지 않음" in sent[-1][2]   # a name in the file that no test run reports passing
    check(tree, said)
    assert o()["stage"] == "measure" and o()["answers"][0]["round"] == 1 and o()["answers"][0]["head"] == refused


def test_queue_error_is_a_host_stop_without_a_product_retry(built_world):
    import gpu_queue
    from main import oneshot_measure

    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    before = len(sent)
    with patch.object(oneshot_measure, "serve_check", side_effect=gpu_queue.QueueError("queue storage denied")):
        assert check(tree, report()) is None
    assert len(sent) == before and o()["stage"] == "build" and not o()["attempts"]
    assert o()["stopped"]["reason"] == "block" and "queue storage denied" in o()["stopped"]["detail"]
    assert o()["stopped"]["source"] == "gpu_queue"
    with patch.object(gpu_queue, "check_storage", side_effect=PermissionError("denied")), \
            pytest.raises(HTTPException, match="GPU"):
        oneshot_spec.resume("budget")
    assert o()["stopped"]["source"] == "gpu_queue" and len(sent) == before


def test_a_build_without_a_measurement_plan_or_whose_backend_never_answers_is_refused(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    plan = json.loads((tree / ".wiki/measure.json").read_text(encoding="utf-8"))
    write(tree, ".wiki/measure.json", json.dumps({**plan, "serve": {**plan["serve"], "command": f'"{sys.executable}" -c "pass"'}}))
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    check(tree, "만들었다.\n" + report())()
    assert o()["stage"] == "build" and o()["attempts"] == 1
    assert sent[-1][2].startswith("The server refused") and "떠 있지 않고 끝났다" in sent[-1][2]
    (tree / ".wiki/measure.json").unlink()
    git(tree, "commit", "-am", "no plan")
    check(tree, "만들었다.\n" + report())()
    assert o()["attempts"] == 1 and "measure.json` 가 없다" in sent[-1][2]   # a new reason is progress: counted afresh


def test_built_reports_uncommitted_changes_before_validating_stale_head_measure_plan(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    # HEAD has an invalid/previous-slice measure.json, while working tree has uncommitted edits.
    write(tree, ".wiki/measure.json", '{"metrics": [{"id": "stale_prev_slice", "calls": ["X99"]}]}')
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "stale head plan")
    write(tree, ".wiki/measure.json", json.dumps({"updated": True}))
    check(tree, "만들었다.\n" + report())()
    assert o()["stage"] == "build"
    assert "커밋 안 된 변경" in sent[-1][2] and ".wiki/measure.json" in sent[-1][2]


@pytest.mark.parametrize("weaken, said", [
    (lambda tree: write(tree, "test_budget.py", TESTS.replace("== 3000", "== 0")), "바뀌었다"),
    (lambda tree: write(tree, "test_budget.py", TESTS + "\nimport pytest\npytest.skip('x', allow_module_level=True)\n"),
     "바뀌었다"),
    (lambda tree: (tree / "test_budget.py").unlink(), "없다"),
    # A configuration the tests turn never named is not pinned, but what it does to the pinned cases shows.
    (lambda tree: write(tree, "conftest.py", "import pytest\n\n\ndef pytest_collection_modifyitems(items):\n"
                                             "    for item in items:\n        item.add_marker(pytest.mark.skip)\n"),
     "(skipped)"),
    (lambda tree: (write(tree, "pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-k total"\n'),
                   write(tree, "test_extra.py", "def test_a_month_lists_its_spendings():\n    pass\n")),
     "test_budget::test_a_month_lists_its_spendings(돌지 않음)"),
    (lambda tree: write(tree, ".pytest.ini", "[pytest]\naddopts = -k total\n"), "(돌지 않음)"),
])
def test_a_weakened_contract_is_refused_even_when_the_gate_is_green(built_world, weaken, said):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP)
    weaken(tree)
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    then = check(tree, "만들었다.\n" + report())
    if said == "바뀌었다":
        assert then is None and o()["stage"] == "build" and o()["stopped"]["reason"] == "block"
        proposal = oneshot_spec.view(spec())["proposal"]
        assert proposal["pin_conflict"] and "test_budget.py" in proposal["pin_details"]
        assert o()["tests_head"] != git(tree, "rev-parse", "HEAD")
        return
    assert o()["stage"] == "build" and o()["attempts"] == 1
    then()
    assert sent[-1][:2] == ("budget", "build") and said in sent[-1][2]


def test_a_same_named_test_in_another_file_does_not_stand_in_for_the_contract(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    write(tree, "app.py", APP.replace("return amount", "return 0"))
    write(tree, "test_extra.py", "def test_spending_adds_to_the_total():\n    pass\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    green = {"ok": True, "head": git(tree, "rev-parse", "HEAD"), "reason": "", "tail": ""}
    with patch.object(specs, "judge", lambda *a, **k: green):   # a gate that runs only some of the tests
        check(tree, "만들었다.\n" + report())()
    assert "test_budget::test_spending_adds_to_the_total(failure)" in sent[-1][2]


def test_a_named_configuration_file_is_pinned_with_the_contract(built_world):
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS)
    write(tree, "pytest.ini", "[pytest]\n")
    check(tree, told(config=["pytest.ini"]))()
    assert o()["contract"] == ["test_budget.py", "pytest.ini"]
    write(tree, "app.py", APP)
    write(tree, "pytest.ini", "[pytest]\naddopts = -q\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "build")
    assert check(tree, "만들었다.\n" + report()) is None
    assert "pytest.ini" in oneshot_spec.view(spec())["proposal"]["pin_details"]


ANYIO = '''import pytest


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_spending_adds_to_the_total(anyio_backend):
    from app import add
    assert add(3000) == 3000
'''
UNITTEST = '''import unittest


class TestBudget(unittest.TestCase):
    def test_spending_adds_to_the_total(self):
        from app import add
        self.assertEqual(add(3000), 3000)
'''
READS = '''import json
from pathlib import Path


def test_spending_adds_to_the_total():
    from app import add
    amount = json.loads((Path(__file__).parent / "data" / "payload.json").read_text())["amount"]
    assert add(amount) == amount
'''


@pytest.mark.parametrize("files", [
    {"tests/test_add.py": ANYIO, "pytest.ini": "[pytest]\naddopts = -p anyio\n"},   # loaded with autoload off and on
    {"tests/test_add.py": UNITTEST},
    {"tests/test_add.py": READS, "tests/data/payload.json": '{"amount": 3000}\n'},
], ids=["anyio", "unittest", "data-file"])
def test_async_unittest_and_data_reading_contracts_go_from_red_to_green(built_world, files):
    tree, sent = built_world
    write(tree, "tests/test_month.py", TESTS.split("\n\n\n")[1])
    for name, text in files.items():
        write(tree, name, text)
    contract, config = ["tests/test_add.py", "tests/test_month.py"], [n for n in files if not n.startswith("tests/")]
    check(tree, told(contract, config))()
    assert o()["stage"] == "build", sent[-1][2]
    assert o()["contract"] == contract + config
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "build")
    assert check(tree, "만들었다.\n" + report()) is not None and o()["stage"] == "measure"


CLEANUP = '''import pytest


@pytest.fixture
def lifecycle():
    yield
    {cleanup}


def test_spending_adds_to_the_total(lifecycle):
    from app import add
    assert add(3000) == 3000
'''


def test_a_skipped_teardown_is_no_red_test_and_no_green_one(built_world):
    tree, sent = built_world
    write(tree, "test_month.py", TESTS.split("\n\n\n")[1])
    write(tree, "test_budget.py", CLEANUP.format(cleanup='pytest.skip("cleanup unavailable")'))
    both = told(contract=["test_budget.py", "test_month.py"])
    check(tree, both)()
    assert o()["stage"] == "tests" and "건너뛴" in sent[-1][2]
    write(tree, "test_budget.py", CLEANUP.format(cleanup='import importlib.util\n'
                                                 '    if importlib.util.find_spec("app"):\n'
                                                 '        pytest.skip("cleanup unavailable")'))
    check(tree, both)()
    assert o()["stage"] == "build"
    write(tree, "app.py", APP)
    git(tree, "add", "app.py")
    git(tree, "commit", "-m", "build")
    check(tree, "만들었다.\n" + report())()
    assert o()["stage"] == "build" and "test_budget::test_spending_adds_to_the_total(skipped)" in sent[-1][2]


def test_a_planned_test_in_a_file_the_runner_block_left_out_is_refused(built_world):
    tree, sent = built_world
    write(tree, "test_budget.py", TESTS.split("\n\n\n")[0])
    write(tree, "test_month.py", TESTS.split("\n\n\n")[1])
    check(tree)()
    assert o()["stage"] == "tests" and "`contract` 에 적는다 — test_month.py" in sent[-1][2]


def test_a_build_without_its_report_or_with_a_red_gate_is_refused(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    assert check(tree, "다 했다.")() is None and "완료 보고" in sent[-1][2]
    check(tree, "만들었다.\n" + report())()
    assert "게이트 실패" in sent[-1][2] and o()["attempts"] == 1   # a new reason is progress: counted afresh
    # A resend can open a new conversation, so it carries the machine's section and its short-launch rule again.
    assert "## This machine is shared" in sent[-1][2] and "fetched once in the turn" in sent[-1][2]


# -- Turns, the hand-over and resuming -----------------------------------------------

@pytest.mark.parametrize("kind, said, reason", [
    ("error", "사람이 멈춤", {"reason": "block"}),
    # Each CLI's words to a turn with no login (plan 21c): the provider is lost, not the turn. Codex 0.172 ends on an
    # `error`; Claude Code 2.1.334 on a failed result, `done` with `error`.
    ("error", "unexpected status 401 Unauthorized: Missing bearer or basic authentication in header",
     {"reason": "provider", "provider": "codex"}),
    ("done", "Not logged in · Please run /login", {"reason": "provider", "provider": "claude"})])
def test_a_turn_that_ends_without_its_check_stops_the_stage_and_is_charged(built_world, kind, said, reason):
    tree, _ = built_world
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree))
    with patch.object(work, "notice", lambda *a: None):
        turn = oneshot_build.Turn(chat, "budget", "tests", False)
        oneshot_spec.saved("budget", oneshot={"inflight": {"role": "tests", "turn": turn.token}})   # as `send` writes it
        turn.put({"kind": kind, "text": said, "meta": {"error": True} if kind == "done" else
                  {"tokens": {"in": 20, "out": 4, "cache_read": 12}}})
        real, saves = oneshot_spec.saved, []
        with patch.object(oneshot_spec, "saved", lambda repo, **f: saves.append(f) or real(repo, **f)):
            elsewhere(turn.finish)
    assert o()["stopped"] == {**o()["stopped"], **reason} and said in o()["stopped"]["detail"]
    if kind == "error":
        row = o()["spend"]["usage"]["tests"]
        assert (row["input"], row["output"], row["cached"], row["partial"]) == (20, 4, 12, 1)
    assert o()["spend"]["calls"] == 1 and o()["spend"]["unknown"] == 1
    # its charge, its cleared mark and its stop in one save: a failure leaves all three or none
    assert [set(s["oneshot"]) >= {"spend", "inflight", "stopped", "working"} for s in saves if "spend" in s.get("oneshot", {})] == [True]


@pytest.mark.parametrize("reason", ["provider", "disk", "restart", "block"])
def test_rescue_pause_preserves_unchecked_failure(built_world, reason):
    tree, sent = built_world
    turn = oneshot_build.Turn(SimpleNamespace(id="c", parent_id=None, repo=str(tree)), "budget", "tests", False)
    oneshot_spec.saved("budget", oneshot={"pause_for_rescue": True, "inflight": {"role": "tests", "turn": turn.token}})
    stopping = threading.Event()
    with patch.object(oneshot_build.runtime, "stopping", stopping), patch.object(work, "notice"):
        if reason == "provider":
            turn.put({"kind": "error", "text": "Not logged in · Please run /login", "meta": {}})
        elif reason == "disk":
            turn.disk_floor = "Disk limit"
        elif reason == "restart":
            stopping.set()
        else:
            turn.stop_detail = "Check unavailable"
        elsewhere(turn.finish)
    assert o()["stopped"]["reason"] == reason and not o()["pause_for_rescue"]
    assert not sent and not o()["inflight"] and o()["spend"]["calls"] == 1


def test_the_log_copies_a_note_named_stay_until_a_build_turn_ends_checked(built_world, tmp_path, monkeypatch):
    tree, _ = built_world
    monkeypatch.setattr(oneshot_logs.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    copy = oneshot_logs.root("budget") / "trial-2" / "app.log"
    copy.parent.mkdir(parents=True)
    copy.write_text("this run\n", encoding="utf-8")
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree))
    with patch.object(work, "notice", lambda *a: None):
        for stage, checked in (("build", False), ("tests", True), ("build", True)):
            turn = oneshot_build.Turn(chat, "budget", stage, False)
            oneshot_spec.saved("budget", oneshot={"inflight": {"role": stage, "turn": turn.token}, "stopped": None})
            assert copy.is_file()   # readable while the build turn its note went to runs
            turn.checked = checked
            turn.put({"kind": "done", "text": "done", "meta": {}})
            elsewhere(turn.finish)
    assert not oneshot_logs.root("budget").exists()   # only a build turn that ended checked read its note


def test_a_late_end_of_an_earlier_turn_leaves_the_resumed_turn_alone(built_world):
    tree, _ = built_world
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree))
    with patch.object(work, "notice", lambda *a: None):
        old, new = (oneshot_build.Turn(chat, "budget", "tests", False) for _ in range(2))
        oneshot_spec.saved("budget", oneshot={"inflight": {"role": "tests", "turn": new.token}})
        elsewhere(old.finish)
        assert o()["inflight"]["turn"] == new.token and not o().get("stopped") and o()["spend"]["calls"] == 1
        new.ended.set()


@pytest.mark.parametrize("stage, failure", [("build", ""), ("tests", "launch"), ("tests", "policy")])
def test_guard_is_present_only_while_the_tree_is_held(built_world, monkeypatch, stage, failure):
    tree, _ = built_world
    store = oneshot_spec.store("budget")
    store.put(stage=stage, contract=["test_budget.py", "unit_test.py"], tests_head=git(tree, "rev-parse", "HEAD"))
    monkeypatch.setattr(guard, "INDEX", tree.parent / "index")
    if failure == "policy":
        monkeypatch.setattr(guard, "write_record", lambda *a: (_ for _ in ()).throw(OSError()))
    observed = []

    def begin(path, chat, text, release, turn):
        observed.append(guard._active({"cwd": str(path)}))
        if failure == "launch":
            raise RuntimeError("launch")
        release()
        turn.ended.set()

    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree), is_codex=False)
    with patch.object(work, "begin", begin), patch.object(work, "session", return_value=chat), \
         patch.object(oneshot, "role_config", return_value={"model": "m", "effort": "e"}), \
         patch.object(oneshot_build.oneshot_pins, "review_cited_unit_tests", return_value={"unit_test.py"}):
        SEND("budget", stage, "x")
    if failure == "policy":
        assert observed == [None]
    else:
        (file, policy), = observed
        assert file == store.folder / "guard-policy.json" and not file.is_relative_to(tree)
        assert policy["worktree"] == str(tree.resolve()) and policy["turn_head"] == o()["turn_head"]
        assert policy["stage"] == stage and policy["stop_block_count"] == 0 and policy["max_stop_blocks"] == 2
        assert policy["pinned_contracts"] == (["test_budget.py"] if stage == "build" else [])
    assert not (store.folder / "guard-policy.json").exists() and not list(guard.INDEX.glob("*.json"))
    assert str(tree) not in work._busy


@pytest.mark.parametrize("where", ["before", "inside"])
def test_a_turn_that_cannot_be_begun_leaves_nothing_in_flight_and_charges_nothing(built_world, where):
    tree, _ = built_world
    real = work.begin

    def refuse(*a):
        if where == "before":
            raise RuntimeError("세션이 없다")
        # The real `work.begin` refuses a thread while the server stops, ending the turn itself first.
        with patch.object(runtime_mod.stopping, "is_set", lambda: True):
            return real(*a)

    with patch.object(work, "notice", lambda *a: None), patch.object(work, "begin", refuse), \
         patch.object(work, "remember", lambda *a, **k: None), \
         patch.object(work, "session", lambda *a: SimpleNamespace(id="c", parent_id=None, repo=str(tree), is_codex=False)), \
         patch.object(oneshot, "role_config", lambda *a: {"model": "m", "effort": "e"}), \
         patch.object(oneshot, "codex_role", lambda *a: False):
        SEND("budget", "tests", "x")
    assert o()["inflight"] is None and "보내지 못했다" in o()["stopped"]["detail"]
    assert bool(o()["stopped"].get("continue_stamp")) == (where == "inside")
    assert not (o().get("spend") or {}).get("calls")   # no model ran
    assert str(tree) not in work._busy   # the worktree is free for the resumed turn


def test_a_work_turn_runs_on_the_build_model_the_run_fixed(built_world):
    tree, _ = built_world
    fixed = {"spec": {"model": "opus", "effort": "high"}, "build": {"model": "sonnet", "effort": "medium"},
             "review": {"model": "", "effort": ""}}
    oneshot_spec.saved("budget", oneshot={"models": fixed})
    opened = []

    def session(path, model, effort, *a):
        opened.append((model, effort))
        return SimpleNamespace(id="c", parent_id=None, repo=str(tree))

    with patch.object(work, "notice", lambda *a: None), patch.object(work, "remember", lambda *a, **k: None), \
         patch.object(work, "begin", lambda *a: (_ for _ in ()).throw(RuntimeError("멈춤"))), \
         patch.object(work, "session", session), \
         patch("main.query.config", lambda *a: {"model": "window", "effort": "e"}):
        SEND("budget", "tests", "x")
    assert opened == [("sonnet", "medium")]
    assert o()["turn_head"] == git(tree, "rev-parse", "HEAD")   # the HEAD the turn started on, which `checked` reads
    from main import oneshot_answers
    due = {"head": "a", "areas": ["b"]}
    oneshot_spec.saved("budget", oneshot={"stopped": None})
    with patch.object(work, "notice", lambda *a: None), patch.object(work, "remember", lambda *a, **k: None), \
         patch.object(work, "begin", lambda path, chat, text, release, turn: (release(), turn.unsent())), \
         patch.object(work, "session", session), \
         patch("main.query.config", lambda *a: {"model": "window", "effort": "e"}):
        SEND("budget", "tests", oneshot_answers.composed("x", due))   # the turn its text carried may answer it
        first = o()["sent_refusal"]
        assert {**first, "turn": None} == {**due, "turn": None} and first["turn"]
        SEND("budget", "tests", "x")   # a text composed from no refusal answers none
        assert o()["sent_refusal"] is None


def test_a_resume_waits_while_a_stopped_turn_is_still_being_charged(built_world):
    oneshot_spec.store("budget").stop("block", "멈춤")
    oneshot_spec.saved("budget", oneshot={"inflight": {"role": "tests", "turn": "t"}})
    with pytest.raises(HTTPException, match="비용을 아직 매기는 중"):
        oneshot_spec.resume("budget")


def test_every_oneshot_turn_is_handed_over_and_a_persons_changes_nothing(built_world):
    tree, sent = built_world
    seen = []
    with patch.object(specs, "owner", lambda path: spec()), patch.object(specs.channels, "repo_for", lambda r: tree):
        with patch.object(oneshot_build, "checked", lambda *a: seen.append(a[3]) or "next"):
            assert specs._check(tree, Turn(), "답") == "next" and seen == ["답"]
        write(tree, "test_budget.py", TESTS)
        report_and_update = report() + fenced("spec-update", {"rev": 1, "reason": "x", "goal": "y", "out": [], "done": []})
        assert specs._check(tree, Turn(person=True), report_and_update) is None
    assert o()["stage"] == "tests" and not o().get("attempts") and not sent and spec()["rev"] == 1


def test_after_the_oneshot_publishes_a_repair_turns_spec_update_revises_the_spec_and_keeps_its_screens(built_world):
    """realtime-screen-translator PR #1: the person moved browser capture to `out` three times, and each
    repair turn's `spec-update` was dropped, so the reviewer refused the same finding against revision 1. The
    screens replace `done` outside a revision, so an edit before R2 must not make the first screen read as a gate
    (#378 round 1); the gate that edit put in still retires."""

    tree, sent = built_world
    screens = ["S1 `/`: first screen", "S2 `/library`: library"]
    with patch.object(specs, "gate_of", lambda *_: "old gate"):   # an edit while the run waits at R2
        specs.revise(tree, spec(), {"rev": 1, "reason": "edit", "goal": "y", "out": [], "done": ["backend"]})
    oneshot_spec.saved("budget", done=screens, state="고치는 중 R1", worktree=str(tree), oneshot={"stage": "done"},
                       rounds=[{"n": 1, "verdict": "deny"}])
    update = fenced("spec-update", {"rev": 2, "reason": "the person chose app-only", "goal": "y",
                                    "out": ["browser capture"], "done": ["old gate", *screens]})
    with patch.object(specs, "owner", lambda path: spec()), patch.object(specs.channels, "repo_for", lambda r: tree), \
         patch.object(specs, "gate_of", lambda *_: "pytest"):
        specs._check(tree, Turn(), update)
    after = spec()
    assert after["rev"] == 3 and after["out"] == ["browser capture"] and after["done"] == ["pytest", *screens]
    assert after["rounds"][0]["stale"] and not sent


def test_resuming_a_stopped_build_sends_its_turn_again_with_fresh_attempts(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    oneshot_spec.store("budget").stop("gate", "세 번 거부")
    oneshot_spec.saved("budget", oneshot={"attempts": 3})
    oneshot_spec.resume("budget")
    assert sent[-1][:2] == ("budget", "build") and o()["attempts"] == 0 and o()["working"] == "build"


def test_owner_resume_of_convergence_stop_opens_a_fresh_active_budget(built_world):
    tree, sent = built_world
    to_build(tree, sent)
    store = oneshot_spec.store("budget")
    store.put(slice_started_at=1, stalled_cycles=3)
    store.stop("convergence", "한도 도달")
    oneshot_spec.resume("budget")
    assert o()["working"] == "build" and o()["slice_started_at"] > 1
    assert o()["stalled_cycles"] == 0 and not o().get("slice_paused_at")


def test_the_prompts_name_the_planned_tests_and_the_pins():
    s = {"oneshot": {"design": sheet.parsed(DESIGN), "profile": {"auth": "none"}, "tests_head": "abc",
                     "stack": [{"part": "tests", "choice": "pytest", "why": "-", "status": "confirmed"}],
                     "contract": ["tests/test_a.py"], "gate": "uv run pytest"}}
    tests = oneshot_build.tests_text(s)
    assert "test_spending_adds_to_the_total" in tests and '"tests": "pytest"' in tests and "oneshot-runner" in tests
    assert "{tests}" not in tests and "{profile}" not in tests and "uv run pytest" in oneshot_build.build_text(s)
    assert json.loads(tests.split("```json\n")[1].split("```")[0])[0]["id"] == "T1"
    assert "`tests/test_a.py`" in oneshot_build.build_text(s) and "abc" in oneshot_build.build_text(s)


def test_the_build_is_told_its_own_launches_run_a_short_piece_of_the_input(built_world):
    """vtuber-ko-dub, 2026-11-30: a repair turn spent about 60 of its 106 minutes waiting on its own runs of the
    whole video, each fetching it again, while the server measured the same scenario after the turn. The piece
    keeps what makes the defect appear, a source that changes is asked again, and the script stays the server's."""
    tree, sent = built_world
    to_build(tree, sent)
    oneshot_spec.saved("budget", oneshot={"fix": "plan", "broken": "x"})
    from main import oneshot_measure
    text = oneshot_measure.fixing(oneshot_spec.spec_of("budget"))   # a repair turn, sent from the measurement
    agent = oneshot_spec.store("budget").folder / "measure-app" / "agent"
    assert f"`{agent}`" in text and "{agent}" not in text
    assert "never to the measuring script, which only the server runs" in text
    assert "still holds what makes the defect appear" in text and "the stretch around 18:00" in text
    assert "leave the full length to the server's measurement" in text
    assert "is asked again at the real address: a broadcast" in text
    assert f"is fetched once in the turn and kept under `{agent}`" in text


def test_a_oneshot_turn_reads_its_own_closing_block_as_closing_and_only_while_it_runs(built_world):
    """The tests turn closes with its runner block and the PR body turn with its summary, neither with a
    done-report. A wait loop such a turn left in the background (an install it watched) held the turn, the
    worktree and the stage for 77 minutes. The session is the worktree's: a person's turn after it, giving
    the same block as an example, still waits for its background work."""

    tree, _ = built_world
    runner, summary = f"Tests written.\n\n```{oneshot_build.RUNNER}\n{{}}\n```\n", "```pr-summary\n본문\n```"
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree), settled=work.SETTLING.search)
    with patch.object(work, "notice", lambda *a: None):
        tests = oneshot_build.Turn(chat, "budget", "tests", False)
        assert chat.settled(runner) and chat.settled("```done-report\n{}\n```") and not chat.settled(summary)
        assert not chat.settled(f"see `{oneshot_build.RUNNER}`") and not chat.settled("```json\n{}\n```")
        elsewhere(tests.finish)
        assert not chat.settled(runner) and chat.settled("```done-report\n{}\n```")

        old, pr = oneshot_build.Turn(chat, "budget", "tests", False), oneshot_build.Turn(chat, "budget", "pr", False)
        assert chat.settled(summary) and not chat.settled(runner)
        elsewhere(old.finish)   # an earlier turn's late end leaves the running turn's block alone
        assert chat.settled(summary)
        pr.unsent()
        assert not chat.settled(summary)
        build = oneshot_build.Turn(chat, "budget", "build", False)
        assert not chat.settled(runner) and chat.settled("```done-report\n{}\n```")
        for turn in (tests, old, pr, build):
            turn.ended.set()


def test_the_tree_goes_back_with_the_ordinary_closings_before_the_turn_ends(built_world):
    """`work.run_turn` lets the worktree go before it ends the turn: a person's turn taking the same session
    in between must not read the tests turn's runner block as closing its own work."""

    tree, _ = built_world
    runner = f"```{oneshot_build.RUNNER}\n{{}}\n```"
    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree), settled=work.SETTLING.search)
    seen = []

    def begin(path, chat, text, release, turn):   # as `run_turn` ends: release, then (later) finish
        seen.append(chat.settled(runner) is not None)
        release()
        seen.append((str(tree) in work._busy, chat.settled(runner) is not None))
        turn.ended.set()

    with patch.object(work, "notice", lambda *a: None), patch.object(work, "begin", begin), \
         patch.object(work, "session", lambda *a: chat), \
         patch.object(oneshot, "role_config", lambda *a: {"model": "m", "effort": "e"}), \
         patch.object(oneshot, "codex_role", lambda *a: False):
        SEND("budget", "tests", "x")
    assert seen == [True, (False, False)]


def test_build_retry_keeps_required_defect_diagnosis_without_replaying_snapshot(built_world):
    from main import oneshot_answers

    tree, sent = built_world
    current = oneshot_spec.saved("budget", oneshot={
        "stage": "build", "working": "build", "built_head": git(tree, "rev-parse", "HEAD"),
        "told": [{"defect": True, "text": "결과가 누락됨"}], "models": {},
    })
    follow = oneshot_build._refuse_and_retry("budget", Turn(), current, "build",
                                             oneshot_build.ProtocolWhy("missing report"), "gate", "", {}, oneshot_answers)
    follow()
    text = sent[-1][2]
    assert "missing report" in text and "oneshot-diagnosis" in text and "done-report" in text
    assert "relative path" in text and "two different causal nodes" in text and "within one node" in text
    assert "bindings.json" not in text and o()["attempts"] == 1


def test_protocol_refusals_count_cleanly_and_stop_without_deep_search(built_world):
    tree, sent = built_world
    oneshot_spec.saved("budget", oneshot={
        "stage": "build", "working": "build", "turn_head": git(tree, "rev-parse", "HEAD"),
        "attempts": 0, "attempts_seen": [], "last_build_retry": None,
    })
    with patch.object(oneshot_build.oneshot_escalate, "stuck") as escalate:
        for n in range(1, oneshot_build.MAX_ATTEMPTS):
            follow = oneshot_build.judged_turn(tree, Turn(), spec(), "no done-report", "build", {}, "")
            assert follow is not None
            follow()
            assert o()["attempts"] == n
            assert f"attempt {n + 1} of {oneshot_build.MAX_ATTEMPTS}" in sent[-1][2]
            assert o().get("last_build_retry") is None
            escalate.assert_not_called()
        final = oneshot_build.judged_turn(tree, Turn(), spec(), "no done-report", "build", {}, "")
        assert final is None
        escalate.assert_not_called()
    assert o()["attempts"] == oneshot_build.MAX_ATTEMPTS
    assert o()["stopped"]["reason"] == "gate"
    assert "형식·절차 검사에서 반복 거절되어 멈췄다" in o()["stopped"]["detail"]


def test_real_changed_and_built_ignore_managed_settings_and_check_uncommitted_before_diagnosis(built_world):
    import apply
    from main import oneshot_omm_triage as triage

    tree, sent = built_world
    to_build(tree, sent)
    write(tree, ".wiki/.sync", "1700000001")
    git(tree, "add", "-f", ".wiki/.sync")
    git(tree, "commit", "-qm", "seed sync")
    base_head = git(tree, "rev-parse", "HEAD")

    # Managed .claude/settings.json and unstaged .wiki/.sync are excluded from _real_changed.
    write(tree, ".wiki/.sync", "1799999999")
    rules = sorted(apply.declared()[0])
    write(tree, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")
    assert oneshot_build._real_changed(tree, base_head) == []
    assert oneshot_build.uncommitted(tree) == ""

    # User-edited .claude/settings.json and staged .wiki/.sync remain visible.
    write(tree, ".claude/settings.json", json.dumps({"permissions": {"deny": [*rules, "Bash(rm*)"]}}) + "\n")
    assert ".claude/settings.json" in oneshot_build._real_changed(tree, base_head)
    write(tree, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")
    git(tree, "add", "-f", ".wiki/.sync")
    assert ".wiki/.sync" in oneshot_build._real_changed(tree, base_head)
    git(tree, "reset", "-q", "--", ".wiki/.sync")

    # In built(), real uncommitted changes are reported BEFORE diagnosis_fields().
    write(tree, "app.py", "dirty = True\n")
    with patch.object(triage, "pending", return_value=True), \
         patch.object(triage, "check", side_effect=AssertionError("must check uncommitted before diagnosis")):
        why = oneshot_build.built(tree, Turn(), spec(), report())
    assert "커밋 안 된 변경" in why and "app.py" in why
