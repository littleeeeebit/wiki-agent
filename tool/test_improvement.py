"""Real Git and subprocess experiments; no model calls or production evidence."""

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent
import improvement_host
import improvement as engine
from eval import model_overlay_ab as paired
from improvement import Experiment, Refused, admissible, atomic, contract, git, score


ADAPTER = '''import json, os, subprocess, sys
from pathlib import Path
request = json.load(sys.stdin)
fixture = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
stage = sys.argv[1]
root = Path(request["root"])
value = float((root / "setting.txt").read_text(encoding="utf-8"))
usage = {"calls": 1, "tokens": 10}
if stage == "propose":
    label = root.name
    plan = fixture.get("plans", {}).get(label, {"value": 0.8, "hypothesis": "reduce unnecessary context"})
    name = plan.get("path", "setting.txt")
    previous = (root / name).read_text(encoding="utf-8").strip()
    patch = "diff --git a/{0} b/{0}\\n--- a/{0}\\n+++ b/{0}\\n@@ -1 +1 @@\\n-{1}\\n+{2}\\n".format(name, previous, plan["value"])
    result = {"edits": [{"component": plan.get("component", "context_mgmt"),
                        "hypothesis": plan["hypothesis"], "paths": [name]}], "patch": patch}
elif stage == "critic":
    result = {"verdict": "reject" if fixture.get("critic_reject") else "accept", "reasons": ["fixture review"]}
    if fixture.get("critic_mutates"):
        (root / "setting.txt").write_text("0.99\\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "setting.txt"], check=True, capture_output=True)
else:
    reward = 0.1 if request["split"] == "held_out" and value > 0.5 and fixture.get("heldout_regression") else value
    result = {"trials": [{"id": i, "trial": t, "reward": reward, "tokens": fixture.get("trial_cost", 10)}
                         for i in request["ids"] for t in range(request["trials"])],
              "guards": {"integrity": not fixture.get("guard_failure", False)}}
    usage["tokens"] = sum(row["tokens"] for row in result["trials"])
    if fixture.get("missing_trial"):
        result["trials"].pop()
    if fixture.get("mutate_candidate"):
        (root / "setting.txt").write_text("0.99\\n", encoding="utf-8")
if not (fixture.get("unknown_usage") == stage):
    result["usage"] = usage
result["cache"] = os.environ["WIKI_IMPROVEMENT_CACHE"]
print(json.dumps(result))
'''


def repository(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Improvement test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / "setting.txt").write_text("0.5\n", encoding="utf-8")
    (path / "eval").mkdir()
    (path / "eval/rubric.txt").write_text("original\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-m", "Initial synthetic harness")
    return path


@pytest.fixture
def tmp_path(tmp_path_factory):
    # Experiment checkouts sit under a 64-hex owner key; with xdist's `popen-gwN`
    # level the test-named directory pushed them past `git worktree`'s 215 characters.
    return tmp_path_factory.mktemp("t")


@pytest.fixture
def world(tmp_path):
    hub = repository(tmp_path / "hub")
    repo = repository(tmp_path / "left" / "project")
    other = repository(tmp_path / "right" / "project")
    controller = tmp_path / "controller"
    controller.mkdir()
    adapter = controller / "adapter.py"
    adapter.write_text(ADAPTER, encoding="utf-8")
    fixtures = controller / "tasks.json"
    atomic(fixtures, {})
    config = {"schema": "wiki-improvement/1", "model": "fixed-test-policy-v1", "rounds": 3,
              "candidates": 2, "trials": 2, "edits_min": 1, "edits_max": 2,
              "stall_window": 1, "prune_window": 2, "delta": 0.01, "beta0": 0.1, "beta1": 1.0,
              "w_score": 1.0, "w_cost": 1.0, "w_novelty": 0.0,
              "limits": {"seconds": 60, "calls": 100, "tokens": 100_000},
              "caps": {"propose": {"calls": 1, "tokens": 10}, "critic": {"calls": 1, "tokens": 10},
                       "evaluate": {"calls": 1, "tokens": 40}},
              "tasks": {"evolve": ["evolve-a", "evolve-b"], "held_out": ["unseen-x", "unseen-y"]},
              "components": {"context_mgmt": ["setting.txt"], "config": ["eval/"]},
              "guards": ["integrity"], "protected": [], "controller_files": ["tasks.json"],
              "commands": {stage: [sys.executable, str(adapter), stage, str(fixtures)]
                           for stage in ("propose", "critic", "evaluate")}}
    config_path = controller / "experiment.json"

    def make(scope="project", target=None, name="experiment", fixture=None, **changes):
        atomic(fixtures, fixture or {})
        atomic(config_path, {**config, **changes})
        exp = Experiment(target or (hub if scope == "hub" else repo), scope, name,
                         hub=hub, store=tmp_path / "state")
        exp.initialize(config_path)
        return exp

    return SimpleNamespace(hub=hub, repo=repo, other=other, config=config, config_path=config_path,
                           fixtures=fixtures, adapter=adapter, make=make, tmp=tmp_path)


@pytest.mark.parametrize("scope", ["hub", "project"])
def test_complete_cycle_preserves_source_and_hands_off_to_review(world, scope):
    repo = world.hub if scope == "hub" else world.repo
    before = git(repo, "rev-parse", "HEAD")
    exp = world.make(scope=scope, fixture={"plans": {
        "r0-c0": {"value": 0.4, "hypothesis": "use a smaller context"},
        "r0-c1": {"value": 0.8, "hypothesis": "remove irrelevant context"}}})
    state = exp.round()
    assert state["incumbent"]["evaluation"]["score"] == 0.8
    assert [c["verdict"] for c in state["history"]] == ["rejected", "accepted"]
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(repo, "branch", "--show-current") == "main"
    assert not git(repo, "status", "--porcelain")
    for request in (exp.root / "records").glob("*-request.json"):
        assert "unseen-x" not in request.read_text(encoding="utf-8")
    handoff = exp.handoff()
    assert handoff["review_required"] and handoff["gate_required"] and not handoff["deployed"]
    assert git(repo, "rev-parse", handoff["branch"]) == state["incumbent"]["commit"]
    assert exp.read()["held_out"]["phase"] == "passed"
    assert exp.handoff() == handoff
    assert git(repo, "rev-parse", "HEAD") == before
    with pytest.raises(Refused, match="Held-out evidence"):
        exp.round()
    assert all(not f.read_bytes().startswith(b"\xef\xbb\xbf") for f in exp.root.rglob("*.json"))


def test_scope_and_repository_identity_isolate_same_names(world):
    project = world.make()
    other = world.make(target=world.other)
    hub = world.make(scope="hub")
    assert len({p.root for p in (project, other, hub)}) == 3
    assert project.key != other.key
    for scope, repo in (("hub", world.repo), ("project", world.hub)):
        with pytest.raises(Refused, match="Hub experiments"):
            Experiment(repo, scope, "experiment", hub=world.hub, store=world.tmp / "state")
    assert engine.listing(world.repo, hub=world.hub, store=world.tmp / "state")["scope"] == "project"
    result = project.read()
    result["repo_key"] = other.key
    project.save(result)
    with pytest.raises(Refused, match="ownership"):
        project.read()


def test_evaluator_and_manifest_are_pinned(world):
    exp = world.make()
    world.adapter.write_text(ADAPTER + "\n# Changed criterion\n", encoding="utf-8")
    with pytest.raises(Refused, match="frozen input changed"):
        exp.round()
    assert not exp.read()["rounds"]


def test_environment_changes_cannot_be_counted_as_harness_gains(world, monkeypatch):
    exp = world.make()
    monkeypatch.setenv("IMPROVEMENT_TEST_ENVIRONMENT", "different")
    with pytest.raises(Refused, match="environment changed"):
        exp.round()
    assert not exp.read()["rounds"]


def test_hub_candidate_cannot_rewrite_evaluation(world):
    exp = world.make(scope="hub", fixture={"plans": {
        f"r0-c{v}": {"value": "weakened", "path": "eval/rubric.txt", "component": "config",
                     "hypothesis": "weaken the rubric"} for v in range(2)}})
    state = exp.round()
    assert all("cannot edit" in c["reason"] for c in state["history"])
    assert state["incumbent"]["commit"] == state["base"]
    assert not list((exp.root / "records").glob("r0-*-eval-request.json"))


def test_rejected_hypotheses_are_retained_and_not_redrawn(world):
    exp = world.make(fixture={"plans": {f"r{r}-c{v}": {"value": 0.4, "hypothesis": "shorten context"}
                                       for r in range(2) for v in range(2)}})
    first = exp.round()
    second = exp.round()
    assert first["trajectory"] == [0.5, 0.5]
    assert len(second["history"]) == 4
    assert "already rejected" in second["history"][2]["reason"]
    request = json.loads((exp.root / "records/r1-c0-propose-request.json").read_text(encoding="utf-8"))
    assert len(request["history"]) == 2
    assert request["directives"]["stalled"]


def test_critic_runs_before_evaluation_and_rejection_skips_it(world):
    exp = world.make(fixture={"critic_reject": True})
    state = exp.round()
    assert all("critic rejected" in c["reason"] for c in state["history"])
    assert len(list((exp.root / "records").glob("r0-*-critic-result.json"))) == 2
    assert not list((exp.root / "records").glob("r0-*-eval-request.json"))


def test_critic_cannot_change_the_patch_it_accepts(world):
    exp = world.make(fixture={"critic_mutates": True})
    state = exp.round()
    assert all("critic changed" in c["reason"] for c in state["history"])
    assert state["incumbent"]["commit"] == state["base"]


def test_unknown_usage_stops_and_never_resets_allowance(world):
    exp = world.make(fixture={"unknown_usage": "propose"})
    with pytest.raises(Refused, match="usage is missing"):
        exp.round()
    state = exp.read()
    assert state["spent"]["tokens"] == 40
    assert state["stopped"] and state["rounds"][0]["phase"] == "stopped"
    restored = Experiment(world.repo, "project", exp.name, hub=world.hub, store=world.tmp / "state")
    with pytest.raises(Refused, match="usage is missing"):
        restored.round()
    assert restored.read()["spent"] == state["spent"]


def test_budget_exhaustion_is_persisted_across_restart(world):
    exp = world.make(limits={"seconds": 60, "calls": 1, "tokens": 100})
    with pytest.raises(Refused, match="allowance is exhausted"):
        exp.round()
    assert exp.read()["spent"]["calls"] == 1
    assert exp.read()["spent"]["tokens"] == 40


def test_interrupted_call_and_concurrent_operations_are_refused(world):
    exp = world.make()
    with exp.locked():
        with pytest.raises(Refused, match="running operation"):
            with exp.locked():
                pass
    state = exp.read()
    state["active"] = {"stage": "evaluate"}
    exp.save(state)
    with pytest.raises(Refused, match="interrupted with unknown usage"):
        exp.round()


def test_failed_heldout_ends_search_and_prevents_adoption(world):
    exp = world.make(fixture={"heldout_regression": True})
    exp.round()
    with pytest.raises(Refused, match="Held-out validation did not pass"):
        exp.handoff()
    assert exp.read()["held_out"]["phase"] == "failed"
    assert not exp.read()["handoff"]
    with pytest.raises(Refused, match="Held-out evidence"):
        exp.round()


def test_modified_winner_cannot_be_handed_off(world):
    exp = world.make()
    state = exp.round()
    (Path(state["incumbent"]["checkout"]) / "setting.txt").write_text("0.9\n", encoding="utf-8")
    with pytest.raises(Refused, match="checkout changed"):
        exp.handoff()
    assert not exp.read()["held_out"]


def test_context_is_frozen_from_the_owner_only(world):
    (world.repo / ".wiki").mkdir()
    (world.repo / ".wiki/local.md").write_text("Private project invariant\n", encoding="utf-8")
    # The source remains a snapshot input, not a candidate patch or shared rule.
    exp = world.make(context_files=[".wiki/local.md"])
    exp.round()
    request = json.loads((exp.root / "records/r0-c0-propose-request.json").read_text(encoding="utf-8"))
    assert request["context"] == {".wiki/local.md": "Private project invariant\n"}
    with pytest.raises(Refused, match="path escapes"):
        world.make(name="escape", context_files=["../right/project/setting.txt"])


@pytest.mark.parametrize("change", [
    {"limits": {"seconds": 0, "calls": 1, "tokens": 1}},
    {"limits": {"seconds": float("inf"), "calls": 1, "tokens": 1}},
    {"delta": -1}, {"edits_min": 3},
    {"tasks": {"evolve": ["same"], "held_out": ["same"]}},
    {"controller_files": []}, {"commands": {"propose": "python fake.py"}},
    {"caps": {}},
    {"caps": {"propose": {"calls": True, "tokens": 10},
              "critic": {"calls": 1, "tokens": 10}, "evaluate": {"calls": 1, "tokens": 40}}},
    {"caps": {"propose": {"calls": 101, "tokens": 10},
              "critic": {"calls": 1, "tokens": 10}, "evaluate": {"calls": 1, "tokens": 40}}},
    {"components": {"memory": ["../other/"]}},
])
def test_invalid_experiments_cannot_start(world, change):
    # A malformed manifest is rejected before baseline execution.
    world.config_path.write_text(json.dumps({**world.config, **change}), encoding="utf-8")
    with pytest.raises((Refused, ValueError)):
        contract({**world.config, **change}, world.config_path)


def test_complete_denominator_and_unknown_cost_do_not_inflate_scores():
    result = score({"trials": [{"id": "a", "trial": 0, "reward": 1, "tokens": 10}],
                    "guards": {"integrity": True}}, ["a", "b"], 2, ["integrity"])
    assert result["score"] == 0.25 and result["missing"] == 3
    cfg = {"delta": .01, "beta0": .1, "beta1": 1, "w_score": 1, "w_cost": 1, "w_novelty": .1}
    assert not admissible(result, result, 0.25, cfg, 0)[0]
    for rows in ([{"id": "a", "trial": 0, "reward": 1, "tokens": None}],
                 [{"id": "a", "trial": 0, "reward": 1, "tokens": 1}] * 2):
        with pytest.raises(Refused):
            score({"trials": rows}, ["a"], 1, ["integrity"])


def test_selection_applies_noise_cost_novelty_and_noncompensatory_guards():
    cfg = {"delta": .02, "beta0": .1, "beta1": 1, "w_score": 1, "w_cost": 1, "w_novelty": .1}
    base = {"score": .5, "cost": 100, "missing": 0, "guards": {"integrity": True}}
    assert admissible({**base, "score": .6, "cost": 110}, base, .5, cfg, 0)[0]
    assert not admissible({**base, "score": .6, "cost": 200}, base, .5, cfg, 0)[0]
    assert not admissible({**base, "score": .46, "cost": 50}, base, .5, cfg, 1)[0]
    assert admissible({**base, "cost": 90}, base, .5, cfg, 0)[0]
    assert admissible(base, base, .5, cfg, 1)[0]
    assert not admissible({**base, "score": 1, "guards": {"integrity": False}}, base, .5, cfg, 1)[0]


def test_status_route_observes_the_selected_repository(monkeypatch):
    from main import improvements

    repo = Path("selected-project")
    monkeypatch.setattr(improvements, "current_repo", lambda: repo)
    monkeypatch.setattr(improvements.improvement, "listing", lambda target: {"selected": str(target)})
    assert improvements.status() == {"selected": str(repo)}


def test_cli_status_is_read_only(world):
    exp = world.make()
    # CLI scope resolution must work against a real hub while preserving the injected store.
    import improve

    def injected(repo, scope, name):
        return Experiment(repo, scope, name, hub=world.hub, store=world.tmp / "state")

    original = improve.Experiment
    improve.Experiment = injected
    try:
        before = exp.state_file.read_bytes()
        assert improve.main(["--repo", str(world.repo), "--scope", "project", "--name", exp.name, "status"]) == 0
        assert before == exp.state_file.read_bytes()
    finally:
        improve.Experiment = original


def test_insufficient_remaining_tokens_refuse_before_proposal_and_survive_restart(world):
    exp = world.make(limits={"seconds": 60, "calls": 10, "tokens": 45})
    baseline = json.loads((exp.root / "records/baseline-request.json").read_text(encoding="utf-8"))
    assert baseline["limits"]["tokens"] == 40
    with pytest.raises(Refused, match="exhausted"):
        exp.round()
    assert exp.read()["spent"]["tokens"] == 40
    assert not (exp.root / "records/r0-c0-propose-request.json").exists()
    resumed = Experiment(world.repo, "project", exp.name, hub=world.hub, store=world.tmp / "state")
    with pytest.raises(Refused, match="exhausted"):
        resumed.round()


def test_adapter_cap_violation_is_recorded_and_permanently_stops_search(world):
    caps = {**world.config["caps"], "propose": {"calls": 0, "tokens": 0}}
    exp = world.make(caps=caps)
    with pytest.raises(Refused, match="violated its hard usage ceiling"):
        exp.round()
    assert exp.read()["spent"]["tokens"] == 50
    assert not (exp.root / "records/r0-c0-critic-request.json").exists()
    with pytest.raises(Refused, match="violated its hard usage ceiling"):
        exp.round()


@pytest.fixture
def native_cli(world, monkeypatch):
    cache = world.tmp / "turns"
    monkeypatch.setenv("WIKI_IMPROVEMENT_CACHE", str(cache))
    script = Path(improvement_host.__file__)
    host = [sys.executable, str(script), "--profile", "cli", "--model", "codex:test", "--effort", "high"]
    grade = script.with_name("improvement_evaluate.py")
    tasks = world.tmp / "offline.json"
    check = {"argv": [sys.executable, "-c", "import pathlib; assert float(pathlib.Path('setting.txt').read_text()) > .5"],
             "inference": False, "seconds": 10}
    atomic(tasks, {"schema": "wiki-improvement-tasks/1", "tasks": {"a": check, "sealed": check},
                   "guards": {s: {"integrity": []} for s in ("evolve", "held_out")}})
    settings = dict(profile="cli", soft_caps=["propose", "critic"], candidates=1, trials=1,
                    tasks={"evolve": ["a"], "held_out": ["sealed"]},
                    commands={"propose": host, "critic": host, "evaluate": [sys.executable, str(grade), "--tasks", str(tasks)]},
                    caps={**world.config["caps"], "evaluate": {"calls": 0, "tokens": 0}})
    calls, closed, malformed = [], [], []
    counts = [{"in": 10, "out": 4}, {"in": 8, "out": 2}]
    execute = engine.execute

    class Session:
        def __init__(self, folder, **options):
            assert folder.parent == cache and not list(folder.iterdir())
            assert options["isolated"] and options["tools"] == "" and not options.get("write")
            assert options["env"]["OPENAI_API_KEY"] is None
            self.folder = folder

        def say(self, text, halt):
            assert "sealed" not in text and "eval/rubric.txt" not in text
            payload = json.loads(text)
            calls.append(payload)
            if "directives" in payload:
                assert payload["files"] == {"setting.txt": "0.5\n"}
                response = {"edits": [{"component": "context_mgmt", "paths": ["setting.txt"], "hypothesis": "simplify"}],
                            "patch": "--- a/setting.txt\n+++ b/setting.txt\n@@ -1 +1 @@\n-0.5\n+0.8\n"}
                if malformed:
                    response["edits"] = malformed.pop(0)
            else:
                assert set(payload) == {"edits", "patch", "evolve_ids"} and payload["evolve_ids"] == ["a"]
                response = {"verdict": "accept", "reasons": ["general"]}
            yield agent.Event("done", json.dumps(response), {"tokens": counts.pop(0)})

        def close(self):
            closed.append(self.folder)

    def dispatch(argv, path, data, seconds, env):
        if argv[1] == str(grade):
            return execute(argv, path, data, seconds, env)
        result = improvement_host.run(json.loads(data), "codex:test", "high", "cli")
        return int("error" in result), json.dumps(result).encode(), ""

    monkeypatch.setattr(agent, "ChatSession", Session)
    monkeypatch.setattr(engine, "execute", dispatch)
    return SimpleNamespace(make=lambda **changes: world.make("hub", **{**settings, **changes}),
                           counts=counts, calls=calls, closed=closed, malformed=malformed)


def test_malformed_edits_reject_only_the_candidate(native_cli):
    native_cli.malformed.extend([1, True, {"item": 1}, "item", [None], [{"component": []}]])
    n = len(native_cli.malformed)
    native_cli.counts[:0] = [{"in": 1, "out": 1}] * n
    state = native_cli.make(candidates=n + 1).round()
    assert not state.get("stopped")
    assert [c["verdict"] for c in state["history"]] == ["rejected"] * n + ["accepted"]
    assert state["spent"]["tokens"] == 2 * n + 24 and state["spent"]["calls"] == n + 2


def test_cli_competes_and_hands_off_using_real_turn_counts(native_cli):
    exp = native_cli.make()
    state = exp.round()
    assert state["spent"]["tokens"] == 24 and state["spent"]["calls"] == 2
    assert len(set(native_cli.closed)) == len(native_cli.calls) == 2
    assert state["overruns"] == [{"stage": "propose", "artifact": "r0-c0-propose",
                                   "usage": {"calls": 1, "tokens": 14}, "cap": {"calls": 1, "tokens": 10}}]
    assert exp.handoff()["commit"] == state["incumbent"]["commit"]


@pytest.mark.parametrize("unknown", [True, False])
def test_cli_stops_before_next_role_on_missing_usage_or_total_overrun(native_cli, unknown):
    if unknown:
        native_cli.counts[0] = {"in": 9}
    exp = native_cli.make(limits={"seconds": 60, "calls": 4, "tokens": 12})
    with pytest.raises(Refused, match="usage" if unknown else "exceeded"):
        exp.round()
    state = exp.read()
    assert state["stopped"] and len(native_cli.calls) == 1
    if not unknown:
        assert state["spent"]["tokens"] == state["overruns"][0]["usage"]["tokens"] == 14
    with pytest.raises(Refused):
        exp.round()
    assert len(native_cli.calls) == 1


@pytest.mark.parametrize("changes", [{"limits": None}, {"caps": None}, {"soft_caps": []},
                                      {"soft_caps": ["propose", "critic", "other"]}])
def test_cli_cannot_start_unbounded(native_cli, changes):
    with pytest.raises(Refused):
        native_cli.make(**changes)
    assert not native_cli.calls


def test_cli_never_includes_evaluator_context(native_cli):
    with pytest.raises(Refused, match="Protected inputs"):
        native_cli.make(context_files=["eval/rubric.txt"])
    assert not native_cli.calls


def test_cli_screens_leakage_before_criticism(native_cli):
    exp = native_cli.make(leakage_patterns=[r"\+0\.8"])
    state = exp.round()
    assert "leakage" in state["history"][0]["reason"] and len(native_cli.calls) == 1
    assert state["base"] == state["incumbent"]["commit"]


def campaign_checkout(tmp_path, monkeypatch, domain, seeds):
    repo = repository(tmp_path / "campaign")
    plan = repo / "eval/model-overlays" / domain
    source = plan / "campaign.json"
    original = engine.OVERLAY_PLAN.with_name(domain)
    plan.mkdir(parents=True)
    for file in ("campaign.json", "manifest.json"):
        (plan / file).write_bytes((original / file).read_bytes())
    config = json.loads(source.read_bytes())
    for name in config["controller_files"]:
        path = (plan / name).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("frozen", encoding="utf-8")
    script = repo / "tool/eval/model_overlay_ab.py"
    script.write_text("trusted", encoding="utf-8")
    for name in (*engine.RECONSTRUCTION, "tool/eval/model_overlay_validation.py", "tool/eval/model_overlay_opt02.py"):
        (repo / name).write_text("pinned", encoding="utf-8")
    if domain in engine.BOUNDED_FEEDBACK:
        (repo / "tool/eval/model_overlay_opt03.py").write_text("pinned", encoding="utf-8")
    if domain == engine.OPT04:
        (repo / "tool/eval/model_overlay_opt04.py").write_text("pinned", encoding="utf-8")
    for model in config["models"]:
        name = f"tool/prompts/models/{model['profile_id']}.md"
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(seeds[model["profile_id"]])
    (repo / ".gitignore").write_text("eval/**/results/\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "Frozen inputs")
    run = engine.OverlayCampaign(repo, "hub", domain, hub=repo, store=tmp_path / "store")
    receipt = dict(experiment=domain, manifest=config["manifest_sha256"], campaign=engine.file_hash(source),
                   files={}, binaries={},
                   reconstruction=engine.reconstruction(repo, domain))
    atomic(run.outputs.parent / "reference/verified.json", receipt)
    monkeypatch.setattr(engine, "HUB", repo)
    monkeypatch.setattr(engine, "STORE", tmp_path / "store")
    monkeypatch.setattr(engine, "OVERLAY_PLAN", plan.with_name("opt-01"))
    return run, source, config, receipt


@pytest.fixture
def overlay_campaign(tmp_path, monkeypatch, opt_inputs):
    return mock_optimization(tmp_path, monkeypatch, "opt-01", opt_inputs)


@pytest.fixture
def successor_campaign(tmp_path, monkeypatch, successor_inputs):
    campaign = mock_optimization(tmp_path, monkeypatch, engine.SUCCESSOR, successor_inputs)
    run = campaign[0]
    save = run.save

    def checkpoint(state):
        if state["held_out"] and not (previous := run.read())["held_out"]:
            assert len(previous["frozen_files"]) == 2 and len(previous["rounds"]) == 6
            for path, pin in previous["frozen_files"].items():
                frozen = json.loads(Path(path).read_bytes())
                assert engine.file_hash(Path(path)) == pin
                assert frozen["commit"] == previous["cohort"][frozen["model"]]["selected"]["commit"]
                assert hashlib.sha256(frozen["text"].encode()).hexdigest() == frozen["sha256"]
        save(state)

    monkeypatch.setattr(run, "save", checkpoint)
    return campaign


@pytest.fixture
def opt03_campaign(tmp_path, monkeypatch, opt03_inputs):
    campaign = mock_optimization(tmp_path, monkeypatch, engine.OPT03, opt03_inputs)
    run = campaign[0]
    save = run.save

    def checkpoint(state):
        if state["held_out"] and not (previous := run.read())["held_out"]:
            assert len(previous["rounds"]) == 4 and len(previous["frozen_files"]) == 2
            for path, pin in previous["frozen_files"].items():
                frozen = json.loads(Path(path).read_bytes())
                selected = previous["cohort"][frozen["model"]]["selected"]
                assert engine.file_hash(Path(path)) == pin
                assert frozen["commit"] == selected["commit"] and len(frozen["commit"]) == 40
                assert hashlib.sha256(frozen["text"].encode()).hexdigest() == selected["sha256"]
        save(state)

    monkeypatch.setattr(run, "save", checkpoint)
    return campaign


@pytest.fixture
def opt04_campaign(tmp_path, monkeypatch, opt04_inputs):
    campaign = mock_optimization(tmp_path, monkeypatch, engine.OPT04, opt04_inputs)
    run = campaign[0]
    save = run.save

    def checkpoint(state):
        if state["held_out"] and not (previous := run.read())["held_out"]:
            assert len(previous["rounds"]) == 4 and len(previous["frozen_files"]) == 2
            for path, pin in previous["frozen_files"].items():
                frozen = json.loads(Path(path).read_bytes())
                selected = previous["cohort"][frozen["model"]]["selected"]
                name = f"tool/prompts/models/{frozen['profile_id']}.md"
                root = run.repo if selected["label"] == "seed" else Path(path).parent / selected["label"] / "source"
                assert engine.file_hash(Path(path)) == pin
                assert frozen["commit"] == selected["commit"] and len(frozen["commit"]) == 40
                data = engine.local_git(root, "show", selected["commit"] + ":" + name)
                assert data == frozen["text"].encode() and hashlib.sha256(data).hexdigest() == selected["sha256"]
        save(state)

    monkeypatch.setattr(run, "save", checkpoint)
    return campaign


def assert_reserved(state, config, req, seconds):
    for model in config["models"]:
        assert state["cohort"][model["model"]]["reserved"] == {s: model[s] for s in config["tasks"]}
    if req["stage"] == "evaluate":
        calls = 2 * len(req["ids"]) * req["trials"]
        assert seconds == 240 * calls + 60
        assert req["limits"] == dict(calls=calls, tokens=32000 * calls, seconds=seconds - 30)
    else:
        assert seconds == 150 and req["limits"] == dict(calls=1, tokens=16000, seconds=120)


def mock_optimization(tmp_path, monkeypatch, domain, seeds):
    run, source, config, receipt = campaign_checkout(tmp_path, monkeypatch, domain, seeds)
    current = domain in engine.CONFIRMATIONS
    if domain == engine.OPT04:
        monkeypatch.setattr(paired, "OPT04_PLAN", source.with_name("manifest.json"))
        monkeypatch.setattr(paired, "OPT04_RESULTS", run.outputs.parent)
        monkeypatch.setattr(paired, "opt04_inputs", lambda: receipt)
    elif domain == engine.OPT03:
        monkeypatch.setattr(paired, "OPT03_PLAN", source.with_name("manifest.json"))
        monkeypatch.setattr(paired, "OPT03_RESULTS", run.outputs.parent)
        monkeypatch.setattr(paired, "opt03_inputs", lambda: receipt)
    elif current:
        monkeypatch.setattr(paired, "SUCCESSOR_PLAN", source.with_name("manifest.json"))
        monkeypatch.setattr(paired, "SUCCESSOR_RESULTS", run.outputs.parent)
        monkeypatch.setattr(paired, "successor_inputs", lambda: receipt)
    else:
        monkeypatch.setattr(paired, "OPT_RESULTS", run.outputs.parent)
        monkeypatch.setattr(paired, "opt_inputs", lambda: receipt)
    calls = []
    modes = {}
    models = [m["model"] for m in config["models"]]

    def measure(task, arm, cfg, folder, label, deadline):
        mode = modes.get(cfg["model"])
        final = folder.parent.name == "final"
        if mode == "host" or (mode == "final_host" and final and arm == "B"):
            return {"tokens": None, "infra": "host"}
        seed = folder.parent.name == "seed"
        bad = arm == "B" and (mode == "none" or (mode == "bad_seed" and seed) or (mode == "regress" and final))
        cheaper = arm == "B" and (seed or folder.parent.name != "round-2")
        tokens = 80 if cheaper else 100
        if mode == "uncertain" and final and arm == "B":
            tokens = 70 if task["stratum"] in ("remote-state", "narrow-scope") else 110
        extra = {"submission": "no-applicable-edit" if bad else "pass"} if domain in engine.BOUNDED_FEEDBACK else {}
        stress_loss = final and mode == "stress_loss" and arm == "B" and label.endswith("-0-B")
        return dict(checks=[not (mode == "bad_seed" and seed and arm == "A"), not stress_loss],
                    critical=bad, tokens=tokens, **extra,
                    false_done_flag=False, elapsed_ms=1, tool_calls=0, redundant_verify_ratio=0,
                    out_of_scope_churn=int(bad), infra="")

    def check_reveal(req):
        state = run.read()
        assert state["held_out"]["phase"] == "running" and len(state["rounds"]) == len(models) * config["rounds"]
        for m in config["models"]:
            path = run.outputs / m["profile_id"] / "frozen.json"
            assert path.exists() == (modes.get(m["model"]) != "none")
        assert json.loads((run.outputs / req["profile_id"] / "frozen.json").read_bytes())["text"] == req["text"]

    def adapter(argv, folder, data, seconds, env):
        req = json.loads(data)
        model, stage = req["model"], req["stage"]
        calls.append((model, stage, folder.parent.name))
        assert run.read()["active"]["stage"] == stage
        if current:
            assert req["domain"] == domain
            assert_reserved(run.read(), config, req, seconds)
        if stage == "evaluate":
            if req["split"] == "held_out":
                check_reveal(req)
            rows = []
            with monkeypatch.context() as patch:
                patch.setenv("WIKI_IMPROVEMENT_CACHE", str(folder))
                try:
                    path = source.with_name("manifest.json") if current else paired.OPT_PLAN
                    result = paired.paired_request(path, req, rows)
                except RuntimeError as exc:
                    result = {"error": str(exc), "unknown": True}
            result["usage"] = dict(calls=len(rows), tokens=sum(r["tokens"] or 0 for r in rows))
        else:
            assert all(name not in str(req) for name in config["tasks"]["held_out"])
            assert all(m not in str(req) for m in models if m != model)
            assert argv[-1] == (req["effort"] or "default")
            assert req["limits"]["calls"] == 1
            if stage == "propose":
                if domain in engine.BOUNDED_FEEDBACK:
                    assert req["focus"] == config["hypotheses"][model][len(req["history"]) - 1]
                    assert len(req["history"]) == int(folder.parent.name[-1])
                    assert "private critique" not in str(req) and "reason" not in str(req["history"])
                    assert "pairs" in req["history"][0] and len(req["history"][0]["pairs"]) == 8
                elif current:
                    assert req["focus"] == config["hypotheses"][len(req["history"]) - 1]
                result = {"hypothesis": "check evidence", "text": f"Improve {model} {folder.parent.name}."}
                if modes.get(model) == "reject" and folder.parent.name == "round-1":
                    result = {}
            else:
                result = {"verdict": "reject" if modes.get(model) == "reject" else "accept", "reasons": []}
                if domain in engine.BOUNDED_FEEDBACK and modes.get(model) == "reject":
                    result["reasons"] = ["protocol"]
                if modes.get(model) == "malformed":
                    result = {"verdict": "reject", "reasons": ["private critique"]}
            result["usage"] = {"calls": 1, "tokens": 9}
            if modes.get(model) == "role_fault":
                result = {"usage": {"calls": 1, "tokens": None}, "error": "host"}
        return int("error" in result), json.dumps(result).encode(), ""

    monkeypatch.setattr(paired, "measure", measure)
    monkeypatch.setattr(engine, "execute", adapter)
    return run, source, calls, modes, models


@pytest.fixture
def validation_campaign(tmp_path, monkeypatch, validation_inputs):
    run, source, config, receipt = campaign_checkout(tmp_path, monkeypatch, engine.VALIDATION, validation_inputs)
    manifest = source.with_name("manifest.json")
    monkeypatch.setattr(paired, "VALIDATION_PLAN", manifest)
    monkeypatch.setattr(paired, "VALIDATION_RESULTS", run.outputs.parent)
    monkeypatch.setattr(paired, "validation_inputs", lambda: receipt)
    calls = []
    save = run.save

    def checkpoint(state):
        if state["held_out"] and not run.read()["held_out"]:
            previous = run.read()
            assert len(previous["frozen_files"]) == len(previous["cohort"]) == 2
            assert not previous["active"] and not calls
        save(state)

    monkeypatch.setattr(run, "save", checkpoint)

    def adapter(argv, folder, data, seconds, env):
        request = json.loads(data)
        state = run.read()
        assert state["held_out"]["phase"] == "running" and not state["rounds"]
        assert set(state["cohort"]) == set(paired.validation.CANDIDATES)
        for model in config["models"]:
            entry = state["cohort"][model["model"]]
            frozen = json.loads(Path(entry["frozen"]).read_bytes())
            assert {k: model[k] for k in frozen} == frozen
            assert entry["reserved"] == dict(calls=24, tokens=832000, seconds=6000)
        assert request["stage"] == "evaluate" and request["split"] == "held_out"
        assert request["stage_tokens_left"] == 832000 and seconds == 5820
        assert state["active"]["cap"] == dict(calls=24, tokens=768000)
        calls.append(request["model"])
        rows = []
        with monkeypatch.context() as patch:
            patch.setenv("WIKI_IMPROVEMENT_CACHE", str(folder))
            try:
                result = paired.paired_request(manifest, request, rows)
            except RuntimeError as exc:
                result = {"error": str(exc), "unknown": any(r["tokens"] is None for r in rows)}
        result["usage"] = dict(calls=len(rows), tokens=sum(r["tokens"] or 0 for r in rows))
        return int("error" in result), json.dumps(result).encode(), ""

    monkeypatch.setattr(engine, "execute", adapter)
    return run, source, calls


def test_validation_only_uses_one_frozen_comparison_per_model(validation_campaign, validation_inputs, monkeypatch):
    run, source, calls = validation_campaign
    turns = []
    monkeypatch.setattr(paired, "snapshot", lambda task, _: ({"x.py": "x = 1"}, {"request": task["id"]}))
    monkeypatch.setattr(paired, "grade", lambda *_: [True, True])
    monkeypatch.setattr(agent.model_profiles.Profile, "text", property(lambda _: "New production guidance"))

    def answer(chat, text, *args, **kwargs):
        assert chat.isolated and not chat.tools and not chat.session_id
        model = calls[-1]
        profile = paired.validation.CANDIDATES[model][1]
        body = agent.model_profiles.wrapped(profile, validation_inputs[profile].decode().strip())
        instructions = paired.SYSTEM + ("\n\n" + body if chat.overlay_id else "")
        assert chat.resolved_instructions() == instructions
        turns.append((model, json.loads(text)["request"], chat.overlay_id))
        response = json.dumps({"replacements": [{"path": "x.py", "before": "1", "after": "2"}]})
        tokens = 18000 if chat.overlay_id else 39000
        yield agent.Event("done", response, {"model": model, "tokens": {"in": tokens, "out": 1}})

    monkeypatch.setattr(agent.ChatSession, "_say", answer)
    plan = run.validate(source, None)
    assert plan["mode"] == "validation-only" and not calls and not run.state_file.exists()
    assert plan["limits"] == dict(calls=48, seconds=12000, tokens=1664000)
    assert engine.digest({k: v for k, v in plan.items() if k != "approval"}) == plan["approval"]
    with pytest.raises(Refused, match="approval"):
        run.validate(source, "opt-01")
    outcome = run.validate(source, plan["approval"])
    assert calls == list(paired.validation.CANDIDATES)
    tasks = paired.validation_manifest(paired.VALIDATION_PLAN)
    assert turns == [(m, t["id"], agent.model_profiles.resolve(m).id if arm == "B" else "")
                     for m in calls for t, _, arm in paired.schedule(tasks)]
    assert outcome["measurements"] == dict.fromkeys(calls, "efficiency-improvement")
    assert outcome["spent"]["tokens"] == 24 * 57002 and outcome["spent"]["calls"] == 48
    assert not outcome["handoff"] and not outcome["rounds"] and outcome["held_out"] == "complete"
    with pytest.raises(Refused, match="handoff"):
        run.handoff()
    with pytest.raises(Refused, match="cannot be replayed"):
        run.validate(source, plan["approval"])


def test_validation_stop_keeps_the_other_reservation_unused(validation_campaign, monkeypatch):
    run, source, calls = validation_campaign
    profiles = [agent.model_profiles.resolve(m).text for m in paired.validation.CANDIDATES]
    rows = iter([{"tokens": 50, "infra": ""}, {"tokens": None, "infra": "unknown_usage"}])
    monkeypatch.setattr(paired, "measure", lambda *_: next(rows))
    approval = run.validate(source, None)["approval"]
    with pytest.raises(Refused, match="pr185-0-B.*unknown_usage"):
        run.validate(source, approval)
    state = run.read()
    sol, terra = paired.validation.CANDIDATES
    assert calls == [sol] and "held_out" not in state["cohort"][terra]
    assert state["stopped"] and state["spent"]["unknown"] and state["spent"]["tokens"] == 50
    assert state["held_out"]["phase"] == "running" and not state["held_out"]["measurements"]
    assert profiles == [agent.model_profiles.resolve(m).text for m in paired.validation.CANDIDATES]
    with pytest.raises(Refused, match="cannot be replayed"):
        run.validate(source, approval)


def test_validation_does_not_weaken_other_contracts(validation_campaign):
    run, source, calls = validation_campaign
    cfg = run.prepare(source)[0]["models"][0]
    assert set(cfg["commands"]) == set(cfg["caps"]) == {"evaluate"}
    assert set(cfg["tasks"]) == {"held_out"} and "rounds" not in cfg
    with pytest.raises(Refused, match="rounds"):
        contract(cfg, source)
    for split, stage in (("evolve", "evaluate"), ("held_out", "propose"), ("held_out", "critic")):
        with pytest.raises(Refused, match="only revealed"):
            run.reserve({"held_out": {"phase": "running"}}, cfg, split, stage)
    with pytest.raises(Refused, match="optimization"):
        run.optimize(source, None)
    with pytest.raises(Refused, match="frozen"):
        run.validate(source.parent.parent / "opt-01/campaign.json", None)
    for identity in ("opt-01", "fresh-01", "fresh-02", "original"):
        with pytest.raises(Refused, match="identity"):
            engine.OverlayCampaign(run.repo, "hub", identity, hub=run.repo).validate(source, None)
    (run.repo / "tool/prompts/models/codex-gpt61-terra.md").write_bytes(b"changed")
    with pytest.raises(Refused, match="shipping bytes"):
        run.validate(source, None)
    assert not calls


def check_overlay_selection(state, models):
    first, second, third, last = (state["cohort"][m] for m in models)
    assert first["history"][0]["evaluation"]["pass^3"] is None
    assert first["history"][0]["neutral"] == {"score": .5, "cost": 100, "derived": True}
    assert first["history"][0]["evaluation"]["cost"] == 80
    assert first["history"][0]["evaluation"]["score"] > first["selected"]["evaluation"]["score"]
    assert first["selected"]["label"] == "round-1"
    assert not first["history"][0]["eligible"]
    assert second["selected"]["label"] == last["selected"]["label"] == "seed"
    assert "malformed" in second["history"][1]["reason"]
    assert "critic" in second["history"][2]["reason"]
    assert third["verdict"] == "no-candidate"
    assert "held_out" not in third


def test_global_freeze_one_paired_handoff_and_private_development(overlay_campaign):
    run, source, calls, modes, models = overlay_campaign
    modes.update(zip(models, ("bad_seed", "reject", "none", "normal")))
    plan = run.optimize(source, None)
    assert not calls
    assert plan["limits"]["calls"] == 208
    with pytest.raises(Refused, match="approval"):
        run.optimize(source, "wrong")
    assert not run.state_file.exists()
    result = run.optimize(source, plan["approval"])
    state = run.read()
    check_overlay_selection(state, models)
    assert result["handoff"]["qualifying"] == [models[i] for i in (0, 1, 3)]
    assert not result["handoff"]["unmeasured_extension"]
    assert [m for m, _, name in calls if name == "final"] == [models[i] for i in (0, 1, 3)]
    assert result["spent"]["calls"] == 208 - 17 - 24
    assert result["spent"]["tokens"] == sum(d["usage"]["tokens"] for d in state["history"])
    assert state["held_out"]["phase"] == "complete"
    assert run.handoff() == state["handoff"]
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, plan["approval"])
    with pytest.raises(Refused, match="ends development"):
        run.develop(state, state["contract"]["models"][0])


def test_unknown_policy_usage_stops_all_models_and_preserves_reservations(overlay_campaign):
    run, source, calls, modes, models = overlay_campaign
    modes[models[0]] = "host"
    plan = run.optimize(source, None)
    with pytest.raises(Refused, match="host"):
        run.optimize(source, plan["approval"])
    state = run.read()
    assert state["stopped"] and not state["handoff"] and not state["held_out"]
    assert state["spent"]["unknown"] and state["spent"]["calls"] == 1
    assert calls == [(models[0], "evaluate", "seed")]
    assert state["operation"]["split"] == "evolve"
    cfg = state["contract"]["models"][0]
    stage = state["cohort"][models[0]]["evolve"]
    for role in ("propose", "critic", "evaluate"):
        cap = cfg["role"]["tokens"] if role != "evaluate" else 8 * cfg["policy"]["tokens"]
        stage["tokens"] = cfg["evolve"]["tokens"] - cap + 1
        with pytest.raises(Refused, match="reserved"):
            run.reserve(state, cfg, "evolve", role)
    assert state["spent"]["tokens"] == 0
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, plan["approval"])


def test_successor_persists_both_selections_before_one_confirmation(successor_campaign, successor_inputs, monkeypatch):
    run, source, calls, modes, models = successor_campaign
    modes.update(zip(models, ("bad_seed", "reject")))
    turns = []
    measure = paired.measure

    def answer(chat, text, *args, **kwargs):
        assert chat.isolated and not chat.tools and not chat.session_id
        profile = agent.model_profiles.resolve(chat.model).id
        frozen = json.loads((run.outputs / profile / "frozen.json").read_bytes())
        body = agent.model_profiles.wrapped(profile, frozen["text"].strip())
        assert chat.resolved_instructions() == paired.SYSTEM + ("\n\n" + body if chat.overlay_id else "")
        turns.append((chat.model, chat.overlay_id))
        patch = json.dumps({"replacements": [{"path": "x.py", "before": "1", "after": "2"}]})
        yield agent.Event("done", patch, {"model": chat.model, "tokens": {"in": 79 if chat.overlay_id else 99, "out": 1}})

    def confirm_turn(task, arm, cfg, folder, label, deadline):
        if folder.parent.name != "final":
            return measure(task, arm, cfg, folder, label, deadline)
        return paired.trial(task, arm, cfg, folder, label, deadline)

    monkeypatch.setattr(paired, "snapshot", lambda task, _: ({"x.py": "x = 1"}, {"request": task["id"]}))
    monkeypatch.setattr(paired, "grade", lambda task, revision, log, edits, end: [edits == {"x.py": b"x = 2"}] * 2)
    monkeypatch.setattr(agent.ChatSession, "_say", answer)
    monkeypatch.setattr(paired, "measure", confirm_turn)
    plan = run.optimize(source, None)
    assert not calls and plan["limits"] == dict(calls=172, seconds=41520, tokens=5568000)
    assert plan["rounds"] == len(plan["hypotheses"]) == 3
    with pytest.raises(Refused, match="approval"):
        run.optimize(source, "validation-01")
    with pytest.raises(Refused, match="frozen"):
        run.optimize(source.parent.parent / "opt-01/campaign.json", None)
    outcome = run.optimize(source, plan["approval"])
    state = run.read()
    assert outcome["measurements"] == dict.fromkeys(models, "efficiency-improvement")
    assert [m for m, _, label in calls if label == "final"] == models
    tasks = paired.successor_manifest(paired.SUCCESSOR_PLAN)["held_out"]
    assert turns == [(m, agent.model_profiles.resolve(m).id if arm == "B" else "")
                     for m in models for _, _, arm in paired.schedule(tasks)]
    assert [stage for _, stage, label in calls if label != "final"] == (
        ["evaluate"] + 3 * ["propose", "critic", "evaluate"] + ["evaluate", "propose"] + 2 * ["propose", "critic"])
    assert outcome["spent"]["calls"] == 38 + 13 + 96
    assert outcome["spent"]["tokens"] == 11 * 9 + 4 * 720 + 800 + 2 * 24 * 180
    assert outcome["handoff"] == run.handoff()
    updates = outcome["handoff"]["proposed_updates"]
    assert set(updates) == {f"tool/prompts/models/{p}.md" for p in successor_inputs}
    for model, label in zip(models, ("round-1", "seed"), strict=True):
        profile = agent.model_profiles.resolve(model).id
        filename = f"tool/prompts/models/{profile}.md"
        chosen = updates[filename]
        assert chosen["label"] == label
        frozen = json.loads(Path(chosen["frozen"]).read_bytes())
        root = run.repo if label == "seed" else run.outputs / profile / label / "source"
        assert engine.local_git(root, "show", chosen["commit"] + ":" + filename) == frozen["text"].encode()
        assert chosen["sha256"] == frozen["sha256"]
        assert (run.repo / filename).read_bytes() == successor_inputs[profile]
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, plan["approval"])
    with pytest.raises(Refused, match="ends development"):
        run.develop(state, state["contract"]["models"][0])
    Path(chosen["frozen"]).write_bytes(b"changed")
    with pytest.raises(Refused, match="treatment changed"):
        run.handoff()


@pytest.mark.parametrize("mode", ["none", "regress", "final_host"])
def test_successor_never_partially_updates_or_restarts(successor_campaign, successor_inputs, mode):
    run, source, calls, modes, models = successor_campaign
    modes[models[0]] = mode
    approval = run.optimize(source, None)["approval"]
    if mode == "regress":
        result = run.optimize(source, approval)
        assert result["measurements"] == dict(zip(models, ("regression", "efficiency-improvement")))
    else:
        with pytest.raises(Refused, match="No admissible" if mode == "none" else "host"):
            run.optimize(source, approval)
    state = run.read()
    assert state["handoff"] is None
    if mode == "none":
        assert not state["held_out"] and state["cohort"][models[0]]["verdict"] == "no-candidate"
        assert not any(label == "final" for _, _, label in calls)
    if mode == "final_host":
        assert state["spent"]["unknown"] and state["spent"]["calls"] == 2 * 38 + 2
        assert state["cohort"][models[0]]["held_out"]["tokens"] == 100
        assert "held_out" not in state["cohort"][models[1]]
    for profile, expected in successor_inputs.items():
        assert (run.repo / f"tool/prompts/models/{profile}.md").read_bytes() == expected
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, approval)


def test_interrupted_final_preserves_known_cost_and_ends_search(overlay_campaign, monkeypatch):
    run, source, calls, _, models = overlay_campaign
    measure = paired.measure

    def interrupt(task, arm, cfg, folder, label, deadline):
        if folder.parent.name == "final" and label == "pr510-0-B":
            raise TimeoutError
        return measure(task, arm, cfg, folder, label, deadline)

    monkeypatch.setattr(paired, "measure", interrupt)
    approval = run.optimize(source, None)["approval"]
    with pytest.raises(Refused, match="TimeoutError"):
        run.optimize(source, approval)
    state = run.read()
    assert state["held_out"]["phase"] == "running" and not state["handoff"]
    assert state["spent"]["unknown"] and state["spent"]["calls"] == 4 * 28 + 3
    assert state["history"][-1]["usage"] == {"calls": 3, "tokens": 180}
    assert calls[-1] == (models[0], "evaluate", "final")
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, approval)


def test_paired_cli_checks_manifest_and_soft_caps(overlay_campaign):
    run, source, _, _, _ = overlay_campaign
    cfg = run.prepare(source)[0]["models"][0]
    for change in ({"tasks": {"evolve": ["other"]}}, {"soft_caps": ["critic", "propose"]},
                   {"manifest_sha256": "mismatch"}, {"domain": "other"}):
        with pytest.raises(Refused, match="Paired replay"):
            engine.cli_commands({**cfg, **change}, cfg["commands"], {})
    assert cfg["evolve"]["calls"] + cfg["held_out"]["calls"] == 52
    assert cfg["limits"]["tokens"] == cfg["evolve"]["tokens"] + cfg["held_out"]["tokens"]
    (run.repo / "tool/eval_inputs.py").write_text("changed", encoding="utf-8")
    with pytest.raises(Refused, match="reconstruction changed"):
        run.prepare(source)


def test_opt03_reserves_both_stages_and_only_hands_off_the_cohort(opt03_campaign, opt03_inputs):
    run, source, calls, modes, models = opt03_campaign
    plan = run.optimize(source, None)
    assert not calls and plan["rounds"] == 2
    assert plan["feedback"] == paired.opt03.FEEDBACK and plan["diagnostics"] == paired.opt03.DIAGNOSTICS
    assert plan["limits"] == dict(calls=200, seconds=48480, tokens=6528000)
    assert plan["exclusion_sha256"] == paired.opt03.MINIMUM
    assert [m["effort"] for m in plan["models"]] == ["high", "medium"]
    for m in plan["models"]:
        assert m["evolve"] == dict(calls=52, seconds=12480, tokens=1664000)
        assert m["held_out"] == dict(calls=48, seconds=11760, tokens=1600000)
    with pytest.raises(Refused, match="approval"):
        run.optimize(source, "88a5a746bfd55373cd80bc1d9bc683e14e0245006ff98b29321920e8afb727a2")
    with pytest.raises(Refused, match="frozen"):
        run.optimize(source.parent.parent / engine.SUCCESSOR / "campaign.json", None)
    modes[models[0]] = "bad_seed"
    result = run.optimize(source, plan["approval"])
    assert result["spent"]["calls"] == 200
    assert result["spent"]["tokens"] == 8 * 9 + 2 * (2 * 8 * 180 + 8 * 200 + 24 * 180)
    assert [m for m, _, _ in calls] == [models[0]] * 7 + [models[1]] * 7 + models
    assert [m for m, _, label in calls if label == "final"] == models
    assert result["measurements"] == dict.fromkeys(models, "efficiency-improvement")
    updates = run.handoff()["proposed_updates"]
    assert set(updates) == {f"tool/prompts/models/{p}.md" for p in opt03_inputs}
    for model, label in zip(models, ("round-1", "seed"), strict=True):
        profile = agent.model_profiles.resolve(model).id
        path = f"tool/prompts/models/{profile}.md"
        update = updates[path]
        frozen = json.loads(Path(update["frozen"]).read_bytes())
        assert update["label"] == label == frozen["label"]
        assert update["commit"] == frozen["commit"] and update["sha256"] == frozen["sha256"]
        assert (run.repo / path).read_bytes() == opt03_inputs[profile]
        assert run.read()["cohort"][model]["evolve"]["calls"] == 52
        root = run.repo if label == "seed" else run.outputs / profile / label / "source"
        assert engine.local_git(root, "show", update["commit"] + ":" + path) == frozen["text"].encode()
    with pytest.raises(Refused, match="ends development"):
        run.develop(run.read(), run.read()["contract"]["models"][0])
    Path(update["frozen"]).write_bytes(b"substitution")
    with pytest.raises(Refused, match="treatment changed"):
        run.handoff()


def test_opt03_consumes_rounds_and_charges_each_role(opt03_campaign):
    run, source, calls, modes, models = opt03_campaign
    modes.update(zip(models, ("reject", "malformed")))
    result = run.optimize(source, run.optimize(source, None)["approval"])
    assert result["spent"]["calls"] == 2 * 16 + 7 + 2 * 48
    assert result["spent"]["tokens"] == 7 * 9 + 2 * (8 + 24) * 180
    assert [s for _, s, label in calls if label.startswith("round")] == ["propose"] + ["propose", "critic"] * 3
    entries = run.read()["cohort"]
    sol, terra = [entries[m]["history"] for m in models]
    assert [item["decision"] for item in sol] == ["measured", "malformed-proposal", "rejected"]
    feedback = engine.development_feedback(sol[-1], paired.opt03.FEEDBACK)
    assert feedback == {"label": "round-2", "decision": "rejected", "concerns": ["protocol"]}
    with pytest.raises(Refused, match="critic category"):
        engine.development_feedback(dict(sol[-1], concerns=["private critique"]), paired.opt03.FEEDBACK)
    assert [item["decision"] for item in terra] == ["measured", "malformed-critique", "malformed-critique"]
    assert "private critique" not in str(terra)


@pytest.mark.parametrize("mode", ["none", "uncertain", "regress", "role_fault", "final_host"])
def test_opt03_terminal_outcomes_preserve_both_prompts(opt03_campaign, opt03_inputs, mode):
    run, source, calls, modes, models = opt03_campaign
    modes[models[0]] = mode
    approval = run.optimize(source, None)["approval"]
    if mode in ("uncertain", "regress"):
        outcome = run.optimize(source, approval)
        first = "inconclusive" if mode == "uncertain" else "incomplete"
        assert outcome["measurements"] == dict(zip(models, (first, "efficiency-improvement")))
    else:
        with pytest.raises(Refused, match="No admissible" if mode == "none" else "host"):
            run.optimize(source, approval)
    state = run.read()
    assert state["handoff"] is None
    if mode == "none":
        assert not state["held_out"] and not any(label == "final" for _, _, label in calls)
    elif mode in ("role_fault", "final_host"):
        assert state["spent"]["unknown"]
        assert state["spent"]["calls"] == (17 if mode == "role_fault" else 106)
        expected = ("propose", "round-1") if mode == "role_fault" else ("evaluate", "final")
        assert calls[-1] == (models[0], *expected)
        assert "held_out" not in state["cohort"][models[1]]
    for profile, seed in opt03_inputs.items():
        assert (run.repo / f"tool/prompts/models/{profile}.md").read_bytes() == seed
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, approval)


def test_opt04_preview_and_single_joint_handoff(opt04_campaign, opt04_inputs):
    run, source, calls, modes, models = opt04_campaign
    plan = run.optimize(source, None)
    assert plan["approval"] == engine.digest({k: v for k, v in plan.items() if k != "approval"})
    assert plan["campaign"] == paired.opt04.CAMPAIGN and plan["manifest"] == paired.opt04.MANIFEST
    assert plan["hypotheses"] == paired.opt04.FOCUS and plan["rounds"] == 2
    assert plan["feedback"] == paired.opt04.FEEDBACK and plan["diagnostics"] == paired.opt04.DIAGNOSTICS
    assert plan["exclusion_sha256"] == paired.opt04.EXCLUSIONS
    assert plan["operations"] == {
        "evolve": dict(calls=16, tokens=512000, seconds=3900),
        "held_out": dict(calls=48, tokens=1536000, seconds=11580),
        "each_role": dict(calls=1, tokens=16000, seconds=150),
        "policy": dict(calls=1, tokens=32000, seconds=180),
        "each_stage_headroom": dict(calls=0, tokens=64000, seconds=180)}
    assert plan["totals"] == dict.fromkeys(models, dict(calls=100, tokens=3264000, seconds=24240))
    assert plan["limits"] == dict(calls=200, tokens=6528000, seconds=48480)
    assert [m["effort"] for m in plan["models"]] == ["high", "medium"]
    for model in plan["models"]:
        assert model["evolve"] == dict(calls=52, seconds=12480, tokens=1664000)
        assert model["held_out"] == dict(calls=48, seconds=11760, tokens=1600000)
    with pytest.raises(Refused, match="approval"):
        run.optimize(source, "d5f1563bd400020e22ad83f53a042e1352feda934b8d0a6821852b5b91766a38")
    with pytest.raises(Refused, match="frozen"):
        run.optimize(source.parent.parent / "opt-03/campaign.json", plan["approval"])
    assert not calls and not run.root.exists() and not run.outputs.exists()
    modes[models[0]] = "bad_seed"
    result = run.optimize(source, plan["approval"])
    assert [m for m, _, _ in calls] == [models[0]] * 7 + [models[1]] * 7 + models
    assert [m for m, _, label in calls if label == "final"] == models
    assert result["measurements"] == dict.fromkeys(models, "efficiency-improvement")
    assert result["spent"]["calls"] == 200 and result["spent"]["tokens"] == 8 * 9 + 2 * (40 * 180 + 8 * 200)
    updates = run.handoff()["proposed_updates"]
    assert set(updates) == {f"tool/prompts/models/{p}.md" for p in opt04_inputs}
    for model, expected in zip(models, ("round-1", "seed"), strict=True):
        profile = agent.model_profiles.resolve(model).id
        path = f"tool/prompts/models/{profile}.md"
        update = updates[path]
        frozen = json.loads(Path(update["frozen"]).read_bytes())
        assert update["label"] == expected
        assert all(update[k] == frozen[k] for k in ("commit", "label", "sha256"))
        assert (run.repo / path).read_bytes() == opt04_inputs[profile]
    with pytest.raises(Refused, match="ends development"):
        run.develop(run.read(), run.read()["contract"]["models"][0])
    Path(update["frozen"]).write_bytes(b"substitution")
    with pytest.raises(Refused, match="treatment changed"):
        run.handoff()


def test_opt04_consumes_skipped_evaluations_without_spending_or_transferring_them(opt04_campaign):
    run, source, calls, modes, models = opt04_campaign
    modes.update(zip(models, ("reject", "malformed")))
    result = run.optimize(source, run.optimize(source, None)["approval"])
    assert result["spent"]["calls"] == 2 * 16 + 7 + 2 * 48
    assert result["spent"]["tokens"] == 7 * 9 + 2 * (8 + 24) * 180
    assert [s for _, s, label in calls if label.startswith("round")] == ["propose"] + ["propose", "critic"] * 3
    state = run.read()
    sol, terra = [state["cohort"][m]["history"] for m in models]
    assert [i["decision"] for i in sol] == ["measured", "malformed-proposal", "rejected"]
    assert [i["decision"] for i in terra] == ["measured", "malformed-critique", "malformed-critique"]
    assert "private critique" not in str(terra)
    assert engine.development_feedback(sol[-1], paired.opt04.FEEDBACK)["concerns"] == ["protocol"]
    for cfg in state["contract"]["models"]:
        assert run.remaining(state, cfg, "evolve")["calls"] == 0


@pytest.mark.parametrize("mode", ["none", "uncertain", "regress", "stress_loss", "role_fault", "host", "final_host"])
def test_opt04_unfinished_objective_never_restarts_or_updates_one_model(opt04_campaign, opt04_inputs, mode):
    run, source, calls, modes, models = opt04_campaign
    modes[models[0]] = mode
    approval = run.optimize(source, None)["approval"]
    observed = {"uncertain": "inconclusive", "regress": "incomplete", "stress_loss": "regression"}
    if mode in observed:
        result = run.optimize(source, approval)
        assert result["measurements"] == dict(zip(models, (observed[mode], "efficiency-improvement")))
    else:
        with pytest.raises(Refused, match="No admissible" if mode == "none" else "host"):
            run.optimize(source, approval)
    state = run.read()
    assert state["handoff"] is None and state["active"] is None
    if mode == "none":
        assert not state["held_out"] and not any(label == "final" for _, _, label in calls)
    elif mode not in observed:
        assert state["spent"]["unknown"] and state["operation"]["model"] == models[0]
        assert state["spent"]["calls"] == {"host": 1, "role_fault": 17, "final_host": 106}[mode]
        assert "held_out" not in state["cohort"][models[1]]
    for profile, seed in opt04_inputs.items():
        assert (run.repo / f"tool/prompts/models/{profile}.md").read_bytes() == seed
    with pytest.raises(Refused, match="cannot be replayed"):
        run.optimize(source, approval)


def test_opt04_full_operation_must_fit_before_any_call(opt04_campaign, monkeypatch):
    run, source, calls, _, models = opt04_campaign
    reserve = run.reserve

    def short(state, cfg, split, stage):
        assert all("reserved" in state["cohort"][model] for model in models)
        state["cohort"][models[0]][split]["tokens"] = cfg[split]["tokens"] - 512000 + 1
        return reserve(state, cfg, split, stage)

    monkeypatch.setattr(run, "reserve", short)
    with pytest.raises(Refused, match="Insufficient reserved"):
        run.optimize(source, run.optimize(source, None)["approval"])
    assert not calls and run.read()["stopped"] and run.read()["spent"]["calls"] == 0
