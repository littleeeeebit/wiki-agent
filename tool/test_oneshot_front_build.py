"""oneshot step 4b: the frontend build turn, its adapter grant and the server's check.

See `docs/plans/oneshot/4-frontend.md` ("S7 — Build"). The work turns are stand-ins:
each test writes what a session would have committed, then hands the turn to the
check. Git, the gate, the guard, the app and Playwright run for real.
"""

import json
import os
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import guard_grant
from guard import verdict
from main import (oneshot, oneshot_build, oneshot_front_build as front_build, oneshot_repair_diagnostic as diagnostic,
                   oneshot_sheet as sheet, oneshot_slice, oneshot_spec, specs, work)
from oneshot_fixtures import git, o, playwright_or_skip, spec, write
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_look import FIRST, INDEX, MAIN, OPS, SERVE
from test_oneshot_spec import DESIGN, PROFILE, fenced, owner_profile, world  # noqa: F401 — `world` is a fixture

RUNNER = f'"{sys.executable}" -m pytest -p no:cacheprovider -q --junitxml={{report}}'
GATE = RUNNER.replace("{report}", oneshot_build.REPORT)
LIVE = f'"{sys.executable}" -m app'
CONTRACT = "def test_spending_adds_to_the_total():\n    pass\n\n\ndef test_a_month_lists_its_spendings():\n    pass\n"
CASES = [["test_budget", n, ""] for n in ("test_a_month_lists_its_spendings", "test_spending_adds_to_the_total")]
SCREENS =[{"id": "S1", "route": "/", "purpose": "오늘 쓴 돈을 적는다", "features": ["add"], "primary": True, "reached": "start"},
           {"id": "S2", "route": "/months", "purpose": "달별로 본다", "features": ["months"], "primary": False,
            "reached": "one-click"},
           {"id": "S3", "route": "/settings", "purpose": "자료를 받는다", "features": ["export"], "primary": False,
            "reached": "deeper"}]
FRONT = {"screens": SCREENS, "states": {s["id"]: {"empty": "빈", "loading": "로딩", "error": "오류", "full": "찬"} for s in SCREENS},
         "tokens": {"palettes": [{"id": "C1", "name": "초록", "colors": {"primary": "#2f6f4e", "surface": "#ffffff",
                                                                        "text": "#111111", "accent": "#e0a000"}}],
                    "type": ["16px"], "spacing": [8]}, "mocks": {}, "shots": 1}
FEATURES = [{"id": "add", "name": "적기", "endpoints": ["POST /items"], "class": "every", "why": "늘"},
            {"id": "months", "name": "달별", "endpoints": ["GET /items"], "class": "sometimes", "why": "가끔"},
            {"id": "export", "name": "내보내기", "endpoints": [], "class": "rarely", "why": "드물게"}]
FREQUENCY = {"add": "every", "months": "sometimes", "export": "rarely"}


class Run:
    def __init__(self):
        self.events, self.halt, self.person, self.saving = [], threading.Event(), False, threading.Lock()
        self.chat = SimpleNamespace(id="c", parent_id=None)

    def put(self, payload):
        self.events.append(payload)


def adapter(gate=GATE, live=LIVE) -> str:
    return f"[slots]\ngate_cmd = {json.dumps(gate)}\nlive_cmd = {json.dumps(live)}\n"


@pytest.fixture
def staged(world):  # noqa: F811 — the imported fixture, requested by name
    write(world, "test_budget.py", CONTRACT)
    write(world, ".gitignore", "__pycache__/\nartifacts/\n")
    git(world, "add", "-A")
    git(world, "commit", "-m", "contract")
    tests_head = git(world, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", done=[f"{s['id']} `{s['route']}`: {s['purpose']}" for s in SCREENS], oneshot={
        "stage": "build-front", "design": sheet.parsed(DESIGN), "tests_head": tests_head, "contract": ["test_budget.py"],
        "runner": RUNNER, "gate": GATE, "cases": CASES, "front": FRONT, "features": FEATURES, "frequency": FREQUENCY, "inventory": OPS, "r2": {"palette": "C1"}, "first_screen": "오늘 쓴 돈을 적는다",
        "profile": {**PROFILE, "responsive": "desktop"}, "working": "build-front"})
    yield world


def built(tree, first=FIRST, slots=None):
    write(tree, "app/main.py", MAIN)
    write(tree, "app/__main__.py", SERVE)
    write(tree, "app/index.html", INDEX.replace("FIRST", first))
    write(tree, "e2e/seed.json", json.dumps([{"method": "POST", "path": "/items", "body": {"name": "커피"}}]))
    write(tree, ".wiki/adapter.toml", slots or adapter())
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "frontend")


def report() -> str:
    return "만들었다.\n" + fenced("done-report", [{"item": item, "pass": True, "evidence": "화면"} for item in spec()["done"]])


def check(tree):
    return oneshot_build.checked(tree, Run(), spec(), report())


# -- The check -------------------------------------------------------------------------

HIGH = {"severity": "high", "screen": "S1", "viewport": "desktop", "state": "full", "what": "단추가 작다"}
TAIL = f'"{sys.executable}" -c "pass" "a && b" && "{sys.executable}" --version'


def edit(tree, name, value):
    write(tree, name, value)
    git(tree, "add", "--", name)
    git(tree, "commit", "-qm", "edit screen")
    return git(tree, "rev-parse", "HEAD")


def test_front_gate_runs_the_contract_once_and_reuses_it_on_ui_retries(staged):
    backend = f'{GATE} && "{sys.executable}" --version'
    state = o()
    screen = {k: state[k] for k in ("tests_head", "contract", "runner", "cases")}
    screen.update(base=state["tests_head"], gate=backend,
                  pins=[{"commit": state["tests_head"], "contract": state["contract"]}])
    oneshot_spec.saved("budget", oneshot={"screen": screen})
    built(staged, slots=adapter(gate=f"{backend} &&  {TAIL}"))
    first = git(staged, "rev-parse", "HEAD")
    events = []
    judge, held = oneshot_build.judged, oneshot_build.held

    def judged(path, run, record, commands, env, **options):
        events.append(commands)
        return judge(path, run, record, commands, env, **options)

    def checked(tree, run, record, result):
        events.append(("held", result["head"]))
        assert result["gate_cases"]
        return held(tree, run, record, result)

    def look(*args, **kwargs):
        events.append("look")
        return [HIGH] if events.count("look") < 3 else []

    def verify():
        return front_build.built_front(staged, Run(), oneshot_spec.spec_of("budget"), report())

    with patch.object(oneshot_build, "judged", judged), patch.object(oneshot_build, "held", checked), \
            patch.object(front_build, "looked", look):
        assert "단추가 작다" in verify()
        assert o()["front_backend_gate_head"] == first
        edit(staged, "app/index.html", "larger")
        assert "단추가 작다" in verify()
        assert o()["front_backend_gate_head"] == first and len(o()["looks"]) == 2
        last = edit(staged, "app/index.html", "large enough")
        assert not verify()
    assert events == [[backend, TAIL], ("held", first), "look", [TAIL], "look", [TAIL], "look"]
    assert o()["stage"] == "critique" and o()["front_built_head"] == last
    assert o()["front_backend_gate_head"] == first


def test_existing_ui_retries_stay_anchored_until_a_backend_or_config_change(staged):
    phone, pc = "android/app/src/MainActivity.kt", "desktop/src/ReaderWindow.kt"
    edit(staged, phone, "first")
    base = edit(staged, pc, "first")
    built(staged, slots=adapter(gate=f"{GATE} && {TAIL}"))
    anchor = git(staged, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"front_head": base})
    with patch.object(oneshot_build, "judged") as judge, patch.object(oneshot_build, "held", return_value=""), \
            patch.object(front_build, "looked", return_value=[]):
        for name in ("", phone, pc, "core/shared.kt", "android/build.gradle.kts"):
            head = edit(staged, name, "changed") if name else anchor
            judge.return_value = {"ok": True, "head": head}
            assert not front_build.built_front(staged, Run(), spec(), report())
            retry = name in (phone, pc)
            assert judge.call_args.args[3] == ([TAIL] if retry else [GATE, TAIL])
            assert judge.call_args.kwargs["frontend_only"] == retry
            assert o()["front_backend_gate_head"] == (anchor if retry else head)
            assert o()["front_built_head"] == head
            if name == phone:
                state = dict(o(), screen={"base": base}, slices=[{"files": [phone]}])
                assert front_build._ui_only_changes(staged, state, anchor, head) == (False, False)
                assert front_build._ui_only_changes(staged, dict(o(), contract=[phone]), anchor, head) == (False, False)
    assert judge.call_count == 5


@pytest.fixture
def retry(staged):
    base = o()["tests_head"]
    built(staged, slots=adapter(gate=f"{GATE} && {TAIL}"))
    prev = git(staged, "rev-parse", "HEAD")
    oneshot_spec.saved("budget", oneshot={"front_head": base, "front_backend_gate_head": prev,
                                         "looks": [{"round": 1, "head": prev, "findings": [HIGH]}]})
    return staged


@pytest.mark.parametrize("name", [".gitignore", "app/build.gradle.kts", "web/package.json", "backend/new.py",
                                  "server/new.py", "api/new.py"])
def test_ui_retry_with_a_base_file_or_build_config_runs_the_full_gate_before_looks(retry, name):
    head = edit(retry, name, "changed")
    with patch.object(oneshot_build, "judged", return_value={"ok": True, "head": head}) as judge, \
            patch.object(oneshot_build, "held", return_value="") as held, \
            patch.object(front_build, "looked", return_value=[HIGH]):
        assert "단추가 작다" in front_build.built_front(retry, Run(), spec(), report())
    assert [call.args[3] for call in judge.call_args_list] == [[GATE, TAIL]]
    held.assert_called_once()
    assert o()["front_backend_gate_head"] == head


def test_ui_retry_requires_a_nonempty_verified_diff_outside_the_base_and_contract(retry):
    state = o()
    assert not front_build._ui_retry_head(retry, state)
    name = "app/index.html"
    head = edit(retry, name, "changed")
    assert front_build._ui_retry_head(retry, state) == head
    for change in ({"looks": []}, {"front_head": ""}, {"front_backend_gate_head": "missing"},
                   {"contract": [name]}, {"screen": {"base": "missing"}}):
        assert not front_build._ui_retry_head(retry, {**state, **change})
    with patch.object(oneshot_build, "committed_changed", side_effect=OSError):
        assert not front_build._ui_retry_head(retry, state)
    git(retry, "mv", ".gitignore", "moved")
    git(retry, "commit", "-qm", "rename a shared file")
    assert not front_build._ui_retry_head(retry, state)


def test_front_backend_gate_does_not_survive_a_new_screen_or_reopened_design(staged):
    for stage in ("split", "r2", "board"):
        oneshot_spec.saved("budget", oneshot={"stage": "build-front", "front_backend_gate_head": o()["tests_head"]})
        oneshot_spec.saved("budget", oneshot={"stage": stage})
        assert not o().get("front_backend_gate_head")


@pytest.fixture
def redesigned(retry):
    state = o()
    saved = {"head": state["front_backend_gate_head"], "gate": GATE, "tests_head": state["tests_head"]}
    screen = {k: state[k] for k in ("tests_head", "gate", "contract", "runner", "cases")}
    screen.update(base=state["tests_head"], pins=[{"commit": state["tests_head"], "contract": state["contract"]}])
    oneshot_spec.saved("budget", oneshot={"screen": screen, "slices": [{"id": "S1", "files": ["ui/slice.py"]}],
                                         "front_backend_gate_head": None, "looks": [], "redesign_backend_gate": saved})
    return retry


def test_redesign_backend_gate_survives_board_and_r2_until_a_new_split(redesigned):
    saved = o()["redesign_backend_gate"]
    for stage in ("board", "r2"):
        oneshot_spec.saved("budget", oneshot={"stage": stage})
        assert o()["redesign_backend_gate"] == saved
    oneshot_spec.saved("budget", oneshot={"stage": "split"})
    assert "redesign_backend_gate" not in o()


def test_ui_only_redesign_reuses_the_verified_backend_without_a_previous_look(redesigned):
    anchor = o()["redesign_backend_gate"]["head"]
    design = edit(redesigned, "docs/design/front.md", "new design")
    oneshot_spec.saved("budget", oneshot={"front_head": design})
    head = edit(redesigned, "android/app/Screen.kt", "new screen")
    record = oneshot_spec.spec_of("budget")
    assert not record["oneshot"]["looks"] and not record["oneshot"].get("front_backend_gate_head")
    with patch.object(front_build, "_pinned", wraps=front_build._pinned) as pinned, \
            patch.object(oneshot_build, "published", wraps=oneshot_build.published) as published, \
            patch.object(oneshot_build, "judged", return_value={"ok": True, "head": head}) as judge, \
            patch.object(oneshot_build, "held", return_value="") as held, patch.object(front_build, "looked", return_value=[HIGH]):
        assert "단추가 작다" in front_build.built_front(redesigned, Run(), record, report())
    pinned.assert_called_once()
    published.assert_called_once_with(f"{GATE} && {TAIL}", GATE)
    held.assert_not_called()
    assert judge.call_args.args[3] == [TAIL] and judge.call_args.kwargs == {"frontend_only": True, "expect": head}
    assert o()["front_backend_gate_head"] == anchor and o()["redesign_backend_gate"] is None
    next_head = edit(redesigned, "desktop/Reader.kt", "larger button")
    assert front_build._ui_retry_head(redesigned, oneshot_spec.spec_of("budget")["oneshot"]) == next_head


@pytest.mark.parametrize("change", [".wiki/adapter.toml", "new.py", "core/new.kt", "android/build.gradle.kts",
                                    "ui/package.json", "ui/contract.py", "ui/slice.py", "gate", "tests_head",
                                    "new-base", "off-lineage", "empty"])
def test_redesign_runs_the_full_gate_without_a_verified_ui_only_diff(redesigned, change):
    saved = o()["redesign_backend_gate"]
    head = saved["head"]
    if change != "empty":
        head = edit(redesigned, "web/src/page.ts", "new screen")
    screen = o()["screen"]
    if change in ("gate", "tests_head"):
        saved[change] = "different"
    elif change == "new-base":
        screen["base"] = head
    elif change == "off-lineage":
        saved["head"] = git(redesigned, "commit-tree", f"{saved['head']}^{{tree}}", "-p", screen["base"], "-m", "other")
    elif change != "empty":
        if change == "ui/contract.py":
            screen["contract"].append(change)
        value = adapter(gate=f"{GATE} && {TAIL}") + "# changed\n" if change == ".wiki/adapter.toml" else "changed"
        head = edit(redesigned, change, value)
    oneshot_spec.saved("budget", oneshot={"redesign_backend_gate": saved, "screen": screen})
    record = oneshot_spec.spec_of("budget")
    with patch.object(oneshot_build, "judged", return_value={"ok": True, "head": head}) as judge, \
            patch.object(oneshot_build, "held", return_value="") as held, patch.object(front_build, "looked", return_value=[]):
        assert not front_build.built_front(redesigned, Run(), record, report())
    assert judge.call_args.args[3] == [GATE, TAIL] and not judge.call_args.kwargs["frontend_only"]
    held.assert_called_once()
    assert o()["front_backend_gate_head"] == head and o()["redesign_backend_gate"] is None


def test_front_gate_keeps_the_required_diagnostic_with_the_backend(staged, tmp_path):
    head = git(staged, "rev-parse", "HEAD")
    evidence = tmp_path / "diagnostic.json"
    evidence.write_bytes(b"{}")
    producer = {"ok": True, "head": head, "gate_cases": [(*case, "passed") for case in CASES],
                "diagnostic": str(evidence), "diagnostic_sha256": diagnostic.digest(evidence)}
    with patch.object(diagnostic, "required", return_value=True), \
            patch.object(diagnostic, "prepare", return_value=producer) as prepare, \
            patch.object(specs, "judge", return_value={"ok": True, "head": head}) as judge:
        assert not front_build._front_gate(staged, Run(), spec(), GATE, TAIL)[1]
        assert not front_build._front_gate(staged, Run(), spec(), "", TAIL, head)[1]
        assert prepare.call_count == 1
        assert not front_build._front_gate(staged, Run(), spec(), GATE, expect=head)[1]
    assert prepare.call_count == 2 and [call.args[1] for call in judge.call_args_list] == [[TAIL], [TAIL]]


@pytest.mark.parametrize("failure", ["backend", "contract", "moved"])
def test_a_failed_full_gate_or_moved_retry_cannot_advance(retry, failure):
    previous = o()["front_backend_gate_head"]
    moved = failure == "moved"
    head = edit(retry, "app/index.html" if moved else "core/shared.py", "changed")
    green = {"ok": True, "head": head}
    final = {"backend": {"ok": False, "reason": "backend", "tail": ""}, "contract": green,
             "moved": {"ok": True, "head": previous}}[failure]
    with patch.object(oneshot_build, "judged", return_value=final) as judge, \
            patch.object(oneshot_build, "held", return_value="contract") as held, \
            patch.object(front_build, "looked") as look:
        why = front_build.built_front(retry, Run(), spec(), report())
        assert ("커밋" if moved else failure) in why
    assert judge.call_count == 1 and judge.call_args.args[3] == ([TAIL] if moved else [GATE, TAIL])
    assert judge.call_args.kwargs["expect"] == (head if moved else None)
    look.assert_not_called()
    assert held.call_count == (failure == "contract")
    assert o()["stage"] == "build-front" and o()["front_backend_gate_head"] == previous


def test_a_build_with_its_adapter_filled_a_green_gate_and_clean_shots_moves_to_critique(staged):
    playwright_or_skip()
    built(staged)
    then = check(staged)
    assert then is not None and o()["stage"] == "critique", o().get("stopped")
    assert o()["working"] == "critique"   # named before the critic starts: a restart in between is resumable
    assert o()["front_built_head"] == git(staged, "rev-parse", "HEAD") and o()["looks"][0]["round"] == 1
    assert not [f for f in o()["looks"][0]["findings"] if f["severity"] == "high"]
    folder = oneshot_spec.store("budget").folder / "build" / "r1"
    assert (folder / "S1-desktop-full.png").is_file() and (folder / "S3-desktop-error.png").is_file()


@pytest.mark.parametrize("slots, said", [
    (adapter(gate=f'"{sys.executable}" -c "pass"'), "로 시작하고"),
    (adapter(gate=f"{GATE} --version"), "로 시작하고"),   # names the command, runs none of it
    (adapter(live=""), "`live_cmd` 가 비었다"),
])
def test_an_adapter_that_lost_the_backend_tests_or_left_live_empty_is_refused(staged, slots, said):
    built(staged, slots=slots)
    sent = []
    with patch.object(oneshot_build, "send", lambda *a: sent.append(a)):
        check(staged)()
    assert o()["stage"] == "build-front" and o()["attempts"] == 1 and said in sent[-1][2]


@pytest.mark.parametrize("gate, ok", [
    ("pytest -q", True), ("pytest -q && npm test", True), ("pytest -q && npm test && npm run lint", True),
    ("pytest -q --version", False), ("npm test # pytest -q", False), ("npm test && pytest -q", False),
    ("pytest -q || true", False), ("pytest -q && npm test || true", False), ("pytest -q; npm test", False),
    ("pytest -q && npm test # x", False), ("pytest -q\nnpm test", False),
    # a new line after the chain runs whatever the contract did; a lone `&` backgrounds the chain before it
    ("pytest -q && npm test\nexit 0", False), ("pytest -q &&\nnpm test", False), ("pytest -q && npm test\r\nexit 0", False),
    ("pytest -q && npm test & exit 0", False), ("pytest -q && npm test &", False), ("pytest -q &&& npm test", False),
    # a command that leaves or replaces the shell, or a substitution or block that can, ends the chain early
    ("pytest -q && exit 0", False), ("pytest -q && exec npm test", False), ("pytest -q && EXIT", False),
    ("pytest -q && npm test $(exit 0)", False), ("pytest -q && npm test (exit)", False),
    ("pytest -q && . {exit}", False), ("pytest -q && npm test `", False), ("pytest -q &&  && npm test", False),
    # the same words spelled the way the shell still finds them
    ("pytest -q && CI=1 exec npm test", False), ("pytest -q && command exec npm test", False),
    ("pytest -q && 'exec' npm test", False), ("pytest -q && \"exit\"", False),
    ("pytest -q && Microsoft.PowerShell.Utility\\Invoke-Expression 'exit 0'", False), ("pytest -q && /bin/kill.exe 1", False),
    ("pytest -q && npm --prefix web test -- --run && npm --prefix web run build", True),
    ('pytest -q && "C:\\Program Files\\nodejs\\npx.cmd" vitest run && uv run pytest && go test ./... && cargo nextest run', True),
])
def test_the_published_gate_runs_the_contracts_command_first_and_swallows_nothing(gate, ok):
    assert (oneshot_build.published(gate, "pytest -q") == "") is ok


def test_a_stop_during_the_look_passes_nothing_and_leaves_the_build_resumable(staged):
    built(staged)
    run = Run()
    with patch.object(front_build.oneshot_look, "look", lambda *a, **k: (run.halt.set(), [])[1]):
        oneshot_build.checked(staged, run, spec(), report())
    assert o()["stage"] == "build-front" and o()["stopped"]["reason"] == "gate" and "멈췄다" in o()["stopped"]["detail"]
    sent = []
    with patch.object(oneshot_build, "send", lambda *a: sent.append(a)):
        oneshot_spec.resume("budget")
    assert sent[-1][:2] == ("budget", "build-front")


def test_a_tree_changed_while_the_app_ran_is_not_recorded_as_passed(staged):
    built(staged)

    def look(*a, **k):
        write(staged, "app/built.js", "x")   # what a `live_cmd` that builds into the tree leaves
        git(staged, "add", "-A")
        git(staged, "commit", "-m", "built")
        return []

    sent = []
    with patch.object(oneshot_build, "send", lambda *a: sent.append(a)), patch.object(front_build.oneshot_look, "look", look):
        check(staged)()
    assert o()["stage"] == "build-front" and "작업트리가 바뀌었다" in sent[-1][2] and not o().get("front_built_head")


def test_a_high_finding_from_the_shots_is_sent_back_and_kept(staged):
    playwright_or_skip()
    built(staged, FIRST.replace('<a href="/months">달별</a>', ""))
    sent = []
    with patch.object(oneshot_build, "send", lambda *a: sent.append(a)):
        check(staged)()
    assert o()["stage"] == "build-front" and "한 번 눌러서" in sent[-1][2] and o()["looks"][0]["findings"]


# -- The adapter grant -----------------------------------------------------------------

@pytest.fixture
def linked(tmp_path, monkeypatch):
    """An original checkout named after the repository, and the run's linked worktree beside it, with the
    spec stored where the real guard reads it."""

    hub = tmp_path / "hub"
    monkeypatch.setattr(specs, "SPECS", hub / "raw" / "specs")
    monkeypatch.setattr(guard_grant, "RAW", hub / "raw")
    monkeypatch.setenv("WIKI_AGENT_MANAGED", "1")
    original, tree = tmp_path / "budget", tmp_path / "wt"
    original.mkdir()
    identity = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                for what, value in (("NAME", "Oneshot test"), ("EMAIL", "oneshot@example.test"))}
    with patch.dict(os.environ, identity):
        git(original, "init", "-b", "main")
        write(original, ".wiki/adapter.toml", adapter())
        git(original, "add", "-A")
        git(original, "commit", "-m", "base")
        git(original, "worktree", "add", "-b", oneshot.BRANCH, str(tree))
    specs.save({"id": oneshot.BRANCH, "repo": "budget", "rev": 1, "goal": "가계부", "out": [], "done": [],
                "worktree": str(tree), "branch": oneshot.BRANCH, "state": "작업 중", "history": [{"ts": 1, "state": "작업 중"}],
                "oneshot": {"stage": "build-front", "spend": oneshot.ledger(None), "profile": PROFILE}})
    with patch.object(oneshot, "RUNS", tmp_path / "oneshot"), \
         patch.object(oneshot, "codex_role", lambda role="", store=None: False), owner_profile(tmp_path):
        yield original, tree


def writes(top) -> bool:
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(top / ".wiki/adapter.toml"), "content": ""},
               "cwd": str(top)}
    return verdict(payload, host="claude") is None


def model_error(turn):
    turn.put({"kind": "error", "text": "모델 오류", "meta": {}})


def owner_stop(turn):
    turn.halt.set()
    turn.put({"kind": "error", "text": "사람이 멈춤", "meta": {}})


def refused_check(turn):   # the check ran and sent the turn back: the next turn sets the grant again
    turn.checked = True


@pytest.mark.parametrize("ending", [model_error, owner_stop, refused_check])
def test_the_grant_opens_the_worktrees_adapter_only_while_a_build_turn_runs(linked, ending):
    original, tree = linked
    assert not writes(tree)
    begun = []
    with patch.object(work, "session", lambda *a: SimpleNamespace(id="c", parent_id=None, repo=str(tree))), \
         patch.object(work, "begin", lambda path, chat, text, release, turn: begun.append((turn, release))), \
         patch.object(work, "notice", lambda *a: None):
        oneshot_build.send("budget", "build-front", "build")
        turn, release = begun[0]
        # the grant names its turn: it opens the adapter only while that turn is the run's (`guard_grant.live`)
        assert spec()["adapter"] == turn.token and writes(tree) and not writes(original)
        ending(turn)
        release()   # the server lets the tree go before it tells the end: the next turn there gets no grant
        assert spec()["adapter"] is False and not writes(tree)
        turn.finish()
    assert spec()["adapter"] is False and not writes(tree)


def test_a_restart_clears_a_grant_its_turn_never_cleared(linked):
    _, tree = linked
    oneshot_spec.saved("budget", adapter=True)
    assert writes(tree)
    oneshot_spec.recover()
    assert spec()["adapter"] is False and not writes(tree)
    # A run stopped on its question whose turn's end could not clear its mark either: nothing runs at start,
    # so the turn is charged once as cut and `[재개]` and the owner's answer are not held by it.
    oneshot_spec.store("budget").stop("asked", "묻는다", turn="t1")
    oneshot_spec.saved("budget", adapter="tok", oneshot={"working": None, "inflight": {
        "turn": "tok", "role": "build-front", "codex": False}})
    before = o().get("spend")
    oneshot_spec.recover()
    assert spec()["adapter"] is False and not o().get("inflight") and o()["stopped"]["reason"] == "asked"
    assert o().get("spend") != before   # charged once, as a cut turn


def test_resuming_a_stopped_build_front_sends_its_turn_again(staged):
    sent = []
    oneshot_spec.store("budget").stop("gate", "세 번 거부")
    oneshot_spec.saved("budget", oneshot={"attempts": 3})
    with patch.object(oneshot_build, "send", lambda *a: sent.append(a)):
        oneshot_spec.resume("budget")
    assert sent[-1][:2] == ("budget", "build-front") and o()["attempts"] == 0
    assert '"palette"' in sent[-1][2] and "`test_budget.py`" in sent[-1][2] and "{design}" not in sent[-1][2]


def test_resuming_a_screen_build_over_http_sends_the_screen_contract_after_saving(staged):
    state = o()
    head = state["tests_head"]
    screen = {k: state[k] for k in ("tests_head", "contract", "gate", "runner", "cases")}
    part = {**screen, "id": "S1", "status": "merged", "merge": {"commit": head}}
    screen.update(head=head, synced=head, branch=git(staged, "branch", "--show-current"))
    oneshot_spec.saved("budget", oneshot={"slices": [part], "screen": screen, "tests_head": None,
                                          "gate": "", "contract": [], "attempts": 3})
    oneshot_spec.store("budget").stop("gate", "세 번 거부")
    app = FastAPI()
    app.include_router(oneshot_spec.router)
    with patch.object(specs.channels, "repo_for", return_value=staged), \
            patch.object(oneshot_build, "_synced_main", return_value=(head, "")), \
            patch.object(front_build, "front_text", wraps=front_build.front_text) as prompt, \
            patch.object(oneshot_build, "send") as send, TestClient(app) as client:
        response = client.post("/api/oneshot/spec/budget/resume", json={})
    assert response.status_code == 200 and response.json()["working"] == "build-front"
    record = prompt.call_args.args[0]["oneshot"]
    assert (record["tests_head"], record["gate"], record["contract"]) == (head, GATE, ["test_budget.py"])
    send.assert_called_once()
    repo, stage, text = send.call_args.args
    assert (repo, stage) == ("budget", "build-front") and head in text and GATE in text and "`test_budget.py`" in text
    raw = o()
    assert not raw["stopped"] and raw["attempts"] == 0
    assert raw["tests_head"] is None and raw["gate"] == "" and raw["contract"] == []


@pytest.mark.parametrize("started", [False, True])
def test_failed_resume_restores_the_stop_only_before_a_turn_starts(staged, started):
    oneshot_spec.store("budget").stop("gate", "세 번 거부")
    stop = o()["stopped"]
    token = {"role": "build-front", "turn": "t1"}

    def fail(repo):
        assert not oneshot_slice.lane() and o()["working"] == "build-front" and o()["stopped"] is None
        if started:
            oneshot_spec.saved(repo, oneshot={"inflight": token})
        raise RuntimeError("dispatch failed")

    with patch.object(oneshot_build, "resume", fail), pytest.raises(RuntimeError, match="dispatch failed"):
        oneshot_spec.resume("budget")
    state = o()
    if started:
        assert state["working"] == "build-front" and state["stopped"] is None and state["inflight"] == token
    else:
        assert state["working"] is None and state["stopped"] == stop and not state.get("inflight")


def test_frontend_prompt_tolerates_missing_gate_and_null_tests_head(staged):
    current = spec()
    current["oneshot"]["tests_head"] = None
    del current["oneshot"]["gate"]
    text = front_build.front_text(current)
    assert "{tests_head}" not in text and "{gate}" not in text and "`test_budget.py`" in text
