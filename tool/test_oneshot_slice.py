"""oneshot step 26a: the slice plan, the R1 authorization, per-slice branch/worktree/PR lifecycle, the
screen entry after the last backend merge and the isolated backend-slice auto-merge.

`docs/plans/oneshot/26-pipeline-pr-slices.md` is the design. Model turns are stand-ins; Git and a fake GitHub
(the `gh` calls `specs.sh` runs) run for real in temporary repositories.
"""

import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from common import worktree_home
from main import loop, oneshot, oneshot_brief as brief, oneshot_build, oneshot_chapters, oneshot_critique, oneshot_front_build, \
    oneshot_measure, oneshot_measure_plan, oneshot_merge, oneshot_pc, oneshot_phone, oneshot_pins, oneshot_pr, \
    oneshot_review, oneshot_sheet as sheet, oneshot_slice, oneshot_spec, specs, work
from oneshot_fixtures import git, o, spec, write
from test_main import copy_project, fixture_run, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import (DESIGN, GLOSSARY, PROFILE, REQS, STACK, answer, everything, fenced, on_sheet,  # noqa: F401
                               owner_profile)
from test_oneshot_spec import world  # noqa: F401 — the shared fixture

# A three-slice plan over the budget design: S1 the walking skeleton (P1), S2 the month list (P2), S3 delete (P3).
SLICE_DESIGN = {
    **DESIGN,
    "oneshot-api": [
        *DESIGN["oneshot-api"],
        {"id": "P3", "method": "DELETE", "path": "/spendings/{id}", "does": "지출 한 건을 지운다",
         "request": {}, "response": {"deleted": "int"}, "errors": ["404"], "depends_on": ["R2", "E1"]},
    ],
    "oneshot-tests": [
        *DESIGN["oneshot-tests"],
        {"id": "T3", "test_name": "test_a_spending_is_deleted", "given": "지출이 하나 있다",
         "when": "지우면", "then": "목록에서 빠진다", "depends_on": ["R2", "P3"]},
    ],
}
SLICES = {"slices": [
    {"id": "S1", "title": "걷는 뼈대", "walking_skeleton": True, "modules": ["P1"], "requirements": ["R1"],
     "depends_on": [], "verify": {"smoke": [], "measure": []}},
    {"id": "S2", "title": "지난 달 목록", "modules": ["P2"], "requirements": ["R2"], "depends_on": ["S1"],
     "verify": {"smoke": [], "measure": ["R2"]}},
    {"id": "S3", "title": "지출 지우기", "modules": ["P3"], "requirements": ["R2"], "depends_on": ["S1"],
     "verify": {"smoke": [], "measure": []}},
]}
SLICE_PLAN = {**SLICE_DESIGN, "oneshot-slices": SLICES}


# -- The slice plan in S3 -------------------------------------------------------------------------------

def plan(slices, design=SLICE_DESIGN):
    return sheet.parsed({**design, "oneshot-slices": {"slices": slices}})


@pytest.mark.parametrize("ids", [["S37"], ["S8", "S192", "S4"], [f"S{7*i+1}" for i in range(101)]])
def test_screen_waits_for_the_entire_plan_regardless_of_slice_numbers(ids):
    rows = [dict(SLICES["slices"][0], id=sid, walking_skeleton=i == 0, depends_on=ids[max(0, i-1):i])
            for i, sid in enumerate(ids)]
    ordered = sheet.order(rows[::-1])
    raw = dict(oneshot=dict(slices=[dict(row, status="queued") for row in ordered]))
    for sid in ids:
        assert not oneshot_slice.backend_merged(raw)
        assert [s["id"] for s in oneshot_slice.unblocked(raw)] == [sid]
        oneshot_slice.find(raw, sid)["status"] = "merged"
    assert oneshot_slice.backend_merged(raw)
    assert not oneshot_slice.backend_merged(dict(oneshot=dict(slices=[])))


def test_deep_slice_order_does_not_depend_on_the_python_recursion_limit():
    rows = [dict(id=f"S{i}", walking_skeleton=i == 1, depends_on=[f"S{i-1}"] if i > 1 else [])
            for i in range(1, 1501)]
    assert sheet.order(rows[::-1]) == rows


def test_the_merge_gate_is_pure_over_the_facts_it_is_given():
    """`oneshot_merge.ready` reads facts its caller gathered: the same record and facts answer the same way."""

    head, base = "a" * 40, "b" * 40
    spec_ = {"oneshot": {"run": "r1", "auto_merge": {"run": "r1"}}}
    s = {"status": "review", "head": head, "base": base, "review": {"verdict": "approve", "head": head},
         "gate": {"head": head, "passed": True}, "regression": {"head": head, "ok": True},
         "smoke": {"head": head, "stages": ["separate"]}, "verify": {"smoke": ["separate"], "measure": []},
         "pr": {"number": 7, "head": head, "base": "main"}}
    facts = {"moved": "", "gh": {"headRefOid": head, "baseRefName": "main"}, "draft": False, "base_now": base,
             "verifying": False, "measured": False}
    assert oneshot_merge.ready(spec_, s, facts) == ""
    assert "초안" in oneshot_merge.ready(spec_, s, {**facts, "draft": True})
    assert "기반" in oneshot_merge.ready(spec_, s, {**facts, "base_now": "c" * 40})
    assert "승인하지 않았다" in oneshot_merge.ready(spec_, {**s, "review": {}}, facts)
    assert "스모크" in oneshot_merge.ready(spec_, {**s, "smoke": {"head": head, "stages": []}}, facts)
    assert "실측" in oneshot_merge.ready(spec_, {**s, "verify": {"smoke": [], "measure": ["R2"]}},
                                         {**facts, "verifying": True, "measured": False})
    assert "허가하지 않았다" in oneshot_merge.ready({"oneshot": {"run": "r1"}}, s, facts)
    assert "작업트리가" in oneshot_merge.ready(spec_, s, {**facts, "moved": "dirty"})


def test_owner_notes_follow_the_active_slice_and_run(tmp_path, monkeypatch):
    from main import channels

    monkeypatch.setenv("WIKI_ONESHOT_PLANS", str(tmp_path))
    monkeypatch.setattr(channels, "repo_for", lambda repo: tmp_path / "checkout")
    write(tmp_path, "budget/first/S1.md", "walking-note")
    write(tmp_path, "budget/first/S2.md", "month-note")
    state = dict(run="first", design=sheet.parsed(SLICE_PLAN), profile=PROFILE, stack=STACK,
                 slices=SLICES["slices"], active_slice="S1")
    case = dict(repo="budget", requirements=REQS, oneshot=state)
    turn = SimpleNamespace()
    shared = oneshot_build.scoped_turn("tests", state, "test", case, turn=turn)
    assert (shared + turn.plan_notes).count(oneshot.METHOD_GUIDANCE["tests"]) == 1
    assert "walking-note" not in shared and turn.plan_notes.count("walking-note") == 1
    assert "month-note" not in turn.plan_notes and str(tmp_path) not in turn.plan_notes
    state["active_slice"] = "S2"
    for prompt in (oneshot_build.scoped_turn("build", state, "build", case),
                   oneshot_review.review_text(case, "head", "diff")):
        assert prompt.count("month-note") == 1 and "walking-note" not in prompt
    state["run"] = "second"
    assert "month-note" not in oneshot_review.review_text(case, "head", "diff")


def test_the_slice_plan_is_checked_and_stored_in_dependency_order():
    design = sheet.parsed(SLICE_PLAN)
    sheet.checked(design, REQS, GLOSSARY, PROFILE)
    assert [s["id"] for s in design["slices"]] == ["S1", "S2", "S3"]
    assert "S1" in sheet.decidable(design, REQS) and "S3" in sheet.decidable(design, REQS)
    # The model may list a slice before the one it rests on: the stored order is topological, skeleton first.
    shuffled = [SLICES["slices"][1], SLICES["slices"][2], SLICES["slices"][0]]
    assert [s["id"] for s in plan(shuffled)["slices"]] == ["S1", "S2", "S3"]
    # The sheet shows the walking skeleton unfolded and the other slices folded.
    page = sheet.sheet({"repo": "budget", "requirements": REQS, "oneshot": {
        "sentence": "가계부 만들어줘", "intent": {"restated": "가계부를 만든다."}, "profile": PROFILE, "stack": STACK,
        "design": design, "glossary": GLOSSARY}})
    assert "## 조각 계획" in page and "걷는 뼈대" in page and "나머지 조각 2개는 아래 접힌 부분에 있다" in page
    assert "지난 달 목록" in page.split("<details>", 1)[1]


def changed(i: int, **keys):
    slices = [dict(s) for s in SLICES["slices"]]
    slices[i] = {**slices[i], **keys}
    return slices


@pytest.mark.parametrize("slices, said", [
    (changed(0, walking_skeleton=False), "walking_skeleton: true"),
    (changed(1, walking_skeleton=True), "둘 이상"),
    (changed(0, depends_on=["S2"]), "기대지 않는다"),
    (changed(1, depends_on=[]), "기대는 조각이 없다"),
    ([SLICES["slices"][0], {**SLICES["slices"][1], "depends_on": ["S3"]},
      {**SLICES["slices"][2], "depends_on": ["S2"]}], "돌고 돈다 — S2 → S3 → S2"),
    (changed(1, depends_on=["S9"]), "없는 조각"),
    (changed(2, modules=["P2"]), "둘 이상의 조각"),
    (changed(2, modules=["P9"]), "없는 모듈"),
    (changed(2, requirements=["R9"]), "없는 요구"),
    (changed(2, verify={"smoke": [], "measure": ["R9"]}), "`verify.measure` 가 없는 요구"),
    (SLICES["slices"][:2], "어떤 조각도 맡지 않는 모듈"),
    ([{**SLICES["slices"][0], "requirements": ["R1"]},
      {**SLICES["slices"][1], "requirements": ["R1"]},
      {**SLICES["slices"][2], "requirements": ["R1"]}], "어떤 조각도 맡지 않는다: R2"),
])
def test_a_broken_slice_plan_is_refused_with_its_reason(slices, said):
    with pytest.raises(ValueError, match=said):
        sheet.checked(plan(slices), REQS, GLOSSARY, PROFILE)


# -- R1: the authorization -----------------------------------------------------------------------------

def at_r1(world, slices: bool = False):  # noqa: F811
    design = sheet.parsed(SLICE_PLAN if slices else DESIGN)
    oneshot_spec.saved("budget", requirements=REQS, start_head=git(world, "rev-parse", "HEAD"), oneshot={
        "glossary": GLOSSARY, "stage": "r1", "design": design, "stack": STACK, "profile": PROFILE,
        "r1": {"round": 1, "decisions": {}, "marks": {}, "warnings": []}})


def every_item(design, reqs=REQS, **edits) -> dict:
    return {i: ({"edit": edits[i]} if i in edits else {"approve": True})
            for i in sheet.decidable(design, reqs)}


def test_r1_refuses_a_submission_without_the_slice_merge_field(world):  # noqa: F811
    at_r1(world)
    source = oneshot_spec.view(oneshot_spec.spec_of("budget"))["brief"]["source"]
    with pytest.raises(HTTPException) as refused:
        oneshot_spec.decide("budget", oneshot_spec.Decisions(
            source=source, decisions=every_item(sheet.parsed(DESIGN)), slice_merge=None))
    assert refused.value.status_code == 400 and "slice_merge" in refused.value.detail
    assert o()["stage"] == "r1" and "auto_merge" not in o()


@pytest.mark.parametrize("grant", [True, False])
def test_the_r1_approval_records_the_owners_slice_merge_authorization(world, grant):  # noqa: F811
    at_r1(world)
    oneshot_spec.decide("budget", on_sheet(decisions=every_item(sheet.parsed(DESIGN)), slice_merge=grant))
    rec = o()
    assert rec["r1"]["decisions"]      # the approval itself
    if grant:
        assert rec["auto_merge"]["run"] == rec["run"] and rec["auto_merge"]["r1_round"] == 1
        assert "slice_merge" not in rec
    else:
        assert rec["slice_merge"]["auto_merge"] is False and rec["slice_merge"]["run"] == rec["run"]
        assert "auto_merge" not in rec
    assert loop.settings()["auto_merge"] is False   # never a global Review Loop setting


def test_an_edit_round_carries_no_authorization_and_the_re_shown_sheet_asks_again(world):  # noqa: F811
    at_r1(world)
    started = []
    with patch.object(oneshot_spec, "start", lambda repo, work, *a, **f: started.append((work, a))):
        oneshot_spec.decide("budget", on_sheet(decisions=every_item(sheet.parsed(DESIGN), P1="응답을 sum 으로"),
                                               slice_merge=True))
    assert started and started[0][0] == "redesign"
    assert "auto_merge" not in o() and "slice_merge" not in o()
    with pytest.raises(HTTPException) as refused:   # the re-shown sheet needs the field again
        oneshot_spec.decide("budget", oneshot_spec.Decisions(
            source=oneshot_spec.view(oneshot_spec.spec_of("budget"))["brief"]["source"],
            decisions=every_item(sheet.parsed(DESIGN), P1="응답을 sum 으로"), slice_merge=None))
    assert refused.value.status_code == 400


def test_approving_a_slice_plan_creates_the_records_and_starts_the_walking_skeleton(world):  # noqa: F811
    at_r1(world, slices=True)
    design = sheet.parsed(SLICE_PLAN)
    oneshot_spec.decide("budget", on_sheet(decisions=every_item(design), slice_merge=True))
    rec = o()
    assert [s["id"] for s in rec["slices"]] == ["S1", "S2", "S3"]
    s1 = rec["slices"][0]
    base = spec()["start_head"]
    assert s1["status"] == "active" and s1["stage"] == "tests"
    assert s1["branch"] == oneshot.BRANCH and s1["worktree"] == spec()["worktree"]
    assert s1["base"] == base and s1["slice_base"] == base
    assert s1["walking_skeleton"] and s1["modules"] == ["P1"]
    assert [s["status"] for s in rec["slices"][1:]] == ["queued", "queued"]
    assert rec["active_slice"] == "S1"
    assert rec["auto_merge"]["run"] == rec["run"]
    assert rec["design_head"] and rec["stage"] == "tests"


def test_the_r1_brief_asks_the_walking_skeleton_and_the_authorization_apart(world):  # noqa: F811
    at_r1(world, slices=True)
    snap = brief.snapshot(oneshot_spec.spec_of("budget"))
    lines = brief.lines(snap)
    assert lines["skeleton"] == ["S1"] and lines["slice_merge"] == []
    assert "walking skeleton slice S1" in brief.about(snap, "skeleton")
    assert "slice_merge" in brief.about(snap, "slice_merge")
    given = {k: {"approve": True} for k in lines if k != "slice_merge"}
    with pytest.raises(ValueError, match="slice_merge"):   # `rest: true` leaves its line unanswered
        brief.reduced(lines, given, {}, True, ["R1"])
    out = brief.reduced(lines, {**given, "slice_merge": {"approve": True}}, {}, True, ["R1"])
    assert out["R1"] == {"approve": True} and out["S1"] == {"approve": True}   # rest approved the rest
    assert "slice_merge" not in out   # the authorization is a field beside `decisions`, never a sheet item

    # Answering "manual" in the brief acknowledges the choice without editing a slice or granting auto-merge.
    entry = {"source": brief.source(snap),
             "sections": [{"name": name, "text": "지출을 기록합니다."} for name in brief.R1_SECTIONS],
             "confirm": [{"key": key, "text": "확인합니다."} for key in lines]}
    oneshot_spec.saved("budget", oneshot={"brief": {"r1": entry}})
    app = FastAPI()
    app.include_router(oneshot_spec.router)
    with TestClient(app) as client:
        response = client.post("/api/oneshot/spec/budget/r1", json={
            "source": entry["source"], "rest": True, "decisions": {}, "slice_merge": False,
            "lines": {**given, "slice_merge": {"edit": "직접 머지"}}})
    assert response.status_code == 200, response.text
    record = response.json()["oneshot"]
    assert record["slice_merge"]["auto_merge"] is False and "auto_merge" not in record
    assert record["slices"][0]["id"] == "S1" and not record["reading"]["r1"][-1]["edited"]


# -- The sliced lifecycle over real Git and a fake GitHub ------------------------------------------------

class Remote:
    """The `gh` calls `specs.sh` runs: pull requests in a dict; a merge fast-forwards the real `main` and pushes it
    to the bare origin, as GitHub's squash merge lands it; everything else is Git's own."""

    def __init__(self, ns):
        self.ns, self.calls, self.real = ns, [], specs.sh

    def __call__(self, args, cwd=None, timeout=60, run=None):
        if args and args[0] == "gh":
            self.calls.append(list(args))
            return self.gh(list(args), Path(cwd or self.ns.repo))
        return self.real(args, cwd, timeout, run or fixture_run)

    def failed(self, args, text):
        return subprocess.CompletedProcess(args, 1, "", text)

    def ok(self, args, text="{}"):
        return subprocess.CompletedProcess(args, 0, text, "")

    def gh(self, args, cwd):
        if args[:3] == ["gh", "pr", "view"]:
            n, fields = int(args[3]), args[args.index("--json") + 1].split(",")
            pr = self.ns.prs.get(n) or {}
            data = {"state": pr.get("state", "OPEN"), "headRefOid": pr.get("head"), "baseRefName": pr.get("base", "main"),
                    "headRefName": pr.get("branch"), "isCrossRepository": False,
                    "isDraft": pr.get("draft", False),
                    "mergeCommit": {"oid": pr["merge"]} if pr.get("merge") else None}
            return self.ok(args, json.dumps({f: data.get(f) for f in fields}))
        if args[:3] == ["gh", "pr", "ready"]:
            n = int(args[3])
            if self.ns.prs.get(n, {}).get("ready_error"):
                return self.failed(args, "ready refused")
            self.ns.prs.setdefault(n, {})["draft"] = False
            return self.ok(args)
        if args[:3] == ["gh", "pr", "merge"]:
            n, head = int(args[3]), args[-1]
            pr = self.ns.prs.get(n) or {}
            if pr.get("merge_error"):
                return self.failed(args, "GitHub refused the merge")
            if pr.get("head") != head or pr.get("state") == "MERGED":
                return self.failed(args, "head mismatch")
            subprocess.run(["git", "merge", "--ff-only", head], cwd=self.ns.repo, check=True, capture_output=True)
            subprocess.run(["git", "push", "-q", "origin", "main"], cwd=self.ns.repo, check=True, capture_output=True)
            pr.update(state="MERGED", merge=head)
            return self.ok(args, f"Merged pull request #{n}")
        if args[:3] == ["gh", "pr", "list"]:
            head = args[args.index("--head") + 1] if "--head" in args else ""
            rows = [{"number": n, "title": f"pull {n}", "url": f"https://github.com/o/budget/pull/{n}",
                     "headRefName": p.get("branch"), "headRefOid": p.get("head"), "baseRefName": p.get("base", "main"),
                     "headRepositoryOwner": {"login": "o"}, "isCrossRepository": False}
                    for n, p in self.ns.prs.items() if not head or p.get("branch") == head]
            return self.ok(args, json.dumps(rows))
        return self.failed(args, f"unexpected gh call: {' '.join(args)}")


@pytest.fixture
def slice_checkout(tmp_path, slice_base, monkeypatch):
    """A repository on `main` with a bare origin and the run's linked `oneshot-initial` worktree."""

    base, identity = slice_base
    repo, origin = copy_project(base, tmp_path, "budget")
    for key, value in identity.items():
        monkeypatch.setenv(key, value)
    tree = worktree_home(repo) / oneshot.BRANCH
    git(repo, "worktree", "add", "-b", oneshot.BRANCH, str(tree), "main")
    return repo, origin, tree


@pytest.fixture
def sliced(tmp_path, slice_checkout):
    """A three-slice plan approved at R1 with the auto-merge authorization on the record."""

    repo, origin, tree = slice_checkout
    design = sheet.parsed(SLICE_PLAN)
    head = git(repo, "rev-parse", "main")
    made = {"id": oneshot.BRANCH, "repo": "budget", "rev": 1, "goal": "가계부", "out": [], "done": [],
            "state": "작업 중", "worktree": str(tree), "workspace_mode": "worktree", "branch": oneshot.BRANCH,
            "start_head": head, "return_branch": "main", "pr": None, "history": [{"ts": 1, "state": "작업 중"}],
            "requirements": REQS,
            "oneshot": {"version": oneshot.VERSION, "run": "0123456789abcdef", "stage": "slices",
                        "spend": oneshot.ledger(None), "sentence": "가계부 만들어줘",
                        "intent": {"restated": "가계부를 만든다.", "kind": "webapp"}, "profile": PROFILE,
                        "stack": STACK, "glossary": GLOSSARY, "design": design,
                        "r1": {"round": 1, "decisions": {}, "marks": {}, "warnings": []},
                        "auto_merge": {"run": "0123456789abcdef", "r1_round": 1, "at": 1.0}}}
    made["oneshot"]["slices"] = oneshot_slice.plan(design["slices"], made)
    made["oneshot"]["active_slice"] = "S1"
    specs.save(made)
    ns = SimpleNamespace(repo=repo, tree=tree, origin=origin, base=head, prs={})
    ns.remote = Remote(ns)
    with patch.object(specs.channels, "repo_for", lambda name: repo), \
         patch.object(oneshot, "RUNS", tmp_path / "oneshot"), \
         patch.object(oneshot, "codex_role", lambda role="", store=None: False), \
         patch("main.oneshot_build.begin", lambda repo: None), \
         patch.object(specs, "sh", ns.remote), owner_profile(tmp_path):
        yield ns


def save_slice(repo, sid, **fields):
    """A slice-lane write, as its worker or its turn check makes it."""

    with oneshot_slice.at(sid):
        return oneshot_spec.saved(repo, oneshot=fields)["oneshot"]


def mergeable(ns, sid="S2", number=21, **over):
    """Slice `sid` cut off current main with a built, reviewed, risk-free record: the auto-merge gate's whole input.
    `over` replaces slice fields for the refusal cases."""

    repo = "budget"
    spec_ = specs.load(repo, oneshot.BRANCH)
    s = oneshot_slice.find(spec_, sid)
    if not s.get("worktree"):
        with oneshot_slice.at(""):
            oneshot_spec.saved(repo, oneshot={"active_slice": sid})
        why = oneshot_build.cut_slice(repo, specs.load("budget", oneshot.BRANCH), sid)
        assert why == "", why
        spec_ = specs.load("budget", oneshot.BRANCH)
        s = oneshot_slice.find(spec_, sid)
    tree = Path(s["worktree"])
    write(tree, f"part_{sid}.py", f"def made():\n    return '{sid}-{number}'\n")
    if not git(tree, "status", "--porcelain", "--", f"part_{sid}.py"):
        pass
    else:
        git(tree, "add", f"part_{sid}.py")
        git(tree, "commit", "-qm", f"{sid} builds ({number})")
    head = git(tree, "rev-parse", "HEAD")
    fields = {"stage": "review", "working": None, "stopped": None, "head": head, "tests_head": head,
              "contract": [f"test_{sid.lower()}.py"], "cases": [],
              "gate": {"command": "pytest", "head": head, "passed": True, "at": 1.0},
              "smoke": {"head": head, "stages": []},
              "regression": {"head": head, "ok": True, "cases": 0},
              "pr": {"number": number, "url": f"https://github.com/o/budget/pull/{number}", "branch": s["branch"],
                     "base": "main", "head": head},
              "review": {"verdict": "approve", "head": head, "findings": []}}
    fields.update(over)
    ns.prs[number] = {"head": head, "base": "main", "branch": s["branch"], "draft": False}
    with oneshot_slice.at(sid):
        oneshot_spec.saved(repo, oneshot={"active_slice": sid})
    save_slice(repo, sid, **fields)
    return SimpleNamespace(sid=sid, number=number, head=head, tree=tree, slice=oneshot_slice.find(
        specs.load("budget", oneshot.BRANCH), sid))


def test_only_the_last_backend_merge_unlocks_the_screen_lane(sliced):
    ns = sliced
    design = specs.load("budget", oneshot.BRANCH)["oneshot"]["design"]
    assert [s["id"] for s in design["slices"]] == ["S1", "S2", "S3"]
    # Slice 1: the walking skeleton on the run's branch, built and reviewed, then merged by the gate.
    tree = Path(spec()["worktree"])
    write(tree, "app.py", "def add(a):\n    return a\n")
    write(tree, "test_walking.py", "from app import add\n\n\ndef test_spending_adds_to_the_total():\n    assert add(1) == 1\n")
    git(tree, "add", "app.py", "test_walking.py")
    git(tree, "commit", "-qm", "S1 walking skeleton")
    head1 = git(tree, "rev-parse", "HEAD")
    save_slice("budget", "S1", stage="review", working=None, head=head1, tests_head=head1,
               contract=["test_walking.py"], cases=[["tests", "test_spending_adds_to_the_total", "test_walking.py"]],
               gate={"command": "pytest", "head": head1, "passed": True, "at": 1.0},
               smoke={"head": head1, "stages": []}, regression={"head": head1, "ok": True, "cases": 0},
               pr={"number": 11, "url": "u", "branch": oneshot.BRANCH, "base": "main", "head": head1},
               review={"verdict": "approve", "head": head1, "findings": []})
    ns.prs[11] = {"head": head1, "base": "main", "branch": oneshot.BRANCH, "draft": False}
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        with oneshot_slice.at("S1"):
            oneshot_build.merge_worker("budget")
    s1 = oneshot_slice.find(spec(), "S1")
    assert s1["status"] == "merged", s1.get("stopped")
    assert s1["merge"]["commit"] == head1 and s1["merge"]["how"] == "auto"
    assert any(c[:3] == ["gh", "pr", "merge"] for c in ns.remote.calls)
    assert git(ns.repo, "rev-parse", "main") == head1
    assert o()["active_slice"] == "S2" and not o().get("screen")
    assert not Path(spec()["worktree"]).exists()
    # S2 is the only next slice active, cut off the merged main; S3 waits until S2 merges.
    s2, s3 = oneshot_slice.find(spec(), "S2"), oneshot_slice.find(spec(), "S3")
    assert s2["status"] == "active" and s2["stage"] == "tests"
    assert s2["branch"] == "oneshot-initial-s2" and s2["base"] == head1 and s2["slice_base"] == head1
    assert Path(s2["worktree"]).is_dir() and git(Path(s2["worktree"]), "rev-parse", "HEAD") == head1
    assert s3["status"] == "queued" and not s3.get("worktree")
    # Slice 2 measures (its `verify.measure` is R2): without the owner's approval the auto-merge refuses.
    m2 = mergeable(ns, "S2", 22)
    git(m2.tree, "push", "-q", "origin", m2.slice["branch"])
    with oneshot_slice.at("S2"):
        assert "실측" in oneshot_build._gate("budget", oneshot_spec.spec_of("budget"), m2.slice, m2.tree)
    approved = {"n": 1, "head": m2.head, "owner": {"approve": True, "note": "", "ts": 2.0}, "status": "passed"}
    save_slice("budget", "S2", measures=[approved], measure=approved)
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        with oneshot_slice.at("S2"):
            oneshot_build.merge_worker("budget")
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "merged" and s2["merge"]["commit"] == m2.head
    assert not Path(s2["worktree"]).is_dir()
    assert not git(ns.origin, "branch", "--list", s2["branch"])
    s3 = oneshot_slice.find(spec(), "S3")
    assert s3["status"] == "active" and s3["base"] == m2.head and not o().get("screen")
    m3 = mergeable(ns, "S3", 23)
    git(m3.tree, "push", "-q", "origin", m3.slice["branch"])
    with patch.object(oneshot_spec, "start"), oneshot_slice.at("S3"):
        oneshot_build.merge_worker("budget")
    screen = o()["screen"]
    assert o()["stage"] == "split" and not o()["active_slice"]
    assert screen["branch"] == oneshot.BRANCH and screen["base"] == screen["head"] == m3.head
    assert [pin["commit"] for pin in screen["pins"]] == [head1, m2.head, m3.head]
    assert screen["cases"] == [["tests", "test_spending_adds_to_the_total", "test_walking.py"]]
    assert git(Path(spec()["worktree"]), "rev-parse", "HEAD") == m3.head
    # The per-slice state lives in the spec record under raw/specs/<repo>/, never the run-level S4 fields.
    record = json.loads((specs.SPECS / "budget" / f"{oneshot.BRANCH}.json").read_text(encoding="utf-8"))
    assert record["oneshot"]["slices"][1]["merge"]["commit"] == m2.head
    assert not record["oneshot"].get("built_head") and not record["oneshot"].get("tests_head")


def test_the_auto_merge_gate_refuses_each_mismatch_and_changes_nothing(sliced):
    ns = sliced
    cases = [
        ("missing authorization", {"_no_auth": True}, "R1 에서 이 실행의 조각 자동 머지를 허가하지 않았다"),
        ("moved head", {"_tree_moved": True}, "작업트리가 리뷰한 HEAD 와 다르다"),
        ("refused review", {"review": {"verdict": "refuse", "head": None, "findings": []}}, "승인하지 않았다"),
        ("failed gate", {"gate": {"command": "pytest", "head": None, "passed": False}}, "게이트 통과 기록이 없다"),
        ("missing smoke stage", {"verify": {"smoke": ["separate"], "measure": []}, "smoke": {"head": None, "stages": []}},
         "스모크"),
        ("failed main regression", {"regression": {"head": None, "ok": False}}, "회귀 검사"),
        ("unapproved measurement", {"verify": {"smoke": [], "measure": ["R2"]}, "measures": []}, "실측을 주인"),
    ]
    for name, over, said in cases:
        m = mergeable(ns, "S2", 30 + len(name))
        fields = dict(over)
        no_auth = fields.pop("_no_auth", False)
        if fields.pop("_tree_moved", False):   # someone wrote to the slice tree after its review
            write(m.tree, "after_review.txt", "moved\n")
            git(m.tree, "add", "after_review.txt")
            git(m.tree, "commit", "-qm", "a commit after the review")
        if no_auth:
            with oneshot_slice.at(""):
                oneshot_spec.saved("budget", oneshot={"auto_merge": None})
        for key in ("review", "gate", "smoke", "regression"):
            if key in fields and fields[key].get("head") is None:
                fields[key] = {**fields[key], "head": m.head}
        save_slice("budget", "S2", **fields)
        before = json.dumps(oneshot_slice.find(spec(), "S2"), sort_keys=True, ensure_ascii=False)
        with oneshot_slice.at("S2"):
            oneshot_build.merge_worker("budget")
        stopped = oneshot_slice.find(spec(), "S2")
        assert stopped["status"] == "stopped" and said in stopped["stopped"]["detail"], name
        assert not any(c[:3] == ["gh", "pr", "merge"] for c in ns.remote.calls), name
        assert git(ns.repo, "rev-parse", "main") == ns.base, name
        assert stopped["merge"] == m.slice["merge"], name
        assert json.dumps({k: v for k, v in stopped.items() if k not in ("stopped", "status")},
                          sort_keys=True, ensure_ascii=False) == json.dumps(
            {k: v for k, v in json.loads(before).items() if k not in ("stopped", "status")}, sort_keys=True,
            ensure_ascii=False), name
        # Put the authorization back for the next case.
        with oneshot_slice.at(""):
            oneshot_spec.saved("budget", oneshot={"auto_merge": {"run": "0123456789abcdef", "r1_round": 1, "at": 1.0}})
        mergeable(ns, "S2", 30 + len(name))   # clear the stop for the next case


def test_a_github_merge_error_stops_the_slice_and_a_resume_merges_once(sliced):
    ns = sliced
    m = mergeable(ns, "S2", 94)
    approved = {"n": 1, "head": m.head, "owner": {"approve": True, "note": "", "ts": 2.0}, "status": "passed"}
    save_slice("budget", "S2", measures=[approved], measure=approved)
    ns.prs[94]["merge_error"] = True
    with oneshot_slice.at("S2"):
        oneshot_build.merge_worker("budget")
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "stopped" and "GitHub 이 머지를 거부했다" in s2["stopped"]["detail"]
    assert not s2.get("merge") and s2["stage"] == "review"
    assert git(ns.repo, "rev-parse", "main") == ns.base
    # A server read while it stays stopped changes nothing and merges nothing a second time.
    calls = [c for c in ns.remote.calls if c[:3] == ["gh", "pr", "merge"]]
    oneshot_build.reconcile("budget")
    assert oneshot_slice.find(spec(), "S2")["stopped"]["detail"] == s2["stopped"]["detail"]
    assert [c for c in ns.remote.calls if c[:3] == ["gh", "pr", "merge"]] == calls
    # `[재개]` runs the gate again from its first read; the reply is read back and the merge recorded once.
    ns.prs[94].pop("merge_error")
    oneshot_spec.resume("budget")
    thread = oneshot._workers.get("spec:budget:S2")
    assert thread is not None
    thread.join(60)
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "merged" and s2["merge"]["how"] == "auto" and s2["merge"]["commit"] == m.head
    assert len([c for c in ns.remote.calls if c[:3] == ["gh", "pr", "merge"]]) == len(calls) + 1


def test_a_dropped_skipped_or_renamed_case_of_a_merged_slice_fails_the_main_regression_check(sliced):
    raw = specs.load("budget", oneshot.BRANCH)
    slices = [{**s, "status": "merged", "cases": [["t", "test_walking", "test_walking.py"]]}
              if s["id"] == "S1" else s for s in raw["oneshot"]["slices"]]
    with oneshot_slice.at(""):
        oneshot_spec.saved("budget", oneshot={"slices": slices})
    spec_ = specs.load("budget", oneshot.BRANCH)
    assert oneshot_pins.regression(spec_) == [["t", "test_walking", "test_walking.py"]]
    assert oneshot_build.regression_ok(spec_, [("t", "test_walking", "test_walking.py", "passed")]) == ""
    for found in ([("t", "test_walking", "test_walking.py", "skipped")], [],
                  [("t", "test_walking", "other.py", "passed")],
                  [("t", "test_renamed", "test_walking.py", "passed")]):
        assert "회귀 검사" in oneshot_build.regression_ok(spec_, found)


def test_merged_measurement_case_requires_one_exact_skip_in_another_slice():
    pin = ["suite", "test_portal", "portal.kt"]
    normal = ["suite", "test_local", "portal.kt"]
    test = {"id": "T7", "test_name": pin[1], "after_measure": {
        "episode": "lookup", "classname": pin[0], "file": pin[2]}}
    spec = {"oneshot": {"design": {"tests": [test]}, "active_slice": "S2", "slices": [
        {"id": "S1", "status": "merged", "tests": ["T7"], "cases": [pin, normal]},
        {"id": "S2", "status": "active", "tests": []}]}}
    skipped, passed = (*pin, "skipped"), (*normal, "passed")
    assert oneshot_build.regression_ok(spec, [skipped, passed]) == ""
    for invalid in ([], [skipped, skipped], [(*pin, "passed")], [(*pin, "failure")],
                    [(pin[0], pin[1], "wrong.kt", "skipped")]):
        assert oneshot_build.regression_ok(spec, [*invalid, passed])
    assert oneshot_build.regression_ok(spec, [skipped, (*normal, "skipped")])


def test_publishing_a_measurement_free_slice_starts_its_review_without_measuring(sliced):
    from main import oneshot_publish

    ns = sliced
    m = mergeable(ns, "S1", 88)   # Slice 1's verify.measure is empty
    called, started = [], []

    def pr(repo):
        return {"number": 88, "url": "u", "branch": oneshot.BRANCH, "base": "main", "head": m.head}

    with oneshot_slice.at("S1"), patch.object(oneshot_publish, "published", pr), \
            patch.object(oneshot_spec, "ENTRIES", {**oneshot_spec.ENTRIES, "review": called.append}), \
            patch("main.oneshot_measure.start", lambda *a, **k: started.append(a)):
        oneshot_publish.publish("budget")
    assert called == ["budget"] and not started
    s1 = oneshot_slice.find(spec(), "S1")
    assert s1["stage"] == "review" and not s1.get("working")


def test_publishing_a_verifying_slice_starts_its_measurement_on_its_head(sliced):
    from main import oneshot_publish

    ns = sliced
    m = mergeable(ns, "S2", 87)   # Slice 2's verify.measure is R2
    started = []

    def pr(repo):
        return {"number": 87, "url": "u", "branch": m.slice["branch"], "base": "main", "head": m.head}

    with oneshot_slice.at("S2"), patch.object(oneshot_publish, "published", pr), \
            patch("main.oneshot_measure.start", lambda repo, body: started.append((repo, body.head))):
        oneshot_publish.publish("budget")
    assert started == [("budget", m.head)]
    assert not oneshot_slice.find(spec(), "S2").get("working")


def test_unchanged_verifying_slice_without_pr_or_reusable_measurement_still_measures(sliced):
    from main import oneshot_publish

    m = mergeable(sliced, "S2", 87, pr=None, review=None)
    save_slice("budget", m.sid, slice_base=m.head, stage="measure", working="publish")
    with oneshot_slice.at(m.sid), patch.object(oneshot_publish, "published", side_effect=AssertionError), \
            patch("main.oneshot_measure.start") as start, patch.object(oneshot_review, "begin", side_effect=AssertionError):
        current = oneshot_spec.spec_of("budget")
        assert oneshot_publish._already_landed(current)
        oneshot_publish.publish("budget")
        start.assert_called_once()
        assert start.call_args.args[1].head == m.head
        assert not oneshot_slice.current(oneshot_spec.spec_of("budget")).get("measures")
        oneshot_spec.saved("budget", oneshot={"working": "publish", "dev_ui_repair": {"source": "dev_ui"}})
        with patch.object(oneshot_publish.work, "notice") as notice:
            oneshot_publish.publish("budget")
            assert "변경 없음" in notice.call_args.args[0]
            start.assert_called_once()


def test_preliminary_approval_cannot_ready_an_existing_slice_pr(sliced):
    m = mergeable(sliced, review=None)
    sliced.prs[m.number]["draft"] = True
    save_slice("budget", m.sid, review_head=m.head)
    with oneshot_slice.at(m.sid), patch.object(oneshot_build, "send") as send:
        oneshot_review.decided("budget", oneshot_spec.store("budget"), oneshot_spec.spec_of("budget"),
                               {"head": m.head, "verdict": "approve", "findings": []})()
        send.assert_called_once_with("budget", "build", "", verify_head=m.head)
        oneshot_build.merge_allowed("budget")
    s = oneshot_slice.find(spec(), m.sid)
    assert s["stage"] == "build" and not s["review"] and sliced.prs[m.number]["draft"]
    assert not any(c[:3] in (["gh", "pr", "merge"], ["gh", "pr", "ready"]) for c in sliced.remote.calls)


def test_the_review_allow_makes_a_draft_slice_pr_ready_before_a_human_merge(sliced):
    ns = sliced
    m = mergeable(ns, "S2", 95)
    ns.prs[95]["draft"] = True
    with oneshot_slice.at(""):
        oneshot_spec.saved("budget", oneshot={"auto_merge": None})   # the R1 `slice_merge: false` path
    with oneshot_slice.at("S2"):
        oneshot_build.merge_allowed("budget")
    assert ns.prs[95]["draft"] is False
    assert any(c[:3] == ["gh", "pr", "ready"] for c in ns.remote.calls)
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in ns.remote.calls)   # never auto-merged without R1
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "review" and not s2.get("working") and s2["head"] == m.head


def test_a_slice_left_merging_with_an_open_pull_request_returns_to_the_gate(sliced):
    ns = sliced
    m = mergeable(ns, "S3", 62)
    save_slice("budget", "S3", stage="merging", working="merge", review={"verdict": "approve", "head": m.head})
    with patch.object(oneshot_spec, "start", lambda *a, **k: None), \
            patch.object(oneshot_build, "resolve_tools", lambda *a, **k: True):
        oneshot_spec.recover()
    s3 = oneshot_slice.find(spec(), "S3")
    assert s3["status"] == "stopped" and s3["stage"] == "review"
    assert s3["stopped"]["reason"] == "restart" and "머지 도중" in s3["stopped"]["detail"]
    assert not s3.get("merge") and not any(c[:3] == ["gh", "pr", "merge"] for c in ns.remote.calls)


def test_the_gate_refuses_a_moved_base_a_dirty_tree_and_a_draft(sliced):
    ns = sliced
    m = mergeable(ns, "S2", 41)
    # A dirty tree stops the gate.
    write(m.tree, "scratch.txt", "uncommitted\n")
    with oneshot_slice.at("S2"):
        oneshot_build.merge_worker("budget")
    assert "커밋하지 않은 변경" in oneshot_slice.find(spec(), "S2")["stopped"]["detail"]
    (m.tree / "scratch.txt").unlink()
    mergeable(ns, "S2", 42)   # clears the stop; same head
    # `main` moved away from the recorded base: `current_merge_base` no longer equals the slice's `base`.
    save_slice("budget", "S2", base=m.head)
    with oneshot_slice.at("S2"):
        oneshot_build.merge_worker("budget")
    assert "기반" in oneshot_slice.find(spec(), "S2")["stopped"]["detail"]
    # A draft is made ready before the gate reads again; a ready GitHub refuses stops the slice.
    ns.prs[42]["draft"] = True
    ns.prs[42]["ready_error"] = True
    save_slice("budget", "S2", stopped=None, stage="review", base=ns.base)
    with oneshot_slice.at("S2"):
        oneshot_build.merge_worker("budget")
    assert "초안을 풀지 못했다" in oneshot_slice.find(spec(), "S2")["stopped"]["detail"]


def test_an_already_merged_pull_request_is_recorded_once_and_never_merged_twice(sliced):
    ns = sliced
    m = mergeable(ns, "S2", 51)
    # GitHub already has it merged (a crash after the merge, or the owner merged it): no `gh pr merge` call again.
    ns.prs[51].update(state="MERGED", merge=m.head)
    git(ns.repo, "merge", "--ff-only", m.head)
    git(ns.repo, "push", "-q", "origin", "main")
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        with oneshot_slice.at("S2"):
            oneshot_build.merge_worker("budget")
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in ns.remote.calls)
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "merged" and s2["merge"]["commit"] == m.head
    # The owner's own merge is recorded on the next server read with `merge.how = "human"`.
    m3 = mergeable(ns, "S3", 52)
    assert m3.slice["status"] == "review"
    ns.prs[52].update(state="MERGED", merge=m3.head)
    git(ns.repo, "merge", "--ff-only", m3.head)
    git(ns.repo, "push", "-q", "origin", "main")
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        oneshot_build.reconcile("budget")
    s3 = oneshot_slice.find(spec(), "S3")
    assert s3["status"] == "merged" and s3["merge"]["how"] == "human"


@pytest.mark.parametrize("stage", ["tests", "build"])
def test_restart_recovers_only_the_active_slice_between_turns(sliced, stage):
    save_slice("budget", "S1", stage=stage, working=None, stopped=None)
    before = o()
    oneshot_spec.recover()
    after = o()
    assert oneshot_slice.current(spec())["stopped"]["reason"] == "restart"
    assert not after.get("stopped") and after["spend"] == before["spend"]
    assert after["slices"][1:] == before["slices"][1:]
    assert oneshot_spec.view(spec())["switchable"]
    oneshot_spec.recover()
    assert o() == after


def test_restart_charges_and_stops_a_running_slice_and_settles_a_slice_left_merging(sliced):
    ns = sliced
    # A slice whose worker was running: its cut turn is charged once and the slice stops with `restart`.
    save_slice("budget", "S1", stage="build", working="build", inflight={
        "role": "build", "codex": False, "sent": 1.0, "seen": 1.0, "turn": "t"})
    # A slice left `merging` by a crash: its pull request is already merged on GitHub.
    m = mergeable(ns, "S2", 61)
    save_slice("budget", "S2", stage="merging", working="merge", review={"verdict": "approve", "head": m.head})
    ns.prs[61].update(state="MERGED", merge=m.head)
    git(ns.repo, "merge", "--ff-only", m.head)
    git(ns.repo, "push", "-q", "origin", "main")
    with patch.object(oneshot_spec, "start", lambda *a, **k: None), \
            patch.object(oneshot_build, "resolve_tools", lambda *a, **k: True):
        oneshot_spec.recover()
    s1 = oneshot_slice.find(spec(), "S1")
    assert s1["stopped"]["reason"] == "restart" and not s1.get("working") and not s1.get("inflight")
    assert o()["spend"]["calls"] >= 1   # the cut turn charged once on the run's ledger
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "merged" and s2["merge"]["commit"] == m.head and s2["merge"]["how"] == "auto"
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in ns.remote.calls)


def test_a_screen_stage_stops_on_a_moved_tree_and_resume_takes_the_screen_head(sliced):
    ns = sliced
    unlock_screen_lane(ns, 71)
    # A screen stage's tree moved off `screen.head` stops the stage instead of bouncing to `build`.
    tree = Path(spec()["worktree"])
    write(tree, "ui.txt", "screen work\n")
    git(tree, "add", "ui.txt")
    git(tree, "commit", "-qm", "the owner's own commit while the stage was stopped")
    moved_head = git(tree, "rev-parse", "HEAD")
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        with oneshot_slice.at(oneshot_slice.SCREEN):
            oneshot_spec.saved("budget", oneshot={"stopped": {"reason": "gate", "detail": "moved",
                                                              "state": "split"}, "working": None})
        body = []
        oneshot_review_holding("budget", body)
    assert not body                     # the body never ran on the moved tree
    stopped = o()["stopped"]
    assert stopped["reason"] == "gate" and "화면 단계" in stopped["detail"] and o()["stage"] == "split"
    # `[재개]` takes `screen.head` from the worktree and runs the stage's check again.
    with patch.object(oneshot_spec, "start", lambda *a, **k: None), \
            patch.object(oneshot_spec, "spec_of", oneshot_spec.spec_of):
        oneshot_spec.resume_run("budget", None, oneshot_spec.spec_of("budget"))
    assert o()["screen"]["head"] == moved_head and o()["stage"] == "split"


def oneshot_review_holding(repo, body):
    """`oneshot_review.holding` for a screen stage, with a body that fails the test if it runs."""

    from main import oneshot_review

    def fails(store, spec_, tree):
        body.append((spec_, tree))
        return None

    oneshot_review.holding(repo, "기능 나누기", fails, passed="screen_head", again=oneshot_review.screen_again)


def unlock_screen_lane(ns, number):
    """Recreate a legacy run that opened its screen while later slices were still queued."""

    m1 = mergeable(ns, "S1", number)
    ns.prs[number].update(state="MERGED", merge=m1.head)
    git(ns.repo, "merge", "--ff-only", m1.head)
    git(ns.repo, "push", "-q", "origin", "main")
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        with oneshot_slice.at("S1"):
            oneshot_build.merge_worker("budget")
        with oneshot_slice.at(""):
            oneshot_build.unlock_screen("budget", spec(), m1.head)
            oneshot_spec.saved("budget", oneshot={"active_slice": "S2"})
    assert o()["stage"] == "split" and o()["screen"]["synced"] == m1.head
    return m1


# -- Slice-scoped planning, lanes and resume --------------------------------------------------------------

def test_slice_report_matches_the_worktree_prompt_and_handoff_without_changing_the_spec(sliced):
    from main import handoff, oneshot_switch
    from main.oneshot_refusal import ProtocolWhy

    global_done = ["previous gate", *(f"{r['id']}: {r['text']}" for r in REQS)]
    oneshot_spec.saved("budget", done=global_done)
    save_slice("budget", "S1", stage="build", gate="run current")
    expected = ["run current", global_done[1]]
    with oneshot_slice.at("S1"):
        current = oneshot_spec.spec_of("budget")
        handover = oneshot_switch.document(oneshot_spec.store("budget"), include_omm=False)
        assert [line.removeprefix("- Done when: ") for line in handover.splitlines()
                if line.startswith("- Done when: ")] == expected
        assert global_done[2] not in handoff.question(current, {"target": "build"})
    # A session can be recreated outside the worker's lane.
    prompt = specs.system(sliced.tree)
    assert all(item in prompt for item in expected) and global_done[2] not in prompt
    assert spec()["done"] == global_done

    def submit(items):
        return oneshot_build.reported(current, fenced("done-report", items))

    gate, owned = [{"item": item, "pass": True} for item in expected]
    other = {"item": global_done[2], "pass": True}
    assert not submit([gate, owned])
    short = {**owned, "item": owned["item"].partition(":")[0], "evidence": "pytest test_api.py"}
    assert not submit([gate, short])
    for invalid in ({**short, "pass": False}, {**short, "evidence": " "},
                    {**short, "item": other["item"].partition(":")[0]}, {**short, "item": owned["item"] + "!"}):
        assert isinstance(submit([gate, invalid]), ProtocolWhy)
    assert oneshot_build.reported(current, fenced("done-report", [gate, owned]) * 2)
    for invalid in ([gate], [gate, gate], [gate, other], [gate, owned, other],
                    [gate, {**owned, "pass": False}], [dict(gate, item="previous gate"), owned]):
        assert isinstance(submit(invalid), ProtocolWhy)
    assert spec()["done"] == global_done


def test_fix_and_measurement_repairs_use_their_own_gate_and_shared_requirements():
    raw = {"done": ["screen"], "rev": 1, "requirements": REQS,
           "oneshot": {"stage": "build-front", "active_slice": "S2", "slices": [
               dict(id="S2", stage="measure", fix="measure", gate="repair", requirements=["R2"])],
               "fixes": [dict(id="F8", stage="build", slice="S3", resume_slice="S2", gate="fix",
                              requirements=["R2"])]}}
    for sid, gate in (("S2", "repair"), ("F8", "fix")):
        view = oneshot_spec.lane_view(raw, sid)
        assert view["done"] == [gate, f"R2: {REQS[1]['text']}"]
    assert raw["done"] == ["screen"]
    changed = {**raw, "requirements": [REQS[0], {**REQS[1], "text": "updated"}]}
    assert oneshot_spec.lane_view(changed, "S2")["done"] == ["repair", "R2: updated"]
    missing = oneshot_spec.lane_view({**raw, "requirements": REQS[:1]}, "S2")
    assert oneshot_build.reported(missing, fenced("done-report", [{"item": "repair", "pass": True}]))


@pytest.mark.parametrize("screen", [False, True])
def test_pinning_and_repinning_a_slice_preserve_existing_done(sliced, screen):
    state = {"stage": "build-front", "screen": {"branch": "ui"}} if screen else {}
    oneshot_spec.saved("budget", done=["approved"], oneshot=state)
    runner = dict(contract=[], config=[], command="run", root=".", review_command="")
    with oneshot_slice.at("S1"):
        for gate in ("first gate", "new gate"):
            lane = oneshot_spec.saved("budget", oneshot={"stage": "tests"})
            oneshot_build._save_tested_contract(lane, lane["oneshot"], runner, gate, "pin", [])
            assert oneshot_spec.spec_of("budget")["done"] == [gate, f"R1: {REQS[0]['text']}"]
            assert spec()["done"] == ["approved"]


def test_parallel_slice_pins_initialize_the_product_conditions_only_once(sliced):
    runner = dict(contract=[], config=[], command="run", root=".", review_command="")
    lanes = [oneshot_spec.lane_view(spec(), sid) for sid in ("S2", "S3")]
    for lane in lanes:
        o = lane["oneshot"]
        with oneshot_slice.at(o["active_slice"]) as sid:
            oneshot_build._save_tested_contract(lane, o, runner, f"run {sid}", "pin", [])
            assert oneshot_spec.spec_of("budget")["done"] == [f"run {sid}", f"R2: {REQS[1]['text']}"]
    assert spec()["done"] == ["run S2", *(f"{r['id']}: {r['text']}" for r in REQS)]


def test_the_measurement_plan_is_judged_for_the_active_slice(sliced):
    """The `.wiki/measure.json` check reads the active slice's scope: its requirements, its `verify`, and an empty
    `metrics` list only for a slice whose `verify.measure` is empty (`26-pipeline-pr-slices.md`)."""

    from main import oneshot_measure_plan as plans
    from test_oneshot_build import free_port, measure_plan

    ns, raw = sliced, specs.load("budget", oneshot.BRANCH)
    assert oneshot_slice.current(raw)["verify"] == {"smoke": [], "measure": []}
    plan = measure_plan(free_port())
    plan["metrics"][0]["cost_tier"] = "free_local"
    metric, = plans.checked(plan, raw, ns.repo)["metrics"]
    assert (metric["id"], metric["cost_tier"]) == ("total_ok", "free_local")
    empty = {**plan, "metrics": [], "episodes": [], "during": []}
    assert plans.checked(empty, raw, ns.repo)["metrics"] == []
    # Only a slice with an empty `verify.measure` may carry an empty metrics list.
    s2 = {**raw, "oneshot": {**raw["oneshot"], "active_slice": "S2"}}
    with pytest.raises(ValueError, match="metrics"):
        plans.checked(empty, s2, ns.repo)
    # The metrics are the active slice's: another slice's requirement is refused.
    other = {**plan, "metrics": [{**plan["metrics"][0], "requirements": ["R2"]}]}
    with pytest.raises(ValueError, match="requirements"):
        plans.checked(other, raw, ns.repo)


def test_shared_modules_do_not_pull_future_contracts_into_the_skeleton_or_parallel_slices():
    from main import oneshot_preflight as preflight

    slices = [dict(id="S1", modules=["M1"]), dict(id="S2", modules=["M2"], depends_on=["S1"]),
              dict(id="S3", modules=["M3"], depends_on=["S1"]),
              dict(id="S4", modules=["M4"], depends_on=["S2", "S3"])]
    design = dict(modules=[dict(id=f"M{i}") for i in range(1, 5)],
                  tests=[dict(id="T1", test_name="base", depends_on=["M1"]),
                         dict(id="T2", test_name="audio", depends_on=["M1", "M2"]),
                         dict(id="T3", test_name="mix", depends_on=["M2", "M3"])])

    def assigned(s, fixes=()):
        o = dict(design=design, slices=slices, active_slice=s["id"], fixes=fixes)
        for stage in ("tests", "build"):
            prompt = oneshot_build.scoped_turn(stage, o, "retry", dict(oneshot=o))
            assert f"Current slice {s['id']}" in prompt and str(s["modules"]) in prompt
        part, _ = oneshot_slice.part(dict(oneshot=o))
        tests = {t["id"] for t in part.get("tests", [])}
        assert tests == oneshot_slice.owns(o) & {"T1", "T2", "T3"}
        return tests

    assert list(map(assigned, slices)) == [{"T1"}, {"T2"}, set(), {"T3"}]
    fix = dict(slices[0], id="F1", slice="S1", resume_slice="S2")
    assert assigned(fix, [fix]) == {"T1"}
    slices[0]["cases"] = [["contract", "audio[0]", "test.rs"]]
    assert assigned(fix, [fix]) == {"T1", "T2"}
    assert list(map(assigned, slices)) == [{"T1", "T2"}, set(), set(), {"T3"}]
    raw = dict(oneshot=dict(design=design, slices=slices))
    oneshot_build.check_design(raw, design)
    check = dict(slice="S1", allocation=oneshot_build.allocation(design, slices), failed=["T2"])
    design["modules"][1]["name"] = "audio_worker"
    check["future_modules"] = preflight.future_modules(dict(**raw["oneshot"], active_slice="S1"))
    assert "S2" in preflight.redirect(check, {"target": "audio_worker.render"})
    assert not preflight.redirect(check, {"target": "M1"})
    assert preflight.redirect(check, {"target": "T2", "scope": "plan"})
    assert preflight.problem(raw, dict(changes=[dict(id="T2", after="change input")]), check)
    with pytest.raises(ValueError, match="T3"):
        oneshot_build.check_design(dict(oneshot=dict(slices=slices[:3])), design)


def test_preflight_distinguishes_pinned_measurement_from_a_pass_or_future_assignment(sliced, monkeypatch):
    from main import oneshot_preflight as preflight
    from test_oneshot_build import Turn

    pin = ["suite", "compare", "tests.py"]
    binding = dict(episode="compare_runs", classname=pin[0], file=pin[2])
    design = dict(modules=[dict(id="M1"), dict(id="M2")], tests=[
        dict(id="T1", test_name="compare", depends_on=["M1", "M2"], after_measure=binding),
        dict(id="T2", test_name="future", depends_on=["M2"])])
    rows = [dict(id="S1", modules=["M1"], cases=[pin], stage="build", tests_head="pin", runner="run"),
            dict(id="S2", modules=["M2"], depends_on=["S1"])]
    current = oneshot_spec.lane_view(dict(oneshot=dict(design=design, slices=rows)), "S1")
    monkeypatch.setattr(oneshot_build, "pinned", lambda *a: "")
    monkeypatch.setattr(oneshot_build.provision, "requested", lambda *a: None)
    monkeypatch.setattr(oneshot_measure_plan, "planned", lambda *a: {})
    monkeypatch.setattr(oneshot_build, "junit", lambda *a, **kw: [(*pin, "skipped")])
    check = oneshot_build.probe(sliced.tree, Turn(), current)
    assert check["allocation"]["S2"] == ["T1", "T2"]
    assert check["failed"] == [] and check["after_measure"] == {"T1": "compare_runs"}
    assert check["passed"] == [] and check["serve_check"] == "not_run"
    assert "실측 후 검사 T1" in preflight.summary(check)
    assert "compare_runs" in preflight.redirect(check, {"target": "T1"})
    assert "outside this slice" in preflight.redirect(check, {"target": "T1 T2"})
    assert "another slice" in preflight.problem(current, {"changes": [{"id": "T1"}]}, check)
    monkeypatch.setattr(oneshot_build, "junit", lambda *a, **kw: [])
    failed = oneshot_build.probe(sliced.tree, Turn(), current)
    assert failed["failed"] == ["T1"] and not preflight.redirect(failed, {"target": "T1"})


def test_check_design_preserves_unchanged_active_slice_tests_and_rejects_new_violations():
    import copy

    slices = [
        dict(id="S1", modules=["M1"], tests=[], depends_on=[]),
        dict(id="S2", modules=["M2"], tests=["T1"], depends_on=["S1"]),
        dict(id="S3", modules=["M3"], tests=[], depends_on=["S2"]),
        dict(id="S4", modules=["M4"], tests=[], depends_on=["S3"]),
    ]
    design = dict(
        modules=[dict(id=f"M{n}", depends_on=[], calls=[]) for n in range(1, 5)],
        tests=[dict(id="T1", test_name="test_early_legacy", depends_on=["M2", "M3"], then="old")],
    )
    spec = dict(oneshot=dict(design=design, slices=slices))

    # Historical early placement on an active slice stays accepted when unchanged...
    oneshot_build.check_design(spec, copy.deepcopy(design))

    # ...including text-only edits that do not change module dependencies or placement.
    text_edited = copy.deepcopy(design)
    text_edited["tests"][0]["then"] = "updated assertion"
    oneshot_build.check_design(spec, text_edited)

    # Adding an unready module to an existing test is rejected.
    more_deps = copy.deepcopy(design)
    more_deps["tests"][0]["depends_on"] = ["M2", "M3", "M4"]
    with pytest.raises(ValueError, match="T1"):
        oneshot_build.check_design(spec, more_deps)

    # Adding a brand-new test that cannot be placed on a ready slice is rejected.
    new_test = copy.deepcopy(design)
    new_test["tests"].append(dict(id="T2", test_name="test_unready_new", depends_on=["M4", "M9"]))
    spec_with_s2_t2 = copy.deepcopy(spec)
    spec_with_s2_t2["oneshot"]["slices"][1]["tests"].append("T2")
    new_test["tests"][-1]["depends_on"] = ["M2", "M4"]
    with pytest.raises(ValueError, match="T2"):
        oneshot_build.check_design(spec_with_s2_t2, new_test)

    # Fresh S3/R1 design without saved active slices still rejects early T1 placement.
    with pytest.raises(ValueError, match="T1"):
        oneshot_build.check_design(dict(oneshot=dict(slices=slices)), design)


def test_core_slice_projects_only_explicit_and_uncovered_measure_calls():
    module = dict(id="M1", depends_on=["R1", "R2"], calls=[])
    design = dict(modules=[module], assumptions=[dict(id="A1", depends_on=["R1"])],
                  outside=[dict(id=x, depends_on=[r, "A1"]) for x, r in
                           [("X1", "R1"), ("X2", "R2"), ("X3", "R1"), ("X4", "R2"), ("X5", "R3")]],
                  tests=[dict(id="T1", depends_on=["M1", "X2"]), dict(id="T2", depends_on=["M1", "X5"])])
    lane = dict(id="S1", modules=["M1"], tests=["T1"], requirements=["R1", "R2"], verify={"measure": ["R1", "R2"]})
    run = dict(design=design, active_slice="S1", slices=[lane])
    raw = dict(oneshot=run, requirements=[dict(id=r) for r in ["R1", "R2", "R3"]])
    part, _ = oneshot_slice.part(raw)
    assert [x["id"] for x in part["outside"]] == ["X1", "X2", "X3"]
    # A module call already covers R1. The explicit test still reaches X2 even without measuring R2.
    module["calls"] = ["X1"]
    lane["verify"]["measure"] = ["R1"]
    assert oneshot_slice.owns(run) == {"M1", "R1", "R2", "A1", "T1", "X1", "X2"}


def test_manual_stage_results_and_interrupted_runs_stay_in_the_active_slice(sliced, monkeypatch):
    run = dict(n=1, head=sliced.base, status="passed", mode="auto")
    evaluation = dict(id="score", head=sliced.base, n=1, status="passed")
    save_slice("budget", "S1", stage="measure", built_head=sliced.base, measures=[run], pre_measures=[evaluation])
    plan = dict(inputs=[], chapters=[dict(id="parse", stage_command="parse {out}")])
    monkeypatch.setattr(oneshot_measure, "planned", lambda *args: plan)
    monkeypatch.setattr(oneshot_spec, "view", lambda spec: spec)

    def finish(repo, spec, plan, chapter_id):
        assert oneshot_slice.lane() == "S1"
        test = dict(n=2, head=sliced.base, chapter_id=chapter_id, manual=True, status="episodes")
        store = oneshot_spec.store(repo)
        oneshot_measure.result(repo, store, test)
        store.put(cut_measures=[dict(n=2, head=sliced.base, ts=1)])

    monkeypatch.setattr(oneshot_measure, "launch", finish)
    oneshot_chapters.test_stage("budget", oneshot_chapters.Stage(head=sliced.base, chapter_id="parse"))
    raw = oneshot_spec.raw("budget")
    first, second = (oneshot_slice.view(raw, sid) for sid in ("S1", "S2"))
    assert first["measures"] == [run] and first["stage_tests"][0]["stage_passed"] and first["cut_measures"]
    assert first["pre_measures"] == [evaluation]
    for key in ("stage_tests", "cut_measures", "pre_measures"):
        assert not second[key] and key not in raw["oneshot"]


def test_ai_policy_is_shared_but_only_the_active_slice_retires_its_result(sliced, monkeypatch):
    from test_oneshot_build import free_port, measure_plan

    run = {"n": 1, "head": sliced.base, "status": "passed", "mode": "auto"}
    save_slice("budget", "S1", stage="measure", built_head=sliced.base, measures=[run], measure_fails=2)
    plan = measure_plan(free_port())
    plan["episodes"][0]["evaluation"] = {"target": "text"}
    monkeypatch.setattr(oneshot_measure, "planned", lambda tree, spec, head: oneshot_measure_plan.checked(plan, spec, tree))
    body = oneshot_measure.AiEvaluation(head=sliced.base, policy="on")
    view = oneshot_measure.ai_evaluation("budget", body)
    assert view["measure"]["plan"]["episodes"][0]["evaluation"]["gate"] == "ai"
    raw = oneshot_spec.raw("budget")
    active = oneshot_slice.find(raw, "S1")
    assert active["measures"][-1]["status"] == "stale" and active["measure_fails"] == 0
    assert not raw["oneshot"].get("measures") and "ai_eval" not in active
    assert oneshot_slice.view(raw, "S2")["ai_eval"] == "on"


def test_evaluation_reads_only_the_active_slices_smoke_and_listening_history(sliced, monkeypatch):
    from main import oneshot_episode_listen, oneshot_smoke
    from test_oneshot_build import free_port, measure_plan

    monkeypatch.setattr(oneshot, "WORK", sliced.repo / "new")
    raw = specs.load("budget", oneshot.BRANCH)
    raw["oneshot"]["stage"] = "build"
    plan = oneshot_measure_plan.checked(measure_plan(free_port()), raw, sliced.repo)
    monkeypatch.setattr(oneshot_measure, "input_plan", lambda _: ("head", plan))
    monkeypatch.setattr(oneshot_measure, "has", lambda *_: False)
    folder = oneshot.RUNS / "spec-budget-S1"
    root = folder / "smoke"
    cache = root / "total/0123456789abcdef"
    cache.mkdir(parents=True)
    (cache / oneshot_smoke.DONE).touch()
    monkeypatch.setitem(oneshot_smoke.LAST_KEYS, root, ("head", None, {"total": cache.name}))
    agent = folder / "measure-app/agent/smoke"
    (agent / "input").mkdir(parents=True)
    (agent / "input/input.json").write_text('{"url":"https://example.test/input"}', encoding="utf-8")
    (agent / "dub13.log").touch()
    stage, = oneshot_measure.shown(raw)["measure"]["smoke_status"]
    assert stage["cached"] and stage["verified"]
    assert oneshot_episode_listen.history(raw)["url"] == "https://example.test/input"
    raw["oneshot"]["active_slice"] = "S2"
    stage, = oneshot_measure.shown(raw)["measure"]["smoke_status"]
    assert not stage["cached"] and not stage["verified"]
    with pytest.raises(ValueError, match="dub13"):
        oneshot_episode_listen.history(raw)
    assert folder.is_dir() and not oneshot.WORK.exists()


def test_a_slices_deferred_contract_checks_are_its_own(sliced):
    from main import oneshot_contract, oneshot_measurement_evidence as evidence

    raw = specs.load("budget", oneshot.BRANCH)
    design = raw["oneshot"]["design"]
    after = {"classname": "test_budget", "file": "test_t.py", "episode": "total"}
    tests = [{**t, "after_measure": after} if t["id"] == "T2" else t for t in design["tests"]]
    with oneshot_slice.at(""):
        oneshot_spec.saved("budget", oneshot={"design": {**design, "tests": tests}})
    raw = specs.load("budget", oneshot.BRANCH)
    s1 = {**raw, "oneshot": oneshot_slice.view(raw, "S1")}["oneshot"]
    s2 = {**raw, "oneshot": {**raw["oneshot"], "active_slice": "S2"}}["oneshot"]
    assert oneshot_contract.deferred_of(s1) == {}   # T2 is the month list's test, not Slice 1's
    assert list(oneshot_contract.deferred_of(s2).values()) == ["total"]
    record = {"head": None, "tests_head": None, "episodes": []}
    assert evidence.missing_evidence(s1, record) == ""
    assert "필요하다" in evidence.missing_evidence(s2, record)


def test_a_slice_lane_sees_its_own_worktree_and_a_merged_slice_never_claims_the_screen_tree(sliced):
    ns = sliced
    unlock_screen_lane(ns, 90)
    assert o()["stage"] == "split" and o()["active_slice"] == "S2"
    raw = specs.load("budget", oneshot.BRANCH)
    screen_tree = Path(spec()["worktree"])
    assert oneshot_slice.by_tree(raw, screen_tree) == {}   # S1 merged; the screen branch reuses its worktree path
    assert oneshot_build.lane_of(raw, screen_tree) == oneshot_slice.SCREEN
    m2 = mergeable(ns, "S2", 91)
    with oneshot_slice.at("S2"):
        seen = oneshot_spec.spec_of("budget")
    assert Path(seen["worktree"]) == m2.tree and m2.tree != screen_tree
    assert oneshot_build.lane_of(raw, m2.tree) == "S2"


def test_a_stopped_slice_resumes_its_gate_while_the_screen_lane_runs(sliced):
    ns = sliced
    unlock_screen_lane(ns, 92)
    assert o()["stage"] == "split" and o()["active_slice"] == "S2"
    m = mergeable(ns, "S2", 93)
    approved = {"n": 1, "head": m.head, "owner": {"approve": True, "note": "", "ts": 2.0}, "status": "passed"}
    save_slice("budget", "S2", measures=[approved], measure=approved)
    # A moved base stops the slice's auto-merge; the screen lane stays untouched.
    save_slice("budget", "S2", base="c" * 40)
    with oneshot_slice.at("S2"):
        oneshot_build.merge_worker("budget")
    stopped = oneshot_slice.find(spec(), "S2")
    assert stopped["status"] == "stopped" and stopped["stopped"]["reason"] == "merge"
    assert "기반" in stopped["stopped"]["detail"]
    assert o().get("stopped") is None and o()["stage"] == "split"   # a stopped slice never stops the screen lane
    # The base is back where `main` stands; `[재개]` runs the gate again from its first read and merges.
    main_now = git(ns.repo, "rev-parse", "main")
    save_slice("budget", "S2", base=main_now)
    oneshot_spec.resume("budget")
    thread = oneshot._workers.get("spec:budget:S2")
    assert thread is not None
    thread.join(60)
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "merged" and s2["merge"]["how"] == "auto"
    assert git(ns.repo, "rev-parse", "main") == m.head
    assert o()["stage"] == "split" and o()["active_slice"] == "S3"


def test_a_screen_stage_merges_new_main_and_refreshes_its_pins(sliced):
    ns = sliced
    m1 = unlock_screen_lane(ns, 97)
    tree = Path(spec()["worktree"])
    write(tree, "screen_only.py", "screen = True\n")
    git(tree, "add", "screen_only.py")
    git(tree, "commit", "-qm", "the screen lane's own commit")
    write(ns.repo, "main_only.py", "main = True\n")
    git(ns.repo, "add", "main_only.py")
    git(ns.repo, "commit", "-qm", "a later slice merged to main")
    main = git(ns.repo, "rev-parse", "main")
    assert oneshot_build.screen_sync("budget")
    screen, head = o()["screen"], git(tree, "rev-parse", "HEAD")
    assert screen["synced"] == main and screen["base"] == main and screen["head"] == head
    assert head != main   # a merge commit: the screen branch's own work is kept
    assert (tree / "main_only.py").is_file() and (tree / "screen_only.py").is_file()
    assert screen["pins"] == [{"slice": "S1", "commit": m1.head, "contract": ["test_s1.py"]}]
    assert screen["cases"] == []


def test_a_screen_stage_stops_with_the_conflicting_paths_when_main_does_not_merge(sliced):
    ns = sliced
    m1 = unlock_screen_lane(ns, 98)
    tree = Path(spec()["worktree"])
    write(tree, "shared.txt", "screen\n")
    git(tree, "add", "shared.txt")
    git(tree, "commit", "-qm", "screen change")
    screen_head = git(tree, "rev-parse", "HEAD")
    write(ns.repo, "shared.txt", "main\n")
    git(ns.repo, "add", "shared.txt")
    git(ns.repo, "commit", "-qm", "main change")
    assert not oneshot_build.screen_sync("budget")
    stopped = o()["stopped"]
    assert stopped["reason"] == "gate" and "충돌" in stopped["detail"] and "shared.txt" in stopped["detail"]
    assert git(tree, "rev-parse", "HEAD") == screen_head and not specs.dirty(tree)   # the merge is aborted
    assert o()["screen"]["synced"] == m1.head and o()["screen"]["head"] != screen_head
    assert o()["stage"] == "split"


def test_own_tree_accepts_the_recorded_screen_branch(sliced):
    ns = sliced
    unlock_screen_lane(ns, 99)
    tree = Path(spec()["worktree"])
    git(tree, "branch", "-m", "oneshot-initial-screen")
    with oneshot_slice.at(""):
        oneshot_spec.saved("budget", oneshot={"screen": {**o()["screen"], "branch": "oneshot-initial-screen"}})
    assert oneshot_spec.own_tree(spec()) == tree.resolve()
    stale = {**spec(), "oneshot": {**spec()["oneshot"], "screen": {**o()["screen"], "branch": "other"}}}
    assert oneshot_spec.own_tree(stale) is None


# -- Review Loop keeps its explicit merge and never sees slice pull requests ------------------------------

def test_review_loop_never_lists_or_takes_a_slice_pull_request(sliced):
    ns = sliced
    m = mergeable(ns, "S2", 81)
    runs = specs.listing("budget")
    assert oneshot_slice.loop_excluded(runs, 81, m.slice["branch"])
    assert oneshot_slice.loop_excluded(runs, 999, "oneshot-initial-s2")
    assert not oneshot_slice.loop_excluded(runs, 999, oneshot.BRANCH)   # Slice 1 / the screen lane's own branch
    with pytest.raises(HTTPException) as refused:
        loop.take(ns.repo, 81)
    assert refused.value.status_code == 409 and "조각" in refused.value.detail
    # `prs()` hides it: the slice PR is dropped, an ordinary pull request on the same repository is listed.
    ns.prs[82] = {"head": "1" * 40, "base": "main", "branch": "someone-elses-task", "draft": False}
    ns.prs[82]["url"] = "https://github.com/o/budget/pull/82"
    with patch.object(loop, "project", lambda: "budget"), patch.object(loop, "current_repo", lambda: ns.repo), \
            patch.object(loop, "unlinked", lambda repo, branch: None):
        listed = loop.prs()
    numbers = [r["number"] for r in listed["rows"]]
    assert 81 not in numbers and 82 in numbers
    # PR #75's invariant: the ordinary Review Loop merge is still the owner's click, never a setting. A PR on the
    # run's own `oneshot-initial` branch keeps the existing rule: hidden while unfinished, admitted once done.
    from main import oneshot_profile
    loop.store(auto_merge=True)
    assert loop.settings()["auto_merge"] is False and loop.DEFAULTS["auto_merge"] is False
    assert oneshot_profile.in_run({"oneshot": {"stage": "split", "pr": {"number": 83}}})
    assert not oneshot_profile.in_run({"oneshot": {"stage": "done", "pr": {"number": 83}}})


# -- Review round 1 regressions and isolated HTTP API evidence (F1-F9) ----------------------------------

def _squash_merge_slice1(ns, contract_file: str = "test_s1.py", contract_text: str = "def test_one(): pass\n"):
    """Real squash merge of S1 into `main` so `design_head` and `tests_head` are NOT ancestors of `main`."""

    tree = Path(spec()["worktree"])
    write(tree, "docs/design/backend.md", "# design\n")
    git(tree, "add", "docs/design/backend.md")
    git(tree, "commit", "-qm", "record design")
    design_head = git(tree, "rev-parse", "HEAD")
    with oneshot_slice.at(""):
        oneshot_spec.saved("budget", oneshot={"design_head": design_head})
    write(tree, "app_s1.py", "VALUE = 1\n")
    write(tree, contract_file, contract_text)
    git(tree, "add", "app_s1.py", contract_file)
    git(tree, "commit", "-qm", "S1 work")
    head1 = git(tree, "rev-parse", "HEAD")
    subprocess.run(["git", "merge", "--squash", head1], cwd=ns.repo, check=True, capture_output=True)
    git(ns.repo, "commit", "-qm", "squash S1")
    squash = git(ns.repo, "rev-parse", "main")
    git(ns.repo, "push", "-q", "origin", "main")
    assert subprocess.run(["git", "merge-base", "--is-ancestor", design_head, squash], cwd=ns.repo).returncode != 0
    assert subprocess.run(["git", "merge-base", "--is-ancestor", head1, squash], cwd=ns.repo).returncode != 0
    save_slice("budget", "S1", stage="review", working=None, head=head1, tests_head=head1,
               contract=[contract_file], cases=[["tests", "test_one", contract_file]],
               gate={"command": "pytest", "head": head1, "passed": True, "at": 1.0},
               smoke={"head": head1, "stages": []}, regression={"head": head1, "ok": True, "cases": 0},
               pr={"number": 111, "url": "https://github.com/o/budget/pull/111", "branch": oneshot.BRANCH,
                   "base": "main", "head": head1},
               review={"verdict": "approve", "head": head1, "findings": []})
    ns.prs[111] = {"head": head1, "base": "main", "branch": oneshot.BRANCH, "draft": False,
                   "state": "MERGED", "merge": squash}
    with patch.object(oneshot_spec, "start", lambda *a, **k: None):
        with oneshot_slice.at("S1"):
            oneshot_build.merge_worker("budget")
    return SimpleNamespace(design_head=design_head, tests_head=head1, squash=squash)


def test_slice_worktree_owner_resolves_for_later_slices(sliced):
    ns = sliced
    assert oneshot_build.cut_slice("budget", specs.load("budget", oneshot.BRANCH), "S2") == ""
    s2 = oneshot_slice.find(spec(), "S2")
    s2_tree = Path(s2["worktree"])
    found = specs.owner(s2_tree)
    assert found is not None and found["repo"] == "budget" and found["id"] == oneshot.BRANCH
    unrelated = s2_tree.parent / "unrelated-worktree"
    unrelated.mkdir(exist_ok=True)
    assert specs.owner(unrelated) is None
    assert ns.repo.is_dir()


def test_tested_on_later_slice_after_real_squash_merge_uses_slice_base(sliced):
    ns = sliced
    _squash_merge_slice1(ns, "test_s1.py", "def test_spending_adds_to_the_total(): assert True\n")
    s2 = oneshot_slice.find(spec(), "S2")
    s2_tree = Path(s2["worktree"])
    assert s2["slice_base"] == git(ns.repo, "rev-parse", "main")
    write(s2_tree, "test_s2.py", "def test_a_month_lists_its_spendings(): assert False\n")
    run = SimpleNamespace(halt=threading.Event(), notes=[], turn="t1", put=lambda e: None,
                          chat=SimpleNamespace(id="c", parent_id=None))
    runner = fenced("oneshot-runner", {"command": "pytest --junitxml={report}", "contract": ["test_s2.py"], "config": []})
    failing = [("test_s2", "test_a_month_lists_its_spendings", "test_s2.py", "failed")]
    with oneshot_slice.at("S2"), \
            patch.object(oneshot_build, "junit", lambda *a, **k: failing), \
            patch.object(oneshot_build.oneshot_owner_data, "read", lambda repo: ""):
        why = oneshot_build.tested(s2_tree, run, oneshot_spec.spec_of("budget"), "wrote tests\n" + runner)
    assert why == "", why
    s2_after = oneshot_slice.find(spec(), "S2")
    assert s2_after["tests_head"] and s2_after["contract"] == ["test_s2.py"]
    assert s2_after["stage"] == "build"
    # S1's file stays intact on main/S2 and was never treated as part of S2's diff.
    committed = git(s2_tree, "show", "--name-only", "--format=", s2_after["tests_head"]).splitlines()
    assert "app_s1.py" not in committed and "test_s2.py" in committed

    # A retell committing a newer design_head on S2 itself becomes the anchor instead of slice_base.
    write(s2_tree, "docs/design/backend.md", "# updated on S2\n")
    git(s2_tree, "add", "docs/design/backend.md")
    git(s2_tree, "commit", "-qm", "retell design on S2")
    retold_head = git(s2_tree, "rev-parse", "HEAD")
    with oneshot_slice.at("S2"):
        oneshot_spec.saved("budget", oneshot={"design_head": retold_head})
        with patch.object(oneshot_build, "junit", lambda *a, **k: [("test_s2", "test_a_month_lists_its_spendings",
                                                                    "test_s2.py", "passed")]), \
                patch.object(oneshot_build.oneshot_owner_data, "read", lambda repo: ""):
            why = oneshot_build.tested(s2_tree, run, oneshot_spec.spec_of("budget"), "updated\n" + runner)
    assert why == "", why


def test_reconcile_skips_live_merge_worker_and_never_reverts_or_double_lands(sliced):
    ns = sliced
    m = mergeable(ns, "S2", 121)
    save_slice("budget", "S2", stage="merging", working="merge")

    # (a) Live merge worker registered: reconcile skips it without calling `_gh_view` or altering status.
    gate_ev, release_ev = threading.Event(), threading.Event()

    def fake_worker():
        gate_ev.set()
        release_ev.wait(5)

    worker = threading.Thread(target=fake_worker, daemon=True)
    worker.start()
    assert gate_ev.wait(5)
    oneshot._workers["spec:budget:S2"] = worker
    try:
        with patch.object(oneshot_build, "_gh_view", side_effect=AssertionError("must not query live worker")):
            oneshot_build.reconcile("budget")
    finally:
        release_ev.set()
        worker.join(5)
        oneshot._workers.pop("spec:budget:S2", None)
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["stage"] == "merging" and s2["working"] == "merge" and not s2.get("stopped")

    # (b) Stale OPEN read racing with merge landing: once locked, `_settle_slice` sees `merge` and keeps it.
    entered, proceed = threading.Event(), threading.Event()
    real_gh_view = oneshot_build._gh_view

    def racing_view(path, n, fields):
        if n == 121 and not entered.is_set():
            entered.set()
            # The competing landing fetches and cleans up a real worktree before releasing this read.
            assert proceed.wait(120)
            return {"state": "OPEN", "mergeCommit": None}
        return real_gh_view(path, n, fields)

    reconciler = threading.Thread(target=oneshot_build.reconcile, args=("budget",), daemon=True)
    with patch.object(oneshot_build, "_gh_view", racing_view), \
            patch.object(oneshot_spec, "start", lambda *a, **k: None):
        reconciler.start()
        assert entered.wait(5)
        with oneshot_slice.at("S2"):
            assert oneshot_build._landed("budget", oneshot_slice.find(spec(), "S2"), m.head, "auto", m.slice["pr"])
        proceed.set()
        reconciler.join(5)
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["status"] == "merged" and s2["stage"] == "merged" and s2["merge"]["commit"] == m.head

    # (c) Concurrent `_landed` calls land and clean up strictly once.
    m3 = mergeable(ns, "S3", 122)
    cleanups = []
    with patch.object(oneshot_build, "_cleanup", lambda *a: cleanups.append(a) or []), \
            patch.object(oneshot_build, "advance_slice", lambda repo: ""):
        results = []
        barrier = threading.Barrier(2)

        def call_land():
            barrier.wait(5)
            with oneshot_slice.at("S3"):
                results.append(oneshot_build._landed("budget", m3.slice, m3.head, "auto", m3.slice["pr"]))

        t1 = threading.Thread(target=call_land)
        t2 = threading.Thread(target=call_land)
        t1.start()
        t2.start()
        t1.join(5)
        t2.join(5)
    assert sorted(results) == [False, True] and len(cleanups) == 1

    # (d) Crash recovery with no live worker: `working="merge"` and OPEN PR goes back to review/stopped.
    ns.prs[123] = {"head": m3.head, "base": "main", "branch": "oneshot-initial-s3", "draft": False, "state": "OPEN"}
    with oneshot_slice.at("S3"):
        oneshot_spec.saved("budget", oneshot={"merge": None, "stage": "review", "working": "merge",
                                              "pr": {**m3.slice["pr"], "number": 123}})
    oneshot_build.reconcile("budget")
    s3 = oneshot_slice.find(spec(), "S3")
    assert s3["stage"] == "review" and s3["status"] == "stopped" and s3["stopped"]["reason"] == "restart"
    assert s3.get("working") is None


def test_slice_store_and_turn_preserve_lane_across_threads(sliced):
    # (a) `slice_store.put` from a fresh thread writes only to S1, never the run record.
    err = []

    def beat():
        try:
            assert oneshot_slice.lane() == ""
            oneshot_spec.slice_store("budget", "S1").put(inflight={"role": "build", "turn": "tok-beat"})
        except BaseException as exc:  # noqa: BLE001
            err.append(exc)

    t = threading.Thread(target=beat)
    t.start()
    t.join(5)
    assert not err
    assert oneshot_slice.find(spec(), "S1")["inflight"]["turn"] == "tok-beat"
    assert not spec()["oneshot"].get("inflight")

    # (b) Screen store captured in SCREEN lane writes to run record even if called inside a slice lane.
    screen_store = oneshot_spec.store("budget")
    with oneshot_slice.at("S2"):
        screen_store.put(owner_note="screen-only")
    assert o().get("owner_note") == "screen-only"
    assert not oneshot_slice.find(spec(), "S2").get("owner_note")

    # (c) `Turn.finish` and `Turn.unsent` run on a fresh thread still clear/stop S1, not the run record.
    chat = SimpleNamespace(id="s1", settled=None)
    with oneshot_slice.at("S1"), patch.object(oneshot, "heartbeat", lambda *a, **k: None):
        turn = oneshot_build.Turn(chat, "budget", "build", False)
    try:
        save_slice("budget", "S1", stage="build", working="build", stopped=None,
                   inflight={"role": "build", "turn": turn.token, "codex": False, "sent": 1.0})
        turn.events.append({"kind": "error", "text": "boom"})
        closer = threading.Thread(target=turn.finish)
        closer.start()
        closer.join(5)
    finally:
        turn.ended.set()
    s1 = oneshot_slice.find(spec(), "S1")
    assert s1["inflight"] is None and s1["working"] is None and s1["stopped"] is not None
    assert "boom" in s1["stopped"]["detail"]
    assert not o().get("inflight") and not o().get("stopped")

    with oneshot_slice.at("S1"), patch.object(oneshot, "heartbeat", lambda *a, **k: None):
        turn2 = oneshot_build.Turn(SimpleNamespace(id="s2", settled=None), "budget", "build", False)
    try:
        save_slice("budget", "S1", inflight={"role": "build", "turn": turn2.token, "codex": False, "sent": 1.0})
        unsender = threading.Thread(target=turn2.unsent)
        unsender.start()
        unsender.join(5)
    finally:
        turn2.ended.set()
    assert oneshot_slice.find(spec(), "S1")["inflight"] is None
    assert not o().get("inflight")


def test_oneshot_pr_readied_uses_screen_pins_after_squash_merge(sliced):
    ns = sliced
    oneshot_spec.saved("budget", oneshot={"slices": o()["slices"][:1]})
    sq = _squash_merge_slice1(ns, "test_s1.py", "def test_one(): assert True\n")
    screen_tree = Path(spec()["worktree"])
    assert subprocess.run(["git", "merge-base", "--is-ancestor", sq.tests_head,
                           git(screen_tree, "rev-parse", "HEAD")], cwd=screen_tree).returncode != 0
    write(screen_tree, ".wiki/adapter.toml", '[slots]\ngate_cmd = "pytest"\n')
    write(screen_tree, "README.md", "# Budget\nRun pytest.\n")
    git(screen_tree, "add", ".wiki/adapter.toml", "README.md")
    git(screen_tree, "commit", "-qm", "adapter and readme")
    readme_head = git(screen_tree, "rev-parse", "HEAD")
    with oneshot_slice.at(oneshot_slice.SCREEN):
        oneshot_spec.saved("budget", done=["pytest"], oneshot={
            "stage": "pr", "front_built_head": sq.squash,
            "screen": {**o()["screen"], "gate": "pytest", "head": readme_head}})
    run = SimpleNamespace(halt=threading.Event(), notes=[], turn="pr1", put=lambda e: None,
                          chat=SimpleNamespace(id="c", parent_id=None))
    report = fenced("done-report", [{"item": "pytest", "pass": True, "evidence": "ok"}])
    verdict = {"ok": True, "head": readme_head, "tail": "1 passed"}
    with oneshot_slice.at(oneshot_slice.SCREEN), \
            patch.object(oneshot_pr, "kept_adapter", lambda *a, **k: {"slots": {"gate_cmd": "pytest"}}), \
            patch.object(oneshot_pr, "unapproved", lambda *a, **k: []), \
            patch.object(oneshot_build, "judged", lambda *a, **k: verdict), \
            patch.object(oneshot_build, "held", lambda *a, **k: ""), \
            patch.object(oneshot_build.oneshot_owner_data, "read", lambda repo: ""):
        assert oneshot_pr.readied(screen_tree, run, oneshot_spec.spec_of("budget"), report) == ""
        write(screen_tree, "test_s1.py", "def test_one(): assert False\n")
        why = oneshot_pr.readied(screen_tree, run, oneshot_spec.spec_of("budget"), report)
    assert "test_s1.py" in why


def test_slice_saves_never_evict_screen_look_masks(sliced):
    unlock_screen_lane(sliced, 131)
    with oneshot_slice.at(oneshot_slice.SCREEN):
        oneshot_spec.saved("budget", oneshot={"stage": "critique"})
    oneshot_front_build.MASKS["budget"] = (1, {"secret": "[N1]"})
    try:
        save_slice("budget", "S2", stage="build")
        assert oneshot_front_build.MASKS.get("budget") == (1, {"secret": "[N1]"})
        with oneshot_slice.at(oneshot_slice.SCREEN):
            oneshot_spec.saved("budget", oneshot={"stage": "build-front"})
        assert "budget" not in oneshot_front_build.MASKS
        oneshot_front_build.MASKS["budget"] = (2, {"secret": "[N2]"})
        with oneshot_slice.at(oneshot_slice.SCREEN):
            oneshot_spec.saved("budget", oneshot={"desktop_build": None})
        assert "budget" not in oneshot_front_build.MASKS
    finally:
        oneshot_front_build.MASKS.pop("budget", None)


def test_screen_sync_holds_worktree_lock_and_front_built_head_stages_skip_sync(sliced):
    ns = sliced
    m1 = unlock_screen_lane(ns, 141)
    tree = Path(spec()["worktree"])
    write(ns.repo, "main_only.py", "main = True\n")
    git(ns.repo, "add", "main_only.py")
    git(ns.repo, "commit", "-qm", "main advanced")
    release = work_hold(str(tree))
    real_sh = specs.sh
    git_calls = []

    def spy_sh(args, cwd=None, timeout=60, run=None):
        if args[:2] == ["git", "merge"]:
            git_calls.append(list(args))
        return real_sh(args, cwd, timeout, run)

    try:
        with patch.object(specs, "sh", spy_sh):
            assert not oneshot_build.screen_sync("budget")
    finally:
        release()
    assert not git_calls
    assert o()["stopped"]["reason"] == "block"
    assert o()["screen"]["synced"] == m1.head and not (tree / "main_only.py").exists()

    # `critique`, `phone_round`, and `owner_round` must not call `screen_sync` before checking `front_built_head`.
    seen = []
    with patch.object(oneshot_build, "screen_sync", side_effect=AssertionError("must not sync")), \
            patch.object(oneshot_review, "holding", lambda repo, what, body, passed, *a, **k: seen.append((what, passed))):
        oneshot_critique.critique("budget")
        oneshot_phone.phone_round("budget")
        oneshot_pc.owner_round("budget")
    assert seen == [("화면 비평", "front_built_head"), ("휴대폰 회차", "front_built_head"),
                    ("주인 화면 회차", "front_built_head")]


def work_hold(key: str):
    from main.query import _lock as work_lock, hold
    return hold(work._busy, work_lock, key, "busy", kind="turn")


def test_measure_plan_allows_omitted_or_null_episodes_for_measure_free_slice(sliced):
    from test_oneshot_build import measure_plan

    ns, raw = sliced, specs.load("budget", oneshot.BRANCH)
    base = {**measure_plan(8123), "metrics": [], "during": []}
    omitted = {k: v for k, v in base.items() if k != "episodes"}
    nulled = {**base, "episodes": None}
    omitted["chapters"] = [{"id": "smoke", "title": "Smoke", "smoke_stage": "total"}]
    checked = oneshot_measure_plan.checked(omitted, raw, ns.repo)
    assert checked["episodes"] == [] and checked["chapters"][0]["smoke_stage"] == "total"
    assert oneshot_measure_plan.checked(nulled, raw, ns.repo)["episodes"] == []
    with pytest.raises(ValueError, match="episodes"):
        oneshot_measure_plan.checked({**base, "episodes": [{"id": "e1", "what": "w", "metrics": [], "minutes": 1}]},
                                     raw, ns.repo)


def test_slice_http_api_routes_and_isolation(slice_checkout, world):  # noqa: F811
    app = FastAPI()
    for module in (oneshot_spec, oneshot_measure, oneshot_chapters, oneshot_review, loop):
        app.include_router(module.router)

    repo, origin, tree = slice_checkout
    specs.update("budget", oneshot.BRANCH, worktree=str(tree), workspace_mode="worktree", branch=oneshot.BRANCH)

    # (a) R1 HTTP validation: missing -> 400, non-bool StrictBool -> 422, false/true -> 200.
    at_r1(tree, slices=True)
    design = sheet.parsed(SLICE_PLAN)
    with TestClient(app) as client:
        source = client.get("/api/oneshot/spec/budget").json()["brief"]["source"]
        payload = {"source": source, "decisions": every_item(design)}
        assert client.post("/api/oneshot/spec/budget/r1", json=payload).status_code == 400
        for invalid in ("true", 1):
            assert client.post("/api/oneshot/spec/budget/r1", json={**payload, "slice_merge": invalid}).status_code == 422
        denied = client.post("/api/oneshot/spec/budget/r1", json={**payload, "slice_merge": False})
        assert denied.status_code == 200
        assert o()["slice_merge"]["auto_merge"] is False and "auto_merge" not in o()

        # Re-open R1 and approve with `slice_merge: true`.
        at_r1(tree, slices=True)
        source = client.get("/api/oneshot/spec/budget").json()["brief"]["source"]
        with patch.object(oneshot_build, "begin", lambda repo: save_slice(repo, "S1", working="tests")):
            approved = client.post("/api/oneshot/spec/budget/r1",
                                   json={"source": source, "decisions": every_item(design), "slice_merge": True})
        assert approved.status_code == 200
        accepted = approved.json()
        assert accepted["oneshot"]["auto_merge"]["run"] == o()["run"]
        assert (accepted["active_slice"], accepted["working"]) == ("S1", "tests")

        ns = SimpleNamespace(repo=repo, prs={})
        ns.remote = Remote(ns)
        from test_oneshot_build import measure_plan
        with patch.object(specs.channels, "repo_for", lambda name: repo), \
                patch.object(specs, "sh", ns.remote), \
                patch.object(oneshot_spec, "start", lambda *a, **k: None), \
                patch.object(oneshot_build, "begin", lambda repo: None), \
                patch.object(oneshot_measure, "launch", lambda repo, sp, pl, **kw: (
                    oneshot_spec.saved(repo, oneshot={"working": "measure"}), None)[1]), \
                patch.object(oneshot_measure, "commented", lambda *a, **k: ""), \
                patch.object(oneshot_review, "begin", lambda repo: None), \
                patch.object(loop, "project", lambda: "budget"), \
                patch.object(loop, "current_repo", lambda: repo), \
                patch.object(loop, "unlinked", lambda repo, branch: None):
            # GET reconciliation: the human merge on S1 starts only S2.
            s1_tree = Path(oneshot_slice.find(spec(), "S1")["worktree"])
            write(s1_tree, "api_s1.py", "ok = True\n")
            git(s1_tree, "add", "api_s1.py")
            git(s1_tree, "commit", "-qm", "S1 api")
            head1 = git(s1_tree, "rev-parse", "HEAD")
            git(s1_tree, "push", "-q", "origin", oneshot.BRANCH)
            git(repo, "merge", "--ff-only", head1)
            git(repo, "push", "-q", "origin", "main")
            save_slice("budget", "S1", stage="review", working=None, head=head1, tests_head=head1,
                       contract=["api_s1.py"], cases=[],
                       gate={"command": "pytest", "head": head1, "passed": True, "at": 1.0},
                       smoke={"head": head1, "stages": []}, regression={"head": head1, "ok": True, "cases": 0},
                       pr={"number": 201, "url": "https://github.com/o/budget/pull/201", "branch": oneshot.BRANCH,
                           "base": "main", "head": head1},
                       review={"verdict": "approve", "head": head1, "findings": []})
            ns.prs[201] = {"head": head1, "base": "main", "branch": oneshot.BRANCH, "draft": False,
                           "state": "MERGED", "merge": head1}
            assert git(origin, "rev-parse", f"refs/heads/{oneshot.BRANCH}") == head1
            view_resp = client.get("/api/oneshot/spec/budget")
            assert view_resp.status_code == 200
            assert not git(origin, "branch", "--list", oneshot.BRANCH)
            assert git(origin, "rev-parse", "main") == head1
            body = view_resp.json()
            assert body["stage"] == "tests" and body["oneshot"]["active_slice"] == "S2"
            assert not body["oneshot"].get("screen")
            assert body["active_slice"] == o()["active_slice"] == "S2" and not body["slice_stopped"]
            assert [s["status"] for s in body["oneshot"]["slices"]] == ["merged", "active", "queued"]
            assert body["oneshot"]["slices"][0]["pr"]["url"] == "https://github.com/o/budget/pull/201"
            assert oneshot_slice.find(spec(), "S1")["merge"]["how"] == "human"

            # POST /resume on a stopped slice resumes S2 without touching the screen lane.
            s2_tree = Path(oneshot_slice.find(spec(), "S2")["worktree"])
            from test_oneshot_measure import debugging
            plan = debugging(measure_plan(8123))
            plan["metrics"][0]["requirements"] = ["R2"]
            plan["chapters"] = [{"id": "sum", "title": "Sum", "episode": "total", "metrics": ["total_ok"],
                                 "owns": ["measure.py"], "artifacts": plan["chapters"][0]["artifacts"],
                                 "artifact": {"path": "result.txt", "kind": "text"}}]
            write(s2_tree, ".wiki/measure.json", json.dumps(plan))
            git(s2_tree, "add", ".wiki/measure.json")
            m2 = mergeable(ns, "S2", 202)
            save_slice("budget", "S2", stage="review", working=None,
                       stopped={"reason": "merge", "state": "review", "detail": "paused"})
            assert client.get("/api/oneshot/spec/budget").json()["slice_stopped"]
            gate_ev, release_ev = threading.Event(), threading.Event()

            def live_merge():
                gate_ev.set()
                release_ev.wait(5)

            with patch.object(oneshot_build, "merge_worker", lambda repo: live_merge()):
                resumed = client.post("/api/oneshot/spec/budget/resume", json={"confirm_ready": False})
                assert resumed.status_code == 200 and gate_ev.wait(5)
                try:
                    evaluation = resumed.json()["measure"]
                    assert evaluation["head"] == m2.head and evaluation["tracks"][0]["free_total"] == 1
                    # GET while live merge worker runs must not revert S2 to stopped.
                    during = client.get("/api/oneshot/spec/budget")
                    assert during.status_code == 200
                    assert not oneshot_slice.find(spec(), "S2").get("stopped")
                finally:
                    release_ev.set()
                    t = oneshot._workers.get("spec:budget:S2")
                    if t:
                        t.join(5)
                    oneshot._workers.pop("spec:budget:S2", None)

            # @in_lane measure endpoints act on S2's record, leaving run-level `measures` empty.
            measure_rec = {"n": 1, "head": m2.head, "folder": "m1", "status": "owner", "mode": "owner",
                           "clips": ["clip.mp4"], "owner": None, "episodes": []}
            clip_file = oneshot_spec.slice_store("budget", "S2").folder / "measure" / "m1" / "clips" / "clip.mp4"
            clip_file.parent.mkdir(parents=True, exist_ok=True)
            clip_file.write_bytes(b"mp4")
            save_slice("budget", "S2", stage="measure", working=None, stopped=None, built_head=m2.head,
                       measures=[measure_rec], measure=measure_rec)
            measurement = client.get("/api/oneshot/spec/budget").json()
            assert measurement["stage"] == "measure" and measurement["measure"]["head"] == m2.head
            assert measurement["measure"]["runs"][0]["n"] == 1
            given = client.post("/api/oneshot/spec/budget/measure/inputs/M1",
                                json={"value": "http://127.0.0.1:9999", "head": m2.head,
                                      "env": "BUDGET_URL", "kind": "text"})
            assert given.status_code == 200
            # The chapter routes must use S2's plan and evidence even though the screen lane is at split.
            write(clip_file.parents[1], "result.txt", "S2 result")
            chapters = "/api/oneshot/spec/budget/chapters"
            board = client.get(chapters, params={"run_n": 1})
            assert board.status_code == 200 and board.json()["head"] == m2.head
            assert board.json()["chapters"][0]["artifacts"][0]["name"] == "result.txt"
            artifact = client.get(chapters + "/1/sum/artifact/result.txt")
            assert artifact.status_code == 200 and artifact.text == "S2 result"
            focus = client.post(chapters + "/focus", json={"chapter_id": "sum", "source_run_n": 1,
                                                           "title": "Check sum", "symptom": "Missing value"})
            assert focus.status_code == 200
            case = chapters + "/focus/" + focus.json()["focus_cases"][0]["id"]
            updated = client.patch(case, json={"status": "passed"})
            assert updated.status_code == 200 and updated.json()["focus_cases"][0]["status"] == "passed"
            removed = client.delete(case)
            assert removed.status_code == 200 and removed.json()["focus_cases"] == []
            pin = client.post(chapters + "/pin-cause", json={"run_n": 1, "chapter_id": "sum"})
            assert pin.status_code == 200 and pin.json()["pinned_cause"] == "sum"
            deleted = client.delete("/api/oneshot/spec/budget/measure/inputs/M1",
                                    params={"head": m2.head, "env": "BUDGET_URL", "kind": "text"})
            assert deleted.status_code == 200
            assert client.post("/api/oneshot/spec/budget/measure/inputs/M1",
                               json={"value": "http://127.0.0.1:9999", "head": m2.head,
                                     "env": "BUDGET_URL", "kind": "text"}).status_code == 200
            save_slice("budget", "S2", measures=[], measure=None)
            assert client.post("/api/oneshot/spec/budget/measure/start",
                               json={"head": "0" * 40, "n": 0}).status_code == 409
            assert client.post("/api/oneshot/spec/budget/measure/start",
                               json={"head": m2.head, "n": 0}).status_code == 200
            assert oneshot_slice.find(spec(), "S2")["working"] == "measure"
            assert not o().get("working")
            assert client.post("/api/oneshot/spec/budget/measure/stop").status_code == 200
            save_slice("budget", "S2", stage="measure", working=None, stopped=None,
                       measures=[measure_rec], measure=measure_rec)
            clip_resp = client.get("/api/oneshot/spec/budget/measure/1/clips/clip.mp4")
            assert clip_resp.status_code == 200 and clip_resp.content == b"mp4"
            decided = client.post("/api/oneshot/spec/budget/measure/decide",
                                  json={"head": m2.head, "n": 1, "approve": True, "note": ""})
            assert decided.status_code == 200
            assert oneshot_slice.find(spec(), "S2")["measures"][-1]["owner"]["approve"] is True
            assert not o().get("measures")

            # POST /conflict acts in S2's slice lane without writing run-level rulings/conflicts.
            save_slice("budget", "S2", stage="conflict", working=None, stopped=None,
                       reviews=[{"head": m2.head, "verdict": "refuse", "findings": []}],
                       conflicts=[{"key": "c1", "area": "api"}])
            board = client.get("/api/oneshot/spec/budget").json()
            assert board["stage"] == "conflict" and board["oneshot"]["conflicts"][0]["key"] == "c1"
            ruled = client.post("/api/oneshot/spec/budget/conflict",
                                json={"head": board["oneshot"]["reviews"][-1]["head"],
                                      "rulings": {"c1": {"keep": "build", "note": ""}}})
            assert ruled.status_code == 200
            assert oneshot_slice.find(spec(), "S2")["rulings"]["c1"]["keep"] == "build"
            assert not o().get("rulings")

            # GET /api/prs and POST /api/loops exclude slice PR 202 and keep ordinary PR 203.
            ns.prs[203] = {"head": "1" * 40, "base": "main", "branch": "other-task", "draft": False,
                           "url": "https://github.com/o/budget/pull/203"}
            listed = client.get("/api/prs")
            assert listed.status_code == 200
            nums = [r["number"] for r in listed.json()["rows"]]
            assert 202 not in nums and 203 in nums
            taken = client.post("/api/loops", json={"prs": [202]})
            assert taken.status_code == 200 and "조각" in taken.json()["results"][0]["error"]
            assert loop.settings()["auto_merge"] is False
