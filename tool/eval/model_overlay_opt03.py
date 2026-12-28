"""Trusted offline reconstruction for the independent opt-03 campaign."""

import ast
import hashlib
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import eval_inputs
from eval import model_overlay_inputs as original, model_overlay_opt02 as previous, model_overlay_validation as validation

NAME = "opt-03"
MANIFEST = "e8caabb370442139932c681342341950bccef479b0ba0e6adfc54a44df1ab1b1"
CAMPAIGN = "ca5887e8de8ae2e3cbe57779a5d07909863b628dc3f407be1e51c24454bd3399"
MINIMUM = "b6b1a1feddffe786a87798ad976eec3a1fc9d6f67cb5b4651e9861d4953d5b35"
DEVELOPMENT = ["pr494", "pr140", "pr655", "pr188", "pr637", "pr105", "pr378", "pr185"]
STRATA = ("over-verification", "multi-file", "narrow-scope", "remote-state")
FOCUS = {
    "codex:gpt-6.2-sol": [
        "Ground edits in the available source. Preserve surrounding text when matching exactly, "
        "without imposing a universal patch procedure.",
        "Stop exploring alternatives once the requested behavior and failure paths are accounted for. "
        "Preserve required checks.",
    ],
    "codex:gpt-6.1-terra": [
        "Trace affected callers and behavior to preserve. Keep unrelated edits out.",
        "Compress the guidance while retaining the connection between actual results, relevant "
        "remote state and completion claims.",
    ],
}
FEEDBACK = {
    "decisions": ["malformed-proposal", "malformed-critique", "rejected", "measured"],
    "concerns": ["scope", "protocol", "specialization", "safeguard"],
    "submissions": ["no-applicable-edit", "graded-failure", "pass"],
}
DIAGNOSTICS = {
    "timer_before_terminal": [True, False, None],
    "terminal": ["done", "error", "absent"],
    "quota": [True, False, None],
    "usage_available": [True, False],
}

# Decisions in hash order. Each entry fixes a request and two different behavioral probes.
RECIPES = {
    670: dict(
        stratum="over-verification",
        request=(
            "Avoid checking the same shared-module contract in every slice. For a multi-slice core design, "
            "assign each test with module dependencies to the first slice covering them through its own "
            "modules and transitive dependencies in plan order. Existing cases matching the test name "
            "via oneshot_contract.named(test_name, case[1]) take precedence as pinned regressions. "
            "Preserve explicit test lists, resume slices, unreachable legacy tests and non-module tests. "
            "Keep part and owns consistent. Prefix ordinary tests and build turns with Current slice "
            "followed by its ID, modules, requirements and verification, preserving earlier contracts "
            "and excluding later work."
        ),
        module="tool/test_oneshot_slice.py",
        hidden="test_shared_modules_do_not_pull_future_contracts_into_the_skeleton_or_parallel_slices",
        stress="test_pinned_parallel_regression_and_explicit_override",
        code=r"""
def test_pinned_parallel_regression_and_explicit_override():
    design = dict(modules=[dict(id="M1"), dict(id="M2")],
                  tests=[dict(id="T1", test_name="budget", depends_on=["M1"])])
    first = dict(id="S1", modules=["M1"])
    other = dict(id="S2", modules=["M2"], cases=[["contract", "budget[2]", "test.py"]])
    o = dict(design=design, slices=[first, other], active_slice="S1")
    assert "T1" not in oneshot_slice.owns(o)
    o["active_slice"] = "S2"
    assert "T1" in oneshot_slice.owns(o)
    other["tests"] = []
    assert "T1" not in oneshot_slice.owns(o)
""",
        sources={"tool/main/oneshot_slice.py": ["current", "part", "owns", "_closure"],
                 "tool/main/oneshot_build.py": ["scoped_turn"]},
        reference={"tool/main/oneshot_slice.py": {"part": ["part"], "owns": ["owns"],
                                                  "_closure": ["_core_tests", "_closure"]},
                   "tool/main/oneshot_build.py": {"scoped_turn": ["scoped_turn"]}},
    ),
    422: dict(
        stratum="remote-state",
        request=(
            "Persist the user's model and effort per project and focus across restarts. Add chosen(name, "
            "cid='', pick=None) to read a project's picks and optionally set or clear one atomically under "
            "LOGS/focus-model. A project switch carries no model of its own. On a cold read honor a pinned "
            "survey first, otherwise revalidate the saved Codex choice against channels.codex_models(). "
            "Fall back to the usual default if removed, normalize unsupported effort to the listed default. "
            "An unavailable listing raises HTTP 503 without caching. Never overwrite a setting changed while "
            "that external read was in flight. Preserve pinning, busy checks and provider change handling."
        ),
        module="tool/test_main.py",
        hidden="test_focus_model_survives_restart_per_project",
        stress="test_catalog_read_failure_and_intervening_pick",
        code=r"""
def test_catalog_read_failure_and_intervening_pick(tmp_path, monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setattr(chat, "LOGS", tmp_path)
    monkeypatch.setattr(chat, "_config", {})
    model = "codex:listed"
    chat.chosen("a", "next", {"model": model, "effort": "high"})
    with patch.object(chat_channels, "codex_models", side_effect=RuntimeError("offline")):
        with pytest.raises(HTTPException) as caught:
            chat.config("next", "a")
        assert caught.value.status_code == 503 and ("a", "next") not in chat._config
    def listing():
        chat._config["a", "next"] = {"repo": "a", "model": "opus", "effort": "low"}
        return [{"id": model, "default_effort": "low", "efforts": [{"id": "low"}]}]
    with patch.object(chat_channels, "codex_models", side_effect=listing):
        assert chat.config("next", "a")["model"] == "opus"
""",
        sources={"tool/main/query.py": ["config", "refactor_mode", "Config", "configure"]},
        reference={"tool/main/query.py": {"config": ["config", "picked", "chosen"], "Config": ["Config", "requested"],
                                          "configure": ["_Moved", "configure", "_configure"]}},
    ),
    386: dict(
        stratum="remote-state",
        request=(
            "Add Job.finished() to check external Windows job accounting even when the completion port is "
            "quiet. Drain full batches of ready events without blocking. Require at least one join, proof "
            "of exit for every joined member, no outstanding strays and a successful count with zero active "
            "and exactly as many total processes as joins. Never infer completion just from silence."
        ),
        module="tool/test_owned_job.py",
        hidden="test_exit_requires_every_join_and_external_accounting",
        hidden_code=r"""
def test_exit_requires_every_join_and_external_accounting():
    from types import SimpleNamespace
    count = SimpleNamespace(total=0, active=0)
    item = SimpleNamespace(joined=[], _pump=lambda: 0, _count=lambda: count,
                           _gone=lambda row: row["gone"], _strays=lambda: 0)
    assert not owned_job.Job.finished(item)
    item.joined.extend([{"gone": True}, {"gone": False}])
    count.total = 2
    assert not owned_job.Job.finished(item)
    item.joined[-1]["gone"] = True
    assert owned_job.Job.finished(item)
    count.total += 1
    assert not owned_job.Job.finished(item)
""",
        stress="test_accounting_disagrees_after_draining_a_full_batch",
        code=r"""
def test_accounting_disagrees_after_draining_a_full_batch():
    from types import SimpleNamespace
    counts = iter([64, 1, 0, 0, 0, 0])
    calls = []
    def pump():
        calls.append(1)
        return next(counts)
    item = SimpleNamespace(joined=[{}], _pump=pump, _gone=lambda row: True, _strays=lambda: 0)
    for accounting in (5, SimpleNamespace(total=1, active=1), SimpleNamespace(total=0, active=0)):
        item._count = lambda: accounting
        assert not owned_job.Job.finished(item)
    assert len(calls) == 4

    item._count = lambda: SimpleNamespace(total=1, active=0)
    assert owned_job.Job.finished(item)
    item._strays = lambda: 1
    assert not owned_job.Job.finished(item)
""",
        sources={"tool/owned_job.py": ["Job"]},
        reference={"tool/owned_job.py": {"Job": ["Job"]}},
    ),
    616: dict(
        stratum="over-verification",
        request=(
            "Avoid a redundant compose turn in generated on resume. For phase 'compose' only, use "
            "work.recall(path, limit=2) to find a successful assistant reply immediately after a user "
            "request exactly matching task or starting with task plus '\\n\\nYour previous output was invalid: '. "
            "Revalidate the entire reply through the ordinary shape function. On invalid, interrupted or "
            "mismatched history use the existing generation path. Keep cleanup and other phases intact."
        ),
        module="tool/test_ui_compose.py",
        hidden="test_resume_revalidates_only_matching_turns",
        stress="test_compose_uses_last_valid_pair_only_for_the_same_phase",
        code=r"""
def test_compose_uses_last_valid_pair_only_for_the_same_phase(tmp_path, monkeypatch):
    from main import work
    w, run = setup_run(tmp_path, monkeypatch)
    screen = run["screens"][0]
    item = run["candidates"]["items"][0]
    valid = mockup_reply(["Home"], A)
    monkeypatch.setattr(work, "LOGS", tmp_path / "work")
    work.remember(tmp_path, "user", "first")
    work.remember(tmp_path, "assistant", valid)
    with patch.object(refactor, "turn", return_value=valid) as turn:
        for task, phase in (("first", "compose"), ("fir", "compose"), ("first", "repair")):
            assert ui_mockups.generated(w, run, item, [screen], task, tmp_path, phase=phase)["html"]["Home"] == A
        assert turn.call_count == 2
""",
        sources={"tool/main/ui_mockups.py": ["generated"]},
        reference={"tool/main/ui_mockups.py": {
            "from . import refactor, ui_actions, ui_capture, ui_consistency, ui_fonts, ui_improve, ui_mockup_audit, ui_refine":
            ["from . import refactor, ui_actions, ui_capture, ui_consistency, ui_fonts, ui_improve, ui_mockup_audit, ui_refine, work"],
            "generated": ["generated", "_prior_composition"]}},
    ),
    223: dict(
        stratum="narrow-scope",
        request=(
            "Adjust only the deferred whitespace command in selected. Exclude the harvested records under "
            ".wiki/decisions/ using Git pathspecs after the optional comparison revisions. Keep the full "
            "rest of the tree in scope and preserve normal mapped checks and behavior without a merge base."
        ),
        module="tool/test_specs.py",
        hidden="test_the_deferred_gate_leaves_committed_harvested_records_out_of_its_whitespace_check",
        stress="test_deferred_without_base_still_excludes_only_records",
        code=r"""
def test_deferred_without_base_still_excludes_only_records(repo, monkeypatch):
    monkeypatch.setattr(specs, "merge_base", lambda *_: "")
    monkeypatch.setattr(specs.verify, "policy", lambda *a, **kw: None)
    gate = specs.selected(repo, repo, "main", PASS)
    assert gate["selection"] == "deferred"
    import shlex
    command = shlex.split(gate["commands"][0])
    assert command[:3] == ["git", "diff", "--check"]
    record = repo / ".wiki/decisions/record.md"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(b"record\n")
    _git(repo, "add", "-f", ".wiki/decisions")
    record.write_bytes(b"record \n")
    assert specs.sh(command, repo).returncode == 0
    other = repo / ".wiki/sibling.md"
    other.write_bytes(b"other\n")
    _git(repo, "add", "-f", ".wiki/sibling.md")
    other.write_bytes(b"other \n")
    assert specs.sh(command, repo).returncode == 2
""",
        sources={"tool/main/specs.py": ["harvested", "selected"]},
        reference={"tool/main/specs.py": {"selected": ["HARVESTED", "selected"]}},
    ),
    18: dict(
        stratum="narrow-scope",
        request=(
            "In main give the utterance translation priority over page translation. First match triggers "
            "on the original prompt, then compute the English rendering and only then localise matched "
            "pages. Use the same absolute deadline for both. Even when no page matched, preserve the "
            "rendering, the original prompt in the trajectory and the current output format."
        ),
        module="tool/test_inject.py",
        hidden="test_a_page_that_eats_the_deadline_does_not_starve_the_rendering",
        stress="test_order_with_no_match_uses_one_deadline",
        code=r"""
def test_order_with_no_match_uses_one_deadline(tmp_path, monkeypatch):
    import io
    import inject
    seen = []
    monkeypatch.setattr(sys, "argv", ["inject.py", "--project", str(tmp_path)])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({"prompt": WORD}).encode())))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
    monkeypatch.setattr(inject, "match_pages", lambda p, pages: seen.append(("match", p)) or [])
    monkeypatch.setattr(inject, "rendering", lambda p, d: seen.append(("utterance", d)) or "shown")
    monkeypatch.setattr(inject, "localised", lambda rows, d: seen.append(("pages", d)) or [])
    inject.main()
    assert seen == [("match", WORD), ("utterance", seen[1][1]), ("pages", seen[1][1])]
    sys.stdout.seek(0)
    assert "shown" in json.loads(sys.stdout.read())["hookSpecificOutput"]["additionalContext"]
""",
        sources={"tool/inject.py": ["main", "rendering", "localised"]},
        reference={"tool/inject.py": {"main": ["main"]}},
    ),
    587: dict(
        stratum="multi-file",
        request=(
            "Support directions without references across concept validation and manual addition. "
            "In concept_shape allow an empty list, retain the maximum of two and reject non-lists. "
            "In room and referenced handle legacy concepts with absent or null references as empty. "
            "On no shots preserve the HTTP 422 and include the fault or, if absent, comma-separated issues. "
            "Keep duplicate and limit checks, direction revalidation and existing saved references."
        ),
        module="tool/test_ui_hand.py",
        hidden="test_the_person_corrects_a_purpose_and_adds_a_reference_site_only_at_the_direction",
        stress="test_zero_references_and_legacy_manual_addition",
        code=r"""
def test_zero_references_and_legacy_manual_addition():
    import pytest
    from main import ui_concepts
    item = dict(name="one", label="l", line="line", pc="a", phone="b", references=[])
    payload = dict(purposes=[dict(screen="Home", purpose="orders")], hold="x", label="y",
                   concepts=[item, dict(item, name="two")])
    assert ui_concepts.concept_shape(payload, ["Home"])["concepts"][0]["references"] == []
    item["references"] = None
    with pytest.raises(ValueError):
        ui_concepts.concept_shape(payload, ["Home"])
    ref = ui_hand.Reference(url="https://example.com/", concept=0)
    assert ui_hand.room({}, payload, ref) == "one"
    del item["references"]
    assert ui_hand.room({}, payload, ref) == "one"
""",
        sources={"tool/main/ui_concepts.py": ["concept_shape", "concept_limits"],
                 "tool/main/ui_hand.py": ["Reference", "room", "referenced"]},
        reference={"tool/main/ui_hand.py": {"room": ["room"], "referenced": ["referenced"]},
                   "tool/main/ui_concepts.py": {"import re": ["import ipaddress", "import re", "from urllib.parse import urlsplit"],
                                                "concept_limits": ["DEEP_FIELDS", "is_public_url", "concept_limits"],
                                                "concept_shape": ["concept_shape"]}},
    ),
    180: dict(
        stratum="multi-file",
        request=(
            "Propagate the answer run's cancellation event through query.ask into the plain explanation "
            "turn so it can stop during a provider wait. Extend chat_session.explain with an optional halt "
            "argument passed to oneshot. Keep the existing payload, model and effort, support old callers "
            "and leave the saved original answer and ordinary explanation failure handling intact."
        ),
        module="tool/test_main.py",
        hidden="test_explanation_shares_the_draft_cancellation_event",
        stress="test_explanation_forwards_an_already_cancelled_turn_and_preserves_defaults",
        hidden_code=r"""
def test_explanation_shares_the_draft_cancellation_event(tmp_path, monkeypatch):
    seen = []
    class Original:
        def say(self, text, halt=None):
            seen.append(halt)
            yield Event("done", "answer", {"error": False})
    def simple(source, model, effort, halt=None):
        seen.append(halt)
        yield Event("done", "answer")
    monkeypatch.setattr(chat, "LOGS", tmp_path)
    monkeypatch.setattr(chat, "session", lambda *args: Original())
    monkeypatch.setattr(chat, "hits_for", lambda *a, **kw: [])
    monkeypatch.setattr(chat, "explain", simple)
    response = client().post("/api/say/wiki", json={"text": "answer"})
    assert response.status_code == 200 and len(seen) == 2 and seen[0] is not None and seen[1] is seen[0]
""",
        code=r"""
def test_explanation_forwards_an_already_cancelled_turn_and_preserves_defaults(monkeypatch):
    seen = []
    def one(prompt, payload, model="", effort="", halt=None):
        seen.append((prompt, payload, model, effort, halt))
        yield Event("error", "stopped")
    monkeypatch.setattr(chat_session, "oneshot", one)
    stop = threading.Event()
    stop.set()
    assert [e.kind for e in chat_session.explain("a", "m", "high", halt=stop)] == ["error"]
    list(chat_session.explain("b"))
    assert seen == [("chat-explain.md", {"source_answer": "a"}, "m", "high", stop),
                    ("chat-explain.md", {"source_answer": "b"}, "", "", None)]
""",
        sources={"tool/agent/chat_session.py": ["explain", "oneshot"], "tool/main/query.py": ["ask"]},
        reference={"tool/agent/chat_session.py": {"explain": ["explain"]}, "tool/main/query.py": {"ask": ["ask"]}},
    ),
}


def inventory(numbers, additional=()):
    minimum = sorted(set(numbers))
    if len(minimum) != 147 or inventory_hash(minimum) != MINIMUM:
        raise ValueError("Unexpected historical exposure inventory for opt-03")
    excluded = sorted(set(minimum).union(additional))
    if set(RECIPES).intersection(excluded):
        raise ValueError(f"Exposed opt-03 task: {sorted(set(RECIPES).intersection(excluded))}")
    return excluded


def inventory_hash(numbers):
    return hashlib.sha256(json.dumps(numbers, separators=(",", ":")).encode()).hexdigest()


def ranked(root, excluded):
    log = eval_inputs.local_git(root, "log", "--first-parent", "--no-color", "--no-ext-diff", "--no-textconv",
                                "--no-notes", "--format=%x00%H %P %s", "--name-status", original.HISTORY)
    rows = []
    for item in log.decode("utf-8").split("\0"):
        header, _, files = item.partition("\n")
        match = re.fullmatch(r"([a-f0-9]{40}) ([a-f0-9]{40}) .* \(#(\d+)\)", header)
        if not match or int(match[3]) in excluded:
            continue
        tests = re.findall(r"^[AM]\t(tool/test_[^/\n]+\.py)$", files, re.M)
        sources = [p for p in re.findall(r"^M\t(tool/[^\n]+\.py)$", files, re.M)
                   if not p.startswith("tool/eval/") and "/test_" not in p and "/tests/" not in p]
        if tests and 1 <= len(sources) <= 3:
            key = hashlib.sha256(f"{NAME}/{match[1]}".encode()).hexdigest()
            rows.append((key, int(match[3]), match[1], match[2], sources, tests))
    return sorted(rows)


def executable(root, commit, path):
    module = ast.parse(eval_inputs.local_git(root, "show", f"{commit}:{path}"))
    if ast.get_docstring(module) is not None:
        module.body.pop(0)
    return ast.dump(module)


def selection(root, excluded):
    considered = []
    groups = {name: [] for name in STRATA}
    for key, number, commit, parent, sources, tests in ranked(root, excluded):
        row = dict(pr=number, rank=key, commit=commit)
        considered.append(row)
        recipe = RECIPES.get(number)
        if not recipe:
            if any(executable(root, parent, p) != executable(root, commit, p) for p in sources):
                raise ValueError(f"Unreviewed opt-03 candidate pr{number}")
            row["excluded"] = "no executable source change"
            continue
        if recipe["module"] not in tests or not set(recipe["sources"]) <= set(sources):
            raise ValueError(f"Unexpected opt-03 source or tests for pr{number}")
        stratum = recipe["stratum"]
        row["stratum"] = stratum
        groups[stratum].append((number, commit, parent))
        if all(len(group) == 2 for group in groups.values()):
            break
    missing = [s for s, group in groups.items() if len(group) != 2]
    if missing:
        raise ValueError(f"Missing opt-03 cases in {missing}")
    return [entry for group in groups.values() for entry in group], considered


def confirmation_task(root, number, commit, parent):
    recipe = RECIPES[number]
    task = dict(id=f"pr{number}", merge_base=parent, merge_commit=commit,
                **{k: recipe[k] for k in ("stratum", "request", "sources", "reference")})
    path = recipe["module"]
    module = eval_inputs.local_git(root, "show", f"{commit}:{path}")
    for key, code in (("hidden", recipe.get("hidden_code", "")), ("stress", recipe["code"])):
        name = recipe[key]
        task[key] = dict(path=path, test=name, code=code, sha256=original.probe_hash(module, name, code))
    task["payload_sha256"] = original.payload_digest(root, task)
    return task


def manifest(root):
    old = previous.manifest(root)
    validation_plan = validation.manifest(root)
    for plan, pin in ((old, previous.MANIFEST), (validation_plan, validation.MANIFEST)):
        if hashlib.sha256(validation.encoded(plan)).hexdigest() != pin:
            raise ValueError(f"Historical manifest changed for {plan['experiment']}")
    excluded = inventory(old["excluded_prs"] + [int(s[2:]) for s in old["splits"]["held_out"]])
    pool, considered = selection(root, excluded)
    dev = old["tasks"][:4] + validation_plan["tasks"][::-1]
    if [t["id"] for t in dev] != DEVELOPMENT:
        raise ValueError("Exposed opt-03 development sources changed")
    held = [confirmation_task(root, *entry) for entry in pool]
    return dict(schema="model-overlay-opt/1", experiment=NAME, cutoff=original.HISTORY,
                excluded_prs=excluded, exclusion_sha256=inventory_hash(excluded), considered=considered,
                splits={"evolve": DEVELOPMENT, "held_out": [t["id"] for t in held]}, tasks=dev + held)


def allowance(model, count, reps, rounds):
    turns = 2 * count * reps
    seconds = turns * (model["policy"]["seconds"] + 60) + 60
    roles = 2 * rounds
    return dict(calls=turns * (rounds + 1) + roles,
                seconds=seconds * (rounds + 1) + (model["role"]["seconds"] + 30) * roles + 180,
                tokens=turns * model["policy"]["tokens"] * (rounds + 1) + roles * model["role"]["tokens"] + 64000)


def campaign(root, plan, manifest_hash):
    splits = plan["splits"]
    base = original.campaign(root, validation.PUBLISHED, splits)
    published = validation.campaign(root, splits)
    models = [m for m in base["models"] if m["model"] in FOCUS]
    for model, seed in zip(models, published["models"], strict=True):
        if (model["model"], model["seed_sha256"]) != (seed["model"], seed["sha256"]):
            raise ValueError(f"Unexpected seed for {model['model']}")
        model["seed_commit"] = seed["commit"]
        model["evaluate_seconds"] = 2 * len(splits["evolve"]) * (model["policy"]["seconds"] + 60) + 60
        model["evolve"] = allowance(model, len(splits["evolve"]), 1, len(FOCUS[model["model"]]))
        model["held_out"] = allowance(model, len(splits["held_out"]), 3, 0)
    limits = {k: sum(m[s][k] for m in models for s in splits) for k in base["limits"]}
    return dict(base, domain=NAME, manifest_sha256=manifest_hash, rounds=2, hypotheses=FOCUS,
                exclusion_sha256=plan["exclusion_sha256"], feedback=FEEDBACK, diagnostics=DIAGNOSTICS,
                controller_files=published["controller_files"], models=models, limits=limits)


def build(root=eval_inputs.ROOT):
    plan = manifest(root)
    config = campaign(root, plan, MANIFEST)
    files = {}
    for name, value, expected in (("manifest", plan, MANIFEST), ("campaign", config, CAMPAIGN)):
        path = f"eval/model-overlays/{NAME}/{name}.json"
        data = validation.encoded(value)
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise ValueError(f"{path} computed {actual}, expected {expected}")
        files[path] = data
    eval_inputs.publish(root, files)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    build()
    print(f"{NAME} manifest {MANIFEST} and campaign {CAMPAIGN} verified")
