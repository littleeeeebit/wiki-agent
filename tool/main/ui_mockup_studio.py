"""Lock a rendered visual anchor before spreading a design across screens."""
from __future__ import annotations

import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import oneshot_ui_text, refactor, ui_actions, ui_candidates as c, ui_consistency, ui_improve as ui
from . import ui_mockup_audit, ui_mockups as mock

FANOUT_WORKERS = 3
MAX_POLISH_PASSES = 1
MAX_GATE_REPAIRS = 2


def select_keystone(screens):
    pool = [s for s in screens if ui_consistency.shared_shell(s)] or screens
    bases = [s for s in pool if not s.get("state_of")] or pool
    states = Counter(s["state_of"] for s in pool if s.get("state_of"))
    return max(bases, key=lambda s: (bool(s.get("primary")), states[s.get("name")], s.get("surface") != "passive",
                                     len(ui_actions.of(s)) if s.get("kept") else 0, s.get("path") == "/",
                                     len(s.get("findings") or []) + len(ui_actions.of(s))))


def numbered_for(screens, targets):
    return "\n".join(f"{i}. [{f['tier']}] {f['what']} {f.get('fix', '')}"
                     for i, (s, f) in enumerate(((s, f) for s in screens for f in s["findings"]), 1)
                     if s in targets) or "(none)"


def pictures(shots, single=False):
    return list(dict.fromkeys(Path(shots[str(w)]) for w in ui.SEEN if str(w) in shots))[:1 if single else 2]


def contract_text(contract, screen):
    if not ui_consistency.shared_shell(screen):
        return "Copy these tokens verbatim. Use no app shell.\n" + contract["tokens"]
    return "\n".join(["Copy tokens and shell styles verbatim. Reuse the shell, changing active state and main content.",
                      contract["tokens"], contract["shell_styles"], *contract["shell"].values()])


class Studio:
    def __init__(self, w, run, item):
        self.w, self.run, self.item = w, run, item
        self.screens = c.screens_of(run)
        self.state = dict(item.get("studio") or {})
        previous = self.state.get("keystone")
        self.key = next((s for s in self.screens if s["name"] == previous), None) or select_keystone(self.screens)
        self.name = self.key["name"]
        root = ui.folder_of(w.repo.name, w.rid)
        self.folder = root / "candidates" / str(item["id"]) / "0"
        self.draft = self.folder.parent / "draft"
        self.path = mock.worktree_home(w.repo) / f"ui-mock-{w.rid}-{item['id']}"
        self.kept = mock._baseline(w)
        if meta := self.state.get("keystone_meta"):
            self.state.setdefault("direction", meta.get("direction") or meta["summary"])
        refs = (item.get("concept") or {}).get("references") or []
        self.refs = [Path(r["shots"][k]) for k in ("1920", "375") for r in refs
                     if (r.get("shots") or {}).get(k) and Path(r["shots"][k]).is_file()]

    def save(self, stage, **fields):
        self.state.update(stage=stage, keystone=self.name, screens_total=len(self.screens), **fields)
        self.state["screens_done"] = len(self.state.get("completed_screens", {}))
        c.put(self.w, self.run, self.item, studio=self.state)

    def turn(self, phase, screen, prompt, images, previous=None):
        if self.w.halt.is_set():
            raise refactor.Stop("cancelled")
        name = screen["name"]
        group = self.run["candidates"]
        depth = c.depth_of(group["depth"])
        theme = mock._scheme(self.run, screen, self.kept)
        kept = {name: self.kept.get(name, {}).get(str(ui.KEPT_AT), {})}
        purpose = next((p["purpose"] for p in group.get("purposes", []) if p["screen"] == name), "")
        oneshot_extra = oneshot_ui_text.studio_context(meta, screen) + "\n" if (meta := self.run.get("oneshot")) else ""
        goal = c.aim({**self.item, "studio": self.state}, True)
        task = (f"Candidate {self.item['id']}. Design only {name} at {screen['path']} "
                f"({screen.get('size') or 'desktop and phone'}). Purpose: {purpose}\n"
                f"{oneshot_extra}"
                f"Identity: {group['identity']}\nDepth {depth}: {c.DEPTHS[depth]}\n"
                f"{c.theme_contract([{**screen, 'theme': theme}], depth)}{goal}\n"
                f"Verdict: {c.verdicts([screen])}\nFindings: {numbered_for(self.screens, [screen])}\n"
                f"{c.held_each(kept, self.run, [screen])}\n{prompt}\n")
        target = self.item
        if previous:
            target = {**target, "mockups": {name: str(previous)}}
            task += f"Current HTML:\n{previous.read_text(encoding='utf-8')}\nReturn ui-patch:{name} or "
        else:
            task += "Return "
        task += f"ui-mockup:{name} only, then ui-candidate metadata. " + c.BLOCK
        if phase == "keystone":
            task += (' Add "direction" to that JSON (up to 800 characters). Record the chosen motif, artwork, '
                     'type scale, spacing, materials, palette and first-use hierarchy for every subsequent view.')
        child = self.w.child(self.run)
        try:
            tools = "" if (previous or self.run.get("oneshot")) else "Read,Glob,Grep"
            value = mock.generated(child, self.run, target, [screen], task, self.path,
                                   tuple(images[:ui.MAX_IMAGES]), tools,
                                   phase="studio:" + phase)
            return value.pop("html")[name], value
        finally:
            self.w.collect(child)

    def render(self, path, meta, prefix):
        target = {**self.item, **meta, "mockups": {self.name: str(path)}}
        return mock.shoot_mockups(self.w, self.run, target, self.draft, [self.key], draft=prefix, audit=True)

    def design_brief(self, directions):
        routes = "\n".join(f"{s['name']} {s['path']}" for s in self.screens
                           if ui_consistency.shared_shell(s) and not s.get("state_of"))
        prompt = ("Design one unmistakable visual identity. Make the first useful action obvious at a glance. "
                  "Start from the visitor's task at each size. On desktop, keep the controls grouped with their "
                  "subject. Use wide space for real content or a substantial visual, not oversized commands. "
                  "Build the concept into the actual work surface and the primary interaction. "
                  "Finish this screen and its reusable components. Keep only genuine top-level destinations, "
                  "once each. Other app screens for context, never a menu checklist:\n" + routes)
        if directions:
            prompt += ("\nEarlier locked designs attached last. Diverge in layout topology, hierarchy, "
                       "surface tone and navigation within the chosen depth.\n" + directions)
        return prompt

    def lock(self, earlier):
        state = self.state
        if state.get("polished") and Path(state["keystone_html"]).is_file():
            shots = pictures(state.get("keystone_shots") or {})
            if not shots or not all(p.is_file() for p in shots):
                view = self.render(Path(state["keystone_html"]), state["keystone_meta"], "keystone-locked-")
                self.save(state["stage"], keystone_shots=view["shots"])
            return
        original = pictures(self.key["shots"], self.key.get("size"))
        anchors = [p for e in earlier for p in pictures(e["shots"])]
        directions = "\n".join(f"Candidate {e['id']} ({e['name']}): {e['summary']}" for e in earlier)
        if not state.get("draft_html") or not Path(state["draft_html"]).is_file():
            self.save("keystone")
            prompt = self.design_brief(directions)
            html, meta = self.turn("keystone", self.key, prompt, original + self.refs[:4] + anchors)
            path = self.draft / "keystone-a.html"
            path.write_bytes(html.encode())
            view = self.render(path, meta, "keystone-")
            audit = view["audits"]
            audit["impeccable"] = ui_mockup_audit.optional_impeccable_detect(
                self.path, path, self.key, ui.SEEN[:1] if self.key.get("size") else ui.SEEN, self.w.halt,
                color_scheme=mock._scheme(self.run, self.key, self.kept), status=audit)
            self.save("polish", draft_html=str(path), draft_shots=view["shots"], draft_audit=audit, keystone_meta=meta,
                      direction=meta.get("direction") or meta["summary"])
        shots = pictures(state.get("draft_shots") or {})
        if not shots or not all(p.is_file() for p in shots):
            view = self.render(Path(state["draft_html"]), state["keystone_meta"], "keystone-")
            self.save("polish", draft_shots=view["shots"])
        prompt = (f"Perform {MAX_POLISH_PASSES} visual critique and polish pass on the draft (first images). Compare the original, references "
                  "and earlier design. Fix every floor finding. Replace default form styling, balance whitespace "
                  "with real domain context, clarify title/body/metadata hierarchy, surface layers and hover, focus "
                  "and active states. Inspect both sizes. Resolve these even if the audit is clean:\n"
                  "1. Trace the first action. After removing repeated shortcuts, keep the next step obvious. "
                  "Give the current location a single unmistakable marker. Make the next action read as an "
                  "invitation, never a second selected tab. Demote incidental status information.\n"
                  "2. Look at each render at thumbnail size. What makes this product recognizable? If the answer "
                  "is only a color or a tiny icon, develop the concept in the main content itself. Use the "
                  "product's subject matter, a purposeful visual composition or crafted artwork at a legible scale. "
                  "Keep dense tools and passive content functional. Remove filler.\n"
                  "3. Review the desktop separately. Does it look like a stretched phone? Compare the sizes of "
                  "actions to their labels. Regroup disconnected controls and secondary information around the task. "
                  "Keep the phone's best details intact. Check full-size alignment, type, detail and crop. Preserve the strongest visual feature "
                  "across both widths and keep this direction through repairs.\n"
                  + directions + "\nAudit: " + json.dumps(state["draft_audit"], ensure_ascii=False))
        images = pictures(state["draft_shots"]) + original + self.refs[:2] + anchors[:1]
        html, meta = self.turn("polish", self.key, prompt, images, Path(state["draft_html"]))
        meta["answers"] = sorted(set(meta["answers"] + state["keystone_meta"]["answers"]))
        path = self.draft / "keystone-locked.html"
        path.write_bytes(html.encode())
        view = self.render(path, meta, "keystone-locked-")
        self.save("fanout" if len(self.screens) > 1 else "gate", polished=True, keystone_html=str(path),
                  keystone_shots=view["shots"], contract=ui_consistency.extract_system_contract(html),
                  completed_screens={self.name: str(path)}, screen_meta={self.name: meta}, keystone_meta=meta)

    def spread(self, targets, failing=None):
        state = self.state
        repair = failing is not None

        def build(screen):
            name = screen["name"]
            anchor = [] if name == self.name else pictures(state["keystone_shots"], screen.get("size"))
            prompt = contract_text(state["contract"], screen)
            base = state.get("completed_screens", {}).get(screen.get("state_of"))
            if base:
                prompt += ("\nReuse the following base HTML and its data-ui-part names for unchanged regions:\n"
                           + Path(base).read_text(encoding="utf-8"))
            if repair:
                view, issues = failing[name]
                prompt += ("\nRepair only these defects. Keep signature art and scope. Correct the hierarchy "
                           "where the review calls for it. Preserve unaffected breakpoints. Do not invent "
                           "controls or content. For missing actions, check every affected width from a fresh "
                           "load. Use a single, reachable opener and preserve the exact control keys including "
                           "the full text of text: keys. Avoid interactions that immediately close on scroll "
                           "or focus. The failing render is attached first.\n"
                           + json.dumps(issues, ensure_ascii=False))
                html, meta = self.turn("gate-repair", screen, prompt, pictures(view.get("first_shots", view["shots"])) + anchor,
                                       Path(view["mockup"]))
            else:
                prompt += "\nImages show locked anchor first, then the original screen and references."
                images = anchor + pictures(screen["shots"], screen.get("size")) + self.refs[:2]
                html, meta = self.turn("fanout", screen, prompt, images)
            suffix = "-retry" if name in state.get("repaired_screens", []) else ""
            path = self.draft / ("repairs" if repair else "screens") / f"{self.screens.index(screen)+1}{suffix}.html"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(html.encode())
            with ui._files:
                if repair:
                    meta["answers"] = sorted(set(meta["answers"] + state["screen_meta"][name]["answers"]))
                    if name == self.name:
                        state["keystone_meta"] = meta
                    if view.get("reviewed"):
                        state.setdefault("repair_inputs", {})[name] = view["reviewed"][0]
                    state.setdefault("repaired_screens", []).append(name)
                state["completed_screens"][name] = str(path)
                state["screen_meta"][name] = meta
                self.save("repair" if repair else "fanout")

        # Signal failure before this thread can pick up another queued screen.
        failed = threading.Event()

        def guarded(screen):
            if failed.is_set():
                return
            try:
                build(screen)
            except BaseException:
                failed.set()
                raise

        futures = []
        with ThreadPoolExecutor(max_workers=FANOUT_WORKERS) as pool:
            try:
                for is_state in (False, True):
                    futures = [pool.submit(guarded, s) for s in targets if bool(s.get("state_of")) == is_state]
                    for future in as_completed(futures):
                        future.result()
            except BaseException:
                self.w.cancel()
                for future in futures:
                    future.cancel()
                raise

    def capture(self, views=None, targets=None):
        state = self.state
        html = {n: Path(p).read_text(encoding="utf-8") for n, p in state["completed_screens"].items()}
        folded = [f for s in self.screens for f in state["screen_meta"][s["name"]].get("folded", [])
                  if f["action"] in {a["id"] for a in ui_actions.of(s)}]
        item = {**self.item, "sync_anchor": self.name, "folded": folded, "views": views,
                "mockups": mock.write_mockups(self.run, html, self.folder)}
        return dict(mock.shoot_mockups(self.w, self.run, item, self.folder, targets, audit=True, review_all=True),
                    folded=folded)

    def repairs(self, done, attempt):
        failing = {}
        for name, view in done["views"].items():
            previous_repairs = self.state.get("repaired_screens", []).count(name)
            if previous_repairs > attempt:
                continue
            issues = [i for i in done["consistency"]["issues"] if i["severity"] == "critical" and i["screen"] == name]
            if previous_repairs:
                # Only retry a blocker on a changed render. Repeating an unchanged draft spends another turn for nothing.
                previous = self.state.get("repair_inputs", {}).get(name)
                if not previous or previous == view["reviewed"][0]:
                    continue
            issues.extend(f for f in view["findings"] if not attempt or mock.blocking(f))
            if issues:
                failing[name] = view, issues
        return failing

    def finish(self):
        state = self.state
        missing = [s for s in self.screens if not Path(state["completed_screens"].get(s["name"], "")).is_file()]
        if missing:
            self.save("fanout")
            self.spread(missing)
        self.save("gate")
        done = self.capture()
        for attempt in range(MAX_GATE_REPAIRS):
            if state.get("gate_repaired") or not (failing := self.repairs(done, attempt)):
                continue
            self.save("repair")
            targets = [s for s in self.screens if s["name"] in failing]
            self.spread(targets, failing)
            self.save("gate")
            done = self.capture(done["views"], targets)
        repaired = bool(state.get("repaired_screens"))
        if repaired:
            done["consistency"]["repaired"] = True
        meta = state["keystone_meta"]
        summaries = [meta["summary"], *(state["screen_meta"][s["name"]]["summary"] for s in self.screens)]
        done.update(label=meta["label"], summary="\n".join(dict.fromkeys(summaries))[:1200],
                    answers=sorted({n for m in state["screen_meta"].values() for n in m["answers"]}))
        studio = dict(stage="done", keystone=self.name, polished=True, repaired=repaired, direction=state["direction"],
                      screens_done=len(self.screens), screens_total=len(self.screens))
        status = state.get("draft_audit", {}).get("impeccable_status")
        if status:
            studio["impeccable_status"] = status
        done["problems"] = mock.remaining_problems(done)
        one = dict(n=0, request=None, composition=self.item.get("composition"), **done)
        c.put(self.w, self.run, self.item, studio=studio, state="done", rounds=[one], **done)


def build_queued(w, run, queued):
    events = [threading.Event() for _ in queued]
    anchors = {}

    def build(index, item):
        try:
            studio = Studio(w, run, item)
            if index:
                if not studio.state:
                    studio.save("keystone", waiting=True)
                while not events[index - 1].wait(.1):
                    if w.halt.is_set():
                        raise refactor.Stop("cancelled")
                if w.halt.is_set():
                    raise refactor.Stop("cancelled")
                if queued[index - 1]["id"] not in anchors:
                    return
            studio.state.pop("waiting", None)
            earlier = [dict(id=e["id"], name=studio.name, summary=e.get("summary", ""),
                            shots=c.views(e, studio.screens).get(studio.name, {}).get("shots", {}))
                       for e in c.before(run, item)]
            earlier.extend(anchors[e["id"]] for e in queued[:index])
            (studio.draft / "screens").mkdir(parents=True, exist_ok=True)
            try:
                mock.bare_checkout(w.repo, studio.path, run["base"])
                studio.lock(earlier)
                anchors[item["id"]] = dict(id=item["id"], name=studio.name,
                                           summary=studio.state["keystone_meta"]["summary"],
                                           shots=studio.state["keystone_shots"])
                events[index].set()
                studio.finish()
            finally:
                ui.dropped(w.repo, studio.path)
        finally:
            events[index].set()

    if len(queued) == 1:
        try:
            return build(0, queued[0])
        except BaseException:
            w.cancel()
            raise
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(build, i, item) for i, item in enumerate(queued)]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            w.cancel()
            raise
