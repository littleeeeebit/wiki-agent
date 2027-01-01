"""Plan 22: the stage smoke's declaration and the keys that decide which stages run again."""

from __future__ import annotations

import contextlib
import json
import threading
from types import SimpleNamespace

import pytest

from main import oneshot_smoke as smoke

STAGES = [{"id": "receive", "owns": ["worker/ingest.py"], "command": "r {in} {out} {data}", "minutes": 5},
          {"id": "separate", "owns": ["worker/runners/dbs/**"], "command": "s {in} {out} {data}", "minutes": 5},
          {"id": "diarize", "owns": ["worker/diarize.py"], "command": "d {in} {out} {data}", "minutes": 5}]
PLAN = {"input": {"command": "cut {out}"}, "stages": STAGES}
FILES = {"worker/ingest.py": "a1", "worker/runners/dbs/run.py": "b1", "worker/runners/dbs/x/y.py": "b2",
         "worker/diarize.py": "c1", "core/src/lib.rs": "s1", "docs/design/core.md": "d1", ".wiki/measure.json": "w1",
         "tests/contract.rs": "t1"}


def keyed(files: dict) -> list[str]:
    return smoke.keys(files, smoke.declared(PLAN), ["tests/contract.rs"])[1]


def test_input_sources_refresh_the_short_input_and_every_consumer_only_when_needed():
    plan = smoke.declared({**PLAN, "input": {**PLAN["input"], "owns": ["fixtures/**"]}})
    files = {**FILES, "fixtures/story.json": "v1"}
    initial, stages = smoke.keys(files, plan, [])
    for changed in (FILES, {**files, "fixtures/story.json": "v2"}, {**files, "fixtures/ref.jpg": "new"}):
        updated, after = smoke.keys(changed, plan, [])
        assert initial != updated
        assert all(a != b for a, b in zip(stages, after, strict=True))
    assert smoke.keys({**files, "worker/ingest.py": "a2"}, plan, [])[0] == initial
    assert smoke.keys(files, smoke.declared(PLAN), [])[0] == smoke.digest(PLAN["input"]["command"])


def test_input_cannot_share_ownership_with_a_stage():
    plan = smoke.declared({**PLAN, "input": {**PLAN["input"], "owns": ["worker/**"]}})
    with pytest.raises(ValueError, match="smoke.input, receive"):
        smoke.keys(FILES, plan, [])


def test_a_changed_stage_reruns_from_itself_and_keeps_the_stages_before_it():
    before = keyed(FILES)
    after = keyed({**FILES, "worker/runners/dbs/x/y.py": "b3"})
    assert after[0] == before[0]   # receive is reused
    assert after[1] != before[1] and after[2] != before[2]   # separate runs, and diarize after it


def test_a_change_to_the_last_stage_reuses_every_stage_before_it():
    before, after = keyed(FILES), keyed({**FILES, "worker/diarize.py": "c2"})
    assert after[:2] == before[:2] and after[2] != before[2]


def test_a_shared_file_reruns_every_stage_and_docs_tests_and_the_plan_rerun_none():
    before = keyed(FILES)
    assert len(before) == len(STAGES)
    after = keyed({**FILES, "core/src/lib.rs": "s2"})
    assert all(a != b for a, b in zip(after, before, strict=True))
    for f in ("docs/design/core.md", ".wiki/measure.json", "tests/contract.rs"):
        assert keyed({**FILES, f: "changed"}) == before


def test_a_stage_command_or_the_input_command_changes_its_key():
    before = keyed(FILES)
    moved = smoke.declared({**PLAN, "stages": [STAGES[0], {**STAGES[1], "command": "s2 {in} {out} {data}"}, STAGES[2]]})
    _, after = smoke.keys(FILES, moved, ["tests/contract.rs"])
    assert [a == b for a, b in zip(after, before, strict=True)] == [True, False, False]
    other = smoke.declared({**PLAN, "input": {"command": "cut longer {out}"}})
    _, changed = smoke.keys(FILES, other, ["tests/contract.rs"])
    assert all(a != b for a, b in zip(changed, before, strict=True))


def test_a_file_two_stages_own_is_refused():
    two = smoke.declared({**PLAN, "stages": [STAGES[0], {**STAGES[1], "owns": ["worker/**"]}]})
    with pytest.raises(ValueError, match="함께 가진다"):
        smoke.keys(FILES, two, [])


@pytest.mark.parametrize("value, said", [
    (None, "input 과 stages"),
    ({"input": {"command": "cut"}, "stages": STAGES}, "smoke.input.command"),
    ({**PLAN, "input": {**PLAN["input"], "owns": [" "]}}, "smoke.input"),
    ({**PLAN, "stages": []}, "smoke.stages"),
    ({**PLAN, "stages": [{**STAGES[0], "id": "Bad"}]}, "`id`"),
    ({**PLAN, "stages": [{**STAGES[0], "owns": []}]}, "`owns`"),
    ({**PLAN, "stages": [{**STAGES[0], "command": "r {in} {out}"}]}, "{data}"),
    ({**PLAN, "stages": [{**STAGES[0], "minutes": 61}]}, "`minutes`"),
    ({**PLAN, "stages": [STAGES[0], STAGES[0]]}, "겹친다"),
])
def test_a_bad_declaration_is_refused_in_the_owners_words(value, said):
    with pytest.raises(ValueError, match=__import__("re").escape(said)):
        smoke.declared(value)


def test_smoke_billing_failure_stops_instead_of_requesting_code_changes(tmp_path, monkeypatch):
    from main import oneshot_measure

    spec = {"oneshot": {"stage": "build"}}
    failure = "HTTP 502 from local server, upstream HTTP 402 Payment Required"
    monkeypatch.setattr(oneshot_measure, "build_check", lambda *args: failure)
    with pytest.raises(smoke.oneshot_build.OwnerAction, match="HTTP 402"):
        smoke.smoked(tmp_path, None, spec)
    failure = "expected 200, got 502"
    assert smoke.smoked(tmp_path, None, spec) == failure


def test_smoke_repair_across_feedback_and_input_revision(tmp_path, monkeypatch):
    from main import oneshot_answers as sent, oneshot_build as build, oneshot_rrsi as rrsi

    files = dict(FILES)
    plan = {"smoke": smoke.declared(PLAN), "inputs": [{"kind": "secret", "env": "TOKEN", "id": "M1"}]}
    o = {"stage": "build", "smoke_revision": {"ts": 1}, "told": []}
    spec = {"repo": "budget", "oneshot": o}
    store = SimpleNamespace(folder=tmp_path, get=lambda: o, put=o.update)
    calls, prompts = [], []

    def gate(cmd, *args, **kwargs):
        if cmd.startswith("cut "):
            return 0, "", ""
        calls.append(cmd)
        return 1, f"common runner prefix\n{cause}: private", ""

    monkeypatch.setattr(smoke.oneshot_spec, "store", lambda _: store)
    monkeypatch.setattr(smoke.product, "folder", lambda _: tmp_path)
    monkeypatch.setattr(smoke.specs, "tracked_blobs", lambda *_: files)
    monkeypatch.setattr(smoke.specs, "note", lambda *_: None)
    monkeypatch.setattr(smoke.specs, "gate", gate)
    monkeypatch.setattr(build, "head", lambda _: files["worker/ingest.py"])
    monkeypatch.setattr(build, "run_as", lambda command, *_: command)
    monkeypatch.setattr(smoke.oneshot_runtime, "shared_env", lambda _: {"ONESHOT_SHARED_RUNTIME": str(tmp_path)})
    monkeypatch.setattr(smoke.pause, "launched", lambda *a, **kw: contextlib.nullcontext())
    monkeypatch.setattr(smoke.gpu_queue, "grant_scope", lambda *_: contextlib.nullcontext())
    monkeypatch.setattr(smoke.gpu_profile, "watch", lambda *a, **kw: contextlib.nullcontext(SimpleNamespace()))
    monkeypatch.setattr(build, "_repair_prompt", lambda _: "")
    monkeypatch.setattr(build.triage, "pending", lambda _: False)
    monkeypatch.setattr(build.oneshot_owner_data, "resources_text", lambda _: "")
    monkeypatch.setattr(build, "unless_stopped", lambda run, repo, follow: follow())
    monkeypatch.setattr(build, "send", lambda repo, stage, text: prompts.append(text))
    monkeypatch.setattr(build, "_stuck_or_fix_merge", lambda *_: prompts.append("handoff"))

    def trial():
        run = SimpleNamespace(halt=threading.Event(), author_calls=[], trial_summary="edit")
        o["inflight"] = {"experiment": {"scope": rrsi.scope(o, "build"), "stage": "build",
                                        "base": "base", "method": "repair"}}
        why = smoke.stages(tmp_path, run, spec, plan, {"TOKEN": "private"}, {"private": "[hidden]"}, run.halt)
        build._refuse_and_retry("budget", run, spec, "build", why, "check", build.head(tmp_path), {}, sent)
        o.update(rrsi.complete(o, run, {}, 1))
        return o["rrsi"]["history"][-1]

    cause = "ValueError"
    first = trial()
    o["told"].append({"text": "correct the implementation"})
    replay = trial()
    assert first["scope"] != replay["scope"] and replay["evaluation"] is None and len(calls) == 1
    assert o["attempts"] == 1 and "private" not in str(first)
    files["worker/ingest.py"], cause = "a2", "TypeError"
    trial()
    assert len(calls) == 2 and all(t in prompts[-1] for t in ("Switch strategy", "ValueError", "TypeError"))
    files["worker/ingest.py"] = "a3"
    trial()
    assert prompts[-1] == "handoff"
    o.update(smoke_revision={"ts": 2}, attempts=0)
    assert not trial()["smoke_failure"]["previous"] and len(calls) == 4


def test_stage_budget_fault_survives_a_report_correction(tmp_path, monkeypatch):
    from main import oneshot_omm_triage as triage, oneshot_rrsi as rrsi

    o = {"stage": "build", "built_head": "base", "measures": [{"head": "base", "folder": "run"}]}
    spec = {"repo": "demo", "worktree": str(tmp_path), "oneshot": o}
    plan = {"chapters": [{"id": "read"}, {"id": "render", "depends_on": ["read"], "smoke_stage": "draw"}]}
    monkeypatch.setattr(triage, "context_for", lambda spec, head=None: plan if head else (tmp_path, tmp_path))
    folder = tmp_path / "measure" / "run"
    folder.mkdir(parents=True)
    (folder / "input.log").write_text("ready", encoding="utf-8")
    monkeypatch.setattr(smoke.specs, "note", lambda *_: None)
    monkeypatch.setattr(smoke.oneshot_build, "run_as", lambda command, *_: command)
    monkeypatch.setattr(smoke.pause, "launched", lambda *a, **kw: contextlib.nullcontext())
    monkeypatch.setattr(smoke.gpu_queue, "grant_scope", lambda *_: contextlib.nullcontext())
    monkeypatch.setattr(smoke.gpu_profile, "watch", lambda *a, **kw: contextlib.nullcontext(SimpleNamespace()))
    output = "Warning: private token\ndraw: frame exceeded 33 ms for private"
    monkeypatch.setattr(smoke.specs, "gate", lambda *a, **kw: (1, output, ""))
    o["inflight"] = {"experiment": {"scope": rrsi.scope(o, "build"), "stage": "build",
                                    "base": "base", "method": "repair"}}
    run = SimpleNamespace(halt=threading.Event(), author_calls=[], trial_head="candidate")
    run.stop_detail = smoke.step(tmp_path, run, o, {}, {"private": "[hidden]"}, run.halt, "draw", "draw",
                                 tmp_path / "out", {}, 1, comparison="scope", key="full-key")
    o.update(rrsi.complete(o, run, {}, 1))
    ref = smoke.observation(o)["reference"]
    report = SimpleNamespace(halt=run.halt, author_calls=[], protocol_only=True, stop_detail="correct report")
    o.update(rrsi.complete(o, report, {}, 1))
    prompt = triage.prompt(spec)
    assert ref in prompt and "exceeded 33 ms" in prompt and "private" not in str(o["rrsi"])
    fault = {"node": "render", "verdict": "fault", "evidence": ref}
    proof = dict(root_cause="render", checked_upstream=[dict(node="read", verdict="ok", evidence="input.log"), fault],
                 why="렌더링 시간 초과", owns_touched=["render.py"], ambiguous=False)
    assert triage.check(spec, "", proof, ["render.py"])["last_diagnosis"] == proof
    fault["verdict"] = "ok"
    with pytest.raises(triage.ProtocolRefusal, match="결함 근거"):
        triage.check(spec, "", proof, ["render.py"])
    o["smoke_revision"] = {"ts": 2}
    assert not smoke.observation(o)


def test_the_smoke_grant_takes_the_largest_floor_of_the_steps_it_will_run(tmp_path):
    folder = tmp_path / "smoke"
    declared = {"resources": {"ram_gb": 2}, "input": {"resources": {"ram_gb": 5}},
                "stages": [{"id": "a", "resources": {"ram_gb": 3}}, {"id": "b", "resources": {"ram_gb": 9}}]}
    assert smoke.ram_floor(declared, folder, "input-key", ["key-a", "key-b"]) == 9
    (folder / "b" / "key-b").mkdir(parents=True)
    (folder / "b" / "key-b" / smoke.DONE).write_text("", encoding="utf-8")   # a reused stage asks for nothing
    assert smoke.ram_floor(declared, folder, "input-key", ["key-a", "key-b"]) == 5
    (folder / "input" / "input-key").mkdir(parents=True)
    (folder / "input" / "input-key" / smoke.DONE).write_text("", encoding="utf-8")
    assert smoke.ram_floor(declared, folder, "input-key", ["key-a", "key-b"]) == 3
    assert smoke.ram_floor({"input": {}, "stages": [{"id": "c"}]}, folder, "other-key", ["key-c"]) is None


def test_a_smoke_step_profiles_under_the_queue_grant(tmp_path, monkeypatch):
    seen = {}

    def watch(*args, **kwargs):
        seen.update(kwargs)
        return contextlib.nullcontext(SimpleNamespace(bounded=False))

    monkeypatch.setattr(smoke.gpu_profile, "watch", watch)
    monkeypatch.setenv("ONESHOT_RUNTIME_ROOT", str(tmp_path / "shared"))

    def gate(command, *args, **kwargs):
        assert kwargs["env"]["ONESHOT_SHARED_RUNTIME"] == str(tmp_path / "shared/budget")
        assert (tmp_path / "shared/budget").as_posix() in command
        return 0, "", ""

    monkeypatch.setattr(smoke.specs, "gate", gate)
    monkeypatch.setattr(smoke.specs, "note", lambda *a, **k: None)
    monkeypatch.setattr(smoke.oneshot_build, "run_as", lambda command, o, path: command)
    holder, tree = SimpleNamespace(name="grant"), tmp_path / "tree"
    tree.mkdir()
    assert smoke.step(tree, None, {}, {"APP_MODE": "1"}, {}, threading.Event(), "input", "cut {out} {runtime}",
                      tmp_path / "out", {}, 1, ("budget", "smoke.input", "head", {"ram_gb": 5}),
                      holder=holder) == ""
    assert seen["holder"] is holder and seen["resources"] == {"ram_gb": 5}

    def unscoped(command, *args, **kwargs):
        assert "ONESHOT_SHARED_RUNTIME" not in kwargs["env"]
        return 0, "", ""

    monkeypatch.setattr(smoke.specs, "gate", unscoped)
    assert smoke.step(tree, None, {}, {}, {}, threading.Event(), "input", "cut {out}",
                      tmp_path / "unscoped", {}, 1) == ""


@pytest.fixture
def smoke_transport(tmp_path, monkeypatch):
    from main import oneshot_measure

    files = dict(FILES)
    first = {"id": "S1", "contract": ["tests/contract.rs"]}
    second = {"id": "S2", "contract": ["tests/second.rs"]}
    state = {"stage": "build", "slices": [first, second], "active_slice": "S1", "built_head": "h1",
             "design_head": "design", "tests_head": "tests"}
    spec = {"repo": "budget", "oneshot": state, "worktree": str(tmp_path)}
    plan = {"smoke": smoke.declared(PLAN), "inputs": []}
    monkeypatch.setattr(smoke.oneshot, "WORK", tmp_path)
    monkeypatch.setattr(smoke.oneshot, "RUNS", tmp_path)
    monkeypatch.setattr(smoke.oneshot_spec, "store", lambda _: SimpleNamespace(folder=smoke.oneshot_spec.existing_folder(spec)))
    monkeypatch.setattr(oneshot_measure, "input_plan", lambda _: (state["built_head"], plan))
    monkeypatch.setattr(smoke.oneshot_build, "head", lambda _: state["built_head"])
    monkeypatch.setattr(smoke.specs, "tracked_blobs", lambda *_: files)
    monkeypatch.setattr(smoke.specs, "dirty", lambda _: False)
    monkeypatch.setattr(smoke.specs, "note", lambda *_: None)
    monkeypatch.setattr(smoke.oneshot_runtime, "shared_env", lambda _: {"ONESHOT_SHARED_RUNTIME": str(tmp_path)})
    monkeypatch.setattr(smoke.gpu_queue, "launched", lambda *a, **kw: contextlib.nullcontext())
    monkeypatch.setattr(smoke.gpu_queue, "grant_scope", lambda *_: contextlib.nullcontext())
    monkeypatch.setattr(smoke.gpu_profile, "watch", lambda *a, **kw: contextlib.nullcontext(SimpleNamespace()))
    return spec, files, plan


def test_failed_smoke_routes_only_its_outstanding_manual_input(tmp_path, monkeypatch, smoke_transport):
    from main import oneshot_measure as measure

    spec, _, plan = smoke_transport
    plan["inputs"] = [{"kind": "text", "id": "M1", "env": "SOURCE"},
                      {"kind": "text", "id": "M2", "env": "OTHER"},
                      {"kind": "secret", "id": "M3", "env": "TOKEN"},
                      {"kind": "text", "id": "M4", "env": "AUTO", "resolve": {"kind": "history"}}]
    plan["chapters"] = [{"smoke_stage": "receive", "cache_key_inputs": ["SOURCE", "TOKEN", "AUTO"]},
                        {"smoke_stage": "separate", "cache_key_inputs": ["OTHER"]}]
    env = {}
    monkeypatch.setattr(measure.exclusions, "verify", lambda *_: None)
    monkeypatch.setattr(measure, "planned", lambda *_: plan)
    monkeypatch.setattr(measure.oneshot_spec, "spec_of", lambda _: spec)
    monkeypatch.setattr(measure, "env_of", lambda *a, **kw: (env, {"private": "[hidden]"}))
    monkeypatch.setattr(measure.oneshot_owner_data, "also", lambda *_: None)
    monkeypatch.setattr(smoke.specs, "gate", lambda cmd, *a, **kw:
                        (0, "", "") if cmd.startswith("cut ") else (1, "ValueError: private", ""))
    run = SimpleNamespace(halt=threading.Event())
    with pytest.raises(smoke.oneshot_build.OwnerAction) as stop:
        smoke.smoked(tmp_path, run, spec)
    assert "M1" in str(stop.value) and "receive" in str(stop.value)
    assert not any(x in str(stop.value) for x in ("M2", "M3", "M4", "private"))
    env["SOURCE"] = "private"
    failure = smoke.smoked(tmp_path, run, spec)
    assert "ValueError: [hidden]" in failure and failure in str(stop.value)


def test_smoke_subconditions_preserve_a_bound_without_passing_the_stage(tmp_path, monkeypatch, smoke_transport):
    from main import oneshot_criteria as criteria

    spec, files, plan = smoke_transport
    state = spec["oneshot"]
    state["contract"] = ["tests/contract.rs"]
    metrics = [{"id": k, "unit": "ms", "pass": {"op": "<=", "value": n}} for k, n in (("target", 10), ("upper", 20))]
    stage = {**STAGES[0], "evidence_metrics": ["target", "upper"]}
    plan.update(metrics=metrics, smoke=smoke.declared({**PLAN, "stages": [stage]}, metrics))
    local = smoke.oneshot_spec.store(spec["repo"]).folder / "smoke"

    def gate(cmd, *a, **kw):
        if cmd.startswith("cut "):
            return 0, "", ""
        folder, keys = smoke.cached_stages(spec, local, state["built_head"])
        report = folder / "receive" / keys["receive"][:16] / "report.json"
        report.write_text(json.dumps({"metrics": values, "pass": True, "notes": "private"}), encoding="utf-8")
        return 1, "receive: exceeded target", ""

    monkeypatch.setattr(smoke.specs, "gate", gate)
    history = []
    for head, values, gain in (("a", {"target": 25, "upper": 25}, False),
                               ("b", {"target": 15, "upper": 15}, True), ("c", {"target": 9}, False)):
        state["built_head"] = files["worker/ingest.py"] = head
        run = SimpleNamespace(halt=threading.Event())
        assert smoke.stages(tmp_path, run, spec, plan, {}, {}, run.halt)
        item = {"head": head, "verdict": "rejected"}
        criteria.observe(item, run)
        tree = item["criteria"]
        assert not tree["value"] and tree["required"]["smoke"]["failed"] == ["receive"]
        assert criteria.progress(history, item) is gain and "private" not in str(tree)
        history.append(item)
    branch = history[1]["criteria"]["required"]["smoke.receive"]
    assert branch["failed"] == ["target"]
    assert branch["bounds"]["upper"] == {"actual": 15, "op": "<=", "limit": 20, "unit": "ms", "value": 1}
    assert tree["required"]["smoke.receive"]["unobserved"] == ["upper"]


def test_shared_smoke_cache_uses_only_the_lanes_matching_keys(tmp_path, monkeypatch, smoke_transport):
    from main import oneshot_measure

    spec, files, plan = smoke_transport
    state = spec["oneshot"]
    first, second = state["slices"]
    calls = []

    def gate(cmd, *a, **kw):
        calls.append(cmd.split()[0])
        if cmd.startswith("s ") and files["worker/runners/dbs/run.py"] == "broken":
            return 1, "ValueError: invalid stream", ""
        if cmd.startswith("s ") and files["worker/runners/dbs/run.py"] == "silent":
            return 1, "", ""
        return 0, state["built_head"], ""

    monkeypatch.setattr(smoke.specs, "gate", gate)
    turn = SimpleNamespace(halt=threading.Event())

    def run():
        calls.clear()
        state["contract"] = smoke.oneshot_slice.current(spec)["contract"]
        assert smoke.stages(tmp_path, turn, spec, plan, {}, {}, turn.halt) == ""
        return calls

    def status():
        return oneshot_measure.shown(spec)["measure"]["smoke_status"]

    assert run() == ["cut", "r", "s", "d"]
    first["status"] = "merged"
    files["tests/second.rs"] = "t2"
    state.update(active_slice="S2", built_head="h2")
    assert not any(s["cached"] for s in status())
    assert run() == []
    assert all(s["cached"] and s["verified"] and s["log_tail"] == "h1" for s in status())
    files["worker/runners/dbs/run.py"] = "changed"
    assert run() == ["s", "d"]
    assert [s["log_tail"] for s in status()] == ["h1", "h2", "h2"]
    state["smoke_revision"] = {"ts": 1}
    assert not any(s["cached"] for s in status())
    assert run() == ["cut", "r", "s", "d"]
    state.update(active_slice="S1", built_head="h1", smoke_revision=None)
    files.update(FILES)
    del files["tests/second.rs"]
    assert run() == []
    assert all(s["log_tail"] == "h1" for s in status())
    ordered = ("receive", "separate", "diarize")
    comparison = turn.smoke_observation[1]
    assert comparison and turn.smoke_observation == ("h1", comparison, ordered, ordered, "")
    files["worker/runners/dbs/run.py"] = "broken"
    state["built_head"] = "h3"
    assert smoke.stages(tmp_path, turn, spec, plan, {}, {}, turn.halt)
    assert calls == ["s"] and turn.smoke_observation == ("h3", comparison, ordered, ("receive",), "separate")
    state["rrsi"] = {"history": [{"verdict": "rejected", "smoke_failure": turn.smoke_failure}]}
    assert smoke.stages(tmp_path, turn, spec, plan, {}, {}, turn.halt)
    assert calls == ["s"] and turn.smoke_replay and turn.smoke_observation is None
    files["worker/runners/dbs/run.py"] = "silent"
    state["built_head"] = "h4"
    assert smoke.stages(tmp_path, turn, spec, plan, {}, {}, turn.halt)
    assert turn.smoke_failure is None and turn.smoke_observation == ("h4", comparison, ordered, ("receive",), "separate")


def test_concurrent_smoke_rechecks_after_the_writer_finishes_and_allows_stopping(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    out = tmp_path / "stage"
    out.mkdir()
    halt, tried = threading.Event(), threading.Event()
    args = (tmp_path, None, {}, {}, {}, halt, "stage", "run {out}", out, {}, 1)
    locked = smoke.oneshot_runtime.locked

    def lock(path):
        tried.set()
        return locked(path)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with smoke.oneshot_runtime.installing(out):
            monkeypatch.setattr(smoke.oneshot_runtime, "locked", lock)
            halt.set()
            with pytest.raises(ValueError, match="중지"):
                smoke.step(*args)
            halt.clear()
            tried.clear()
            waiting = pool.submit(smoke.step, *args)
            assert tried.wait(3)
            (out / smoke.DONE).touch()
        assert waiting.result(timeout=3) == "" and (out / smoke.DONE).is_file()


def test_smoke_stages_hold_their_queue_grant_while_they_profile(tmp_path, monkeypatch):
    holder, launched, watched, scoped = SimpleNamespace(name="grant"), [], [], []

    def launch(*args, **kwargs):
        launched.append((args, kwargs))
        return contextlib.nullcontext(holder)

    def watch(*args, **kwargs):
        watched.append((args, kwargs))
        return contextlib.nullcontext(SimpleNamespace(bounded=False))

    monkeypatch.setattr(smoke.gpu_queue, "launched", launch)
    monkeypatch.setattr(smoke.gpu_queue, "grant_scope", lambda h: (scoped.append(h), contextlib.nullcontext())[1])
    monkeypatch.setattr(smoke.gpu_profile, "watch", watch)
    monkeypatch.setattr(smoke.specs, "gate", lambda *a, **k: (0, "", ""))
    monkeypatch.setattr(smoke.specs, "note", lambda *a, **k: None)
    files = {"input.py": "v1", "stage.py": "v1"}
    monkeypatch.setattr(smoke.specs, "tracked_blobs", lambda path, head: files)
    monkeypatch.setattr(smoke.specs, "dirty", lambda path: False)
    monkeypatch.setattr(smoke.oneshot_build, "head", lambda path: "head")
    monkeypatch.setattr(smoke.oneshot_build, "run_as", lambda command, o, path: command)
    monkeypatch.setattr(smoke.oneshot_spec, "store", lambda repo: SimpleNamespace(folder=tmp_path / "store"))
    monkeypatch.setattr(smoke.product, "folder", lambda spec: tmp_path / "data")
    plan = {"smoke": smoke.declared({"input": {"command": "cut {out}", "owns": ["input.py"]},
                                     "stages": [{**STAGES[0], "owns": ["stage.py"]}]})}
    # Uncached input and stage each acquire a grant, bind grant_scope, and profile under that grant.
    assert smoke.stages(tmp_path, None, {"repo": "budget", "oneshot": {}}, plan, {}, {}, threading.Event()) == ""
    assert len(launched) == 2 and scoped == [holder, holder]
    assert [kw.get("holder") for _, kw in watched] == [holder, holder]
    # Cached input and stage acquire zero scheduler slots.
    launched.clear()
    scoped.clear()
    watched.clear()
    assert smoke.stages(tmp_path, None, {"repo": "budget", "oneshot": {}}, plan, {}, {}, threading.Event()) == ""
    assert launched == [] and scoped == [] and watched == []
    files["stage.py"] = "v2"
    assert smoke.stages(tmp_path, None, {"repo": "budget", "oneshot": {}}, plan, {}, {}, threading.Event()) == ""
    assert len(launched) == 1
    launched.clear()
    files["input.py"] = "v2"
    assert smoke.stages(tmp_path, None, {"repo": "budget", "oneshot": {}}, plan, {}, {}, threading.Event()) == ""
    assert len(launched) == 2
