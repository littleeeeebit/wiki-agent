"""The owner asks for a deep search (`docs/plans/oneshot/19-owner-asks-for-deep-search.md`)."""

import json
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import oneshot, oneshot_research, oneshot_spec, oneshot_tell
from oneshot_fixtures import o
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse
from test_oneshot_spec import world  # noqa: F401 — `world` is a fixture


def word(text="IndexTTS2 로 바꿔라") -> str:
    return f"## round\nfindings\n\n```oneshot-word\n{json.dumps({'text': text}, ensure_ascii=False)}\n```"


def verdict(converged, items=()) -> str:
    return f"critique\n\n```oneshot-verdict\n{json.dumps({'converged': converged, 'items': list(items)})}\n```"


def turns(*answers):
    """`oneshot.ask` answering in order, each call recorded as `(role, tools, text)`."""

    queue, calls = list(answers), []

    def ask(store, role, system, text, where=None, images=(), tools=oneshot.TOOLS, hide=None, halt=None):
        calls.append((role, tools, text))
        final = queue.pop(0)
        return final, {"streamed": final, "asked": {"model": role, "effort": ""}}, False

    return patch.object(oneshot, "ask", ask), calls


def requested(text="원음 문제를 딥서칭해라"):
    with patch.object(oneshot_research, "run", lambda repo: None):   # the record written, no worker turns
        answer = oneshot_research.ask("budget", oneshot_research.Ask(text=text))
        # The no-op worker can still be alive on a loaded runner, and the next `begin` would read it as a running
        # research (CI of #485, twice).
        oneshot._workers["research:budget"].join()
        return answer


@pytest.fixture
def building(world):  # noqa: F811 — the imported fixture, requested by name
    oneshot_spec.saved("budget", oneshot={"stage": "build", "told": [{"text": "원음이 나온다", "ts": 1.0, "defect": True,
                                                                     "stage": "measure"}],
                                          "measures": [{"n": 1, "ts": 2.0, "head": "a" * 40, "status": "failed",
                                                        "error": "clip missing"}]})
    with patch.object(oneshot_research, "rebutter", lambda: {"model": "", "effort": ""}):
        yield world
    worker = oneshot._workers.pop("research:budget", None)   # a test's worker never outlives it
    if worker is not None:
        worker.join()


def test_a_round_the_critic_finds_nothing_to_send_back_ends_the_research_with_its_design_word(building):
    requested()
    fake, calls = turns("# dossier", word(), verdict(True))
    with fake:
        oneshot_research.run("budget")
    r = o()["research"]
    assert r["state"] == "done" and r["converged"] is True and r["rounds"][-1]["word"] == "IndexTTS2 로 바꿔라"
    (d_role, d_tools, d_text), (s_role, s_tools, s_text), (c_role, c_tools, _) = calls
    assert (d_role, d_tools) == ("design", "") and "원음이 나온다" in d_text and "clip missing" in d_text
    assert s_role == "research" and "WebSearch" in s_tools and "# dossier" in s_text and "원음 문제를 딥서칭해라" in s_text
    assert c_role == "design" and "WebSearch" not in c_tools   # no rebut model set: the run's design model rebuts


def test_what_the_critic_sends_back_reaches_the_next_round_and_four_rounds_end_it_unconverged(building):
    requested()
    fake, calls = turns("# dossier", *[x for n in range(4) for x in (word(f"w{n}"), verdict(False, [f"tried {n}"]))])
    with fake:
        oneshot_research.run("budget")
    r = o()["research"]
    assert r["state"] == "done" and r["converged"] is False and len(r["rounds"]) == oneshot_research.MAX_ROUNDS
    assert [role for role, _, _ in calls] == ["design", *(["research", "design"] * 4)]
    assert r["rounds"][-1]["word"] == "w3"
    research = [text for role, _, text in calls if role == "research"]
    assert "tried 0" in research[1] and "w0" in research[1] and "tried 2" in research[3]


def test_a_round_without_its_design_word_fails_visibly(building):
    requested()
    fake, _ = turns("# dossier", "no block here")
    with fake:
        oneshot_research.run("budget")
    assert o()["research"]["state"] == "failed" and "oneshot-word" in o()["research"]["error"]


def test_a_stopped_research_resumes_from_its_last_finished_round_without_a_new_dossier(building):
    requested()
    fake, _ = turns("# dossier", word("w0"), verdict(False, ["tried"]), "no block")
    with fake:
        oneshot_research.run("budget")
    assert o()["research"]["state"] == "failed" and len(o()["research"]["rounds"]) == 1
    fake, calls = turns(word("w1"), verdict(True))
    with fake:
        oneshot_research.run("budget")
    assert [role for role, _, _ in calls] == ["research", "design"]
    assert o()["research"]["rounds"][-1]["word"] == "w1" and o()["research"]["state"] == "done"


def test_a_restart_leaves_a_running_research_stopped_and_resumable(building):
    requested()
    oneshot_research.recovered("budget", o())
    assert o()["research"]["state"] == "stopped"


def test_the_answer_goes_into_the_design_only_when_the_owner_presses_and_as_a_design_word(building):
    requested()
    with pytest.raises(HTTPException):
        oneshot_research.apply("budget", oneshot_research.Shown(ts=o()["research"]["ts"]))
    fake, _ = turns("# dossier", word("이걸 설계에"), verdict(True))
    with fake:
        oneshot_research.run("budget")
    with patch.object(oneshot_tell, "tell") as tell:
        oneshot_research.apply("budget", oneshot_research.Shown(ts=o()["research"]["ts"]))
    assert tell.call_args.args[1].text == "이걸 설계에" and tell.call_args.args[1].defect is False
    assert o()["research"]["state"] == "applied"


def test_a_request_outside_the_build_stages_or_while_one_runs_is_refused(building):
    oneshot_spec.saved("budget", oneshot={"stage": "spec"})
    with pytest.raises(HTTPException) as refused:
        requested()
    assert refused.value.status_code == 409
    oneshot_spec.saved("budget", oneshot={"stage": "build"})
    with patch.object(oneshot_research, "run", lambda repo: __import__("time").sleep(0.5)):
        oneshot_research.begin("budget")
        with pytest.raises(HTTPException):
            oneshot_research.begin("budget")


def test_the_researcher_and_critic_models_are_set_in_the_settings_and_a_strange_name_is_refused(world):  # noqa: F811
    with patch.object(oneshot_research.loop, "store") as stored:
        oneshot_research.set_settings(oneshot_research.Settings(deep_model="codex:gpt-6.2-astra", rebut_model="opus"))
    assert stored.call_args.kwargs["deep_model"] == "codex:gpt-6.2-astra" and stored.call_args.kwargs["rebut_model"] == "opus"
    with pytest.raises(HTTPException):
        oneshot_research.set_settings(oneshot_research.Settings(deep_model="../evil model"))


def test_a_request_while_a_research_runs_is_refused_without_touching_its_record(building):
    requested("첫 요청")
    first = o()["research"]
    with patch.object(oneshot_research, "run", lambda repo: __import__("time").sleep(0.5)):
        oneshot_research.begin("budget")
        with pytest.raises(HTTPException) as refused:
            requested("둘째 요청")
    assert refused.value.status_code == 409 and o()["research"]["direction"] == first["direction"] == "첫 요청"
    assert oneshot.close_all(wait=False)   # the worker is one shutdown joins


def test_an_answer_or_round_another_window_replaced_is_refused(building):
    requested()
    fake, _ = turns("# dossier", word("화면의 답"), verdict(True))
    with fake:
        oneshot_research.run("budget")
    old = o()["research"]["ts"]
    requested("다른 창의 새 요청")
    with pytest.raises(HTTPException) as refused, patch.object(oneshot_tell, "tell") as tell:
        oneshot_research.apply("budget", oneshot_research.Shown(ts=old))
    assert refused.value.status_code == 409 and not tell.called
    with pytest.raises(HTTPException):
        oneshot_research.round_text("budget", 1, old)
    with pytest.raises(HTTPException) as missing, \
            patch.object(oneshot_research, "store", side_effect=AssertionError("folder resolved")) as resolved:
        oneshot_research.round_text("no-such-run", 1, old)   # resolving it could move an older version's folder
    assert not resolved.called
    assert missing.value.status_code == 404


def test_the_owners_words_survive_a_commit_history_past_its_budget_and_commits_start_at_the_worktree(building):
    oneshot_spec.saved("budget", start_head="d" * 40, oneshot={"design_head": "e" * 40})   # a later design rewrite
    long = "\n".join(f"abc{n:04d} 12-01 10:00 commit subject number {n}" for n in range(20_000))
    with patch.object(oneshot_research.specs, "sh", return_value=type("Done", (), {"stdout": long})()) as sh:
        text = oneshot_research.materials("budget")
    assert "원음이 나온다" in text and "clip missing" in text and f"{'d' * 40}..HEAD" in sh.call_args.args[0]
    assert len(text) < sum(oneshot_research.BUDGET.values()) + 1_000


@pytest.mark.parametrize("found", [{"converged": True, "items": ["still unsupported"]}, {"converged": False, "items": "ab"},
                                   {"converged": False, "items": []}, {"converged": False, "items": [" "]}, {"items": []}])
def test_a_verdict_that_contradicts_itself_or_is_malformed_is_refused(found):
    with pytest.raises(ValueError):
        oneshot_research.verdict(f"```oneshot-verdict\n{json.dumps(found)}\n```", "")


@pytest.mark.parametrize("found", [{"text": None}, {"text": "  "}, {"text": 3}, {}])
def test_a_design_word_that_is_not_text_is_refused(found):
    with pytest.raises(ValueError):
        oneshot_research.word(f"```oneshot-word\n{json.dumps(found)}\n```", "")


def test_nothing_starts_or_is_replaced_once_shutdown_has_begun(building):
    requested("앞의 요청")
    with patch.object(oneshot_research.runtime.stopping, "is_set", return_value=True):
        with pytest.raises(HTTPException) as refused:
            requested("종료 중의 요청")
    assert refused.value.status_code == 503 and o()["research"]["direction"] == "앞의 요청"


def test_the_round_file_keeps_every_message_of_the_research_turn(building):
    requested()
    findings = "## findings\nhttps://github.com/someone/repo/blob/main/pipeline.py\n\n" + word("w")
    calls = []

    def ask(store, role, system, text, where=None, images=(), tools=oneshot.TOOLS, hide=None, halt=None):
        calls.append(text)
        final = {1: "# dossier", 2: word("w"), 3: verdict(True)}[len(calls)]
        return final, {"streamed": findings if len(calls) == 2 else final, "asked": {}}, False

    with patch.object(oneshot, "ask", ask):
        oneshot_research.run("budget")
    assert "someone/repo" in calls[2]   # the critic read the findings, not only the last message
    assert "someone/repo" in oneshot_research.round_text("budget", 1, o()["research"]["ts"])["research"]


def _sliced_with_deleted_s1(tmp_path):
    """Set up a sliced run whose S1 worktree was deleted after merge and whose active slice S2 has its own worktree."""
    import shutil
    from main import oneshot_slice, specs
    s2 = tmp_path / "budget-worktrees" / "oneshot-initial-s2"
    s2.mkdir(parents=True)
    for args in (["init", "-b", "oneshot-initial-s2"], ["config", "user.email", "t@e"], ["config", "user.name", "t"]):
        specs.sh(["git", *args], s2)
    (s2 / "app.py").write_text("x = 1\n", encoding="utf-8")
    specs.sh(["git", "add", "-A"], s2)
    specs.sh(["git", "commit", "-m", "s2 base"], s2)
    base_head = specs.sh(["git", "rev-parse", "HEAD"], s2).stdout.strip()
    (s2 / "app.py").write_text("x = 2\n", encoding="utf-8")
    specs.sh(["git", "commit", "-am", "s2 work"], s2)
    s1_tree = oneshot_spec.raw("budget")["worktree"]

    def _rm_ro(fn, p, _exc):
        import os
        import stat
        os.chmod(p, stat.S_IWRITE)
        fn(p)

    shutil.rmtree(s1_tree, onexc=_rm_ro)
    slices = [
        {"id": "S1", "title": "S1", "status": "merged", "stage": "merged", "worktree": s1_tree, "branch": "oneshot-initial"},
        {"id": "S2", "title": "S2", "status": "active", "stage": "build", "worktree": str(s2), "branch": "oneshot-initial-s2",
         "base": base_head, "slice_base": base_head, "working": None, "stopped": None,
         "measures": [{"n": 1, "ts": 2.0, "head": base_head, "status": "failed", "error": "s2 error"}]},
    ]
    oneshot_spec.saved("budget", oneshot={"slices": slices, "active_slice": "S2", "stage": "build"})
    return s2, oneshot_slice


def test_sliced_auto_research_uses_active_slice_worktree_and_resumes_slice_lane(building, tmp_path):
    from main import oneshot_build, oneshot_escalate
    s2, oneshot_slice = _sliced_with_deleted_s1(tmp_path)
    slices = o()["slices"]
    rejected = {"round": 3, "stage": "tests", "head": "abc123", "verdict": "rejected", "summary": "attempted retry",
                "failed_hypotheses": [{"area": "parser", "why": "wrong format"}], "checks": {"red": [7]}}
    slices[1].update(title="Fix parsing", modules=["M2"], requirements=["R2"], tests=["T2"],
                     rrsi={"history": [rejected, {"verdict": "accepted", "summary": "accepted work"}]})
    oneshot_spec.saved("budget", oneshot={"slices": slices, "rrsi": {"history": [{**rejected, "summary": "root retry"}]}})
    seen_where, sent = [], []

    def ask(store, role, system, text, where=None, images=(), tools=oneshot.TOOLS, hide=None, halt=None):
        seen_where.append((role, where, text))
        final = word("fix S2")
        return final, {"streamed": final, "asked": {"model": role, "effort": ""}}, False

    with patch.object(oneshot, "ask", ask), \
         patch.object(oneshot_build, "send", lambda repo, stage, text: sent.append((oneshot_slice.lane(), repo, stage, text))):
        with oneshot_slice.at("S2"):
            oneshot_escalate.stuck("budget", oneshot_spec.store("budget"), "check", "build", "bad plan", "gate")
        oneshot._workers[oneshot_research.worker_key("budget", auto=True, lane="S2")].join(timeout=10)
    (role, where, text), = seen_where
    assert role == "research" and where == s2
    folder = oneshot_research.store("budget", auto=True, lane="S2").folder
    dossier = (folder / "dossier.md").read_text(encoding="utf-8")
    assert all(item in dossier for item in ("S2", "Fix parsing", "M2", "R2", "T2", "build", "check", "bad plan",
                                             "s2 work", "s2 error", "abc123", "attempted retry", "wrong format", "red"))
    assert all(item not in dossier for item in ("s2 base", "원음이 나온다", "clip missing", "root retry", "accepted work"))
    assert dossier in text and "active slice" in text and "citations are optional" in text
    assert (folder / "round-1.md").read_text(encoding="utf-8") == word("fix S2") + "\n"
    assert not list(folder.glob("rebut-*.md"))
    assert len(sent) == 1 and sent[0][:3] == ("S2", "budget", "build") and "fix S2" in sent[0][3]
    raw = oneshot_spec.raw("budget")["oneshot"]
    assert raw.get("stopped") is None and raw["slices"][1]["working"] == "build"
    assert "bad plan" in (raw["slices"][1].get("escalated") or []) and not raw.get("escalated")
    research = raw["slices"][1]["auto_research"]
    assert research["state"] == "done" and research["converged"] and research["error"] is None
    entry, = research["rounds"]
    assert entry["n"] == 1 and entry["word"] == "fix S2" and entry["research"]["model"] == "research"
    assert entry["verdict"] == {"converged": True, "items": []} and "rebut" not in entry
    assert raw.get("research") is None


def test_explicit_materials_lane_overrides_the_callers_lane(building, tmp_path):
    _, oneshot_slice = _sliced_with_deleted_s1(tmp_path)
    with oneshot_slice.at("S1"):
        text = oneshot_research.materials("budget", lane="S2")
        assert oneshot_slice.lane() == "S1"
    assert "s2 work" in text and "s2 error" in text and "s2 base" not in text
    assert "원음이 나온다" not in text and "clip missing" not in text
    assert "원음이 나온다" in oneshot_research.materials("budget")


def test_auto_dossier_keeps_recent_evidence_and_never_expands_a_missing_slice_base(building):
    slice_record = {"id": "S2", "slice_base": "abc123"}
    history = [{"verdict": "rejected", "round": i, "summary": f"retry-{i}"} for i in range(8)]
    spec = {"start_head": "project", "oneshot": {"slices": [slice_record], "active_slice": "S2",
            "rrsi": {"history": history}, "measures": [{"notes": "older-result latest-result"}]}}
    blocker = {"kind": "measure", "stage": "build", "why": "missing output"}
    with patch.dict(oneshot_research.BUDGET, commits=13, measures=13), patch.object(oneshot_research.specs, "sh") as sh:
        sh.return_value.stdout = "older-change latest-change"
        text = oneshot_research._auto_dossier(spec, building, blocker)
        assert "abc123..HEAD" in sh.call_args.args[0]
        assert "latest-result" in text and "latest-change" in text and "older-" not in text
        assert "retry-7" in text and "retry-0" not in text
        assert text == oneshot_research._auto_dossier(spec, building, blocker)
        sh.reset_mock()
        del slice_record["slice_base"]
        assert "latest-change" not in oneshot_research._auto_dossier(spec, building, blocker)
        sh.assert_not_called()
    spec["oneshot"]["measures"].append({"n": 7, "head": "abc123456", "status": "failed",
                                        "timings": {"queue": 0.125, "deliver": 0, "private": "hidden"}})
    with patch.dict(oneshot_research.BUDGET, measures=85):
        text = oneshot_research._auto_dossier(spec, building, blocker)
        assert "#7" in text and "`abc12345`" in text and '"queue"=0.125s "deliver"=0s' in text
        assert "private" not in text and "older-result" not in text


@pytest.mark.parametrize("legacy", [False, True])
def test_resumed_auto_research_uses_last_answer_without_another_turn_or_dossier(building, legacy):
    from main import oneshot_escalate
    slot = oneshot_research.store("budget", auto=not legacy)
    rounds = [{"n": 1, "word": "first"}]
    if legacy:
        rounds[0]["verdict"] = {"converged": False, "items": ["try again"]}
        rounds.append({"n": 2, "word": "last"})
    slot.put(state="stopped", direction="server", auto={"kind": "check", "stage": "build", "why": "blocked"},
             rounds=[*rounds, {"n": 3, "word": "  "}], error="interrupted")
    with patch.object(oneshot, "ask") as ask, patch.object(oneshot_escalate, "resumed") as resumed:
        oneshot_research.run("budget", auto=not legacy)
    ask.assert_not_called()
    resumed.assert_called_once_with("budget", lane="")
    assert not (slot.folder / "dossier.md").exists()
    r = slot.get()
    assert r["state"] == "done" and r["rounds"] == rounds and r["converged"] and r["error"] is None


def test_sliced_auto_research_failure_stops_slice_and_recovered_heals_split_brain(building, tmp_path):
    from main import oneshot_build, oneshot_escalate
    s2, oneshot_slice = _sliced_with_deleted_s1(tmp_path)
    with patch.object(oneshot, "ask", side_effect=RuntimeError("boom")):
        with oneshot_slice.at("S2"):
            oneshot_escalate.stuck("budget", oneshot_spec.store("budget"), "check", "build", "bad plan", "gate")
        oneshot._workers[oneshot_research.worker_key("budget", auto=True, lane="S2")].join(timeout=10)
    raw = oneshot_spec.raw("budget")["oneshot"]
    assert raw.get("stopped") is None
    assert raw["slices"][1]["working"] is None and raw["slices"][1]["stopped"]["reason"] == "gate"
    assert "boom" in raw["slices"][1]["stopped"]["detail"]
    # Simulate legacy split-brain corruption: root has `stopped`, slice S2 still has `working="research"` and no stop.
    raw["slices"][1]["working"] = "research"
    raw["slices"][1]["stopped"] = None
    legacy_auto = dict(raw["slices"][1].pop("auto_research"))
    oneshot_spec.saved("budget", oneshot={"slices": raw["slices"], "research": legacy_auto,
                                          "stopped": {"reason": "gate", "detail": "stale", "state": "build"}})
    oneshot_research.recovered("budget", oneshot_spec.raw("budget")["oneshot"])
    healed = oneshot_spec.raw("budget")["oneshot"]
    assert healed.get("stopped") is None
    assert healed["slices"][1]["working"] is None and healed["slices"][1]["stopped"]["reason"] == "gate"
    # Resuming the healed slice resumes S2 in S2's lane, not root.
    resumed = []
    with patch.object(oneshot_build, "resume", lambda repo, **kw: resumed.append((oneshot_slice.lane(), repo))):
        oneshot_spec.resume("budget")
    assert resumed == [("S2", "budget")] and s2.is_dir()


@pytest.mark.parametrize("owner_state", ["running", "done", "stopped", "failed"])
def test_auto_research_never_collides_with_or_overwrites_owner_research(building, tmp_path, owner_state):
    import threading
    from main import oneshot_build, oneshot_discard, oneshot_escalate, oneshot_switch

    s2, oneshot_slice = _sliced_with_deleted_s1(tmp_path)
    owner_dir = oneshot_research.store("budget").folder
    owner_dir.mkdir(parents=True, exist_ok=True)
    (owner_dir / "dossier.md").write_text("# owner dossier\n", encoding="utf-8")
    (owner_dir / "round-1.md").write_text("owner findings\n", encoding="utf-8")
    owner_record = {
        "direction": "owner deep search", "ts": 100.0,
        "state": "research" if owner_state == "running" else owner_state,
        "lane": "S2", "rounds": [{"n": 1, "word": "owner answer", "verdict": {"converged": True, "items": []}}],
        "error": "owner err" if owner_state == "failed" else None,
    }
    oneshot_spec.saved("budget", oneshot={"research": owner_record})
    gate = threading.Event()
    if owner_state == "running":
        blocker = threading.Thread(target=gate.wait, daemon=True)
        blocker.start()
        oneshot._workers["research:budget"] = blocker

    sent = []

    fake, calls = turns(word("auto fix"))
    try:
        with fake, \
             patch.object(oneshot_build, "send", lambda repo, stage, text: sent.append((oneshot_slice.lane(), stage, text))):
            with oneshot_slice.at("S2"):
                assert oneshot_escalate.stuck("budget", oneshot_spec.store("budget"), "check", "build", "auto fail", "gate")
            auto_key = oneshot_research.worker_key("budget", auto=True, lane="S2")
            assert auto_key in oneshot_discard.worker_keys("rid", tmp_path, "budget")
            oneshot._workers[auto_key].join(timeout=10)
    finally:
        gate.set()
        if owner_state == "running":
            blocker.join(timeout=5)

    raw = oneshot_spec.raw("budget")["oneshot"]
    assert raw["research"] == owner_record
    assert [role for role, _, _ in calls] == ["research"]
    assert (owner_dir / "dossier.md").read_text(encoding="utf-8") == "# owner dossier\n"
    assert (owner_dir / "round-1.md").read_text(encoding="utf-8") == "owner findings\n"
    assert raw["slices"][1]["auto_research"]["state"] == "done"
    assert sent and sent[0][:2] == ("S2", "build") and "auto fix" in sent[0][2]

    # Live auto_research worker is visible to `oneshot_switch.ending`.
    auto_gate = threading.Event()
    auto_thread = threading.Thread(target=auto_gate.wait, daemon=True)
    auto_thread.start()
    auto_key = oneshot_research.worker_key("budget", auto=True, lane="S2")
    oneshot._workers[auto_key] = auto_thread
    try:
        assert oneshot_switch.ending("spec:budget", {"repo": "budget"})
        # Owner POST /research is NOT blocked by running auto_research.
        requested("another owner request")
        # Independent round inspection and resume check.
        files = oneshot_research.round_text("budget", 1, raw["slices"][1]["auto_research"]["ts"], auto=True)
        assert "auto fail" in files["dossier"] and "owner dossier" not in files["dossier"]
        assert "auto fix" in files["research"] and not files["rebut"]
    finally:
        auto_gate.set()
        auto_thread.join(timeout=5)
        oneshot._workers.pop(auto_key, None)


def test_recovered_stops_running_slice_auto_research_without_touching_owner_research(building, tmp_path):
    _, oneshot_slice = _sliced_with_deleted_s1(tmp_path)
    owner = {"direction": "owner", "ts": 1.0, "state": "done", "rounds": []}
    auto = {"direction": "auto", "ts": 2.0, "state": "research", "lane": "S2", "rounds": [],
            "auto": {"kind": "check", "stage": "build", "why": "boom", "stop": "gate", "lane": "S2"}}
    with oneshot_slice.at("S2"):
        oneshot_spec.saved("budget", oneshot={"working": "research", "stopped": None, "auto_research": auto})
    oneshot_spec.saved("budget", oneshot={"research": owner})
    oneshot_research.recovered("budget", oneshot_spec.raw("budget")["oneshot"])
    raw = oneshot_spec.raw("budget")["oneshot"]
    assert raw["research"] == owner
    assert raw["slices"][1]["auto_research"]["state"] == "stopped"
    assert raw["slices"][1]["stopped"]["reason"] == "gate"
    assert raw["slices"][1]["working"] is None
