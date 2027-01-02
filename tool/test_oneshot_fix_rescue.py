"""Step 26c. Real Git with an isolated bare remote, HTTP routes and a local GitHub stand-in."""

import atexit
import copy
import json
import shutil
import tempfile
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from common import worktree_home
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import (oneshot, oneshot_build as build, oneshot_contract, oneshot_fix, oneshot_measure, oneshot_pins,
                  oneshot_publish, oneshot_rescue, oneshot_research, oneshot_review, oneshot_slice, oneshot_spec, oneshot_stuck,
                  oneshot_switch, oneshot_tell, specs, work)
from oneshot_fixtures import git, o, spec, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_build import Turn, measure_plan, report, told
from test_oneshot_front_build import FEATURES, FREQUENCY, FRONT
from test_oneshot_slice import Remote, _squash_merge_slice1, save_slice, slice_checkout, sliced  # noqa: F401
from test_oneshot_switch import AFTER, BEFORE, logins  # noqa: F401
from test_oneshot_worktree_env import sent_build

REPO = "budget"
API = "/api/oneshot/spec/budget"
RESCUE = API + "/rescue"


def commit(path, message):
    git(path, "add", "-A")
    git(path, "commit", "-qm", message)
    return git(path, "rev-parse", "HEAD")


def active():
    return oneshot_slice.current(spec())


@pytest.fixture
def project(sliced, monkeypatch):  # noqa: F811
    ns = sliced
    remote = ns.remote
    gh = remote.gh

    def github(args, tree):
        if args[2] in ("comment", "close"):
            assert args[3] == "1" and "--delete-branch" not in args
            if args[2] == "close" and ns.prs[1].get("close_error"):
                return remote.failed(args, "close refused")
            return remote.ok(args)
        if args[2] == "create":
            assert "--draft" in args and args[args.index("--base") + 1] == "main"
            branch = args[args.index("--head") + 1]
            number = len(ns.prs) + 200
            ns.prs[number] = {"branch": branch, "draft": True, "head": git(ns.repo, "rev-parse", f"origin/{branch}")}
            return remote.ok(args, f"https://github.com/o/budget/pull/{number}")
        if args[2] == "edit":
            return remote.ok(args)
        return gh(args, tree)

    monkeypatch.setattr(remote, "gh", github)
    ns.sent = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: ns.sent.append((oneshot_slice.lane(), stage)))
    monkeypatch.setattr(oneshot_spec, "handoff", lambda *args: None)
    app = FastAPI()
    for module in (oneshot_rescue, oneshot_spec, oneshot_tell, oneshot_measure, oneshot_switch, oneshot_stuck):
        app.include_router(module.router)
    with TestClient(app) as client:
        ns.client = client
        if ("base",) not in _TEMPLATES:
            _save_template(("base",), ns)
        yield ns


_TEMPLATES: dict[tuple, dict] = {}


def _replace_root(value, old_root: Path, new_root: Path):
    if isinstance(value, str):
        return (value
                .replace(str(old_root), str(new_root))
                .replace(old_root.as_posix(), new_root.as_posix()))
    if isinstance(value, list):
        return [_replace_root(item, old_root, new_root) for item in value]
    if isinstance(value, dict):
        return {_replace_root(k, old_root, new_root): _replace_root(v, old_root, new_root) for k, v in value.items()}
    return value


def _rewrite_file(path: Path, old_root: Path, new_root: Path) -> None:
    updated = _replace_root(path.read_text(encoding="utf-8"), old_root, new_root)
    path.chmod(0o666)
    path.unlink()
    path.write_text(updated, encoding="utf-8")


def _rewrite_git_links(root: Path, old_root: Path, new_root: Path) -> None:
    repo = root / REPO
    config = repo / ".git" / "config"
    old_origin, new_origin = (old_root / "origin.git").as_posix(), (new_root / "origin.git").as_posix()
    text = config.read_text(encoding="utf-8").replace(old_origin, new_origin)
    assert new_origin in text, "a push must never reach the template's origin"
    config.write_text(text, encoding="utf-8")
    worktrees_meta = repo / ".git" / "worktrees"
    if worktrees_meta.is_dir():
        for entry in worktrees_meta.iterdir():
            gitdir = entry / "gitdir"
            if gitdir.is_file():
                _rewrite_file(gitdir, old_root, new_root)
    wt_home = root / f"{REPO}-worktrees"
    if wt_home.is_dir():
        for wt in wt_home.iterdir():
            dot_git = wt / ".git"
            if dot_git.is_file():
                _rewrite_file(dot_git, old_root, new_root)


def _rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=lambda fn, p, _exc: (Path(p).chmod(0o700), fn(p)))


def _save_template(key: tuple, ns, *, extra=None) -> None:
    top = Path(tempfile.mkdtemp(prefix="rescue-tpl-"))
    atexit.register(_rmtree, top)
    src_root = ns.repo.parent
    for name in ("origin.git", REPO, f"{REPO}-worktrees"):
        src = src_root / name
        if src.exists():
            shutil.copytree(src, top / name)
    raw_src = specs.SPECS.parent / "oneshot" / f"spec-{REPO}"
    if raw_src.exists():
        shutil.copytree(raw_src, top / "raw-oneshot")
    spec_data = json.loads(specs.file_of(REPO, oneshot.BRANCH).read_text(encoding="utf-8"))
    _TEMPLATES[key] = {
        "top": top,
        "root": src_root,
        "base": ns.base,
        "prs": copy.deepcopy(ns.prs),
        "spec": spec_data,
        "has_raw": raw_src.exists(),
        "extra": extra,
    }


def _restore_template(key: tuple, ns, *, dst_root: Path | None = None, spec_dir: Path | None = None):
    tpl = _TEMPLATES[key]
    dst_root = dst_root or ns.repo.parent
    spec_dir = spec_dir or specs.SPECS
    for name in ("origin.git", REPO, f"{REPO}-worktrees"):
        dst = dst_root / name
        _rmtree(dst)
        src = tpl["top"] / name
        if src.exists():
            shutil.copytree(src, dst)
    _rewrite_git_links(dst_root, tpl["root"], dst_root)
    raw_dst = spec_dir.parent / "oneshot" / f"spec-{REPO}"
    _rmtree(raw_dst)
    if tpl["has_raw"]:
        shutil.copytree(tpl["top"] / "raw-oneshot", raw_dst)
        ns.history = {p: p.read_bytes() for p in raw_dst.rglob("*") if p.is_file()}
    restored_spec = _replace_root(copy.deepcopy(tpl["spec"]), tpl["root"], dst_root)
    specs.save(restored_spec)
    ns.base = tpl["base"]
    ns.prs.clear()
    ns.prs.update(copy.deepcopy(tpl["prs"]))
    if hasattr(ns, "remote") and hasattr(ns.remote, "calls"):
        ns.remote.calls.clear()
    return tpl["extra"]


def _ensure_template(key: tuple, ns, builder) -> None:
    if key in _TEMPLATES:
        return
    assert ("base",) in _TEMPLATES, "base template must be captured from a pristine project fixture"
    build_root = Path(tempfile.mkdtemp(prefix="rescue-build-"))
    try:
        build_specs = build_root / "specs"
        build_runs = build_root / "oneshot"
        build_repo = build_root / REPO
        build_origin = build_root / "origin.git"
        build_tree = build_root / f"{REPO}-worktrees" / oneshot.BRANCH
        build_ns = SimpleNamespace(repo=build_repo, origin=build_origin, tree=build_tree, base="", prs={})
        build_ns.remote = Remote(build_ns)
        with patch.object(specs, "SPECS", build_specs), \
             patch.object(specs.channels, "repo_for", lambda name: build_repo), \
             patch.object(oneshot, "RUNS", build_runs), \
             patch.object(specs, "sh", build_ns.remote):
            _restore_template(("base",), build_ns, dst_root=build_root, spec_dir=build_specs)
            extra = builder(build_ns)
            _save_template(key, build_ns, extra=extra)
    finally:
        _rmtree(build_root)


def _build_monolith(ns, adapter: str) -> None:
    tree = ns.tree
    original = spec()
    record = original["oneshot"]
    for k in ("slices", "auto_merge", "active_slice"):
        record.pop(k)
    design = record["design"]
    design.pop("slices")
    original["requirements"].append({"id": "R99", "text": "Shared prerequisite", "depends_on": []})
    original["requirements"][0].setdefault("depends_on", []).append("R99")
    tests, cases, paths = [], [], []
    for i in range(54):
        name, path = f"test_pipeline_{i}", f"tests/contract_{i}.rs"
        tests.append({**design["tests"][i % 3], "id": f"T{i + 1}", "test_name": name})
        cases.append([f"nextest::contract_{i}", name, "" if i % 4 else path])
        paths.append(path)
        write(tree, path, f"#[test]\nfn {name}() {{ assert!(true); }}\n")
    design["tests"] = tests
    write(tree, "docs/design/backend.md", oneshot_spec.sheet.sheet(original))
    write(tree, "docs/design/api.yaml", "approved")
    pins = commit(tree, "Pin all pipelines")
    for i in range(1, 4):
        write(tree, f"src/p{i}/worker.rs", f"// pipeline {i}\n")
    stages = [{"id": f"p{i}", "owns": [f"src/p{i}/**"]} for i in range(1, 4)]
    write(tree, ".gitignore", ".venv/\nnode_modules/\n")
    write(tree, ".wiki/adapter.toml", f'[slots]\n{adapter}\n\n[release]\nname = "kept"\n')
    write(tree, ".wiki/verification.toml", '[verification]\nmode = "auto"\n')
    write(tree, ".wiki/measure.json", json.dumps({"smoke": {"stages": stages}}))
    built = commit(tree, "Verified candidate")
    write(tree, "src/p1/worker.rs", "// later change\n")
    last = commit(tree, "Unverified change")
    git(tree, "push", "-qu", "origin", oneshot.BRANCH)
    ns.prs[1] = {"branch": oneshot.BRANCH, "head": last, "draft": True}
    record.update(stage="build", design_head=pins, tests_head=pins, built_head=built, cases=cases, contract=paths,
                  runner="cargo nextest run", gate="cargo nextest run", pr1={"number": 1, "head": last},
                  reviews=[{"round": 47, "head": built, "verdict": "refuse", "findings": []}],
                  measures=[{"n": 47, "head": built, "status": "passed", "owner": {"approve": True}}],
                  told=[{"text": "history"}], answers=[{"area": "earlier"}], rulings={"old": "keep"})
    original["escalations"] = [{"target": "T167"}]
    specs.save(original)
    raw = specs.SPECS.parent / "oneshot" / "spec-budget"
    for name in ("measure/47/report.json", "measure-app/data/ledger.json", "review-47.diff", "answer-design-1"):
        write(raw, name, f"retained {name}")


def monolith(ns, adapter='gate_cmd = "cargo nextest run"'):
    tpl_key = ("monolith", adapter)
    _ensure_template(tpl_key, ns, lambda build_ns: _build_monolith(build_ns, adapter))
    _restore_template(tpl_key, ns)
    return spec()


def test_stopped_slice_controls_use_the_displayed_worker(project, logins, monkeypatch):  # noqa: F811
    oneshot_spec.saved(REPO, oneshot={"models": BEFORE})
    monkeypatch.setattr(oneshot_switch, "logged_in", lambda who: False)
    save_slice(REPO, "S1", stage="build", stopped={"reason": "provider", "provider": "claude"})
    view = project.client.get(API).json()
    assert view["switchable"] and view["lost"]["provider"] == "claude"
    switched = project.client.post(API + "/models", json=AFTER)
    assert switched.status_code == 200, switched.text
    assert o()["models"] == AFTER and active()["stopped"]["reason"] == "provider"
    save_slice(REPO, "S1", stopped={"reason": "design_input", "review_key": "q", "detail": "Choose"})
    assert project.client.get(API).json()["design_review"] == "q"
    kept = project.client.post(API + "/design-review", json={"key": "q", "keep": True})
    assert kept.status_code == 200 and active()["stopped"]["reason"] == "result_kept"
    save_slice(REPO, "S1", stopped={"reason": "asked", "turn": "t1"})
    monkeypatch.setattr(oneshot_tell, "start", lambda store: None)
    answer = {"turn": "t1", "text": "yes", "asked": [{"question": "Include fees?", "answer": "yes"}]}
    assert project.client.post(API + "/tell", json=answer).status_code == 200
    assert active()["tell_pending"][0]["answers"] == "t1" and not o().get("tell_pending")


@oneshot_spec.on_displayed_lane
def control_lane(repo):
    return oneshot_slice.lane()


def test_stopped_fallback_yields_only_while_the_screen_is_open():
    stopped = {"id": "S1", "stage": "measure", "status": "stopped"}
    live = {"id": "F1", "stage": "conflict", "status": "review"}
    state = {"active_slice": "", "stage": "slices", "slices": [stopped], "fixes": [live]}
    run = {"oneshot": state}
    assert oneshot_spec.displayed_slice(run) == "S1"
    state["screen"] = {"head": "merged"}
    assert oneshot_spec.displayed_slice(run) == "S1"
    state["stage"] = "board"
    assert oneshot_spec.displayed_slice(run) == "F1"


@pytest.mark.parametrize("stage, working, status", [
    ("frontend", "frontend", "stopped"), ("board", None, "stopped"), ("r2", None, "measure"),
])
def test_open_screen_ignores_an_old_stopped_fix_in_detail_rail_and_controls(project, stage, working, status):
    write(oneshot.RUNS, "run.json", json.dumps({"spec": {"repo": REPO}}))
    run = spec()
    state = run["oneshot"]
    for row in state["slices"]:
        row.update(status="merged", stage="merged", worktree="")
    fix = {"id": "F3", "status": status, "stage": "measure", "working": None,
           "stopped": {"reason": "block", "detail": "old fix"}, "worktree": str(project.repo / "old-fix")}
    state.update(active_slice="", screen={"head": project.base, "branch": oneshot.BRANCH}, fixes=[fix],
                 stage=stage, working=working, stopped=None, features=FEATURES, frequency=FREQUENCY,
                 first_screen="오늘 쓴 돈을 적는다", front=FRONT if stage == "r2" else None)
    specs.save(run)
    detail = project.client.get(API).json()
    row, = project.client.get("/api/oneshot-specs").json()["specs"]
    for view in (detail, row):
        assert (view["stage"], view["working"], view["stopped"]) == (stage, working, None)
        assert view["active_slice"] == "" and view["slice_stopped"] is False
        assert view["waits"] is (working is None)
        assert view["worktree"] == str(project.tree)
        assert view["board"]["features"] == FEATURES
        if stage == "r2":
            assert FRONT["screens"][0]["purpose"] in view["front_sheet"]
    assert detail["oneshot"]["active_slice"] == ""
    assert control_lane(REPO) == oneshot_research._lane(REPO) == ""
    assert o()["fixes"] == [fix]


def test_active_lane_owns_detail_and_rail(project):
    """The same worker, stop or owner decision must reach both reads, even beside a screen."""
    write(oneshot.RUNS, "run.json", json.dumps({"spec": {"repo": REPO}}))
    for sid in ("S1", "F1"):
        if sid == "F1":
            _, _, main = prepare(project)
            with oneshot_slice.at(""):
                build.unlock_screen(REPO, spec(), main)
                oneshot_spec.saved(REPO, oneshot={"active_slice": "S2"})
            start_owner_fix(project)
            assert o()["screen"]
        tree = active()["worktree"]
        head = git(Path(tree), "rev-parse", "HEAD")
        for stage, working, reason in [
            ("tests", "tests", ""), ("build", "build", ""), ("review", "review", ""),
            ("build", None, "maintenance"), ("build", None, "asked"),
            ("measure", "measure", ""), ("measure", None, ""), ("measure", None, "block"), ("conflict", None, ""),
        ]:
            if sid == "F1" and stage not in ("measure", "conflict"):
                continue
            stopped = {"reason": reason, "detail": "waiting"} if reason else None
            live = {"role": "build", "turn": 1} if working == "build" else None
            save_slice(REPO, sid, stage=stage, working=working, stopped=stopped, inflight=live,
                       head=head, reviews=[{"head": head}], conflicts=[{"key": "sum"}])
            detail = project.client.get(API).json()
            row, = project.client.get("/api/oneshot-specs").json()["specs"]
            for view in (detail, row):
                assert (view["active_slice"], view["stage"], view["working"]) == (sid, stage, working)
                assert view["stopped"] == stopped
                assert view["waits"] == (not working and not stopped)
            assert detail["worktree"] == tree and detail["oneshot"].get("inflight") == live
            assert oneshot_spec.recorded(tree)
            if reason == "maintenance":
                assert detail["maintenance"]["can_resume"]
            if stage == "measure":
                assert (detail["measure"]["head"], control_lane(REPO), oneshot_research._lane(REPO)) == (head, sid, sid)
            if stage == "conflict":
                assert detail["oneshot"]["reviews"][-1]["head"] == head
                assert detail["oneshot"]["conflicts"] == [{"key": "sum"}]


def test_rescued_rewrite_uses_only_its_slice_and_repins_from_the_new_design(project, monkeypatch, tmp_path):
    ns = project
    legacy = monolith(ns)
    digest = ns.client.get(RESCUE).json()["digest"]
    assert ns.client.post(RESCUE, json={"digest": digest}).status_code == 200
    tree = Path(active()["worktree"])
    with oneshot_slice.at("S1"):
        current = oneshot_spec.spec_of(REPO)
        assert current["branch"] == active()["branch"] == "oneshot-initial-s1"
        assert oneshot_spec.own_tree(current) == tree.resolve()
        assert oneshot_spec.own_tree({**current, "worktree": str(ns.tree)}) is None
        with monkeypatch.context() as m:
            git(tmp_path, "init", "-q", "other")
            m.setattr(specs.channels, "repo_for", lambda _: tmp_path / "other")
            assert oneshot_spec.own_tree(current) is None
        git(tree, "switch", "--detach")
        assert oneshot_spec.own_tree(current) is None
        assert "`oneshot-initial-s1`" in oneshot_spec.wrong_tree(current)
        git(tree, "switch", active()["branch"])
        assert build._tested_anchor(tree, current, current["oneshot"]) == (ns.base, "")
        current["requirements"][0]["text"] += " changed"
        head = oneshot_spec.design_committed(REPO, "Revise the slice design", current)
        assert head and head == git(tree, "rev-parse", "HEAD")
        revised = oneshot_spec.saved(REPO, oneshot={"design_head": head})
        assert build._tested_anchor(tree, revised, revised["oneshot"]) == (head, "")
    assert git(ns.tree, "rev-parse", "HEAD") == legacy["oneshot"]["pr1"]["head"]
    with patch.object(oneshot_spec, "PIPELINE") as pipeline:
        assert ns.client.get(API).status_code == 200
        pipeline.ensure.assert_not_called()
        save_slice(REPO, "S1", stage="measure", built_head=head, gate={"head": head, "passed": True})
        assert ns.client.get(API).status_code == 200
        assert pipeline.ensure.call_args.args[1] == head


def test_rescue_preview_apply_preserves_history_and_isolates_pins(project):
    ns = project
    before = monolith(ns)
    legacy = before["oneshot"]
    url = API + "/rescue"
    first = ns.client.get(url).json()
    assert not first["blockers"], first
    assert "R99" in first["core"]["requirements"]
    assert first["checkpoint"] == legacy["built_head"] and first["reason"] == "built_head"
    oneshot_spec.saved(REPO, oneshot={"built_head": ""})
    measured = ns.client.get(url).json()
    assert measured["reason"] == "measure" and measured["checkpoint"] == legacy["built_head"]
    assert ns.client.post(url, json={"digest": first["digest"]}).status_code == 409
    oneshot_spec.saved(REPO, oneshot={"measures": []})
    assert ns.client.get(url).json()["checkpoint"] == legacy["tests_head"]
    specs.save(before)
    data = ns.client.post(url, json={"digest": first["digest"]})
    assert data.status_code == 200, data.text
    core = active()
    for view in (data.json(), ns.client.get(API).json()):
        assert view["working"] == "build" and view["worktree"] == core["worktree"]
        assert view["oneshot"]["reviews"] == [] and not view.get("measure", {}).get("runs")
    save_slice(REPO, "S1", stage="measure", working=None)
    measurement = ns.client.get(API).json()["measure"]
    assert measurement["head"] == core["head"] != legacy["built_head"]
    assert measurement["pr"] == core["pr"] and measurement["runs"] == []
    assert ns.client.post(url, json={"digest": first["digest"]}).status_code == 409
    check_history(ns, before)
    check_partitions(ns, legacy)
    check_handoff(ns, core, legacy)
    assert ns.sent == [("S1", "build")]
    release_core(ns, legacy)


def check_handoff(ns, core, legacy):
    assert core["measures"] == []
    assert o()["rescue"]["pr1_closed"] and o()["auto_merge"] == {
        "run": legacy["run"], "rescue": True, "at": o()["rescue"]["at"]}
    comment, close = ns.remote.calls[-2:]
    assert comment[2:4] == ["comment", "1"] and close[2:] == ["close", "1"]
    assert core["pr"]["url"] in comment[-1] and "oneshot-initial" in comment[-1] and "보존" in comment[-1]


def release_core(ns, legacy):
    core = active()
    sha, n = core["head"], core["pr"]["number"]
    write(ns.tree, "scratch.txt", "keep me")
    write(oneshot.RUNS, "run.json", json.dumps({"spec": {"repo": REPO}}))
    save_slice(REPO, "S1", stage="review", working=None, review={"head": sha, "verdict": "approve"})
    git(ns.repo, "merge", "--squash", sha)
    main = commit(ns.repo, "Accept core")
    git(ns.repo, "push", "-q", "origin", "main")
    ns.prs[n].update(state="MERGED", merge=main)
    status = ns.client.get(API).json()["oneshot"]
    assert not status.get("screen")
    assert git(ns.tree, "branch", "--show-current") == oneshot.BRANCH
    assert (ns.tree / "scratch.txt").read_text(encoding="utf-8") == "keep me"
    assert git(ns.tree, "rev-parse", "oneshot-initial") == legacy["pr1"]["head"]
    assert active()["id"] == "S2" and active()["stage"] == "tests" and active()["base"] == main
    assert active()["tests_head"] == "" and o()["slices"][0]["merge"]["how"] == "human"
    assert status["slices"][0]["status"] == "merged" and "merge" not in status["slices"][0]
    with oneshot_slice.at("S2"):
        current = oneshot_spec.spec_of(REPO)
        assert build._tested_anchor(Path(current["worktree"]), current, current["oneshot"]) == (main, "")
        with pytest.raises(ValueError, match="contract_0.rs"):
            build.check_assignment(current, {"contract": [*active()["contract"], "tests/contract_0.rs"], "config": []})
    screen = ns.tree.parent / "oneshot-initial-screen"
    with oneshot_slice.at(""):
        assert build.unlock_screen(REPO, spec(), main)
    assert o()["screen"]["branch"] == git(screen, "branch", "--show-current") == screen.name
    assert git(screen, "rev-parse", "HEAD") == main
    assert oneshot_spec.own_tree(spec()) == screen.resolve() and oneshot_spec.recorded(str(screen))
    assert specs.owner(screen)["id"] == oneshot.BRANCH


def check_history(ns, before):
    after, legacy = o(), before["oneshot"]
    assert after["pr1"] is None and after["rescue"]["monolith"]["pr1"] == legacy["pr1"]
    for key in ("reviews", "measures", "rulings", "answers", "told", "contract", "cases", "tests_head", "design"):
        assert after[key] == legacy[key]
    assert spec()["escalations"] == before["escalations"]
    assert {p: p.read_bytes() for p in ns.history} == ns.history
    assert git(ns.tree, "branch", "--show-current") == oneshot.BRANCH
    assert git(ns.tree, "rev-parse", "HEAD") == git(ns.repo, "rev-parse", "origin/oneshot-initial") == legacy["pr1"]["head"]


def check_partitions(ns, legacy):
    first, second, third = o()["slices"]
    tree = Path(first["worktree"])
    assert first["pr"]["branch"] == "oneshot-initial-s1" and ns.prs[first["pr"]["number"]]["draft"]
    assert git(tree, "rev-parse", "HEAD^") == ns.base
    assert first["head"] == first["tests_head"] == git(tree, "rev-parse", "HEAD")
    for name in (".gitignore", ".wiki/adapter.toml", ".wiki/verification.toml", ".wiki/measure.json"):
        assert git(tree, "rev-parse", f"HEAD:{name}") == git(ns.tree, "rev-parse", f"{legacy['built_head']}:{name}")
    assert git(tree, "show", "HEAD:src/p1/worker.rs") == "// pipeline 1"
    assert not (tree / "src/p2").exists()
    assert second["status"] == third["status"] == "queued"
    assert sorted(f for row in o()["slices"] for f in row["contract"]) == sorted(legacy["contract"])
    for row in o()["slices"]:
        lane = oneshot_spec.lane_view(spec(), row["id"])
        assert len(oneshot_contract.planned(lane)) == len(row["contract"]) == 18
        assert all((tree / p).exists() == (row == first) for p in row["contract"])
        assert oneshot_pins.pinning(lane["oneshot"]) == (row["tests_head"], row["contract"])
    assert oneshot_spec.lane_view(spec(), "S1")["oneshot"]["measures"] == []
    assert first["cases"] == legacy["cases"][::3]


def test_rescue_reconciles_missing_slot_in_the_single_checkpoint(project):
    ns = project
    legacy = monolith(ns, 'live_cmd = "keep"')["oneshot"]
    plan = ns.client.get(RESCUE).json()
    response = ns.client.post(RESCUE, json={"digest": plan["digest"]})
    assert response.status_code == 200, response.text
    first = active()
    tree = Path(first["worktree"])
    assert first["head"] == first["tests_head"] == git(tree, "rev-parse", "HEAD")
    assert git(tree, "rev-parse", "HEAD^") == ns.base
    assert tomllib.loads(git(tree, "show", "HEAD:.wiki/adapter.toml")) == {
        "slots": {"live_cmd": "keep", "gate_cmd": legacy["gate"]}, "release": {"name": "kept"}}
    assert "gate_cmd" not in git(ns.tree, "show", "HEAD:.wiki/adapter.toml")
    assert not git(tree, "status", "--porcelain")


def test_rescue_orders_core_and_follow_ups_by_calls(project):
    record = monolith(project)
    design = record["oneshot"]["design"]
    design["modules"] = [
        dict(id=f"M{i}", name=f"p{i}", depends_on=[f"R{min(i, 2)}"],
             calls=[f"M{i - 1}"] if i > 1 else []) for i in (3, 2, 1)]
    for test in design["tests"]:
        test["depends_on"] = [d.replace("P", "M") for d in test["depends_on"]]
    specs.save(record)
    url = API + "/rescue"
    plan = project.client.get(url).json()
    assert not plan["blockers"]
    assert plan["core"]["modules"] == ["M1"]
    assert [(r["modules"], r["depends_on"]) for r in plan["follow_ups"]] == [
        (["M2"], ["S1"]), (["M3"], ["S2"])]
    rows = [plan["core"], *plan["follow_ups"]]
    shuffled = {r["id"]: r for r in reversed(rows)}
    assert oneshot_rescue.ordered_slices(shuffled, design, record["requirements"]) == rows
    chosen = project.client.get(url, params={"core": ["M2", "M1"]}).json()
    assert not chosen["blockers"] and chosen["core"]["modules"] == ["M1", "M2"]
    assert project.client.get(url, params={"core": ["M2"]}).json()["blockers"]


def test_failed_checkpoint_rolls_back_and_allows_retry(project, monkeypatch):
    ns = project
    before = monolith(ns, 'gate_cmd = ""')
    url = API + "/rescue"
    digest = ns.client.get(url).json()["digest"]
    worktrees = git(ns.repo, "worktree", "list", "--porcelain")
    # Each retry must work on the very same checkout and preview as the failed attempt.
    for fault in ("checkout", "hash-object", "add", "commit", "adapter", "inventory", "save", "notification"):
        fail_checkpoint(ns, monkeypatch, fault, digest)
        assert git(ns.repo, "worktree", "list", "--porcelain") == worktrees, fault
        assert spec() == before and all(p.read_bytes() == content for p, content in ns.history.items()), fault
        retry = ns.client.get(url).json()
        assert not retry["blockers"] and retry["digest"] == digest, fault


def fail_checkpoint(ns, monkeypatch, fault, digest):
    original = oneshot_rescue.git
    provision_git = oneshot_rescue.provision.git

    def fail_adapter(tree, *args):
        result = provision_git(tree, *args)
        if args[0] == fault:
            raise ValueError(fault)
        return result

    def fail_git(tree, *args):
        if fault in args:
            raise ValueError(fault)
        if fault == "adapter" and args[0] == "commit":
            write(tree, ".wiki/adapter.toml", '[slots]\ngate_cmd = "unexpected"')
            original(tree, "add", ".wiki/adapter.toml")
        return original(tree, *args)

    def fail_save(*args, **kwargs):
        raise OSError(fault)

    with monkeypatch.context() as m:
        if fault in ("hash-object", "add"):
            m.setattr(oneshot_rescue.provision, "git", fail_adapter)
        else:
            m.setattr(oneshot_rescue, "git", fail_git)
        if fault == "inventory":
            m.setattr(specs, "dirty", lambda tree: tree.name == oneshot_rescue.BRANCH)
        if fault == "save":
            m.setattr(oneshot_spec, "saved", fail_save)
        if fault == "notification":
            m.setattr(specs, "publish", fail_save)
        reject(ns, digest, oneshot_rescue.BRANCH if fault in ("adapter", "inventory") else fault)


def test_rescue_rejects_missing_and_unmapped_without_consent(project):
    ns = project
    before = monolith(ns)
    url = API + "/rescue"
    digest = ns.client.get(url).json()["digest"]
    oneshot_spec.saved(REPO, oneshot={"tests_head": "a" * 40})
    reject(ns, digest, "a" * 40)
    old = before["oneshot"]
    oneshot_spec.saved(REPO, oneshot={"tests_head": old["tests_head"], "cases": old["cases"][:-1]})
    reject(ns, digest, "T54")
    cases = [*old["cases"][:-1], ["nextest", "test_unknown", ""]]
    oneshot_spec.saved(REPO, oneshot={"cases": cases})
    reject(ns, digest, "nextest::test_unknown")


def running(ns, monkeypatch, drift=""):
    path = str(ns.tree)
    release = build.hold(work._busy, build.work_lock, path, "busy", kind="turn")

    def finish():
        with oneshot._lock:
            if drift == "plan":
                oneshot_spec.saved(REPO, oneshot={"built_head": o()["tests_head"]})
            elif drift == "files":
                write(ns.tree, "notes.txt", "later")
            release()
        turn.finish()

    worker = threading.Thread(target=finish)
    turn = build.Turn(SimpleNamespace(id="chat", parent_id=None, stop=lambda halt: worker.start()), REPO, "build", False)
    monkeypatch.setitem(work._runs, path, turn)
    monkeypatch.setitem(oneshot._workers, f"spec:{REPO}", worker)
    oneshot_spec.saved(REPO, oneshot={"working": "build", "inflight": {"role": "build", "turn": turn.token, "sent": 1}})
    return turn, worker


@pytest.mark.parametrize("drift", ["plan", "files", ""])
def test_stop_and_apply_verifies_live_token_and_plan_after_release(project, monkeypatch, drift):
    ns = project
    monolith(ns)
    turn, worker = running(ns, monkeypatch, drift)
    if drift == "files":
        write(ns.tree, "notes.txt", "first")
    before = spec()
    plan = ns.client.get(RESCUE).json()
    assert spec() == before and not plan["blockers"] and plan["files"]
    assert plan["active_turn"] == {"running": True, "working": "build", "turn": turn.token,
                                  "can_stop": True, "pause_pending": False}
    assert plan["defaults"] == {"slice_merge": True, "close_pr1": True}
    body = {"digest": plan["digest"], "commit_dirty": drift == "files"}
    assert ns.client.post(RESCUE, json=body).status_code == 409
    body.update(mode="stop_and_apply", turn="stale")
    assert ns.client.post(RESCUE, json=body).status_code == 409 and not turn.halt.is_set()
    result = ns.client.post(RESCUE, json={**body, "turn": turn.token})
    assert turn.halt.is_set() and turn.over and not worker.is_alive()
    if drift:
        assert result.status_code == 409 and not o().get("slices") and not ns.remote.calls
    else:
        assert result.status_code == 200 and ns.sent == [("S1", "build")], result.text


def test_pause_after_turn_suppresses_followup_without_splitting(project, monkeypatch):
    ns = project
    monolith(ns)
    turn, worker = running(ns, monkeypatch)
    following = build.checked(ns.tree, turn, spec(), "Incomplete build")
    assert turn.checked and callable(following)
    for pending in (True, False, True):
        response = ns.client.post(RESCUE + "/pause", json={"pause": pending, "turn": turn.token})
        assert response.status_code == 200 and o()["pause_for_rescue"] is pending
    worker.start()
    worker.join(5)
    following()
    assert not ns.sent and not ns.remote.calls and not turn.halt.is_set()
    assert not o()["working"] and not o()["inflight"] and not o()["pause_for_rescue"]
    assert o()["stopped"]["reason"] == "rescue" and o()["spend"]["calls"] == 1


@pytest.mark.parametrize("failed", [False, True])
def test_rescue_while_review_worker_holds_tree_stays_in_backend(project, monkeypatch, failed):
    ns = project
    monolith(ns)
    head = git(ns.tree, "rev-parse", "HEAD")
    oneshot_spec.saved(REPO, oneshot={"stage": "review", "working": "review", "built_head": head})
    monkeypatch.setitem(oneshot._workers, f"spec:{REPO}", threading.current_thread())

    def reviewing(store, current, tree):
        plan = ns.client.get(RESCUE).json()
        assert plan["active_turn"]["running"] and not plan["active_turn"]["can_stop"]
        assert not plan["blockers"] and plan["files"]
        assert ns.client.post(RESCUE + "/pause", json={"pause": True}).status_code == 200
        if failed:
            store.stop("block", "Review unavailable")
            return None
        verdict = {"head": head, "verdict": "approve", "findings": []}
        return lambda: oneshot_review.decided(REPO, store, current, verdict)

    with patch.object(oneshot_spec, "handoff") as handoff:
        oneshot_review.holding(REPO, "review", reviewing)
        handoff.assert_not_called()
    assert o()["stage"] == "review" and not o()["working"] and not o()["pause_for_rescue"]
    if failed:
        assert o()["stopped"]["detail"] == "Review unavailable"
    else:
        assert o()["reviews"][-1]["head"] == head and o()["stopped"]["reason"] == "rescue"


def test_rescue_timeout_cannot_cut_a_busy_checkout(project, monkeypatch):
    ns = project
    monolith(ns)
    turn, worker = running(ns, monkeypatch)
    plan = ns.client.get(RESCUE).json()
    monkeypatch.setattr(oneshot_rescue, "STOP_TIMEOUT", 0)
    with patch.object(turn.chat, "stop"):
        response = ns.client.post(RESCUE, json={"digest": plan["digest"], "turn": turn.token, "mode": "stop_and_apply"})
    assert response.status_code == 409 and str(ns.tree) in work._busy
    assert not o().get("slices") and not ns.remote.calls
    worker.start()
    worker.join(5)


@pytest.mark.parametrize("stage", ["measure", "conflict"])
def test_rescue_resume_returns_to_owner_decision(project, stage):
    ns = project
    monolith(ns)
    oneshot_spec.saved(REPO, oneshot={"stage": stage, "working": "review" if stage == "conflict" else stage,
                                     "fix": None, "measures": [], "conflicts": [{"key": "sum", "area": "sum"}]})
    assert ns.client.post(RESCUE + "/pause", json={"pause": True}).status_code == 200
    store = oneshot_spec.store(REPO)
    assert oneshot_spec.pause_worker(store) and o()["stopped"]["reason"] == "rescue"
    result = ns.client.post(API + "/resume")
    assert result.status_code == 200, result.text
    oneshot_spec.idle(o(), stage)
    assert not result.json().get("stopped") and not ns.sent and not ns.remote.calls
    if stage == "measure":
        with patch.object(oneshot_measure, "measuring", return_value=(spec(), measure_plan(8123), "")), \
                patch.object(oneshot_measure, "launch", return_value=None) as launch:
            response = ns.client.post(API + "/measure/start", json={"head": o()["built_head"]})
            assert response.status_code == 200, response.text
            launch.assert_called_once()
    else:
        ns.client.app.include_router(oneshot_review.router)
        body = {"head": o()["reviews"][-1]["head"], "rulings": {"sum": {"keep": "build"}}}
        with patch.object(oneshot_review, "begin") as begin:
            response = ns.client.post(API + "/conflict", json=body)
            assert response.status_code == 200 and not o()["conflicts"], response.text
            begin.assert_called_once_with(REPO)


@pytest.mark.parametrize("working", ["research", "retell"])
def test_rescue_pause_at_worker_handoff_releases_without_sending(project, working, monkeypatch):
    ns = project
    monolith(ns)
    turn, worker = running(ns, monkeypatch)
    turn.checked = True
    research = {"state": "done", "rounds": [{"word": "repair"}],
                "auto": {"kind": "check", "stage": "tests", "why": "retry"}}
    oneshot_spec.saved(REPO, oneshot={"working": working, "research": research})
    assert ns.client.post(RESCUE + "/pause", json={"pause": True}).status_code == 200
    worker.start()
    worker.join(5)
    assert o()["working"] == working and o()["pause_for_rescue"]
    with patch.object(build, "send") as send, patch.object(oneshot_tell, "rewritten", return_value=("tests", "next")):
        if working == "retell":
            oneshot_tell.retell(REPO)
        else:
            build.oneshot_escalate.resumed(REPO)
        send.assert_not_called()
    assert o()["stopped"]["reason"] == "rescue" and not o()["working"] and not o()["pause_for_rescue"]
    assert str(ns.tree) not in work._busy


@pytest.mark.parametrize("live", [False, True])
def test_rescue_commit_requires_previewed_paths_and_contents(project, monkeypatch, live):
    ns = project
    monolith(ns)
    head = git(ns.tree, "rev-parse", "HEAD")
    body = {"commit_dirty": True}
    if live:
        turn, worker = running(ns, monkeypatch)
        body.update(mode="stop_and_apply", turn=turn.token)
    try:
        for name, content in [("notes.txt", "first"), ("notes.txt", "other"),
                              ("src/p1/worker.rs", "changed"), ("src/p1/worker.rs", "updated")]:
            plan = ns.client.get(RESCUE).json()
            write(ns.tree, name, content)
            result = ns.client.post(RESCUE, json={**body, "digest": plan["digest"]})
            assert result.status_code == 409 and not o().get("slices") and not ns.remote.calls
            assert git(ns.tree, "rev-parse", "HEAD") == head and not git(ns.tree, "diff", "--cached", "--name-only")
            assert not live or not turn.halt.is_set()
    finally:
        if live and not worker.ident:
            worker.start()
            worker.join(5)


@pytest.mark.parametrize("commit_dirty", [False, True])
def test_rescue_dirty_tree_is_separate_from_checkpoint(project, commit_dirty):
    ns = project
    before = monolith(ns)
    write(ns.tree, "untracked/input.txt", "local")
    plan = ns.client.get(RESCUE).json()
    assert not plan["blockers"] and plan["warnings"]["dirty"] == ["?? untracked/input.txt"]
    if not commit_dirty:
        write(ns.tree, "untracked/input.txt", "later")
    ns.prs[1]["close_error"] = True
    result = ns.client.post(RESCUE, json={"digest": plan["digest"], "commit_dirty": commit_dirty,
                                          "slice_merge": False, "close_pr1": commit_dirty})
    assert result.status_code == 200 and ns.sent == [("S1", "build")], result.text
    assert not o().get("auto_merge") and o()["slice_merge"]["auto_merge"] is False
    head = git(ns.tree, "rev-parse", "HEAD")
    assert head == o()["rescue"]["monolith"]["head"]
    assert (head != before["oneshot"]["pr1"]["head"]) == commit_dirty
    assert specs.dirty(ns.tree) != commit_dirty
    assert not (Path(active()["worktree"]) / "untracked/input.txt").exists()
    if commit_dirty:
        assert git(ns.tree, "show", "HEAD:untracked/input.txt") == "local"
        assert "close refused" in result.json()["oneshot"]["rescue"]["pr1_close_error"]
    else:
        assert (ns.tree / "untracked/input.txt").read_text(encoding="utf-8") == "later"
        assert not any(c[2] in ("comment", "close") for c in ns.remote.calls)


def test_rescue_config_shared_placement_and_smoke_paths(project):
    ns = project
    record = monolith(ns)
    legacy = record["oneshot"]
    config, shared = ".config/nextest.toml", "tests/contract_1.rs"
    write(ns.tree, config, "# runner")
    legacy["contract"].append(config)
    legacy["cases"][2][2] = shared
    legacy["tests_head"] = commit(ns.tree, "Pin the runner")
    write(ns.tree, ".wiki/measure.json", json.dumps({"smoke": {"stages": [
        {"id": "receive", "owns": ["src/p1/**"]}, {"id": "run_p2", "owns": ["src/p2/**", ".wiki/verification.toml"]}]}}))
    legacy["built_head"] = commit(ns.tree, "Name the smoke stages")
    specs.save(record)
    plan = ns.client.get(RESCUE).json()
    assert not plan["blockers"] and plan["modules"] == ["P1", "P2", "P3"]
    assert plan["placements"][config] == "S1" and plan["placements"][shared] == "S2"
    assert plan["core"]["verify"]["smoke"] == ["receive"] and "src/p1/worker.rs" in plan["files"]
    assert plan["follow_ups"][0]["verify"]["smoke"] == ["run_p2"]
    assert ".wiki/verification.toml" not in plan["files"]
    assert ".gitignore" in ns.client.get(RESCUE, params={"drop": ".gitignore"}).json()["blockers"]
    changed = ns.client.get(RESCUE, params={"place": ["S2:" + config, "S1:" + shared]}).json()
    assert not changed["blockers"] and config not in changed["files"] and shared in changed["files"]


def test_rescue_repins_monolithic_selectors_on_the_extracted_core(project, monkeypatch):
    ns = project
    legacy = monolith(ns)["oneshot"]
    for t in legacy["design"]["tests"][:2]:
        t["execution"] = "review"
    oneshot_spec.saved(REPO, oneshot={"design": legacy["design"], "review_cases": legacy["cases"][:2],
                                    "review_runner": "old selector {report}"})
    digest = ns.client.get(RESCUE).json()["digest"]
    oneshot_spec.saved(REPO, oneshot={"review_runner": "other selector {report}"})
    plan = ns.client.get(RESCUE).json()
    assert plan["digest"] != digest and not plan["blockers"]
    result = ns.client.post(RESCUE, json={"digest": plan["digest"]})
    assert result.status_code == 200 and ns.sent == [("S1", "tests")], result.text
    core = active()
    assert not core.get("review_runner") and not core["tests_head"]
    found = [(*case, "passed") for case in legacy["cases"][::3]]
    monkeypatch.setattr(build, "junit", lambda *args, **kw: found[:1] if kw.get("review") else found)
    with oneshot_slice.at("S1"):
        runner = "pytest -k core --junitxml={report}"
        assert not build.tested(Path(core["worktree"]), Turn(), oneshot_spec.spec_of(REPO),
                                told(core["contract"], review_command=runner))
        assert active()["review_runner"] == runner and active()["review_cases"] == legacy["cases"][:1]


def test_adopt_drift_repins_core_from_the_checkpoint(project, monkeypatch):
    ns = project
    legacy = monolith(ns)["oneshot"]
    path = legacy["contract"][0]
    write(ns.tree, path, "fn test_pipeline_0() { /* checkpoint */ }")
    head = commit(ns.tree, "Update fixture")
    oneshot_spec.saved(REPO, oneshot={"built_head": head, "cases": [*legacy["cases"][1:], ["old", "unknown", ""]]})
    plan = ns.client.get(RESCUE).json()
    assert plan["needs_repin"] and plan["blockers"]
    assert plan["warnings"]["blob_diffs"] == [path] and plan["warnings"]["unassigned_tests"] == ["T1"]
    assert plan["warnings"]["unmapped_cases"] and plan["core"]["tests"].count("T1") == 1
    reject(ns, plan["digest"], path)
    adopted = ns.client.get(RESCUE, params={"adopt_drift": True}).json()
    assert not adopted["blockers"]
    result = ns.client.post(RESCUE, json={"digest": adopted["digest"], "adopt_drift": True})
    assert result.status_code == 200 and ns.sent == [("S1", "tests")], result.text
    first = active()
    assert first["stage"] == "tests" and first["tests_head"] == "" and first["cases"] == []
    tree = Path(first["worktree"])
    assert git(tree, "show", f"HEAD:{path}") == git(ns.tree, "show", f"{head}:{path}")
    found = [(*case, "passed") for case in legacy["cases"][::3]]
    monkeypatch.setattr(build, "junit", lambda *args: found)
    with oneshot_slice.at("S1"):
        current = oneshot_spec.spec_of(REPO)
        check_sheet_exemption(tree, current, first["contract"])
        assert not build.tested(tree, Turn(), current, told(first["contract"]))
        assert set(active()["contract"]) == set(first["contract"])
        assert active()["tests_head"] == git(tree, "rev-parse", "HEAD") and active()["stage"] == "build"
        assert len(active()["cases"]) == len(found)


def check_sheet_exemption(tree, current, contract):
    sheet = tree / "docs/design/backend.md"
    original = sheet.read_bytes()
    assert b"test_pipeline_0" in original
    sheet.write_bytes(original + b"\nEdited during tests\n")
    assert "docs/design/backend.md" in build.tested(tree, Turn(), current, told(contract))
    sheet.write_bytes(original)


def reject(ns, digest, item):
    path = specs.file_of(REPO, oneshot.BRANCH)
    raw = path.read_bytes()
    refs = git(ns.repo, "show-ref")
    result = ns.client.post(API + "/rescue", json={"digest": digest})
    assert result.status_code == 409 and item in result.text, result.text
    assert path.read_bytes() == raw and git(ns.repo, "show-ref") == refs
    assert not (ns.tree.parent / oneshot_rescue.BRANCH).exists()
    assert not ns.remote.calls


def _build_prepare(ns, conflict: bool) -> dict:
    plan = measure_plan(8123)
    plan["metrics"][0]["cost_tier"] = "free_local"
    plan["smoke"]["stages"][0]["owns"] = ["app_s1.py"]
    write(ns.tree, ".wiki/measure.json", json.dumps(plan))
    git(ns.tree, "add", ".wiki/measure.json")
    first = _squash_merge_slice1(ns)
    save_slice(REPO, "S1", verify={"smoke": ["total"], "measure": []})
    tree = Path(active()["worktree"])
    write(tree, "test_second.py", "def test_second(): pass\n")
    if conflict:
        write(tree, "app_s1.py", "VALUE = 2\n")
    before = commit(tree, "Pin the second slice")
    save_slice(REPO, "S2", stage="build", working=None, head=before, tests_head=before,
               cases=[["tests", "test_second", "test_second.py"]], contract=["test_second.py"],
               gate="pytest", runner="pytest", verify={"smoke": [], "measure": []})
    specs.update(REPO, oneshot.BRANCH, done=["pytest"])
    return {"before": before, "squash": first.squash}


def prepare(ns, conflict=False):
    tpl_key = ("prepare", bool(conflict))
    _ensure_template(tpl_key, ns, lambda build_ns: _build_prepare(build_ns, bool(conflict)))
    extra = _restore_template(tpl_key, ns)
    return Path(active()["worktree"]), extra["before"], extra["squash"]


def _build_dependent(ns) -> None:
    raw = spec()
    state = raw["oneshot"]
    state.update(stage="build", active_slice="S3")
    write(ns.tree, "app_s1.py", "VALUE = 0\n")
    commit(ns.tree, "Existing source")
    for i, row in enumerate(state["slices"][:2], 1):
        name = f"test_s{i}.py"
        write(ns.tree, f"app_s{i}.py", f"VALUE = {i}\n")
        write(ns.tree, name, "def test_value(): pass\n")
        head = commit(ns.tree, f"Implement slice {i}")
        row.update(status="merged", stage="merged", merge={"commit": head}, contract=[name],
                   gate={"command": "pytest"}, verify={"smoke": [], "measure": []})
    git(ns.repo, "merge", "--ff-only", head)
    state["slices"][2].update(stage="build", status="active", requirements=["R3"], worktree=str(ns.tree),
                              branch=oneshot.BRANCH, head=head, slice_base=head, base=head, tests_head=head)
    specs.save(raw)


@pytest.fixture
def dependent(project):
    """Two committed owners without smoke globs, with a third slice working on their combined result."""
    ns = project
    tpl_key = ("dependent",)
    _ensure_template(tpl_key, ns, _build_dependent)
    _restore_template(tpl_key, ns)
    return ns


def test_passing_references_and_local_failures_stay_in_the_slice(dependent):
    with oneshot_slice.at("S3"):
        current = oneshot_spec.spec_of(REPO)
        for stage in ("tests", "build"):
            for report_text in ("Implemented P3 calling P1", "R1 and app_s1.py verified", "test_s1.py passed",
                                "P1 and P2 are dependencies", "No failures in test_s1.py", "Added regression tests for P1"):
                assert build.fix_turn(dependent.tree, Turn(), current, stage, report_text) is None
        why = "test_s1.py PASSED\ntest_s2.py PASSED\nFAILED test_local.py::test_total"
        assert build.failed_check_fix(current, "build", why, None) is None
        assert active()["id"] == "S3" and not o().get("fixes")
        with pytest.raises(ValueError, match="test_local.py"):
            build.failed_check_fix(current, "build", why + "\nFAILED test_s1.py\nFAILED test_s2.py", None)
        assert build.failed_check_fix(current, "build", why + "\nFAILED test_s1.py::test_value", None)
        assert active()["slice"] == "S1"


def test_no_smoke_scope_uses_modified_sources_and_named_additions(dependent):
    assert build.owner_fix(REPO, "R1 fails")
    current = oneshot_spec.lane_view(spec(), "F1")
    changed = ["app_s1.py", "app_s1_helper.py", "tests/test_s1_regression.py",
               "other.py", "app_s2.py", "tests/test_s2_regression.py", "tests/test_other.py", ".wiki/app_s1.py"]
    assert oneshot_fix.scope(specs.sh, dependent.tree, current, changed) == sorted(changed[3:])


def test_busy_owner_rejects_ambiguous_report_before_queue_or_halt(dependent):
    save_slice(REPO, "S3", stage="measure", working="measure")
    with patch.object(oneshot_tell, "halt_measurement") as halt:
        response = dependent.client.post(API + "/tell", json={"defect": True, "text": "R1 and R2 fail"})
        assert response.status_code == 409 and "S1" in response.text and "S2" in response.text
        halt.assert_not_called()
    assert not active().get("defects_pending") and not o().get("fixes")


def test_stale_ambiguous_queue_stops_once_with_owner_evidence(dependent):
    """Every handoff consumes an invalid legacy entry once, preserving its text in the stop."""
    word = {"upstream": True, "text": "R1 and R2 fail"}
    with oneshot_slice.at("S3"):
        store = oneshot_spec.store(REPO)
        for handoff in (lambda: oneshot_tell.handoff(store), lambda: oneshot_tell.diverted(store, "build"),
                        lambda: oneshot_measure.result(REPO, store, {"status": "failed"})(),
                        lambda: oneshot_review.decided(REPO, store, oneshot_spec.spec_of(REPO), {"verdict": "approve"})(),
                        lambda: build.fix_turn(dependent.tree, Turn(), oneshot_spec.spec_of(REPO), "build", "")()):
            store.put(working="build", stopped=None, defects_pending=[word])
            assert handoff()
            assert word["text"] in active()["stopped"]["detail"]
            assert not active()["working"] and not active()["defects_pending"]
            assert build.pending_fix(REPO) is None


def test_queued_fix_provisions_outside_the_locked_handoff(project, monkeypatch):
    prepare(project)
    sent = []
    monkeypatch.setattr(oneshot, "_workers", {})
    monkeypatch.setattr(build, "send", lambda *args: sent.append((oneshot_slice.lane(), oneshot._lock._is_owned())))
    with oneshot_slice.at("S2"), oneshot._lock:
        store = oneshot_spec.store(REPO)
        store.put(defects_pending=[{"upstream": True, "text": "R1 fails"}])
        assert oneshot_tell.diverted(store, "build")
        worker = oneshot._workers["spec:budget:F1"]
    worker.join(timeout=15)
    assert sent == [("F1", False)]


def test_measurement_decline_rejects_ambiguity_then_returns_fix_lane(dependent, monkeypatch):
    head = active()["head"]
    last = dict(n=1, head=head, mode="owner", status="owner")
    save_slice(REPO, "S3", stage="measure", measures=[last])
    monkeypatch.setattr(oneshot_measure, "planned", lambda *a: {"inputs": []})
    monkeypatch.setattr(oneshot_measure, "env_of", lambda *a: ({}, {}))
    url = API + "/measure/decide"
    request = dict(head=head, n=1, approve=False)
    ambiguous = dependent.client.post(url, json=dict(request, note="R1 and R2 fail"))
    assert ambiguous.status_code == 409 and active()["measures"] == [last]
    response = dependent.client.post(url, json=dict(request, note="R1 fails"))
    assert response.status_code == 200, response.text
    assert response.json()["oneshot"]["active_slice"] == active()["id"] == "F1"
    assert o()["slices"][2]["measures"][-1]["owner"]["note"] == "R1 fails"


def checked_candidate(ns, monkeypatch, expected):
    """Exercise the real pin, regression, publication and review handoffs with deterministic process results."""
    seen = []
    path = Path(active()["worktree"])
    candidate = git(path, "rev-parse", "HEAD")
    cases = [("tests", "test_one", "test_s1.py", "passed")]
    if expected == "S2":
        cases.append(("tests", "test_second", "test_second.py", "passed"))
    verdict = {"ok": True, "head": candidate, "gate_cases": cases}
    monkeypatch.setattr(build, "judged", lambda *a: seen.append("gate") or verdict)
    monkeypatch.setattr(oneshot_measure, "serve_check", lambda *a: "")
    monkeypatch.setattr("main.oneshot_smoke.smoked", lambda *a: seen.append("smoke") or "")
    monkeypatch.setitem(oneshot_spec.ENTRIES, "review", lambda repo: seen.append("review"))
    with oneshot_slice.at(expected):
        run = Turn()
        current = oneshot_spec.spec_of(REPO)
        assert build.fix_turn(path, run, current, "build", report()) is None
        assert not build.built(path, run, current, report())
        oneshot_publish.publish(REPO)
        assert seen == ["gate", "smoke", "review"]
        assert active()["regression"]["ok"] and active()["gate"]["head"] == candidate
        found = {"head": candidate, "verdict": "approve", "findings": []}
        monkeypatch.setattr(build, "merge_begin", lambda repo: None)
        oneshot_review.decided(REPO, oneshot_spec.store(REPO), oneshot_spec.spec_of(REPO), found)()
        assert active()["review"]["head"] == candidate
        assert not ns.prs[active()["pr"]["number"]]["draft"]
    return candidate


def start_owner_fix(ns):
    response = ns.client.post(API + "/tell", json={"defect": True, "text": "R1 is broken in app_s1.py"})
    assert response.status_code == 200, response.text
    fix = active()
    assert fix["slice"] == "S1" and fix["resume_slice"] == "S2"
    assert fix["implicated_by"]["worker"] == "owner"
    assert fix["branch"] == "oneshot-fix-s1-1"
    assert o()["slices"][1]["status"] == "paused"
    assert ns.sent == [("F1", "build")]
    return Path(fix["worktree"])


def test_fix_retry_keeps_its_scope_and_only_the_pr_turn_syncs_pipeline_docs():
    fix = dict(slice="S1", resume_slice="S2", modules=["P1"], implicated_by={"text": "R1 fails"})
    with patch.object(oneshot_spec, "PIPELINE") as pipeline:
        pipeline.sync.return_value = " with pipeline docs"
        retry = build.scoped_turn("build", fix, "retry", {"oneshot": fix})
        assert "S1" in retry and "P1" in retry and "R1 fails" in retry and retry.endswith("retry")
        assert "test_s1_regression" in retry
        assert build.scoped_turn("pr", {}, "summary", {"writing": True}) == "summary"
        pipeline.sync.assert_not_called()
        spec = {"oneshot": {}}
        assert build.scoped_turn("pr", {}, "README", spec) == "README with pipeline docs"
        pipeline.sync.assert_called_once_with(spec)


def check_fix_start(path, main):
    assert git(path, "rev-parse", "HEAD") == active()["tests_head"] == main
    assert oneshot_slice.by_tree(spec(), path)["id"] == "F1"
    assert active()["contract"] == ["test_s1.py"]
    with oneshot_slice.at("F1"):
        assert oneshot_spec.own_tree(oneshot_spec.spec_of(REPO)) == path.resolve()
        current = sent_build()
        build.check_scope(path, oneshot_spec.spec_of(REPO), build.changed(path, main))
        assert current["turn_head"] == git(path, "rev-parse", "HEAD") == main
        assert not git(path, "status", "--porcelain")
    with pytest.raises(ValueError, match="other.py"):
        build.check_scope(path, oneshot_spec.lane_view(spec(), "F1"), ["other.py"])


def test_repaired_contract_checks_design_delta_at_tests_and_merge(project, monkeypatch):
    prepare(project)
    tree = start_owner_fix(project)
    with oneshot_slice.at("F1"):
        current = oneshot_spec.spec_of(REPO)
        o = current["oneshot"]
        fix = oneshot_slice.current(current)
        fix.update(stage="tests", unlocked_contracts=["test_s1.py"])
        sheet = next(iter(oneshot_spec.design_files(o)))
        write(tree, sheet, "Approved amendment\n")
        o["design_head"] = commit(tree, "Approved design")
        write(tree, "test_s1.py", "def test_walking(): pass\n")
        candidate = commit(tree, "Repair the unlocked test")
        assert build.fix_turn(tree, Turn(), current, "tests", "") is None
        write(tree, "unrelated.py", "unexpected\n")
        with pytest.raises(ValueError, match="unrelated.py"):
            build.fix_turn(tree, Turn(), current, "tests", "")
        (tree / "unrelated.py").unlink()
        fix.update(stage="merging", tests_head=candidate, head=candidate, unlocked_contracts=None)
        monkeypatch.setattr(build, "_gh_view", lambda *a: {})
        monkeypatch.setattr(specs, "current_merge_base", lambda *a: fix["slice_base"])
        monkeypatch.setattr(build.oneshot_merge, "ready", lambda *a: "reached")
        assert build._gate(REPO, current, fix, tree) == "reached"
        write(tree, sheet, "Unapproved amendment\n")
        assert sheet in build._gate(REPO, current, fix, tree)
        fix.update(stage="tests", unlocked_contracts=["test_s1.py"])
        with pytest.raises(ValueError, match=sheet):
            build.fix_turn(tree, Turn(), current, "tests", "")
        write(tree, "unrelated.py", "hidden before a later approval\n")
        commit(tree, "Other changes")
        write(tree, sheet, "Another approved amendment\n")
        o["design_head"] = commit(tree, "Approved design again")
        with pytest.raises(ValueError, match="unrelated.py"):
            build.fix_turn(tree, Turn(), current, "tests", "")


def test_targeted_fix_merges_main_preserves_pins_and_rechecks(project, monkeypatch):
    ns = project
    tree, before, _ = prepare(ns)
    other = measure_plan(8124)
    other["metrics"][0].update(requirements=["R2"], cost_tier="free_local")
    other["smoke"]["stages"][0]["id"] = "second"
    write(ns.repo, ".wiki/measure.json", json.dumps(other))
    write(ns.repo, ".wiki/adapter.toml", '[slots]\ngate_cmd = "combined checks"')
    main = commit(ns.repo, "Another slice replaces the measurement plan")
    git(ns.repo, "push", "-q", "origin", "main")
    path = start_owner_fix(ns)
    check_fix_start(path, main)
    write(path, "app_s1.py", "VALUE = 3\n")
    write(path, "tests/test_s1_regression.py", "from app_s1 import VALUE\n\ndef test_fixed(): assert VALUE == 3\n")
    commit(path, "Fix the walking skeleton")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    view = ns.client.get(API).json()
    assert view["active_slice"] == "F1" and view["oneshot"]["slices"][1]["status"] == "paused"
    fix = view["oneshot"]["fixes"][0]
    assert fix["pr"]["url"] == f"https://github.com/o/budget/pull/{fix['pr']['number']}"
    assert active()["run_cases"] == [["tests", "test_one", "test_s1.py"]]
    assert "run_cases" not in o()
    assert active()["smoke"]["stages"] == ["total"]
    with oneshot_slice.at("F1"):
        build.merge_worker(REPO)
    assert ns.sent == [("F1", "build"), ("S2", "build")]
    assert active()["base"] == active()["slice_base"] == fixed
    assert active()["tests_head"] == before
    assert git(tree, "show", "-s", "--format=%P") == f"{before} {fixed}"
    assert git(tree, "rev-parse", "HEAD") == active()["head"]
    assert not active()["review"] and not active()["gate"]["passed"]
    assert checked_candidate(ns, monkeypatch, "S2") == git(tree, "rev-parse", "HEAD")
    build.recover_slices(REPO, o())
    assert len(o()["fixes"]) == 1 and len(ns.sent) == 2
    assert len([args for args in ns.remote.calls if args[2] == "merge"]) == 1


def test_restart_after_remote_merge_stops_on_conflict_then_resumes_once(project, monkeypatch):
    ns = project
    tree, before, _ = prepare(ns, conflict=True)
    path = start_owner_fix(ns)
    write(path, "app_s1.py", "VALUE = 3\n")
    commit(path, "Upstream resolution")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    number = active()["pr"]["number"]
    save_slice(REPO, "F1", stage="merging", working="merge")
    ns.remote(["gh", "pr", "merge", str(number), "--squash", "--match-head-commit", fixed], path)
    build.recover_slices(REPO, o())
    build.recover_slices(REPO, o())
    assert active()["stopped"]["reason"] == "fix-merge" and "app_s1.py" in active()["stopped"]["detail"]
    assert git(tree, "rev-parse", "HEAD") == before and git(ns.repo, "rev-parse", "main") == fixed
    assert not git(tree, "status", "--porcelain") and len(ns.sent) == 1
    git(tree, "merge", "--no-ff", "--no-edit", "-Xtheirs", fixed)
    result = ns.client.post(API + "/resume", json={})
    assert result.status_code == 200, result.text
    assert ns.client.post(API + "/resume", json={}).status_code == 409
    assert active()["head"] == git(tree, "rev-parse", "HEAD") and not active()["paused"]
    assert len(ns.sent) == 2 and len(o()["fixes"]) == 1


def test_local_pin_edit_retries_on_parent_with_baseline_and_stall_budget(project):
    tree, before, main = prepare(project)
    write(tree, "test_s1.py", "# changed here\n")
    save_slice(REPO, "S2", turn_head=before, stalled_cycles=2, no_progress_turns=3)
    with oneshot_slice.at("S2"), patch.object(build, "send") as send, patch.object(build, "judged") as gate:
        for attempt in (1, 2):
            build.checked(tree, Turn(), spec(), report())()
            assert send.call_args.args[:2] == (REPO, "build")
            prompt = send.call_args.args[2]
            assert "test_s1.py" in prompt and main in prompt and "고정 계약" in prompt
            assert active()["attempts"] == attempt and active()["stalled_cycles"] == 2
            assert active()["no_progress_turns"] == 3 and not o().get("fixes")
        gate.assert_not_called()
        assert build.failed_check_fix(oneshot_spec.spec_of(REPO), "build", "FAILED test_s1.py", None) is None
    assert git(tree, "rev-parse", "HEAD") == before and (tree / "test_s1.py").read_text() == "# changed here\n"


def test_failed_gate_routes_to_previous_owner_before_inline_repair(project):
    ns = project
    tree, before, _ = prepare(ns)
    with oneshot_slice.at("S2"):
        failure = {"ok": False, "reason": "regression", "tail": "test_s1.py::test_one failed"}
        with patch.object(build, "start_fix") as start, patch.object(build, "judged", return_value=failure) as gate:
            build.checked(tree, Turn(), spec(), report())()
            gate.assert_called_once()
            start.assert_called_once_with(REPO, "F1")
        assert active()["implicated_by"]["locations"] == ["test_s1.py"]
        assert git(tree, "rev-parse", "HEAD") == before
        build.recover_slices(REPO, o())
        assert ns.sent == [("F1", "build")]


def test_explicit_resume_returns_only_an_empty_local_pin_repair_to_parent(project):
    tree, _, main = prepare(project)
    write(tree, "test_s1.py", "# changed on the parent\n")
    before = commit(tree, "Local contract change")
    target = oneshot_slice.find(spec(), "S1")
    fields = oneshot_fix.record(spec(), project.repo, main, target, "build", "", ["test_s1.py"], before)
    save_slice(REPO, "S2", **fields, attempts=2, stalled_cycles=2, no_progress_turns=3)
    build.start_fix(REPO, "F1")
    stop = {"reason": "block", "state": "build", "detail": "paused by owner"}
    save_slice(REPO, "F1", working=None, stopped=stop, pr={"number": 10})
    assert build.pin_edit_return(spec()) is None
    save_slice(REPO, "F1", pr=None)
    path = Path(active()["worktree"])
    write(path, "local.txt", "keep me")
    assert build.pin_edit_return(spec()) is None
    (path / "local.txt").unlink()
    build.recover_slices(REPO, o())
    assert active()["stopped"] == stop and project.sent == [("F1", "build")]
    with patch.object(build, "send") as send:
        result = project.client.post(API + "/resume", json={})
        assert result.status_code == 200, result.text
        send.assert_called_once()
        prompt = send.call_args.args[2]
        assert "test_s1.py" in prompt and main in prompt and "고정 계약" in prompt
    assert active()["id"] == "S2" and not active()["paused"] and active()["working"] == "build"
    assert active()["attempts"] == 2 and active()["stalled_cycles"] == 2 and active()["no_progress_turns"] == 3
    fix, = o()["fixes"]
    assert fix["superseded_by"] == "S2" and fix["stopped"] == stop and not fix["merge"]
    assert git(tree, "rev-parse", "HEAD") == before and git(path, "rev-parse", "HEAD") == main


def test_owner_report_waits_for_inflight_turn_without_steering_it(project):
    ns = project
    tree, _, _ = prepare(ns)
    save_slice(REPO, "S2", working="build")
    with patch.object(oneshot_tell, "steered") as steer:
        assert ns.client.post(API + "/tell", json={"defect": True, "text": "R1 fails"}).status_code == 200
        steer.assert_not_called()
    assert active()["defects_pending"][0]["upstream"] and not ns.sent
    with oneshot_slice.at("S2"):
        build.fix_turn(tree, Turn(), oneshot_spec.spec_of(REPO), "build", "")()
    assert o()["told"][-1]["slice"] == active()["id"] == "F1"
    assert not o()["slices"][1]["defects_pending"]


def test_failed_measurement_keeps_evidence_on_paused_slice(project):
    prepare(project)
    failure = {"n": 17, "status": "failed", "error": "R1", "metrics": []}
    with oneshot_slice.at("S2"):
        oneshot_measure.result(REPO, oneshot_spec.store(REPO), failure)()
    assert active()["implicated_by"]["worker"] == "measure"
    assert not active()["measures"] and o()["slices"][1]["measures"] == [failure]


def test_shared_module_edit_and_passing_prose_do_not_trigger_bogus_fix(project):
    ns = project
    tree, _, _ = prepare(ns)
    # S2 legitimately extends an S1-owned shared entrypoint (e.g. server lib.rs/main.rs).
    write(tree, "app_s1.py", "VALUE = 1\nS2_ENDPOINT = True\n")
    commit(tree, "Wire S2 endpoint into shared S1 server module")
    # S1 and S2 also share a common contract runner script.
    shared_runner = "scripts/run-contract-tests.mjs"
    write(tree, shared_runner, "console.log('ok');\n")
    commit(tree, "Add shared runner")
    save_slice(REPO, "S1", contract=[*oneshot_slice.find(spec(), "S1")["contract"], shared_runner])
    save_slice(REPO, "S2", contract=[*active()["contract"], shared_runner])
    prose = ("Implemented P2 endpoints in app_s1.py and added error logging and failure handling to P1.\n"
             "Verified scripts/run-contract-tests.mjs passes.\n\n" + report())
    with oneshot_slice.at("S2"):
        current = oneshot_spec.spec_of(REPO)
        assert build.fix_turn(tree, Turn(), current, "build", prose) is None
        # A build/regression failure in a shared module S2 modified stays in S2 instead of spawning F1 off clean main.
        assert build.failed_check_fix(current, "build", "error in app_s1.py\nFAILED test_s1.py::test_one", None) is None
        assert active()["id"] == "S2" and not o().get("fixes")
        # A shared source does not authorize changing an exclusive upstream contract.
        write(tree, "test_s1.py", "# touched exclusive upstream contract\n")
        with pytest.raises(build.ProtocolRefusal, match="test_s1.py"):
            build.fix_turn(tree, Turn(), current, "build", prose)
        assert active()["id"] == "S2" and not o().get("fixes")


def test_fix_scope_and_checkout_ignore_stop_hook_rebuilt_indexes(project):
    from common import indexes
    ns = project
    prepare(ns)
    write(ns.repo, ".wiki/graph.json", '{"nodes": 1}\n')
    main = commit(ns.repo, "Track wiki graph")
    git(ns.repo, "push", "-q", "origin", "main")
    path = start_owner_fix(ns)
    write(path, "app_s1.py", "VALUE = 4\n")
    fixed_head = commit(path, "Apply fix")
    # Simulate Stop hook rebuilding .wiki/graph.json in the working tree with a valid receipt.
    text = '{"nodes": 2}\n'
    (path / ".wiki/graph.json").write_text(text, encoding="utf-8")
    indexes.record(path, {".wiki/graph.json": text}, fixed_head)
    with oneshot_slice.at("F1"):
        current = oneshot_spec.spec_of(REPO)
        paths = build._real_changed(path, main)
        assert ".wiki/graph.json" not in paths
        build.check_scope(path, current, paths)
        assert oneshot_fix.checkout(specs.sh, ns.repo, active()) == git(path, "rev-parse", "HEAD")
        # An unreceipted edit to .wiki/graph.json is still rejected as out of scope.
        write(path, ".wiki/graph.json", '{"nodes": 999}\n')
        assert ".wiki/graph.json" in build._real_changed(path, main)
        with pytest.raises(ValueError, match=r"\.wiki/graph\.json"):
            build.check_scope(path, current, build._real_changed(path, main))


def test_drop_worktree_forgets_session_under_busy_lock_before_removal(project, monkeypatch):
    ns = project
    prepare(ns)
    path = start_owner_fix(ns)
    fix = active()
    events = []

    class DummyChat:
        def __init__(self, fail=False):
            self.fail = fail

        def close(self):
            events.append(("close", path.is_dir()))
            if self.fail:
                raise RuntimeError("ACL release failed")

    # 1. Busy worktree is never removed.
    release = build.hold(work._busy, build.work_lock, str(path), "busy", kind="turn")
    try:
        notes = build._drop_worktree(ns.repo, fix)
        assert notes and path.is_dir()
    finally:
        release()

    # 2. Failed session/ACL release prevents deleting the directory on disk.
    monkeypatch.setitem(work._sessions, str(path).upper(), DummyChat(fail=True))
    notes = build._drop_worktree(ns.repo, fix)
    assert notes and path.is_dir() and events == [("close", True)]
    assert str(path).upper() not in work._sessions

    # 3. Clean close releases session BEFORE git worktree remove deletes the folder.
    events.clear()
    monkeypatch.setitem(work._sessions, str(path).lower(), DummyChat(fail=False))
    notes = build._drop_worktree(ns.repo, fix)
    assert not notes and not path.exists() and events == [("close", True)]


def test_project_revision_resolves_conflict_without_reviving_older_plan(project, monkeypatch):
    ns = project
    tree, before, _ = prepare(ns, conflict=True)
    raw = spec()
    oneshot_slice.find(raw, "S2").update(tests=[], contract=[], cases=[])
    specs.save(raw)
    write(ns.repo, ".wiki/adapter.toml", '[slots]\ngate_cmd = "pytest"\n')
    commit(ns.repo, "Current runner")
    git(ns.repo, "push", "-q", "origin", "main")
    path = start_owner_fix(ns)
    write(path, "app_s1.py", "VALUE = 3\n")
    commit(path, "Owner revision")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    number = active()["pr"]["number"]
    raw = spec()
    oneshot_slice.find(raw, "F1").update(revision={"slices": ["S1"], "ts": 42})
    specs.save(raw)
    save_slice(REPO, "F1", stage="merging", working="merge",
               runner="pytest", runner_config=[".wiki/adapter.toml"], review_runner="pytest -m offline")
    ns.remote(["gh", "pr", "merge", str(number), "--squash", "--match-head-commit", fixed], path)

    prompts = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: prompts.append(text))
    build.recover_slices(REPO, o())
    assert len(prompts) == 1 and "current owner decision" in prompts[0] and "auto-merged files" in prompts[0]
    assert "keep this slice's `.wiki/measure.json`" not in prompts[0]
    assert oneshot_fix.merge_head(specs.sh, tree) == fixed and git(tree, "rev-parse", "HEAD") == before
    assert active()["tests_head"] == fixed and active()["review_runner"] == "pytest -m offline"
    assert active()["contract"] == [".wiki/adapter.toml"] and not active()["stopped"]


def test_fix_merge_conflict_resume_prepares_host_merge_and_completes_without_f2_loop(project, monkeypatch):
    ns = project
    tree, before, _ = prepare(ns, conflict=True)
    path = start_owner_fix(ns)
    write(path, "app_s1.py", "VALUE = 3\n")
    write(path, "tests/test_s1_regression.py", "from app_s1 import VALUE\n\ndef test_s1_reg(): assert VALUE >= 3\n")
    commit(path, "Upstream resolution")
    fixed = checked_candidate(ns, monkeypatch, "F1")
    number = active()["pr"]["number"]
    save_slice(REPO, "F1", stage="merging", working="merge")
    ns.remote(["gh", "pr", "merge", str(number), "--squash", "--match-head-commit", fixed], path)

    # Automatic recovery stops cleanly without mutating the paused branch.
    build.recover_slices(REPO, o())
    assert active()["stopped"]["reason"] == "fix-merge" and "app_s1.py" in active()["stopped"]["detail"]
    assert not oneshot_fix.merge_head(specs.sh, tree)

    # Explicit owner resume prepares host MERGE_HEAD merge and sends conflict resolution prompt.
    prompts = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: prompts.append((oneshot_slice.lane(), stage, text)))
    resumed = ns.client.post(API + "/resume", json={})
    assert resumed.status_code == 200, resumed.text
    assert oneshot_fix.merge_head(specs.sh, tree) == fixed
    assert active()["paused"] == "F1" and active()["status"] == "active"
    assert active()["fix_merge"]["main"] == fixed and "app_s1.py" in active()["fix_merge"]["paths"]
    assert len(prompts) == 1 and prompts[0][:2] == ("S2", "build") and "MERGE_HEAD" in prompts[0][2]
    with oneshot_slice.at("S2"):
        assert not oneshot_tell.diverted(oneshot_spec.store(REPO), "build")
        # Re-entering after an interrupted turn adopts the existing MERGE_HEAD cleanly.
        oneshot_spec.store(REPO).stop("restart", "interrupted mid-merge")
    resumed2 = ns.client.post(API + "/resume", json={})
    assert resumed2.status_code == 200 and len(prompts) == 2 and oneshot_fix.merge_head(specs.sh, tree) == fixed

    # Finishing the turn before committing the merge is refused, and identical repeat stops with fix-merge (no research).
    with oneshot_slice.at("S2"):
        run1 = Turn()
        follow = build.checked(tree, run1, spec(), report())
        assert follow is not None and active()["fix_merge"]
        follow()
        assert len(prompts) == 3 and "병합을 먼저 마무리" in prompts[-1][2]
        save_slice(REPO, "S2", last_build_retry=prompts[-1][2].retry)
        with patch.object(build.oneshot_escalate, "stuck") as stuck:
            run2 = Turn()
            assert build.checked(tree, run2, spec(), report()) is None
            stuck.assert_not_called()
        assert active()["stopped"]["reason"] == "fix-merge" and active()["fix_merge"]

    # Resolve conflict, commit the 2-parent merge, and add a follow-up compile fix commit on top.
    write(tree, "app_s1.py", "VALUE = 3\nS2_EXT = True\n")
    git(tree, "add", "app_s1.py")
    git(tree, "commit", "-qm", "Merge main into S2")
    write(tree, "s2_helper.py", "OK = True\n")
    merged_head = commit(tree, "Follow-up S2 compile fix")
    assert not oneshot_fix.merge_head(specs.sh, tree)

    # Turn check finalizes integration, runs built() immediately, and does NOT trigger a bogus F2 loop.
    save_slice(REPO, "S2", working="build", stopped=None, last_build_retry=None)
    seen = []
    verdict = {"ok": True, "head": merged_head, "gate_cases": [
        ("tests", "test_one", "test_s1.py", "passed"),
        ("tests", "test_second", "test_second.py", "passed"),
    ]}
    monkeypatch.setattr(build, "judged", lambda *a: seen.append("gate") or verdict)
    monkeypatch.setattr(oneshot_measure, "serve_check", lambda *a: "")
    monkeypatch.setattr("main.oneshot_smoke.smoked", lambda *a: seen.append("smoke") or "")
    monkeypatch.setattr(oneshot_publish, "begin", lambda repo: seen.append("reviewed"))
    with oneshot_slice.at("S2"):
        run3 = Turn()
        follow3 = build.checked(tree, run3, spec(), report())
        assert follow3 is not None
        follow3()
    assert seen == ["gate", "smoke", "reviewed"]
    assert not active().get("paused") and not active().get("fix_merge")
    assert active()["base"] == active()["slice_base"] == fixed
    assert active()["head"] == merged_head
    assert len(o()["fixes"]) == 1 and active()["id"] == "S2"


def test_stale_main_with_hook_sync_and_harvested_decisions_fast_forwards_and_cleans_worktree(project):
    from common import indexes
    ns = project
    decision = ".wiki/decisions/2026-12-23-001-oneshot-initial.md"
    decision_body = "---\nscope: project\n---\n\n# S1\n\nSource. PR #1\n"
    write(ns.repo, ".wiki/.sync", "1798038973")
    write(ns.repo, ".wiki/corpus.json", '{"docs": []}\n')
    base = commit(ns.repo, "Track wiki sync and corpus")
    git(ns.repo, "push", "-q", "origin", "main")

    # Advance origin/main from a separate branch, committing updated .wiki/.sync and the harvested decision.
    other = ns.repo.parent / "other-push"
    git(ns.repo, "worktree", "add", "-q", "-b", "advance-main", str(other), base)
    try:
        write(other, ".wiki/.sync", "1798061377")
        write(other, ".wiki/corpus.json", '{"docs": ["a"]}\n')
        write(other, decision, decision_body)
        write(other, "s3_feature.py", "READY = True\n")
        advanced = commit(other, "Land S3 with wiki files")
        git(other, "push", "-q", "origin", "advance-main:main")
    finally:
        git(ns.repo, "worktree", "remove", "--force", str(other))
        git(ns.repo, "branch", "-D", "advance-main")

    # Local main still sits at `base` with Stop-hook .wiki/.sync, receipted corpus.json, and untracked decision.
    write(ns.repo, ".wiki/.sync", "1798061999")
    rebuilt_corpus = '{"docs": ["hook"]}\n'
    write(ns.repo, ".wiki/corpus.json", rebuilt_corpus)
    indexes.record(ns.repo, {".wiki/corpus.json": rebuilt_corpus}, base)
    write(ns.repo, decision, decision_body)
    assert not specs.dirty(ns.repo)

    # Non-numeric .wiki/.sync or staged .wiki/.sync still counts as dirty.
    write(ns.repo, ".wiki/.sync", "hand-edited-note")
    assert specs.dirty(ns.repo)
    write(ns.repo, ".wiki/.sync", "1798061999")
    assert not specs.dirty(ns.repo)

    # _forward clears only hook-generated files and colliding harvested decisions, then fast-forwards main.
    assert build._forward(ns.repo, "main") == []
    assert git(ns.repo, "rev-parse", "main") == advanced
    assert (ns.repo / "s3_feature.py").is_file()

    # _drop_worktree removes a merged slice worktree containing only untracked harvested decisions,
    # while still preserving one with real untracked work.
    wt = worktree_home(ns.repo) / "wt-harvest-only"
    git(ns.repo, "worktree", "add", "-q", "-b", "oneshot-initial-s2-clean", str(wt), advanced)
    write(wt, ".wiki/decisions/2026-12-23-002-s2.md", decision_body)
    write(wt, ".wiki/.sync", "1798070000")
    assert build._drop_worktree(ns.repo, {"worktree": str(wt)}) == []
    assert not wt.exists()

    wt_dirty = worktree_home(ns.repo) / "wt-real-dirty"
    git(ns.repo, "worktree", "add", "-q", "-b", "oneshot-initial-s2-dirty", str(wt_dirty), advanced)
    write(wt_dirty, "uncommitted.py", "keep = 1\n")
    notes = build._drop_worktree(ns.repo, {"worktree": str(wt_dirty)})
    assert notes and wt_dirty.is_dir()
    git(ns.repo, "worktree", "remove", "--force", str(wt_dirty))


def test_cut_slice_refuses_stale_main_and_exposes_full_merge_base_diagnostics(project):
    ns = project
    tree, _, _ = prepare(ns)
    s1_commit = oneshot_slice.find(spec(), "S1")["merge"]["commit"]
    # Move local main behind origin/main and leave a real uncommitted edit so _forward must refuse.
    prev = git(ns.repo, "rev-parse", f"{s1_commit}^")
    git(ns.repo, "reset", "--hard", "-q", prev)
    write(ns.repo, "user_wip.txt", "do not lose\n")

    # Intentional git merge-base failure exposes full command, cwd, exit code and stderr (never bare "git merge-base").
    with pytest.raises(ValueError) as exc:
        oneshot_fix.git(specs.sh, ns.repo, "merge-base", "--is-ancestor", s1_commit, prev)
    msg = str(exc.value)
    assert f"git merge-base --is-ancestor {s1_commit} {prev}" in msg
    assert f"cwd={ns.repo}" in msg and "exit=1" in msg and "stderr=(empty)" in msg

    # cut_slice refuses to cut S3 off stale main and includes full merge-base diagnostics.
    why = build.cut_slice(REPO, spec(), "S3")
    assert "로컬 `main`" in why and s1_commit[:12] in why
    assert f"git merge-base --is-ancestor {s1_commit} {prev}" in why
    assert f"cwd={ns.repo}" in why and "exit=1" in why and "stderr=" in why
    assert not oneshot_slice.find(spec(), "S3").get("worktree")

    # Removing the real uncommitted file lets _synced_main fast-forward main and cut S3 cleanly.
    (ns.repo / "user_wip.txt").unlink()
    assert build.cut_slice(REPO, spec(), "S3") == ""
    assert oneshot_slice.find(spec(), "S3")["slice_base"] == s1_commit


def test_stale_slice_base_with_2nd_parent_design_merge_and_committed_deletion_passes_tests(project):
    import subprocess
    ns = project
    # Seed a tracked .wiki/.sync and a pending S2 contract test before S1 squash-merges.
    write(ns.repo, ".wiki/.sync", "1798038973")
    write(ns.repo, "tests/pending/test_s2.py", "def test_placeholder(): pass\n")
    old_main = commit(ns.repo, "Seed sync stamp and pending S2 test")
    git(ns.repo, "push", "-q", "origin", "main")
    git(ns.tree, "merge", "--no-edit", old_main)

    # S1 commits updated design (D1) and contract_s1, then squash-merges to origin/main as M1.
    write(ns.tree, "docs/design/backend.md", "# updated design in S1\n")
    d1 = commit(ns.tree, "Record the design the owner changed during the build")
    write(ns.tree, "app_s1.py", "VALUE = 1\n")
    write(ns.tree, "test_s1.py", "def test_spending_adds_to_the_total(): assert True\n")
    write(ns.tree, ".wiki/.sync", "1798061377")
    decision = ".wiki/decisions/2026-12-23-001-s1.md"
    decision_body = "---\nscope: project\n---\n\n# S1\n\nSource. PR #1\n"
    write(ns.tree, decision, decision_body)
    s1_head = commit(ns.tree, "Finish S1")

    other = ns.repo.parent / "s1-squash"
    git(ns.repo, "worktree", "add", "-q", "-b", "squash-s1", str(other), old_main)
    try:
        subprocess.run(["git", "merge", "--squash", s1_head], cwd=other, check=True, capture_output=True)
        git(other, "commit", "-qm", "Squash S1")
        m1 = git(other, "rev-parse", "HEAD")
        git(other, "push", "-q", "origin", "squash-s1:main")
    finally:
        git(ns.repo, "worktree", "remove", "--force", str(other))
        git(ns.repo, "branch", "-D", "squash-s1")

    # Simulate legacy server state: local main stuck at old_main with Stop-hook .wiki/.sync + harvested decision,
    # S2 cut from stale old_main, and run design_head still pointing to pre-squash D1.
    write(ns.repo, ".wiki/.sync", "1798061999")
    write(ns.repo, decision, decision_body)
    with oneshot_slice.at(""):
        oneshot_spec.saved(REPO, oneshot={"design_head": d1, "active_slice": "S2"})
    save_slice(REPO, "S1", status="merged", stage="merged", head=s1_head, tests_head=s1_head,
               contract=["test_s1.py"], cases=[["test_s1", "test_spending_adds_to_the_total", "test_s1.py"]],
               merge={"commit": m1, "base": "main", "at": 1.0, "how": "auto"})
    s2_tree = ns.repo.parent / "s2-stale"
    git(ns.repo, "worktree", "add", "-q", "-b", "oneshot-initial-s2", str(s2_tree), old_main)
    save_slice(REPO, "S2", status="active", stage="tests", branch="oneshot-initial-s2", worktree=str(s2_tree),
               base=old_main, slice_base=old_main, head="", tests_head="", contract=[], cases=[], working="tests")

    # S2 fast-forwards to origin/main (M1), merges D1 as 2nd parent (-s ours), deletes pending test, commits test_s2.py,
    # and also has an untracked harvested decision sitting in the worktree.
    git(s2_tree, "merge", "--ff-only", m1)
    git(s2_tree, "merge", "--no-ff", "-s", "ours", "-m", "Include approved design commit", d1)
    (s2_tree / "tests/pending/test_s2.py").unlink()
    write(s2_tree, "test_s2.py", "def test_a_month_lists_its_spendings(): assert False\n")
    s2_head = commit(s2_tree, "Write S2 contract tests and remove pending placeholder")
    write(s2_tree, ".wiki/decisions/2026-12-23-002-s1-extra.md", decision_body)

    runner = '```oneshot-runner\n{"command": "pytest --junitxml={report}", "contract": ["test_s2.py"], "config": []}\n```'
    failing = [("test_s2", "test_a_month_lists_its_spendings", "test_s2.py", "failed")]
    with oneshot_slice.at("S2"), \
            patch.object(build, "junit", lambda *a, **k: failing), \
            patch.object(build.oneshot_owner_data, "read", lambda repo: ""):
        follow = build.checked(s2_tree, Turn(), oneshot_spec.spec_of(REPO), "tests ready\n" + runner)
    assert follow is not None
    assert git(ns.repo, "rev-parse", "main") == m1
    s2_after = oneshot_slice.find(spec(), "S2")
    assert s2_after["stage"] == "build" and s2_after["tests_head"]
    assert s2_after["base"] == m1 and s2_after["slice_base"] == m1
    assert o()["design_head"] == m1
    assert not o().get("fixes"), "must not spawn a bogus upstream fix for S1"
    committed = git(s2_tree, "show", "--name-only", "--format=", s2_after["tests_head"]).splitlines()
    assert ".wiki/decisions/2026-12-23-002-s1-extra.md" not in committed
    assert s2_head != ""

    # Intentional failure in _tested_anchor includes full git merge-base args, cwd, exit code and stderr.
    unrelated = git(ns.repo, "commit-tree", f"{old_main}^{{tree}}", "-m", "detached root")
    with oneshot_slice.at("S2"):
        _, bad = build._tested_anchor(s2_tree, {**oneshot_spec.spec_of(REPO), "oneshot": {
            **oneshot_spec.spec_of(REPO)["oneshot"], "design_head": unrelated,
            "slices": [{**x, "slice_base": unrelated} if x["id"] == "S2" else x for x in o()["slices"]]}},
            {**oneshot_spec.spec_of(REPO)["oneshot"], "design_head": unrelated,
             "slices": [{**x, "slice_base": unrelated} if x["id"] == "S2" else x for x in o()["slices"]]})
    assert f"git merge-base --is-ancestor {unrelated} HEAD" in bad
    assert f"cwd={s2_tree}" in bad and "exit=1" in bad and "stderr=" in bad


def _inherited_pin_proposal(checkout, monkeypatch):
    tree, name = checkout.tree, "tests/test_inherited.py"
    write(tree, name, "def test_original(): assert retired()\n")
    base = commit(tree, "Original contract")
    write(tree, "docs/design/backend.md", "Revised requirement\n")
    design = commit(tree, "Revise the design")
    write(tree, name, "def test_original(): assert replacement()\n")
    candidate = commit(tree, "Correct the inherited example")
    save_slice(REPO, "S1", status="merged", stage="merged", contract=[name], merge={"commit": base})
    save_slice(REPO, "S2", status="active", stage="tests", worktree=str(tree), branch=oneshot.BRANCH,
               slice_base=base, base=base, stopped={"reason": "block"}, working=None)
    proposal = {"ts": 1000, "escalation": {"target": name + "::test_original"},
                "answer": {"kind": "person", "proposed": "spec-update",
                           "value": {"scope": "maintenance", "kind": "server", "reason": "Correct pin handling"}}}
    oneshot_spec.saved(REPO, oneshot={"design_head": design, "active_slice": "S2"}, escalations=[proposal])
    sent = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: sent.append((oneshot_slice.lane(), stage)))
    approval = {"candidate": candidate, "path": name, "design_head": design,
                "before": git(tree, "rev-parse", f"{base}:{name}"), "after": git(tree, "rev-parse", f"HEAD:{name}")}
    return approval, sent


def test_ready_maintenance_resume_binds_existing_owner_action(sliced, monkeypatch):  # noqa: F811
    from fastapi import HTTPException
    from main import update

    approval, sent = _inherited_pin_proposal(sliced, monkeypatch)
    oneshot_stuck.apply(REPO, oneshot_stuck.Shown(ts=1000))
    action = o()["told"][-1]
    handoff = active()["stopped"]["handoff_id"]
    monkeypatch.setattr(update, "STARTED", "updated-server")
    request = dict(ts=1000, mode="build", inherited_pin=approval)
    with pytest.raises(HTTPException) as stale:
        oneshot_stuck.apply(REPO, oneshot_stuck.Shown(**request, handoff_id=handoff - 1))
    assert stale.value.status_code == 409 and not sent and o()["told"] == [action]
    oneshot_stuck.apply(REPO, oneshot_stuck.Shown(**request, handoff_id=handoff))
    recorded, = o()["told"]
    grant = recorded.pop("inherited_pin")
    assert recorded == action and grant["after"] == approval["after"] and grant["proposal_ts"] == 1000
    assert sent == [("S2", "tests")]


def test_owner_approves_one_inherited_blob_through_tests(sliced, monkeypatch):  # noqa: F811
    approval, sent = _inherited_pin_proposal(sliced, monkeypatch)
    tree, name = sliced.tree, approval["path"]
    oneshot_stuck.apply(REPO, oneshot_stuck.Shown(ts=1000, mode="build", inherited_pin=approval))
    assert sent == [("S2", "tests")]
    write(tree, "test_s2.py", "def test_a_month_lists_its_spendings(): assert False\n")
    commit(tree, "Prepare the new test")
    write(tree, "notes.txt", "unrelated pending work")
    final = told(["test_s2.py"], command="pytest --junitxml={report}")
    found = [("test_s2", "test_a_month_lists_its_spendings", "test_s2.py", "failure")]
    monkeypatch.setattr(build, "junit", lambda *a, **kw: found)
    with oneshot_slice.at("S2"):
        current, run = oneshot_spec.spec_of(REPO), Turn()
        approved = (tree / name).read_bytes()
        write(tree, name, "def test_original(): pass\n")
        with pytest.raises(build.ProtocolRefusal, match=name):
            build.fix_turn(tree, run, current, "tests", final)
        (tree / name).write_bytes(approved)
        assert build.fix_turn(tree, run, current, "tests", final) is None
        assert build.tested(tree, run, current, final) == ""
        assert name in active()["contract"] and active()["stage"] == "build"
        assert git(tree, "status", "--porcelain") == "?? notes.txt"


def test_retire_only_one_inherited_model_without_moving_tests(sliced, monkeypatch):  # noqa: F811
    from fastapi import HTTPException
    from test_oneshot_proposal_arbiter import manifest

    tree, name = sliced.tree, "setup-manifest.json"
    retired, kept = (json.loads(manifest(digest))["oneshot"][0] for digest in ("a" * 64, "b" * 64))
    write(tree, name, json.dumps({"version": 1, "oneshot": [retired, kept]}))
    base = commit(tree, "Initial dependencies")
    write(tree, "docs/design/backend.md", "Retire one model\n")
    design = commit(tree, "Revise the design")
    write(tree, "test_s2.py", "def test_second(): assert app()\n")
    tests = commit(tree, "Pin second suite")
    cases = [["tests", "test_second", "test_s2.py"]]
    save_slice(REPO, "S1", status="merged", stage="merged", contract=[name], merge={"commit": base})
    save_slice(REPO, "S2", status="active", stage="build", worktree=str(tree), branch=oneshot.BRANCH,
               slice_base=base, base=base, stopped={"reason": "block"}, working=None, tests_head=tests,
               contract=["test_s2.py"], cases=cases, gate="pytest")
    proposal = {"ts": 1000, "escalation": {"target": name},
                "answer": {"kind": "person", "proposed": "spec-update",
                           "value": {"scope": "maintenance", "kind": "server", "reason": "Update dependency pin"}}}
    oneshot_spec.saved(REPO, oneshot={"design_head": design, "active_slice": "S2"}, escalations=[proposal])
    sent = []
    monkeypatch.setattr(build, "send", lambda repo, stage, text: sent.append((oneshot_slice.lane(), stage)))

    def approve(row):
        write(tree, name, json.dumps({"version": 1, "oneshot": [row]}))
        pin = {"candidate": commit(tree, "Remove model"), "path": name, "design_head": design, "tests_head": tests,
               "before": git(tree, "rev-parse", f"{base}:{name}"), "after": git(tree, "rev-parse", f"HEAD:{name}"),
               "retire_sha256": retired["model"]["sha256"]}
        oneshot_stuck.apply(REPO, oneshot_stuck.Shown(ts=1000, mode="build", inherited_pin=pin))

    with pytest.raises(HTTPException, match="나머지 의존성"):
        approve({**kept, "model": {**kept["model"], "bytes": 7}})
    assert not sent and not o().get("told")
    approve(kept)
    assert sent == [("S2", "build")] and active()["tests_head"] == tests and active()["cases"] == cases
    with oneshot_slice.at("S2"):
        current = oneshot_spec.spec_of(REPO)
        assert build.fix_turn(tree, Turn(), current, "build", "") is None
        assert build.pinned(tree, current["oneshot"]) == ""
        write(tree, "docs/design/backend.md", "Owner revised the spending list\n")
        revised = commit(tree, "Record the later design")
        oneshot_spec.saved(REPO, oneshot={"design_head": revised, "stage": "tests"})
        write(tree, "test_s2.py", "def test_a_month_lists_its_spendings(): assert False\n")
        current, run = oneshot_spec.spec_of(REPO), Turn()
        final = told(["test_s2.py"], command="pytest --junitxml={report}")
        approved = (tree / name).read_bytes()
        write(tree, name, manifest("c" * 64))
        assert name in build.pinned(tree, current["oneshot"])
        (tree / name).write_bytes(approved)
        assert build.fix_turn(tree, run, current, "tests", final) is None
        found = [("test_s2", "test_a_month_lists_its_spendings", "test_s2.py", "failure")]
        monkeypatch.setattr(build, "junit", lambda *a, **kw: found)
        assert build.tested(tree, run, current, final) == ""
        assert active()["tests_head"] != tests and name in active()["contract"]
        first_update = active()["tests_head"]
        write(tree, "docs/design/backend.md", "Owner revised the spending list again\n")
        oneshot_spec.saved(REPO, oneshot={"design_head": commit(tree, "Second revision"), "stage": "tests"})
        write(tree, "test_s2.py", "def test_a_month_lists_its_spendings(): assert list_month()\n")
        current, run = oneshot_spec.spec_of(REPO), Turn()
        assert build.fix_turn(tree, run, current, "tests", final) is None
        assert build.tested(tree, run, current, final) == ""
        assert active()["tests_head"] != first_update and name in active()["contract"]
        # An older server already accepted this test commit without carrying the manifest forward.
        current = oneshot_spec.saved(REPO, oneshot={"contract": ["test_s2.py"]})
        assert build.fix_turn(tree, Turn(), current, "build", "") is None
        state = current["oneshot"]
        assert not build.pinned(tree, state)
        oneshot_spec.saved(REPO, oneshot=build.oneshot_pins.retained_contract(state))
        assert active()["contract"] == ["test_s2.py", name]
        assert o()["told"][-1]["inherited_pin"]["design_head"] == design
        assert o()["told"][-1]["inherited_pin"]["tests_head"] == tests
        write(tree, name, manifest("d" * 64))
        assert name in build.pinned(tree, state)
    pins = oneshot_slice._pins([o()["slices"][0], {**active(), "merge": {"commit": "merged", "at": 2}}])
    assert [p["commit"] for p in pins if name in p["contract"]] == ["merged"]


def test_inherited_runtime_adds_only_active_consumers_and_pins_omitted_manifest(sliced, monkeypatch):  # noqa: F811
    from test_oneshot_proposal_arbiter import manifest

    tree, name = sliced.tree, "setup-manifest.json"
    value = json.loads(manifest())
    model = value["oneshot"][0]
    value["oneshot"].append({"need": "N2", "tests": ["T1", "T5"], "environment": ".venv"})
    write(tree, name, json.dumps(value))
    base = commit(tree, "Inherited runtime")
    save_slice(REPO, "S1", status="merged", stage="merged", contract=[name], merge={"commit": base})
    save_slice(REPO, "S2", status="active", stage="tests", worktree=str(tree), branch=oneshot.BRANCH,
               slice_base=base, base=base, working=None)
    oneshot_spec.saved(REPO, oneshot={"design_head": base, "active_slice": "S2"})
    write(tree, "test_s2.py", "def test_a_month_lists_its_spendings(): assert False\n")
    final = told(["test_s2.py"], command="pytest --junitxml={report}")
    with oneshot_slice.at("S2"):
        current, run = oneshot_spec.spec_of(REPO), Turn()
        value["oneshot"][1]["tests"].insert(1, "T2")
        model["tests"].append("T3")
        write(tree, name, json.dumps(value))
        commit(tree, "Unassigned consumer")
        with pytest.raises(build.ProtocolRefusal, match=name):
            build.fix_turn(tree, run, current, "tests", final)
        model["tests"][-1] = "T2"
        write(tree, name, json.dumps(value))
        commit(tree, "Register the assigned test")
        assert build.fix_turn(tree, run, current, "tests", final) is None
        found = [("test_s2", "test_a_month_lists_its_spendings", "test_s2.py", "failure")]
        monkeypatch.setattr(build, "junit", lambda *a, **kw: found)
        assert build.tested(tree, run, current, final) == ""
        assert name in active()["contract"] and name not in active()["runner_config"]
        model["model"]["bytes"] += 1
        write(tree, name, json.dumps(value))
        assert name in build.pinned(tree, oneshot_spec.spec_of(REPO)["oneshot"])


def test_shared_runner_config_edit_during_tests_does_not_trigger_cross_slice_fix(project):
    ns = project
    tree, _, _ = prepare(ns)
    shared = "scripts/run-contract-tests.mjs"
    save_slice(REPO, "S1", contract=[*oneshot_slice.find(spec(), "S1")["contract"], shared],
               runner=f"node {shared} {{report}}", runner_config=[shared])
    save_slice(REPO, "S2", stage="tests", tests_head="", contract=[])
    write(tree, shared, "console.log('added s2 target');\n")
    commit(tree, "Register S2 tests in shared runner")
    runner = f'```oneshot-runner\n{{"command": "node {shared} {{report}}", "contract": ["test_s2.py"], "config": ["{shared}"]}}\n```'
    with oneshot_slice.at("S2"):
        assert build.fix_turn(tree, Turn(), oneshot_spec.spec_of(REPO), "tests", runner) is None
        assert active()["id"] == "S2" and not o().get("fixes")
        write(tree, "test_s1.py", "# touched exclusive S1 contract\n")
        with pytest.raises(build.ProtocolRefusal, match="test_s1.py"):
            build.fix_turn(tree, Turn(), oneshot_spec.spec_of(REPO), "tests", runner)
        assert active()["id"] == "S2" and not o().get("fixes")


def test_landed_squash_merge_advances_design_head_for_later_slices_and_leak_scan(project):
    from main import oneshot_needs
    ns = project
    sq = _squash_merge_slice1(ns, "test_s1.py", "def test_spending_adds_to_the_total(): assert True\n")
    assert o()["design_head"] == sq.squash
    s2 = oneshot_slice.find(spec(), "S2")
    s2_tree = Path(s2["worktree"])
    with oneshot_slice.at("S2"):
        assert oneshot_needs.leaked(s2_tree, oneshot_spec.spec_of(REPO), {"SUPER_SECRET": "API_KEY"}, "done") == ""


def test_untracked_receipted_indexes_and_managed_claude_settings_allow_main_ff(project):
    import apply
    from common import indexes
    ns = project
    base = git(ns.repo, "rev-parse", "main")

    # Advance origin/main with a markdown document commit so a stale receipt HEAD differs from HEAD.
    other = ns.repo.parent / "other-docs"
    git(ns.repo, "worktree", "add", "-q", "-b", "advance-docs", str(other), base)
    try:
        write(other, "docs/guide.md", "# Updated guide\n")
        advanced = commit(other, "Update docs on main")
        git(other, "push", "-q", "origin", "advance-docs:main")
    finally:
        git(ns.repo, "worktree", "remove", "--force", str(other))
        git(ns.repo, "branch", "-D", "advance-docs")

    # Untracked wiki indexes matching their receipt from an older commit stay clean.
    corpus = '{"docs": ["a"]}\n'
    graph = '{"nodes": []}\n'
    write(ns.repo, ".wiki/corpus.json", corpus)
    write(ns.repo, ".wiki/graph.json", graph)
    indexes.record(ns.repo, {".wiki/corpus.json": corpus, ".wiki/graph.json": graph}, base)
    assert not specs.dirty(ns.repo)

    # Modifying an untracked index breaks its receipt and blocks _forward, naming the file.
    write(ns.repo, ".wiki/corpus.json", '{"docs": ["edited"]}\n')
    assert specs.dirty(ns.repo)
    notes = build._forward(ns.repo, "main")
    assert notes and ".wiki/corpus.json" in notes[0]
    write(ns.repo, ".wiki/corpus.json", corpus)
    assert not specs.dirty(ns.repo)

    # Untracked wiki-managed .claude/settings.json containing only declared deny rules stays clean.
    rules = sorted(apply.declared()[0])
    write(ns.repo, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")
    assert not specs.dirty(ns.repo)

    # User env or custom deny rules keep .claude/settings.json dirty and block _forward.
    write(ns.repo, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}, "env": {"X": "1"}}) + "\n")
    assert specs.dirty(ns.repo)
    notes = build._forward(ns.repo, "main")
    assert notes and ".claude/settings.json" in notes[0]
    write(ns.repo, ".claude/settings.json", json.dumps({"permissions": {"deny": [*rules, "Bash(custom*)"]}}) + "\n")
    assert specs.dirty(ns.repo)

    # Restoring the managed-only deny rules lets _forward fast-forward main cleanly.
    write(ns.repo, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")
    assert build._forward(ns.repo, "main") == []
    assert git(ns.repo, "rev-parse", "main") == advanced


def test_resume_paused_surfaces_synced_main_error_and_blocking_filename(project):
    ns = project
    prepare(ns)
    old_main = git(ns.repo, "rev-parse", "main")
    fix_path = start_owner_fix(ns)
    write(fix_path, "fixed.py", "FIXED = True\n")
    fix_head = commit(fix_path, "Fix S1")
    git(fix_path, "push", "-q", "origin", active()["branch"])

    # Land F1 on origin/main while local main stays behind with an untracked user file.
    other = ns.repo.parent / "land-f1"
    git(ns.repo, "worktree", "add", "-q", "-b", "land-f1", str(other), old_main)
    try:
        write(other, "fixed.py", "FIXED = True\n")
        landed = commit(other, "Merge F1")
        git(other, "push", "-q", "origin", "land-f1:main")
    finally:
        git(ns.repo, "worktree", "remove", "--force", str(other))
        git(ns.repo, "branch", "-D", "land-f1")

    with oneshot_slice.at("F1"):
        oneshot_spec.saved(REPO, oneshot={
            "stage": "merged", "head": fix_head, "working": None, "stopped": None,
            "merge": {"commit": landed, "base": "main", "at": 1.0, "how": "auto"},
        })
    write(ns.repo, "user_wip.txt", "keep me\n")
    build.resume_paused(REPO, "S2")
    s2 = oneshot_slice.find(spec(), "S2")
    assert s2["stopped"]["reason"] == "fix-merge"
    assert "user_wip.txt" in s2["stopped"]["detail"]
    assert "로컬 `main`" in s2["stopped"]["detail"]
    assert "수정 커밋" not in s2["stopped"]["detail"]

    # Removing the real untracked file lets resume_paused sync main and unblock S2 cleanly.
    (ns.repo / "user_wip.txt").unlink()
    with patch.object(build, "send"):
        build.resume_paused(REPO, "S2")
    assert git(ns.repo, "rev-parse", "main") == landed
    assert oneshot_slice.find(spec(), "S2")["stopped"] is None


def test_prepare_template_ignores_prior_s1_mutations_and_normalizes_remote_calls(project):
    _TEMPLATES.pop(("prepare", False), None)
    save_slice(REPO, "S1", reviews=[{"head": "stale"}], conflicts=[{"key": "sum"}])
    prepare(project)
    s1 = oneshot_slice.find(spec(), "S1")
    assert not s1.get("reviews") and not s1.get("conflicts")
    assert project.remote.calls == []
    save_slice(REPO, "S1", reviews=[{"head": "other"}], conflicts=[{"key": "diff"}])
    prepare(project)
    s1_again = oneshot_slice.find(spec(), "S1")
    assert s1_again == s1 and project.remote.calls == []


def test_orphan_unapproved_fix_dirty_and_rescue_snapshot_ignore_hook_and_managed_files(project):
    import apply
    from main import oneshot_fix, oneshot_pr, oneshot_rescue

    ns = project
    write(ns.repo, ".wiki/.sync", "1700000001")
    git(ns.repo, "add", "-f", ".wiki/.sync")
    approved = commit(ns.repo, "seed sync")

    rules = sorted(apply.declared()[0])
    write(ns.repo, ".wiki/.sync", "1799999999")
    write(ns.repo, ".claude/settings.json", json.dumps({"permissions": {"deny": rules}}) + "\n")

    assert oneshot_spec._orphan_paths(ns.repo) == ([], [])
    assert oneshot_fix._dirty_lines(specs.sh, ns.repo) == []
    assert oneshot_rescue.dirty_snapshot(ns.repo)[0] == []
    pr_spec = {"desktop_build": {"head": approved}, "intent": {"kind": "desktop", "kinds": ["desktop"]}}
    assert oneshot_pr.unapproved(ns.repo, pr_spec, approved, {}) == []

    # Real user edit and user-modified .claude/settings.json remain visible to all four checks.
    write(ns.repo, "real_edit.txt", "keep\n")
    assert oneshot_spec._orphan_paths(ns.repo) == ([], ["real_edit.txt"])
    assert oneshot_fix._dirty_lines(specs.sh, ns.repo) == ["?? real_edit.txt"]
    assert oneshot_rescue.dirty_snapshot(ns.repo)[0] == ["?? real_edit.txt"]
    assert oneshot_pr.unapproved(ns.repo, pr_spec, approved, {}) == ["real_edit.txt"]
    write(ns.repo, ".claude/settings.json", json.dumps({"permissions": {"deny": [*rules, "Bash(custom*)"]}}) + "\n")
    assert oneshot_pr.unapproved(ns.repo, pr_spec, approved, {}) == [".claude/settings.json", "real_edit.txt"]
