"""oneshot step 2: intake, the environment card, the ledger and the empty-folder bootstrap.

See `docs/plans/oneshot/2-bootstrap.md`. Model turns (`oneshot.ask`) and GitHub
(`oneshot.gh`, `oneshot.remote_id`, `oneshot.gh_user`) are stand-ins; Git runs,
and `origin` is a local bare repository.
"""

import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import channels, connect, loop, oneshot, oneshot_profile, oneshot_spec, runtime, specs, work
from test_main import no_machine_settings, until  # noqa: F401 — the fixture is autouse

LAUNCH = oneshot.launch   # the real one; `world` replaces it with a synchronous state change
EXAMINE = connect.examine   # the real one; `world` replaces it with a recorder

INTENT = {"restated": "가계부를 만든다.", "name": "Budget Tracker", "users": "나 혼자 쓴다.",
          "first_screen": "이번 달 지출을 본다."}
PROFILE = {**{k: f["default"] for k, f in oneshot_profile.SCHEMA.items()}, "visibility": "private", "docs_language": "ko",
           "github_owner": "someone"}


CODEX = [{"id": "codex:gpt-6.1-sol", "is_default": True, "efforts": [{"id": e} for e in ("", "high", "xhigh")]},
         {"id": "codex:gpt-other", "efforts": [{"id": e} for e in ("", "low")]}]


def fenced(name: str, value) -> str:
    return f"알겠다.\n\n```{name}\n{json.dumps(value, ensure_ascii=False)}\n```\n"


class GitHub:
    """`gh` for one owner: repositories by name, each with a node id once created."""

    def __init__(self, bare: Path):
        self.repos: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.bare = bare
        self.commits = (0, "[]", "")   # returncode, stdout, stderr of listing an adopted repository's commits

    def gh(self, args, cwd=None, timeout=120):
        self.calls.append(args)
        if args[:2] == ["repo", "create"]:
            self.repos[args[2]] = f"R_{len(self.repos) + 1}"
            subprocess.run(["git", "init", "--bare", "-b", "main", str(self.bare)], check=True, capture_output=True)
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["api", "repos/someone/budget-tracker/commits"]:
            return subprocess.CompletedProcess(args, *self.commits)
        return subprocess.CompletedProcess(args, 1, "", "unexpected")

    def remote_id(self, owner, name):
        self.calls.append(["view", f"{owner}/{name}"])
        return self.repos.get(f"{owner}/{name}", "")


@pytest.fixture
def world(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    hub = Path(oneshot.ROOT)
    github = GitHub(tmp_path / "remote.git")
    identity = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                for what, value in (("NAME", "Oneshot test"), ("EMAIL", "oneshot@example.test"))}
    examined, wiring = [], {"needed": False, "refused": ""}   # never this machine's CLIs, hooks or Codex trust
    from main import wiring as routine   # the card's read, faked whole: no hub check of the shared cache outlives a test
    with patch.dict(os.environ, identity), patch.object(oneshot, "RUNS", tmp_path / "oneshot"), \
         patch.object(oneshot, "WORK", tmp_path / "stages"), \
         patch.object(oneshot, "PROFILES", tmp_path / "oneshot" / "profiles"), \
         patch.object(connect, "RECORDS", tmp_path / "connect"), \
         patch.object(connect, "examine", lambda path, then=None, wait=False: examined.append((path, wait)) or True), \
         patch.object(connect, "hub", lambda data=None: dict(wiring)), \
         patch.object(routine, "hub_seen", lambda: {**wiring, "checking": False}), \
         patch.object(channels, "WORKSPACE", workspace), \
         patch.object(oneshot, "gh", github.gh), patch.object(oneshot, "remote_id", github.remote_id), \
         patch.object(oneshot, "gh_user", lambda: "someone"), \
         patch.object(oneshot, "url_of", lambda run: str(github.bare)), \
         patch.object(oneshot, "codex_role", lambda role="", store=None: False), \
         patch.object(channels, "codex_models", lambda: CODEX), \
         patch.object(oneshot_spec, "begin", lambda repo: None), \
         patch.object(oneshot, "launch",
                      lambda rid, work, *a, **f: oneshot.changed(rid, **f, working=work, stopped=None)):
        yield {"workspace": workspace, "github": github, "hub": hub, "tmp": tmp_path, "examined": examined, "wiring": wiring}


def made(world, **extra) -> str:
    rid = "0123456789abcdef"
    oneshot.save({"id": rid, "version": oneshot.VERSION, "created": 0, "state": "bootstrap", "working": "bootstrap", "stopped": None,
                  "sentence": "가계부 만들어줘", "picked": "", "intent": {**INTENT, "name": "budget-tracker", "kind": "webapp"},
                  "confirmed": True, "profile": dict(PROFILE), "proposed": {},
                  "identity": {"path": str(world["workspace"] / "budget-tracker"), "name": "budget-tracker",
                               "owner": "someone", "spec_id": oneshot.BRANCH, "branch": oneshot.BRANCH},
                  "steps": {}, "github": {}, "base": None, "adopt": False, "spend": oneshot.ledger(None), "spec": None,
                  **extra})
    return rid


# -- Blocks and the schema ------------------------------------------------------------

def test_intent_block_is_checked_and_the_name_becomes_a_task_name():
    intent = oneshot.intent_of(INTENT, ["android", "webapp"])
    assert intent["name"] == "budget-tracker" and intent["kind"] == "android" and intent["kinds"] == ["android", "webapp"]
    # The kind is the owner's: a block naming one is refused, whichever it names.
    for broken in ({**INTENT, "kind": "android"}, {**INTENT, "kinds": ["webapp"]}, {**INTENT, "restated": " "},
                   {**INTENT, "name": "!!!"}, []):
        with pytest.raises(ValueError):
            oneshot.intent_of(broken, ["webapp"])


@pytest.mark.parametrize("family", ["none", "anthropic", "openai", "gemini", "deepseek", "qwen", "other"])
def test_app_llm_is_accepted_in_proposals_and_on_the_card(family):
    block = {"llm": {"value": family, "why": "AI 요약 설정"}}
    assert oneshot.proposal(block) == block
    assert oneshot.problems({**PROFILE, "llm": family}) == ([], [])


def test_profile_block_refuses_fields_options_and_choices_outside_the_schema():
    refused = [{"colour": {"value": "red", "why": "-"}},
               {"llm": {"value": "mistral", "why": "-"}},
               {"backend": {"value": "node", "why": "-"}},          # the stack is S2's, not the card's
               {"visibility": {"value": "public", "why": "-"}},     # the person's to decide
               {"github_owner": {"value": "someone", "why": "-"}},
               {"llm": {"value": "anthropic"}}]
    for block in refused:
        with pytest.raises(ValueError):
            oneshot.proposal(block)


def test_validity_rules_on_the_card():
    assert oneshot.problems(PROFILE) == ([], [])
    errors, _ = oneshot.problems({**PROFILE, "visibility": ""})
    assert any("visibility" in e for e in errors)
    errors, _ = oneshot.problems({**PROFILE, "visibility": "public", "license": "none"})
    assert any("라이선스" in e for e in errors)
    errors, _ = oneshot.problems({**PROFILE, "ci": "github-actions"})
    assert any("CI" in e for e in errors)


def test_the_card_holds_no_stack_and_a_card_saved_with_one_loads_without_it():
    assert not set(oneshot_profile.PARTS) & oneshot_profile.FIELDS
    assert not {"python_env", "conda_env", "js_pm"} & oneshot_profile.FIELDS
    old = {**PROFILE, "backend": "fastapi", "frontend": "vite-react", "python_env": "conda", "conda_env": "x"}
    assert oneshot_profile.current(old) == PROFILE


# -- The ledger -------------------------------------------------------------------------

def test_ledger_charges_estimates_and_meters_codex_by_hours():
    spend = oneshot.ledger(None)
    with patch.object(oneshot_profile, "estimate", lambda role: 2.0):
        spend = oneshot.charged(spend, "builder", False, None, 10)        # unreported: the estimate, marked unknown
        assert spend["usd"] == 2.0 and spend["unknown"] == 1
        spend = oneshot.charged(spend, "builder", False, 30.0, 10)
        assert spend["usd"] == 32.0 and spend["max"]["builder"] == 30.0
        for _ in range(3):
            spend = oneshot.charged(spend, "reviewer", True, None, 100)       # Codex: no USD invented
        assert spend["usd"] == 32.0 and spend["calls"] == 5 and spend["seconds"] == 320
    restored = json.loads(json.dumps(spend))
    assert oneshot.ledger(restored) == spend


# -- Intake and the card ------------------------------------------------------------------

def test_intake_restates_and_a_refused_block_is_asked_again_once(world):
    replies = [fenced("oneshot-intent", {**INTENT, "kind": "android"}), fenced("oneshot-intent", INTENT)]
    heard = []

    def ask(store, role, system, text, where=None, images=()):
        heard.append(text)
        return replies.pop(0), {"cost_usd": 0.1}, False

    with patch.object(oneshot, "ask", ask):
        started = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부 만들어줘"))
        oneshot.intake(started["id"])
    run = oneshot.load(started["id"])
    assert run["intent"]["name"] == "budget-tracker" and run["sentence"] == "가계부 만들어줘"
    assert "was refused" in heard[1] and run["spend"]["calls"] == 2
    assert "The kinds the owner picked: webapp" in heard[0] and run["intent"]["kind"] == "webapp"


def test_two_refused_blocks_stop_with_block(world):
    with patch.object(oneshot, "ask", lambda *a: ("블록 없음", {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
        oneshot.intake(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "block"


def scripted(script):
    """A `ChatSession` stand-in whose `say(text)` yields what `script(text)` yields, and a fresh run's store."""

    class Chat:
        is_codex = False

        def __init__(self, *a, **k):
            pass

        def say(self, text, halt, images):
            yield from script(text)

        def close(self):
            pass

    with patch.object(oneshot, "launch", lambda *a, **f: None):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
    return Chat, rid, oneshot.run_store(rid)


def test_blocks_written_before_the_last_message_are_received(world):
    """The vtuber-ko-dub rewrite, refused twice on 2026-11-30 for a `oneshot-modules` block it never showed: the CLI's
    final is its last message alone, so blocks written before a tool call, or before the CLI continued an answer cut
    at its output limit, were lost. Both shapes now arrive whole, each byte as streamed."""

    modules = '```oneshot-modules\n{"m": "모듈 — 한글\\n"}\n```'
    rest = '```oneshot-api\n{"a": 1}\n```'
    shapes = {
        # a tool call parts the messages: the final is the second one only
        "tool": [("delta", "보기 전에 확인한다.\n" + modules), ("tool", "Read · design.json", "Read"),
                 ("tool", "{...}", "tool_result"), ("delta", rest), ("done", rest)],
        # the CLI continued a cut answer in a new message: the block is split across them, nothing between
        "cut": [("delta", modules[:25]), ("delta", modules[25:] + "\n" + rest), ("done", modules[25:] + "\n" + rest)],
        "again": [("delta", modules.replace("모듈", "옛")), ("tool", "Read · x", "Read"),   # written again: the last wins
                  ("delta", modules + "\n" + rest), ("done", rest)],
    }
    made = []

    def script(text):
        for kind, said, *tool in shapes[text]:
            cut = {"cut": True} if (kind, text) == ("done", "cut") else {}   # `message_delta` said `max_tokens`
            yield SimpleNamespace(kind=kind, text=said, meta={"tool": tool[0]} if tool else cut)

    def check(answer, attempt):
        return oneshot.block(answer, "oneshot-modules"), oneshot.block(answer, "oneshot-api")

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", type("Made", (Chat,), {
            "__init__": lambda self, *a, env=None, model="", **k: made.append((model, env))})):
        for shape in shapes:
            got = oneshot.turned(store, "design", "", shape, "oneshot-modules,oneshot-api", check)
            assert got == ({"m": "모듈 — 한글\n"}, {"a": 1}), (shape, got, oneshot.load(rid).get("stopped"))
    assert not oneshot.load(rid).get("stopped") and not list(store.folder.glob("refused-*"))
    assert {env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] for _, env in made} == {"128000"}
    # The cut is never silent: the continued answer is accepted, kept as it streamed and named on the run.
    [cut] = oneshot.load(rid)["answers_cut"]
    [copy] = store.folder.glob("cut-design-1-*-streamed.txt")
    assert cut["role"] == "design" and copy.name in cut["copy"]
    assert copy.read_text(encoding="utf-8") == modules + "\n" + rest


MODULES = "```oneshot-modules\n{\"m\": 1}\n```\n"


def two_blocks(answer, attempt):
    return oneshot.block(answer, "oneshot-modules"), oneshot.block(answer, "oneshot-api")


@pytest.mark.parametrize("rest", [
    "{\"a\": 2}\n```\n",                            # the model finishes the cut block
    "```oneshot-api\n{\"a\": 2}\n```\n",            # the model writes the cut block again, whole
])
def test_a_design_turn_cut_by_a_usage_limit_is_continued_on_resume_never_written_again(world, rest):
    """2026-11-30 23:51: the vtuber-ko-dub design turn hit the 5-hour limit after 185,876 bytes. What it wrote is kept
    as a partial answer; `[재개]` has the model write only the rest after it, and the two are read as one answer."""

    cut = MODULES + "```oneshot-api\n"
    asked = []

    def script(text):
        asked.append(text)
        if len(asked) == 1:
            yield SimpleNamespace(kind="delta", text=cut, meta={})
            yield SimpleNamespace(kind="error", text="You've hit your 5-hour limit", meta={})
        else:
            yield SimpleNamespace(kind="delta", text=rest, meta={})
            yield SimpleNamespace(kind="done", text=rest, meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", two_blocks) is None
        stop = oneshot.load(rid)["stopped"]["detail"]
        [saved] = oneshot.load(rid)["answers_saved"]
        assert "5-hour limit" in stop and "이어 쓰게" in stop and saved["partial"] and len(asked) == 1
        assert Path(saved["streamed"]).read_text(encoding="utf-8") == cut
        got = oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", two_blocks)
    assert got == ({"m": 1}, {"a": 2}) and len(asked) == 2
    assert "Do not start over" in asked[1] and cut in asked[1]   # only the rest is asked for, after what was written
    assert Path(saved["streamed"]).exists() and not oneshot.load(rid).get("pending_answer")


def test_a_cut_copy_the_earlier_build_left_unlisted_is_adopted_once_and_continued(world):
    """The 2026-11-30 build kept the cut answer as `refused-design-1-<time>-streamed.txt` without listing it: the next
    design turn continues from it, and lists it, so it is never taken twice."""

    asked = []

    def script(text):
        asked.append(text)
        yield SimpleNamespace(kind="delta", text="{\"a\": 2}\n```\n", meta={})
        yield SimpleNamespace(kind="done", text="{\"a\": 2}\n```\n", meta={"cost_usd": 1.0})

    Chat, rid, store = scripted(script)
    store.folder.mkdir(parents=True, exist_ok=True)
    (store.folder / "answer-design-20261130-232913-080296600.txt").write_text("old", encoding="utf-8")
    left = store.folder / "refused-design-1-20261130-235134-433257200-streamed.txt"
    left.write_text(MODULES + "```oneshot-api\n", encoding="utf-8")
    os.utime(left, (time.time() + 5, time.time() + 5))   # written after the journal closed, as it was
    with patch.object(oneshot, "ChatSession", Chat):
        got = oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", two_blocks)
    assert got == ({"m": 1}, {"a": 2}) and len(asked) == 1 and "Do not start over" in asked[0]
    assert [k["streamed"] for k in oneshot.load(rid)["answers_saved"]] == [str(left)]
    assert oneshot.adopted(store, "design", "oneshot-modules,oneshot-api", "q") == {}   # never adopted twice


def test_a_refused_design_answer_is_never_asked_for_again_and_resume_checks_the_saved_one(world):
    """The owner's ruling (2026-11-30): a refused spec or design answer is never thrown away and never bought again
    on its own. It is saved and the stage stops; `[재개]` checks the saved answer again with no model call."""

    asked = []

    def script(text):
        asked.append(text)
        yield SimpleNamespace(kind="delta", text="```oneshot-modules\n{\"m\": 1}\n```\n", meta={})
        yield SimpleNamespace(kind="done", text="```oneshot-modules\n{\"m\": 1}\n```\n", meta={"cost_usd": 300.0})

    def strict(answer, attempt):   # the check as it stood: refuses what the model wrote
        raise ValueError("`oneshot-modules` 블록이 하나 있어야 한다")

    def fixed(answer, attempt):   # the check after the fix: the same saved answer passes
        return oneshot.block(answer, "oneshot-modules")

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", strict) is None
        assert len(asked) == 1   # refused, yet never asked again
        stopped = oneshot.load(rid)["stopped"]
        stop = stopped["detail"]
        [saved] = oneshot.load(rid)["answers_saved"]
        assert "버리지 않고" in stop and Path(saved["streamed"]).name not in stop
        assert stopped["refusal"]["saved_path"] == saved["streamed"]
        assert oneshot.turned(store, "design", "", "q", "oneshot-modules,oneshot-api", fixed) == {"m": 1}
    assert len(asked) == 1   # `[재개]` took the saved answer: no model call
    assert Path(saved["streamed"]).exists() and oneshot.load(rid)["answers_saved"] == [saved]   # still kept


def test_excluded_design_rows_are_repaired_once_in_place_without_another_full_prompt(world):
    from main import oneshot_exclusions

    sent = []
    other = {"id": "X1", "target": "unchanged"}
    retired = {"id": "X2", "target": "legacy.example"}
    replacement = {"id": "X2", "target": "approved.example"}

    def script(text):
        sent.append(text)
        value = [other, retired] if len(sent) == 1 else [replacement]
        yield SimpleNamespace(kind="done", text=fenced("oneshot-outside", value), meta={"cost_usd": 0.1})

    def check(rows):
        oneshot_exclusions.design({"source_exclusions": [{"terms": ["legacy.example"]}]},
                                  [], {"outside": rows}, [])
        return rows

    chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", chat):
        result = oneshot.turned(store, "design", "", "very long original", "oneshot-outside", check)
    assert result == [other, replacement] and len(sent) == 2
    assert "X2" in sent[-1] and "unchanged" not in sent[-1] and "very long original" not in sent[-1]
    assert not oneshot.load(rid).get("pending_answer")
    assert Path(oneshot.load(rid)["answers_saved"][-1]["streamed"]).is_file()
    with pytest.raises(ValueError):
        oneshot.RowCorrection("bad", "oneshot-outside", [retired]).apply("", fenced("oneshot-outside", [other]))


def test_a_refused_or_failed_answer_is_kept_whole_and_masked_beside_the_run(world):
    """Through the real `ask`: what the model streamed is kept even when the final is only the CLI's notice."""

    written = "```oneshot-intent\n{\"restated\": \"가계부 — secret-77\", \"name\":"   # cut inside the block
    notice = "Claude's response exceeded the 64000 output token maximum."
    turns = [("done", notice), ("done", notice), ("error", "You've hit your limit")]

    def script(text):
        kind, text = turns.pop(0)
        yield SimpleNamespace(kind="delta", text=written[:20], meta={})
        yield SimpleNamespace(kind="delta", text=written[20:], meta={})
        yield SimpleNamespace(kind=kind, text=text, meta={"cost_usd": 0.1})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.turned(store, "intake", "", "q", "oneshot-intent", dict, hide={"secret-77": "[KEY]"}) is None
    stop = oneshot.load(rid)["stopped"]["detail"]
    for n in (1, 2):
        [final] = store.folder.glob(f"refused-intake-{n}-*-final.txt")
        [streamed] = store.folder.glob(f"refused-intake-{n}-*-streamed.txt")
        assert final.read_text(encoding="utf-8") == notice
        assert streamed.read_text(encoding="utf-8") == written.replace("secret-77", "[KEY]") and "secret-77" not in stop
    assert streamed.name in stop and "두 번 거부됐다" in stop

    with patch.object(oneshot, "ChatSession", Chat):   # a failed turn: what it streamed is kept too
        assert oneshot.turned(store, "intake", "", "q", "oneshot-intent", dict) is None
    # A later copy never overwrites an earlier one: the first turn's masked copy is still there beside the new one.
    first, later = sorted(store.folder.glob("refused-intake-1-*-streamed.txt"))
    assert first.read_text(encoding="utf-8") == written.replace("secret-77", "[KEY]")
    assert later.read_text(encoding="utf-8") == written and later.name in oneshot.load(rid)["stopped"]["detail"]


def test_an_answer_is_on_disk_as_it_streams_and_a_cut_server_leaves_every_character(world):
    """A server that dies mid-turn must not lose what the model already wrote: the live copy stays and the
    restart's stop names it; a turn that ends keeps it too, since a paid answer is never thrown away."""

    seen = []

    def script(text):
        yield SimpleNamespace(kind="delta", text="```oneshot-intent\n{\"restated\": \"가", meta={})
        live = sorted(store.folder.glob("answer-intake-*.txt"))
        seen.append(live[0].read_text(encoding="utf-8") if live else None)
        yield SimpleNamespace(kind="delta", text="계부\r\n  ", meta={})
        if text == "cut":
            raise KeyboardInterrupt   # the process going down mid-stream, past every handler
        yield SimpleNamespace(kind="done", text="끝", meta={})

    Chat, rid, store = scripted(script)
    with patch.object(oneshot, "ChatSession", Chat):
        final, meta, _ = oneshot.ask(store, "intake", "", "whole")
        assert seen == ["```oneshot-intent\n{\"restated\": \"가"], seen   # on disk before the next event came
        [ended] = store.folder.glob("answer-intake-*.txt")
        assert meta["streamed"].endswith("가계부\r\n  ") and ended.read_bytes().decode("utf-8") == meta["streamed"]
        with pytest.raises(KeyboardInterrupt):
            oneshot.ask(store, "intake", "", "cut")
    [left] = set(store.folder.glob("answer-intake-*.txt")) - {ended}
    assert left.read_bytes().decode("utf-8") == "```oneshot-intent\n{\"restated\": \"가계부\r\n  "   # byte for byte
    store.put(working="intake", inflight={"role": "intake", "codex": False, "sent": time.time(), "journal": str(left)})
    oneshot.restarted(store)
    assert str(left) in oneshot.load(rid)["stopped"]["detail"]


def test_a_picked_folder_must_be_empty(world):
    full = world["tmp"] / "picked"
    full.mkdir()
    (full / ".hidden").write_text("x")
    with pytest.raises(HTTPException) as refused:
        oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부", path=str(full)))
    assert refused.value.status_code == 400


def test_confirming_the_intent_reserves_the_name_and_refuses_conflicts(world):
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-intent", INTENT), {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
        oneshot.intake(rid)
    connect.RECORDS.mkdir(parents=True)
    record = connect.RECORDS / "budget-tracker.json"
    record.write_text('{"path": "elsewhere", "hash": "abc"}', encoding="utf-8")
    before = record.read_bytes()
    with pytest.raises(HTTPException) as refused:
        oneshot.intent(rid, oneshot.Intent(confirm=True))
    assert refused.value.status_code == 409 and record.read_bytes() == before
    assert not any(c[:2] == ["repo", "create"] for c in world["github"].calls)
    record.unlink()
    world["github"].repos["someone/budget-tracker"] = "R_9"
    with pytest.raises(HTTPException):
        oneshot.intent(rid, oneshot.Intent(confirm=True))
    del world["github"].repos["someone/budget-tracker"]
    shown = oneshot.intent(rid, oneshot.Intent(confirm=True))
    assert shown["identity"]["name"] == "budget-tracker" and shown["state"] == "environment"
    other = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부 둘"))["id"]
    assert "다른 원샷 실행" in "; ".join(oneshot.conflicts(other, world["workspace"] / "budget-tracker",
                                                          "budget-tracker", "someone"))


def test_the_owner_picks_the_kinds_at_the_start(world):
    for kinds in ([], ["cli"], ["webapp", "webapp"]):
        with pytest.raises(HTTPException) as refused:
            oneshot.start(oneshot.Start(models=MODELS, kinds=kinds, sentence="도구"))
        assert refused.value.status_code == 400
    assert not oneshot.runs()
    assert oneshot.start(oneshot.Start(models=MODELS, kinds=["android", "webapp"], sentence="번역기"))["kinds"] == ["android", "webapp"]


def test_a_pc_app_is_picked_on_windows_and_shown_off_elsewhere(world):
    with patch.object(sys, "platform", "linux"):
        assert oneshot.listing()["unavailable"] == {"desktop": "PC 앱은 Windows 에서만 만든다"}
        with pytest.raises(HTTPException, match="Windows 에서만"):
            oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp", "desktop"], sentence="번역기"))
        assert not oneshot.runs()
    with patch.object(sys, "platform", "win32"):
        assert oneshot.listing()["unavailable"] == {}
        assert oneshot.start(oneshot.Start(models=MODELS, kinds=["desktop"], sentence="번역기"))["kinds"] == ["desktop"]


def test_a_restatement_an_earlier_intake_marked_unsupported_cannot_be_confirmed(world):
    rid = made(world, state="intake", working=None, confirmed=False, identity=None, profile=None,
               intent={**INTENT, "name": "budget-tracker", "kind": "cli", "unsupported": True})
    with pytest.raises(HTTPException) as refused:
        oneshot.intent(rid, oneshot.Intent(confirm=True))
    assert "webapp" in refused.value.detail
    # A correction does not wash the kind through a new block: the intake stops before any turn.
    oneshot.intent(rid, oneshot.Intent(confirm=False, edit="더 짧게"))
    with patch.object(oneshot, "ask", lambda *a: pytest.fail("no intake turn for a kind this version lacks")):
        oneshot.intake(rid, "더 짧게")
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "kinds" and run["intent"]["kind"] == "cli" and run["state"] == "intake"
    oneshot.changed(rid, stopped=None, intent={**run["intent"], "unsupported": False})   # no marker: the kind decides
    with pytest.raises(HTTPException):
        oneshot.intent(rid, oneshot.Intent(confirm=True))
    assert oneshot.load(rid)["state"] == "intake"


def test_several_kinds_share_one_card_prefilled_only_where_their_profiles_agree(world):
    oneshot.PROFILES.mkdir(parents=True)
    for kind, saved in (("webapp", {"ui_language": "en", "license": "mit", "responsive": "desktop",
                                    "github_owner": "web-owner", "llm": "openai"}),
                        ("android", {"ui_language": "ko", "license": "mit", "device": "galaxy-s21",
                                     "github_owner": "android-owner", "llm": "anthropic"})):
        (oneshot.PROFILES / f"{kind}.json").write_text(json.dumps(saved), "utf-8")
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-intent", INTENT), {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["android", "webapp"], sentence="번역기"))["id"]
        oneshot.intake(rid)
    shown = oneshot.intent(rid, oneshot.Intent(confirm=True))
    assert shown["state"] == "environment" and not shown["stopped"]
    told = []
    # The model may not fill a field the kinds' saved answers disagree on, and neither does the signed-in account.
    proposal = {"llm": {"value": "anthropic", "why": "번역에 쓴다"}}
    with patch.object(oneshot, "ask", lambda store, role, system, text, *a: told.append(text) or (
            fenced("oneshot-profile", proposal), {}, False)), patch.object(oneshot, "gh_user", lambda: "signed-in-user"):
        oneshot.environment(rid)
    assert (oneshot.load(rid)["profile"]["github_owner"], oneshot.load(rid)["profile"]["llm"]) == ("", "")
    assert "responsive" in told[0] and "galaxy-s21" in told[0]   # both kinds' own fields, and the phones to pick from
    with patch.object(oneshot.oneshot_android, "status", lambda: {"missing": []}):
        shown = oneshot.view(oneshot.load(rid))
        assert {"device", "responsive"} <= set(shown["schema"]) and "toolchain" in shown
        p = shown["profile"]
        # One kind's own field keeps its saved answer; a shared one holds only where both agree.
        assert (p["device"], p["responsive"], p["license"], p["ui_language"]) == ("galaxy-s21", "desktop", "mit", "")
        assert any("ui_language" in e for e in shown["errors"])
        shown = oneshot.profile(rid, oneshot.Profile(values={"ui_language": "both", "docs_language": "ko",
                                                             "visibility": "private", "llm": "anthropic",
                                                             "github_owner": "someone"}, confirm=True))
    assert shown["state"] == "bootstrap"
    with patch.object(oneshot.oneshot_android, "status", lambda: {"missing": []}):
        run = finished(world, rid)
    assert run["committed"]
    webapp, android = (json.loads((oneshot.PROFILES / f"{k}.json").read_text("utf-8")) for k in ("webapp", "android"))
    assert webapp["ui_language"] == android["ui_language"] == "both"   # the shared answer, in each kind's profile
    assert "device" not in webapp and "responsive" not in android
    assert "local.properties" in (world["workspace"] / "budget-tracker" / ".gitignore").read_text("utf-8")


def test_a_saved_pc_app_bootstrap_resumes_on_no_other_host(world):
    rid = made(world, working=None, stopped={"reason": "github", "detail": "GitHub 문제", "state": "bootstrap"},
               intent={**INTENT, "name": "budget-tracker", "kind": "desktop", "kinds": ["desktop"]})
    with patch.object(sys, "platform", "linux"), \
            patch.object(oneshot, "launch", LAUNCH), \
            patch.object(oneshot, "start_worker", lambda *a, **k: pytest.fail("no step runs off Windows")), \
            pytest.raises(HTTPException, match="Windows 에서만"):
        oneshot.resume(rid, oneshot.Resume())
    assert oneshot.load(rid)["stopped"]["reason"] == "github"


def test_a_pc_app_intake_takes_no_turn_on_another_host(world):
    # Stopped before its first restatement: the owner's pick is the run's own `kinds`, with no `intent` yet.
    rid = made(world, state="intake", working=None, confirmed=False, identity=None, profile=None, intent=None,
               kinds=["desktop"], stopped={"reason": "restart", "detail": "서버가 다시 켜졌다", "state": "intake"})
    with patch.object(sys, "platform", "linux"), patch.object(oneshot, "launch", LAUNCH), \
            patch.object(oneshot, "start_worker", lambda *a, **k: pytest.fail("no intake turn off Windows")):
        with pytest.raises(HTTPException, match="Windows 에서만"):
            oneshot.resume(rid, oneshot.Resume())
        # A restatement saved on Windows: an edit would call the intake model again.
        oneshot.changed(rid, stopped=None, intent={**INTENT, "name": "budget-tracker", "kind": "desktop", "kinds": ["desktop"]})
        with pytest.raises(HTTPException, match="Windows 에서만"):
            oneshot.intent(rid, oneshot.Intent(confirm=False, edit="더 짧게"))
    assert oneshot.load(rid)["state"] == "intake" and not oneshot.load(rid)["working"]


def test_a_pc_app_card_names_its_window_and_keeps_it_in_its_own_profile(world):
    with patch.object(sys, "platform", "win32"), \
            patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-intent", INTENT), {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["desktop"], sentence="화면 번역기"))["id"]
        oneshot.intake(rid)
    with patch.object(sys, "platform", "linux"), pytest.raises(HTTPException, match="Windows 에서만"):
        oneshot.intent(rid, oneshot.Intent(confirm=True))   # a saved PC app restatement, now on another host
    assert oneshot.load(rid)["state"] == "intake"
    oneshot.intent(rid, oneshot.Intent(confirm=True))
    proposal = {"window": {"value": "800x600", "why": "작은 창"}}
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-profile", proposal), {}, False)), \
            patch.object(oneshot, "gh_user", lambda: "someone"):
        oneshot.environment(rid)   # an option outside the schema refuses the block
    assert oneshot.load(rid)["stopped"]["reason"] == "block"
    oneshot.changed(rid, stopped=None)
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-profile", {}), {}, False)), \
            patch.object(oneshot, "gh_user", lambda: "someone"):
        oneshot.environment(rid)
    shown = oneshot.view(oneshot.load(rid))
    assert shown["schema"]["window"]["options"] == list(oneshot_profile.WINDOWS)
    assert "responsive" not in shown["schema"] and "device" not in shown["schema"] and "toolchain" not in shown
    assert shown["profile"]["window"] == "1920x1080"
    assert oneshot.prefilled(["android", "desktop"])[0]["window"] == "1920x1080"
    # Built on this Windows PC, alone or among kinds: no other build host, even where another kind's card allows one.
    assert shown["schema"]["os_now"]["options"] == oneshot_profile.schema(["webapp", "desktop"])["os_now"]["options"] == ["windows"]
    assert "`os_now` 에 없는 선택지다: macos" in oneshot.profile(rid, oneshot.Profile(values={"os_now": "macos"}))["errors"]
    with patch.object(sys, "platform", "linux"):
        assert "PC 앱은 Windows 에서만 만든다" in oneshot.view(oneshot.load(rid))["errors"]
    assert "`window` 에 없는 선택지다: 800x600" in oneshot.profile(rid, oneshot.Profile(values={"window": "800x600",
                                                                                            "os_now": "windows"}))["errors"]
    with pytest.raises(HTTPException):
        oneshot.profile(rid, oneshot.Profile(values={"window": "800x600"}, confirm=True))
    values = {"window": "1440x900", "docs_language": "ko", "visibility": "private", "github_owner": "someone"}
    assert "window" not in "; ".join(oneshot.profile(rid, oneshot.Profile(values=values))["errors"])
    assert oneshot.profile(rid, oneshot.Profile(values=values, confirm=True))["state"] == "bootstrap"
    assert finished(world, rid)["committed"]
    saved = json.loads((oneshot.PROFILES / "desktop.json").read_text("utf-8"))
    assert saved["window"] == "1440x900" and "responsive" not in saved and "device" not in saved
    assert oneshot.prefilled(["android", "desktop"])[0]["window"] == "1440x900"


def test_an_intake_started_before_the_owner_picked_kinds_stops(world):
    rid = made(world, state="intake", working=None, confirmed=False, identity=None, profile=None, intent=None)
    oneshot.intake(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "kinds"


def test_an_android_app_confirms_its_card_into_the_bootstrap_with_its_own_ignores(world):
    """A manga screen translator for a Galaxy S21 was refused as `desktop`; `android` now runs past S1."""

    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-intent", INTENT), {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["android"], sentence="갤럭시 S21 에서 만화를 번역하는 앱"))["id"]
        oneshot.intake(rid)
    oneshot.intent(rid, oneshot.Intent(confirm=True))
    told = []
    with patch.object(oneshot, "ask", lambda store, role, system, text, *a: told.append(text) or (
            fenced("oneshot-profile", {"device": {"value": "galaxy-s21", "why": "S21 기준"}}), {}, False)):
        oneshot.environment(rid)
    assert "galaxy-s21" in told[0] and "responsive" not in told[0]
    with patch.object(oneshot.oneshot_android, "status", lambda: {"missing": ["JDK 17"]}):
        shown = oneshot.view(oneshot.load(rid))
        assert "device" in shown["schema"] and "responsive" not in shown["schema"]
        assert shown["profile"]["device"] == "galaxy-s21" and "toolchain" in shown
        with pytest.raises(HTTPException) as refused:   # no toolchain, no confirmed card
            oneshot.profile(rid, oneshot.Profile(values={"docs_language": "ko", "visibility": "private"}, confirm=True))
        assert "JDK 17" in refused.value.detail
        with pytest.raises(HTTPException):
            oneshot.profile(rid, oneshot.Profile(values={"responsive": "desktop"}))
    with patch.object(oneshot.oneshot_android, "status", lambda: {"missing": []}):
        shown = oneshot.profile(rid, oneshot.Profile(values={"docs_language": "ko", "visibility": "private"},
                                                     confirm=True))
    assert shown["state"] == "bootstrap" and shown["confirmed"] and shown["profile"]["device"] == "galaxy-s21"
    ignored = oneshot.planned(oneshot.load(rid))[".gitignore"].splitlines()
    assert "local.properties" in ignored and ".gradle/" in ignored   # this PC's SDK path never enters the repo


def test_a_card_an_earlier_version_stopped_at_its_kind_opens_again_for_the_owner(world):
    rid = made(world, state="environment", working=None, confirmed=False,
               intent={**INTENT, "name": "budget-tracker", "kind": "android"},
               stopped={"reason": "kind", "detail": "7b 가 들어오면 이어 간다", "state": "environment"})
    shown = oneshot.resume(rid, oneshot.Resume())
    assert shown["stopped"] is None and shown["state"] == "environment" and not shown.get("working")


def test_the_card_is_prefilled_from_the_kind_and_confirmed_only_without_errors(world):
    oneshot.PROFILES.mkdir(parents=True)
    # saved before the stack left the card: `styling` loads dropped
    (oneshot.PROFILES / "webapp.json").write_text(json.dumps({"styling": "css", "ui_language": "en",
                                                              "visibility": "public"}), "utf-8")
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-intent", INTENT), {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
        oneshot.intake(rid)
    oneshot.intent(rid, oneshot.Intent(confirm=True))
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-profile", {"llm": {"value": "anthropic",
                                                                                     "why": "요약"}}), {}, False)):
        oneshot.environment(rid)
    run = oneshot.load(rid)
    assert run["profile"]["ui_language"] == "en" and run["profile"]["llm"] == "anthropic"
    assert "styling" not in run["profile"]
    assert run["profile"]["github_owner"] == "someone"
    with pytest.raises(HTTPException):
        oneshot.profile(rid, oneshot.Profile(values={}, confirm=True))       # docs language empty
    with pytest.raises(HTTPException):
        oneshot.profile(rid, oneshot.Profile(values={"colour": "red"}))
    shown = oneshot.profile(rid, oneshot.Profile(values={"docs_language": "ko", "license": "mit"}, confirm=True))
    assert shown["state"] == "bootstrap" and shown["confirmed"]


def test_a_card_saved_before_a_field_was_dropped_shows_and_saves_without_it(world):
    rid = made(world, state="environment", working=None, confirmed=False,
               profile={**PROFILE, "budget_usd": 50, "budget_hours": 10})
    shown = oneshot.view(oneshot.load(rid))
    assert "budget_usd" not in shown["profile"] and shown["profile"]["github_owner"] == "someone"
    # What the screen sends back is the card it was shown, and it saves.
    with patch.object(oneshot, "launch", lambda rid, *a, **k: oneshot.save({**oneshot.load(rid), **k})):
        saved = oneshot.profile(rid, oneshot.Profile(values=shown["profile"], confirm=True))
    assert "budget_usd" not in saved["profile"] and saved["confirmed"]


# -- Bootstrap ---------------------------------------------------------------------------------

def finished(world, rid: str) -> dict:
    oneshot.bootstrap(rid)
    return json.loads(oneshot.file_of(rid).read_text(encoding="utf-8"))


def test_legacy_intake_reads_local_documents_only_on_owner_correction(world):
    source = world["tmp"] / "plan with spaces.md"
    rid = made(world, sentence=f'"{source}"', state="intake", working=None)
    assert oneshot.status(rid)["unread"]
    with pytest.raises(HTTPException):
        oneshot.intent(rid, oneshot.Intent(confirm=True))
    correction = oneshot.Intent(confirm=False, edit="Use my plan")
    with pytest.raises(HTTPException) as denied:
        oneshot.intent(rid, correction, SimpleNamespace(headers={"host": "mobile.wiki-agent.invalid"}))
    assert denied.value.status_code == 403
    oneshot.intent(rid, correction)
    with patch.object(oneshot, "ask", return_value=(fenced("oneshot-intent", INTENT), {}, False)) as ask:
        oneshot.intake(rid)
        assert not ask.called and oneshot.load(rid)["stopped"]["reason"] == "folder"
        source.write_text("plan contents", encoding="utf-8")
        oneshot.resume(rid, oneshot.Resume())
        oneshot.intake(rid)
        assert "plan contents" in ask.call_args.args[3] and "Use my plan" in ask.call_args.args[3]
        assert not oneshot.status(rid)["unread"]


def test_initial_documents_survive_handoff_and_discard(world, monkeypatch):
    from main import oneshot_discard as removal
    tmp = world["tmp"]
    for module, attr in [(oneshot, "RAW"), (loop, "REVIEW"), (removal.ui_improve, "RUNS"), (removal.ui_improve, "CARGO")]:
        monkeypatch.setattr(module, attr, tmp / attr)
    monkeypatch.setattr(removal.oneshot_logs, "root", lambda name: tmp / "logs" / name)
    monkeypatch.setattr(removal.credential_store, "names", lambda *a, **k: [])
    source = tmp / "FrameWeave Studio"
    docs = source / "docs"
    (docs / "more").mkdir(parents=True)
    readme = source / "README.md"
    readme.write_text("overall plan", encoding="utf-8")
    (docs / "more/01.md").write_text("nested requirement", encoding="utf-8")
    (docs / ".hidden.md").write_text("private note", encoding="utf-8")
    rid = made(world, sentence=f'"{readme}" and "{docs}"', kinds=["webapp"])
    with patch.object(oneshot, "turned", return_value=None) as turn:
        oneshot.intake(rid)
        readme.write_text("edited", encoding="utf-8")
        oneshot.environment(rid)
        run = finished(world, rid)
        oneshot_spec.talk("budget-tracker")
        assert [call.args[1] for call in turn.call_args_list] == ["intake", "profile", "spec"]
        for call in turn.call_args_list:
            text = call.args[3]
            assert "overall plan" in text and "nested requirement" in text and "private note" not in text
    repo = Path(run["identity"]["path"])
    spec = specs.load(repo.name, oneshot.BRANCH)
    spec["oneshot"]["slices"] = [{"id": "S1", "worktree": spec["worktree"]}]
    specs.save(spec)
    other = Path(spec["worktree"]).parent / "other"
    other.mkdir()
    with pytest.raises(HTTPException):
        removal.discard(rid, removal.Discard())
    other.rmdir()
    for key in [rid, "spec-budget-tracker", "spec-budget-tracker-S1", "spec-budget-tracker-other"]:
        oneshot.folder(key).mkdir(exist_ok=True)
    preview = removal.discard(rid, removal.Discard())
    request = removal.Discard(confirm=preview["confirm"], github=preview["github"])
    assert preview["github"] == "someone/budget-tracker"
    with pytest.raises(HTTPException):
        removal.discard(rid, removal.Discard(confirm=request.confirm))
    with patch.object(oneshot, "remote_id", return_value="replacement"), patch.object(oneshot, "gh") as gh:
        with pytest.raises(HTTPException):
            removal.discard(rid, request)
        gh.assert_not_called()
    with pytest.raises(HTTPException):
        removal.discard(rid, request)
    assert repo.exists() and oneshot.file_of(rid).exists()
    with patch.object(oneshot, "gh", return_value=SimpleNamespace(returncode=0)) as gh:
        real = removal.oneshot_kept.removed
        with patch.object(removal.oneshot_kept, "removed", lambda p: "locked" if p == repo else real(p)):
            with pytest.raises(HTTPException):
                removal.discard(rid, request)
        assert oneshot.listing()["runs"][0]["deleting"] and repo.exists()
        retry = removal.discard(rid, removal.Discard())
        assert not retry["github"] and removal.discard(rid, removal.Discard(confirm=retry["confirm"]))["ok"]
        assert gh.call_count == 1
        assert gh.call_args.args[0] == ["api", "--method", "DELETE", "repos/someone/budget-tracker"]
    assert not repo.exists() and not Path(spec["worktree"]).exists()
    assert not oneshot.file_of(rid).exists() and not specs.load(repo.name, oneshot.BRANCH)
    assert not (connect.RECORDS / "budget-tracker.json").exists()
    assert [p.name for p in oneshot.WORK.iterdir()] == ["spec-budget-tracker-other"]
    assert readme.read_text(encoding="utf-8") == "edited"


def test_discard_before_bootstrap_leaves_picked_folder_and_rejects_stale_confirmation(world):
    from main.oneshot_discard import Discard, discard
    picked = world["tmp"] / "picked"
    picked.mkdir()
    rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="app", path=str(picked)))["id"]
    with pytest.raises(HTTPException):
        discard(rid, Discard())
    oneshot.changed(rid, working=None)
    ticket = discard(rid, Discard())["confirm"]
    oneshot.changed(rid, sentence="updated")
    with pytest.raises(HTTPException):
        discard(rid, Discard(confirm=ticket))
    assert discard(rid, Discard(confirm=discard(rid, Discard())["confirm"]))["ok"]
    assert picked.exists() and not oneshot.file_of(rid).exists()


def test_bootstrap_makes_the_repository_the_spec_and_the_linked_worktree(world):
    rid = made(world)
    run = finished(world, rid)
    assert run["committed"] and run["spec"] == {"repo": "budget-tracker", "id": oneshot.BRANCH}
    repo = world["workspace"] / "budget-tracker"
    assert subprocess.run(["git", "branch", "--show-current"], cwd=repo, capture_output=True,
                          text=True).stdout.strip() == "main"
    assert oneshot.tracked(repo) == {".gitignore", "README.md", ".wiki/adapter.toml", ".gitattributes"}
    # Nothing stack-shaped before S2: the gate waits for the tests turn's command, the README for the stack.
    assert 'gate_cmd = ""' in (repo / ".wiki/adapter.toml").read_text(encoding="utf-8")
    assert "## Setup" not in (repo / "README.md").read_text(encoding="utf-8")
    assert "node_modules/" in (repo / ".gitignore").read_text(encoding="utf-8")
    spec = specs.load("budget-tracker", oneshot.BRANCH)
    assert spec["oneshot"]["run"] == rid and spec["workspace_mode"] == "worktree"
    assert Path(spec["worktree"]).is_dir() and spec["done"] == []
    assert json.loads((connect.RECORDS / "budget-tracker.json").read_text(encoding="utf-8"))["hash"]
    assert world["examined"] == [(repo, True)]   # connected as `[연결]` would, its tests run within the step
    assert json.loads((oneshot.PROFILES / "webapp.json").read_text(encoding="utf-8"))["github_owner"] == "someone"
    with pytest.raises(RuntimeError):
        oneshot.save(run)                                                    # never written again


@pytest.mark.parametrize("cut", oneshot.STEPS)
def test_a_cut_after_each_effect_resumes_without_repeating_it(world, cut):
    rid = made(world)
    real = oneshot.SUBSTEPS[cut]

    def effect_then_crash(run):
        real(run)
        raise RuntimeError("server stopped before the record")

    with patch.dict(oneshot.SUBSTEPS, {cut: effect_then_crash}):
        oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"] and cut not in oneshot.load(rid)["steps"]
    run = finished(world, rid)
    assert run["committed"]
    creates = [c for c in world["github"].calls if c[:2] == ["repo", "create"]]
    assert len(creates) == 1
    repo = world["workspace"] / "budget-tracker"
    assert subprocess.run(["git", "rev-list", "--count", "main"], cwd=repo, capture_output=True,
                          text=True).stdout.strip() == "1"
    assert len(list((specs.SPECS / "budget-tracker").glob("*.json"))) == 1


def test_the_card_shows_the_hub_move_and_its_confirm_carries_the_list_it_showed(world):
    """The machine's wiring is confirmed with the card, not on a later `[연결]` stop (owner, 2026-11-18)."""

    from main import wiring

    rid = made(world, state="environment", working=None, confirmed=False)
    move = {"needed": True, "refused": "", "lines": [{"file": "~/.codex/hooks.json", "change": "위키 훅을 이 허브로"}],
            "links": [], "trust": True, "digest": "shown", "checking": False}
    with patch.object(wiring, "hub_seen", lambda: dict(move)):
        assert oneshot.view(oneshot.load(rid))["hub"] == move, "카드에 바뀔 배선이 보인다"
        shown = oneshot.profile(rid, oneshot.Profile(values={}, confirm=True, wiring="shown"))
    assert shown["state"] == "bootstrap" and shown["wiring"] == "shown" and "hub" not in shown


def test_register_moves_exactly_the_wiring_the_card_confirmed(world):
    moved = []
    world["wiring"].update(needed=True, refused="", digest="shown")

    def move(confirmed, data=None, done=None):
        # Spent on disk before anything may be written: a process dying here resumes under no approval.
        assert oneshot.load(rid)["wiring"] == "", "승인은 쓰기 전에 이미 쓴 것으로 남는다"
        moved.append(confirmed)
        world["wiring"]["needed"] = False
        return {}

    rid = made(world, wiring="seen-before")   # the card showed another list: the machine changed since
    with patch.object(connect, "move", move):
        oneshot.bootstrap(rid)
        run = oneshot.load(rid)
        assert "다르다" in run["stopped"]["detail"] and "register" not in run["steps"] and moved == []
        oneshot.changed(rid, stopped=None, wiring="shown")
        oneshot.bootstrap(rid)
    assert moved == ["shown"] and "register" in oneshot.load(rid)["steps"]
    assert world["examined"] == [(world["workspace"] / "budget-tracker", True)], "옮긴 배선으로 시험한다"


def test_a_confirmed_move_that_cannot_be_written_stops_with_its_reason(world):
    world["wiring"].update(needed=True, refused="", digest="shown")
    rid = made(world, wiring="shown")
    with patch.object(connect, "move", side_effect=HTTPException(409, "확인한 뒤에 바뀔 줄이 달라졌다. 다시 확인한다")):
        oneshot.bootstrap(rid)
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "connect" and "달라졌다" in run["stopped"]["detail"]
    assert "register" not in run["steps"] and world["examined"] == []
    # A write that failed partway names it, and the records its cleanup could not clear.
    failed = OSError("디스크가 가득 찼다")
    failed.add_note("other-project 의 옛 배선 시험 결과를 지우지 못했다 — locked")
    oneshot.changed(rid, stopped=None)
    with patch.object(connect, "move", side_effect=failed):
        oneshot.bootstrap(rid)
    detail = oneshot.load(rid)["stopped"]["detail"]
    assert "가득 찼다" in detail and "other-project" in detail, "지우지 못한 기록도 멈춘 이유에 보인다"


def test_a_move_shutdown_refused_before_writing_stops_as_a_restart(world):
    """`[재개]` after the restart checks and moves again: the owner has nothing to confirm on `[연결]`."""

    world["wiring"].update(needed=True, refused="", digest="shown")
    rid = made(world, wiring="shown")
    stopping = threading.Event()

    def refused(confirmed, data=None, done=None):
        stopping.set()
        raise HTTPException(409, "서버가 꺼지는 중이라 배선을 쓰지 않는다")

    with patch.object(runtime, "stopping", stopping), patch.object(connect, "move", refused):
        oneshot.bootstrap(rid)
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "restart" and run["wiring"] == "shown", "승인은 그대로 남는다"
    assert "register" not in run["steps"] and world["examined"] == []


def test_a_move_cut_once_it_may_have_written_asks_the_owner_to_confirm_the_rest(world):
    """What landed is not knowable in every case (Codex may take a trust write and die before answering), so a cut
    move spends the card's approval whatever cut it: `[재개]` alone never writes what is left."""

    world["wiring"].update(needed=True, refused="", digest="shown")
    rid = made(world, wiring="shown")
    stopping = threading.Event()

    def cut(confirmed, data=None, done=None):
        done.append("~/.codex/hooks.json")
        stopping.set()
        raise RuntimeError("Codex 연결 종료: config/batchWrite")

    with patch.object(runtime, "stopping", stopping), patch.object(connect, "move", cut):
        oneshot.bootstrap(rid)
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "connect" and run["wiring"] == ""
    assert "멈췄다" in run["stopped"]["detail"] and "~/.codex/hooks.json" in run["stopped"]["detail"]
    moved = []
    oneshot.changed(rid, stopped=None)
    with patch.object(connect, "move", lambda *a, **k: moved.append(a)):
        oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "connect" and moved == []
    world["wiring"]["needed"] = False   # the owner confirmed the rest on `[연결]`
    oneshot.changed(rid, stopped=None)
    assert finished(world, rid)["committed"]


def test_wiring_to_confirm_stops_the_register_and_tests_cut_before_their_results_run_again(world):
    rid = made(world)
    world["wiring"]["needed"] = True
    oneshot.bootstrap(rid)
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "connect" and "register" not in run["steps"] and world["examined"] == []
    world["wiring"]["needed"] = False   # the owner confirmed the move on `[연결]`
    oneshot.changed(rid, stopped=None)
    # The real tests, dying before they keep a result as a server going down would: the step is not recorded.
    with patch.object(connect, "examine", EXAMINE), patch.object(connect, "hosts", lambda data: ["claude"]), \
         patch.object(connect, "probe", side_effect=RuntimeError("server stopped during the tests")):
        oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"] and "register" not in oneshot.load(rid)["steps"]
    # `[연결]`'s own tests still running: this step cannot wait on them, so it stops unrecorded too.
    oneshot.changed(rid, stopped=None)
    with patch.object(connect, "examine", EXAMINE), patch.object(connect, "_probing", {"budget-tracker"}):
        oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "connect" and "register" not in oneshot.load(rid)["steps"]
    oneshot.changed(rid, stopped=None)
    assert finished(world, rid)["committed"]
    assert world["examined"] == [(world["workspace"] / "budget-tracker", True)]


def test_wiring_that_cannot_be_checked_is_asked_again_and_never_read_as_a_move(world):
    rid = made(world)
    looks = []
    answers = iter([{"needed": True, "refused": "Codex 신뢰를 확인하지 못했다 — 시간 초과"}, {"needed": False, "refused": ""}])
    with patch.object(oneshot, "RECHECK", (0, 0, 0)), \
         patch.object(connect, "hub", lambda data=None: looks.append(1) or next(answers)):
        oneshot.bootstrap(rid)
    assert len(looks) == 2 and "register" in oneshot.load(rid)["steps"], "한 번 못 물은 것은 다시 묻고 지나간다"


def test_wiring_that_stays_unchecked_stops_with_the_reason_not_a_move(world):
    rid = made(world)
    world["wiring"].update(needed=True, refused="Codex 신뢰를 확인하지 못했다 — 시간 초과")
    with patch.object(oneshot, "RECHECK", (0, 0, 0)):
        oneshot.bootstrap(rid)
    stopped = oneshot.load(rid)["stopped"]
    assert stopped["reason"] == "connect" and "register" not in oneshot.load(rid)["steps"]
    assert "확인하지 못했다 — Codex 신뢰를 확인하지 못했다 — 시간 초과" in stopped["detail"]
    assert "바꿔야 한다" not in stopped["detail"], "확인 못 한 것을 옮길 것이라 하지 않는다"
    assert world["examined"] == []
    world["wiring"].update(needed=False, refused="")   # Codex answers again: `[재개]` alone carries on
    oneshot.changed(rid, stopped=None)
    assert finished(world, rid)["committed"]


def test_a_shutdown_during_an_unchecked_wiring_starts_no_further_check(world):
    rid = made(world)
    stopping, looks = threading.Event(), []
    check_started = []

    def refused(data=None):
        check_started.append(time.monotonic())
        looks.append(stopping.is_set())
        stopping.set()   # the server starts going down during the first check
        return {"needed": True, "refused": "Codex 신뢰를 확인하지 못했다 — 시간 초과"}

    with patch.object(runtime, "stopping", stopping), patch.object(oneshot, "RECHECK", (0, 5, 20)), \
         patch.object(connect, "hub", refused):
        oneshot.bootstrap(rid)
    assert looks == [False] and time.monotonic() - check_started[0] < 5, "꺼지는 서버는 더 묻지도 기다리지도 않는다"
    assert oneshot.load(rid)["stopped"]["reason"] == "restart" and "register" not in oneshot.load(rid)["steps"]


def test_a_shutdown_during_a_healthy_wiring_check_starts_no_tests(world):
    rid = made(world)
    stopping = threading.Event()

    def healthy(data=None):
        stopping.set()   # the server starts going down during the check, which then answers
        return {"needed": False, "refused": ""}

    with patch.object(runtime, "stopping", stopping), patch.object(connect, "hub", healthy):
        oneshot.bootstrap(rid)
    assert world["examined"] == [], "꺼지는 서버에서는 시험을 시작하지 않는다"
    assert oneshot.load(rid)["stopped"]["reason"] == "restart" and "register" not in oneshot.load(rid)["steps"]


def test_tests_a_shutdown_cut_leave_register_undone(world):
    """Shutdown kills the tests' Codex, and they keep `trust=False`: Register is not done, `[재개]` runs them again."""

    rid = made(world)
    stopping = threading.Event()

    def cut(path, then=None, wait=False):
        stopping.set()
        return True

    with patch.object(runtime, "stopping", stopping), patch.object(connect, "examine", cut):
        oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "restart" and "register" not in oneshot.load(rid)["steps"]


def test_an_unrecorded_same_name_remote_stops_and_is_adopted_only_on_request(world):
    rid = made(world, steps={s: 1 for s in ("recheck", "folder", "files", "commit", "register")})
    for s in ("folder", "files", "commit", "register"):
        oneshot.SUBSTEPS[s](oneshot.load(rid))
    world["github"].repos["someone/budget-tracker"] = "R_7"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(world["github"].bare)], check=True, capture_output=True)
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "github"
    oneshot.changed(rid, adopt=True, stopped=None)
    run = finished(world, rid)
    assert run["committed"] and run["github"]["node_id"] == "R_7"
    assert not any(c[:2] == ["repo", "create"] for c in world["github"].calls)


def test_a_spec_that_is_not_this_runs_stops_instead_of_being_overwritten(world):
    rid = made(world)
    specs.SPECS.joinpath("budget-tracker").mkdir(parents=True)
    foreign = {"id": oneshot.BRANCH, "repo": "budget-tracker", "history": [{"ts": 1, "state": "정리됨"}]}
    (specs.SPECS / "budget-tracker" / f"{oneshot.BRANCH}.json").write_text(json.dumps(foreign), encoding="utf-8")
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "folder"
    assert json.loads((specs.SPECS / "budget-tracker" / f"{oneshot.BRANCH}.json").read_text(encoding="utf-8")) == foreign


@pytest.mark.parametrize("steps, refused", [
    (("recheck", "folder", "files"), True),   # its README and adapter carry the old card's stack
    (("recheck", "folder"), True),            # cut while writing them, before `files` was recorded
    (("recheck",), False),                    # nothing written yet: the new bootstrap writes the new files
])
def test_a_version_2_run_whose_bootstrap_wrote_files_is_refused_on_resume(world, steps, refused):
    rid = made(world, version=2, steps={s: 1 for s in steps}, working=None,
               stopped={"reason": "restart", "detail": "", "ts": 0})
    for s in steps[1:]:
        oneshot.SUBSTEPS[s](oneshot.load(rid))
    if steps == ("recheck", "folder"):
        (world["workspace"] / "budget-tracker" / "README.md").write_text("# old\n\n## Setup\n", encoding="utf-8")
    if refused:
        with pytest.raises(HTTPException, match="새 실행"):
            oneshot.resume(rid, oneshot.Resume())
        assert oneshot.load(rid)["stopped"]
    else:
        assert oneshot.resume(rid, oneshot.Resume())["working"] == "bootstrap"
        wrote_then_stopped_and_resumed(rid)


def wrote_then_stopped_and_resumed(rid: str) -> None:
    """The bootstrap writes its files through `step`, the server stops, and the run resumes after them."""

    for s in ("folder", "files"):
        oneshot.step(rid, s, oneshot.SUBSTEPS[s])
    assert oneshot.load(rid)["version"] == oneshot.VERSION   # what it wrote is this version's
    oneshot.save({**oneshot.load(rid), "working": None, "stopped": {"reason": "restart", "detail": "", "ts": 0}})
    assert oneshot.resume(rid, oneshot.Resume())["working"] == "bootstrap"


def test_a_version_2_run_waiting_at_the_card_writes_this_versions_files_and_resumes_after_them(world):
    rid = made(world, version=2, state="environment", working=None, steps={"recheck": 1})
    assert oneshot.profile(rid, oneshot.Profile(values=dict(PROFILE), confirm=True))["state"] == "bootstrap"
    wrote_then_stopped_and_resumed(rid)


def test_a_file_someone_changed_is_never_overwritten(world):
    rid = made(world)
    repo = world["workspace"] / "budget-tracker"
    repo.mkdir()
    (repo / "README.md").write_text("mine", encoding="utf-8")
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "folder"
    assert (repo / "README.md").read_text(encoding="utf-8") == "mine"


def test_recover_stops_running_stages_with_restart(world):
    rid = made(world)
    oneshot.recover()
    assert oneshot.load(rid)["stopped"]["reason"] == "restart" and oneshot.load(rid)["working"] is None


def through(rid: str, last: str) -> None:
    for name in oneshot.STEPS[:oneshot.STEPS.index(last) + 1]:
        oneshot.step(rid, name, oneshot.SUBSTEPS[name])


def git_ok(where: Path, *args: str) -> bool:
    return subprocess.run(["git", *args], cwd=where, capture_output=True).returncode == 0


def test_a_file_changed_after_the_files_step_is_never_committed(world):
    rid = made(world)
    through(rid, "files")
    repo = world["workspace"] / "budget-tracker"
    (repo / "README.md").write_text("UNAPPROVED LOCAL EDIT", encoding="utf-8")
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "folder"
    assert not git_ok(repo, "rev-parse", "--verify", "main") and not world["github"].bare.exists()


def test_an_existing_main_with_the_same_names_but_other_content_is_not_adopted(world):
    rid = made(world)
    through(rid, "files")
    repo = world["workspace"] / "budget-tracker"
    (repo / "README.md").write_text("other", encoding="utf-8")
    for args in (["init", "-b", "main"], ["add", "-A"], ["-c", "user.name=x", "-c", "user.email=x@x", "commit", "-m", "x"]):
        assert git_ok(repo, *args)
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "folder" and not world["github"].bare.exists()


def test_an_origin_changed_after_its_step_is_never_pushed_to(world):
    rid = made(world)
    through(rid, "origin")
    repo, other = world["workspace"] / "budget-tracker", world["tmp"] / "other.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(other)], check=True, capture_output=True)
    assert git_ok(repo, "remote", "set-url", "origin", str(other))
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "github"
    assert not git_ok(other, "rev-parse", "--verify", "main")
    assert not git_ok(world["github"].bare, "rev-parse", "--verify", "main")


def test_a_separate_push_url_is_never_pushed_to(world):
    rid = made(world)
    through(rid, "origin")
    repo, other = world["workspace"] / "budget-tracker", world["tmp"] / "other.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(other)], check=True, capture_output=True)
    assert git_ok(repo, "remote", "set-url", "--push", "origin", str(other))
    oneshot.bootstrap(rid)
    assert oneshot.load(rid)["stopped"]["reason"] == "github"
    assert not git_ok(other, "rev-parse", "--verify", "main")
    assert not git_ok(world["github"].bare, "rev-parse", "--verify", "main")


@pytest.mark.parametrize("answer, adopted", [((1, "", "HTTP 403: cannot list commits"), False),
                                             ((0, '[{"sha": "abc"}]', ""), False),
                                             ((1, "", "gh: Git Repository is empty. (HTTP 409)"), True)])
def test_a_remote_is_adopted_only_when_github_shows_it_has_no_commits(world, answer, adopted):
    rid = made(world, adopt=True)
    through(rid, "register")
    world["github"].repos["someone/budget-tracker"] = "R_7"
    world["github"].commits = answer
    subprocess.run(["git", "init", "--bare", "-b", "main", str(world["github"].bare)], check=True, capture_output=True)
    oneshot.bootstrap(rid)
    run = json.loads(oneshot.file_of(rid).read_text(encoding="utf-8"))
    assert bool(run.get("committed")) == adopted
    assert git_ok(world["github"].bare, "rev-parse", "--verify", "main") == adopted


def test_one_worker_per_run_and_a_second_resume_is_refused(world):
    rid = made(world, working=None, stopped={"reason": "restart", "detail": "", "state": "bootstrap"})
    release = threading.Event()
    with patch.object(oneshot, "launch", LAUNCH), patch.object(oneshot, "bootstrap", lambda rid: release.wait(10)):
        try:
            oneshot.resume(rid, oneshot.Resume())
            for again in (lambda: oneshot.resume(rid, oneshot.Resume()), lambda: oneshot.launch(rid, "bootstrap")):
                with pytest.raises(HTTPException) as refused:
                    again()
                assert refused.value.status_code == 409
            assert len(oneshot.close_all(wait=False)) == 1
        finally:
            release.set()
            oneshot.close_all()


def test_spending_separates_missing_usage_cached_inputs_and_tool_starts():
    counts = {}
    for meta in ({"tool": "commandExecution"}, {"tool": "commandExecution", "item_id": "output"},
                 {"tool": "webSearch"}, {"tool": "tool_result"}, {"tool": "busy"}, {}, {"tool": "background"}):
        oneshot_profile.count_tool(counts, meta)
    original = oneshot.charged({}, "build", True, None, 1, meta={
        "tokens": {"in": 42, "out": 7, "cache_read": 37, "reasoning": 2}, "tool_counts": counts})
    next_turn = oneshot.charged(original, "build", True, None, 2, meta={"tokens": {"in": None}})
    assert original["usage"]["build"]["turns"] == 1
    assert next_turn["usage"]["build"] == {"turns": 2, "seconds": 3, "reported": 1,
        "input": 42, "output": 7, "cached": 37, "tools": 2, "searches": 1, "prompt_chars": 0}


def test_a_turn_cut_by_the_server_dying_is_charged_once_as_unknown(world):
    def dies(*a):
        raise SystemExit("the server went down inside the turn")

    with patch.object(oneshot, "ask", dies):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
        with pytest.raises(SystemExit):
            oneshot.intake(rid)
    with patch.object(oneshot_profile, "estimate", lambda role: 2.0):
        oneshot.recover()
        oneshot.recover()
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "restart" and run["inflight"] is None
    assert (run["spend"]["calls"], run["spend"]["unknown"], run["spend"]["usd"]) == (1, 1, 2.0)


def test_a_long_codex_turn_cut_by_a_restart_keeps_the_time_its_heartbeats_prove(world):
    now = time.time()
    rid = made(world, state="intake", inflight={"role": "intake", "codex": True, "sent": now - 4000, "seen": now - 400})
    oneshot.recover()
    spend = oneshot.load(rid)["spend"]
    assert spend["seconds"] >= 3600 and spend["calls"] == 1 and spend["unknown"] == 1 and spend["usd"] == 0


def test_a_running_turn_writes_heartbeats(world):
    rid = made(world, inflight={"role": "intake", "codex": False, "sent": 1.0})
    ended = threading.Event()
    with patch.object(oneshot, "HEARTBEAT", 0.05):
        beat = threading.Thread(target=oneshot.heartbeat, args=(oneshot.run_store(rid), ended))
        beat.start()
        try:
            until(lambda: "seen" in oneshot.load(rid)["inflight"])
        finally:
            ended.set()
            beat.join()
    assert oneshot.load(rid)["inflight"]["seen"] > 1.0


def test_a_model_call_shows_what_it_reads_and_how_much_it_wrote(world):
    rid = made(world, inflight={"role": "design", "codex": False, "sent": 1.0})
    def ev(kind, text, meta=None):
        return SimpleNamespace(kind=kind, text=text, meta=meta)

    class Chat:
        is_codex = False

        def __init__(self, *a, **k): pass

        def say(self, *a):
            yield ev("tool", "모델 용량 초과 — 60초 뒤 같은 요청을 다시 보낸다", {"tool": "busy"})
            until(lambda: "waiting" in oneshot.load(rid)["inflight"])
            seen.append(oneshot.load(rid)["inflight"])   # the host's wait is shown, and it is not movement
            yield ev("delta", "가나다")   # taken again: the answer streams with no tool first
            until(lambda: "wrote" in oneshot.load(rid)["inflight"])
            seen.append(oneshot.load(rid)["inflight"])
            yield ev("tool", "Read · docs/design/core.md\nmore", {"tool": "Read"})
            yield ev("tool", "the file's text", {"tool": "tool_result"})   # a result is not what it does
            until(lambda: "doing" in oneshot.load(rid)["inflight"])
            yield ev("done", "답", {})

        def close(self): pass

    seen = []
    with patch.object(oneshot, "HEARTBEAT", 0.05), patch.object(oneshot, "ChatSession", Chat):
        assert oneshot.ask(oneshot.run_store(rid), "design", "", "")[0] == "답"
    assert seen[0]["waiting"].startswith("모델 용량 초과") and "moved" not in seen[0]
    assert seen[1]["waiting"] == "" and seen[1]["wrote"] == 3 and seen[1]["moved"] > 1.0   # the wait no longer shown
    shown = oneshot.load(rid)["inflight"]
    assert shown["doing"] == "Read · docs/design/core.md" and shown["wrote"] == 3


def test_a_beat_woken_as_its_call_ended_leaves_the_next_calls_record_alone(world):
    rid = made(world, inflight={"role": "design", "codex": False, "sent": 2.0})   # the next call's

    class Ended:   # the wait timed out, then the call ended before the beat took the lock
        def wait(self, _):
            self.waits = getattr(self, "waits", 0) + 1
            return self.waits > 1

        def is_set(self):
            return True

    oneshot.heartbeat(oneshot.run_store(rid), Ended(), {"moved": 9.0, "doing": "Read · a.md", "wrote": 5})
    assert oneshot.load(rid)["inflight"] == {"role": "design", "codex": False, "sent": 2.0}


def test_a_launch_refused_at_shutdown_leaves_the_run_where_it_was(world):
    with patch.object(oneshot, "ask", lambda *a: (fenced("oneshot-intent", INTENT), {}, False)):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
        oneshot.intake(rid)
    with patch.object(oneshot, "launch", LAUNCH), patch.object(oneshot, "environment", lambda rid: None), \
         patch.object(oneshot, "intake", lambda rid, *a: None):
        runtime.stopping.set()
        try:
            for refused_call in (lambda: oneshot.intent(rid, oneshot.Intent(confirm=True)),
                                 lambda: oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부 둘"))):
                with pytest.raises(HTTPException) as refused:
                    refused_call()
                assert refused.value.status_code == 503
        finally:
            runtime.stopping.clear()
        run = oneshot.load(rid)
        assert run["state"] == "intake" and run["identity"] is None and run["intent"] and not run["working"]
        second = next(r for r in oneshot.runs() if r["id"] != rid)
        assert second["stopped"]["reason"] == "restart"
        oneshot.resume(second["id"], oneshot.Resume())
        assert oneshot.intent(rid, oneshot.Intent(confirm=True))["state"] == "environment"
        oneshot.close_all()


def test_a_failed_turn_keeps_the_cost_it_reported(world):
    def fails(*a):
        raise oneshot.Failed("provider error", {"cost_usd": 30.0})

    with patch.object(oneshot, "ask", fails), patch.object(oneshot_profile, "estimate", lambda role: 2.0):
        rid = oneshot.start(oneshot.Start(models=MODELS, kinds=["webapp"], sentence="가계부"))["id"]
        oneshot.intake(rid)
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "block" and run["spend"]["usd"] == 30.0 and run["spend"]["unknown"] == 0


def test_shutdown_starts_no_new_step_and_refuses_new_workers(world):
    rid = made(world)
    runtime.stopping.set()
    try:
        oneshot.bootstrap(rid)
        with patch.object(oneshot, "launch", LAUNCH), pytest.raises(HTTPException) as refused:
            oneshot.launch(rid, "bootstrap")
    finally:
        runtime.stopping.clear()
    run = oneshot.load(rid)
    assert run["stopped"]["reason"] == "restart" and run["steps"] == {} and refused.value.status_code == 503
    assert not (world["workspace"] / "budget-tracker").exists()


# -- The three models ---------------------------------------------------------------------

MODELS = {"spec": {"model": "opus", "effort": "high"}, "build": {"model": "sonnet", "effort": "medium"},
          "review": {"model": "codex:gpt-6.1-sol", "effort": "xhigh"}, "critic": {"model": "", "effort": ""},
          "evaluator": {"model": "", "effort": ""}}
REGISTERED = {"review": lambda: {"model": "codex:loop-default", "effort": "low"},
              "critic": lambda: {"model": "opus", "effort": "high"}}


def window(*a):
    raise AssertionError("a run that fixed its models never reads the window's `next` model")


def test_the_start_fixes_three_models_and_every_role_reads_its_own(world):
    with patch.object(oneshot, "launch", lambda *a, **f: None):
        rid = oneshot.start(oneshot.Start(kinds=["webapp"], sentence="가계부", models=MODELS))["id"]
    assert oneshot.load(rid)["models"] == MODELS
    store = oneshot.run_store(rid)
    with patch.dict(oneshot.ROLES, REGISTERED), patch("main.query.config", window):
        for role in ("intake", "profile", "spec", "design", "split", "frontend"):
            assert oneshot.role_config(role, store) == MODELS["spec"], role
        assert oneshot.role_config("build", store) == MODELS["build"]
        assert oneshot.role_config("review", store) == MODELS["review"]
        assert oneshot.role_config("critic", store) == {"model": "opus", "effort": "high"}   # not the owner's to pick
    sent = []

    class Chat:   # the real `ask`, on a session that answers at once
        is_codex = False

        def __init__(self, where, model="", effort="", **k):
            sent.append((model, effort))

        def say(self, text, halt, images):
            yield SimpleNamespace(kind="done", text=fenced("oneshot-intent", INTENT), meta={"cost_usd": 0.1})

        def close(self):
            pass

    with patch.object(oneshot, "ChatSession", Chat):
        oneshot.intake(rid)
    assert sent == [("opus", "high")] and oneshot.load(rid)["intent"]["name"] == "budget-tracker"


def test_explicit_cli_default_and_an_older_run_keeps_the_window(world):
    explicit = {"spec": {"model": "claude:default", "effort": ""}, "build": {"model": "claude:default", "effort": "max"},
             "review": {"model": "", "effort": ""}}
    with patch.object(oneshot, "launch", lambda *a, **f: None):
        rid = oneshot.start(oneshot.Start(kinds=["webapp"], sentence="가계부", models=explicit))["id"]
    # "The Review Loop's model" is named at the start, from the settings then: Codex's default, `high`.
    assert oneshot.load(rid)["models"]["review"] == {"model": "codex:gpt-6.1-sol", "effort": "high"}
    store = oneshot.run_store(rid)
    later = {"review_model": "opus", "review_effort": "low"}
    with patch.object(loop, "settings", lambda *a: {**loop.DEFAULTS, **later}), patch("main.query.config", window):
        assert oneshot.role_config("intake", store) == explicit["spec"]           # the CLI's default
        assert oneshot.role_config("build", store) == explicit["build"]
        assert oneshot.role_config("review", store) == {"model": "codex:gpt-6.1-sol", "effort": "high"}   # unmoved
    older = made(world)                                                                  # no `models`
    with patch("main.query.config", lambda cid: {"model": "next-model", "effort": "e"}):
        assert oneshot.role_config("intake", oneshot.run_store(older))["model"] == "next-model"
    # That setting is the window's own, changed in place: a turn reports what it ran with, not what it became.
    live = {"model": "sonnet", "effort": "low"}

    class Chat:
        is_codex = False

        def __init__(self, where, model="", effort="", **k):
            self.ran = (model, effort)

        def say(self, text, halt, images):
            live.update(model="opus", effort="high")   # the settings route, while the session answers
            yield SimpleNamespace(kind="done", text="x", meta={"model": "claude-sonnet-4-6"})

        def close(self):
            pass
    with patch("main.query.config", lambda cid: live), patch.object(oneshot, "ChatSession", Chat):
        _, meta, _ = oneshot.ask(oneshot.run_store(older), "design", "", "")
    assert meta["asked"] == {"model": "sonnet", "effort": "low"}


@pytest.mark.parametrize("role", [{"model": "", "effort": ""}, {"model": "opus; rm -rf", "effort": ""}, {"model": "opus", "effort": "HIGH!"},
                                  {"model": "opus", "effort": "banana"}, {"model": "codex:", "effort": ""},
                                  {"model": "codex:not-a-listed-model", "effort": "max"},
                                  {"model": "codex:gpt-other", "effort": "high"}])
def test_a_model_or_effort_the_cli_would_not_take_is_refused_before_the_run_exists(world, role):
    with pytest.raises(HTTPException) as refused:
        oneshot.start(oneshot.Start(kinds=["webapp"], sentence="가계부", models={**MODELS, "build": role}))
    assert refused.value.status_code == 400 and not list(oneshot.RUNS.glob("*.json"))


@pytest.mark.parametrize("role", [{"model": "opus[1m]", "effort": ""}, {"model": "codex:gpt-other", "effort": "low"},
                                  {"model": "claude:default", "effort": "max"}])
def test_a_listed_or_typed_model_and_its_own_effort_are_taken(world, role):
    with patch.object(oneshot, "launch", lambda *a, **f: None):
        rid = oneshot.start(oneshot.Start(kinds=["webapp"], sentence="가계부", models={**MODELS, "build": role}))["id"]
    assert oneshot.load(rid)["models"]["build"] == role


def test_a_handoff_still_owed_and_who_did_the_steps_go_on_into_the_spec(world):
    owed = {"ts": 1, "roles": ["build"], "stopped": {"reason": "block", "detail": "구독이 끝났다"}}
    did = {"intake": {"model": "opus", "effort": "high"}}
    finished(world, made(world, models=MODELS, switched=owed, answering=did))
    o = specs.load("budget-tracker", oneshot.BRANCH)["oneshot"]
    assert (o["switched"], o["answering"]) == (owed, did)


def test_a_resumed_bootstrap_carries_a_switch_saved_after_it_made_the_spec(world):
    run = finished(world, made(world, models=MODELS))
    other = {**MODELS, "build": {"model": "codex:gpt-6.2-sol", "effort": ""}}
    owed = {"ts": 1, "roles": ["build"], "stopped": None}
    oneshot.s_spec({**run, "models": other, "switched": owed})   # the step reruns: a stop left it unrecorded
    spec = specs.load("budget-tracker", oneshot.BRANCH)
    assert (spec["oneshot"]["models"], spec["oneshot"]["switched"]) == (other, owed)
    assert spec["cell"] == {**other["build"], "fast": False}


def test_the_spec_holds_the_runs_models_and_its_work_cell_never_moves(world):
    rid = made(world, models=MODELS)
    finished(world, rid)
    spec = specs.load("budget-tracker", oneshot.BRANCH)
    assert spec["oneshot"]["models"] == MODELS
    assert spec["cell"] == {**MODELS["build"], "fast": False} and spec["reviewer"] == MODELS["review"]
    made_with = []

    class Chat:
        is_codex, bypass, fast = False, True, False

        def __init__(self, path, model="", effort="", **k):
            made_with.append((model, effort))

        def reconfigure(self, model, effort):
            made_with.append((model, effort))

    with patch.object(work, "ChatSession", Chat), patch.dict(work._sessions, clear=True):
        work.session(Path(spec["worktree"]), "haiku", "low")       # the screen's toolbar, or a repair turn
    assert made_with == [("sonnet", "medium")]
    assert specs.load("budget-tracker", oneshot.BRANCH)["cell"] == {**MODELS["build"], "fast": False}


def test_a_legacy_empty_build_model_waits_for_an_explicit_worker(world):
    default = {**MODELS, "build": {"model": "", "effort": ""}}
    finished(world, made(world, models=default))
    spec = specs.load("budget-tracker", oneshot.BRANCH)
    screen = {"model": "codex:gpt-6.1-sol", "effort": "high", "fast": False}   # the work pane's pick, sent with `[시작]`
    assert loop.named(world["workspace"] / "budget-tracker", spec, screen)["cell"] == {"model": "", "effort": "", "fast": False}
    made_with = []

    class Chat:
        is_codex, bypass, fast = False, True, False

        def __init__(self, path, model="", effort="", **k):
            made_with.append((model, effort))

    with patch.object(work, "ChatSession", Chat), patch.dict(work._sessions, clear=True):
        with pytest.raises(ValueError, match="작업 모델"):
            work.session(Path(spec["worktree"]), "", "")
        assert not made_with
        work.session(Path(spec["worktree"]), "haiku", "low")
    assert made_with == [("haiku", "low")]
    assert specs.load("budget-tracker", oneshot.BRANCH)["cell"] == {"model": "haiku", "effort": "low", "fast": False}


def test_a_named_review_model_keeps_its_default_effort_after_the_pr(world, tmp_path):
    fixed = {**MODELS, "review": {"model": "opus", "effort": ""}}
    finished(world, made(world, models=fixed))
    spec = {**specs.load("budget-tracker", oneshot.BRANCH), "pr": {"number": 7, "head": "abc"}}
    made_with = []

    class Chat:
        is_codex = False

        def __init__(self, path, model="", effort="", **k):
            made_with.append((model, effort))

    with patch.object(loop, "ChatSession", Chat), patch.object(loop, "REVIEW", tmp_path / "review"), \
         patch.dict(loop._cells, clear=True), patch.object(loop, "settings", lambda *a: {**loop.DEFAULTS, "review_effort": "high"}):
        loop.cell(spec, tmp_path)
    assert made_with == [("opus", "")]   # the CLI's default, as before the PR — never the settings' `high`


def test_turns_run_isolated_in_a_folder_outside_the_hub_checkout(tmp_path):
    """Inside the hub a turn read its branch, commits and wiki as the product's own context."""

    rid, runs, outside = "0123456789abcdef", tmp_path / "hub" / "raw" / "oneshot", tmp_path / "data" / "oneshot"
    (runs / rid).mkdir(parents=True)
    (runs / rid / "kept.txt").write_text("kept", encoding="utf-8")
    opened = {}

    class Session:
        is_codex = False

        def __init__(self, repo, **options):
            opened.update(options, repo=Path(repo))

        def say(self, text, stopping, images):
            yield SimpleNamespace(kind="done", text="answer", meta={})

        def close(self):
            pass

    with patch.object(oneshot, "RUNS", runs), patch.object(oneshot, "WORK", outside), \
         patch.object(oneshot, "ChatSession", Session), \
         patch.object(oneshot, "load", lambda rid: {"models": {"spec": {"model": "m", "effort": "high"}}}):
        store = oneshot.run_store(rid)
        assert oneshot.ask(store, "intake", "system", "text")[0] == "answer"
        assert oneshot_spec.store("budget").folder == outside / "spec-budget"
    assert store.folder == outside / rid and (store.folder / "kept.txt").read_text(encoding="utf-8") == "kept"
    assert not (runs / rid).exists()   # an older run's folder moved, files and all
    assert opened["repo"] == store.folder and opened["isolated"] is True
    # A Codex turn keeps `app-server` and its read tools (`pr_diff`, `repo_*`); isolated Codex has none.
    with patch.object(oneshot, "RUNS", runs), patch.object(oneshot, "WORK", outside), \
         patch.object(oneshot, "ChatSession", Session), \
         patch.object(oneshot, "load", lambda rid: {"models": {"review": {"model": "codex:gpt", "effort": "high"}}}):
        oneshot.ask(oneshot.run_store(rid), "review", "system", "text")
    assert opened["model"] == "codex:gpt" and opened["isolated"] is False


def test_concurrent_first_uses_pick_the_same_moved_folder(tmp_path):
    """A caller whose move lost the race to another must not keep the folder that just moved away."""

    runs, outside, original = tmp_path / "hub" / "raw" / "oneshot", tmp_path / "data" / "oneshot", os.replace
    (runs / "spec-budget").mkdir(parents=True)
    second, moved, calls = threading.Event(), threading.Event(), []

    def slow(source, destination):
        calls.append(source)
        if len(calls) > 1:   # the loser renames only after the winner's move
            moved.wait(5)
            return original(source, destination)
        second.wait(5)
        time.sleep(0.3)   # the second caller reaches its own check meanwhile
        original(source, destination)
        moved.set()

    def use(n):
        if n:
            second.set()
        return oneshot.folder("spec-budget")

    with patch.object(oneshot, "RUNS", runs), patch.object(oneshot, "WORK", outside), \
         patch.object(oneshot.os, "replace", slow), ThreadPoolExecutor(max_workers=2) as pool:
        picked = set(pool.map(use, [0, 1]))
    assert picked == {outside / "spec-budget"} and not (runs / "spec-budget").exists()


def test_a_failed_move_keeps_the_old_folder_until_a_restart(tmp_path):
    """A store kept the old path after a refused move; a later move hid its new screenshots."""

    runs, outside, original = tmp_path / "hub" / "raw" / "oneshot", tmp_path / "data" / "oneshot", os.replace
    (runs / "spec-budget").mkdir(parents=True)
    refused = [True]

    def held(source, destination):
        if refused.pop() if refused else False:
            raise PermissionError("held open")
        return original(source, destination)

    with patch.object(oneshot, "RUNS", runs), patch.object(oneshot, "WORK", outside), \
         patch.object(oneshot.os, "replace", held), patch.object(oneshot, "_stay", set()):
        assert oneshot.folder("spec-budget") == runs / "spec-budget"
        assert oneshot.folder("spec-budget") == runs / "spec-budget"   # the handle closed; still the same folder
    with patch.object(oneshot, "RUNS", runs), patch.object(oneshot, "WORK", outside), \
         patch.object(oneshot, "_stay", set()):   # a restart moves it
        assert oneshot.folder("spec-budget") == outside / "spec-budget" and not (runs / "spec-budget").exists()
