"""Live command and host handshake for the ad measurement contract."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from main import oneshot_contract, oneshot_inspection as service, oneshot_measure_episodes as runner
from main.oneshot_measure_plan import evaluations
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_episode_evaluation import running  # noqa: F401
from test_oneshot_watch import store_at

WATCH = {"what": "ad", "output": "watch/ad.mp4", "reference": "watch/photo.jpg"}
SCENARIOS = ["packaged_food", "game", "prepared_food", "franchise", "cosmetics"]
RULE = {"target": "video", "inspection": "ad"}
BRIEF = {"brand_name": "Brand", "product_name": "Product", "key_benefit": "Cold"}


def test_only_the_bound_ad_contract_gets_the_inspection_protocol():
    tests = [{"test_name": k, "depends_on": ["M10"], "after_measure": {
        "episode": k, "classname": "contract", "file": "test.py"}} for k in SCENARIOS]
    o = {"design": {"tests": tests}}
    prompt = oneshot_contract.evidence_contract(o)
    assert "ONESHOT_INSPECTION" in prompt and "repair_ids" in prompt
    tests.pop()
    assert "ONESHOT_INSPECTION" not in oneshot_contract.evidence_contract(o)


@pytest.mark.parametrize("rule", [{"inspection": "ad"}, {**RULE, "inspection": "unknown"}, {**RULE, "gate": "owner"}])
def test_invalid_inspection_plan_is_rejected(rule):
    with pytest.raises(ValueError):
        evaluations([{"id": "game"}], [{"evaluation": rule}], dict(WATCH), {})


def test_ranges_cover_actual_frames_once():
    point = {"seen": "water", "expected": "ice", "defect": True, "frame_index": 0, "through": 1}
    assert service.coverage([point, dict(point, frame_index=2, through=3)], 4)
    for start in (1, 3, True):
        assert not service.coverage([point, dict(point, frame_index=start, through=3)], 4)
    assert not service.coverage([point], 1)
    assert not service.coverage([point], 3)


def request(out, context, n=1, previous=None):
    def file(key, suffix="mp4"):
        path = out / f"{key}-{n}.{suffix}"
        path.write_bytes((key if key == "ref" else path.name).encode())
        return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    plan = {"message": f"Cold {n}", "links": []}
    display = {"message": "시원하다", "source_version": str(n), "links": [],
               "cuts": [{"cut_id": "a", "summary": "물을 붓는다"}],
               "beats": [{"phase": phase, "summary": "시원하다"}
                         for phase in ("introduction", "development", "turn", "conclusion")]}
    return {**context, "round_id": str(n), "display_ko": display,
            "expected": {"campaign_brief": BRIEF, "cut_ids": ["a"], "allowed_facts": ["hidden"],
                         "events": [{"cut_id": "a", "event": "pour"}], "causes": ["gravity"],
                         "direction": "down", "story_plan_en": plan},
            "sources": [dict(file("source"), cut_id="a", prompt=f"pour {n}")], "reference": file("ref", "jpg"),
            "keyframe": file("key", "jpg"), "intervals": [[0, n]], "text_free": file("plain"), "final": file("ad"),
            "repair_actions": [{"action": a, "operation_id": a, "diagnosis": "missing ice", "diagnosis_sha256": previous}
                               for a in sorted(service.REPAIRS)] if previous else []}


def repaired(out, ctx, previous, result):
    req = request(out / result["repair_dir"], ctx, 2, previous)
    plan = json.dumps(req["expected"]["story_plan_en"], sort_keys=True, ensure_ascii=False)
    after = {"replan": hashlib.sha256(plan.encode()).hexdigest(), "regenerate_keyframe": req["keyframe"]["sha256"],
             "revise_motion": {"prompts": ["pour 2"], "sources": [req["sources"][0]["sha256"]]},
             "revise_edit": {"intervals": req["intervals"], "text_free": req["text_free"]["sha256"],
                             "final": req["final"]["sha256"]}}
    for action in req["repair_actions"]:
        key = action["action"]
        action.update(operation_id=result["repair_ids"][key], status="completed",
                      before=result["operation_inputs"][key], after=after[key])
    return req


def answer(store, prompt, name, check, halt, hide, images):
    if "Reconstruct" in prompt:
        assert not images and "hidden" not in prompt and "시원하다" in prompt and "Brand" not in prompt
        value = {**BRIEF, "events": [{"cut_id": "a", "event": "pour"}], "direction": "down", "causes": ["gravity"]}
    elif "feasible" in prompt:
        assert len(images) == 1
        value = {"feasible": False, "reason": "missing ice"}
    else:
        assert len(images) == 2
        if "Inspect sources" in prompt:
            assert 'Inspect only this cut: {"cut_id": "a"}' in prompt
        value = {"observations": [{"frame_index": 0, "through": 2, "seen": "water", "expected": "ice", "defect": True}],
                 "verified_facts": ["hidden"], "used_claims": [], **dict.fromkeys(service.FINAL, "visible")}
    return {**check(value), "usd": 0}


@pytest.fixture
def evaluator(monkeypatch):
    monkeypatch.setattr(service.watch, "evaluator", lambda store: ({}, "codex:test", "codex:test", None))
    monkeypatch.setattr(service.oneshot_media, "turn", answer)
    monkeypatch.setattr(service, "sheets", lambda path, *args: ([path], 3))


def test_native_mismatch_and_seal_survive_a_later_refusal(tmp_path, monkeypatch):
    out = tmp_path / "trial.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "game"}, {"head": "head"}, store_at(tmp_path)[0], threading.Event(), {})
    data = request(out, host.context)
    (out / "inspect-1.json").write_text(json.dumps(data), encoding="utf-8")

    def ask(key, model, effort, parts):
        if len(parts) > 1:
            assert (host.archive / "1/sealed.json").exists()
            raise service.watch.Blind("unavailable")
        assert "Brand" not in parts[0]["text"]
        value = {**BRIEF, "brand_name": "Other", "events": [{"cut_id": "a", "event": ""}], "direction": "", "causes": []}
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(value)}]}}]}

    monkeypatch.setattr(service.watch, "evaluator", lambda store: ({}, "gemini:test", "test", "key"))
    monkeypatch.setattr(service.watch, "ask", ask)
    assert host.poll()
    reply = json.loads((out / "inspection-1.json").read_bytes())
    blind, = reply["stage_comparisons"]
    assert not any(blind["comparison"][k] for k in ("events", "direction", "causes"))
    assert blind["expected"] == data["expected"]
    assert reply["error"] == "unavailable" and not blind["comparison"]["brand_name"]
    assert json.loads((out / blind["sealed_response"]).read_bytes())["brand_name"] == "Other"
    with pytest.raises(service.watch.Blind):
        host.finish(WATCH)


@pytest.mark.parametrize("swap", [None, "watch/ad.mp4", "sealed-1.json", "retained"])
@pytest.mark.usefixtures("running")
def test_live_inspection_before_each_contract(tmp_path, monkeypatch, evaluator, swap):
    # The producer can only submit the repaired video after reading the server's first diagnosis.
    import inspect
    script = tmp_path / "producer.py"
    script.write_text("import hashlib,json,os,shutil,sys,time\nBRIEF=" + repr(BRIEF) +
                      "\nREPAIRS=" + repr(service.REPAIRS) + "\nfrom pathlib import Path\n" +
                      inspect.getsource(request).replace("service.REPAIRS", "REPAIRS") + inspect.getsource(repaired) + """
out = Path(sys.argv[1])
ctx = json.loads(os.environ['ONESHOT_INSPECTION'])
eid = ctx['scenario_id']
assert ctx['commit'] == 'head' and ctx['build_id'] == 'build' and ctx['executable_sha256']
previous = None
for i in range(1, 3 if eid == 'packaged_food' else 2):
    req = request(out, ctx) if i == 1 else repaired(out, ctx, previous, result)
    media = out if i == 1 else out / result["repair_dir"]
    tmp = out / 'pending'
    tmp.write_text(json.dumps(req), encoding='utf-8')
    tmp.replace(out / f'inspect-{i}.json')
    response = out / f'inspection-{i}.json'
    end = time.monotonic() + 30
    while not response.exists() and time.monotonic() < end:
        time.sleep(.02)
    data = response.read_bytes()
    result = json.loads(data)
    assert 'error' not in result, result
    assert all(result[k] == v for k,v in ctx.items())
    blind, feasibility, sources, plain, final = result['stage_comparisons']
    assert blind['reviewer'] != feasibility['reviewer'] and not feasibility['feasible']
    assert blind['sealed_at'] <= blind['compared_at'] and all(blind['comparison'].values())
    assert hashlib.sha256((out / blind['sealed_response']).read_bytes()).hexdigest() == blind['sha256']
    assert sources["observations"][0]["cut_id"] == "a"
    assert final['last_frame'] == 2 and final['observations'][0]['defect']
    assert [p['frame_index'] for p in final['observations']] == [0, 1, 2]
    assert final['sha256'] == [req['final']['sha256']]
    previous = hashlib.sha256(data).hexdigest()
(out / 'watch').mkdir()
shutil.copyfile(media / req['final']['path'], out / 'watch/ad.mp4')
shutil.copyfile(media / req['reference']['path'], out / 'watch/photo.jpg')
(out / 'report.json').write_text(json.dumps({'metrics':{eid:True}, 'inspection_sha256':previous}))
""", encoding="utf-8")
    episodes = [{"id": k, "minutes": 1, "what": k, "metrics": [k]} for k in SCENARIOS]
    watch = dict(WATCH)
    evaluations(episodes, [{"evaluation": RULE}] * len(episodes), watch, {})
    plan = {"episodes": episodes, "watch": watch, "measure": {"command": "{out}"},
            "metrics": [{"id": k, "person": False, "pass": {"op": "==", "value": True}} for k in SCENARIOS]}
    o = {"built_head": "head", "tests_head": "tests", "runner": "pytest", "design": {"tests": [
        {"test_name": k, "after_measure": {"episode": k, "classname": "contract", "file": "test.py"}}
        for k in SCENARIOS]}}
    record = {"head": "head", "build": {"identity": "build", "folder": str(tmp_path), "launch": {"program": script.name}}}
    checked = []
    gate = runner.specs.gate

    def junit(tree, run, spec, command, env):
        eid = env["ONESHOT_EPISODE"]
        out = Path(env["ONESHOT_EVIDENCE_DIR"])
        assert len(list(out.glob("inspection-*.json"))) == (2 if eid == "packaged_food" else 1)
        if swap and swap != "retained":
            (out / swap).write_bytes(b"changed")
        checked.append(eid)
        return [("contract", eid, "test.py", "passed")]

    monkeypatch.setattr(runner.specs, "gate", lambda cmd, *a, **kw: gate(cmd, *a, argv=[sys.executable, str(script), cmd], **kw))
    monkeypatch.setattr(runner.oneshot_build, "run_as", lambda cmd, *_: cmd)
    monkeypatch.setattr(runner.oneshot_build, "literal", lambda path: path)
    monkeypatch.setattr(runner.oneshot_build, "junit", junit)
    def see(*args):
        assert not swap
        return {"majors": 0}

    if swap == "retained":
        keep = runner.kept_from

        def changed(raw, kept, *args, **kwargs):
            why = keep(raw, kept, *args, **kwargs)
            (kept / WATCH["reference"]).write_bytes(b"changed")
            return why

        monkeypatch.setattr(runner, "kept_from", changed)
    monkeypatch.setattr(service.watch, "see", see)
    raw = tmp_path / "run.raw"
    raw.mkdir()
    halt = runner.RUNNING["example"]["halt"]
    code, text, cut, ran = runner.episodes_run("example", plan, o, tmp_path, raw, dict(os.environ), halt, {}, "auto", record)
    if swap:
        episode, = record["episodes"]
        assert cut and not episode["ok"] and not episode["contracts_passed"]
        return
    assert not code and not cut, (text, cut)
    assert ran == checked == SCENARIOS
    assert all(e["ok"] and e["contracts_passed"] for e in record["episodes"])


@pytest.mark.parametrize("bad", ["run_id", "commit", "scenario_id", "round_id", "sha", "link", "leak", "early",
                                 "missing", "receipt", "tamper", "provider", "actions", "extra", "answer_key", "missing_cut", "gap", "archive"])
def test_missing_or_wrong_review_never_passes(tmp_path, evaluator, monkeypatch, bad):
    out = tmp_path / "trial.raw"
    out.mkdir()
    episode = {"id": "packaged_food" if bad == "actions" else "game"}
    host = service.Inspection(out, episode, {"head": "head"}, store_at(tmp_path)[0], threading.Event(), {"secret": "***"})
    data = request(out, host.context)
    if bad in data:
        data[bad] = "wrong"
    if bad == "sha":
        data["sources"][0]["sha256"] = "bad"
    if bad == "link":
        os.link(out / data["final"]["path"], tmp_path / "linked")
    if bad == "leak":
        data["display_ko"]["cuts"] = [{"campaign_brief": BRIEF}]
    if bad == "answer_key":
        data["display_ko"]["answer_key"] = BRIEF
    if bad == "missing_cut":
        data["display_ko"]["cuts"].append({"cut_id": "b", "summary": "얼음"})
        data["expected"]["cut_ids"].append("b")
        data["expected"]["events"].append({"cut_id": "b", "event": "freeze"})
    if bad == "archive":
        def swap(store, prompt, *args, **kwargs):
            if "feasible" in prompt:
                (host.archive / "1/sealed.json").write_bytes(b"{}")
            return answer(store, prompt, *args, **kwargs)
        monkeypatch.setattr(service.oneshot_media, "turn", swap)
    if bad == "early":
        (out / "inspect-2.json").write_text("{}", encoding="utf-8")
    if bad == "provider":
        def fail(*args, **kwargs):
            raise service.oneshot_media.Unavailable("secret")
        monkeypatch.setattr(service.oneshot_media, "turn", fail)
    if bad != "missing":
        (out / "inspect-1.json").write_text(json.dumps(data), encoding="utf-8")
        assert host.poll()
    if bad == "provider":
        with pytest.raises(service.watch.Blind, match=r"\*\*\*"):
            host.finish(WATCH)
        assert "secret" not in (out / "inspection-1.json").read_text(encoding="utf-8")
        return
    if bad == "archive":
        assert json.loads((out / "sealed-1.json").read_bytes())["brand_name"] == "Brand"
        assert host.error
    if bad in ("receipt", "tamper", "actions", "extra", "gap"):
        if bad == "gap":
            (out / "inspection-3.json").write_bytes(b"{}")
        assert not host.error
        (out / "watch").mkdir()
        shutil.copyfile(out / data["final"]["path"], out / WATCH["output"])
        shutil.copyfile(out / data["reference"]["path"], out / WATCH["reference"])
        receipt = {"inspection_sha256": "" if bad == "receipt" else host.previous}
        (out / "report.json").write_text(json.dumps(receipt), encoding="utf-8")
        if bad == "tamper":
            (out / "sealed-1.json").write_bytes(b"changed")
        if bad in ("actions", "extra"):
            second = request(out, host.context, 2, "wrong" if bad == "actions" else host.previous)
            (out / "inspect-2.json").write_text(json.dumps(second), encoding="utf-8")
            assert host.poll()
    assert host.finish(WATCH)


@pytest.mark.parametrize("bad", ["precomputed", "unchanged", "diagnosis", "before", "after", "status", "operation_id"])
def test_repairs_need_fresh_assets_and_completed_operations(tmp_path, evaluator, bad):
    out = tmp_path / "ad.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "packaged_food"}, {"head": "head"}, None, threading.Event(), {})
    first = request(out, host.context)
    if bad == "precomputed":
        request(out, host.context, 2)
    (out / "inspect-1.json").write_bytes(json.dumps(first).encode())
    assert host.poll() and not host.error
    result = json.loads((out / "inspection-1.json").read_bytes())
    second = repaired(out, host.context, host.previous, result)
    if bad == "unchanged":
        target = second["text_free"]
        shutil.copyfile(out / first["text_free"]["path"], host.repair_dir / target["path"])
        target["sha256"] = first["text_free"]["sha256"]
        edit = next(a for a in second["repair_actions"] if a["action"] == "revise_edit")
        edit["after"]["text_free"] = target["sha256"]
    elif bad != "precomputed":
        second["repair_actions"][0][bad] = "unrelated"
    (out / "inspect-2.json").write_bytes(json.dumps(second).encode())
    assert host.poll() and host.error and host.finish(WATCH)
    assert not json.loads((out / "inspection-2.json").read_bytes())["stage_comparisons"]


@pytest.mark.parametrize("count", ["0", "721"])
def test_out_of_range_is_product_evidence_failure(tmp_path, monkeypatch, count):
    monkeypatch.setattr(service.watch, "binary", lambda name: name)
    monkeypatch.setattr(service.watch, "ran", lambda *args: count)
    with pytest.raises(ValueError, match="720"):
        service.sheets(tmp_path / "ad.mp4", tmp_path / "frames", threading.Event())


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_frame_sheets_keep_partial_last_sheet(tmp_path):
    video = tmp_path / "real.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=24",
                    "-frames:v", "37", "-threads", "1", str(video)], check=True)
    images, count = service.sheets(video, tmp_path / "frames", threading.Event())
    assert len(images) == 2 and count == 37
