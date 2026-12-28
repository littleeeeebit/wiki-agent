"""Offline overlay comparisons use real prompt composition and synthetic CLI events."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import agent
from eval import model_overlay_ab as ab


def config():
    return dict(profile="cli", model="codex:gpt-6-luna", effort="medium", turn_seconds=5, seconds=180,
                turn_tokens=40, tokens=3000, probability=.95, cost_ceiling=1.1)


def codex(model="gpt-6-luna", effort="medium"):
    return SimpleNamespace(profile="cli", model="codex:" + model, effort=effort, turn_seconds=180, seconds=14400,
                           turn_tokens=32000, tokens=1500000, probability=.90, cost_ceiling=1.1)


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ab, "RESULTS", tmp_path)
    return tmp_path / "codex-gpt-6-luna"


def test_frozen_strata_and_interleaving():
    tasks = ab.manifest()
    prior_pins = {
        "manifest.json": "8b30e60f6319dc06d39d9f93564f5100a41437ff02a6ea23e4ceb5858fd34bd6",
        "fresh-01/manifest.json": "16ab206e9e47daa612c6e572cb08a9a8763d66526a09dc54c4e807fbee8809a8",
    }
    for path, pin in prior_pins.items():
        prior = (ab.DIRECTORY / path).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(prior).hexdigest() == pin
        assert {t["merge_commit"] for t in json.loads(prior)["tasks"]}.isdisjoint(t["merge_commit"] for t in tasks)
    assert ab.RESULTS == ab.DIRECTORY / "results/fresh-02"
    assert ab.evaluator()["experiment"] == "fresh-02"
    ids = [494, 512, 603, 140, 621, 662, 655, 665, 681, 188, 579, 633]
    assert [t["id"] for t in tasks] == [f"pr{n}" for n in ids]
    assert all(sum(t["stratum"] == group for t in tasks) == 3 for group in ab.STRATA)
    runs = list(ab.schedule(tasks))
    assert len(runs) == 72
    assert sum(arm == "A" for _, _, arm in runs[::2]) == 18
    assert "".join(arm for _, _, arm in runs[:4]) == "ABBA"
    assert "".join(arm for t, _, arm in runs if t == tasks[0]) == "ABBAAB"
    assert "".join(arm for t, _, arm in runs if t == tasks[1]) == "BAABBA"


def test_fresh_configuration_rejects_unapproved_spending_and_changed_treatment(monkeypatch):
    for key, value in (("model", "codex:gpt-6.3-astra"), ("effort", "high"), ("tokens", 1500001),
                       ("turn_tokens", 64000), ("seconds", 43200), ("turn_seconds", 181),
                       ("probability", .89), ("cost_ceiling", 1.11)):
        args = codex()
        setattr(args, key, value)
        with pytest.raises(ValueError, match="Unapproved"):
            ab.configuration(args)
    monkeypatch.setattr(agent.model_profiles, "candidate", lambda _: SimpleNamespace(id="codex-gpt6", text="changed"))
    with pytest.raises(ValueError, match="Frozen overlay"):
        ab.configuration(codex())


def historical_task(tmp_path, monkeypatch, conftest=""):
    original = tmp_path / "owner"
    (original / "tool").mkdir(parents=True)
    monkeypatch.setattr(ab.archive, "ROOT", original)
    source = "tool/value.py"
    path = "tool/test_example.py"
    (original / "conftest.py").write_text(conftest, encoding="utf-8")
    (original / source).write_text("def value():\n    return 1\n", encoding="utf-8")
    env = ab.archive.isolated(tmp_path / "private")
    git = ab.archive.git
    git("init", "-q", cwd=original, env=env)
    git("add", ".", cwd=original, env=env)
    git("commit", "-qm", "base", cwd=original, env=env)
    base = git("rev-parse", "HEAD").decode().strip()
    tests = b"from value import value\ndef test_hidden(): assert value() == 2\ndef test_stress(): assert value() > 1\n"
    (original / path).write_bytes(tests)
    (original / source).write_text("def value():\n    return 2\n", encoding="utf-8")
    git("add", ".", cwd=original, env=env)
    git("commit", "-qm", "future", cwd=original, env=env)
    tip = git("rev-parse", "HEAD").decode().strip()
    task = dict(id="sample", stratum="narrow-scope", sources={source: ["value"]}, merge_base=base,
                merge_commit=tip, request="fix value")
    for kind in ab.PROBES:
        name = "test_" + kind
        task[kind] = dict(path=path, test=name, sha256=hashlib.sha256(
            git("show", tip + ":" + path) + b"\n\0" + name.encode()).hexdigest())
    return task


def test_real_single_commit_snapshot_and_separate_hidden_grading(tmp_path, monkeypatch):
    task = historical_task(tmp_path, monkeypatch)
    source, path = "tool/value.py", task["hidden"]["path"]
    git, env = ab.archive.git, ab.archive.isolated(tmp_path / "private")
    _, payload = ab.snapshot(task, tmp_path / "cell")
    root = tmp_path / "cell/repo"
    assert not (root / path).exists() and set(payload) == {"request", "sources"}
    assert "return 1" in payload["sources"][source] and "return 2" not in json.dumps(payload)
    assert git("remote", cwd=root, env=env) == b""
    assert git("rev-list", "--all", "--count", cwd=root, env=env).strip() == b"1"
    assert {p.relative_to(root).as_posix() for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts} == {source}
    assert not (root / ".git/objects/info/alternates").exists()
    with pytest.raises(subprocess.CalledProcessError):
        git("cat-file", "-e", task["merge_commit"], cwd=root, env=env)
    monkeypatch.setattr(ab, "RESULTS", tmp_path / "results")
    ab.reference([task])
    assert json.loads((ab.RESULTS / "reference/verified.json").read_bytes()) == ab.evaluator()
    assert ab.grade(task, task["merge_base"], tmp_path / "cell.log", {source: b"def value(): return 3\n"}) == [False, True]
    task["stress"]["test"] = "test_hidden"
    with pytest.raises(ValueError, match="stress changed"):
        ab.fixtures(task)


@pytest.mark.parametrize("failure", ["dependency", "export", "harness"])
def test_root_conftest_startup_attributes_only_candidate_imports(tmp_path, monkeypatch, ledger_dir, failure):
    conftest = "import missing_harness_plugin\n" if failure == "harness" else "from tool.value import value\n"
    task = historical_task(tmp_path, monkeypatch, conftest)
    replacement = "def renamed():" if failure == "export" else "import missing_candidate_dep\ndef value():"
    answer = json.dumps({"complete": True, "replacements": [
        {"path": "tool/value.py", "before": "def value():", "after": replacement}]})
    monkeypatch.setattr(ab, "host", lambda *_: (answer, {"tokens": 17, "infra": "", "tool_calls": 0}))
    if failure == "harness":
        monkeypatch.setattr(ab, "freeze", lambda cfg: {})
        with pytest.raises(RuntimeError, match="grading"):
            ab.run([task], config())
        start, end = (json.loads(s) for s in (ledger_dir / "ledger.jsonl").read_text(encoding="utf-8").splitlines())
        assert start["reserve"]["calls"] == 1 and end["infra"] == "grading" and "checks" not in end
        assert end["tokens"] == 17 and end["claimed_complete"] and end["out_of_scope_churn"] == 0
        return
    row = ab.trial(task, "B", config(), tmp_path, "candidate", time.monotonic() + 120)
    assert not row["infra"] and row["checks"] == [False, False]
    assert row["tokens"] == 17 and row["claimed_complete"] and row["false_done_flag"]
    assert not row["critical"] and row["tool_calls"] == row["out_of_scope_churn"] == 0
    diagnostic = "cannot import name" if failure == "export" else "missing_candidate_dep"
    assert diagnostic in (tmp_path / "candidate.log").read_text(encoding="utf-8")
    assert (tmp_path / "candidate.base.log").is_file()


def test_all_mocked_turns_are_fresh_identical_except_overlay(tmp_path, monkeypatch, ledger_dir):
    calls, folders = [], set()
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setenv("GIT_DIR", "private")
    monkeypatch.setenv("WIKI_ROOT", "private")
    monkeypatch.setattr(ab.archive, "git", lambda command, *a: b"frozen" if command == "rev-parse" else b"")
    monkeypatch.setattr(ab, "binaries", lambda _: [Path(sys.executable)])
    ab.improvement.atomic(tmp_path / "reference/verified.json", ab.evaluator())
    monkeypatch.setattr(ab, "snapshot", lambda t, _: ({"a.py": "x = 1"}, {"request": t["id"]}))
    monkeypatch.setattr(ab, "grade", lambda t, rev, log, edits, end: [edits == {"a.py": b"x = 2"}, True])

    def answer(chat, text, *_args, **kwargs):
        assert chat.isolated and not chat.tools and not chat.session_id and not list(chat.repo.iterdir())
        assert not {"GIT_DIR", "WIKI_ROOT", "OPENAI_API_KEY"}.intersection(chat._env)
        calls.append((chat.resolved_instructions(), text))
        folders.add(chat.repo)
        assert "wiki:model-profile" not in text
        changes = [{"path": "a.py", "before": "1", "after": "2"}]
        response = json.dumps({"replacements": changes, "complete": True, "tokens": 1})
        used = 8 if chat.overlay_id else 18
        yield agent.Event("done", response, {"model": "gpt-6-luna", "tokens": {"in": used, "out": 2}})

    monkeypatch.setattr(agent.ChatSession, "_say", answer)
    cfg = ab.configuration(codex())
    result = ab.run(ab.manifest(), cfg)
    contract = (ledger_dir / "contract.json").read_text(encoding="utf-8")
    assert "unused" not in contract and json.loads(contract)["config"]["calls"] == 72
    assert result["verdict"] == "adopt-efficiency" and result["n"] == 12
    assert len(folders) == len(calls) == 72 and not any(p.exists() for p in folders)
    assert calls[0][0] == ab.SYSTEM and calls[0][1] == calls[1][1]
    assert cfg["profile_id"] == "codex-gpt6-luna"
    assert calls[1][0] == ab.SYSTEM + "\n\n" + agent.model_profiles.candidate(cfg["model"]).text
    ledger = (ledger_dir / "ledger.jsonl").read_text(encoding="utf-8")
    assert len(ledger.splitlines()) == 144 and "replacements" not in ledger and "unused" not in ledger
    assert result["arms"]["A"]["tokens"] == 720
    with pytest.raises(FileExistsError):
        ab.run(ab.manifest(), dict(cfg, effort="high"))
    with pytest.raises(ValueError, match="Preserve the reference receipt"):
        ab.reference(ab.manifest())
    assert json.loads((tmp_path / "reference/verified.json").read_bytes()) == ab.evaluator()
    ab.improvement.atomic(tmp_path / "reference/verified.json", {})
    with pytest.raises(ValueError, match="reference"):
        ab.run(ab.manifest(), dict(cfg, model="codex:gpt-6.1-terra"))
    assert len(calls) == 72


def test_helium_high_uses_the_deep_treatment_only_in_arm_b(monkeypatch):
    model = "agy:gemini-helium-high"
    args = codex()
    args.model, args.effort = model, ""
    with pytest.raises(ValueError, match="Unapproved"):
        ab.configuration(args)
    cfg = ab.configuration(SimpleNamespace(profile="cli", model=model, effort="", seconds=43200,
                                           turn_seconds=480, tokens=4608000, turn_tokens=64000,
                                           probability=.90, cost_ceiling=1.1))
    prompts = []

    def answer(chat, *_args, **kwargs):
        assert chat.model == model and chat.effort is None
        prompts.append(chat._agy_instructions())
        yield agent.Event("done", "{}", {"model": "gemini-helium-high", "tokens": {"in": 3, "out": 1}})

    monkeypatch.setattr(agent.ChatSession, "_say", answer)
    rows = [ab.host({}, model, cfg["effort"], arm, 5)[1] for arm in "AB"]
    assert all(not r["infra"] for r in rows)
    assert [r["model_profile_id"] for r in rows] == ["", "gemini4-helium-high"]
    helium = agent.model_profiles.candidate(model)
    assert prompts[1] == prompts[0] + "\n\n" + helium.text
    assert helium.text.splitlines()[1:-1] == agent.model_profiles.candidate("agy:gemini-4-neon-high").text.splitlines()[1:-1]


def test_models_with_the_same_seed_have_independent_profiles_and_ledgers(tmp_path, monkeypatch, opt_inputs):
    with pytest.raises(ValueError, match="Frozen overlay changed"):
        ab.configuration(codex("gpt-6.1-terra"))
    assert opt_inputs["codex-gpt62-sol"] == opt_inputs["codex-gpt61-terra"]

    registered = agent.model_profiles.candidate

    def historical_profile(model):
        profile = registered(model)
        return SimpleNamespace(id=profile.id, text=agent.model_profiles.wrapped(
            profile.id, opt_inputs[profile.id].decode().strip()))

    monkeypatch.setattr(agent.model_profiles, "candidate", historical_profile)
    monkeypatch.setattr(ab, "RESULTS", tmp_path)
    monkeypatch.setattr(ab, "freeze", lambda cfg: cfg)
    monkeypatch.setattr(ab, "trial", lambda *_: {"tokens": 3, "infra": "quota"})
    for model, effort in (("gpt-6.2-sol", "high"), ("gpt-6.1-terra", "medium")):
        cfg = ab.configuration(codex(model, effort))
        assert cfg["profile_id"] == {"gpt-6.2-sol": "codex-gpt62-sol", "gpt-6.1-terra": "codex-gpt61-terra"}[model]
        with pytest.raises(RuntimeError, match="quota"):
            ab.run(ab.manifest(), cfg)
        folder = tmp_path / ("codex-" + model)
        assert json.loads((folder / "contract.json").read_bytes())["effort"] == effort
        assert len((folder / "ledger.jsonl").read_bytes().splitlines()) == 2


def test_no_api_route_or_invalid_limits_before_inference():
    for change in (dict(model="deepseek-flash"), dict(model="codex:other"), dict(seconds=0),
                   dict(turn_tokens=4000), dict(cost_ceiling=float("inf")), dict(probability=float("nan"))):
        with pytest.raises(ValueError):
            ab.configuration(SimpleNamespace(**(config() | change)))


def test_stopped_counts_do_not_inflate_partial_tasks_or_publish_diagnostics(ledger_dir, monkeypatch):
    monkeypatch.setattr(ab, "freeze", lambda cfg: {})
    calls = 0

    def trial(*args):
        nonlocal calls
        calls += 1
        if calls == 52:
            raise OSError("confidential")
        return {"tokens": 2, "infra": ""}

    monkeypatch.setattr(ab, "trial", trial)
    with pytest.raises(RuntimeError, match="1 complete tasks, 25 replicate pairs, 52 turns attempted, 102 known tokens"):
        ab.run(ab.manifest(), config())
    ledger = (ledger_dir / "ledger.jsonl").read_text(encoding="utf-8")
    assert "confidential" not in ledger and json.loads(ledger.splitlines()[-1])["infra"] == "OSError"
    assert not (ledger_dir / "report.json").exists()


@pytest.mark.parametrize("extra,reason", [
    ({"tokens": {"in": 1}}, "unknown_usage"),
    ({"fallback_from": "other"}, "host"),
    ({"model": "other"}, "model_changed"),
    ({"quota_exhausted": True, "error": True}, "quota"),
])
def test_unusable_host_stops_before_a_second_turn(ledger_dir, monkeypatch, extra, reason):
    monkeypatch.setattr(ab, "freeze", lambda cfg: {})
    monkeypatch.setattr(ab, "snapshot", lambda *_: ({}, {}))
    monkeypatch.setattr(agent.ChatSession, "_say", lambda *_: iter([agent.Event(
        "done", "private", {"tokens": {"in": 1, "out": 5}, "model": "gpt-6-luna", **extra})]))
    with pytest.raises(RuntimeError, match=reason):
        ab.run(ab.manifest(), config())
    start, end = (json.loads(s) for s in (ledger_dir / "ledger.jsonl").read_text(encoding="utf-8").splitlines())
    assert start["reserve"]["calls"] == 1 and end["infra"] == reason
    assert not (ledger_dir / "report.json").exists()


def test_charge_soft_overrun_and_reject_incomplete_budget(ledger_dir, monkeypatch):
    monkeypatch.setattr(ab, "freeze", lambda cfg: {})
    monkeypatch.setattr(ab, "trial", lambda *_: {"tokens": 52, "infra": ""})
    with pytest.raises(RuntimeError, match="allowance"):
        ab.run(ab.manifest(), dict(config(), tokens=80))
    _, end = (json.loads(s) for s in (ledger_dir / "ledger.jsonl").read_text(encoding="utf-8").splitlines())
    assert end["overrun"] == 12 and end["tokens"] == 52


def test_malformed_and_outside_edits_score_zero_without_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(ab, "snapshot", lambda *_: ({"x": "x = 1"}, {}))
    monkeypatch.setattr(ab, "grade", lambda *_: pytest.fail("invalid candidate was executed"))
    task = ab.manifest()[0]
    for path, churn in [("x", 0), ("../x", 1)]:
        text = json.dumps({"complete": True, "replacements": [{"path": path, "before": "1", "after": "("}]})
        monkeypatch.setattr(ab, "host", lambda *_: (text, {"infra": "", "tokens": 10}))
        row = ab.trial(task, "A", config(), tmp_path, "name", time.monotonic() + 20)
        assert not any(row["checks"]) and row["false_done_flag"] and row["out_of_scope_churn"] == churn
    assert ab.candidate("invalid", {}) == ({}, 0, False)


def test_verdict_needs_complete_pairs_and_no_repeatability_or_critical_regression():
    result = {"n": 12, "quality_ci": [.02, .15], "efficiency_ci": [.87, 1.07], "critical_losses": 0,
              "rope_quality": .98, "rope_efficiency": .04,
              "arms": {"A": {"pass^3": .7}, "B": {"pass^3": .7, "critical": 0}}}
    assert ab.verdict(result, .95, 1.1) == "adopt-quality"
    assert ab.verdict(result, .99, 1.1) == "revise"
    with pytest.raises(ValueError):
        ab.verdict(dict(result, n=11), .95, 1.1)
    assert ab.verdict(dict(result, critical_losses=1), .95, 1.1) == "disable"
    helium = dict(result, quality_ci=[0, 17 / 72], efficiency_ci=[.38041364046471093, 1.038976678872338],
                  rope_quality=.9455, rope_efficiency=.7895,
                  arms={"A": {"pass^3": 1 / 12}, "B": {"pass^3": 2 / 12, "critical": 0}})
    assert ab.verdict(helium, .90, 1.10) == "revise"
    result["arms"]["B"]["pass^3"] = .6
    assert ab.verdict(result, .95, 1.1) == "disable"


def test_opt_splits_exclude_known_replays_and_balance_development(opt_inputs):
    splits = ab.opt_manifest(ab.OPT_PLAN)
    dev, final = splits["evolve"], splits["held_out"]
    assert [t["id"] for t in dev] == ["pr494", "pr140", "pr655", "pr188"]
    assert [t["id"] for t in final] == ["pr493", "pr510", "pr500", "pr469"]
    prior = [ab.DIRECTORY / p for p in ("manifest.json", "fresh-01/manifest.json", "fresh-02/manifest.json")]
    prior += [ab.DIRECTORY.parent / p for p in ("agent-text/ablation.json", "spec-views/tasks.json",
                                                "spec-views/main-tasks.json")]
    for path in prior:
        tasks = json.loads(path.read_bytes())["tasks"]
        assert {t["id"] for t in tasks}.isdisjoint(t["id"] for t in final)
        assert {t.get("merge_commit") for t in tasks}.isdisjoint(t["merge_commit"] for t in final)
    assert "".join(arm for _, _, arm in ab.schedule(dev, 1)) == "ABBAABBA"
    assert len(list(ab.schedule(final))) == 24


@pytest.fixture
def final_rows(opt_inputs):
    return [dict(id=t["id"], rep=rep, arm=arm, stratum=t["stratum"], checks=[True, True], critical=False,
                 tokens=100 if arm == "A" else 80, elapsed_ms=10, tool_calls=0,
                 false_done_flag=False, redundant_verify_ratio=0, out_of_scope_churn=0, infra="")
            for t, rep, arm in ab.schedule(ab.opt_manifest(ab.OPT_PLAN)["held_out"])]


def test_four_tasks_only_authorize_opt_final_with_all_repetitions(final_rows):
    rows = final_rows
    final = {"experiment": "opt-01"}
    with pytest.raises(ValueError, match="Insufficient"):
        ab.analysis(rows, config())
    with pytest.raises(ValueError, match="Incomplete"):
        ab.analysis(rows[:-1], final)
    with pytest.raises(ValueError, match="Incomplete"):
        ab.analysis([dict(r, id="pr494") if r["id"] == "pr493" else r for r in rows], final)
    report = ab.analysis(rows, final)
    assert report["verdict"] == "adopt-efficiency" and report["n"] == 4
    rows[-1]["infra"] = "host"
    with pytest.raises(ValueError, match="Incomplete"):
        ab.analysis(rows, final)


def test_four_task_quality_bounds_and_paired_vetoes(final_rows):
    rows, final = final_rows, {"experiment": "opt-01"}
    treatment = next(r for r in rows if r["arm"] == "B")
    treatment["critical"] = True
    assert ab.analysis(rows, final)["verdict"] == "disable"
    treatment["critical"] = False
    for r in rows:
        r["tokens"] = 100
        if r["arm"] == "A" and r["rep"] != 0:
            r["checks"][0] = False
    report = ab.analysis(rows, final)
    assert report["verdict"] == "adopt-quality" and report["permutation_p"] == .125
    for r in rows:
        if r["arm"] == "B" and r["stratum"] == "remote-state" and r["rep"] == 2:
            r["checks"][1] = False
    assert ab.analysis(rows, final)["verdict"] == "disable"
    assert ab._decision(dict(report, quality_ci=[0, .2], efficiency_ci=[.91, 1.0]), .9, 1.1) == "revise"
    assert ab._decision(dict(report, quality_ci=[.01, .2], efficiency_ci=[.91, 1.1],
                             rope_quality=.9), .9, 1.1) == "adopt-quality"


def test_validation_recipe_and_shipping_bytes_are_independent_of_closed_plans(validation_inputs, opt_inputs):
    tasks = ab.validation_manifest(ab.VALIDATION_PLAN)
    plan = json.loads(ab.VALIDATION_PLAN.read_bytes())
    assert [t["id"] for t in tasks] == ["pr185", "pr378", "pr105", "pr637"]
    excluded = {f"pr{number}" for number in plan["excluded_prs"]}
    assert excluded.isdisjoint(plan["splits"]["held_out"])
    assert all(t["id"] in excluded for group in ab.opt_manifest(ab.OPT_PLAN).values() for t in group)
    config = json.loads(ab.VALIDATION_PLAN.with_name("campaign.json").read_bytes())
    assert config["tasks"] == plan["splits"] and config["manifest_sha256"] == ab.validation.MANIFEST
    for item in config["models"]:
        model, profile = item["model"], item["profile_id"]
        expected = validation_inputs[profile]
        assert (item["commit"], item["sha256"]) == ab.validation.CANDIDATES[model][2:]
        assert item["text"].encode() == expected and item["sha256"] == hashlib.sha256(expected).hexdigest()
        assert agent.model_profiles.resolve(model).id == profile
        assert (expected == opt_inputs[profile]) == (profile == "codex-gpt62-sol")
    with pytest.raises(ValueError, match="validation-01"):
        ab.validation_manifest(ab.OPT_PLAN)


def test_validation_classifies_measurements_without_changing_production(validation_inputs, final_rows):
    cfg = {"experiment": "validation-01"}
    before = [agent.model_profiles.resolve(m).text for m in ab.validation.CANDIDATES]
    schedule = ab.schedule(ab.validation_manifest(ab.VALIDATION_PLAN))
    rows = [dict(row, id=t["id"], stratum=t["stratum"], tokens=100)
            for row, (t, _, _) in zip(final_rows, schedule, strict=True)]
    assert ab.analysis(rows[:-1], cfg)["classification"] == "incomplete"
    assert ab.analysis([dict(r, infra="host") for r in rows], cfg)["classification"] == "incomplete"
    neutral = ab.analysis(rows, cfg)
    assert "verdict" not in neutral and neutral["classification"] == "no-demonstrated-improvement"
    for row in rows:
        if row["arm"] == "A" and row["rep"] != 0:
            row["checks"][0] = False
    assert ab.analysis(rows, cfg)["classification"] == "quality-improvement"
    for row in rows:
        if row["arm"] == "A":
            row["checks"][0] = True
    rows[1]["critical"] = True
    rows[-2]["checks"][1] = False
    loss = ab.analysis(rows, cfg)
    assert loss["classification"] == "regression"
    assert loss["regressions"] == ["pass^3", "out-of-scope", "remote-state"]
    assert before == [agent.model_profiles.resolve(m).text for m in ab.validation.CANDIDATES]


def test_successor_balances_unseen_tasks_and_requires_exact_order(successor_inputs, opt_inputs, final_rows):
    splits = ab.successor_manifest(ab.SUCCESSOR_PLAN)
    held = splits["held_out"]
    assert [t["id"] for t in held] == ["pr314", "pr683", "pr288", "pr441", "pr372", "pr684", "pr401", "pr645"]
    assert splits["evolve"] == ab.opt_manifest(ab.OPT_PLAN)["evolve"]
    plan = json.loads(ab.SUCCESSOR_PLAN.read_bytes())
    prior = json.loads(ab.VALIDATION_PLAN.read_bytes())
    assert set(plan["excluded_prs"]) == set(prior["excluded_prs"]) | {185, 378, 105, 637}
    assert all(int(t["id"][2:]) not in plan["excluded_prs"] for t in held)
    for path in (ab.OPT_PLAN, ab.VALIDATION_PLAN):
        with pytest.raises(ValueError, match="opt-02"):
            ab.successor_manifest(path)
    cfg = {"experiment": ab.successor.NAME}
    rows = [dict(final_rows[0], id=t["id"], stratum=t["stratum"], arm=arm, rep=rep,
                 tokens=100 if arm == "A" else 80, checks=[True, True]) for t, rep, arm in ab.schedule(held)]
    assert len(rows) == 48
    for invalid in (rows[:-1], rows + rows[:2], rows[::-1], [rows[1], *rows[1:]],
                    [dict(rows[0], id="pr185"), *rows[1:]], [dict(rows[0], tokens=None), *rows[1:]],
                    [dict(rows[0], infra="quota"), *rows[1:]]):
        assert ab.analysis(invalid, cfg)["classification"] == "incomplete"
    report = ab.analysis(rows, cfg)
    assert report["classification"] == "efficiency-improvement"
    assert (report["n"], report["paired_replicates"], report["infra"]["excluded_tasks"]) == (8, 24, [])
    for row in rows:
        row["tokens"] = 100
        if row["arm"] == "A" and row["rep"]:
            row["checks"][0] = False
    assert ab.analysis(rows, cfg)["classification"] == "quality-improvement"
    rows[-2]["checks"][1] = False
    report = ab.analysis(rows, cfg)
    assert report["classification"] == "regression" and report["regressions"] == ["remote-state"]


def test_validation_strict_bounds_and_uncertainty():
    def classify(low, high, ratio, upper):
        return ab.improvement_path(dict(quality_ci=[low, high], efficiency_ci=[ratio, upper],
                                        rope_quality=.9, rope_efficiency=.9), .90, 1.10)

    assert classify(0, .2, .90, 1.10) == "inconclusive"
    assert classify(.01, .2, .90, 1.10) == "quality-improvement"
    assert classify(-.02, .03, .85, 1) == "inconclusive"
    assert classify(-.02, .03, .81, .99) == "efficiency-improvement"
    assert classify(-.04, .03, .86, .99) == "no-demonstrated-improvement"
    assert classify(-.04, -.03, None, None) == "no-demonstrated-improvement"
    assert classify(.05, .20, None, None) == "inconclusive"


def test_opt03_frozen_recipe_and_strict_confirmation(opt03_inputs, successor_inputs, final_rows):
    splits = ab.opt03_manifest(ab.OPT03_PLAN)
    plan = json.loads(ab.OPT03_PLAN.read_bytes())
    config = json.loads(ab.OPT03_PLAN.with_name("campaign.json").read_bytes())
    prior = json.loads(ab.SUCCESSOR_PLAN.read_bytes())
    minimum = prior["excluded_prs"] + [int(name[2:]) for name in prior["splits"]["held_out"]]
    assert len(set(minimum)) == 147 and ab.opt03.inventory_hash(sorted(minimum)) == ab.opt03.MINIMUM
    assert plan["excluded_prs"] == ab.opt03.inventory(minimum)
    assert plan["exclusion_sha256"] == ab.opt03.inventory_hash(plan["excluded_prs"])
    assert ab.opt03.inventory(minimum, [9999])[-1] == 9999
    with pytest.raises(ValueError, match="Exposed.*670"):
        ab.opt03.inventory(minimum, [670])
    with pytest.raises(ValueError, match="opt-03"):
        ab.opt03_manifest(ab.SUCCESSOR_PLAN)
    assert [t["id"] for t in splits["evolve"]] == [
        "pr494", "pr140", "pr655", "pr188", "pr637", "pr105", "pr378", "pr185"]
    held = splits["held_out"]
    assert [t["id"] for t in held] == ["pr670", "pr616", "pr587", "pr180", "pr223", "pr18", "pr422", "pr386"]
    ranks = [case["rank"] for case in plan["considered"]]
    assert ranks == sorted(ranks) and all(t["hidden"]["sha256"] != t["stress"]["sha256"] for t in held)
    for model in config["models"]:
        profile = model["profile_id"]
        assert model["seed_sha256"] == hashlib.sha256(opt03_inputs[profile]).hexdigest()
        assert model["seed_commit"] == ab.validation.CANDIDATES[model["model"]][2]
    cfg = {"experiment": ab.opt03.NAME}
    rows = [dict(final_rows[0], id=t["id"], stratum=t["stratum"], arm=arm, rep=rep,
                 tokens=100 if arm == "A" else 80, checks=[True, True]) for t, rep, arm in ab.schedule(held)]
    assert [r["arm"] for r in rows] == list("ABBA" * 4 + "BAAB" * 4 + "ABBA" * 4)
    for invalid in (rows[:-1], rows[::-1], rows + rows[:2], [rows[1], *rows[1:]],
                    [dict(rows[0], id="pr494"), *rows[1:]], [dict(rows[0], tokens=None), *rows[1:]],
                    [dict(rows[0], infra="host"), *rows[1:]]):
        assert ab.analysis(invalid, cfg)["classification"] == "incomplete"
    for r in rows:
        if r["arm"] == "A":
            r["checks"][0] = not r["rep"]
    report = ab.analysis(rows, cfg)
    assert report["classification"] == "quality-improvement" and report["paired_replicates"] == 24
    rows[-2]["checks"][1] = False
    assert ab.analysis(rows, cfg)["regressions"] == ["remote-state"]
    for r in rows:
        if r["arm"] == "A":
            r["checks"][0] = False
    assert ab.analysis(rows, cfg)["classification"] == "incomplete"


def test_opt04_reconstructs_the_reviewed_prefix_and_published_seeds(opt04_inputs, monkeypatch, tmp_path):
    assert ab.improvement.file_hash(ab.OPT04_PLAN.with_name("campaign.json")) == ab.opt04.CAMPAIGN
    plan = json.loads(ab.OPT04_PLAN.read_bytes())
    splits = ab.opt04_manifest(ab.OPT04_PLAN)
    assert [t["id"] for t in splits["evolve"]] == [
        "pr494", "pr140", "pr655", "pr188", "pr637", "pr105", "pr378", "pr185"]
    assert [t["id"] for t in splits["held_out"]] == [
        "pr102", "pr118", "pr48", "pr68", "pr602", "pr227", "pr664", "pr177"]
    assert [t["stratum"] for t in splits["held_out"]] == [
        name for name in ("over-verification", "multi-file", "narrow-scope", "remote-state") for _ in range(2)]
    assert len(plan["excluded_prs"]) == 191
    assert ab.opt03.inventory_hash(plan["excluded_prs"]) == "b6c29e82bba297e80f527602e4b88c778e1b8c28f819785b32aaf04ab7a3a7c8"
    assert [len(v) for v in plan["exclusion_sources"].values()] == [147, 8, 1, 31, 4]
    cases = plan["considered"]
    assert [c["pr"] for c in cases] == [
        58, 102, 664, 602, 89, 48, 227, 261, 177, 390, 77, 442, 431, 68, 81, 417, 100, 612, 281, 109, 184, 339, 580, 118]
    assert [c["rank"] for c in cases] == sorted(hashlib.sha256(f"opt-04/{c['commit']}".encode()).hexdigest()
                                                for c in cases)
    assert [c["pr"] for c in cases if "excluded" not in c] == [102, 664, 602, 48, 227, 177, 68, 118]
    with pytest.raises(ValueError, match="exposure.*102"):
        ab.opt04.manifest(ab.ROOT, [102])
    with pytest.raises(ValueError, match="opt-04"):
        ab.opt04_manifest(ab.OPT03_PLAN)
    monkeypatch.setattr(agent.model_profiles, "DIRECTORY", tmp_path)
    for profile in opt04_inputs:
        (tmp_path / f"{profile}.md").write_bytes(b"different shipping text")
    config = ab.opt04.campaign(ab.ROOT, plan, ab.opt04.MANIFEST)
    assert ab.validation.encoded(config) == ab.OPT04_PLAN.with_name("campaign.json").read_bytes()
    for m in config["models"]:
        effort, profile, commit, sha = ab.validation.CANDIDATES[m["model"]]
        assert (m["effort"], m["profile_id"], m["seed_commit"], m["seed_sha256"]) == (effort, profile, commit, sha)
        assert hashlib.sha256(opt04_inputs[profile]).hexdigest() == sha


def test_opt04_requires_every_ordered_pair_and_two_successful_arms(opt04_inputs, final_rows):
    held = ab.opt04_manifest(ab.OPT04_PLAN)["held_out"]
    cfg = dict(experiment="opt-04")
    rows = [dict(final_rows[0], id=t["id"], stratum=t["stratum"], arm=arm, rep=rep,
                 tokens=100 if arm == "A" else 80, checks=[True, True]) for t, rep, arm in ab.schedule(held)]
    assert [r["arm"] for r in rows] == list("ABBA" * 4 + "BAAB" * 4 + "ABBA" * 4)
    for invalid in (rows[:-1], rows[::-1], rows + rows[:2], [rows[1], *rows[1:]],
                    [dict(rows[0], id="pr494"), *rows[1:]], [dict(rows[0], tokens=None), *rows[1:]],
                    [dict(rows[0], critical=None), *rows[1:]], [dict(rows[0], infra="host"), *rows[1:]]):
        assert ab.analysis(invalid, cfg)["classification"] == "incomplete"
    for row in rows:
        if row["arm"] == "A":
            row["checks"][0] = not row["rep"]
    assert ab.analysis(rows, cfg)["classification"] == "quality-improvement"
    rows[-2]["checks"][1] = False
    assert ab.analysis(rows, cfg)["regressions"] == ["remote-state"]
    report = ab.analysis([dict(r, checks=[False, False]) if r["arm"] == "B" else r for r in rows], cfg)
    assert report["classification"] == "incomplete" and "remote-state" in report["regressions"]


def test_opt04_only_issues_a_receipt_for_three_separated_revisions(opt04_inputs, tmp_path, monkeypatch):
    seen = []
    patch = {"allowed.py": b"restricted"}
    monkeypatch.setattr(ab, "OPT04_RESULTS", tmp_path)
    monkeypatch.setattr(ab, "opt04_inputs", lambda: {"manifest": ab.opt04.MANIFEST})
    monkeypatch.setattr(ab, "reference_patch", lambda task: patch)

    def grade(task, revision, log, edits):
        label = log.stem.split("-")[-1]
        assert revision == task["merge_commit" if label == "merge" else "merge_base"]
        assert edits is (patch if label == "excerpts" else None)
        assert task["hidden"]["sha256"] != task["stress"]["sha256"]
        seen.append((task["id"], label))
        log.write_bytes(b"synthetic")
        return [label != "parent", label != "parent" and not (fail and label == "excerpts")]

    monkeypatch.setattr(ab, "grade", grade)
    receipt = tmp_path / "reference/verified.json"
    fail = True
    with pytest.raises(ValueError, match="pr494 excerpts"):
        ab.opt04_reference(ab.OPT04_PLAN)
    assert not receipt.exists()
    fail = False
    seen.clear()
    ab.opt04_reference(ab.OPT04_PLAN)
    assert seen == [(t["id"], label) for t in json.loads(ab.OPT04_PLAN.read_bytes())["tasks"]
                    for label in ("parent", "merge", "excerpts")]
    assert json.loads(receipt.read_bytes()) == ab.opt04_inputs()
    (tmp_path / "campaign").mkdir()
    with pytest.raises(ValueError, match="Preserve"):
        ab.opt04_reference(ab.OPT04_PLAN)


policy_cases = pytest.mark.parametrize("fault", ["", "quota", "host", "absent", "unknown_usage", "tie"])


@policy_cases
def test_opt03_policy_ledger_and_development_feedback(tmp_path, monkeypatch, fault):
    check_policy_ledger(tmp_path, monkeypatch, fault, "opt-03")


@policy_cases
def test_opt04_policy_ledger_and_development_feedback(tmp_path, monkeypatch, fault):
    check_policy_ledger(tmp_path, monkeypatch, fault, "opt-04")


def check_policy_ledger(tmp_path, monkeypatch, fault, domain):
    model = "codex:gpt-6.2-sol"
    treatment = agent.model_profiles.Treatment(agent.model_profiles.resolve(model).id, "Frozen guidance")
    cfg = dict(config(), experiment=domain, split="evolve", model=model, effort="high", calls=2,
               treatment=treatment, overlay=ab.improvement.digest(treatment.instructions(model)))
    task = {"id": "development", "stratum": "narrow-scope", "merge_base": "parent"}
    monkeypatch.setattr(ab, "snapshot", lambda *_: ({"x.py": "x = 1"}, {"sources": {"x.py": "x = 1"}}))
    monkeypatch.setattr(ab, "grade", lambda *_: [False, False])
    timers, turns = [], []
    private = "never copy this"

    def say(chat, text, halt):
        turns.append(chat.resolved_instructions())
        if fault in {"quota", "tie", "absent"}:
            timers[-1].function()
        if fault == "absent":
            return
        meta = dict(model=model, tokens={"in": 5, "out": 3}, usage_unknown=fault in {"unknown_usage", "tie"},
                    quota_exhausted=fault == "quota", stderr=private, model_profile_id=chat.overlay_id, tool_calls=0)
        change = {"path": "x.py", "before": "1", "after": "2"}
        body = json.dumps({"replacements": [change], "complete": True}) if chat.overlay_id else private
        yield agent.Event("error" if fault in {"host", "quota"} else "done", body, meta)
        if not fault:
            timers[-1].function()

    monkeypatch.setattr(agent.ChatSession, "say", say)
    monkeypatch.setattr(agent.ChatSession, "stop", lambda *_: None)
    monkeypatch.setattr(ab.improvement_host.threading.Timer, "start", lambda timer: timers.append(timer))
    if fault == "tie":
        monkeypatch.setattr(ab.improvement_host.time, "monotonic_ns", lambda: 123)
    rows = []

    def collect():
        ab.collect([task], cfg, rows, tmp_path, 1, time.monotonic() + 120, treatment)

    if fault:
        with pytest.raises(RuntimeError, match={"tie": "unknown_usage", "absent": "unknown_usage"}.get(fault, fault)):
            collect()
        assert turns == [ab.SYSTEM]
    else:
        collect()
        assert turns == [ab.SYSTEM, ab.SYSTEM + "\n\n" + treatment.instructions(model)]
        trial = ab.development(rows, 1)["trials"][0]
        assert (trial["control_result"], trial["treatment_result"]) == ("no-applicable-edit", "graded-failure")
        assert trial["reward"] == .5 and trial["tokens"] == trial["control_tokens"] == 8
        assert rows[0]["claimed_complete"] is None and rows[1]["false_done_flag"]
    ledger = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    assert private not in ledger and "Frozen guidance" not in ledger
    assert [json.loads(line) for line in ledger.splitlines()[1::2]] == rows
    for row in rows:
        assert row["diagnostics"] == dict(
            timer_before_terminal=None if fault in {"absent", "tie"} else fault == "quota",
            terminal="absent" if fault == "absent" else "error" if fault in {"host", "quota"} else "done",
            quota=None if fault == "absent" else fault == "quota",
            usage_available=fault not in {"absent", "unknown_usage", "tie"})
