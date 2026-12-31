"""oneshot step 3a: the spec conversation, the backend design checks, the R1 sheet and its decisions.

See `docs/plans/oneshot/3-spec-backend.md`. Model turns (`oneshot.ask`) are
stand-ins; Git runs in a temporary worktree.
"""

import hashlib
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import requirement_fidelity as fidelity
import owner_data
from main import handoff, oneshot, oneshot_owner_data, oneshot_profile, oneshot_sheet as sheet, oneshot_spec, oneshot_tell, specs
from oneshot_fixtures import o
from test_main import no_machine_settings  # noqa: F401 — the fixture is autouse

PROFILE = {"auth": "none", "visibility": "private", "docs_language": "ko"}
STACK = [{"part": p, "choice": c, "why": "주인이 골랐다", "status": "confirmed"} for p, c in (
    ("backend", "FastAPI (Python, uv)"), ("frontend", "Vite + React"), ("styling", "Tailwind"),
    ("data_store", "SQLite"), ("tests", "pytest"), ("deploy", "이 PC 에서만"))]
REQS = [{"id": "R1", "text": "지출을 적으면 이번 달 합계에 더해진다", "source": {"kind": "original", "locator": "주인의 문장"},
         "status": "confirmed", "postconditions": ["합계가 늘어난다"]},
        {"id": "R2", "text": "지난 달 지출을 고르면 그 달 목록이 보인다", "source": {"kind": "decision", "locator": "답 1"},
         "status": "confirmed", "postconditions": ["그 달 목록이 보인다"], "depends_on": ["R1"]}]
GLOSSARY = [{"term": "지출", "meaning": "돈을 쓴 한 건", "avoid": ["expense"]}]
DESIGN = {
    "oneshot-entities": [{"id": "E1", "name": "Spending", "fields": [{"name": "id", "type": "int", "key": True},
                                                                    {"name": "amount", "type": "int"}],
                          "depends_on": ["R1"]}],
    "oneshot-api": [{"id": "P1", "method": "POST", "path": "/spendings", "does": "지출 한 건을 적는다",
                     "request": {"amount": "int"}, "response": {"total": "int"}, "errors": ["422"],
                     "depends_on": ["R1", "E1"]},
                    {"id": "P2", "method": "GET", "path": "/spendings", "does": "고른 달의 지출 목록을 돌려준다",
                     "request": {}, "response": {"items": "list"}, "errors": [], "depends_on": ["R2", "E1", "A1"]}],
    "oneshot-flows": [{"id": "F1", "name": "지출 적기", "steps": [{"from": "사용자", "to": "서버", "say": "금액을 보낸다",
                                                              "api": "P1"}], "depends_on": ["P1"]}],
    "oneshot-assumptions": [{"id": "A1", "what": "달은 달력 기준으로 나눈다", "why": "주인이 월급날을 말하지 않았다",
                             "rejected": "월급날 기준", "depends_on": ["R2"]}],
    "oneshot-tests": [{"id": "T1", "execution": "full", "test_name": "test_spending_adds_to_the_total", "given": "빈 가계부",
                       "when": "지출 3000원을 적으면", "then": "합계가 3000원이다", "depends_on": ["R1", "P1"]},
                      {"id": "T2", "execution": "full", "test_name": "test_a_month_lists_its_spendings", "given": "두 달의 지출",
                       "when": "지난 달을 고르면", "then": "그 달 지출만 보인다", "depends_on": ["R2", "P2"]}],
    "oneshot-outside": [],
}


def fenced(name: str, value) -> str:
    return f"```{name}\n{json.dumps(value, ensure_ascii=False)}\n```\n"


def answer(design=DESIGN, extra: str = "") -> str:
    return "설계했다.\n\n" + "".join(fenced(k, v) for k, v in design.items()) + extra


@contextmanager
def owner_profile(tmp_path):
    """Watch disposable folders and close any watch left by a stand-in turn."""
    appdata = [tmp_path / "profile" / "AppData" / name for name in ("Roaming", "Local")]
    for base in appdata:
        base.mkdir(parents=True)
    with patch.object(owner_data, "bases", lambda: appdata):
        try:
            yield
        finally:
            oneshot_owner_data.cleared("budget")


@pytest.fixture
def world(tmp_path, oneshot_base):
    with budget_world(tmp_path, oneshot_base) as tree:
        yield tree


@contextmanager
def budget_world(tmp_path, oneshot_base):
    base, identity = oneshot_base
    tree = shutil.copytree(base, tmp_path / "tree")
    with patch.dict(os.environ, identity):
        specs.save({"id": oneshot.BRANCH, "repo": "budget", "rev": 1, "goal": "가계부", "out": [], "done": [],
                    "state": "작업 중", "worktree": str(tree), "history": [{"ts": 1, "state": "작업 중"}],
                    "oneshot": {"version": oneshot.VERSION, "run": "0123456789abcdef", "stage": "spec", "spend": oneshot.ledger(None),
                                "sentence": "가계부 만들어줘", "intent": {"restated": "가계부를 만든다.", "kind": "webapp"},
                                "profile": PROFILE}})
        with patch.object(oneshot, "RUNS", tmp_path / "oneshot"), patch.object(oneshot, "WORK", None), \
             patch.object(oneshot, "codex_role", lambda role="", store=None: False), \
             patch("main.oneshot_build.begin", lambda repo: None), \
             patch("main.oneshot_confirm.schedule_polish", lambda *a, **k: None), \
             patch("main.oneshot_proposal_card.schedule_polish", lambda *a, **k: None), \
             patch.object(oneshot_spec, "start", lambda repo, work, *a, **f: oneshot_spec.store(repo).put(
                 **f, working=work, stopped=None)), owner_profile(tmp_path):
            yield tree


def test_sheet_accepts_optional_invariants_and_realization_flexible_and_blocks_shrinking():
    assert "invariants" not in sheet.parsed(DESIGN)["tests"][0]
    fields = {"invariants": ["  latency <= 80 ms ", "CPU only"], "realization_flexible": [" source file "]}
    first, second = DESIGN["oneshot-tests"]
    source = {**DESIGN, "oneshot-tests": [{**first, **fields}, second]}
    design = sheet.parsed(source)
    test = design["tests"][0]
    assert test["invariants"] == ["latency <= 80 ms", "CPU only"]
    assert test["realization_flexible"] == ["source file"]
    for key, limit in (("invariants", 10), ("realization_flexible", 8)):
        for invalid in (None, "", [], [" "], ["x" * 201], ["x"] * (limit + 1), [0]):
            with pytest.raises(ValueError, match=key):
                sheet.parsed({**source, "oneshot-tests": [{**first, key: invalid}, second]})
    o = {"design": design, "tell_pending": [{"auto_approved": True, "text": "T1 remove latency <= 80 ms"}]}
    current = {"oneshot": o, "requirements": REQS}
    changed = {"oneshot-tests": [{**test, "invariants": ["latency <= 200 ms", "CPU only"]}]}
    for update in (changed, {"oneshot-tests": [first]}, {"oneshot-removed": ["T1"]}):
        with pytest.raises(fidelity.UnauthorizedRequirementsError) as refusal:
            oneshot_tell.by_change(current, update, "webapp")
        assert "latency <= 80 ms" in refusal.value.items[0]["lost_postconditions"]
    flexible = {"oneshot-tests": [{**test, "realization_flexible": ["new model revision"]}]}
    assert oneshot_tell.by_change(current, flexible, "webapp")["oneshot-tests"][0]["invariants"] == test["invariants"]
    o["confirmed_req_edits"] = ["T1"]
    assert oneshot_tell.by_change(current, changed, "webapp")["oneshot-tests"][0] == changed["oneshot-tests"][0]


def test_view_projects_lanes_without_changing_the_record_or_r2_mocks(world):
    lane = {"id": "S1", "title": "첫 조각", "walking_skeleton": True, "depends_on": [], "modules": ["accounts"],
            "requirements": ["R1"], "verify": {"smoke": [], "measure": []}, "tests": ["test_total"],
            "contract": ["total.py"], "status": "merged", "stage": "review", "working": None, "stopped": None,
            "superseded_by": "S2", "resume_slice": "S2", "slice": "S1", "revision": 3,
            "pr": {"number": 12, "url": "https://example.test/12"}, "review": {"verdict": "approve"}}
    history = [{"details": "large" * 5000}]
    raw = {**lane, "measures": history, "pins": history, "told": history, "pr": {**lane["pr"], "log": history},
           "review": {**lane["review"], "findings": history}}
    front = {"ui_improve": {"run_id": "abc"}, "screens": [], "mocks": {"S1": "<html>내용</html>"},
             "tokens": {"palettes": [{"id": "C1"}]}}
    oneshot_spec.saved("budget", oneshot={"slices": [raw], "fixes": [{**raw, "id": "F1"}],
                                          "stage": "critique", "measures": history, "front": front})
    path = specs.file_of("budget", oneshot.BRANCH)
    before = path.read_bytes()
    spec = oneshot_spec.raw("budget")
    projected = oneshot_spec._view(spec)["oneshot"]
    assert projected["slices"] == [lane] and projected["fixes"] == [{**lane, "id": "F1"}]
    assert "measures" not in projected and projected["front"] == {"tokens": front["tokens"]}
    assert spec == json.loads(before) and path.read_bytes() == before
    r2 = {**spec, "oneshot": {**spec["oneshot"], "stage": "r2"}}
    assert oneshot_spec._view(r2)["oneshot"]["front"] == front


def test_spec_get_only_sends_a_new_body_when_the_projected_view_changes(world):
    app = FastAPI()
    app.include_router(oneshot_spec.router)
    url = "/api/oneshot/spec/budget"
    path = specs.file_of("budget", oneshot.BRANCH)
    before = path.read_bytes()
    with TestClient(app) as client:
        first = client.get(url)
        assert first.status_code == 200 and first.json() == oneshot_spec.status("budget")
        tag = first.headers["etag"]
        assert tag == f'"{hashlib.sha256(first.content).hexdigest()[:24]}"'
        assert first.headers["cache-control"] == "no-cache"
        headers = {"If-None-Match": tag}
        same = client.get(url, headers=headers)
        assert same.status_code == 304 and same.content == b""
        assert same.headers["etag"] == tag and same.headers["cache-control"] == "no-cache"
        assert path.read_bytes() == before
        oneshot_spec.saved("budget", oneshot={"sentence": "지출을 기록한다"})
        changed = client.get(url, headers=headers)
        assert changed.status_code == 200 and changed.headers["etag"] != tag
        assert changed.json()["oneshot"]["sentence"] == "지출을 기록한다"


def test_heartbeat_does_not_invalidate_the_spec_etag_but_new_work_does(world):
    app = FastAPI()
    app.include_router(oneshot_spec.router)
    url = "/api/oneshot/spec/budget"
    turn = {"role": "build-front", "turn": "turn-1", "sent": 1, "doing": "gate"}
    oneshot_spec.saved("budget", oneshot={"stage": "build-front", "working": "build-front",
                                         "inflight": {**turn, "seen": 2}})
    with TestClient(app) as client:
        first = client.get(url)
        assert first.status_code == 200 and first.json()["oneshot"]["inflight"] == turn
        headers = {"If-None-Match": first.headers["etag"]}
        oneshot_spec.saved("budget", oneshot={"inflight": {**turn, "seen": 32}})
        same = client.get(url, headers=headers)
        assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == first.headers["etag"]
        assert oneshot_spec.status("budget")["oneshot"]["inflight"] == turn
        assert o()["inflight"] == {**turn, "seen": 32}
        oneshot_spec.saved("budget", oneshot={"inflight": {**turn, "seen": 33, "doing": "capture"}})
        changed = client.get(url, headers=headers)
        assert changed.status_code == 200 and changed.headers["etag"] != first.headers["etag"]
        assert changed.json()["oneshot"]["inflight"]["doing"] == "capture" and o()["inflight"]["seen"] == 33


def screen_history(world):
    at_r1(world)
    record = oneshot_spec.raw("budget")
    design = record["oneshot"]["design"]
    design["api"][0]["does"] = "a" * 49000
    design["outside"] = [{"id": "X1", "target": "reports", "does": "send", "failure": "retry", "needs": []}]
    record["oneshot"].update(stage="build-front", working="build-front", built_head="a" * 40,
                             told=[{"text": "x" * 130000}], retold=[{"text": "kept", "ts": 1}],
                             front={"ui_improve": {"run_id": "abc", "artifacts": ["x" * 116000]},
                                    "tokens": {"palettes": [{"id": "C1"}], "spacing": [8]}},
                             measures=[{"n": 1, "status": "passed", "report": "x" * 370000,
                                        "comment_error": "posting failed"}])
    specs.save(record)
    return oneshot_spec.raw("budget")


def test_build_front_screen_summary_preserves_the_last_comment_error_and_owner_history(world):
    record = screen_history(world)
    path = specs.file_of("budget", oneshot.BRANCH)
    disk = path.read_bytes()
    with patch.object(sheet, "sheet", side_effect=AssertionError("R1 sheet during build")):
        result = oneshot_spec._view(record)
    projected = result["oneshot"]
    assert "told" not in projected and projected["retold"] == [{"text": "kept", "ts": 1}]
    assert projected["front"] == {"tokens": {"palettes": [{"id": "C1"}]}}
    assert projected["design"] == {"outside": record["oneshot"]["design"]["outside"]}
    assert not {"sheet", "items", "brief"}.intersection(result)
    assert result["measure"]["runs"] == [{"comment_error": "posting failed"}]
    assert len(json.dumps(result, ensure_ascii=False).encode()) < len(disk) // 10
    assert record == json.loads(disk) and path.read_bytes() == disk
    record["oneshot"]["measures"].append({"n": 2, "status": "passed"})
    assert oneshot_spec._view(record)["measure"]["runs"] == []


def test_a_late_secret_still_has_the_r1_source_without_the_sheet(world):
    at_r1(world)
    record = oneshot_spec.raw("budget")
    record["oneshot"]["design"]["outside"] = [
        {"id": "X1", "target": "reports", "does": "send", "failure": "retry", "depends_on": ["R1"],
         "needs": [{"id": "N1", "kind": "secret", "what": "인증 키", "env": "ONESHOT_VIEW_TEST_KEY"}]}]
    approval = oneshot_spec.view(record)
    assert approval["sheet"] and approval["items"]
    record["oneshot"]["stage"] = "build-front"
    later = oneshot_spec.view(record)
    assert "sheet" not in later and "items" not in later
    assert later["brief"] == {"source": approval["brief"]["source"]}


def replies(*texts):
    queue = list(texts)
    return patch.object(oneshot, "ask", lambda *a: (queue.pop(0), {"cost_usd": 0.1}, False))


def on_sheet(**fields) -> oneshot_spec.Decisions:
    """An R1 submission made on the gate as it stands, carrying that gate's `source`. The slice-merge
    authorization is part of every submission; a test that does not name it takes the human merge path."""

    fields.setdefault("slice_merge", False)
    return oneshot_spec.Decisions(source=oneshot_spec.view(oneshot_spec.spec_of("budget"))["brief"]["source"], **fields)


BUNDLES = {"questions": [{"question": "어느 묶음으로 만들까요?", "options": [{"label": "FastAPI + React"}, {"label": "Django"}]}]}


def asked_stack() -> None:
    """The stack offered as a question and the owner's answer to it: the next turn may confirm it."""

    oneshot_spec.saved("budget", oneshot={"stack": [{**s, "status": "assumed"} for s in STACK], "talk": [
        {"role": "agent", "text": "묶음을 고르세요.", "choices": BUNDLES, "ts": 1}, {"role": "owner", "text": "FastAPI + React", "ts": 2}]})


# -- S2 -------------------------------------------------------------------------------

def test_the_conversation_ends_only_when_nothing_is_undecided_and_every_original_has_a_scenario(world):
    undecided = [{**REQS[0], "postconditions": []}, {**REQS[1], "status": "undecided"}]
    ask = {"questions": [{"question": "지난 달도 보나요?", "options": [{"label": "예"}, {"label": "아니요"}]}]}
    with replies(fenced("oneshot-spec", {"requirements": undecided, "glossary": GLOSSARY}) + fenced("choices", ask)):
        oneshot_spec.talk("budget")
    assert o()["stage"] == "spec" and "R2" in o()["open"] and o()["talk"][-1]["choices"] == ask
    bare = [{**REQS[0], "postconditions": []}]
    with replies(fenced("oneshot-spec", {"requirements": bare, "glossary": GLOSSARY})):
        oneshot_spec.talk("budget")
    assert o()["stage"] == "spec" and "시나리오가 없는" in o()["open"]
    # every requirement settled, but a stack part the owner never confirmed keeps the conversation open
    assumed = [{**STACK[0], "status": "assumed"}, *STACK[1:5]]
    asked_stack()
    with replies(fenced("oneshot-spec", {"stack": assumed, "requirements": REQS, "glossary": GLOSSARY})):
        oneshot_spec.talk("budget")
    assert o()["stage"] == "spec" and o()["open"].endswith("backend, deploy")
    asked_stack()
    with replies(fenced("oneshot-spec", {"stack": STACK, "requirements": REQS, "glossary": GLOSSARY})):
        oneshot_spec.talk("budget")
    assert o()["stage"] == "design" and o()["working"] == "design" and o()["stack"] == STACK
    assert specs.load("budget", oneshot.BRANCH)["requirements"][0]["id"] == "R1"


def test_a_version_2_run_past_s2_is_refused_and_one_still_in_s2_carries_on(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={
        "version": 2, "glossary": GLOSSARY, "design": sheet.parsed(DESIGN), "stage": "r1", "working": None,
        "r1": {"round": 1, "decisions": {}, "marks": {}, "warnings": []}})   # its stack is the old card's
    every = {i: {"approve": True} for i in sheet.decidable(o()["design"], REQS)}
    with pytest.raises(HTTPException, match="새 실행"):
        oneshot_spec.decide("budget", on_sheet(decisions=every))
    assert o()["stage"] == "r1"
    oneshot_spec.saved("budget", oneshot={"stage": "spec"})
    oneshot_spec.supported(o())   # S2 asks for the stack under the new prompt
    asked_stack()
    with replies(fenced("oneshot-spec", {"stack": STACK, "requirements": REQS, "glossary": GLOSSARY})):
        oneshot_spec.talk("budget")
    # leaving S2 with the stack in this spec makes it version 3's: what comes next is not refused
    assert o()["stage"] == "design" and o()["version"] == 3
    oneshot_spec.supported(o())


def test_a_stack_confirmed_before_the_owner_answered_is_sent_back(world):
    early = fenced("oneshot-spec", {"stack": STACK, "requirements": REQS, "glossary": GLOSSARY})
    with replies(early, early):   # the first turn: nothing asked, nothing answered
        oneshot_spec.talk("budget")
    assert o()["stage"] == "spec" and "주인이 답하기 전에" in o()["stopped"]["detail"] and not o().get("stack")
    # an answer to a question that came before any stack was offered confirms nothing either
    oneshot_spec.saved("budget", oneshot={"stopped": None, "talk": [
        {"role": "agent", "text": "지난 달도 보나요?", "choices": BUNDLES, "ts": 1}, {"role": "owner", "text": "예", "ts": 2}]})
    with replies(early, early):
        oneshot_spec.talk("budget")
    assert "backend" in o()["stopped"]["detail"] and o()["stage"] == "spec"
    # once confirmed, the same choice stays confirmed without a new answer
    asked_stack()
    with replies(fenced("oneshot-spec", {"stack": STACK, "requirements": [{**REQS[0]}, {**REQS[1], "status": "undecided"}],
                                         "glossary": GLOSSARY}), early):
        oneshot_spec.talk("budget")
        oneshot_spec.talk("budget")   # the last turn is the agent's now: no answer stands behind this one
    assert o()["stage"] == "design"


def test_several_kinds_talk_on_one_stack_and_go_on_to_the_core_design(world):
    oneshot_spec.saved("budget", oneshot={"intent": {"restated": "번역기", "kind": "android", "kinds": ["android", "webapp"]}})
    shared = [{"part": p, "choice": c, "why": "주인이 골랐다", "status": "confirmed"} for p, c in (
        ("core", "Rust"), ("data_store", "SQLite"), ("tests", "cargo test"), ("android.ui", "Tauri 2"),
        ("android.build", "Gradle"), ("webapp.backend", "Axum"), ("webapp.frontend", "Svelte"),
        ("webapp.styling", "CSS"), ("webapp.deploy", "로컬만"))]
    spec = specs.load("budget", oneshot.BRANCH)
    for bad, said in (([{**STACK[0]}], "`part`"),   # a single kind's part name is not this run's
                      ([*shared, shared[0]], "둘 이상")):
        with pytest.raises(ValueError, match=said):
            oneshot_spec.spec_turn(fenced("oneshot-spec", {"stack": bad, "requirements": REQS, "glossary": GLOSSARY}), spec)
    for kinds in (["desktop"], []):   # a requirement names only kinds the owner picked, and at least one
        with pytest.raises(ValueError, match="`kinds`"):
            oneshot_spec.spec_turn(fenced("oneshot-spec", {"requirements": [{**REQS[0], "kinds": kinds}, REQS[1]],
                                                           "glossary": GLOSSARY}), spec)
    scoped = [{**REQS[0], "kinds": ["android"]}, REQS[1]]
    heard = []
    asked_stack()
    oneshot_spec.saved("budget", oneshot={"stack": [{**s, "status": "assumed"} for s in shared]})
    handed = []
    with patch.object(oneshot, "ask", lambda store, role, system, *a: heard.append(system) or (
            fenced("oneshot-spec", {"stack": shared, "requirements": scoped, "glossary": GLOSSARY}), {}, False)), \
            patch.object(oneshot_spec, "handoff", lambda *a, **k: handed.append((a, k))):
        oneshot_spec.talk("budget")
    assert "several kinds at once" in heard[0]
    assert specs.load("budget", oneshot.BRANCH)["requirements"][0]["kinds"] == ["android"]
    # Settled, it goes on to the one core design, as a run of one kind does.
    assert handed == [(("budget", "design"), {"stage": "design"})] and not o().get("stopped")


def pdf(text: str) -> bytes:
    """A one-page PDF whose text layer holds `text`, or none when `text` is empty (a scan)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_files_the_owner_names_are_read_by_the_server_and_reach_the_turn(world, tmp_path):
    # ad-video-maker 2026-12-06: the owner named a PDF on their PC; the Gemini spec turn could not open it
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "타우리 버전 비교.pdf").write_bytes(pdf("Tauri 3 keeps the WebView"))
    (downloads / "scan.pdf").write_bytes(pdf(""))
    (downloads / "notes.md").write_text("의존성 목록", encoding="utf-8")
    (downloads / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    said = (f'평가해줘 "{downloads / "타우리 버전 비교.pdf"}" 그리고 {downloads / "notes.md"}, {downloads / "screen.png"} '
            f'{downloads / "scan.pdf"} {downloads / "gone.txt"}')
    oneshot_spec.say("budget", oneshot_spec.Say(text=said))
    files = o()["talk"][-1]["files"]
    assert [f.get("kind") or "error" for f in files] == ["text", "text", "image", "error", "error"]
    assert "스캔본" in files[3]["error"] and "파일이 없다" in files[4]["error"]
    heard = []
    with patch.object(oneshot, "ask", lambda store, role, system, text, where=None, images=(), *a, **k: heard.append(
            (text, images)) or (fenced("oneshot-spec", {"requirements": REQS, "glossary": GLOSSARY}), {}, False)), \
            patch.object(oneshot_spec, "handoff", lambda *a, **k: None):
        oneshot_spec.talk("budget")
    text, images = heard[0]
    assert "Tauri 3 keeps the WebView" in text and "의존성 목록" in text and "스캔본" in text
    assert len(images) == 1 and Path(images[0]).read_bytes().startswith(b"\x89PNG")


def test_a_quoted_path_is_read_whole_and_an_unreadable_file_is_named_not_raised(tmp_path):
    from main import oneshot_owner_files as owner_files
    (tmp_path / "Owner's plan.txt").write_text("requested plan", encoding="utf-8")
    (tmp_path / "draft.md.final.txt").write_text("requested final", encoding="utf-8")
    (tmp_path / "draft.md").write_text("wrong earlier draft", encoding="utf-8")
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4\ntruncated")
    (tmp_path / "screen.gif").write_bytes(b"GIF89a")
    run = tmp_path / "run"
    said = " ".join(f'"{tmp_path / n}"' for n in ("Owner's plan.txt", "draft.md.final.txt", "broken.pdf", "screen.gif"))
    files = owner_files.named(said, run)
    assert [f.get("kind") or "error" for f in files] == ["text", "text", "error", "error"]
    text, images = owner_files.section([{"files": files}], run)
    assert "requested plan" in text and "requested final" in text and "wrong earlier draft" not in text
    assert "읽을 수 있는 종류가 아니다" in files[3]["error"] and images == ()
    # Unquoted, a refused kind ends its own path and leaves the next one whole.
    (tmp_path / "notes.txt").write_text("required document text", encoding="utf-8")
    files = owner_files.named(f'{tmp_path / "screen.gif"}, {tmp_path / "notes.txt"}', run)
    assert [f.get("kind") or "error" for f in files] == ["error", "text"]
    assert "required document text" in owner_files.section([{"files": files}], run)[0]


def test_a_requirement_the_owner_keeps_beyond_the_kind_stops_the_run_for_good(world):
    beyond = {"requirement": "R1", "reason": "웹앱은 다른 앱 화면 위에 그릴 수 없다"}
    for bad, said in (({**beyond, "requirement": "R9"}, "`kinds_mismatch`"), ({**beyond, "reason": " "}, "`kinds_mismatch`")):
        with pytest.raises(ValueError, match=said):
            oneshot_spec.spec_turn(fenced("oneshot-spec", {"requirements": REQS, "glossary": GLOSSARY, "kinds_mismatch": bad}),
                                   specs.load("budget", oneshot.BRANCH))
    with pytest.raises(ValueError, match="묻지 않는다"):   # the stopping turn asks nothing
        oneshot_spec.spec_turn(fenced("oneshot-spec", {"requirements": REQS, "glossary": GLOSSARY, "kinds_mismatch": beyond})
                               + fenced("choices", BUNDLES), specs.load("budget", oneshot.BRANCH))
    writes = []
    real = oneshot_spec.saved
    with replies(fenced("oneshot-spec", {"requirements": REQS, "glossary": GLOSSARY, "kinds_mismatch": beyond})), \
         patch.object(oneshot_spec, "saved", lambda repo, **f: writes.append(f) or real(repo, **f)):
        oneshot_spec.talk("budget")
    # The stop lands with the conversation in one write: no record in between leaves S2 open.
    assert [w["oneshot"].get("stopped", {}).get("reason") for w in writes if "mismatch" in w.get("oneshot", {})] == ["rekind"]
    assert o()["stopped"]["reason"] == "rekind" and "R1" in o()["stopped"]["detail"] and o()["stage"] == "spec"
    assert o()["mismatch"] == beyond and not o().get("working")
    with pytest.raises(HTTPException) as refused:
        oneshot_spec.resume("budget")
    assert refused.value.status_code == 409 and o()["stopped"]["reason"] == "rekind"


@pytest.mark.parametrize("stack, said", [
    ({"backend": "FastAPI"}, "목록"),
    ([{**STACK[0], "part": "database"}], "`part`"),
    ([STACK[0], STACK[0]], "둘 이상"),
    ([{**STACK[0], "choice": " "}], "`choice`"),
    ([{**STACK[0], "status": "chosen"}], "`status`"),
])
def test_a_malformed_stack_is_refused(stack, said):
    with pytest.raises(ValueError, match=said):
        oneshot_profile.stacked(stack)


def test_later_turns_are_told_the_stack_and_the_r1_sheet_shows_it_read_only(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={
        "glossary": GLOSSARY, "stack": STACK, "design": sheet.parsed(DESIGN), "stage": "r1",
        "profile": {**PROFILE, "backend": "node"}})   # a field an older card held is not the card's any more
    told = json.loads(oneshot_profile.environment(o()))
    assert told["stack"]["backend"] == "FastAPI (Python, uv)" and "backend" not in {k for k in told if k != "stack"}
    shown = sheet.sheet(specs.load("budget", oneshot.BRANCH))
    assert "## 스택" in shown and "| 데이터 저장 | SQLite |" in shown and "(초기 저장소: SQLite)" in shown
    assert shown.index("## 스택") < shown.index("## 에이전트가 정한 가정")


def test_initial_choice_alongside_revised_requirement_and_short_ui_repair():
    from datetime import date

    from main import oneshot_build, oneshot_ui_text

    run = dict(profile=PROFILE, sentence="지출 기록", intent={"restated": "지출 기록"}, design=sheet.parsed(DESIGN),
               stack=[dict(STACK[0], choice="기존 도구, 입력 순으로 정렬")], front={"ui_improve": True})
    revised = dict(REQS[1], text="금액 순으로 정렬한다")
    spec = dict(repo="budget", oneshot=run, requirements=[REQS[0], revised])
    shown, worker = sheet.sheet(spec), oneshot_spec.design_text(spec)
    design = oneshot_tell.rewrite_system(["webapp"], {"stage": "build"})
    assert date.today().isoformat() in design and "assumptions.why/rejected" in design
    assert "읽기 전용" in shown and "read-only initial selection" in worker
    for text in (shown, worker):
        assert "입력 순으로 정렬" in text and revised["text"] in text
    repair = oneshot_build.scoped_turn("build-front", run, "Repair sorting.")
    assert repair.startswith(oneshot_ui_text.SCREEN_SCOPE + oneshot_ui_text.MOCK_SCOPE)
    assert repair.count(oneshot.BUILD_METHOD) == 1 and repair.endswith("Repair sorting.")


def test_a_later_explicit_exclusion_only_retires_the_excluded_owner_term(world):
    terms = [*GLOSSARY, {"term": "옛서비스", "meaning": "이전 연동"}]
    oneshot_spec.saved("budget", oneshot={"glossary": terms, "sentence": "옛서비스에 지출을 기록",
                                           "source_exclusions": [{"terms": ["옛서비스"]}]})
    spec = oneshot_spec.spec_of("budget")
    for proposed in (terms, GLOSSARY):
        _, actual = oneshot_spec.kept(spec, {"requirements": REQS, "glossary": proposed}, "S2")
        assert actual == GLOSSARY
    with pytest.raises(ValueError, match="지출"):
        oneshot_spec.kept(spec, {"requirements": REQS, "glossary": terms[1:]}, "S2")


def test_a_term_the_owner_used_cannot_be_renamed_and_four_questions_are_refused(world):
    oneshot_spec.saved("budget", oneshot={"glossary": GLOSSARY, "sentence": "지출을 적는 가계부"})
    renamed = fenced("oneshot-spec", {"requirements": REQS, "glossary": [{"term": "비용", "meaning": "쓴 돈"}]})
    with replies(renamed, renamed):
        oneshot_spec.talk("budget")
    assert o()["stopped"]["reason"] == "block" and "지출" in o()["stopped"]["detail"]
    oneshot_spec.saved("budget", oneshot={"stopped": None, "pending_answer": None})   # a new question, not a resume
    four = {"questions": [{"question": f"질문 {n}", "options": [{"label": "예"}]} for n in range(4)]}
    block = fenced("oneshot-spec", {"requirements": REQS, "glossary": GLOSSARY}) + fenced("choices", four)
    with replies(block, block):
        oneshot_spec.talk("budget")
    assert "세 개까지" in o()["stopped"]["detail"]


def test_saying_is_refused_while_a_turn_runs_and_appends_the_owners_words(world):
    oneshot_spec.saved("budget", oneshot={"working": "talk"})
    with pytest.raises(HTTPException):
        oneshot_spec.say("budget", oneshot_spec.Say(text="네"))
    oneshot_spec.saved("budget", oneshot={"working": None})
    oneshot_spec.say("budget", oneshot_spec.Say(text="지난 달도 본다"))
    assert o()["talk"][-1] == {**o()["talk"][-1], "role": "owner", "text": "지난 달도 본다"} and o()["working"] == "talk"
    with pytest.raises(HTTPException):
        oneshot_spec.status("../escape")


# -- S3 checks -------------------------------------------------------------------------

def design_with(changes: dict):
    found = json.loads(json.dumps(DESIGN))
    for (block, n, key), value in changes.items():
        found[block][n][key] = value
    return found


@pytest.mark.parametrize("change, said", [
    ({("oneshot-api", 0, "depends_on"): ["R9"]}, "없는 id"),
    ({("oneshot-entities", 0, "depends_on"): ["P1"], ("oneshot-api", 0, "depends_on"): ["R1", "E1"]}, "돌고 돈다"),
    ({("oneshot-api", 1, "depends_on"): ["E1"]}, "범위 밖"),
    ({("oneshot-tests", 1, "depends_on"): ["R1", "P1"]}, "확인할 테스트가 없다"),
    ({("oneshot-tests", 0, "depends_on"): ["R1"]}, "부르는 엔드포인트"),
    ({("oneshot-flows", 0, "depends_on"): []}, "엔드포인트를 `depends_on`"),
    ({("oneshot-entities", 0, "name"): "Expense"}, "쓰지 않기로"),
    ({("oneshot-api", 0, "path"): "/login"}, "로그인 없음"),
    ({("oneshot-tests", 0, "test_name"): "spending adds"}, "test_"),
    ({("oneshot-entities", 0, "relations"): 3}, "문자열 목록"),
    ({("oneshot-api", 0, "errors"): 3}, "문자열 목록"),
    ({("oneshot-api", 1, "method"): "POST"}, "같은 `POST /spendings`"),
    ({("oneshot-api", 0, "path"): "/a|b"}, "/ 로 시작"),
    ({("oneshot-entities", 0, "fields"): [{"name": "id", "type": "int", "key": "false"}]}, "true 나 false"),
])
def test_each_design_check_refuses(change, said):
    with pytest.raises(ValueError, match=said):
        sheet.checked(sheet.parsed(design_with(change)), REQS, GLOSSARY, PROFILE)


def test_a_valid_design_passes_and_a_password_profile_needs_an_auth_endpoint():
    design = sheet.parsed(DESIGN)
    sheet.checked(design, REQS, GLOSSARY, PROFILE)
    with pytest.raises(ValueError, match="인증 엔드포인트가 없다"):
        sheet.checked(design, REQS, GLOSSARY, {**PROFILE, "auth": "password"})
    authors = sheet.parsed(design_with({("oneshot-api", 0, "path"): "/authors"}))
    sheet.checked(authors, REQS, GLOSSARY, PROFILE)   # a word containing `auth` is not a sign-in path
    with pytest.raises(ValueError, match="인증 엔드포인트가 없다"):
        sheet.checked(authors, REQS, GLOSSARY, {**PROFILE, "auth": "password"})


def test_a_cycle_through_the_requirements_and_a_malformed_avoid_list_are_refused():
    cyclic = [{**REQS[0], "depends_on": ["R2"]}, REQS[1]]
    with pytest.raises(ValueError, match="돌고 돈다"):
        sheet.checked(sheet.parsed(DESIGN), cyclic, GLOSSARY, PROFILE)
    with pytest.raises(ValueError, match="문자열 목록"):
        sheet.requirement_block({"requirements": REQS, "glossary": [{**GLOSSARY[0], "avoid": 3}]})


def test_an_avoided_word_another_entry_defines_is_not_a_hit():
    glossary = [{"term": "변환", "meaning": "바꾸는 일 전체", "avoid": ["더빙"]},
                {"term": "번역", "meaning": "변환의 한 단계", "avoid": ["변환"]},
                {"term": "화자", "meaning": "말하는 사람", "avoid": ["발화자"]}]
    sheet.avoided([("M2", "목소리를 변환한다"), ("M2", "목소리변환기"), ("P2", "변환- 결과를 저장한다")],
                  glossary)   # `변환` is a term, so using it is allowed, compounds and particles too
    with pytest.raises(ValueError, match="M3: 용어집의 `화자`"):
        sheet.avoided([("M3", "발화자를 나눈다")], glossary)   # a word holding a term is still caught
    with pytest.raises(ValueError, match="M4: 용어집의 `변환`"):
        sheet.avoided([("M4", "더빙한다")], glossary)


@pytest.mark.parametrize("words, hit", [
    ([("P1", "/VTuber"), ("P1", "Studio 항목을 연다")], True),   # two fields never make one term
    ([("P1", "vTuBeR sTuDiO 를 연다")], False),
    ([("P1", "VTuber Studi")], True),
    ([("M1", "AutoLLM Gateway로 연결한다")], True),   # a Latin term inside a longer word covers nothing
    ([("M1", "LLM Gateway로 연결한다")], False),
    ([("M1", "LLM API LLM 도구를 쓴다")], False),   # overlapping terms each cover their own `LLM`
    ([("M1", "LLM 을 쓴다")], True),
    ([("M1", "LLM Gateway.")], False),
    ([("P1", "/auto_llm_gateway")], True),   # an underscore, `é`, a hyphen or Latin after Hangul runs a name on
    ([("P1", "/llm_gateway_legacy")], True),
    ([("M1", "préLLM Gateway")], True),
    ([("P1", "/llm-gateway-legacy")], True),
    ([("M1", "LLM도구Backend")], True),
    ([("M1", "LLM도구를 쓴다")], False),
    ([("P1", "/llm_gateway/{id}")], False),
    ([("M1", "préLLM Gateway")], True),   # a decomposed accent reads as the letter it makes
    ([("M1", "LLM-Gateway- 결과를 저장한다")], False),   # a hyphen before a space joins nothing
    ([("M1", "LLM-Gateway-- 결과를 저장한다")], False),
    ([("P1", "/llm-gateway--legacy")], True),   # however many hyphens, a name past them runs on
    ([("P1", "/legacy--llm-gateway")], True),
    ([("P1", "/llm--gateway")], False),   # a term that holds two hyphens itself
    ([("M1", "LLM도구관리자")], False),   # a Korean compound on an approved term, in a name as in prose
])
def test_only_a_whole_term_in_one_field_covers_an_avoided_word(words, hit):
    glossary = [{"term": "버튜버", "meaning": "방송하는 사람", "avoid": ["VTuber"]},
                {"term": "VTuber Studio", "meaning": "방송 프로그램", "avoid": []},
                {"term": "번역 모델", "meaning": "번역에 쓰는 모델", "avoid": ["LLM"]},
                {"term": "LLM Gateway", "meaning": "모델 중계", "avoid": []},
                {"term": "LLM API", "meaning": "모델 API", "avoid": []},
                {"term": "API LLM 도구", "meaning": "도구", "avoid": []},
                {"term": "LLM_Gateway", "meaning": "모델 중계 경로", "avoid": []},
                {"term": "LLM-Gateway", "meaning": "모델 중계 경로", "avoid": []},
                {"term": "LLM--Gateway", "meaning": "모델 중계 옛 경로", "avoid": []},
                {"term": "LLM도구", "meaning": "모델 도구", "avoid": []}]
    if hit:
        with pytest.raises(ValueError, match="쓰지 않기로 한"):
            sheet.avoided(words, glossary)
    else:
        sheet.avoided(words, glossary)


def test_a_route_holding_an_approved_term_inside_a_longer_name_is_refused():
    glossary = [*GLOSSARY, {"term": "expense_log", "meaning": "지출 기록", "avoid": []},
                {"term": "expense-log", "meaning": "지출 기록 경로", "avoid": []}]
    for path in ("/expense_log", "/expense-log/{id}"):
        sheet.checked(sheet.parsed(design_with({("oneshot-api", 0, "path"): path})), REQS, glossary, PROFILE)
    for path in ("/auto_expense_log", "/expense-log--legacy", "/legacy--expense-log"):
        with pytest.raises(ValueError, match="P1: 용어집의 `지출`"):
            sheet.checked(sheet.parsed(design_with({("oneshot-api", 0, "path"): path})), REQS, glossary, PROFILE)


@pytest.mark.parametrize("bad, named", [
    ([{**REQS[0], "owner": "x"}], "R1: 모르는 키 — owner"),
    ([REQS[0], REQS[0]], "R1: id 가 겹친다"),
    ([{**REQS[0], "depends_on": ["R7"]}], "R1: `depends_on` 이 정의되지 않은 id 를 가리킨다 — R7"),
    ([{**REQS[0], "source": {"kind": "hunch", "locator": "x"}}], "R1: `source`"),
    ([{**REQS[0], "status": "maybe"}], "R1: `status`"),
    ([{**REQS[0], "id": "A1"}], "`id` 는 R1, R2"),
    ([{**REQS[0], "verify": [{"item": "x"}]}], "R1: `verify`"),
    ([{**REQS[0], "postconditions": [""]}], "R1: `postconditions`"),
])
def test_a_malformed_requirement_is_refused_with_the_item_and_key_named(bad, named):
    with pytest.raises(ValueError) as caught:
        sheet.requirement_block({"requirements": bad, "glossary": GLOSSARY})
    assert named in str(caught.value)


def test_a_requirement_reads_back_normalized():
    loose = {**REQS[1], "text": "  지난 달   지출을 고르면\n그 달 목록이 보인다 ", "verify": [{"item": " 목록 ", "expected": "보인다"}]}
    reqs, _ = sheet.requirement_block({"requirements": [REQS[0], loose], "glossary": GLOSSARY})
    assert reqs[0] == REQS[0]
    assert reqs[1]["text"] == REQS[1]["text"] and reqs[1]["verify"] == [{"item": "목록", "expected": "보인다"}]


@pytest.mark.parametrize("text, pattern", [
    ("목록이 표시되어진다", "이중 피동"),
    ("사용자의 가계부의 이번 달의 합계를 본다", "의 연쇄"),
    ("지출에 대해 알려 준다", "번역투 연결"),
    ("서버를 통해 저장한다", "번역투 연결"),
    ("합계를 보여 주는 것이다", "명사형 끝맺음"),
    ("항목들을 지운다", "사물에 붙은 들"),
    ("지출(expense)을 적는다", "괄호 속 영어"),
])
def test_each_translationese_pattern_is_counted_and_named(text, pattern):
    assert pattern in [name for name, _ in sheet.translationese(text)]


def test_clean_korean_passes_the_translationese_check():
    for text in ("지출을 적으면 이번 달 합계에 더해진다", "사용자들이 같은 가계부를 함께 쓴다", "목록을 만들 수 있다",
                 "고른 달의 지출 목록을 돌려준다", "핸들을 잡는다", "아들이 온다"):
        assert sheet.translationese(text) == [], text


# -- S3 turn and the sheet ---------------------------------------------------------------

def test_design_web_access_does_not_follow_role_into_contract_classification(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={"glossary": GLOSSARY, "stage": "design"})
    grants = []
    replies = iter((answer(), fenced("oneshot-execution", {"T1": "review"})))

    def ask(store, role, system, text, where, images, tools=oneshot.TOOLS):
        grants.append((role, tools))
        return next(replies), {}, False

    with patch.object(oneshot, "ask", ask), patch.object(oneshot_spec, "briefed"):
        oneshot_spec.design("budget")
        oneshot.turned(oneshot_spec.store("budget"), "design", "Classify contracts", "T1",
                       "oneshot-execution", lambda value: value)
    assert grants == [("design", "Read,Glob,Grep,WebSearch,WebFetch"), ("design", "Read,Glob,Grep")]


def test_the_design_turn_is_asked_once_and_translationese_is_shown_as_warnings(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={"glossary": GLOSSARY, "stage": "design"})
    awkward = design_with({("oneshot-api", 0, "does"): "지출에 대해 적는다"})
    heard = []

    def ask(*a):
        heard.append(a[3])
        return answer(awkward), {"cost_usd": 0.1}, False

    with patch.object(oneshot, "ask", ask):
        oneshot_spec.design("budget")
    # A design is never thrown away for its wording, nor asked for again (the turns after it are the brief's).
    assert not any("번역체" in h for h in heard) and o()["stage"] == "r1" and any("번역체" in w for w in o()["r1"]["warnings"])
    assert o()["design"]["api"][0]["does"] == "지출에 대해 적는다"   # counted and named, never rewritten


def test_the_sheet_keeps_its_order_and_folds_past_the_length_budget(world):
    many = json.loads(json.dumps(DESIGN))
    many["oneshot-assumptions"] = [{**DESIGN["oneshot-assumptions"][0], "id": f"A{n}"} for n in range(1, 10)]
    many["oneshot-api"] += [{**DESIGN["oneshot-api"][0], "id": f"P{n}", "path": f"/more{n}", "does": f"더하기{n}"}
                            for n in range(20, 33)]
    design = sheet.parsed(many)
    assert any("가정이 9개" in w for w in sheet.soft(design, REQS, GLOSSARY))
    assert not any("엔드포인트" in w for w in sheet.soft(design, REQS, GLOSSARY))
    oneshot_spec.saved("budget", requirements=REQS, oneshot={"glossary": GLOSSARY, "design": design})
    text = sheet.sheet(specs.load("budget", oneshot.BRANCH))
    order = ["> 가계부 만들어줘", "## 에이전트가 정한 가정", "## 나중에 되돌리기 어려운 것", "## 데이터와 API",
             "## 시나리오와 확인할 테스트", "<details>"]
    assert [text.index(h) for h in order] == sorted(text.index(h) for h in order)
    assert "그 밖의 가정 2개" in text and "`Spending.id`" in text and "test_spending_adds_to_the_total" in text
    assert "/more32` 더하기32 / 요청" in text   # an endpoint past the table shows what it does in the fold
    assert json.loads(sheet.openapi(specs.load("budget", oneshot.BRANCH)))["paths"]["/spendings"]["post"]["operationId"] == "P1"


# -- R1 decisions ---------------------------------------------------------------------------

def at_r1(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={
        "glossary": GLOSSARY, "stage": "r1", "design": sheet.parsed(DESIGN),
        "r1": {"round": 1, "decisions": {}, "marks": {}, "warnings": []}})


def everything(**edits) -> dict:
    items = sheet.decidable(sheet.parsed(DESIGN), REQS)
    return {i: ({"edit": edits[i]} if i in edits else {"approve": True}) for i in items}


def test_a_submission_with_any_item_undecided_is_refused(world):
    at_r1(world)
    partial = everything()
    partial.pop("F1")   # a folded item counts as much as an unfolded one
    with pytest.raises(HTTPException) as refused:
        oneshot_spec.decide("budget", on_sheet(decisions=partial))
    assert refused.value.status_code == 400 and "F1" in refused.value.detail
    with pytest.raises(HTTPException):
        oneshot_spec.decide("budget", on_sheet(decisions={**everything(), "Z9": {"approve": True}}))


def test_approving_every_item_writes_and_commits_the_design_and_moves_to_tests(world):
    at_r1(world)
    answered = {"model": "claude-sonnet-4-6", "effort": ""}   # the design turn, on the CLI default
    oneshot_spec.saved("budget", oneshot={"design_author": answered})
    oneshot_spec.decide("budget", on_sheet(decisions=everything()))
    assert o()["stage"] == "tests" and o()["design_head"]
    assert (world / "docs/design/backend.md").read_text(encoding="utf-8").startswith("# 백엔드 설계")
    shown = subprocess.run(["git", "show", "--stat", "HEAD"], cwd=world, capture_output=True, text=True).stdout
    assert "docs/design/api.yaml" in shown and "docs/design/backend.md" in shown
    # The build reads the committed design first, as the task's contract.
    spec = oneshot_spec.spec_of("budget")
    assert spec["task"]["kind"] == "feature" and [p["ref"] for p in spec["precedence"]] == \
        ["docs/design/backend.md", "docs/design/api.yaml"]
    assert handoff.text(Path(spec["worktree"]), spec).startswith("## Read this first")
    # Its escalations go to the model that answered the design turn, even one left on the CLI default.
    assert spec["author"] == answered


@pytest.mark.parametrize("edited, reached", [
    ("R1", {"R1", "R2", "A1", "E1", "P1", "P2", "F1", "T1", "T2"}),   # A1 rests on R2, which rests on R1
    ("P1", {"P1", "F1", "T1"}),
    ("A1", {"A1", "P2", "T2"}),
])
def test_an_edit_reaches_everything_built_on_it(edited, reached):
    assert sheet.dependents(sheet.parsed(DESIGN), REQS, {edited}) == reached


def test_an_edited_endpoint_regenerates_its_dependents_and_resets_their_approvals(world):
    at_r1(world)
    oneshot_spec.decide("budget", on_sheet(decisions=everything(P1="응답 필드를 sum 으로 바꿔라")))
    assert o()["working"] == "redesign"
    renamed = design_with({("oneshot-api", 0, "response"): {"sum": "int"},
                            ("oneshot-tests", 0, "then"): "sum 이 3000원이다"})
    with replies(answer(renamed)):
        oneshot_spec.redesign("budget", {"P1": "응답 필드를 sum 으로 바꿔라"}, ["F1", "P1", "T1"])
    r1 = o()["r1"]
    assert r1["round"] == 2 and r1["marks"] == {"P1": "edited", "T1": "consequence", "F1": "again"}
    assert set(r1["decisions"]) == set(everything()) - {"P1", "T1", "F1"}
    assert o()["design"]["api"][0]["response"] == {"sum": "int"}


def test_an_edited_scenario_may_change_the_requirements_in_the_same_turn(world):
    at_r1(world)
    changed = [{**REQS[0], "text": "지출을 적으면 오늘 합계에 더해진다"}, REQS[1]]
    with replies(answer(DESIGN, fenced("oneshot-spec", {"requirements": changed, "glossary": GLOSSARY}))):
        oneshot_spec.redesign("budget", {"R1": "이번 달이 아니라 오늘"}, sorted(
            sheet.dependents(sheet.parsed(DESIGN), REQS, {"R1"})))
    assert specs.load("budget", oneshot.BRANCH)["requirements"][0]["text"] == "지출을 적으면 오늘 합계에 더해진다"
    assert o()["r1"]["marks"]["R1"] == "edited" and o()["r1"]["marks"]["T1"] == "again"


def test_only_the_sheet_that_stands_names_the_designs_author(world):
    at_r1(world)
    accepted = {"model": "claude-sonnet-4-6", "effort": ""}
    oneshot_spec.saved("budget", oneshot={"design_author": accepted})
    with patch.object(oneshot, "ask", lambda *a: ("no block here", {"model": "claude-opus-4-6"}, False)):
        oneshot_spec.redesign("budget", {"R1": "이번 달이 아니라 오늘"}, ["R1"])
    assert o()["stopped"] and o()["design_author"] == accepted
    # A valid redesign cut before its sheet is saved leaves the standing sheet's author too.
    oneshot_spec.resume("budget")
    real, changed = oneshot_spec.saved, [{**REQS[0], "text": "지출을 적으면 오늘 합계에 더해진다"}, REQS[1]]

    def cut(repo, **fields):
        if "design" in (fields.get("oneshot") or {}):
            raise OSError("cut at the sheet's save")
        return real(repo, **fields)
    with replies(answer(DESIGN, fenced("oneshot-spec", {"requirements": changed, "glossary": GLOSSARY}))), \
         patch.object(oneshot_spec, "saved", side_effect=cut), pytest.raises(OSError):
        oneshot_spec.redesign("budget", {"R1": "이번 달이 아니라 오늘"}, sorted(
            sheet.dependents(sheet.parsed(DESIGN), REQS, {"R1"})))
    assert o()["design_author"] == accepted

    # The author is the setting the accepted turn ran with, not one changed while its answer was checked.
    def ran(store, *a):
        store.put(models={"spec": {"model": "opus", "effort": "high"}})
        return (answer(DESIGN, fenced("oneshot-spec", {"requirements": changed, "glossary": GLOSSARY})),
                {"asked": {"model": "sonnet", "effort": "low"}}, False)
    with patch.object(oneshot, "ask", ran):
        oneshot_spec.redesign("budget", {"R1": "이번 달이 아니라 오늘"}, sorted(
            sheet.dependents(sheet.parsed(DESIGN), REQS, {"R1"})))
    assert o()["design_author"] == {"model": "sonnet", "effort": "low"}


def test_a_stopped_edit_turn_resumes_to_the_sheet_and_a_cut_turn_is_recovered(world):
    at_r1(world)
    oneshot_spec.store("budget").stop("block", "블록이 두 번 거부됐다")
    oneshot_spec.resume("budget")
    assert o()["stopped"] is None and o()["stage"] == "r1"
    oneshot_spec.saved("budget", oneshot={"working": "redesign", "inflight": {"role": "design", "codex": False,
                                                                              "sent": 1.0}})
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart" and o()["inflight"] is None and o()["spend"]["unknown"] == 1


# -- Review round 1 of #320 ----------------------------------------------------------------

def test_the_end_rule_reads_the_sources_as_stored_and_an_original_cannot_be_dropped(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={"glossary": GLOSSARY})
    swapped = [{**REQS[0], "source": {"kind": "policy", "locator": "x"}, "postconditions": []},
               {**REQS[1], "source": {"kind": "original", "locator": "x"}, "depends_on": []}]
    with replies(*[fenced("oneshot-spec", {"requirements": swapped, "glossary": GLOSSARY})] * 2):
        oneshot_spec.talk("budget")
    assert o()["stage"] == "spec" and "R1" in o()["stopped"]["detail"]
    dropped = fenced("oneshot-spec", {"requirements": [{**REQS[1], "depends_on": []}], "glossary": GLOSSARY})
    with replies(dropped, dropped):
        oneshot_spec.talk("budget")
    assert "지웠다: R1" in o()["stopped"]["detail"]


def test_a_turn_that_asks_waits_for_the_answer_even_with_all_settled_and_keeps_no_blocks(world):
    ask = {"questions": [{"question": "더 볼까요?", "options": [{"label": "예"}]}]}
    asked_stack()
    with replies("다 정했다.\n" + fenced("oneshot-spec", {"stack": STACK, "requirements": REQS, "glossary": GLOSSARY}) +
                 fenced("choices", ask)):
        oneshot_spec.talk("budget")
    last = o()["talk"][-1]
    assert o()["stage"] == "spec" and "기다리는 질문" in o()["open"]
    assert last["choices"] == ask and last["text"] == "다 정했다."


def test_a_redesign_may_not_move_items_outside_its_reach_or_rename_the_owners_term(world):
    at_r1(world)
    oneshot_spec.saved("budget", oneshot={"sentence": "지출을 적는 가계부"})
    outside = answer(design_with({("oneshot-api", 0, "response"): {"sum": "int"},
                                  ("oneshot-assumptions", 0, "what"): "달은 월급날로 나눈다"}))
    with replies(outside, outside):
        oneshot_spec.redesign("budget", {"P1": "sum 으로"}, ["F1", "P1", "T1"])
    assert "범위 밖" in o()["stopped"]["detail"] and "A1" in o()["stopped"]["detail"]
    renamed = answer(DESIGN, fenced("oneshot-spec", {"requirements": REQS,
                                                     "glossary": [{"term": "cost", "meaning": "쓴 돈"}]}))
    oneshot_spec.saved("budget", oneshot={"pending_answer": None})
    with replies(renamed, renamed):
        oneshot_spec.redesign("budget", {"R1": "고쳐라"}, sorted(sheet.dependents(sheet.parsed(DESIGN), REQS, {"R1"})))
    assert "지출" in o()["stopped"]["detail"]
    for kinds in (["desktop"], []):   # a requirement an R1 edit adds names only the owner's kinds, as S2's do
        added = {**REQS[0], "id": "R9", "kinds": kinds}
        scoped = answer(DESIGN, fenced("oneshot-spec", {"requirements": [*REQS, added], "glossary": GLOSSARY}))
        oneshot_spec.saved("budget", oneshot={"pending_answer": None})   # each a new question, not a resume
        with replies(scoped, scoped):
            oneshot_spec.redesign("budget", {"R1": "고쳐라"}, sorted(sheet.dependents(sheet.parsed(DESIGN), REQS, {"R1"})))
        assert "`kinds`" in o()["stopped"]["detail"] and "R9" not in {r["id"] for r in specs.load(
            "budget", oneshot.BRANCH)["requirements"]}
    # An existing requirement's kinds are the owner's, settled in S2: an edit that changes them is set back.
    spec = specs.load("budget", oneshot.BRANCH)
    spec["oneshot"]["r1"] = {"round": 1}
    final = answer(DESIGN, fenced("oneshot-spec", {"requirements": [{**REQS[0], "kinds": ["desktop"]}, *REQS[1:]],
                                                   "glossary": spec["oneshot"].get("glossary") or GLOSSARY}))
    _, reqs, _, _ = oneshot_spec.design_turn(final, 1, spec, set(sheet.every(spec["oneshot"]["design"], REQS)))
    assert "kinds" not in reqs[0]


def test_a_model_answer_of_the_wrong_type_is_refused_and_an_unforeseen_failure_stops(world):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={"glossary": GLOSSARY, "stage": "design"})
    broken = answer(design_with({("oneshot-entities", 0, "relations"): 3}))
    with replies(broken, broken):
        oneshot_spec.design("budget")
    assert o()["stopped"]["reason"] == "block" and "문자열 목록" in o()["stopped"]["detail"]
    store = oneshot_spec.store("budget")
    oneshot.start_worker(store, "design", lambda repo: (_ for _ in ()).throw(RuntimeError("boom")), ("budget",), {})
    oneshot._workers[store.key].join()
    assert o()["working"] is None and "RuntimeError: boom" in o()["stopped"]["detail"]


def test_a_worker_whose_thread_cannot_start_leaves_the_run_stopped_and_startable(world, monkeypatch):
    oneshot_spec.saved("budget", requirements=REQS, oneshot={"glossary": GLOSSARY, "stage": "design"})
    store = oneshot_spec.store("budget")

    def refused(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(oneshot.threading.Thread, "start", refused)
        with pytest.raises(HTTPException) as cut:
            oneshot.start_worker(store, "design", lambda repo: None, ("budget",), {})
    assert cut.value.status_code == 503 and store.key not in oneshot._workers
    assert o()["working"] is None and "can't start new thread" in o()["stopped"]["detail"]
    oneshot.start_worker(store, "design", lambda repo: None, ("budget",), {})   # no stale worker holds it
    oneshot._workers[store.key].join()


def test_a_first_turn_the_hand_over_never_started_is_left_resumable(world):
    oneshot.RUNS.mkdir(parents=True, exist_ok=True)
    oneshot_spec.recover()
    assert not o().get("stopped")   # the run's commit point is not written: the bootstrap still owns it
    (oneshot.RUNS / "0123456789abcdef.json").write_text(json.dumps({"committed": True}), encoding="utf-8")
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart"
    oneshot_spec.resume("budget")
    assert o()["working"] == "talk"


def test_the_approval_commits_only_the_design_files_and_the_sheet_escapes_what_it_shows(world):
    at_r1(world)
    (world / "other.txt").write_text("staged meanwhile", encoding="utf-8")
    subprocess.run(["git", "add", "other.txt"], cwd=world, check=True)
    oneshot_spec.decide("budget", on_sheet(decisions=everything()))
    shown = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=world, capture_output=True,
                           text=True).stdout.split()
    assert shown == ["docs/design/api.yaml", "docs/design/backend.md"]
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=world, capture_output=True, text=True)
    assert staged.stdout.split() == ["other.txt"]
    odd = design_with({("oneshot-flows", 0, "steps"): [{"from": "사용자 앱", "to": "서버", "say": "금액;\n```보낸다",
                                                         "api": "P1"}]})
    oneshot_spec.saved("budget", oneshot={"design": sheet.parsed(odd)})
    text = sheet.sheet(specs.load("budget", oneshot.BRANCH))
    assert "    사용자_앱->>서버: 금액, '''보낸다" in text


# -- Review round 2 of #320 ----------------------------------------------------------------

def test_a_requirement_a_redesign_adds_is_shown_and_must_be_decided_even_without_a_scenario(world):
    at_r1(world)
    rule = {"id": "R3", "text": "기록은 90일 동안 둔다", "source": {"kind": "policy", "locator": "x"},
            "status": "assumed", "invariants": ["90일 동안 둔다"], "depends_on": ["R1"]}
    reach = sorted(sheet.dependents(sheet.parsed(DESIGN), REQS, {"R1"}))
    with replies(answer(DESIGN, fenced("oneshot-spec", {"requirements": [*REQS, rule], "glossary": GLOSSARY}))):
        oneshot_spec.redesign("budget", {"R1": "기록을 얼마나 둘지 정해라"}, reach)
    spec = specs.load("budget", oneshot.BRANCH)
    assert spec["requirements"][2]["source"]["kind"] == "decision" and o()["r1"]["marks"]["R3"] == "consequence"
    assert "기록은 90일 동안 둔다 (지켜야 할 조건" in sheet.sheet(spec)
    with pytest.raises(HTTPException, match="R3"):
        oneshot_spec.decide("budget", on_sheet(decisions={k: {"approve": True} for k in reach}))


def test_a_cycle_among_the_requirements_is_refused_in_the_conversation_where_it_can_be_fixed(world):
    cyclic = fenced("oneshot-spec", {"requirements": [{**REQS[0], "depends_on": ["R2"]}, REQS[1]],
                                     "glossary": GLOSSARY})
    asked_stack()
    with replies(cyclic, fenced("oneshot-spec", {"stack": STACK, "requirements": REQS, "glossary": GLOSSARY})):
        oneshot_spec.talk("budget")   # refused: saved, never thrown away, and stopped with no new call
        assert o()["stage"] == "spec" and "돌고 돈다" in o()["stopped"]["detail"] and o()["pending_answer"]
        assert "걸린 블록만 고쳐 받는다" in o()["stopped"]["detail"]
        oneshot_spec.saved("budget", oneshot={"stopped": None})
        oneshot_spec.talk("budget")   # `[재개]`: checked again, still refused, so the refused block alone is rewritten
    assert o()["stage"] == "design", o().get("stopped")


def test_a_design_file_that_is_a_link_stops_the_approval_before_anything_is_written(world, tmp_path):
    at_r1(world)
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    (world / "docs/design").mkdir(parents=True)
    try:
        (world / "docs/design/backend.md").symlink_to(outside)
    except OSError:
        pytest.skip("this account cannot make symbolic links")
    oneshot_spec.decide("budget", on_sheet(decisions=everything()))
    assert o()["stopped"]["reason"] == "folder" and outside.read_text(encoding="utf-8") == "keep"


def test_each_submission_records_how_its_sheet_was_read_and_the_rail_shows_what_waits(world):
    at_r1(world)
    oneshot.RUNS.mkdir(parents=True, exist_ok=True)
    (oneshot.RUNS / "0123456789abcdef.json").write_text(json.dumps({"committed": True, "spec": {"repo": "budget"}}),
                                                         encoding="utf-8")
    assert oneshot_spec.listing() == {"specs": [{"repo": "budget", "run": "0123456789abcdef", "stage": "r1", "working": None, "stopped": None,
                                                 "kind": "webapp", "kinds": ["webapp"], "waits": True}]}
    oneshot_spec.decide("budget", on_sheet(decisions=everything(P1="응답 필드를 sum 으로 바꿔라"),
                                                         reading={"seconds": 92.04, "opened": ["흐름", 3, "흐름"]}))
    assert o()["reading"] == {"r1": [{"round": 1, "seconds": 92.0, "opened": ["흐름"], "edited": ["P1"],
                                      "edits": {"P1": "응답 필드를 sum 으로 바꿔라"}, "brief": False}]}
    assert oneshot_spec.listing()["specs"][0]["waits"] is False   # the edit turn runs


def test_a_runs_worktree_reads_whatever_project_maintenance_selected(world, tmp_path):
    """After a restart no session holds the run's worktree, and maintenance may have another project selected:
    the oneshot window still reads the run's record, and only a worktree a run records gets past `ours`."""
    from main import work
    with patch.object(work, "ours", lambda path, repo=None: (_ for _ in ()).throw(HTTPException(404))):
        with pytest.raises(HTTPException):   # no run file yet: nothing records the tree
            work.known(str(world))
        oneshot.RUNS.mkdir(parents=True, exist_ok=True)
        (oneshot.RUNS / "0123456789abcdef.json").write_text(json.dumps({"spec": {"repo": "budget"}}), encoding="utf-8")
        assert work.known(str(world)) == world and work.log(str(world))["rows"] == []
        with pytest.raises(HTTPException):
            work.known(str(tmp_path / "elsewhere"))


@pytest.mark.parametrize("seconds", [1e309, 10**400, float("nan"), True, "90"])
def test_a_reading_time_json_cannot_carry_is_kept_as_unmeasured(seconds):
    entry = oneshot_spec.read({"r1": {"round": 1}}, "r1", {"seconds": seconds}, [])["r1"][0]
    assert entry["seconds"] is None
    JSONResponse(entry)   # the state view sends the reading back: a non-finite number would fail it
