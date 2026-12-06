# ui-improve — diagnose a project's existing screens and let a person compare, revise and apply improvements

What was decided with the owner is under "Decided with the owner"; the text
follows those decisions.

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

Decided on 2026-12-03.

| What | Decided |
| --- | --- |
| Entrance | A new focus, `[화면 개선]`, shaped like the refactoring survey: a read-only diagnosis, then candidates, then an adopted candidate runs as an ordinary task |
| Unit | The screens (routes) picked first, together: the profile proposal lists the screens, the person picks one or more and a depth as they confirm it, and only those are shot and judged. Every candidate changes all the picked screens at once: its turn sees each one's pictures and the findings numbered across them, it is shot on each, each is held to its own kept record, and its card shows one picked screen at a time in tabs, its pins and live frame on that screen |
| Order the person sees | Screen, presets, candidates, compare, adopt: a step bar on the card says which. The critic's findings go to the identity turn and the builders as evidence; the report sits folded under the run |
| Text for a person | Every model block carries a `label`, one plain line of at most 12 words, which the card shows translated; the agent's long text (identity, brief, summary, finding, fix) folds under `자세히` |
| Depth | `polish` (default), `restyle`, `full`, chosen per task; a depth never blends into another, and a polish that finds the concept wrong recommends a deeper run instead of making one |
| What a candidate may change | Typography, spacing and whitespace; colour, contrast and surfaces; information hierarchy and layout; copy and the empty, error and loading states the screen already has logic for. Terms and consent text are never reworded |
| Diagnosis evidence | `impeccable detect --json` against each running route, its version pinned, telemetry off (`DO_NOT_TRACK=1`); the screenshots come from the existing harness |
| Critic | The existing read-only critique turn (`oneshot_critique`): screenshots travel in the turn, the builder's reasoning does not |
| Kept check | Implemented here: the rendered DOM's links, fields, buttons, test ids and headings are recorded per screen, state and width, each as the key that finds it (an href, a name, an id, a test id, else its place among its kind) and whether its value or text is there. Lost means gone or emptied, so an assertion on it would fail; wording may change. A candidate never loses one and is never refused: one that did goes back to its builder with what it lost, as often as it takes. The API stays held by the project's own gate and tests; a test file a builder touched is put back before the commit |
| Builder | A turn with read and edit tools and no shell, in the candidate's own worktree; the server commits what it leaves, starts the app, shoots and checks. Candidates are built one at a time |
| Gate tiers | Hallmark's: Floor blocks, Reflex may be waived with a recorded reason, Finish is reported only. At `polish` and `restyle` the layout gates are notes |
| Before and after | The shooting harness (`oneshot_look`) shoots the base commit and the candidate commit at the same routes, widths, states and seed; a base shot is reused by its commit hash |
| Widths | Eight, as Hallmark renders |
| Where images show | Both in a question's option preview (the existing `Picture` through `/api/image`) and on a candidate card with width tabs, evidence and the diff. Once a screen's candidates are built, a question asks which one to go with, each option carrying its before and after; the one picked opens on its card for revision |
| Image to candidate | A candidate manifest: candidate id, base and candidate commits, screen, width and state keys, image paths, the finding ids it answers, the files it changed. The screen reads only the manifest |
| Presets | No theme catalogue. A preset is a variation axis (hierarchy, layout, typography, colour, density, decomposition) or a named move (quieter, bolder, distill, typeset) |
| Preset preview | A candidate is its preset's preview of the person's own screen: the identity turn recommends three of the six axes, each with its line, and the person picks one to three of the six as options, the recommended first; the picked are built and shot; the person asks for another candidate on any preset not yet taken |
| Candidates per screen | One to three, one per picked axis, all inside the identity sentence |
| Revision requests | Text plus numbered pins on the before or after image, each pin with its own line; a pin's coordinates are kept in the manifest, and the next turn receives the image with the pins drawn on it. Each round keeps its commit, its shots and its request, and the card shows any round's before and after |
| Live editing | First A: the candidate's worktree runs its dev server with HMR and the app shows the running screen, so a request, a commit and a shot are one path. The running screen is a frame on the candidate's card, at the card's width tabs, beside the before picture; an app that refuses to be framed is seen through its pictures. A request made while it runs shows as the builder edits, and still ends as a round: commit, shots and the kept check. `[실시간 보기]` starts it, one at a time: starting another stops the first; it stops on `[끄기]`, adoption, dropping, the server's shutdown or 30 minutes with no card reading it, and its worktree goes with it. Then B: a relay in front of the dev server puts our own picker into each page it serves, and the element a person clicks in the frame goes to the card. With a named move (quieter, bolder, distill, typeset) and optional text, the builder makes three variants of it, each a commit off the candidate's branch; `[1]` `[2]` `[3]` switch the live worktree between them and the frame shows each as the dev server reloads. The one accepted becomes the candidate's next round, shot and held to the kept record; the others are given up. Impeccable's live mode is not called: it is a chat agent's skill that writes into the project and accepts outside our rounds and kept check |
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
there. `impeccable detect` loads the bare path,
so for such a screen it judges the page before its script. The app runs from a detached worktree of the base commit with a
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

## Reused and added

| Part | Reused | Added |
| --- | --- | --- |
| Showing images | `Picture`, `/api/image`, an option's `preview` in `Questions` | The candidate card with width tabs and pins |
| Shooting | `oneshot_look`: an owned process tree, seeded states, routes and widths | A profile for an existing project instead of oneshot's own conventions; shots keyed by commit |
| Review | `oneshot_critique`: a read-only turn with screenshots | Hallmark's tiers in its rubric |
| Task control | `work._busy`, the refactoring survey's stale-base refusal, specs that run as ordinary tasks | The candidate manifest and its generation check; one active improvement per screen |
| Diagnosis | Nothing | `impeccable detect` run against a route; the kept DOM record |
