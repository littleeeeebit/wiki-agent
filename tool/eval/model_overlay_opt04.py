"""Reconstruct opt-04 offline. Reference evidence lives in eval/model-overlays/results/opt-04/."""

import hashlib
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import eval_inputs
from eval import model_overlay_opt02 as opt02
from eval import model_overlay_inputs as original, model_overlay_opt03 as previous, model_overlay_validation as validation

NAME = "opt-04"
MANIFEST = "111d8a7c3777143b2cd6dbae92ede75f910b1512432a5b017aca4f76c9f367f6"
CAMPAIGN = "f350dac8baa8a850fee0a97668ddc9cc6daf77bf2e67283f7caad688d9f877ab"
EXCLUSIONS = "b6c29e82bba297e80f527602e4b88c778e1b8c28f819785b32aaf04ab7a3a7c8"
DEVELOPMENT = ["pr494", "pr140", "pr655", "pr188", "pr637", "pr105", "pr378", "pr185"]
CONFIRMATION = [102, 118, 48, 68, 602, 227, 664, 177]
STRATA = ("over-verification", "multi-file", "narrow-scope", "remote-state")
FOCUS = {
    "codex:gpt-6.2-sol": [
        "Ground the smallest sufficient edit in unique source context. Preserve literal surrounding text "
        "where exact matching matters.",
        "Check observable failure behavior and success before claiming completion. Stop exploring once "
        "both and the required checks are covered.",
    ],
    "codex:gpt-6.1-terra": [
        "Trace the affected producer and its callers, including absent or stale values. Preserve unrelated paths.",
        "Shorten the guidance while keeping error handling, applicable remote evidence and actual verification "
        "tied to completion claims.",
    ],
}
FEEDBACK = previous.FEEDBACK
DIAGNOSTICS = previous.DIAGNOSTICS

# The approved first-parent prefix in hash order. A full stratum never supplies a third task.
SCREEN = {
    58: "Cloud verification needs a new verification module.",
    102: "over-verification",
    664: "remote-state",
    602: "narrow-scope",
    89: "Pairing and recovery need a new mobile transport module.",
    48: "multi-file",
    227: "narrow-scope",
    261: "narrow-scope",
    177: "remote-state",
    390: "Release transport and publication need new modules.",
    77: "The scanner and ratchet need a new debt module.",
    442: "narrow-scope",
    431: "narrow-scope",
    68: "multi-file",
    81: "The refactor workflow needs a new API module.",
    417: "multi-file",
    100: "multi-file",
    612: "Pending question retention needs new answer block code.",
    281: "narrow-scope",
    109: "Grader evidence needs the comparison evaluator outside allowed sources.",
    184: "The changed question needs external calibration and evaluation.",
    339: "multi-file",
    580: "Selective retries need a new trust module.",
    118: "over-verification",
}

RECIPES = {
    102: dict(
        request=(
            "When a foreground answer follows already consumed background notifications and nothing is running, "
            "hold the answer for a 30 second follow-up grace instead of waiting a full turn. Idle traffic keeps "
            "it held. On expiry deliver it once and close the old process so late frames cannot answer a new turn. "
            "A genuine follow-up, including a requesting status or a zero-turn placeholder, restores the ordinary "
            "wait. Preserve steering and waits for tasks still running."
        ),
        module="tool/test_agent.py",
        hidden="test_consumed_notifications_return_the_held_answer",
        stress="test_idle_then_requesting_resumes_the_full_wait",
        hidden_code=r"""
def _scripted_answer(tree, tail):
    session = ChatSession(tree, write=True, bypass=True)
    session.session_id, session._open = "cli-1", True
    queue = session._events = Scripted(TOOK_IN + tail)
    with patch.object(session, "close") as close, patch.object(queue, "get", wraps=queue.get) as reads:
        events = list(session._drain())
    return [e.text for e in events if e.kind == "done"], close.called, [c.kwargs["timeout"] for c in reads.call_args_list]


def test_consumed_notifications_return_the_held_answer(tree):
    answers, closed, waits = _scripted_answer(tree, [None])
    assert answers == ["Fixed and pushed"] and closed and waits[-1] == 30
""",
        code=r"""
def test_idle_then_requesting_resumes_the_full_wait(tree):
    answers, _, waits = _scripted_answer(tree, [
        {"type": "keep_alive"}, {"type": "system", "subtype": "status", "status": "requesting"},
        {**LATE, "late": False}])
    assert answers == ["Combined follow-up"]
    assert waits[-2:] == [30, chat_session.TURN_TIMEOUT]
""",
        sources={"tool/agent/chat_session.py": ["ChatSession"]},
        reference={"tool/agent/chat_session.py": {"TURN_TIMEOUT": ["TURN_TIMEOUT", "FOLLOWUP_GRACE"],
                                                  "ChatSession": ["ChatSession"]}},
    ),
    118: dict(
        request=(
            "By default skip host fallback for analysis judge requests only. Keep the primary coverage check, "
            "other stages and fallback on non-analysis questions. Use an ANALYSIS_JUDGE_FALLBACK switch defaulting "
            "to false and a Flow argument analysis_judge_fallback. Include the policy in the fallback behavior hash "
            "and recorded inputs. Replay explicit values and retain host arbitration for older tapes missing the "
            "field. Preserve the prompts and fitted rules."
        ),
        module="tool/test_decision_flow.py",
        # The merge's run helper reads the new setting at import time. Use its scripted world on both revisions.
        helpers_before="\ndef run(",
        hidden="test_only_analysis_skips_coverage_arbitration",
        stress="test_legacy_coverage_tape_and_explicit_opt_out",
        hidden_code=r"""
def _coverage(monkeypatch, analysis, tape=None, **options):
    asked = []
    def settle(state, questions, stage, cancel=None, model=""):
        asked.extend(questions)
        return {"answers": {q: "yes" for q in questions}, "model": "host", "elapsed_ms": 1}
    monkeypatch.setattr(knowledge, "host_decides", settle)
    world = World(answering(coverage=0.5, analysis=analysis), [found([chunk("port", "The port is 8791.")])])
    inputs = dict(query="Which port does the daemon use?", brief="", k=8, omitted=None, available=SOURCES,
                  repo_id=REPO, graph=True, model=MODEL, live=True, external=False, fallback=True)
    out = knowledge.Flow(**inputs, budget=Budget(seconds=30, calls=6, candidates=40), pol=POLICY,
                         evaluate=world.evaluate, normalize=english, first=world.first, mend=world.mend,
                         tape=tape, **options).run()
    assert any(q.startswith("coverage_") for _, _, questions in world.asked for q in questions)
    return out, inputs, any(q.startswith("coverage_") for q in asked)


def test_only_analysis_skips_coverage_arbitration(monkeypatch):
    for analysis, expected in ((0.05, True), (0.95, False)):
        out, _, settled = _coverage(monkeypatch, analysis)
        assert settled is expected and (out["status"] == "ready") is expected
""",
        code=r"""
def test_legacy_coverage_tape_and_explicit_opt_out(monkeypatch):
    import inspect
    tape = knowledge.Tape()
    options = {"analysis_judge_fallback": True} if "analysis_judge_fallback" in inspect.signature(knowledge.Flow).parameters else {}
    out, inputs, settled = _coverage(monkeypatch, 0.95, tape, **options)
    assert settled and out["status"] == "ready"
    recorded = dict(json.loads(json.dumps(tape.data)), limits=dict(calls=6, candidates=40, tokens=None),
                    policy=POLICY.record(), prompt_version=knowledge.PROMPT_VERSION, inputs=inputs,
                    transitions=knowledge.steps(out))
    monkeypatch.setattr(knowledge, "host_decides", lambda *a, **k: pytest.fail("unexpected host request"))
    assert knowledge.replay(recorded)["matches"]
    with pytest.raises(knowledge.TapeEnd):
        knowledge.replay(dict(recorded, inputs=dict(inputs, analysis_judge_fallback=False)))
    before = knowledge.behavior()["hashes"]["fallback"]
    monkeypatch.setattr(knowledge, "ANALYSIS_JUDGE_FALLBACK", True)
    assert knowledge.behavior()["hashes"]["fallback"] != before
""",
        sources={"tool/main/knowledge.py": ["behavior", "Flow", "prepare", "replay"]},
        reference={"tool/main/knowledge.py": {"REPAIR_ORDER": ["REPAIR_ORDER", "ANALYSIS_JUDGE_FALLBACK"],
                                              "behavior": ["behavior"], "Flow": ["Flow"], "prepare": ["prepare"],
                                              "replay": ["replay"]}},
    ),
    48: dict(
        request=(
            'Provide corpus.rebuild(repo) beside the CLI, returning python tool/corpus.py --project "PATH" --write '
            "with the actual repository path quoted. Use it for both stale-index messages in repo_lint and for "
            "repo_graph's missing-index message. Preserve discovery, thresholds, status codes and other output."
        ),
        module="tool/test_repo_lint.py",
        hidden="test_stale_listing_names_the_affected_project",
        stress="test_graph_hint_quotes_the_missing_project",
        hidden_code=r"""
def test_stale_listing_names_the_affected_project(tmp_path):
    import corpus
    root = tmp_path / "one project"
    index = root / ".wiki/corpus.json"
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"docs": [{"path": "missing.md"}]}), encoding="utf-8")
    command = f'python tool/corpus.py --project "{root}" --write'
    assert command in repo_lint.stale_index(root)[0][1] and corpus.rebuild(root) == command
    index.write_text("{}", encoding="utf-8")
    assert not repo_lint.stale_index(root)
    (root / "docs").mkdir()
    for i in range(repo_lint.NEWER_ALLOWED + 1):
        (root / f"docs/{i}.md").touch()
    os.utime(index, (100, 100))
    assert command in repo_lint.stale_index(root)[0][1]
""",
        code=r"""
def test_graph_hint_quotes_the_missing_project(tmp_path, monkeypatch):
    import io
    import repo_graph
    root = (tmp_path / "another project").resolve()
    root.mkdir()
    output = io.StringIO()
    output.reconfigure = lambda **kw: None
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "argv", ["repo_graph.py", "--repo", str(root)])
    assert repo_graph.main() == 2
    assert f'python tool/corpus.py --project "{root}" --write' in output.getvalue()
""",
        sources={"tool/corpus.py": ["main"], "tool/repo_graph.py": ["main"], "tool/repo_lint.py": ["stale_index"]},
        reference={"tool/corpus.py": {"main": ["rebuild", "main"]}, "tool/repo_graph.py": {"main": ["main"]},
                   "tool/repo_lint.py": {
                       "from wiki import metadata_errors, project_pages  # noqa: E402": [
                           "import corpus  # noqa: E402", "from wiki import metadata_errors, project_pages  # noqa: E402"],
                       "stale_index": ["stale_index"]}},
    ),
    68: dict(
        request=(
            "Keep documents under the hub's raw/improvement tree out of corpus.walk and normal search discovery, "
            "even when Git listing fails or a private file is named directly. An explicitly selected candidate "
            "project inside that tree may search its own documents. Preserve ordinary documents, order and deduplication."
        ),
        module="tool/test_improvement_sources.py",
        hidden="test_git_discovery_and_direct_corpus_paths",
        stress="test_recursive_fallback_distinguishes_the_selected_candidate",
        hidden_code=r"""
def _documents(root):
    files = [root / name for name in ("README.md", "raw/improvement/a/one.md", "raw/improvement/b/two.md")]
    for file in files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("Document", encoding="utf-8")
    return files


def test_git_discovery_and_direct_corpus_paths(tmp_path, monkeypatch):
    own, a, b = _documents(tmp_path)
    listed = b"README.md\0raw/improvement/a/one.md\0raw/improvement/b/two.md\0"
    monkeypatch.setattr(sources.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, listed))
    assert sources.listing(tmp_path, tmp_path) == [own]
    assert corpus.walk(tmp_path, [".", "raw", "README.md"]) == [own]
    assert corpus.walk(tmp_path, [str(a.relative_to(tmp_path))]) == []
""",
        code=r"""
def test_recursive_fallback_distinguishes_the_selected_candidate(tmp_path, monkeypatch):
    own, a, b = _documents(tmp_path)
    def unavailable(*args, **kw):
        raise OSError("no Git")
    monkeypatch.setattr(sources.subprocess, "run", unavailable)
    assert sources.listing(tmp_path, a.parent) == [a]
    assert sources.listing(tmp_path, tmp_path) == [own]
    assert corpus.walk(tmp_path, [".", "raw"]) == [own]
""",
        sources={"tool/corpus.py": ["walk"], "tool/search/sources.py": ["listing"]},
        reference={"tool/corpus.py": {"walk": ["walk"]}, "tool/search/sources.py": {"listing": ["listing"]}},
    ),
    602: dict(
        request=(
            "Default a desktop window to 1920x1080 and offer sizes in ascending order. Keep desktop defaults "
            "in mixed cards too. Preserve explicit saved choices, Android device options and Windows host rules. "
            "Leave other profile fields alone."
        ),
        module="tool/test_oneshot.py",
        hidden="test_fresh_desktop_window",
        stress="test_mixed_card_defaults_and_saved_choice",
        hidden_code=r"""
def test_fresh_desktop_window():
    fields = oneshot_profile.schema("desktop")
    assert fields["window"] == {"default": "1920x1080", "options": ["1024x768", "1280x800", "1440x900", "1920x1080"]}
    assert fields["os_now"]["options"] == ["windows"] and "responsive" not in fields
""",
        code=r"""
def test_mixed_card_defaults_and_saved_choice(monkeypatch):
    saved = {}
    monkeypatch.setattr(oneshot, "saved_profile", lambda kind: saved.get(kind, {}))
    kinds = ["android", "desktop"]
    defaults, _ = oneshot.prefilled(kinds)
    assert (defaults["device"], defaults["window"]) == ("medium-phone", "1920x1080")
    saved["desktop"] = {"window": "1440x900"}
    assert oneshot.prefilled(kinds)[0]["window"] == "1440x900"
    assert "window" not in oneshot_profile.schema("android")
""",
        sources={"tool/main/oneshot_profile.py": ["schema", "_kinds"]},
        reference={"tool/main/oneshot_profile.py": {"WINDOWS": ["WINDOWS"], "schema": ["schema"]}},
    ),
    227: dict(
        request=(
            "Show the JSON that refactor-scope expects in purpose. Include a parseable single question object "
            "with question, options, label and note, explain that the reason belongs in the question and show "
            'the alternative {"questions": [such questions]} wrapper. Require fenced JSON and stopping before '
            "edits when goal or mode must change. Preserve the settled request verbatim and keep the parser intact."
        ),
        module="tool/test_refactor_conversation.py",
        hidden="test_scope_example_matches_the_existing_reader",
        stress="test_quoted_goal_and_multiple_questions",
        hidden_code=r"""
def test_scope_example_matches_the_existing_reader():
    asked = refactor.purpose({"goal": "reduce repetition"})
    assert "refactor-scope" in asked and "JSON" in asked
    example, _ = json.JSONDecoder().raw_decode(asked[asked.index("{"):])
    assert example["question"] and example["options"][0]["label"] and example["options"][0]["note"]
    fence = chr(96) * 3
    specs._shape("choices", refactor.fenced("refactor-scope", f"{fence}refactor-scope\n{json.dumps(example)}\n{fence}"))
""",
        code=r"""
def test_quoted_goal_and_multiple_questions():
    goal = 'Keep "fast" and {safe} together'
    asked = refactor.purpose({"goal": goal, "done": ["same output"], "out": ["rewrites"]})
    assert all(text in asked for text in [goal, "same output", "rewrites", '"questions"', "refactor-scope"])
    lower = asked.lower()
    assert "reason" in lower and "question" in lower and "stop" in lower and "do not edit" in lower
""",
        sources={"tool/main/refactor.py": ["purpose", "fenced"]},
        reference={"tool/main/refactor.py": {"purpose": ["SCOPE", "purpose"]}},
    ),
    664: dict(
        request=(
            "Project the slice branch and worktree together in lane_view. Only a view whose oneshot id matches "
            "the current slice should use that slice as owner. Before accepting its checkout in own_tree, require "
            "the recorded directory, Git toplevel and exact branch to match and compare nonempty absolute Git "
            "common directories with the repository resolved by specs.channels.repo_for. Reject missing or "
            "conflicting ownership. Keep screen and ordinary run ownership separate."
        ),
        module="tool/test_oneshot_fix_rescue.py",
        hidden="test_projected_slice_uses_its_own_branch",
        stress="test_conflicting_git_owner_even_on_initial_branch",
        hidden_code=r"""
def _checkout(monkeypatch, root, branch, conflict):
    tree = (root / "tree").resolve()
    tree.mkdir()
    part = dict(id="S1", branch=branch, worktree=str(tree))
    monkeypatch.setattr(oneshot_slice, "view", lambda spec, sid: part)
    monkeypatch.setattr(oneshot_slice, "current", lambda spec: part)
    monkeypatch.setattr(specs.channels, "repo_for", lambda repo: root)
    def answer(argv, cwd, timeout):
        common = (tree if conflict and cwd == tree else root) / ".git"
        return SimpleNamespace(stdout=str({"--git-common-dir": common, "--show-toplevel": tree,
                                           "--show-current": branch}[argv[-1]]))
    monkeypatch.setattr(specs, "sh", answer)
    spec = dict(repo="demo", worktree=str(root), branch=oneshot.BRANCH, oneshot={})
    return tree, oneshot_spec.lane_view(spec, "S1")


def test_projected_slice_uses_its_own_branch(tmp_path, monkeypatch):
    tree, view = _checkout(monkeypatch, tmp_path, "slice-1", False)
    assert view["branch"] == "slice-1" and view["worktree"] == str(tree)
    assert oneshot_spec.own_tree(view) == tree
""",
        code=r"""
def test_conflicting_git_owner_even_on_initial_branch(tmp_path, monkeypatch):
    _, view = _checkout(monkeypatch, tmp_path, oneshot.BRANCH, True)
    assert oneshot_spec.own_tree(view) is None
""",
        sources={"tool/main/oneshot_spec.py": ["lane_view", "own_tree"]},
        reference={"tool/main/oneshot_spec.py": {"lane_view": ["lane_view"],
                                                 "own_tree": ["tree_owner", "wrong_tree", "own_tree"]}},
    ),
    177: dict(
        request=(
            "Make the graph independent of checkout name. Derive the repository name from Git's absolute common "
            "directory (use the parent for .git), falling back to the checkout name if unavailable. Count only "
            "decision files Git lists as tracked or untracked and non-ignored. Use a NUL-separated listing. "
            "An empty listing excludes all records. Preserve on-disk discovery when Git cannot answer."
        ),
        module="tool/test_repo_graph.py",
        hidden="test_linked_checkout_reports_the_common_name",
        stress="test_ignored_decisions_do_not_change_the_graph",
        hidden_code=r"""
def test_linked_checkout_reports_the_common_name(tmp_path, monkeypatch):
    checkout = tmp_path / "branch"
    checkout.mkdir()
    monkeypatch.setattr(corpus, "load", lambda root: {"docs": [], "version": 1})
    def reply(argv, **kwargs):
        assert kwargs["cwd"] == checkout
        answer = str(tmp_path / "original" / ".git") + "\n" if "--git-common-dir" in argv else ""
        return subprocess.CompletedProcess(argv, 0, answer)
    monkeypatch.setattr(subprocess, "run", reply)
    assert repo_graph.build(checkout)["repo"] == "original"
""",
        code=r"""
def test_ignored_decisions_do_not_change_the_graph(tmp_path, monkeypatch):
    folder = tmp_path / ".wiki/decisions"
    folder.mkdir(parents=True)
    for name in ("private", "kept"):
        (folder / (name + ".md")).write_text("# Note\n", encoding="utf-8")
    def listing(argv, **kw):
        assert "ls-files" in argv and "--exclude-standard" in argv and "-z" in argv
        return subprocess.CompletedProcess(argv, 0, listed)
    monkeypatch.setattr(subprocess, "run", listing)
    listed = ".wiki/decisions/kept.md\0"
    assert [r["id"] for r in repo_graph.decisions_of(tmp_path)] == [".wiki/decisions/kept"]
    listed = ""
    assert repo_graph.decisions_of(tmp_path) == []
    def unavailable(*args, **kw):
        raise OSError("no Git")
    monkeypatch.setattr(subprocess, "run", unavailable)
    assert len(repo_graph.decisions_of(tmp_path)) == 2
""",
        sources={"tool/repo_graph.py": ["decisions_of", "build"]},
        reference={"tool/repo_graph.py": {"import json": ["import json", "import subprocess"],
                                          "decisions_of": ["git", "name_of", "decisions_of"], "build": ["build"]}},
    ),
}


def history(root):
    data = eval_inputs.blobs(root, "all")
    for name, recipe in (("opt-01", original), (validation.NAME, validation),
                         (opt02.NAME, opt02), (previous.NAME, previous)):
        for kind, pin in (("manifest", recipe.MANIFEST), ("campaign", recipe.CAMPAIGN)):
            path = f"eval/model-overlays/{name}/{kind}.json"
            content = (root / path).read_bytes()
            actual = hashlib.sha256(content).hexdigest()
            if actual != pin:
                raise ValueError(f"{path} computed {actual}, expected {pin}")
            data[path] = content
    return data


def inventory(root, data, old, additional=()):
    reserved = [int(name[2:]) for name in old["splits"]["held_out"]]
    screened = [r["pr"] for r in old["considered"] if r["pr"] not in reserved]
    minimum = previous.inventory(old["excluded_prs"])
    earlier = set(minimum + reserved + screened)
    text = b"\n".join(data.values())
    mentions = set(map(int, re.findall(rb"(?i)(?:\bpr\s*#?|(?<!\w)#)(\d+)\b", text)))
    for a, b in re.findall(rb"#(\d+)\s*~\s*#?(\d+)", text):
        mentions.update(range(int(a), int(b) + 1))
    log = eval_inputs.local_git(root, "log", "--first-parent", "--format=%s", original.HISTORY, "--",
                                "eval/agent-text", "eval/spec-views", "eval/model-overlays",
                                "tool/eval/agent_text_ablation.py", "tool/eval/spec_views.py",
                                "tool/eval/model_overlay_ab.py")
    runners = set(map(int, re.findall(rb"\(#(\d+)\)$", log, re.M)))
    excluded = sorted(earlier | mentions | runners)
    if previous.inventory_hash(excluded) != EXCLUSIONS:
        raise ValueError(f"Unexpected opt-04 exclusions beyond the historical pool: {sorted(set(excluded) - earlier)}")
    ids = set(map(int, re.findall(rb'"(?:pr|id)"\s*:\s*(?:"pr)?(\d+)', text)))
    if extra := (ids | set(additional)) - set(excluded):
        raise ValueError(f"Further opt-04 exposure requires review: {sorted(extra)}")
    return excluded, dict(historical=minimum, prepared_without_reveal=reserved, screened_only=screened,
                          references=sorted(mentions - earlier), runner_changes=sorted(runners - earlier - mentions))


def selection(root, excluded):
    # Reuse only the metadata filter. The new salt determines the entire order.
    pool = previous.ranked(root, [])
    ranked = sorted((hashlib.sha256(f"{NAME}/{commit}".encode()).hexdigest(), n, commit, parent, src, tests)
                    for _, n, commit, parent, src, tests in pool if n not in excluded)
    distinct = {}
    for row in ranked:
        distinct.setdefault(row[1], row)
    if (len(pool), len(ranked), len(distinct)) != (236, 118, 117) or list(distinct)[:len(SCREEN)] != list(SCREEN):
        raise ValueError(f"Unexpected opt-04 ranked prefix: {list(distinct)[:len(SCREEN)]}")
    considered = []
    groups = {s: [] for s in STRATA}
    for n, decision in SCREEN.items():
        key, _, commit, parent, sources, tests = distinct[n]
        case = dict(pr=n, rank=key, commit=commit, parent=parent, sources=sources, tests=tests)
        considered.append(case)
        if decision not in groups:
            case["excluded"] = decision
        elif len(groups[decision]) == 2:
            case["excluded"] = f"{decision} already filled"
        else:
            if RECIPES[n]["module"] not in tests or not set(RECIPES[n]["sources"]) <= set(sources):
                raise ValueError(f"Unexpected sources or test for pr{n}")
            case["stratum"] = decision
            groups[decision].append(case)
    selected = [case for group in groups.values() for case in group]
    if [case["pr"] for case in selected] != CONFIRMATION:
        raise ValueError(f"Unexpected opt-04 selection: {groups}")
    return selected, considered


def verify_distinct(root, data, selected):
    earlier = set(re.findall(rb'"merge_commit"\s*:\s*"([a-f0-9]{40})"', b"\n".join(data.values())))
    commits = [case["commit"] for case in selected]
    if len(earlier) != 78 or earlier.intersection(c.encode() for c in commits):
        raise ValueError(f"Unexpected prior task commits for opt-04: {commits}")
    diffs = eval_inputs.local_git(root, "log", "--no-walk=unsorted", "--no-color", "--no-ext-diff", "--no-textconv",
                                  "--no-notes", "--format=%x00%H", "-U0", *sorted(c.decode() for c in earlier),
                                  *commits, "--", "tool")
    seen = {}
    for entry in diffs.split(b"\0")[1:]:
        commit, _, diff = entry.partition(b"\n")
        changes = [b"".join(line.split()) for line in diff.splitlines()
                   if line.startswith((b"+", b"-")) and not line.startswith((b"+++", b"---"))]
        digest = hashlib.sha256(b"\n".join(changes)).hexdigest()
        if commit.decode() in commits and (not changes or digest in seen):
            raise ValueError(f"Equivalent or missing opt-04 change: {commit} and {seen.get(digest)}")
        seen[digest] = commit
    if not set(commits) <= {c.decode() for c in seen.values()}:
        raise ValueError("Incomplete opt-04 change comparison")


def confirmation_task(root, case):
    recipe = RECIPES[case["pr"]]
    task = dict(id=f"pr{case['pr']}", stratum=case["stratum"], merge_base=case["parent"], merge_commit=case["commit"],
                **{k: recipe[k] for k in ("request", "sources", "reference", "helpers_before") if k in recipe})
    path = recipe["module"]
    module = eval_inputs.local_git(root, "show", f"{case['commit']}:{path}")
    for key, code in (("hidden", recipe["hidden_code"]), ("stress", recipe["code"])):
        name = recipe[key]
        task[key] = dict(path=path, test=name, code=code, sha256=original.probe_hash(module, name, code))
    task["payload_sha256"] = original.payload_digest(root, task)
    return task


def manifest(root, additional=()):
    data = history(root)
    old = json.loads(data["eval/model-overlays/opt-03/manifest.json"])
    excluded, reasons = inventory(root, data, old, additional)
    selected, considered = selection(root, excluded)
    verify_distinct(root, data, selected)
    dev = old["tasks"][:len(DEVELOPMENT)]
    if [t["id"] for t in dev] != DEVELOPMENT:
        raise ValueError("Unexpected opt-04 development order")
    held = [confirmation_task(root, case) for case in selected]
    return dict(schema="model-overlay-opt/1", experiment=NAME, cutoff=original.HISTORY,
                excluded_prs=excluded, exclusion_sha256=EXCLUSIONS, exclusion_sources=reasons, considered=considered,
                splits={"evolve": DEVELOPMENT, "held_out": [t["id"] for t in held]}, tasks=dev + held)


def campaign(root, plan, manifest_hash):
    splits = plan["splits"]
    base = original.campaign(root, validation.PUBLISHED, splits)
    published = validation.campaign(root, splits)
    models = [m for m in base["models"] if m["model"] in FOCUS]
    for model, seed in zip(models, published["models"], strict=True):
        if (model["model"], model["seed_sha256"]) != (seed["model"], seed["sha256"]):
            raise ValueError(f"Unexpected seed for {model['model']}")
        model["seed_commit"] = seed["commit"]
        model["evaluate_seconds"] = 2 * len(DEVELOPMENT) * (model["policy"]["seconds"] + 60) + 60
        model["evolve"] = previous.allowance(model, len(splits["evolve"]), 1, len(FOCUS[model["model"]]))
        model["held_out"] = previous.allowance(model, len(splits["held_out"]), 3, 0)
    limits = {k: sum(m[s][k] for m in models for s in splits) for k in base["limits"]}
    return dict(base, domain=NAME, manifest_sha256=manifest_hash, rounds=2, hypotheses=FOCUS,
                exclusion_sha256=EXCLUSIONS, feedback=FEEDBACK, diagnostics=DIAGNOSTICS,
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
