"""Lock a rendered visual anchor before spreading a design across screens."""
from __future__ import annotations

import difflib
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import frontend_design_skills, oneshot_ui_text, refactor, ui_actions, ui_candidates as c, ui_consistency, ui_improve as ui
from . import ui_mockup_audit, ui_mockups as mock, ui_sessions, ui_visual
from .ui_evidence import DIFF, requested_edits
from .ui_preview import representatives, select_keystone

FANOUT_WORKERS = 3
STATES_PER_TURN = 3  # Bound independent patch output, even when a window has dozens of states.
MAX_GATE_REPAIRS = 2


def pictures(shots, single=False):
    return list(dict.fromkeys(Path(shots[str(w)]) for w in ui.SEEN if str(w) in shots))[:1 if single else 2]


def _blockers(audit):
    blocked = [f for result in audit.values() if isinstance(result, dict)
               for f in result.get("floor", []) + result.get("craft", []) if mock.blocking(f)]
    return blocked + [f for f in audit.get("impeccable", []) if mock.blocking(f)]


def _platform_contract(state, screen):
    contract = state["contract"]
    local = state.get("kind_contracts", {}).get(screen.get("kind"))
    return {**local, "tokens": contract["tokens"]} if local else contract


def _spread_groups(level, progressive, completed):
    # Siblings share the reference and layout. Repairs still patch distinct documents.
    groups = {}
    for s in level:
        parent = s.get("state_of")
        shared = progressive and parent in completed
        groups.setdefault((shared, parent if shared else s["name"]), []).append(s)
    return groups


def contract_text(contract, screen, current="", *, same_kind=True):
    if not ui_consistency.shared_shell(screen):
        return "Keep the tokens. Use no app shell.\n" + (contract["tokens"] if contract["tokens"] not in current else "")
    if not same_kind:
        shell = {"android": "bottom-nav and mobile header", "desktop": "left-sidebar or top-bar",
                 "webapp": "responsive desktop and phone navigation"}[screen["kind"]]
        return (f"Copy #ui-design-tokens verbatim. Create a native {shell} for this platform. "
                "Use the reference only for visual identity. Do not copy its shell markup.\n" + contract["tokens"])
    blocks = [contract["tokens"], contract["shell_styles"], *contract["shell"].values()]
    return "\n".join(["Keep tokens and shell styles verbatim. Reuse the shell, changing active state and main content.",
                      *(block for block in blocks if block not in current)])


class Studio:
    def __init__(self, w, run, item):
        self.w, self.run, self.item = w, run, item
        self.screens = c.screens_of(run, item)
        self.state = dict(item.get("studio") or {})
        previous = self.state.get("keystone")
        self.progressive = run["candidates"].get("progressive")
        initial = representatives(self.screens) if self.progressive else [select_keystone(self.screens)]
        self.key = next((s for s in self.screens if s["name"] == previous), None) or initial[0]
        self.leads = {s["name"] for s in initial}
        self.batch = self.screens
        if self.progressive:
            scope = self.state.get("batch", self.leads)
            self.batch = [s for s in self.screens if s["name"] in scope]
        self.rounds = item.get("rounds") or []
        self.repair_only = (item.get("request") or {}).get("scope") == "problems"
        self.name = self.key["name"]
        root = ui.folder_of(w.repo.name, w.rid)
        self.folder = root / "candidates" / str(item["id"]) / str(len(self.rounds))
        self.draft = (self.folder if self.rounds else self.folder.parent) / "draft"
        # Round artifacts stay separate. A tool-free chat for the same candidate and screen can continue.
        self.path = self.folder.parent if self.progressive else mock.worktree_home(w.repo) / f"ui-mock-{w.rid}-{item['id']}"
        self.kept = mock._baseline(w)
        if meta := self.state.get("keystone_meta"):
            self.state.setdefault("direction", meta.get("direction") or meta["summary"])
        self.refs = self._reference_images()

    def _reference_images(self):
        refs = (self.item.get("concept") or {}).get("references") or []
        return [Path(r["shots"][k]) for k in ("1920", "375") for r in refs
                if (r.get("shots") or {}).get(k) and Path(r["shots"][k]).is_file()]

    def save(self, stage, **fields):
        self.state.update(stage=stage, keystone=self.name, screens_total=len(self.batch), **fields)
        self.state["screens_done"] = len(self.state.get("completed_screens", {}))
        c.put(self.w, self.run, self.item, studio=self.state)

    def folded(self, screens):
        return [f for s in screens for f in self.state["screen_meta"][s["name"]].get("folded") or []
                if f["action"] in {a["id"] for a in ui_actions.of(s)}]

    def _destinations(self, screen, targets, names, purposes):
        destinations = []
        for s in self.screens:
            if s.get("kind") != screen.get("kind"):
                continue
            related = s.get("state_of") in names or s["name"] == screen.get("state_of")
            if s not in targets and (related or ui_consistency.shared_shell(s) and not s.get("state_of")):
                dest = dict(name=s["name"], path=s["path"])
                if related and s["name"] in purposes:
                    dest["purpose"] = purposes[s["name"]]
                destinations.append(dest)
        return destinations

    def _turn_prompt(self, phase, targets, names, prompt, evolving):
        screen = targets[0]
        name = screen["name"]
        group = self.run["candidates"]
        depth = c.depth_of(group["depth"])
        themes = [dict(s, theme=mock._scheme(self.run, s, self.kept)) for s in targets]
        kept = {n: self.kept.get(n, {}).get(str(ui.KEPT_AT), {}) for n in names}
        purposes = {p["screen"]: p["purpose"] for p in group.get("purposes", [])}
        local = {n: purposes[n] for n in names if n in purposes}
        purpose = json.dumps(local, ensure_ascii=False) if len(targets) > 1 and local else local.get(name, "")
        identity = group.get("hold", "") if purpose else group["identity"]
        oneshot_extra = "".join(oneshot_ui_text.studio_context(meta, s) + "\n" for s in targets) if (meta := self.run.get("oneshot")) else ""
        # Only the winning direction is binding. The challenger still follows the original concept.
        plan = {} if evolving else self.state
        goal = c.aim({**self.item, "studio": plan}, True, locked_only=self.progressive)
        destinations = self._destinations(screen, targets, names, purposes)
        scope = ", ".join(f"{s['name']} at {s['path']} ({s.get('size') or 'desktop and phone'})" for s in targets)
        # Replaying the original diagnosis here can undo corrections already visible in the current HTML.
        diagnosis = ('Repair the current render only. No numbered findings supplied. Return "answers": [].'
                     if phase == "gate-repair" else
                     f"Verdict: {c.verdicts(targets)}\nFindings: {c.numbered(self.screens, targets)}")
        return (f"Candidate {self.item['id']}. Design only {scope}. Purpose: {purpose}\n"
                f"{oneshot_extra}"
                f"Identity: {identity}\nDepth {depth}: {c.DEPTHS[depth]}\n"
                f"Related views for context, not a menu checklist: {json.dumps(destinations, ensure_ascii=False)}\n"
                f"{c.theme_contract(themes, depth)}{goal}\n"
                f"{diagnosis}\n"
                f"{c.held_each(kept, self.run, targets)}\n{prompt}\n")

    def turn(self, phase, screen, prompt, images, previous=None, *siblings):
        if self.w.halt.is_set():
            raise refactor.Stop("cancelled")
        name = screen["name"]
        targets = [screen, *siblings]
        names = [s["name"] for s in targets]
        evolving = phase == "polish" and self.item.get("visual_review")
        task = self._turn_prompt(phase, targets, names, prompt, evolving)
        if phase != "gate-repair" and not frontend_design_skills.has_context(task):
            target_kinds = list(dict.fromkeys(s["kind"] for s in targets if s.get("kind"))) or list(
                (self.run.get("oneshot") or {}).get("kinds") or ())
            task += frontend_design_skills.design_context(target_kinds, path=self.path) + "\n"
        # Only this turn's explicit source is patchable. Saved views belong to the visible round.
        target = {**self.item, "views": {}, "mockups": {}}
        if previous:
            if phase == "gate-repair":
                target.update(mockups=previous, folded=self.folded(targets))
            else:
                target["mockups"] = dict.fromkeys(names, str(previous))
                current = screen["state_of"] if siblings else name
                task += f"Current screen `{current}`:\n```html\n{previous.read_text(encoding='utf-8')}\n```\n"
        if siblings:
            task += ("Patch each state's own document. Use the same responsive solution for shared controls. "
                     if phase == "gate-repair" else "Apply each patch independently to the same parent above. ")
            task += ("Never chain sibling edits. Return one named patch fence per state in this order: "
                     + ", ".join(f"`ui-patch:{n}`" for n in names)
                     + ". Then include a single combined metadata block. ")
        else:
            task += "Return " + (f"ui-patch:{name} or " if previous else "") + f"ui-mockup:{name} only, then ui-candidate metadata. "
        task += c.BLOCK
        if phase == "keystone" or evolving:
            task += (' Add "direction" to that JSON (up to 800 characters). Record the chosen motif, artwork, '
                     'type scale, spacing, materials, palette and first-use hierarchy for every subsequent view.')
        child = self.w.child(self.run)
        try:
            tools = "Read,Glob,Grep" if phase == "keystone" and not self.progressive and not self.run.get("oneshot") else ""
            value = mock.generated(child, self.run, target, targets, task, self.path,
                                   tuple(images[:ui.MAX_IMAGES]), tools,
                                   phase="studio:" + phase)
            return value.pop("html"), value
        finally:
            self.w.collect(child)

    def render(self, path, meta, prefix):
        target = {**self.item, **meta, "mockups": {self.name: str(path)}}
        return mock.shoot_mockups(self.w, self.run, target, self.draft, [self.key], draft=prefix, audit=True)

    def audited(self, path, meta, prefix):
        view = self.render(path, meta, prefix)
        audit = view["audits"]
        audit["impeccable"] = ui_mockup_audit.optional_impeccable_detect(
            self.path, path, self.key, ui_visual.widths(self.key), self.w.halt,
            color_scheme=mock._scheme(self.run, self.key, self.kept), status=audit)
        return view

    def design_brief(self, directions):
        prompt = ("Design one unmistakable visual identity. Make the first useful action obvious at a glance. "
                  "Start from the visitor's task at each size. On desktop, keep the controls grouped with their "
                  "subject. Use wide space for real content or a substantial visual, not oversized commands. "
                  "Build the concept into the actual work surface and the primary interaction. "
                  "Finish this screen and its reusable components. Keep only genuine top-level destinations, "
                  "once each. A newcomer should find the task in the working area without hunting through tabs. "
                  "Let the primary control visibly lead to a result. Design the first screen as carefully as "
                  "the richest workflow. Let real content carry the design when sample imagery is repetitive.")
        if directions:
            prompt += ("\nOther design directions (available previews attached last). Diverge in layout, hierarchy, "
                       "surface tone and navigation within the chosen depth.\n" + directions)
        return prompt

    def _draft_keystone(self, directions, original, anchors):
        self.save("keystone")
        prompt = self.design_brief(directions)
        html, meta = self.turn("keystone", self.key, prompt, original + self.refs[:4] + anchors)
        path = self.draft / "keystone-a.html"
        path.write_bytes(html[self.name].encode())
        view = self.audited(path, meta, "keystone-")
        self.state.pop("draft_taste", None)
        self.save("polish", draft_html=str(path), draft_shots=view["shots"], draft_audit=view["audits"], keystone_meta=meta,
                  direction=meta.get("direction") or meta["summary"])

    def _restore_keystone(self):
        state = self.state
        shots = pictures(state.get("keystone_shots") or {})
        if not shots or not all(p.is_file() for p in shots):
            view = self.render(Path(state["keystone_html"]), state["keystone_meta"], "keystone-locked-")
            self.save(state["stage"], keystone_shots=view["shots"])

    def lock(self, earlier):
        state = self.state
        if state.get("polished") and Path(state["keystone_html"]).is_file():
            self._restore_keystone()
            return
        original = pictures(self.key["shots"], self.key.get("size"))
        anchors = [p for e in earlier for p in pictures(e["shots"])]
        directions = "\n".join(f"Candidate {e['id']} ({e['name']}): {e['summary']}" for e in earlier)
        if not state.get("draft_html") or not Path(state["draft_html"]).is_file():
            self._draft_keystone(directions, original, anchors)
        draft = Path(state["draft_html"])
        visual = self.item.get("visual_review")
        shots = pictures(state.get("draft_shots") or {})
        if not shots or not all(p.is_file() for p in shots) or visual and len(shots) != len(ui_visual.widths(self.key)):
            if visual:
                view = self.audited(draft, state["keystone_meta"], "keystone-")
                state.pop("draft_taste", None)
                self.save("polish", draft_shots=view["shots"], draft_audit=view["audits"])
            else:
                view = self.render(draft, state["keystone_meta"], "keystone-")
                self.save("polish", draft_shots=view["shots"])
        audit = state["draft_audit"]
        blockers = _blockers(audit)
        taste = None
        if visual:
            draft_view = dict(shots=state["draft_shots"], audits=audit)
            if prior := state.get("draft_taste"):
                taste = ui_visual._taste(prior, cached=True)
            else:
                taste = ui_visual.keystone_review(self.w, self.run, self.item, self.key, draft_view, self.folder)
            self.save("polish", draft_taste=taste)
            if not blockers and taste["pass"]:
                return self.locked(draft, state["keystone_meta"], state["draft_shots"])
        pivoting = bool(taste and taste.get("verdict") == "pivot")
        inspect = "Inspect both sizes."
        layout = ("Review the desktop separately. Does it look like a stretched phone? "
                  "Keep the phone's best details intact. Preserve the strongest visual feature across both widths.")
        if size := self.key.get("size"):
            inspect = f"Inspect only the {size[0]}×{size[1]} render."
            layout = ("Check thumb reach, safe areas and readable touch targets." if size[0] < 768 else
                      "Check pointer states and use the window width for real work, avoiding stretched phone layouts.")
        if pivoting:
            # A tool-free builder may still remember the first draft's DOM in its warm session.
            ui_sessions.invalidate(self.w.repo.name, self.w.rid, self.item["id"])
            if not self.key.get("size"):
                layout = "Compose the desktop and phone independently around the same primary action."
            prompt = ("Creative Pivot. The director found an inverted mental model or a generic boxy layout. "
                      "The first images are evidence of what failed. Do NOT reproduce or patch the draft's DOM skeleton. "
                      "Reimagine the spatial composition from a clean slate around the protagonist task and aesthetic "
                      "thesis. Preserve only the strengths named in keep. Resolve every critique point and blocker. ")
        else:
            prompt = ("Repair the draft (first images). Compare the original, references and earlier design. "
                      "Fix every floor finding. Replace default form styling, balance whitespace with real domain "
                      "context, clarify title/body/metadata hierarchy, surface layers and hover, focus and active states. "
                      "Preserve what already works. ")
        prompt += (f"{inspect}\n"
                  "1. Trace the first action. After removing repeated shortcuts, keep the next step obvious. "
                  "Give the current location a single unmistakable marker. Make the next action read as an "
                  "invitation, never a second selected tab. Demote incidental status information.\n"
                  "2. Look at each render at thumbnail size. What makes this product recognizable? If the answer "
                  "is only a color or a tiny icon, develop the concept in the main content itself. Use the "
                  "product's subject matter, a purposeful visual composition or crafted artwork at a legible scale. "
                  "Keep dense tools and passive content functional. Remove filler.\n"
                  f"3. {layout} Compare the sizes of actions to their labels. Regroup disconnected controls and "
                  "secondary information around the task. Check full-size alignment, type, detail and crop. "
                  + ("Use the original concept as a starting point.\n" if taste else "Keep this direction through repairs.\n")
                  + directions + "\nAudit: " + json.dumps(blockers if taste else blockers or audit, ensure_ascii=False))
        if taste:
            prompt += ("\nLet the core task lead. Keep examples visibly subordinate, "
                       "remove wireframe clutter and competing controls, and balance negative space deliberately. "
                       "Preserve the strengths in keep. Address the director's critique and every blocker.\n"
                       + json.dumps(taste, ensure_ascii=False))
        images = pictures(state["draft_shots"]) + original + self.refs[:2] + anchors[:1]
        html, meta = self.turn("polish", self.key, prompt, images, None if pivoting else draft)
        if not taste:
            meta["answers"] = sorted(set(meta["answers"] + state["keystone_meta"]["answers"]))
        path = self.draft / ("keystone-b.html" if taste else "keystone-locked.html")
        path.write_bytes(html[self.name].encode())
        if not taste:
            view = self.render(path, meta, "keystone-locked-")
            return self.locked(path, meta, view["shots"])
        view = self.audited(path, meta, "keystone-b-")
        blockers_b = _blockers(view["audits"])
        if bool(blockers) == bool(blockers_b):
            pick = ui_visual.pairwise_pick(self.w, self.run, self.item, self.key, draft_view, view, self.folder)
            self.save("polish", keystone_pairwise=pick)
            prefer_b = pick["winner"] == "b"
        else:
            prefer_b = not blockers_b
        if not prefer_b:
            return self.locked(draft, state["keystone_meta"], state["draft_shots"])
        state["direction"] = meta.get("direction") or meta["summary"]
        self.locked(path, meta, view["shots"])

    def locked(self, path, meta, shots):
        html = path.read_text(encoding="utf-8")
        self.save("fanout" if len(self.batch) > 1 else "gate", polished=True, keystone_html=str(path),
                  keystone_shots=shots, contract=ui_consistency.extract_system_contract(html),
                  completed_screens={self.name: str(path)}, screen_meta={self.name: meta}, keystone_meta=meta)

    def _repair_inputs(self, batch, failing, prior, peer):
        sources, defects, images = {}, {}, []
        for s in batch:
            key = s["name"]
            view, issues = failing[key]
            sources[key] = view["mockup"]
            first = len(images) + 1
            images.extend(pictures(view.get("first_shots", view["shots"])))
            row = defects[key] = dict(images=list(range(first, len(images) + 1)), issues=issues)
            before = prior.get(key, {})
            if (before.get("reviewed") and before["reviewed"] != view.get("reviewed")
                    and before.get("reviewed_parent") == view.get("reviewed_parent")):
                row["avoid_reintroducing"] = {w: r["fix"] for w, r in before.get("visual", {}).items() if r.get("fix")}
            if peer.get("reviewed") and view.get("reviewed_parent") == peer["reviewed"]:
                row["preserve_role_changes"] = {w: r["role_changes"] for w, r in view.get("visual", {}).items()
                                                if r.get("role_changes")}
        return sources, defects, images

    def _repair_prompt(self, screen, base, hint, current, defects):
        parent_html = Path(base).read_text(encoding="utf-8") if base else ""
        contract = ui_consistency.extract_system_contract(parent_html) if base else _platform_contract(self.state, screen)
        prompt = hint + contract_text(contract, screen, current)
        if edits := requested_edits(self.item, defects):
            prompt += ("\nPreserve these user edits on each applicable layout. The pick width is only where "
                       "the issue was seen unless explicitly limited. Do not restore obsolete controls.\n"
                       + json.dumps(edits, ensure_ascii=False))
        if base and any(i.get("kind") in ("state_layout", "state_type") for d in defects.values() for i in d["issues"]):
            # The current HTML is already supplied. Only show differing lines from the parent.
            diff = difflib.unified_diff(current.splitlines(), parent_html.splitlines(), n=1, lineterm="")
            changes = "\n".join(line for line in diff if not line.startswith("-"))
            if changes:
                prompt += (f"\nRead-only excerpts of {screen.get('state_of')}. + lines show the parent's version. "
                           "Keep its shared layout and typographic rules. Remove conflicting state overrides "
                           "instead of adding compensating offsets. Preserve this state's own data and actions.\n"
                           + changes[:DIFF])
        prompt += ("\nUse a minimal patch for these defects. Keep signature art and scope. Correct the hierarchy "
                   "where the review calls for it. Preserve unaffected breakpoints, visible actions, "
                   "labels and initial disclosure states. Do not invent "
                   "controls or content. To promote a destination, move or restyle its existing action. "
                   "Never duplicate it across navigation and content, even if the review suggests a new link. "
                   "Keep one current-location marker. A suggested fix is only one option. If it would "
                   "reintroduce a previous defect, find a different treatment that solves both. Fit labels "
                   "and example values without clipping, shrinking text or displacing adjacent controls. "
                   "If a suggestion asks for unavailable data, solve the underlying "
                   "problem with the information present. For missing actions, check every affected width from a fresh "
                   "load. Use a single, reachable opener. Preserve required keys even if the review "
                   "suggests a rename. When text: is the sole key, fit its full wording. Keep shared "
                   "actions at their parent size and position. Avoid interactions that immediately close on scroll "
                   "or focus. Preserve the recorded task-specific differences. Failing renders first, "
                   "then references. The original image for a state determines which tasks are available. "
                   "Image numbers start at one.\n")
        return prompt

    def spread(self, targets, failing=None, views=None):
        state = self.state
        repair = failing is not None
        if views is None:
            views = self.item.get("views") or {}
        # A follow-up correction must not undo the last one. User edits and new parents reset this context.
        prior = {}
        if self.repair_only and len(self.rounds) > 1 and (self.rounds[-1].get("request") or {}).get("scope") == "problems":
            prior = self.rounds[-2].get("views") or {}

        def repair_batch(batch, peer, base, anchor, hint):
            screen, *siblings = batch
            sources, defects, images = self._repair_inputs(batch, failing, prior, peer)
            current = Path(sources[screen["name"]]).read_text(encoding="utf-8")
            prompt = self._repair_prompt(screen, base, hint, current, defects)
            images.extend(anchor)
            for s in batch:
                if base and (original := pictures(s.get("shots", {}), single=True)):
                    images.extend(original)
                    defects[s["name"]]["original"] = len(images)
            prompt += json.dumps(defects, ensure_ascii=False)
            return self.turn("gate-repair", screen, prompt, images, sources, *siblings)

        def new_batch(batch, base, anchor, hint):
            screen, *siblings = batch
            kind = screen.get("kind")
            same_kind = kind == self.key.get("kind") or kind in state.get("kind_contracts", {})
            prompt = ("The current HTML below is the accepted parent state. Return a minimal ui-patch for each "
                      "new state. Keep its tokens, shell and data-ui-part names for unchanged regions. "
                      "Keep unchanged controls in place. Show the requested state on load. Do not modify the parent." if base else
                      contract_text(_platform_contract(state, screen), screen, same_kind=same_kind))
            prompt += "\n" + hint + ("Reference first, then " if anchor else "") + "original screens in order."
            images = anchor + [p for s in batch for p in pictures(s["shots"], s.get("size"))] + self.refs[:2]
            lead = self.progressive and screen["name"] in self.leads
            if lead:
                prompt += ("\nThis is a second representative workflow. Give its central task as much craft as "
                           "the entry screen. Check actual repeated, missing or short data before choosing "
                           "what to enlarge. Preserve the strongest action and a recognizable visual idea.")
            return self.turn("workflow" if lead else "fanout", screen, prompt, images,
                             Path(base) if base else None, *siblings)

        def build(screen, *siblings):
            name = screen["name"]
            parent = screen.get("state_of")
            base = state.get("completed_screens", {}).get(parent)
            # Keep the reference and the supplied HTML from the same window.
            reference = parent if base else self.name
            peer = views.get(reference, {})
            shots = peer.get("first_shots") or peer.get("shots") or (
                state["keystone_shots"] if reference == self.name else {})
            anchor = [] if reference == name or reference in (failing or {}) else pictures(shots, screen.get("size"))
            hint = f"Reference images show `{reference}`. Preserve its unaffected layout. " if anchor else ""
            if base:
                hint += ("Keep shared data-ui-part controls in the same positions, sizes and type at each width. "
                         "Keep their identifiers. Reuse the layout, not the parent's task or restrictions. "
                         "When capabilities change, replace obsolete guidance in place with useful content. "
                         "Give the available task priority through contrast and grouping. ")
            batch = (screen, *siblings)
            if repair:
                html, meta = repair_batch(batch, peer, base, anchor, hint)
            else:
                html, meta = new_batch(batch, base, anchor, hint)
            # Save every valid result before asking for an omitted state on its own.
            for s in batch:
                if s["name"] in html:
                    save(s, html[s["name"]], meta)
            for s in batch:
                if s["name"] not in html:
                    build(s)

        def save(screen, html, meta):
            name = screen["name"]
            suffix = "-retry" if name in state.get("repaired_screens", []) else ""
            path = self.draft / ("repairs" if repair else "screens") / f"{self.screens.index(screen)+1}{suffix}.html"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(html.encode())
            with ui._files:
                if repair:
                    view = failing[name][0]
                    meta = dict(meta, answers=sorted(set(meta["answers"] + state["screen_meta"][name]["answers"])))
                    if name == self.name:
                        state["keystone_meta"] = meta
                    if not self.progressive and view.get("reviewed"):
                        state.setdefault("repair_inputs", {})[name] = view["reviewed"][0]
                    state.setdefault("repaired_screens", []).append(name)
                state["completed_screens"][name] = str(path)
                state["screen_meta"][name] = meta
                self.save("repair" if repair else "fanout")

        # Signal failure before this thread can pick up another queued screen.
        failed = threading.Event()

        def guarded(batch):
            if failed.is_set():
                return
            try:
                build(*batch)
            except BaseException:
                failed.set()
                raise

        futures = []
        with ThreadPoolExecutor(max_workers=FANOUT_WORKERS) as pool:
            try:
                todo = {s["name"]: s for s in targets}
                # Reuse the visible round's platform shell, or establish it before building its siblings.
                for kind in dict.fromkeys(s.get("kind") for s in targets):
                    if kind == self.key.get("kind") or kind in state.get("kind_contracts", {}):
                        continue
                    group = [s for s in self.batch if s.get("kind") == kind and ui_consistency.shared_shell(s)]
                    ready = [s for s in group if s["name"] in state["completed_screens"] and (repair or s["name"] not in todo)]
                    pending = [s for s in group if s["name"] in todo]
                    if not (ready or pending):
                        continue
                    first = select_keystone(ready or pending)
                    if not ready and not repair:
                        build(todo.pop(first["name"]))
                    html = Path(state["completed_screens"][first["name"]]).read_text(encoding="utf-8")
                    state.setdefault("kind_contracts", {})[kind] = ui_consistency.extract_system_contract(html)
                while todo:
                    level = [s for s in todo.values() if s.get("state_of") not in todo]
                    if not level:
                        raise refactor.Stop("format", "세부 화면의 상위 화면 관계가 순환합니다.")
                    groups = _spread_groups(level, self.progressive, state.get("completed_screens", {}))
                    futures = [pool.submit(guarded, group[pos:pos + STATES_PER_TURN])
                               for group in groups.values() for pos in range(0, len(group), STATES_PER_TURN)]
                    for future in as_completed(futures):
                        future.result()
                    for s in level:
                        del todo[s["name"]]
            except BaseException:
                self.w.cancel()
                for future in futures:
                    future.cancel()
                raise

    def capture(self, views=None, targets=None):
        state = self.state
        html = {n: Path(p).read_text(encoding="utf-8") for n, p in state["completed_screens"].items()}
        folded = self.folded(self.batch)
        item = {**self.item, "sync_anchor": self.name, "folded": folded, "views": views,
                "mockups": mock.write_mockups(self.run, html, self.folder)}
        done = mock.shoot_mockups(self.w, self.run, item, self.folder, targets, audit=True,
                                  review_all=not self.progressive)
        for name, view in done["views"].items():
            done["views"][name] = {**view, "mockup": item["mockups"][name]}
        return dict(done, folded=folded)

    def repairs(self, done, attempt):
        failing = {}
        for name, view in done["views"].items():
            if self.rounds and not self.repair_only and name in self.item["mockups"]:
                continue  # Expanding must not silently rewrite the person's earlier choices.
            previous_repairs = self.state.get("repaired_screens", []).count(name)
            if previous_repairs > attempt:
                continue
            issues = [i for i in done["consistency"]["issues"] if i["severity"] == "critical" and i["screen"] == name]
            if previous_repairs:
                # Only retry a blocker on a changed render. Repeating an unchanged draft spends another turn for nothing.
                previous = self.state.get("repair_inputs", {}).get(name)
                if not previous or previous == view["reviewed"][0]:
                    continue
            issues.extend(f for f in view["findings"] if mock.blocking(f) or (not attempt and not self.progressive))
            if issues:
                failing[name] = view, issues
        return failing

    def _capture_changes(self):
        state = self.state
        existing = self.item.get("views") or {}
        added = [s for s in self.batch if s["name"] not in existing or s["name"] in state.get("repaired_screens", [])]
        if self.repair_only and not added:
            # A later edit can change the parent. Never rewrite a child on evidence from another pair.
            failing = self.repairs(self.item, 0)
            added = [s for s in self.batch if s["name"] in failing
                     and (parent := existing.get(s.get("state_of"), {}).get("reviewed"))
                     and existing[s["name"]].get("reviewed_parent") != parent]
        return self.item if self.repair_only and not added else self.capture(existing, added)

    def finish(self):
        state = self.state
        missing = [s for s in self.batch if not Path(state["completed_screens"].get(s["name"], "")).is_file()]
        if missing:
            self.save("fanout")
            self.spread(missing)
        self.save("gate")
        done = self._capture_changes()
        # Interactive previews return control after one correction. Unresolved issues still block adoption.
        for attempt in range(1 if self.progressive else MAX_GATE_REPAIRS):
            if state.get("gate_repaired") or not (failing := self.repairs(done, attempt)):
                continue
            self.save("repair")
            targets = [s for s in self.screens if s["name"] in failing]
            self.spread(targets, failing, done["views"])
            self.save("gate")
            done = self.capture(done["views"], targets)
        if done is self.item:
            raise refactor.Stop("format", "이 문제는 보정할 위치를 직접 지정해 주세요.")
        repaired = bool(state.get("repaired_screens"))
        if repaired:
            done["consistency"]["repaired"] = True
        meta = state["keystone_meta"]
        summaries = [meta["summary"], *(state["screen_meta"][s["name"]]["summary"] for s in self.batch)]
        done.update(label=meta["label"], summary="\n".join(dict.fromkeys(summaries))[:1200],
                    answers=sorted({n for m in state["screen_meta"].values() for n in m["answers"]}))
        studio = dict(stage="done", keystone=self.name, polished=True, repaired=repaired, direction=state["direction"],
                      screens_done=len(self.batch), screens_total=len(self.screens))
        for key in ("draft_taste", "keystone_pairwise"):
            if key in state:
                studio[key] = state[key]
        status = state.get("draft_audit", {}).get("impeccable_status")
        if status:
            studio["impeccable_status"] = status
        done["problems"] = mock.remaining_problems(done)
        one = dict(n=len(self.rounds), request=self.item.get("request"), composition=self.item.get("composition"), **done)
        c.put(self.w, self.run, self.item, studio=studio, state="done", rounds=[*self.rounds, one], **done)


def build_queued(w, run, queued):
    events = [threading.Event() for _ in queued]
    anchors = {}
    parallel = run["candidates"].get("progressive") and all(i.get("concept") for i in queued)

    def build(index, item):
        try:
            studio = Studio(w, run, item)
            if index and not parallel:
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
            if parallel:
                earlier.extend(dict(id=e["id"], name=studio.name, summary=e["concept"]["line"], shots={})
                               for e in queued if e["id"] != item["id"])
            else:
                earlier.extend(anchors[e["id"]] for e in queued[:index])
            (studio.draft / "screens").mkdir(parents=True, exist_ok=True)
            try:
                if not studio.progressive:
                    mock.bare_checkout(w.repo, studio.path, run["base"])
                studio.lock(earlier)
                anchors[item["id"]] = dict(id=item["id"], name=studio.name,
                                           summary=studio.state["keystone_meta"]["summary"],
                                           shots=studio.state["keystone_shots"])
                events[index].set()
                studio.finish()
            finally:
                ui_sessions.invalidate(w.repo.name, w.rid, item["id"])
                if not studio.progressive:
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
