# ui-improve — diagnose a project's existing screens and let a person compare, revise and apply improvements

What was decided with the owner is under "Decided with the owner"; the text
follows those decisions.

## Live diagnosis (2026-12-12)

The preview and the eight-width diagnosis run the route's preparation in
Playwright and keep that tab open for `impeccable detect --cdp`. A localhost
DevTools port belongs to one temporary Chromium profile. An ambiguous tab
fails the check. The diagnostic waits for fonts, image decoding and stable
layout frames. A live event stream such as `/api/loops/events` can stay open.
The route's `ready` script must wait for the actual control or data it needs.
The driver allows 15 seconds, extended to 45 only with same-origin fetch or
XHR requests still pending. An open event stream earns no extension. A failed
request together with a visible alert can end the wait early. Diagnostics
include the method, path and status, omitting the URL query and response body.
Page messages and capture exceptions are scrubbed before recording them.
The driver checks for cancellation between polls, at most one second apart.

Preview, diagnosis and live candidates set `WIKI_ROOT` to their own checkout
and both wiki data and user homes to the temporary app directory. This keeps
the graph generator and map API on the same file. For wiki-agent itself,
the temporary work logs contain example completed, failed, stopped and
interrupted executions. No history is copied from the owner's data.
The temporary onboarding file selects a synthetic provider so the usage
panel never requests the default CLI account's limits or reset time.

The preview saves the picture and the scan outcome separately per width.
The person can inspect and select pictures as they arrive. A failed width
shows its reason and can be retried with the same proposal. Resuming skips
successful widths whose images still exist. Editing the proposal invalidates
the preview. Confirmation requires completed previews with pictures and scans
for every selected width. Unselected failures do not block confirmation.
An HTTP error on the main document requires a retry, including when an
older preview saved the error as a finding. Optional API errors can coexist
with a successful capture.
The full diagnosis records each capture and then its scan. On resume it
reuses a completed width only if the checkout, base, profile, selection,
viewport settings, detector and recognized Vite build after launch still
match. Both the PNG and the file containing findings and the kept record
must pass their hash checks. Older PNGs without these
records are measured again. Critique waits for all selected widths.
Before critique, the worker reconstructs the aggregate from verified pairs.
It makes one repair pass for missing or damaged pairs and checks again
before sending any images. Older runs with no checkpoints can use their
intact aggregate and pictures.
The two preview widths can use separate Chromium instances when at least
four logical CPUs and 4 GiB of free memory are available and CPU use is below
70 percent. Playwright stays on its owner thread. Only detector processes
run in parallel, with at most two per preview.

The same project path and Git commit can reuse a previously tested proposal.
The start card offers fresh discovery. Every preview still renders the app.
The base worktree can reuse an intact `web/dist` for a recognized, fail-checked
Vite build on a subsequent launch. Other commands run unchanged. The Windows
engine can run directly from the npm cache after its pinned SHA-256 matches.

## HTML mockup architecture (2026-12-08)

The owner compares designs and refines one before commissioning implementation.
The PC viewport is 1920 × 1080 (16:9); phone is 375 × 812. Fixed host windows
retain their declared dimensions. Every preview is aspect-locked, with top-aligned
full-width screenshots and a scrolling lightbox for full-page images. Comparison
uses responsive columns rather than squeezing all candidates into narrow strips.

Stages 1 and 2 keep read-only real-app diagnosis at eight widths, the kept record,
actions and keep/hide/drop marks. The critic and references use 1920 and 375.
Stage 3 supersedes the source-editing candidate architecture described in the
historical records below: two queued candidates generate self-contained HTML5
mockups concurrently, using detached read-only source checkouts with no install
copying, candidate branches, app launches, repair loops or detector runs. One
headless browser captures the local HTML at both viewports, with external requests
blocked, element boxes, overflow findings and informative action fates.

Stage 4 opens the HTML immediately in a sandboxed interactive iframe. Right-click
targets an element or list, adds a pin or requests three localized HTML variants.
Revisions embed current HTML and use tool-less ui-patch or ui-mockup responses;
pin/target-only requests update just the named screens. Other screenshots and
boxes remain available. Rounds snapshot all HTML; restore references an immutable
saved round immediately. Variant switching is a record update; accepting captures
the chosen HTML as the next round without starting the real app.

Stage 5 copies final HTML and PC/phone images under the run's adopted directory.
The task starts at the latest known target-branch head and ports the approved
design into real source while preserving live data, state, API wiring, routes,
test IDs, queried selectors, terms, consent and the kept action contract.
Before and after deleting replaced components and obsolete styles, exercise
both layouts and check affected sibling modes. Retain shared components those
modes still need. Mockup files and sample data stay outside the implementation.

Backend work is opt-in at adoption. The task records the choice separately
from the worker model. When enabled, the task may extend the API and data
model only where the approved interactions require it. Its verification
includes existing clients, permissions, migrations and the running backend.

The open apply card follows the adopted task. Once a PR head is published
it starts the confirmed app profile in a detached checkout of that commit,
using temporary app data. A new head replaces the preview. A recorded merge
commit takes precedence after merge. The candidate pictures remain labelled
as design references. The live relay prepares the selected route and reuses
the right-click picker. Feedback belongs to the selected project, run, task
and commit. It includes screen, viewport, selector, normalized coordinates
and notes. Before merge it goes to the existing worker when the task is free.
After merge a new task starts on the latest base and links to its predecessor.
The server refuses feedback for a superseded result or a reverted adoption.

### Stage 5 review

The adopted task requests the `ui_adoption` profile and browser evidence.
`raw/ui/runs/<repo>/<run>/adopted/manifest.json` binds the confirmed launch
profile, routes and ready scripts, kept records, action decisions, rendered
fingerprints and approved artifact hashes to the task. The task pins its hash.

When the person starts Review Loop, each new round checks the clean PR head,
runs the profile's build and launch command with an isolated port and temporary
data, and prepares each route in Chromium. A shared shell or theme change adds
sibling routes from the profile. The walk tries up to ten visible controls per
view and one newly exposed control per click. It records post-click screenshots,
console errors, overflow and suspected dead clicks. Cancellation follows the
loop stop signal and the launch harness closes the browser and app tree.

`raw/review/<repo>/<pr>/ui-adoption/<head>/report.json` indexes the PNGs and
findings. The independent reviewer opens both sides of every pair, inspects
click states, checks the diff for hidden old UI and traces real handlers.
An image-only code in a fresh PNG checks the selected reviewer's ability to
inspect images. Approval requires the code and an observation for each view. The round
pins the report digest. Reuse and merge require matching head, merge base,
manifest, approved files and live image hashes. A failed or incomplete capture
requires a fresh review. Run `tool/test_ui_adoption_review.py` for the local
browser, review handoff and invalidation checks.

Legacy commit-based runs retain their existing revision and adoption paths.

## Why

A project's screens drift into the defaults a model falls into: the eyebrow
over every heading, tracked capitals, one coloured word in a headline, cards
in cards, grey text on colour, a cramped or uneven rhythm. The owner wants
those tells gone and readability, information hierarchy, whitespace,
typography and consistency improved, while the features, the content, the
data and the API contracts stay as they are. A person has to see why each
change is proposed and what it changes, side by side, and ask for another
round as often as needed.

Three kinds of work touch the same screens and are kept apart:

| Axis | What it changes | Where it lives |
| --- | --- | --- |
| UI improvement (this plan) | Markup and styles of existing screens | `[화면 개선]` |
| Running and shipping (Tauri, installers) | How the app starts and is delivered | `docs/plans/release`, `docs/plans/native-webview` |
| Language or framework replacement | The stack under the screens | Its own plan, not started |
| Maintenance refactoring and app restructuring | Code structure, not appearance | `[리팩터링]` (`docs/plans/refactor/7-purpose-modes.md`) |

There is one improvement pipeline. Platforms and presets are data it reads,
never copies of it, and no long-lived branch exists per platform or preset.

## What the two reference repositories offer

Read on 2026-12-03 from `Nutlope/hallmark` (MIT) and `pbakaus/impeccable`
(Apache 2.0).

| Source | Taken as a principle | Called as a tool |
| --- | --- | --- |
| Hallmark | Three gate tiers: Floor never ships (contrast, focus, reduced motion, invented facts, a broken phone layout), Reflex may be overruled on the record, Finish never blocks. Three redesign depths that never blend: `polish` (only what a gate names), `restyle` (the layout stays, the system changes), `full` (the composition changes too). A redesign keeps the content, the wiring, the files and the brand. `--before`/`--kept`: record every link, field, handler, test hook, heading and queried selector, and fail when one goes missing. A fresh-context reviewer. Eight render widths | Nothing |
| Impeccable | Identity extraction before variation: one sentence of what is actually on screen, and every variant must read as the same brand. Three variants on three different primary axes (hierarchy, layout topology, typographic system, colour strategy, density, structural decomposition). Named moves (`quieter`, `bolder`, `distill`, `typeset`, `layout`, `polish`). Critique heuristics and P0–P3 audit. Live mode's pick-an-element, hot-swap and accept-to-source loop | `impeccable detect --json <url>`: 62 deterministic rules, no model, rendered-page rules when given a URL |

## Decided with the owner

Decided on 2026-12-03 and 2026-12-07. The mockups of each stage are the artifact
<https://claude.ai/artifact/3sN4MU6hWgPUM1dDSZBx2t>.

| What | Decided |
| --- | --- |
| Entrance | A new focus, `[화면 개선]`, shaped like the refactoring survey: a read-only diagnosis, then candidates, then an adopted candidate runs as an ordinary task |
| Unit | The screens (routes) picked first, together: the profile proposal lists the screens, the person picks one or more as they confirm it, and only those are shot and judged; the depth is picked after the diagnosis, in the direction stage. Every candidate changes all the picked screens at once: its turn sees each one's pictures and the findings numbered across them, it is shot on each, each is held to its own kept record, and its card shows one picked screen at a time in tabs, its pins and live frame on that screen |
| Order the person sees | Five stages, a step bar on the card saying which, each stage one screen with one task: screens (picked, then diagnosed); direction (the depth first, then the purpose line and the action marks the identity turn writes for that depth, confirmed); compare (the two candidates once built); refine (pins, right-clicks and the live frame on the one picked); apply. The critic's findings go to the identity turn and the builders as evidence; the report sits folded under the run |
| Screens | As the artifact's rebuilt mockups: one heading and at most one line per stage, no explanatory small text; a picture is its own control and opens large, PC and phone inside; compared columns share one grid, row by row; the run's line names what runs, for how long and on which model; a drop waits five seconds behind an undo; the depth and the direction each step one question back while no candidate is built; the pick's command and screen list are corrected in place and shot again |
| Text for a person | Every model block carries a `label`, one plain line of at most 12 words, which the card shows translated; the agent's long text (purpose, concept, summary, finding, fix) folds under `자세히` |
| Depth | `polish` (다듬기), `recompose` (다시 짜기, the default) and `fresh` (처음부터), chosen per task; a depth never blends into another. The depth sets what is held. `polish` holds the screen's look (its palette, type scale and components) and changes only what the findings name; a polish that finds the composition wrong recommends a deeper run instead of making one. `recompose` holds only the colour palette: the composition, the type and the spacing may all change. `fresh` holds only the purpose line. A run recorded at `restyle` reads as `recompose`, one at `full` as `fresh` |
| Purpose line | The identity turn writes, for each picked screen, one line of who comes there and what for. At `polish` it adds the look it holds, at `recompose` the palette; at `fresh` nothing else. Colours, sizes and faces are held only where the depth holds them |
| What a candidate may change | Typography, spacing and whitespace; colour, contrast and surfaces; information hierarchy and layout; copy and the empty, error and loading states the screen already has logic for. Terms and consent text are never reworded |
| Diagnosis evidence | `impeccable detect --cdp <port> --json` on the prepared tab, its version pinned, telemetry off (`DO_NOT_TRACK=1`). The screenshots come from the existing harness |
| Critic | The existing read-only critique turn (`oneshot_critique`): screenshots travel in the turn, the builder's reasoning does not. For each screen it first says whether the composition is wrong (what the screen leads with, and what it carries that its purpose does not need), then the findings. It runs before the depth is picked, so it judges every screen the same way and its fixes are not bound to the app's own faces and components; the depth decides how much of them a builder takes |
| Kept check | Held by actions, implemented here. The diagnosis lists what a person can do on each screen (save a key, sign out, open a video), each tied to the elements that do it, found by a test id, a name, an href, an aria label or its text, never by its place among its kind. The identity turn marks each `keep`, `may hide` or `may drop`, and the person confirms the marks before candidates are built. A candidate fails only for an action marked `keep` that is no longer on the page, or one marked `may hide` that cannot be reached: a builder that folds an action names the control that opens it, and the check clicks that control and looks for the action there. Test ids and the elements the project's scripts or tests query are kept whatever the mark, and terms and consent links always stay. Wording may change. A failing candidate goes back to its builder with what it lost, as often as it takes. The API stays held by the project's own gate and tests; a test file a builder touched is put back before the commit |
| Builder | A turn with read and edit tools and no shell, in the candidate's own worktree; the server commits what it leaves, starts the app, shoots and checks. Candidates are built one at a time |
| Gate tiers | Hallmark's: Floor blocks, Reflex may be waived with a recorded reason, Finish is reported only. At `polish` the layout gates are notes |
| Before and after | The shooting harness (`oneshot_look`) shoots the base commit and the candidate commit at the same routes, widths, states and seed; a base shot is reused by its commit hash |
| Widths | Eight, as Hallmark renders, for shooting and every check. The person sees two: PC at 1440 and phone at 375. A floor finding at a width not shown is a badge on the card naming that width, its picture one click away |
| Where images show | Through `/api/image`: the screens picked first as cards, the compare stage's columns, and the picked candidate's card with the PC and phone tabs, evidence and the diff. Once a screen's candidates are built, the compare stage shows the screen now and every candidate side by side at PC or phone; the one the person goes with opens on its card for revision, and the step bar says refine. The card leads with how much changed (the share of the after picture that differs from the before, measured in the browser), what was dropped and what was folded; findings, files and commits fold under it |
| Image to candidate | A candidate manifest: candidate id, base and candidate commits, screen, width and state keys, image paths, the finding ids it answers, the files it changed. The screen reads only the manifest |
| Concepts | No theme catalogue and no single-axis candidates. A candidate is a composition concept: a name, one line, the reference it draws on, and a PC layout and a phone layout, changing hierarchy, layout, type, density and decomposition together. The named moves (quieter, bolder, distill, typeset) remain as the directions of live variants |
| References | The concept turn runs on the run's selected model with web search and fetch and finds original reference sites for the screen's purpose; it returns their addresses and what each concept takes from them. The server shoots each address at PC and phone and keeps the pictures with the run; the builders receive them and the card shows them beside the concept. No other model is called for this |
| Candidates | Two per run, both inside the purpose line and the depth's hold, built in turn: the second builder sees the first candidate's pictures and must arrive at a different composition. The person may ask for another concept; its builder sees every earlier one |
| PC and phone | Two design guides that differ in kind: `tool/prompts/ui-guide-pc.md` (pointer and keyboard, several panes, hover, dense) and `tool/prompts/ui-guide-phone.md` (thumb reach, one column, bottom sheets and bottom navigation, 44 px targets, no hover). A concept states each layout on its own, never one scaled down to the other, and the critic judges each shot by its own guide |
| Revision requests | Text plus numbered pins on the before or after image, each pin with its own line; a pin's coordinates are kept in the manifest, and the next turn receives the image with the pins drawn on it. A right-click on an element in the after picture or the live frame asks for a change to that element: each shot records its elements' boxes and selectors, so a picture finds what was under the cursor as the live picker does. An element that is one of a run of like siblings (rows of a list, buttons of a group: the same tag and classes, three or more) asks for the whole run, and the builder changes every member alike. Each round keeps its commit, its shots and its request, and the card shows any round's before and after |
| Live editing | First A: the candidate's worktree runs its dev server with HMR and the app shows the running screen, so a request, a commit and a shot are one path. The running screen is a frame on the candidate's card, at the card's width tabs, beside the before picture; an app that refuses to be framed is seen through its pictures. A request made while it runs shows as the builder edits, and still ends as a round: commit, shots and the kept check. `[실시간 보기]` starts it, one at a time: starting another stops the first; it stops on `[끄기]`, adoption, dropping, the server's shutdown or 30 minutes with no card reading it, and its worktree goes with it. Then B: a relay in front of the dev server puts our own picker into each page it serves, and an element a person right-clicks in the frame asks for three variants of it, or of the whole list it is a row of, or goes into the next round's request. With a named move (quieter, bolder, distill, typeset, move) and optional text, the builder makes three variants of it, each a commit off the candidate's branch; `[1]` `[2]` `[3]` switch the live worktree between them and the frame shows each as the dev server reloads. The one accepted becomes the candidate's next round, shot and held to the kept record; the others are given up. Impeccable's live mode is not called: it is a chat agent's skill that writes into the project and accepts outside our rounds and kept check |
| Candidate storage | One branch per candidate from the same base commit, with a temporary worktree only while it is built and shot; revisions are commits on that branch; the branch is deleted when adopted or dropped |
| Apply and roll back | An adopted candidate becomes an ordinary task at once, as a release repair does: a new branch and linked worktree at the candidate's last commit, its spec read from the diagnosis's base commit, its first turn started; the gate, the pull request and the review loop follow, and the candidate's branch goes. Before adoption, a candidate goes back to an earlier round as a new round: one commit reverting every round after it, shot and checked like any round. After merge, the revert is another ordinary task, starting at a commit that reverts the merge on the latest base branch. `git reset --hard` is never used |
| Concurrency | Each candidate records its base commit and the files it touches; adopting or revising one whose files changed on the base branch since is refused with an offer to rebuild on the latest. Rebuilding moves the run onto the latest commit: the screen is shot there again for its before pictures and kept record, each candidate's commits are picked onto it, and a candidate whose pick conflicts is rebuilt by its builder from its old change and requests. Its earlier rounds stay on its card to read. One active improvement per screen: an adopted task, or its revert, not yet merged. A worktree's turns stay single through `work._busy`. A late shot or turn result is checked against the candidate's generation and dropped if it is not current |
| Structural change | A candidate that splits files, changes props or moves state is allowed, with a warning on its card naming what changed |
| Links to the other axes | Three shared contracts only: the screen profile (how to start the app, its routes and seed), which the running axis fills; the identity sentence and tokens kept framework-neutral, which a replacement reads; and the kept record, which a replacement reuses as its contract check. A Tauri window is the same front build and is verified on the release axis |
| First pull request | This plan and step 1, the read-only diagnosis |
| Language | Progress, options and results in Korean (Orca) |

## The screen profile

A project's adapter has a `live_cmd` slot, but outside oneshot it holds a
sentence for a person, not a command. The harness needs a command, a port,
routes and, optionally, a seed. The diagnosis's first read-only turn proposes
a profile from the project's files (the dev script, the router, an existing
seed or fixtures); the person confirms or edits it on the card; it is stored
under this app's `raw/`, never written into the project during diagnosis.

| Field | Meaning |
| --- | --- |
| `command` | Starts the app; `PORT` is given in its environment |
| `routes` | The screens, each with a name, a path and, for a screen a path alone does not open, `ready`: the body of an async script run in the page before each shot, which clicks what a person would or calls what the host would, and brings everything its screen shows by itself. A window its host sizes (a subtitle band) has `size`, `[width, height]`: it is shot once at that size and the shot stands for every width |
| `seed` | The repository path of a JSON list of API calls in `e2e/seed.json`'s shape, sent after every start; empty when the repository keeps none |
| `states` | `as launched` always; `empty`, `full`, `loading` and `error` only where the profile supports them |

The screens are judged with data. The profile prefers the command that serves
the app's real API, with the project's stand-ins for outside services, and the
seed is sent to each launch's own empty data folder, the live view's included,
so nothing writes into the project's data. A panel opened by a button and a
window its host fills (video-translate-overlay-2's `companion.html`, fed through
`window.vtoReport`) are screens with a `ready` script, not notes; a script that
throws stops the run naming the screen. Before the person picks, every proposed
screen is shot once as it is now, with its script, and the pick shows those
pictures, each enlarged on a click; a screen whose script or page fails shows
the error instead (a picture, stylesheet, script or font that fails to load
names its address; the browser's own address-less echo of it is left out), and an
app that does not start shows that for the list, so the command can be fixed
there. Impeccable scans the prepared page through its local DevTools port.
The app runs from a detached worktree of the base commit with a
copy of the checkout's installed `node_modules`, so whatever the app writes
there, a dev server's cache included, stays out of the checkout. Beside each tracked `Cargo.lock`, the worktree's
`target` is handed on between worktrees: renamed in from this app's `raw/ui/cargo/` as the worktree is made and
back as it goes, so only the first start compiles the dependencies and one worktree at a time owns the folder; one
made while another holds it builds from scratch. A start that does not answer in time
says whether its command was still running or had ended. One command starts one process: a frontend whose
backend is not started shows its offline state, and its connection errors land
in the floor tier.

## Steps

| # | Step | Deliverable | Status |
| --- | --- | --- | --- |
| 1 | Plan and read-only diagnosis | This plan. The `[화면 개선]` focus with a repository picker. The screen profile proposal and confirmation. The base shot at eight widths through the harness. The kept record per screen and state. `impeccable detect --json` per route. The critique turn. A per-screen report on the card with its images and findings by tier. No file in the project changes | Done — #497 (93424d8d); a live run on `ai-generation` (2026-12-03) proposed and confirmed a profile, shot eight widths, ran detect and the critic (2 calls, 298 s) and removed its worktree |
| 2 | Candidates | Depth and preset choice with previews of the person's own screen; the identity sentence; three candidates on three axes, each on its own branch; the manifest; the kept check; before and after pairs; the structural-change warning | Done — #498 (9132dfe8): `tool/main/ui_candidates.py`, `web/src/components/UiCandidates.tsx`; a candidate's record is its manifest (base and candidate commits, shots by width, answered findings, changed files, structural changes among them: added, deleted or renamed files). A live run on `ai-generation`'s Gallery at `polish` (2026-12-03) built hierarchy, colour and layout candidates in 11 minutes (identity and three builder turns), each committed on its own branch with no kept element lost; the checkout's HEAD, its uncommitted changes and its `node_modules` stayed as they were |
| 3 | Compare and revise | The question preview and the candidate card; pins and text as a revision request; rounds as checkpoints | Done — #501 (50c8d738): `revise` in `tool/main/ui_candidates.py`, `web/src/components/UiRevise.tsx`. A revision is the candidate's next round on its branch, built, shot and held to the kept record as the first was; each turn of a round, its repairs too, carries the round's whole task. A live run on `ai-generation` (2026-12-03) picked candidate 4 in the question, pinned its after picture at 1440px with a note and a request, and committed round 1 in 2 minutes 20 seconds |
| 4 | Adopt and roll back | Adoption as an ordinary task; the stale-base refusal and rebuild offer; one active improvement per screen; revert of a round and revert pull request | Done — #503 (c2dc796d): `tool/main/ui_adopt.py`; an ordinary task at a given commit is `release_repair.pinned`, which release repairs start through too. A live run on `ai-generation` (2026-12-03) sent candidate 4 back to round 0 as round 2, whose tree equals round 0's, and dropped candidate 3 with its branch; adoption and the revert were checked with real git in `tool/test_ui_adopt.py`, not on `ai-generation`, where a task would open a pull request |
| 5 | Live A | The candidate worktree's dev server with HMR shown in the app; a request lands as a commit and a fresh shot | Done — #504 (7a99f4b9): `tool/main/ui_live.py`, `web/src/components/UiLive.tsx`. A live run on `ai-generation` (2026-12-03) showed candidate 4's Gallery in the card's frame at 1440px; a request sent from the card showed in the frame 15 seconds later, while the round was still building, and the round committed at 130 seconds; `[끄기]` stopped the app and removed the worktree |
| 6 | Live B | Picking an element on the running screen through our own picker, three variants in place, accept to source | In progress — `tool/main/ui_variants.py`, the relay in `tool/main/ui_live.py`, `tool/main/ui_pick.js`, `web/src/components/UiLive.tsx`. A live run on `ai-generation` (2026-12-03) clicked the header title `studio` in candidate 4's frame; with `quieter` and a note, the builder made three different variants of it in under two minutes; `[2]` and `[3]` each showed in the frame as the dev server reloaded, and accepting the second committed it as round 4, shot at eight widths with the kept check clean |
| 7 | Two ratios | The card, the question preview and the pins show PC (1440) and phone (375) only; the eight widths stay for shooting and the checks, and a floor finding at another width is a badge naming it. This step carries the 2026-12-07 rows of this plan | Done — #543 (212fb999): `web/src/components/UiRatio.tsx`, used by the report, the candidate card, the live frame and the question preview |
| 8 | Concepts | The holds of `polish`, `recompose` and `fresh`; the purpose line; the critic's composition verdict; two concept candidates, the second built seeing the first; reference sites found by the run's model and shot by the server; the PC and phone guides | Done — #544 (0ecb570f) |
| 9 | Kept by actions | The actions per screen with their marks, confirmed by the person; keys without places; the reach check that clicks a folded action's opener | Done — #546 (4ed396f0) |
| 10 | The tab rebuilt | One screen per stage of the five in "Order the person sees", as in the mockups (the live frame belongs to refine); how much changed, what was dropped and what was folded on the card's front; a right-click on an element of the after picture or the live frame, a list-like run asked for whole | Done — #548 (b1eaa1ad) |
| 11 | The rebuilt mockups | Every stage as the rebuilt mockups, on the run's own records: when each phase began, PC and phone pictures at the pick, where each action sits now, the adopted task's states and pull request; one question back; the pick shot again with a corrected command | Done — #550 (2f8e633e) |
| 12 | The mockups' new decisions | Impeccable findings on the cards before the pick; correcting a purpose line; adding a reference site; mixing two candidates; taking one part of another candidate into this one; three variants of a whole list in the live frame; a `move` direction for live variants | Done — #552 (1c0fb941) |

## Reused and added

| Part | Reused | Added |
| --- | --- | --- |
| Showing images | `Picture`, `/api/image` | The compare columns, and the candidate card with width tabs, pins and right-click targets |
| Shooting | `oneshot_look`: an owned process tree, seeded states, routes and widths | A profile for an existing project instead of oneshot's own conventions; shots keyed by commit |
| Review | `oneshot_critique`: a read-only turn with screenshots | Hallmark's tiers in its rubric |
| Task control | `work._busy`, the refactoring survey's stale-base refusal, specs that run as ordinary tasks | The candidate manifest and its generation check; one active improvement per screen |
| Diagnosis | Nothing | `impeccable detect` run against a route; the kept DOM record |
