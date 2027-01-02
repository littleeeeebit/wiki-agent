"""Focused checks for local refinement and reusable sessions."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import HTTPException
from agent.chat_session import ChatSession
from common import errorlog

from main import refactor, ui_adopt, ui_browser, ui_candidates, ui_improve, ui_mockups, ui_sessions, ui_variants, work


def test_scope_keeps_legacy_and_pinned_requests():
    screens = [{"name": "Home"}, {"name": "Other"}]
    assert ui_mockups.selected(screens, {"request": {"text": "old"}}) == screens
    assert ui_mockups.selected(screens, {"request": {"screen": "Home", "text": "new"}}) == screens[:1]
    assert ui_mockups.selected(screens, {"request": {"pins": [{"screen": "Other"}], "text": "new"}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"scope": "all", "screen": "Home"}}) == screens
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x", "screen": "Other"}}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x"}, "screen": "Other"}}) == screens[1:]
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x"}}}) == screens
    assert ui_mockups.selected(screens, {"request": {"take": {"source": 2, "part": "x", "screen": "Other"}, "scope": "all"}}) == screens
    three = [{"name": "Settings"}, {"name": "Watch"}, {"name": "Library"}]
    assert ui_mockups.selected(three, {"request": {
        "pins": [{"screen": "Settings"}], "targets": [{"screen": "Watch"}], "scope": "current"}}) == three[:2]
    assert ui_mockups.selected(screens, {"request": {"screen": "Missing", "pins": [{"screen": ""}]}}) == screens[:1]
    assert ui_mockups.selected(screens, {"request": {"pins": [{"screen": "Missing"}]}}) == screens
    assert ui_mockups.selected(screens, {"request": {
        "take": {"source": 2, "part": "x", "screen": "Home"}, "pins": [{"screen": ""}], "screen": "Missing"}}) == screens[:1]


def test_patch_whitespace_and_ambiguity():
    patch = [{"target": "<div>\ntext\n</div>", "replacement": "<div>new</div>"}]
    assert ui_mockups.apply_patch("<div>  \r\ntext \r\n</div>\r\n", patch, "Home") == "<div>new</div>\r\n"
    with pytest.raises(ValueError):
        ui_mockups.apply_patch("<div> \ntext \n</div>\n<div> \ntext \n</div>", patch, "Home")


def test_ambiguous_patch_sends_both_locations_and_applies_only_the_corrected_target():
    label = "<b>All</b>"
    wide, narrow = "<nav>" + label, "<aside>" + label
    source = f"<html>{wide}</nav>" + "unchanged" * 5000 + narrow + "</aside></html>"
    patches = [{"target": label, "replacement": "<b>Saved</b>"}, {"target": "</aside>", "replacement": "!</aside>"}]
    said = "```ui-patch:Home\n" + json.dumps(patches) + "\n```"
    with pytest.raises(ui_improve.Correction) as error:
        ui_mockups.mockup_blocks(said, ["Home"], {"Home": source})
    fix = error.value
    assert wide in fix.prompt and narrow in fix.prompt and len(fix.prompt) < 5000
    reply = fix.merge('```ui-patch\n[{"target":"<aside><b>All</b>","replacement":"<aside><b>Saved</b>"}]\n```')
    html = ui_mockups.mockup_blocks(reply, ["Home"], {"Home": source})["Home"]
    assert wide in html and "<aside><b>Saved</b>!</aside>" in html


def test_stale_noop_between_real_patches():
    patches = [{"target": "old", "replacement": "new"},
               {"target": ".absent{}", "replacement": ".absent{}"},
               {"target": "new", "replacement": "final"}]
    assert ui_mockups.apply_patch("old", patches, "Home") == "final"
    patches[1]["replacement"] = ""
    with pytest.raises(ValueError, match="patch 2, found 0"):
        ui_mockups.apply_patch("old", patches, "Home")
    with pytest.raises(ValueError, match="patch 1, found 2"):
        ui_mockups.apply_patch("old old", patches, "Home")


def test_batch_uses_original_coordinates_and_requires_every_request_on_its_screen():
    group = '<section><button>Save</button></section>'
    source = f'<html><main>{group}<input></main></html>'
    outer = dict(target=group, replacement=group.replace("<section>", "<section hidden>"), requests=[1])
    child = dict(target="<button>Save</button>", replacement="<button>Send</button>", requests=[2])
    for patches in ([outer, child], [child, outer]):
        result = ui_mockups.apply_patch(source, patches, "Home", expected={1, 2})
        assert result == '<html><main><section hidden><button>Send</button></section><input></main></html>'
    move = dict(target=group + "<input>", replacement='<input>' + group.replace("Save", "Send"), requests=[1, 2])
    with pytest.raises(ValueError, match="Overlapping"):
        ui_mockups.apply_patch(source, [move, child], "Home", expected={1, 2})
    with pytest.raises(ValueError, match="Missing changes"):
        ui_mockups.apply_patch(source, [outer, dict(child, replacement=child["target"])], "Home", expected={1, 2})
    with pytest.raises(ValueError, match="requests array"):
        ui_mockups.apply_patch(source, [dict(move, requests=[1, 3])], "Home", expected={1, 2})
    reply = "```ui-patch:Home\n" + json.dumps([move]) + "\n```"
    batch = [dict(screen=name) for name in ("Home", "Home", "Other")]
    with pytest.raises(ValueError, match="Other"):
        ui_mockups.mockup_blocks(reply, ["Home", "Other"], {"Home": source, "Other": source}, partial=True, batch=batch)
    result = ui_mockups.mockup_blocks(reply, ["Home"], {"Home": source}, batch=batch[:2])
    assert "<input><section><button>Send" in result["Home"]
    other = "```ui-patch:Other\n" + json.dumps([dict(child, requests=[2, 3])]) + "\n```"
    docs = {"Home": source, "Other": source}
    assert "Send" in ui_mockups.mockup_blocks(reply + "\n" + other, list(docs), docs, batch=batch)["Other"]
    for invalid in ("[1, 2]", "[3, 4]", "[true, 3]"):
        with pytest.raises(ValueError, match="requests array"):
            ui_mockups.mockup_blocks(reply + "\n" + other.replace("[2, 3]", invalid), list(docs), docs, batch=batch)


def test_inherited_layout_keeps_local_state_and_does_not_overwrite_conflicts_or_explicit_edits(tmp_path):
    base = '<html>\n<nav>Save</nav>\n<main>\n<p>State</p>\n</main>\n</html>'
    screens = [dict(name="main"), dict(name="nested", state_of="open"), dict(name="open", state_of="main"),
               dict(name="other"), dict(name="conflict", state_of="main"), dict(name="explicit", state_of="main")]
    previous, current = {}, {}
    for s in screens:
        name = s["name"]
        html = base.replace("State", name)
        if name == "conflict":
            html = html.replace("Save", "Editing")
        previous[name], current[name] = (str(tmp_path / (name + ext)) for ext in (".old", ".html"))
        ui_mockups.Path(previous[name]).write_bytes(html.encode())
        ui_mockups.Path(current[name]).write_bytes((html.replace("Save", "저장") if name == "main"
                                                    else html.replace("explicit", "chosen")).encode())
    inherited, conflicts = ui_mockups.inherit_edits(screens, [screens[0], screens[-1]], previous, current)
    assert [s["name"] for s in inherited] == ["open", "nested"] and conflicts == ["conflict"]
    after = {n: ui_mockups.Path(p).read_text(encoding="utf-8") for n, p in current.items()}
    assert after["nested"] == base.replace("Save", "저장").replace("State", "nested")
    assert after["conflict"] == base.replace("Save", "Editing").replace("State", "conflict")
    assert "chosen" in after["explicit"] and "저장" not in after["explicit"] + after["other"]


def test_linked_conflicts_reconcile_only_the_matching_area_and_keep_state_controls(tmp_path, monkeypatch):
    html = ('<html><style>.tools {padding:5px}</style>\n<nav class="tools" data-ui-part="bar"><button>Save</button></nav>'
            '\n<main>\n<p>Keep</p></main></html>')
    opened = html.replace("Save", "Save draft").replace("</style>",
        "@media (min-width: 700px){.tools {display: flex !important} p {color: green}}</style>")
    states = {"Home": html.replace("Save", "Submit"), "Open": opened,
              "Other": html.replace("tools", "account").replace("Save", "Exit")}
    old = tmp_path / "old"
    old.write_bytes(html.encode())
    states["Nested"] = states["Open"].replace("Keep", "Nested")
    paths = {name: tmp_path / name for name in states}
    for name, path in paths.items():
        path.write_bytes(states[name].encode())
    run = dict(role={"model": "opus"}, candidates=dict(screens=list(states)),
               screens=[dict(name="Home"), dict(name="Open", state_of="Home"), dict(name="Other", state_of="Home"),
                        dict(name="Nested", state_of="Open")])
    previous = {**paths, "Home": old, "Open": tmp_path / "open.old"}
    previous["Open"].write_bytes(states["Open"].encode())
    item = dict(mockups=previous, request=dict(targets=[dict(screen="Home", selector="button")]))
    calls = []
    def turn(w, run, text, *args, **kwargs):
        calls.append(text)
        assert "Save draft" in text and "Submit" in text and "Exit" not in text
        assert "700px" in text and "!important" in text and "green" not in text and "5px" not in text
        patches = [dict(target="Save draft", replacement="Submit draft")]
        if len(calls) == 1:
            patches.append(dict(target="Keep", replacement="Leak"))
        return "```ui-patch:Open\n" + json.dumps(patches) + "\n```"
    monkeypatch.setattr(refactor, "turn", turn)
    result, conflicts = ui_mockups.inherit_edits(run["screens"], run["screens"][:1], previous, paths,
        reconcile=lambda names: ui_mockups.align_states(SimpleNamespace(), run, item, paths, names, tmp_path))
    assert [s["name"] for s in result] == ["Open", "Nested"] and conflicts == ["Other"] and len(calls) == 2
    assert paths["Nested"].read_bytes() == states["Nested"].replace("Save draft", "Submit draft").encode()
    assert paths["Open"].read_bytes() == states["Open"].replace("Save draft", "Submit draft").encode()
    assert paths["Other"].read_bytes() == states["Other"].encode()


def test_child_state_keeps_parent_art_without_repeating_drawing_commands(tmp_path, monkeypatch):
    drawing = '<path d="' + 'M1 2 ' * 1500 + '"/>'
    source = f'<html><svg title="a > b">{drawing}</svg><button>Open</button></html>'
    path = tmp_path / "parent.html"
    path.write_bytes(source.encode())
    screen = {"name": "Child", "state_of": "Parent", "findings": []}
    item = {"id": 1, "mockups": {"Child": str(path)}}
    run = {"role": {"model": "opus"}, "candidates": {}, "screens": [screen]}
    def turn(w, run, text, *args, **kw):
        assert '<svg title="a > b"><!--ui-art-' in text and drawing not in text
        return ('```ui-patch:Child\n[{"target":"Open","replacement":"Close"}]\n```\n'
                '```ui-candidate\n{"label":"Close","summary":"Open panel","answers":[]}\n```')
    monkeypatch.setattr(refactor, "turn", turn)
    result = ui_mockups.generated(SimpleNamespace(repo=tmp_path, rid="test"), run, item, [screen],
                                  source, tmp_path, phase="studio:fanout")
    assert result["html"]["Child"] == source.replace("Open", "Close")
    assert path.read_bytes() == source.encode()
    for active in ('<text>Account</text>', '<a href="/help"/>', '<g onclick="open()"/>'):
        assert not ui_mockups.state_art(source.replace(drawing, active + drawing))[1]
    assert not ui_mockups.state_art(source.replace("</svg>", ""))[1]


@pytest.mark.parametrize("malformed", ["", "correction", "metadata"])
def test_scoped_patch_repair_keeps_prefix_tail_metadata_and_unrelated_lines(tmp_path, monkeypatch, malformed):
    source = "<html><style>\n.one{}\n.keep{}\n.two{}\n</style><button>Start</button>" + "x" * 9000 + "</html>"
    path = tmp_path / "test.html"
    path.write_text(source, encoding="utf-8")
    screen = {"name": "Orders", "findings": []}
    item = {"id": 1, "state": "revise", "mockups": {"Orders": str(path)}}
    run = {"role": {"model": "opus"}, "candidates": {}, "screens": [screen]}
    w = SimpleNamespace(repo=tmp_path, rid="test")
    patches = [dict(target="Start", replacement="Send"), dict(target=".one{}\n.two{}", replacement=".new{}"),
               dict(target="Send", replacement="Submit")]
    calls = []
    metadata = '{"label":"Send","summary":"New controls","answers":[]}'
    def turn(worker, run, text, system, path, images, **opts):
        calls.append(text)
        if len(calls) == 1:
            body = metadata[:-1] if malformed == "metadata" else metadata
            return ("```ui-patch:Orders\n" + json.dumps(patches) + "\n```\n"
                    "```ui-candidate\n" + body + "\n```")
        assert "Send" in text and "x" * 2000 not in text
        assert not images and not opts["tools"] and not opts["session_key"]
        if malformed == "metadata" and len(calls) == 3:
            assert ".keep{}" not in text
            return "```ui-candidate\n" + metadata + "\n```"
        assert ".keep{}" in text
        if malformed == "correction" and len(calls) == 2:
            return "```ui-patch\n[]\n```"
        return '```ui-patch\n[{"target":".one{}","replacement":".new{}"},{"target":".two{}","replacement":""}]\n```'
    monkeypatch.setattr(refactor, "turn", turn)
    result = ui_mockups.generated(w, run, item, [screen], source, tmp_path, (path,))
    assert len(calls) == (3 if malformed else 2) and result["label"] == "Send"
    assert result["html"]["Orders"] == source.replace("Start", "Submit").replace(".one", ".new").replace(".two{}", "")


def test_live_target_uses_exact_static_source_or_keeps_full_document(tmp_path):
    chosen = "<details id='filters'><summary>Filter</summary><input disabled></details>"
    padding = "outside" * 4000
    source = "<html><body>" + chosen + padding + "</body></html>"
    path = tmp_path / "test.html"
    path.write_text(source, encoding="utf-8")
    target = dict(selector="#filters", context="open=true", html="<details open>")
    req = dict(targets=[target], screen="Orders")
    item = dict(state="revise", request=req, mockups={"Orders": str(path)})
    def prompt():
        return ui_mockups.revised("change", [{"name": "Orders"}], item)
    text = prompt()
    assert chosen in text and padding not in text and "ui-patch:Orders" in text
    group = dict(identity="Unrelated page", hold="palette", purposes=[
        dict(screen="Orders", purpose="Track orders"), dict(screen="Other", purpose="Unrelated page")])
    target.update(tag="details", text="Filter", note="Quieter")
    req.update(text="", pins=[])
    item.update(id=1, preset="concept")
    scoped = ui_candidates.revise_text({"candidates": group}, [{"name": "Orders", "path": "/orders"}], item, {})
    assert "Track orders" in scoped and "palette" in scoped and "Unrelated page" not in scoped
    assert "worktree" not in scoped and padding not in scoped and chosen in scoped
    target["selector"] = "#dynamic"
    assert padding in prompt()
    target.update(selector="#filters", whole=4)
    assert padding in prompt()
    assert not ui_mockups.local_source(source + chosen, "details")
    source = ("<style>@media (width < 600px) { details { margin: 8px } }</style>"
              + source.replace(chosen, f"<section>{chosen}</section>")
                      .replace("</body>", "<script>filters.ontoggle = update</script></body>"))
    excerpt = ui_mockups.local_source(source, ["#filters"])
    assert "600px" in excerpt and "filters.ontoggle = update" in excerpt and padding not in excerpt


@pytest.mark.parametrize("update", [None, []])
def test_local_edit_preserves_other_disclosures_on_this_screen_only(tmp_path, monkeypatch, update):
    path = tmp_path / "screen.html"
    path.write_bytes(b'<html><button id="send">Send</button><details id="tools"></details></html>')
    screen = dict(name="Orders", findings=[], composition=dict(actions=[dict(id=1)]))
    current = dict(action=1, opener="id:tools")
    item = dict(id=1, state="revise", mockups={"Orders": str(path)},
                request=dict(targets=[dict(context="live", selector="#send")]),
                folded=[current, dict(action=2, opener="id:unrelated")])
    run = dict(role=dict(model="opus"), screens=[screen], candidates=dict(marks={"1": "hide", "2": "hide"}))
    def turn(w, run, prompt, *args, **kw):
        assert "id:tools" in prompt and "id:unrelated" not in prompt
        meta = dict(label="Confirm", summary="New caption")
        if update is not None:
            meta["folded"] = update
        return ('```ui-patch:Orders\n[{"target":"Send","replacement":"Confirm"}]\n```\n'
                '```ui-candidate\n' + json.dumps(meta) + '\n```')
    monkeypatch.setattr(refactor, "turn", turn)
    result = ui_mockups.generated(SimpleNamespace(repo=tmp_path, rid="test"), run, item, [screen], "change", tmp_path)
    assert result["folded"] == ([current] if update is None else [])


def test_effort_and_delta_prompt():
    assert ui_sessions.refine_effort({"model": "opus", "effort": "high"}) == "low"
    assert ui_sessions.refine_effort({"model": "opus", "effort": "high"}, deep=True) == "high"
    assert ui_sessions.refine_effort({"model": "agy:model", "effort": "high"}) == ""
    assert ui_sessions.refine_effort({"model": "deepseek-flash", "effort": "high"}, multi_screen=True) == "high"
    slot = {"screens": {}}
    text = "Current screen `Home`:\n```html\n<html>hello</html>\n```"
    first, hashes = ui_sessions.prompt(slot, text, False)
    slot["screens"] = hashes
    second, _ = ui_sessions.prompt(slot, text, True)
    assert first == text and "<html>" not in second
    assert ui_sessions.prompt(slot, text.replace("hello", "changed"), True)[0].endswith("```")


def test_answer_on_same_screen_reuses_only_exact_html():
    key = ("repo", "run", 1, "draft", "Home")
    slot, _ = ui_sessions.acquire(key, lambda: SimpleNamespace(alive=True, close=lambda: None))
    ui_sessions.release(key, slot, {}, True, "```ui-mockup:Home\n<html>draft</html>\n```")
    try:
        text = "Current screen `Home`:\n```html\n<html>draft</html>\n```"
        assert "<html>" not in ui_sessions.prompt(slot, text, True)[0]
        assert "<html>" in ui_sessions.prompt(slot, text.replace("draft", "edited"), True)[0]
        assert "<html>" in ui_sessions.prompt(slot, text.replace("Home", "Account"), True)[0]
        edited = text.replace("draft", "edited")
        patch = '```ui-patch:Home\n[{"target":"draft","replacement":"edited"}]\n```'
        for source in (text, edited):
            same, warm = ui_sessions.acquire(key, lambda: None)
            sent, hashes = ui_sessions.prompt(same, source, warm)
            assert "<html>" not in sent
            ui_sessions.release(key, same, hashes, True, patch, source)
            assert "<html>" in ui_sessions.prompt(slot, source, True)[0]
        # Reapplying to the edited source conflicts. No guessed result may be reused.
        assert "<html>" in ui_sessions.prompt(slot, text, True)[0]
    finally:
        ui_sessions.invalidate(*key[:3])


def test_pool_never_shares_busy_session_and_invalidation_closes_it():
    class Chat:
        alive = True
        closed = False

        def close(self):
            self.closed = True
            self.alive = False

    ui_sessions.close_all()
    key = ("repo", "run", 1, "model", "low", "system")
    first, warm = ui_sessions.acquire(key, Chat)
    assert not warm
    other, warm = ui_sessions.acquire(key, Chat)
    assert not warm and other["chat"] is not first["chat"]
    ui_sessions.release(key, other, {}, True)
    assert other["chat"].closed
    ui_sessions.release(key, first, {"Home": "hash"}, True)
    same, warm = ui_sessions.acquire(key, Chat)
    assert warm and same is first and same["screens"] == {"Home": "hash"}
    temporary, _ = ui_sessions.acquire(key, Chat)
    ui_sessions.invalidate("repo", "run", 1)
    assert first["chat"].closed and temporary["chat"].closed
    ui_sessions.release(key, same, {}, False)
    ui_sessions.release(key, temporary, {}, False)


@pytest.fixture
def pool_chat(monkeypatch):
    monkeypatch.setattr(ui_sessions, "_slots", {})
    monkeypatch.setattr(ui_sessions, "_temporary", [])

    def add(cid, **anchors):
        chat = SimpleNamespace(alive=True, close=Mock(), **anchors)
        ui_sessions.acquire(("repo", "run", cid), lambda: chat)  # A second busy key gets a temporary slot.
        return chat
    return add


def test_invalidate_path_only_closes_chats_anchored_in_tree(tmp_path, pool_chat):
    tree, sibling = tmp_path / "ui-mock-1", tmp_path / "ui-mock-10"
    matched = [pool_chat(1, repo=tree), pool_chat(1, verification=tree / "child"),
               pool_chat(2, repo=sibling, verification=tree), pool_chat(2, repo=tree / "child")]
    kept = [pool_chat(1, repo=sibling), pool_chat(3, repo=tmp_path), pool_chat(3)]
    ui_sessions.invalidate_path(tree)
    for chat in matched:
        chat.close.assert_called_once_with()
    for chat in kept:
        chat.close.assert_not_called()
    ui_sessions.invalidate("repo")
    for chat in matched + kept:
        chat.close.assert_called_once_with()


@pytest.mark.parametrize("via", ["candidate", "path", "drop"])
def test_ui_session_cleanup_logs_failures_and_reraises_first(tmp_path, pool_chat, via):
    first = pool_chat(1, repo=tmp_path)
    second = pool_chat(1, verification=tmp_path / "check")
    last = pool_chat(1, repo=tmp_path)
    first.close.side_effect = RuntimeError("first")
    second.close.side_effect = OSError("second")
    with patch.object(errorlog, "record") as record, pytest.raises(RuntimeError, match="first"):
        if via == "candidate":
            ui_sessions.invalidate("repo", "run", 1)
        elif via == "path":
            ui_sessions.invalidate_path(tmp_path)
        else:
            work.drop_sessions(tmp_path)
    last.close.assert_called_once_with()
    assert [call.args[1] for call in record.call_args_list] == [first.close.side_effect, second.close.side_effect]
    if via != "candidate":
        record.assert_any_call("ui-sessions-drop", first.close.side_effect, path=str(tmp_path))


@pytest.mark.parametrize("failure", [False, True])
def test_remove_worktree_closes_pooled_chats_before_deletion(tmp_path, pool_chat, failure):
    from test_main import _repo

    assert ui_sessions.invalidate_path in work.DROPPING
    repo = _repo(tmp_path)
    tree = ui_mockups.bare_checkout(repo, tmp_path / "ui-mock-1", "HEAD")
    observed = []

    def close():
        observed.append(tree.is_dir())
        if failure:
            raise RuntimeError("lease held")

    pool_chat(1, repo=tree).close.side_effect = close
    pool_chat(2, repo=tree / "child").close.side_effect = close
    with patch.object(errorlog, "record"):
        refactor.remove_worktree(repo, tree)
    assert observed == [True, True]
    assert tree.is_dir() == failure


def test_batch_keeps_valid_unique_results_for_fallback():
    screen = {"name": "Home", "findings": []}
    run = {"screens": [screen], "candidates": {"screens": ["Home"]}}
    values = [{"k": n, "label": "Label", "summary": "Changed", "answers": [], "folded": [],
               "patches": [{"target": "old", "replacement": value}]}
              for n, value in [(1, "first"), (2, "first"), (3, "third")]]
    said = "```ui-variants\n" + json.dumps(values) + "\n```"
    result = ui_variants.parse_batched_variants(said, "<html>old</html>", screen, run)
    assert [item["k"] for item in result] == [1, 3]


def test_disconnected_warm_session_retries_with_full_html(monkeypatch, tmp_path):
    class Chat:
        alive = True

        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            self.alive = False

    prompts = []
    def turn(w, run, text, system, where, images, write, tools, effort, isolated, git_check, chat, role, role_slot):
        prompts.append(text)
        if len(prompts) == 2:
            chat.alive = False
            raise refactor.Stop("host", "disconnected")
        return "ok"

    ui_sessions.close_all()
    monkeypatch.setattr(refactor, "ChatSession", Chat)
    monkeypatch.setattr(refactor, "_turn", turn)
    worker = SimpleNamespace(halt=threading.Event())
    run = {"role": {"model": "opus", "effort": "high"}}
    text = "Current screen `Home`:\n```html\n<html>hello</html>\n```"
    options = {"tools": "", "effort": "low", "isolated": True, "git_check": False, "session_key": ("r", "id", 1)}
    assert refactor.turn(worker, run, text, "system", tmp_path, **options) == "ok"
    assert refactor.turn(worker, run, text, "system", tmp_path, **options) == "ok"
    assert "<html>" in prompts[0] and "<html>" not in prompts[1] and "<html>" in prompts[2]
    ui_sessions.close_all()


@pytest.mark.parametrize("failure", [False, True])
def test_partial_batch_fills_missing_variants_in_parallel(monkeypatch, tmp_path, failure):
    screen = {"name": "Home", "path": "/", "findings": []}
    run = {"role": {"model": "opus", "effort": "high"}, "screens": [screen],
           "candidates": {"screens": ["Home"], "identity": "identity"}}
    run["roles"] = {"main": run["role"], "fast": {"model": "agy:helper", "effort": ""}}
    html = tmp_path / "home.html"
    html.write_text("<html>old</html>", encoding="utf-8")
    variant = {"element": {"tag": "p", "selector": "p", "text": "", "html": ""},
               "move": "quieter", "text": "", "screen": "Home", "items": []}
    item = {"id": 1, "state": "variants", "mockups": {"Home": str(html)}, "variants": variant}
    cancelled = []
    worker = SimpleNamespace(repo=tmp_path, rid="run", child=lambda run: object(), collect=lambda child: None,
                             cancel=lambda: cancelled.append(True))
    one = {"k": 1, "label": "One", "summary": "Changed", "answers": [],
           "patches": [{"target": "old", "replacement": "one"}]}
    monkeypatch.setattr(ui_improve, "folder_of", lambda repo, rid: tmp_path)
    def batch(*args, **kwargs):
        assert kwargs["role_slot"] == "fast" and kwargs["effort"] == "" and not kwargs["isolated"]
        assert "Make variant 1 of 3" not in args[2] and "ui-candidate" not in args[2] + args[3]
        return "```ui-variants\n" + json.dumps([one]) + "\n```"
    monkeypatch.setattr(refactor, "turn", batch)
    monkeypatch.setattr(ui_candidates, "put", lambda w, run, item, **changes: (run, {**item, **changes}))
    barrier = threading.Barrier(2)
    def generated(w, run, item, screens, task, path):
        barrier.wait(timeout=10)
        number = "two" if "style direction 2" in task else "three"
        if failure and number == "two":
            raise RuntimeError("failed")
        return {"html": {"Home": f"<html>{number}</html>"}, "label": number, "summary": number, "answers": []}
    monkeypatch.setattr(ui_mockups, "generated", generated)
    if failure:
        with pytest.raises(RuntimeError, match="failed"):
            ui_variants.mockup_variants(worker, run, item, tmp_path)
        assert cancelled == [True]
    else:
        _, result = ui_variants.mockup_variants(worker, run, item, tmp_path)
        assert [v["k"] for v in result["variants"]["items"]] == [1, 2, 3]


def test_browser_owned_by_one_worker_and_closed(monkeypatch):
    import playwright.sync_api

    ui_browser.close()
    events = []
    class Browser:
        def is_connected(self):
            return True

        def close(self):
            events.append(("close", threading.get_ident()))

    browser = Browser()
    class Playwright:
        chromium = SimpleNamespace(launch=lambda **kwargs: browser)

        def start(self):
            events.append(("start", threading.get_ident()))
            return self

        def stop(self):
            events.append(("stop", threading.get_ident()))

    monkeypatch.setattr(playwright.sync_api, "sync_playwright", Playwright)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ui_browser.run(lambda b: (b, threading.get_ident())), range(2)))
    ui_browser.close()
    assert all(result[0] is browser and result[1] == events[0][1] for result in results)
    assert [event[0] for event in events] == ["start", "close", "stop"]


def test_browser_close_without_wait_returns_its_thread(monkeypatch):
    import playwright.sync_api

    ui_browser.close()
    entered, release = threading.Event(), threading.Event()
    browser = SimpleNamespace(is_connected=lambda: True, close=lambda: None)
    fake = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: browser), stop=lambda: None)
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: SimpleNamespace(start=lambda: fake))
    def task(browser):
        entered.set()
        assert release.wait(10)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(ui_browser.run, task)
        try:
            assert entered.wait(10)
            thread = ui_browser.close(wait=False)
            assert thread.is_alive()
        finally:
            release.set()
        pending.result()
    thread.join(10)
    assert not thread.is_alive()


def test_codex_image_turn_uses_tool_free_app_server(monkeypatch, tmp_path):
    role = {"model": "codex:m", "effort": "high"}
    monkeypatch.setattr("agent.chat_session.cli_command", lambda name: [name])
    monkeypatch.setattr(ui_sessions.channels, "efforts_of", lambda model: {"low", "high"})
    chat = ChatSession(tmp_path, model=role["model"], tools="", isolated=ui_sessions.isolated_for(role))
    assert chat.app and chat.source_only
    command = chat._codex_command()
    assert command[command.index("code_mode_host") - 1] == "--disable"
    calls = []
    def call(method, params):
        calls.append((method, params))
        return {"config": {"mcp_servers": {"private": {}}}} if method == "config/read" else {"thread": {"id": "1"}}
    monkeypatch.setattr(chat, "_call", call)
    monkeypatch.setattr(chat, "_send", lambda msg: None)
    chat._open_thread()
    params = next(params for method, params in calls if method == "thread/start")
    assert params["config"]["mcp_servers.private.enabled"] is False and "dynamicTools" not in params
    run = {"role": role, "candidates": {}, "screens": []}
    monkeypatch.setattr(ui_improve, "asked", lambda *args, **kwargs: {**kwargs, "images": args[6]})
    monkeypatch.setattr(ui_mockups, "read_mockups", lambda item: {"Home": "<html/>"})
    worker = SimpleNamespace(repo=tmp_path, rid="run")
    opts = ui_mockups.generated(worker, run, {"id": 1, "mockups": {"Home": "x"}}, [], "", tmp_path, (tmp_path / "pin.png",))
    assert opts["effort"] == "low"
    assert opts["isolate"] is True and opts["tools"] == "" and opts["images"] == (tmp_path / "pin.png",)


def test_agy_pool_reuses_nonisolated_session(monkeypatch, tmp_path):
    role = {"model": "agy:neon", "effort": ""}
    assert not ui_sessions.isolated_for(role)
    created = []
    class Chat:
        alive = True
        def __init__(self, *args, **kwargs):
            created.append(kwargs)
        def close(self):
            self.alive = False
    monkeypatch.setattr(refactor, "ChatSession", Chat)
    monkeypatch.setattr(refactor, "_turn", lambda *args: "ok")
    worker = SimpleNamespace(halt=threading.Event())
    options = {"tools": "", "isolated": ui_sessions.isolated_for(role), "session_key": ("r", "id", 1)}
    for _ in range(2):
        assert refactor.turn(worker, {"role": role}, "text", "system", tmp_path, **options) == "ok"
    assert len(created) == 1 and created[0]["isolated"] is False
    ui_sessions.close_all()


def test_repair_preserves_metadata_and_uses_low_effort(monkeypatch, tmp_path):
    calls = []
    said = "HEAD" + "x" * 5000 + "TAIL ui-candidate"
    def turn(*args, **kwargs):
        calls.append((args[2], kwargs["effort"]))
        return said if len(calls) == 1 else "fixed"
    def shape(value):
        if value != "fixed":
            raise ValueError("invalid")
        return value
    monkeypatch.setattr(refactor, "turn", turn)
    worker = SimpleNamespace(repo=tmp_path, rid="r", phase="")
    assert ui_improve.asked(worker, {"role": {"model": "opus", "effort": "high"}}, "build", "request", "tag", shape,
                            where=tmp_path, whole=True, effort="high") == "fixed"
    assert calls[1][1] == "low" and "HEAD" in calls[1][0] and "TAIL ui-candidate" in calls[1][0]
    assert len(calls[1][0]) < 2500


@pytest.mark.parametrize("route", ["adopt", "restore", "drop"])
def test_refused_adoption_routes_keep_session(monkeypatch, tmp_path, route):
    monkeypatch.setattr(ui_adopt, "current_repo", lambda: tmp_path)
    closed = []
    monkeypatch.setattr(ui_sessions, "invalidate", lambda *args: closed.append(args))
    monkeypatch.setattr(ui_adopt, "owned", lambda *args: (_ for _ in ()).throw(HTTPException(409)))
    monkeypatch.setattr(ui_candidates, "finished", lambda *args: (_ for _ in ()).throw(HTTPException(409)))
    monkeypatch.setattr(ui_adopt.ui_live, "stop", lambda *args: None)
    with pytest.raises(HTTPException):
        getattr(ui_adopt, route)("r", 1, *([ui_adopt.Back(round=0)] if route == "restore" else []))
    assert not closed


@pytest.mark.parametrize("state", ["revise", "variants"])
def test_existing_mockups_never_create_worktrees(monkeypatch, tmp_path, state):
    screen = {"name": "Home"}
    item = {"id": 1, "state": state, "mockups": {"Home": "x"}, "request": {"pins": []}}
    run = {"base": "base", "candidates": {"items": [item], "screens": ["Home"]}, "screens": [screen]}
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / "kept.json").write_text(json.dumps({"Home": {str(ui_improve.KEPT_AT): {}}}), encoding="utf-8")
    monkeypatch.setattr(ui_improve, "folder_of", lambda *args: folder)
    monkeypatch.setattr(ui_improve, "load", lambda *args: run)
    monkeypatch.setattr(ui_mockups, "bare_checkout", lambda *args: pytest.fail("unexpected worktree"))
    monkeypatch.setattr(ui_candidates, "revise_text", lambda *args: "request")
    monkeypatch.setattr(ui_mockups, "generated", lambda *args: {"html": {"Home": "<html/>"}})
    monkeypatch.setattr(ui_mockups, "read_mockups", lambda item: {"Home": "<html/>"})
    monkeypatch.setattr(ui_mockups, "save_round", lambda *args: None)
    monkeypatch.setattr(ui_variants, "varied", lambda *args: None)
    worker = SimpleNamespace(repo=tmp_path, rid="r", child=lambda run: worker, collect=lambda child: None, note=lambda: None)
    assert ui_mockups.built(worker, run) is run


def test_browser_crash_retries_pins_without_duplicate_paths(monkeypatch, tmp_path):
    import playwright.sync_api

    ui_browser.close()
    browsers = []
    class Browser:
        alive = True
        screenshots = 0
        def is_connected(self):
            return self.alive
        def close(self):
            self.alive = False
        def new_page(self):
            def screenshot(**kwargs):
                self.screenshots += 1
                if len(browsers) == 1 and self.screenshots == 2:
                    self.alive = False
                    raise RuntimeError("browser disconnected")
            return SimpleNamespace(set_content=lambda html: None, locator=lambda selector: SimpleNamespace(screenshot=screenshot),
                                   close=lambda: None)
    def launch(**kwargs):
        browser = Browser()
        browsers.append(browser)
        return browser
    fake = SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=lambda: None)
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: SimpleNamespace(start=lambda: fake))
    picture = tmp_path / "source.png"
    picture.write_bytes(b"image")
    shots = {"1": str(picture), "2": str(picture)}
    screens = [{"name": "Home", "shots": shots}]
    pins = [{"side": "before", "width": width, "x": 0.5, "y": 0.5} for width in (1, 2)]
    result = ui_candidates.drawn(SimpleNamespace(phase=""), screens, {"shots": shots, "request": {"pins": pins}}, tmp_path)
    ui_browser.close()
    assert len(browsers) == 2 and len(result) == len(set(result)) == 2


def test_variant_state_changes_invalidate_session(monkeypatch, tmp_path):
    run = {"id": "r", "candidates": {"screens": ["Home"]}, "screens": [{"name": "Home"}]}
    one = {"k": 1, "mockup": "source", "summary": "s", "label": "l", "answers": []}
    variant = {"items": [one, {"k": 2}, {"k": 3}], "move": "quieter", "text": "", "element": {}}
    item = {"id": 1, "mockups": {"Home": "source"}, "variants": variant, "rounds": []}
    closed, committed = [], []
    monkeypatch.setattr(ui_variants, "current_repo", lambda: tmp_path)
    monkeypatch.setattr(ui_candidates, "finished", lambda *args: (run, item))
    monkeypatch.setattr(ui_candidates, "place", lambda *args: tmp_path)
    monkeypatch.setattr(ui_variants, "changed", lambda *args: committed.append(True) or run)
    monkeypatch.setattr(ui_sessions, "invalidate", lambda *args: closed.append((args, len(committed))))
    ui_variants.discard("r", 1)
    assert closed[-1] == ((tmp_path.name, "r", 1), 1)
    monkeypatch.setattr(ui_improve, "folder_of", lambda *args: tmp_path)
    monkeypatch.setattr(ui_improve, "Worker", lambda *args: object())
    monkeypatch.setattr(ui_mockups, "write_mockups", lambda run, html, folder: {"Home": str(folder / "home.html")})
    monkeypatch.setattr(ui_mockups, "captured_round", lambda w, run, item, folder, screens: (
        {"mockups": item["mockups"], "views": {"Home": {"shots": {}}}}, {}))
    monkeypatch.setattr(ui_variants, "picked", lambda *args: (run, item, tmp_path))
    (tmp_path / "candidates" / "1").mkdir(parents=True)
    ui_variants.accept_mockup(tmp_path, run, item, one, run["screens"][0], {"Home": "<html/>"}, (0, "source"))
    assert closed[-1] == ((tmp_path.name, "r", 1), 2)


def test_invalid_restore_does_not_invalidate(monkeypatch, tmp_path):
    monkeypatch.setattr(ui_adopt, "current_repo", lambda: tmp_path)
    monkeypatch.setattr(ui_adopt, "owned", lambda *args: None)
    monkeypatch.setattr(ui_candidates, "finished", lambda *args: ({}, {"rounds": [{}]}))
    closed = []
    monkeypatch.setattr(ui_sessions, "invalidate", lambda *args: closed.append(args))
    with pytest.raises(HTTPException) as exc:
        ui_adopt.restore("r", 1, ui_adopt.Back(round=0))
    assert exc.value.status_code == 400 and not closed


def test_pool_lru_ties_do_not_compare_keys(monkeypatch):
    class Chat:
        alive = True
        def close(self):
            self.alive = False
    ui_sessions.close_all()
    monkeypatch.setattr(ui_sessions.time, "monotonic", lambda: 100.0)
    for key in [("repo", "r", n) for n in (None, 1, 2, 3, 4)]:
        slot, _ = ui_sessions.acquire(key, Chat)
        ui_sessions.release(key, slot, {}, True)
    assert len(ui_sessions._slots) == ui_sessions.MAX_SESSIONS
    ui_sessions.close_all()
