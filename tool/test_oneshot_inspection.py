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

    ids = list("abcde")
    phases = ["introduction", "development", "turn", "conclusion"]
    plan = {"message": f"Cold {n}",
            "beats": [{"phase": phase, "cut_ids": list(group)} for phase, group in zip(phases, ["a", "bc", "d", "e"])],
            "links": [{"link_id": a + b, "from_cut_id": a, "to_cut_id": b} for a, b in zip(ids, ids[1:])]}
    display = {"message": "시원하다", "source_version": str(n),
               "links": [{"link_id": link["link_id"], "summary": "이어진다"} for link in plan["links"]],
               "cuts": [{"cut_id": cid, "summary": "물을 붓는다"} for cid in ids],
               "beats": [{"phase": phase, "summary": "시원하다"} for phase in phases]}
    food = context.get("scenario_id") in ("prepared_food", "franchise")
    return {**context, "round_id": str(n), "display_ko": display,
            "expected": {"campaign_brief": BRIEF, "cut_ids": ids, "allowed_facts": ["hidden"], "excluded_claims": [],
                         "events": [{"cut_id": cid, "event": "pour"} for cid in ids], "causes": ["gravity"],
                         **({"visible_ingredients": ["tomato", "cheese"]} if food else {}),
                         "target_duration_sec": 15, "direction": "down", "story_plan_en": plan},
            "sources": [dict(file(cid), cut_id=cid, prompt=f"pour {cid} {n}") for cid in ids], "reference": file("ref", "jpg"),
            "keyframe": file("key", "jpg"), "intervals": [[0, n]], "text_free": file("plain"), "final": file("ad"),
            "repair_actions": [{"action": a, "operation_id": a, "diagnosis": "missing ice", "diagnosis_sha256": previous}
                               for a in sorted(service.REPAIRS)] if previous else []}


def repaired(out, ctx, previous, result):
    req = request(out / result["repair_dir"], ctx, 2, previous)
    plan = json.dumps(req["expected"]["story_plan_en"], sort_keys=True, ensure_ascii=False)
    after = {"replan": hashlib.sha256(plan.encode()).hexdigest(), "regenerate_keyframe": req["keyframe"]["sha256"],
             "revise_motion": {"prompts": [s["prompt"] for s in req["sources"]],
                               "sources": [s["sha256"] for s in req["sources"]]},
             "revise_edit": {"intervals": req["intervals"], "text_free": req["text_free"]["sha256"],
                             "final": req["final"]["sha256"]}}
    for action in req["repair_actions"]:
        key = action["action"]
        action.update(operation_id=result["repair_ids"][key], status="completed",
                      before=result["operation_inputs"][key], after=after[key])
    return req


def answer(store, prompt, name, check, halt, hide, images, schema=None):
    if "Reconstruct" in prompt:
        assert not images and "visible_ingredients" not in prompt and "hidden" not in prompt and "시원하다" in prompt and "Brand" not in prompt
        value = {**BRIEF, "events": [{"cut_id": cid, "event": "pour"} for cid in "abcde"],
                 "direction": "down", "causes": ["gravity"]}
    elif "feasible" in prompt:
        assert len(images) == 1
        value = {"feasible": False, "reason": "missing ice"}
    else:
        assert len(images) == 2
        if "Inspect sources" in prompt:
            assert "Inspect only this cut: " + json.dumps({"cut_id": images[1].stem[0]}) in prompt
        value = {"observations": [{"frame_index": 0, "through": 2, "seen": "water", "expected": "ice", "defect": True}],
                 "verified_facts": ["hidden"], "used_claims": [], **dict.fromkeys(service.FINAL, "visible")}
        if "Inspect final" in prompt:
            scenario = next(k for k in SCENARIOS if f"Scenario: {k}." in prompt)
            for field in service.VISIBILITY.get(scenario, ()):
                assert field in prompt
                value[field] = True
            if scenario in ("prepared_food", "franchise"):
                assert "Return ingredients" in prompt and '"visible_ingredients": ["tomato", "cheese"]' in prompt
                value["ingredients"] = ["tomato"] if scenario == "prepared_food" else ["tomato", "onion"]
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

    def ask(key, model, effort, parts, schema=None):
        if len(parts) > 1:
            assert (host.archive / "1/sealed.json").exists()
            raise service.watch.Blind("unavailable")
        assert "Brand" not in parts[0]["text"]
        value = {**BRIEF, "brand_name": "Other", "events": [{"cut_id": "a", "event": ""}], "direction": "", "causes": []}
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(value)}]}}],
                "usageMetadata": {"promptTokenCount": 1234}}

    monkeypatch.setattr(service.watch, "evaluator", lambda store: ({}, "gemini:test", "test", "key"))
    monkeypatch.setitem(service.watch.PRICES, "test", (1, 2))
    monkeypatch.setattr(service.watch, "ask", ask)
    assert host.poll()
    assert host.episode["inspections"][0]["direct_usd"] == 0.001234
    reply = json.loads((out / "inspection-1.json").read_bytes())
    blind, = reply["stage_comparisons"]
    assert not any(blind["comparison"][k] for k in ("events", "direction", "causes"))
    assert blind["expected"] == data["expected"]
    assert reply["error"] == "unavailable" and not blind["comparison"]["brand_name"]
    assert json.loads((out / blind["sealed_response"]).read_bytes())["brand_name"] == "Other"
    with pytest.raises(service.watch.Blind):
        host.finish(WATCH)


@pytest.mark.parametrize("swap", [None, "watch/ad.mp4", "sealed-1.json", "retained", "negative", "missing"])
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
    while True:
        try:
            data = response.read_bytes()
            break
        except (FileNotFoundError, PermissionError):  # Windows can expose the rename before releasing the handle.
            if time.monotonic() >= end:
                raise
            time.sleep(.02)
    result = json.loads(data)
    assert 'error' not in result, result
    assert all(result[k] == v for k,v in ctx.items())
    blind, feasibility, sources, plain, final = result['stage_comparisons']
    assert blind['reviewer'] != feasibility['reviewer'] and not feasibility['feasible']
    assert blind['sealed_at'] <= blind['compared_at'] and all(blind['comparison'].values())
    assert hashlib.sha256((out / blind['sealed_response']).read_bytes()).hexdigest() == blind['sha256']
    assert [p["cut_id"] for p in sources["observations"][::3]] == list("abcde")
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

    if swap in ("negative", "missing"):
        def amended(store, prompt, name, check, *args, **kwargs):
            def change(value):
                if "Inspect final" in prompt:
                    if swap == "missing":
                        del value["tab_figure"]
                    else:
                        value["open_can"] = False
                return check(value)
            return answer(store, prompt, name, change, *args, **kwargs)
        monkeypatch.setattr(service.oneshot_media, "turn", amended)

    def junit(tree, run, spec, command, env):
        eid = env["ONESHOT_EPISODE"]
        out = Path(env["ONESHOT_EVIDENCE_DIR"])
        responses = sorted(out.glob("inspection-*.json"))
        assert len(responses) == (2 if eid == "packaged_food" else 1)
        for path in responses:
            result = json.loads(path.read_bytes())
            final = next(r for r in result["stage_comparisons"] if r["stage"] == "final")
            if eid == "packaged_food":
                assert final["open_can"] is (swap != "negative") and final["tab_figure"] and final["label"]
            elif eid == "game":
                assert final["item_race"]
            elif eid == "cosmetics":
                assert final["applicator"] and final["formulation"] and final["label"]
            else:
                manifest = json.loads((out / "inspect-1.json").read_bytes())["expected"]
                visible = set(manifest["visible_ingredients"])
                if eid == "prepared_food":
                    assert final["shape"] and final["texture"]
                    assert final["ingredients"] and set(final["ingredients"]) <= visible
                else:
                    assert set(final["ingredients"]) & visible
                    assert final["ingredients"] == ["tomato", "onion"]
        if swap == "negative":
            return [("contract", eid, "test.py", "failed")]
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
        if swap == "missing":
            assert cut and not checked and not episode["ok"]
            archive = tmp_path / episode["inspection_folder"] / "1/response.json"
            final = json.loads(archive.read_bytes())["stage_comparisons"][-1]
            assert final["missing_observations"] == ["tab_figure"] and "tab_figure" not in final
            assert final["open_can"] and final["observations"]
            return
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
        data["sources"].pop()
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


@pytest.mark.parametrize("bad", [".", "watch", "clips", "clips/sub", "unchanged", "diagnosis", "before", "after", "status", "operation_id"])
def test_repairs_need_fresh_assets_and_completed_operations(tmp_path, evaluator, bad):
    out = tmp_path / "ad.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "packaged_food"}, {"head": "head"}, None, threading.Event(), {})
    first = request(out, host.context)
    staged = bad in (".", "watch", "clips", "clips/sub")
    if staged:
        (out / bad).mkdir(parents=True, exist_ok=True)
        request(out / bad, host.context, 2)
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
    elif not staged:
        second["repair_actions"][0][bad] = "unrelated"
    (out / "inspect-2.json").write_bytes(json.dumps(second).encode())
    assert host.poll() and host.error and host.finish(WATCH)
    assert not json.loads((out / "inspection-2.json").read_bytes())["stage_comparisons"]


@pytest.mark.parametrize("bad", ["beats", "cuts", "links", "missing", "overlap", "excluded", "facts"])
def test_stale_plan_or_invalid_manifest_never_reaches_review(tmp_path, evaluator, bad):
    out = tmp_path / "ad.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "game"}, {"head": "head"}, None, threading.Event(), {})
    data = request(out, host.context)
    expected = data["expected"]
    plan = expected["story_plan_en"]
    if bad == "beats":
        plan["beats"][-1]["cut_ids"].append("f")
    elif bad == "cuts":
        plan["cuts"] = [{"cut_id": cid} for cid in "abcdef"]
    elif bad == "links":
        plan["links"][0]["to_cut_id"] = "c"
    elif bad == "overlap":
        plan["beats"][1]["cut_ids"].insert(0, "a")
    elif bad == "missing":
        del expected["excluded_claims"]
    elif bad == "excluded":
        expected["excluded_claims"] = [None]
    else:
        expected["allowed_facts"] = [{"fact": ""}]
    (out / "inspect-1.json").write_bytes(json.dumps(data).encode())
    assert host.poll() and host.error
    result = json.loads((out / "inspection-1.json").read_bytes())
    assert not result["stage_comparisons"]
    if bad in ("beats", "cuts"):
        assert result["required_cuts"] == list("abcdef") and result["missing_cuts"] == ["f"]


def test_short_plan_can_share_an_adjacent_boundary_only_once(tmp_path):
    expected = request(tmp_path, {})["expected"]
    expected.update(target_duration_sec=6, cut_ids=list("abc"))
    plan = expected["story_plan_en"]
    plan["links"] = plan["links"][:2]
    cuts = plan["cuts"] = [{"cut_id": cid} for cid in "abc"]
    for beat, cid in zip(plan["beats"], "abbc"):
        beat["cut_ids"] = [cid]
    assert service.planned_cuts(expected, cuts, {}) == list("abc")
    plan["beats"][-1]["cut_ids"] = ["b", "c"]
    with pytest.raises(ValueError):
        service.planned_cuts(expected, cuts, {})


RICH_FACT = {"fact": "open can", "source": "label", "rank": 1, "active": True, "tags": ["red"], "note": None,
             "metadata": {"weight": 0.25, "empty": [], "mixed": [True, 1, "a", 2, {"page": 1}, {"page": 2}]}}


@pytest.mark.parametrize("fact", [{"fact": "open can"}, RICH_FACT])
def test_unsupported_verification_and_actual_claims_survive(tmp_path, evaluator, monkeypatch, fact):
    out = tmp_path / "ad.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "game"}, {"head": "head"}, None, threading.Event(), {})
    data = request(out, host.context)
    data["expected"].update(allowed_facts=[fact, "Cold"], excluded_claims=["hidden"])

    def review(store, prompt, name, check, *args, **kwargs):
        if "Inspect final" in prompt:
            shapes = kwargs["schema"]["properties"]["verified_facts"]["items"]["anyOf"]
            assert service.fact_schema(fact) in shapes

            def claims(value):
                return check(dict(value, verified_facts=["hidden", fact, "unknown"], used_claims=["hidden", "Cold"]))
            return answer(store, prompt, name, claims, *args, **kwargs)
        return answer(store, prompt, name, check, *args, **kwargs)

    monkeypatch.setattr(service.oneshot_media, "turn", review)
    (out / "inspect-1.json").write_bytes(json.dumps(data).encode())
    assert host.poll() and not host.error
    final = json.loads((out / "inspection-1.json").read_bytes())["stage_comparisons"][-1]
    assert final["verified_facts"] == [fact] and final["unsupported_facts"] == ["hidden", "unknown"]
    assert final["used_claims"] == ["hidden", "Cold"] and final["excluded_used_claims"] == ["hidden"]


@pytest.mark.parametrize("field,value", [("visible_ingredients", []), ("visible_ingredients", "tomato"),
                                         ("ingredients", []), ("ingredients", ["onion"]), ("ingredients", "tomato"),
                                         ("shape", "false"), ("texture", False)])
def test_food_observations_are_typed_and_never_filled_from_the_manifest(tmp_path, evaluator, monkeypatch, field, value):
    out = tmp_path / "ad.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "prepared_food"}, {"head": "head"}, None, threading.Event(), {})
    data = request(out, host.context)
    if field == "visible_ingredients":
        data["expected"][field] = value

    def amended(store, prompt, name, check, *args, **kwargs):
        def change(row):
            if "Inspect final" in prompt:
                row[field] = value
            return check(row)
        return answer(store, prompt, name, change, *args, **kwargs)

    monkeypatch.setattr(service.oneshot_media, "turn", amended)
    (out / "inspect-1.json").write_bytes(json.dumps(data).encode())
    assert host.poll()
    result = json.loads((out / "inspection-1.json").read_bytes())
    if field == "visible_ingredients":
        assert result["error"] and not result["stage_comparisons"]
    elif isinstance(value, str):
        assert result["error"]
    else:
        assert "error" not in result and result["stage_comparisons"][-1][field] == value


def test_scan_refuses_overflow_and_skips_links(tmp_path, evaluator, monkeypatch):
    out = tmp_path / "ad.raw"
    out.mkdir()
    host = service.Inspection(out, {"id": "packaged_food"}, {"head": "head"}, None, threading.Event(), {})
    first = request(out, host.context)
    outside = tmp_path / "outside"
    outside.write_bytes(b"linked")
    os.link(outside, out / "linked.mp4")
    folder = tmp_path / "external"
    folder.mkdir()
    (folder / "other.mp4").write_bytes(b"external")
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(folder), str(out / "watch"))
    else:
        (out / "watch").symlink_to(folder, target_is_directory=True)
    (out / "inspect-1.json").write_bytes(json.dumps(first).encode())
    assert host.poll() and not host.error
    assert service.digest(outside) not in host.staged
    assert service.digest(folder / "other.mp4") not in host.staged
    monkeypatch.setattr(service, "MAX_STAGED_ENTRIES", 1)
    with pytest.raises(ValueError, match="항목"):
        host.issue_repairs(json.loads((out / "inspection-1.json").read_bytes()))


def test_cancelled_probe_is_unjudged(tmp_path, monkeypatch):
    monkeypatch.setattr(service.watch, "binary", lambda name: name)
    monkeypatch.setattr(service.watch, "ran", lambda *args: None)
    with pytest.raises(service.watch.Blind):
        service.sheets(tmp_path / "ad.mp4", tmp_path / "frames", threading.Event())


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_audio_only_mp4_is_product_evidence_failure(tmp_path):
    video = tmp_path / "audio.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "0.1",
                    "-c:a", "aac", "-threads", "1", str(video)], check=True)
    with pytest.raises(ValueError, match="영상 스트림"):
        service.sheets(video, tmp_path / "frames", threading.Event())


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


def test_strict_schema_for_each_stage_and_scenario():
    def strict(node):
        assert not {"minimum", "maximum"}.intersection(node)
        assert not isinstance(node.get("type"), list)
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])
            for field in node["properties"].values():
                strict(field)
        if "items" in node:
            strict(node["items"])
        for item in node.get("anyOf", []):
            strict(item)

    def root(schema):
        strict(schema)
        assert schema["type"] == "object"
        assert schema["properties"]["error"] == {"anyOf": [{"type": "null"}, {"type": "string"}]}

    for scenario in SCENARIOS:
        for stage in ("reconstruction", "feasibility", "sources", "text_free", "final"):
            schema = service.inspection_schema(stage, scenario, allowed_facts=[RICH_FACT])
            root(schema)
            assert service.example(schema)["error"] is None
            if stage == "final":
                for flag in service.VISIBILITY.get(scenario, ()):
                    assert schema["properties"][flag] == {"type": "boolean"}
                assert ("ingredients" in schema["required"]) == (scenario in service.INGREDIENTS)
    for schema in (service.watch.verdict_schema({}), service.watch.verdict_schema({"rubric": ("c1", "c2")}),
                   service.watch.oneshot_ear.SCHEMA):
        root(schema)
        for score in schema["properties"]["scores"]["properties"].values():
            assert score == {"type": "integer", "enum": [1, 2, 3, 4, 5]}


def test_verified_fact_shapes_keep_nested_types_and_deduplicate_metadata():
    allowed = ["plain", {"fact": "base"}, RICH_FACT, dict(reversed(list(RICH_FACT.items())))]
    schema = service.inspection_schema("final", "game", allowed_facts=allowed)
    text, base, rich = schema["properties"]["verified_facts"]["items"]["anyOf"]
    assert text == {"type": "string"} and base == service.oneshot_media.obj(fact=text)
    assert set(rich["required"]) == set(RICH_FACT)
    fields = rich["properties"]
    assert fields["active"]["type"] == "boolean" and fields["rank"]["type"] == "integer"
    assert fields["tags"] == {"type": "array", "items": text} and fields["note"]["type"] == "null"
    nested = fields["metadata"]["properties"]
    assert nested["weight"]["type"] == "number" and nested["empty"] == fields["tags"]
    assert nested["mixed"]["items"]["anyOf"] == [
        {"type": "boolean"}, {"type": "integer"}, text, service.oneshot_media.obj(page={"type": "integer"})]
    assert service.example(schema)["verified_facts"] == ["..."]
    example = service.example(rich)
    assert example["note"] is None and example["metadata"]["weight"] == 0.0


POINT = {"frame_index": 0, "through": None, "seen": "ice", "expected": "water", "defect": True}


@pytest.mark.parametrize("change,reason", [
    ({"frame_index": 1}, "expected 0"), ({"through": 2}, "<= 1"), ({"through": -1}, "must satisfy"),
    ({"through": True}, ".through"), ({"frame_index": False}, ".frame_index"),
    ({"seen": ""}, ".seen"), ({"expected": " "}, ".expected"), ({"defect": 1}, ".defect"),
])
def test_frame_range_diagnostics(change, reason):
    assert reason in service.coverage_error([{**POINT, **change}], 2)


def test_null_end_gap_overlap_and_incomplete_ranges():
    assert service.coverage([POINT], 1)
    for index in (0, 2):
        assert "observations[1]" in service.coverage_error([POINT, {**POINT, "frame_index": index}], 3)
    assert "ended at frame 0" in service.coverage_error([POINT], 2)


@pytest.mark.parametrize("fenced", [False, True])
def test_array_rejection_corrects_stateless_turn_and_keeps_masked_copy(tmp_path, monkeypatch, fenced):
    store, state = store_at(tmp_path)
    calls = []
    points = [{**POINT, "seen": "private ice", "through": 123}]
    assert service.coverage(points, 124)

    def ask(local, role, system, text, where, images, **kwargs):
        calls.append(text)
        assert where != local.folder and where.exists()
        assert kwargs["schema"] == service.inspection_schema("sources")
        assert '"observations": [{' in text
        if len(calls) == 1:
            return json.dumps(points), {}, True
        reply = json.dumps({"observations": points, "error": None})
        if fenced:
            reply = "```oneshot-inspection\n" + reply + "\n```"
        return reply, {}, True

    monkeypatch.setattr(service.watch, "evaluator", lambda store: ({}, "codex:test", "", None))
    monkeypatch.setattr(service.oneshot_media.oneshot, "ask", ask)
    result = service.review(store, threading.Event(), {"private": "***"}, "Inspect sources", "sources", count=124)
    assert result["observations"][0]["seen"] == "*** ice"
    assert len(calls) == 2 and "got list" in calls[1] and "<previous-refused-answer>" in calls[1]
    assert "*** ice" in calls[1] and "private" not in calls[1] and not state.get("stopped")
    copy, = (tmp_path / "media-refused").glob("refused-*-final.txt")
    assert "*** ice" in copy.read_text(encoding="utf-8")


def test_model_error_preserves_masked_reason_and_existing_path(tmp_path, monkeypatch):
    store, state = store_at(tmp_path)
    monkeypatch.setattr(service.watch, "evaluator", lambda store: ({}, "codex:test", "", None))
    monkeypatch.setattr(service.oneshot_media.oneshot, "ask", lambda *a, **kw: ('{"error":"missing private"}', {}, True))
    with pytest.raises(service.watch.Blind, match=r"missing \*\*\*") as error:
        service.review(store, threading.Event(), {"private": "***"}, "Inspect", "sources", count=1)
    copy, = (tmp_path / "media-refused").glob("refused-watch-2-*-final.txt")
    assert str(copy) in str(error.value) and "private" not in copy.read_text(encoding="utf-8")
    assert not state.get("stopped")


def test_failed_media_turn_keeps_masked_final_without_stream(tmp_path, monkeypatch):
    from unittest.mock import Mock

    store, state = store_at(tmp_path, {"evaluator": {"model": "codex:test", "effort": ""}})
    chat = Mock()
    chat.say.return_value = [Mock(kind="done", text="failed private", meta={"error": True})]
    monkeypatch.setattr(service.oneshot_media.oneshot, "ChatSession", lambda *args, **kwargs: chat)
    with pytest.raises(service.watch.Blind) as error:
        service.review(store, threading.Event(), {"private": "***"}, "Inspect", "sources", count=1)
    copy, = (tmp_path / "media-refused").glob("refused-watch-1-*-final.txt")
    assert copy.read_text(encoding="utf-8") == "failed ***"
    assert str(copy) in str(error.value) and "private" not in str(error.value)
    assert not state.get("stopped")
