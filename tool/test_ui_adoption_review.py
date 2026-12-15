"""Real local Git, app and Chromium. The review cell and GitHub stay local fixtures."""

import json
import struct
import threading
from pathlib import Path

import pytest

import improvement
from main import chat_attachments, review_contract, specs, ui_adopt, ui_adoption_verify as verify, ui_improve, ui_mockups
from test_loop import (  # noqa: F401
    Reviewer, commit, git, looped, no_machine_settings, order, pr_spec, template, world,
)
from test_ui_improve import SERVE


def test_live_review_and_evidence_invalidation(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ui_improve, "RUNS", world.tmp / "ui" / "runs")
    spec = pr_spec(world, "visual", 1, "theme.css")
    path = Path(spec["worktree"])
    launch_record = world.tmp / "launch.json"
    build = f"""import json, os
from pathlib import Path
data = Path(os.environ['APP_DATA_DIR'])
assert data == Path(os.environ['WIKI_DATA_HOME']) == Path(os.environ['WIKI_USER_HOME'])
assert Path(os.environ['WIKI_ROOT']) == Path.cwd()
Path({str(launch_record)!r}).write_text(json.dumps([str(data), os.environ['PORT']]))
"""
    (path / "serve.py").write_text(build + SERVE, encoding="utf-8")
    (path / "theme.css").write_text(".old { display: none !important }\n", encoding="utf-8")
    (path / "other.html").write_text("<h1>Sibling</h1>", encoding="utf-8")
    head = commit(path, "index.html", """<!doctype html><link rel=stylesheet href=theme.css>
        <nav><button aria-haspopup="menu" onclick="document.querySelector('dialog').showModal()">Menu</button>
        <button role=tab>Dead</button></nav><div class=old>Old</div>
        <dialog><button onclick="this.parentNode.close(); console.error('closing')">Close</button></dialog>""")
    git(path, "push", "-q", "origin", "visual")
    route = dict(name="Home", path="/", ready="document.body.dataset.ready = 'yes'")
    run = dict(id="run1", spent={}, base=head, screens=[route], candidates=dict(screens=["Home"], identity="app"),
               profile=dict(command="python serve.py", routes=[route, dict(name="Other", path="/other.html")]))
    folder = ui_improve.folder_of("proj", "run1")
    improvement.atomic(folder / "kept.json", {"Home": {"1280": {"buttons": [["save", True]]}}})
    html = folder / "approved.html"
    html.write_text('<style id="ui-design-tokens">:root{--ui-bg:red}</style>'
                    '<nav data-ui-shell="nav">Home</nav>', encoding="utf-8")
    item = dict(id=1, preset="layout", mockups={"Home": str(html)})
    item.update(ui_mockups.shoot_mockups(ui_improve.Worker(world.repo, run), run, item, folder))
    files = ui_adopt.adopted_mockups(world.repo, run, item)
    fields = ui_adopt.landing_mockup(world.repo, run, item, files)(spec["done"][0])
    adopted = folder / "adopted"
    manifest = adopted / "manifest.json"
    source = dict(focus="ui", run="run1", manifest_sha256=improvement.file_hash(manifest))
    specs.update("proj", "visual", source=source, **fields)
    monkeypatch.setattr(verify.secrets, "randbelow", lambda n: 12345678)
    Reviewer.replies = [lambda first, _: first + "\nVision 12345678 — Menu opens the dialog.\n"
                        "View 1 — Desktop navigation opens a modal.\nView 2 — Mobile shows the same controls.\n"
                        "View 3 — Sibling heading visible.\nView 4 — Sibling heading fits.\n새 발견 없음\n머지 허용"]
    done = looped("visual", seconds=100)
    assert done["state"] == "머지 가능", (done["stopped"], done.get("fault"))
    data, port = json.loads(launch_record.read_bytes())
    assert not Path(data).exists() and int(port) > 0
    live = world.tmp / "review" / "proj" / "1" / "ui-adoption" / head
    roots, note = chat_attachments.shared(done, path)
    assert set(roots) == {live, adopted} and all(str(p) in note for p in roots)
    assert Reviewer.made[0].rest["read_roots"] == roots
    report = json.loads((live / "report.json").read_bytes())
    prompt = order(world, 1, 1)
    assert "12345678" not in prompt
    assert all(x in prompt for x in ("1-1920.png", "1-375.png", "added display: none", "Missing design-system",
                                     "tokens.--ui-bg", "DIV.old", "save", "dead click: Dead", "closing"))
    assert len(report["views"]) == 4
    for row in report["views"]:
        assert row["live"] in prompt
        size = struct.unpack(">II", (live / row["live"]).read_bytes()[16:24])
        assert size in ((1920, 1080), (375, 812))
        if row["name"] == "Home":
            assert [c["label"] for c in row["clicks"]] == ["Menu", "Close", "Dead"]
            assert all(c["image"] in prompt for c in row["clicks"])
    digest = done["rounds"][0]["ui_digest"]
    base = report["base"]
    assert verify.current(done, head, base, digest)
    assert not verify.current(done, "a" * 40, base, digest)
    original = manifest.read_bytes()
    manifest.write_bytes(original + b" ")
    assert not verify.current(done, head, base, digest)
    manifest.write_bytes(original)
    (live / report["views"][0]["clicks"][0]["image"]).unlink()
    assert review_contract.merge_problem(world.repo, path, done, head, base)


def test_unconfirmed_vision_never_allows(world, monkeypatch):  # noqa: F811
    spec = pr_spec(world, "blind", 2, review_profile="ui_adoption")
    monkeypatch.setattr(verify, "capture", lambda *args: ("digest", ("12345678", 1)))
    monkeypatch.setattr(verify, "instructions", lambda *args: ["Open the PNG"])
    monkeypatch.setattr(verify, "current", lambda *args: True)
    Reviewer.replies = [lambda first, _: first + "\nVision 12345678 — Inspected.\n새 발견 없음\n머지 허용",
                        lambda first, _: first + "\nVision 87654321 — Done.\nView 1 — Checked.\n머지 허용"]
    done = looped(spec["id"])
    assert not done["rounds"] and "PNG inspection" in str(done["stopped"])


def test_action_marks_distinguish_visible_folded_and_optional():
    target = {"actions": [{"id": i, "do": key, "keys": [key]} for i, key in enumerate(
        ("testid:home", "label:help", "label:old"))]}
    marks = {"0": "keep", "1": "hide", "2": "drop"}
    before = {"elements": [[["testid:home"], True], [["href:/terms"], True]]}
    after = {"elements": [[["testid:home"], False]]}
    findings = verify.actions(target, marks, before, after, {"label:help"}, set())
    assert findings == ["Missing protected selector: href:/terms", "keep action not observed: testid:home"]


def test_cancelled_review_never_launches():
    halt = threading.Event()
    halt.set()
    with pytest.raises(ValueError, match="cancelled"):
        verify.capture(None, None, {}, "", "", [], halt)
