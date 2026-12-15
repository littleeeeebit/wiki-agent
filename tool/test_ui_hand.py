"""`[화면 개선]` step 12 (`docs/plans/ui-improve/0-overview.md`): what the person adds by hand — a purpose line, a
reference site, two candidates mixed into one more, and one part of another candidate taken into this one."""

import subprocess
from unittest.mock import patch

from main import query, ui_candidates, ui_hand, ui_improve
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def patched(tmp_path, repo):
    stack = [patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(query, "current_repo", return_value=repo)]
    stack += [patch.object(m, "current_repo", return_value=repo) for m in (ui_candidates, ui_hand, ui_improve)]
    return stack


def test_direction_boxes_and_draft_marks(tmp_path):
    repo = _repo(tmp_path)
    web, url = client(), "/api/ui/runs/run-0001"
    stack = patched(tmp_path, repo)
    for p in stack:
        p.start()
    try:
        shots = ui_improve.folder_of(repo.name, "run-0001") / "shots"
        shots.mkdir(parents=True)
        pc, phone = shots / "1920.png", shots / "375.png"
        for picture in (pc, phone):
            picture.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(8) + (200).to_bytes(4, "big") + (400).to_bytes(4, "big"))
            ui_improve.improvement.atomic(picture.with_suffix(".boxes.json"), [
                [0, 0, 200, 400, "", "div", "Go", ""], [20, 40, 40, 40, "", "button", "Go", ""],
                [0, 390, 50, 20, "", "input", "", '<input name="size">'],
                [0, 10, 20, 16, "", "label", "CFG", "<label>CFG</label>"],
                [0, 30, 80, 32, "", "input", "CFG", '<input class="truncated']])
        actions = [{"id": 1, "keys": ["text:Go", "name:size"]}, {"id": 2, "keys": ["id:x", "label:CFG"]}]
        screen = {"name": "Home", "shots": {"1920": str(pc), "375": str(phone)}, "composition": {"actions": actions}}
        ai = {"1": "hide", "2": "keep"}
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "waiting", "phase": "presets", "screens": [screen],
            "candidates": {"screens": ["Home"], "concepts": [{}], "marks": ai, "ai_marks": ai}})
        ui_improve.improvement.atomic(ui_improve.folder_of(repo.name, "run-0001") / "kept.json", {"Home": {
            "1920": {"elements": [[["text:Go"], True], [["name:size"], True], [["id:x"], False]],
                     "element_boxes": [[0, 0, 20, 40], [100, 200, 20, 40], None]},
            "375": {"elements": [[["name:size"], True], [["text:Go"], True], [["id:x", "label:CFG"], True]]}}})
        data = web.get(url + "/action-boxes").json()["screens"]["Home"]
        assert data["visible_at"] == {"1": ["1920", "375"], "2": ["375"]}
        assert data["widths"]["1920"] == {"size": [200, 400], "actions": {"1": [[0, 0, .1, .1], [.5, .5, .1, .1]]}}
        assert data["widths"]["375"]["actions"]["1"] == [[0, .975, .25, .025], [.1, .1, .2, .1]]
        assert data["widths"]["375"]["actions"]["2"] == [[0, .075, .4, .08]]
        outside = tmp_path / "outside.png"
        outside.write_bytes(pc.read_bytes())
        wrong = shots / "wrong.jpg"
        wrong.write_bytes(pc.read_bytes())
        pc.write_bytes(bytes(16) + pc.read_bytes()[16:])
        for paths in ({"1920": str(outside), "375": None}, {"1920": str(pc), "375": str(wrong)}):
            ui_improve.update(repo.name, "run-0001", screens=[{**screen, "shots": paths}])
            response = web.get(url + "/action-boxes")
            assert response.status_code == 200
            assert response.json()["screens"]["Home"]["widths"] == {}
        draft = {"1": "keep", "2": "drop"}
        assert web.put(url + "/candidates/marks", json={"marks": {}}).status_code == 400
        assert web.put(url + "/candidates/marks", json={"marks": draft}).status_code == 200
        saved = ui_improve.load(repo.name, "run-0001")["candidates"]
        assert saved["marks"] == draft and saved["ai_marks"] == ai
        ui_improve.update(repo.name, "run-0001", phase="build")
        assert web.put(url + "/candidates/marks", json={"marks": ai}).status_code == 409
    finally:
        for p in stack:
            p.stop()


def test_the_person_corrects_a_purpose_and_adds_a_reference_site_only_at_the_direction(tmp_path):
    repo = _repo(tmp_path)
    web, url = client(), "/api/ui/runs/run-0001/candidates"
    concept = {"name": "c1", "label": "l", "line": "l", "pc": "p", "phone": "p",
               "references": [{"url": "https://example.com/1", "take": "t", "shots": {"1920": "a.png"}}]}
    shot = {"1920": "r-1920.png", "375": "r-375.png"}
    stack = patched(tmp_path, repo)
    for p in stack:
        p.start()
    try:
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "running", "phase": "identity", "screens": [],
            "candidates": {"screens": ["Home"], "depth": "recompose", "identity": "", "items": []}})
        purpose = {"screen": "Home", "purpose": " Find an order fast "}
        assert web.put(url + "/purpose", json=purpose).status_code == 409   # not at the direction yet
        ui_improve.update(repo.name, "run-0001", state="waiting", phase="presets", candidates={
            "screens": ["Home"], "depth": "recompose", "items": [], "concepts": [concept], "hold": "#222",
            "purposes": [{"screen": "Home", "purpose": "old"}], "identity": "`Home`: old Held: #222"})
        assert web.put(url + "/marks", json={"marks": {}}).status_code == 409
        assert web.post(url + "/concepts", json={"marks": {}}).status_code == 409
        assert "marks" not in ui_improve.load(repo.name, "run-0001")["candidates"]
        assert web.put(url + "/purpose", json={**purpose, "screen": "Nope"}).status_code == 400
        assert web.put(url + "/purpose", json={**purpose, "purpose": "  "}).status_code == 400
        c = web.put(url + "/purpose", json=purpose).json()["candidates"]
        # Every builder keeps the corrected line: the identity is written from it again.
        assert c["purposes"] == [{"screen": "Home", "purpose": "Find an order fast", "typed": True}]
        assert c["identity"] == "`Home`: Find an order fast Held: #222"

        def shoot(w, concepts, folder, shots=shot):
            assert folder.name.startswith("added-")   # never over the concept turn's own pictures, nor another's
            return [{**k, "references": [{**r, "shots": shots, **({} if shots else {"fault": "1920px — Error x"})}
                                         for r in k["references"]]} for k in concepts]

        ref = {"url": "https://linear.app/settings", "concept": 0}
        assert web.post(url + "/references", json={**ref, "url": "linear.app"}).status_code == 422
        assert web.post(url + "/references", json={**ref, "concept": 1}).status_code == 400
        assert web.post(url + "/references", json={**ref, "url": concept["references"][0]["url"]}).status_code == 409
        with patch.object(ui_candidates, "referenced", lambda w, k, f: shoot(w, k, f, {})):
            refused = web.post(url + "/references", json=ref)
        assert refused.status_code == 422 and "Error x" in refused.json()["detail"]   # not added
        blocked = [{"references": [{"shots": {}, "issues": ["bot_challenge"]}]}]
        with patch.object(ui_candidates, "referenced", return_value=blocked):
            refused = web.post(url + "/references", json=ref)
        assert refused.status_code == 422 and "bot_challenge" in refused.json()["detail"]
        with patch.object(ui_candidates, "referenced", shoot):
            c = web.post(url + "/references", json=ref).json()["candidates"]
        assert c["concepts"][0]["references"][1] == {"url": ref["url"], "take": "", "shots": shot, "added": True}

        def asked_again(w, concepts, folder):   # the direction asked again while the page was being shot
            ui_improve.update(repo.name, "run-0001", candidates={**c, "concepts": [{**concept, "name": "c9"}]})
            return shoot(w, concepts, folder)

        with patch.object(ui_candidates, "referenced", asked_again):
            assert web.post(url + "/references", json={**ref, "url": "https://github.com/x"}).status_code == 409
        assert len(ui_improve.load(repo.name, "run-0001")["candidates"]["concepts"][0]["references"]) == 1
        ui_improve.update(repo.name, "run-0001", phase="build", state="running")
        assert web.post(url + "/references", json=ref).status_code == 409   # the candidates are under way
    finally:
        for p in stack:
            p.stop()


def test_two_candidates_mix_into_one_more_and_a_part_of_one_goes_into_the_other(tmp_path):
    repo = _repo(tmp_path)
    web, url = client(), "/api/ui/runs/run-0001/candidates"
    base = git(repo, "rev-parse", "HEAD")
    commits = {}
    for n, text in ((1, "list"), (2, "cards")):   # each candidate's change on its own branch
        git(repo, "checkout", "-q", "-b", f"cand-{n}", base)
        (repo / "index.html").write_text(f"<main>{text}</main>\n", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", text)
        commits[n] = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    shots = {"1920": "p.png", "375": "f.png"}
    items = [{"id": n, "preset": "concept", "state": "done", "commit": commits[n], "summary": f"s{n}", "shots": shots}
             for n in (1, 2)] + [{"id": 3, "preset": "concept", "state": "dropped"}]
    stack = [*patched(tmp_path, repo), patch.object(ui_improve, "launch")]
    launch = [p.start() for p in stack][-1]
    try:
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "done", "phase": "done", "base": base, "branch": "main",
            "screens": [{"name": "Home", "path": "/", "shots": shots, "findings": [], "kept": {}}],
            "candidates": {"screens": ["Home"], "depth": "recompose", "identity": "i", "items": items, "focus": 1}})
        for bad in ([1], [1, 1], [1, 3], [1, 9]):
            assert web.post(url + "/mix", json={"ids": bad}).status_code in (400, 422)
        got = web.post(url + "/mix", json={"ids": [2, 1]}).json()
        mixed = got["candidates"]["items"][-1]
        assert (mixed["id"], mixed["preset"], mixed["mix"], got["phase"]) == (4, "mix", [2, 1], "build")
        assert got["candidates"]["focus"] is None and launch.call_count == 1   # back to comparing
        # The builder reads both changes and keeps each one's best, never told to differ from them; a revision of it
        # reads the brief alone.
        assert "<main>cards</main>" in mixed["diffs"] and "<main>list</main>" in mixed["diffs"]
        text = ui_candidates.build_text(got, ui_candidates.screens_of(got), mixed, {}, ui_candidates.before(got, mixed))
        assert "<main>cards</main>" in text and "different composition" not in text
        assert ui_candidates.aim(mixed) == mixed["brief"] and "diff" not in mixed["brief"]
        # Its two sources' pictures come first among the earlier candidates', so the picture cap keeps them.
        three = {**got, "candidates": {**got["candidates"], "items": [
            {"id": n, "state": "done"} for n in (1, 2, 3)] + [{**mixed, "mix": [3, 2]}]}}
        assert [i["id"] for i in ui_candidates.before(three, three["candidates"]["items"][-1])] == [2, 3, 1]

        ui_improve.update(repo.name, "run-0001", state="done", phase="done", candidates={
            **got["candidates"], "items": items})
        take = {"source": 2, "part": "the status cards"}
        assert web.post(url + "/1/revise", json={"take": {**take, "source": 1}}).status_code == 400   # itself
        assert web.post(url + "/1/revise", json={"take": {**take, "source": 3}}).status_code == 400   # dropped
        assert web.post(url + "/1/revise", json={"take": {**take, "part": ""}}).status_code == 422
        assert web.post(url + "/1/revise", json={"take": {**take, "part": "   "}}).status_code == 400
        item = web.post(url + "/1/revise", json={"take": take}).json()["candidates"]["items"][0]
        brought = item["request"]["take"]
        assert (brought["source"], brought["part"], brought["summary"]) == (2, "the status cards", "s2")
        assert brought["shots"] == ["p.png", "f.png"] and "<main>cards</main>" in brought["diff"]
        run = ui_improve.load(repo.name, "run-0001")
        said = ui_candidates.revise_text(run, ui_candidates.screens_of(run), item, {})
        assert "Bring in from candidate 2 only this part: the status cards" in said and "s2" in said
        assert "(only the part below)" in said and "(only the pins)" not in said
    finally:
        for p in stack:
            p.stop()
