# oneshot — From an empty folder and one sentence to a finished first pull request

What was decided with the owner is under "Decided with the owner"; the text
follows those decisions.

## Why

The app's cycle today assumes a repository that already exists: `next`
proposes candidates from its plans, a spec binds one task to one worktree and
one pull request, and the review loop carries it to merge
([loop overview](../loop/0-overview.md)). Starting a project from nothing is
not covered, and doing it by hand spends the owner's time in two places:

- Dozens of small setup choices (environment manager, OS, frontend stack,
  repository visibility, CI) are made again for every project, each one a turn.
- Frontend time goes mostly not to visual quality but to screens where
  everyday features and rarely used ones are mixed together.

## One-line goal

The owner types what they want in a sentence or two. The app talks the spec
into shape in a fixed order. The owner reviews exactly three times. The first
pull request already contains a working, tested backend and a frontend the
agent has looked at and fixed itself; the review loop then checks it once
before merge, as it does every pull request.

## Fixed by the owner

These come from the request and are not open.

| What | Fixed |
| --- | --- |
| Start | An empty folder and a minimal statement of what the user wants |
| Scope | Design, backend implementation and frontend implementation |
| Philosophy | The spec is built by talking with the agent, inside a fixed order of stages |
| Human reviews | Exactly three: R1 after backend design, R2 after frontend design, R3 after frontend implementation |
| No review | Backend implementation (nothing for a person to look at) |
| Before frontend design | The agent presents features split into frequently and rarely used, and the user decides the split |
| Between reviews | The agent works alone; the frontend is improved recursively by looking at its own screenshots |
| First pull request | Functionally complete when opened: backend, frontend, tests and README all present and the gate green |
| After the pull request | The existing review loop runs on it, started by the owner as for any pull request |
| Language | Progress, options and results in Korean (Orca) |

## The workflow

### Shape

Conversation is front-loaded so that the stretches between reviews need no
person. Every stage that talks to the owner sits before a review gate, never
inside an autonomous stretch.

```
 ┌─ talk ────────────────────────────┐   ┌─ alone ──────────────┐
 S0 intake → S1 environment → S2 spec → S3 backend design ──▶ R1
                                                              │ approve
 ┌─ alone ──────────────────────────┐   ┌─ talk ─────────┐     ▼
 S4 backend build + agent review ──▶ S5 feature split → S6 frontend design ──▶ R2
                                                                                  │ approve
 ┌─ alone ─────────────────────────────────────────┐                              ▼
 S7 frontend build ⇄ screenshot ⇄ critique ⇄ fix  ──▶ R3 ──▶ S8 first pull request ──▶ review loop
```

### Stages

| Stage | Talks to the owner | Agent does | Leaves behind | Exits when |
| --- | --- | --- | --- | --- |
| S0 Intake | One turn | Restates the request in the owner's words, names the product type (web app, CLI, desktop, API only) | `intent` with the owner's original sentence kept verbatim | The owner confirms the restatement |
| S1 Environment | One card | Prefills every setup choice from the saved profile, asks only the changed or unknown ones | `profile` for this project | Every required choice is filled |
| S2 Spec | A few turns of options | Asks scope, users, core scenarios, exclusions, and the stack as two or three whole bundles; fixes the domain vocabulary | Scenarios in Given/When/Then, glossary, exclusions, the stack | No scenario is marked undecided and every stack part is the owner's confirmed choice |
| S3 Backend design | None | Domain model, storage schema, API contract, main flows, test plan from scenarios | The R1 sheet | Its own design lint passes |
| R1 | Review | — | Approval or per-item edits | Approved |
| S4 Backend build | None | Scaffolds, writes contract tests from the scenarios first, implements, runs the gate, has an independent read-only session review the diff; nothing is pushed | Passing backend with tests | Gate green and the review approves the current HEAD |
| S5 Feature split | One or two turns | Lists every user-facing action from the built API with a proposed frequency class | Frequency map | The owner submits the split |
| S6 Frontend design | None | Information architecture, low-fidelity screens rendered as screenshots, tokens, states | The R2 sheet | Every frequent feature sits on its primary screen |
| R2 | Review | — | Approval or per-item edits | Approved |
| S7 Frontend build | None | Builds, then loops: screenshot, critique, fix, screenshot again | Screens, end-to-end tests, before and after screenshots | Stop rule met (below) |
| R3 | Review | — | Approval or a fix list | Approved |
| S8 First pull request | None | README for the chosen OS, CI only if public, final gate, pull request | The pull request, attached to the run's spec so Review Loop can find it | Opened with gate green |

The review loop after S8 is code review between agents, not a fourth human
review: its rounds fix findings without asking the owner, and the owner's only
act is starting it and pressing merge, as for every pull request.

### What happens when the agent is stuck between gates

The owner allowed exactly three reviews, so the autonomous stretches need a
rule for questions that come up mid-work.

| Option | Behaviour | Cost |
| --- | --- | --- |
| A. Decide and flag | The agent takes the reversible choice, records it as an assumption with what it rejected, and the next gate shows it at the top | A wrong guess is redone after the gate |
| B. Narrow emergency stop | As A, but money, security, data deletion or an irreversible external action stops and asks | A fourth touch, but only for things that cannot be undone |
| C. Never stop | Everything is decided and flagged | Risk of an expensive or unsafe action with no person |

The run uses A, with B's list as the only exceptions. Stops are counted and
shown so the owner can see if the "three reviews" promise is eroding.

### Rejection at a gate

| Option | Behaviour |
| --- | --- |
| Per-item edits (recommended) | Each item on the sheet has approve or edit; only edited items are redone, and the re-shown sheet shows the difference only |
| Whole-sheet reject | The stage reruns with the owner's comment |
| Rollback | R2 rejection may reopen S5 (feature split) when the problem is placement, not looks |

A re-shown sheet after edits is the same review, not a new one; the count of
three is the number of gates, not of rounds.

## Environment choices (S1)

The owner named four; the full set is below. The key proposal is a saved
profile: the first project asks everything, every later project shows one card
"same as last time?" with only the differences highlighted.

The table is the card's whole schema. This version runs one kind end to end,
`webapp`, and shows the other kinds disabled until a later plan gives them
their own stages, gate and review deliverables ([step 2](2-bootstrap.md),
"Supported combinations"). The stack is not on the card: the backend,
frontend, styling, data store, test tool and deployment are picked by the
owner in S2, from options the agent offers with reasons
([step 6](6-free-stack.md)), so no stack is fixed in advance.

| Choice | Options | Proposed default | What it changes downstream |
| --- | --- | --- | --- |
| OS now | Windows / macOS / both | The machine running the app | Script language, path handling, README commands |
| OS later | None / the other one planned | Planned | Forbids shell-only scripts; `.gitattributes` line endings; paths through `pathlib` |
| Authentication | None (single local user) / local password / OAuth | None | Whole screens and tables |
| Repository visibility | Public / private | Private | Public: GitHub Actions CI and a license; private: no hosted CI, the local gate is the only gate |
| License (public only) | MIT / Apache-2.0 / none | MIT | `LICENSE` file |
| UI language | Korean / English / both | Korean | Copy, i18n scaffolding only when both |
| Docs and commit language | Korean / English | Asked once, saved | See the readability section: this interacts with the hub's English rule |
| Responsive | Desktop only / desktop and mobile | Desktop and mobile | S7 viewport count |
| Uses an LLM | No / yes with which provider | No | `.env.example`, key handling |

The run has no spending ceiling. Its ledger records money and time per role
and the screen shows them ([step 2](2-bootstrap.md), "Spending").

The private-repository rule follows the owner's words: private means no
GitHub Actions by default. The local gate then has to be strong enough alone,
so it runs the full test suite and the end-to-end tests, not a subset.

## Spec readability

The owner's problem: specs nobody reads, and Korean that reads as a
translation. The proposals below attack three different causes: too much text,
the wrong kind of text, and text written in the wrong language first.

### Cause 1 — the reader is given everything

- One source, several views. The spec stays one structured record; each gate
  renders only what that gate decides. The spec-views experiment tried this
  for the agent side and was inconclusive
  ([main-2 report](../../research/spec-views-main.md)); here it serves the
  human side.
- A gate sheet, not a document. R1 shows at most one screen: decisions taken,
  assumptions made, what is irreversible, and what to check. Everything else is
  folded behind it. The server refuses a sheet over its length budget, the
  same way it refuses a broken `spec` block today.
- Assumptions first. Every line carries `confirmed` or `assumed` (a status
  every requirement carries). A reader in a hurry reads only the assumed lines.
- Difference only on re-show. After per-item edits the sheet shows what
  changed, never the whole again.

### Cause 2 — prose where a picture or an example would do

- Backend design as a diagram and two tables: an entity diagram, an API table
  (method, path, what it does in one line), and the main flow as a sequence.
- Frontend design as screenshots of low-fidelity screens, not descriptions of
  them.
- Behaviour as scenarios. "When the user presses Save on an empty title, the
  field turns red and nothing is saved." The same scenarios become the contract
  tests in S4 and the end-to-end tests in S7, so the owner reads the tests
  without reading code.
- The owner's own words. The glossary fixed in S2 uses the terms from the
  intake sentence; the agent may not rename the owner's concepts.

### Cause 3 — translationese

| Option | How | Trade-off |
| --- | --- | --- |
| A. Write Korean directly (used for gate sheets) | The human view is generated in Korean by a prompt with Korean style rules, not translated from English | Conflicts with `operator/english-progress` for documents written in this repository; gate sheets are screen text, which that rule already allows in Korean |
| B. English source, translation overlay | Keep the hub's current pipeline | The translationese the owner complains about comes from here |
| C. Both, with a Korean style pass | Translate, then a rewrite pass against a checklist | Two model calls per sheet |

A deterministic check backs it: a short list of
translationese patterns (passive "~되어진다", noun chains "~의 ~의 ~의",
"~에 대해", "~하는 것이다" endings, English word order with subject first) is
counted, and a sheet over the threshold is rewritten before it is shown.

The documents committed into the new project (README, design notes) follow the
docs-language choice in S1, so a Korean project can have Korean docs without
touching the hub's rule for its own repository.

### Measuring it

A sheet is readable if the owner acts on it. The app records per gate how long
the sheet was open, which items were edited, and which assumptions were later
found wrong after approval. A gate where nothing is ever edited and assumptions
later fail is a sheet nobody read.

## Feature split (S5)

This stage exists because of where the owner's frontend time went.

1. The agent lists every user-facing action from the built backend (each
   endpoint or command, named in the owner's words).
2. It proposes a class for each.

   | Class | Placement rule |
   | --- | --- |
   | Every time | On the primary screen, visible without a click |
   | Sometimes | One click away (a menu, a drawer, a secondary tab) |
   | Rarely | Settings or an admin area |
   | Never in the UI | API or CLI only |

3. The owner moves items between classes with options, and answers one more
   question: "what is the one thing the first screen is for?"
4. The map becomes a hard constraint on S6 and S7: a design or build that puts
   a "rarely" feature on the primary screen fails the stage's own check.

The owner answers on a drag board: four columns, one per class, with every
feature as a card placed in the agent's proposed column. Moving a card is the
answer; submitting the board ends S5. The board is new screen work (step 5).

## The frontend self-review loop (S7)

The owner wants the agent to look, fix, and look again. The loop below makes
"looked" mean something checkable.

1. Build against the R2 sheet.
2. Shoot every screen at each viewport with Playwright, plus every state
   (empty, loading, error, full).
3. Run the mechanical checks: console errors, horizontal overflow, elements
   outside the viewport, accessibility (axe), contrast, the end-to-end
   scenarios clicking through.
4. Critique from the screenshots in a fixed order (the `design-pass` order:
   purpose and layout, measured spacing and alignment, typography, palette,
   whitespace), plus the feature-split constraint.
5. Fix the highest-severity findings, then go to 2.

| Question | Options | Recommendation |
| --- | --- | --- |
| Who critiques | A separate read-only session, so the builder does not approve its own work | Decided |
| Stop rule | No high-severity findings / a fixed number of rounds | No high-severity findings in two rounds in a row, capped at N rounds |
| What R3 receives | Final screenshots / before and after per round / a recorded walkthrough of each scenario | Final screenshots and one walkthrough per core scenario; round history folded |
| Palette | Agent picks / proposed at R2 for the owner to choose | Proposed at R2, since the owner is looking then anyway |

## Where it lives in the app

| Option | What | Trade-off |
| --- | --- | --- |
| A. A new mode in the app (used) | A `oneshot` run record with stage states, reusing specs, worktrees, the gate and the review loop | Most work, but resumes after restarts like the loop does |
| B. A planner-style phased server workflow | Like `plan-planner`: the server runs phases and validates blocks | Good fit for S2–S3, weak for long builds |
| C. A Claude Code skill only | A skill that walks the stages in one session | Quick to try; no resume, no gate enforcement, no screen |

### What the empty folder needs before a spec can exist

Today a spec requires the repository's adapter `gate_cmd`. An empty folder has
none, so S1 ends by creating the repository itself, after reserving its name
against existing folders, connection records, other runs and GitHub:

1. A new Git repository with `.gitignore`, `.gitattributes`, a README stub
   and `.wiki/adapter.toml` whose `gate_cmd` is built from the profile.
2. One base commit on `main`, so the first pull request has a base.
3. The GitHub repository, created through `gh` with the chosen visibility,
   and `main` pushed.
4. Everything after that happens in a linked worktree on one branch,
   `oneshot-initial`, which becomes the first pull request; the original
   checkout stays on `main`.

Each of these checks whether its effect already exists before acting, so a
restart repeats nothing ([step 2](2-bootstrap.md)).

### Run states

`intake → environment → spec → backend design → R1 → backend build → feature
split → frontend design → R2 → frontend build → R3 → pull request`, with
`stopped` reachable from anywhere carrying a reason, as specs do today.

## Decided with the owner

2026-11-09, by options.

| Question | Decision |
| --- | --- |
| Where it lives | The app mode directly (option A), no skill prototype |
| Mid-stretch questions | Decide and flag; stop and ask only for money, security, data deletion or an irreversible external action |
| Gate sheet language | Korean generated directly with Korean style rules and the translationese check; not translated from English |
| Frontend critic | A separate read-only session; the builder never approves its own screens |
| Feature split input | A drag board with four columns, prefilled with the agent's proposal |
| First pull request | The existing review loop runs on it before merge, started by the owner |
| Saved profile | One per kind of project (web app, CLI, data tool); S0's product type picks which one prefills S1 |

## Steps

| # | Stage | Deliverable | Status |
| --- | --- | --- | --- |
| 1 | Decisions | The owner's answers above | Done — 2026-11-09 |
| 2 | [Run record and bootstrap](2-bootstrap.md) | `oneshot` run states, S0–S1 with profiles per project kind, empty-folder repository creation with adapter and base commit | Done — #319 |
| 3 | [Spec and backend](3-spec-backend.md) | S2–S4: scenarios and glossary, the R1 sheet in Korean with length and translationese checks, contract-test-first build with an independent read-only review | In progress — 3a #320 (S2–R1), 3b S4 build, 3c the backend review; the real run through `split` remains |
| 4 | [Frontend](4-frontend.md) | S5–S7: frequency map, the R2 sheet, image input in the app's sessions, the screenshot, critique and fix loop with a separate critic and the stop rule | In progress — 4a S5–R2, 4b the build and its shots, 4c the critic and R3 are built; the real run, the recorded walkthroughs and an accessibility pass remain |
| 5 | [Screen and pull request](5-screen-pr.md) | Oneshot entry, gate sheets with per-item approval, the drag board, S8 handing the pull request to Review Loop | In progress — 5a the screens and 5b S8 with the run's summary are built; the real run end to end on a throwaway repository remains |
| 6 | [Free stack](6-free-stack.md) | The stack chosen by the owner in S2 instead of the card, contract tests in the project's own tool, no spending ceiling | In progress — 6a removed the ceilings (#331), 6b runs the contract tests in the project's own tool (#332) and 6c moves the stack into S2 (#334); a real run on a stack the old card did not offer remains |
| 7 | [Android apps](7-android.md) | The `android` kind through every stage: toolchain preflight, the core in place of a backend, screens previewed without an emulator, the S7 loop on a run-owned emulator, one round on the owner's phone before R3 | In progress — 7a to 7f2 done: `android` runs from intake to the first pull request with its APK on a draft prerelease; the real run (7g) remains |
| 8 | [A spec the owner reads](8-human-sheet.md) | A plain-Korean brief generated from the agent's spec, shown first at R1, R2 and R3 and never sent to an agent | Done — R1 (8a, 8b), R2 (8c1) and R3 (8c2) open on their briefs; whether the owner reads them is for the next real run |
| 9 | [Kinds the owner picks](9-kinds.md) | The owner picks one or several kinds on the start screen; a run of several builds one core, then each kind's screens and checks; `desktop` added | In progress — 9a: the owner picks the kinds at the start and no agent names one |
| 10 | [This PC's wiring with the card](10-wiring.md) | The environment card shows the hub move `[연결]` would ask for; its confirm records the move's digest and Register writes exactly that move | Done — 10a (#392); a real run on a PC whose wiring does not yet call this hub remains |
| 11 | [Real outside calls, no fakes](11-real-outside.md) | The design names what the owner gives for each outside call, the sheet collects it before any test, and every test runs real code against real services on the local gate | In progress — 11a–11c done, decided with the owner on 2026-11-20; 11d once 12e ends |
| 12 | [The backend review converges on what was measured](12-review-converges-on-measurement.md) | The builder's answers reach the review, conflicts go to the owner, and the backend opens its pull request and runs against real services before any review | In progress — 12a–12d in one pull request; 12e, the stopped `vtuber-ko-dub` run, after its merge |
| 13 | [The measurement runs the product](13-measure-the-product.md) | A `desktop` run's measurement launches the program the owner installs; the server measures by itself until every machine metric passes, sending back only what failed; the owner measures once, seeing and hearing it | In progress — 13a–13c in one pull request, decided with the owner on 2026-11-24; 13d, the `vtuber-ko-dub` run, after its merge |
| 14 | [The owner speaks to the build](14-owner-speaks-mid-build.md) | From the first contract-test turn to the pull request, the owner's words go into the running turn, the design model rewrites what they change, and the build carries on from the code it has | In progress — 14a in one pull request, decided with the owner on 2026-11-25; 14b, the `vtuber-ko-dub` run, after its merge |
| 15 | [The machine is shared, and only the server measures](15-resources-and-measured-loop.md) | Agents see the machine's size and load; a GPU job queues behind others and is refused behind the session's own; the owner's real data folder is refused and checked at each build turn's end; the build never runs the measurement itself | Done — 15a #456, 15b1 #461, 15b2 #462, 15c #499 |
| 16 | [A fix rebuilds only what it changed](16-rebuild-what-changed.md) | Cargo's incremental cache on and bounded at each turn's end; the agent builds with the gate's own flags | In progress — 16a in one pull request |
| 17 | [Downloads stay under the owner's line](17-download-cap.md) | One shared download ceiling, set in the settings screen (50 Mbps by default), enforced by a local proxy for everything the server and the agents' shell calls start | In progress — decided with the owner on 2026-11-30; 17a in one pull request |
| 18 | [Real measurement in episodes and a visible owner round](18-real-measurement-episodes.md) | Measure the whole input, retry from a failure, then run a whole pass. Startup checks stay private. Automatic and owner episodes stay visible. | In progress — display policy revised 2026-12-20 |
| 19 | [The owner asks for a deep search](19-owner-asks-for-deep-search.md) | A 딥서칭 요청 beside defects and design words; the server builds a said → tried → reply dossier, a web-enabled researcher and a critic loop until nothing is sent back or four rounds, and the owner puts the answer into the design | Done — #480; a first use in the app after its restart remains |
| 20 | [The owner unsticks a run](20-owner-unsticks-a-run.md) | The tests turn rewrites every pinned test the design contradicts; a higher model's held proposal is shown with [제안 적용], whose word always reaches the tests turn; [멈춤] ends a running work turn from the run's screen | Done — #482; a first use in the app after its restart remains |
| 21 | [The owner switches models while a run is stopped](21-switch-models-while-stopped.md) | Spec, build, review and screen-critic models change on a stopped run; the server writes the new model's handoff from the records; a lost provider stops with its own reason and a prefilled model from the one still logged in | In progress — decided with the owner on 2026-12-02; 21a–21c |
| 22 | [A stage smoke before the measurement](22-stage-smoke-before-measurement.md) | The build checks stages on a short fixed input and reuses unchanged results. Measurement repairs return directly to real episodes after contract and health checks. | Done — 22a #490; 22b seen live on 2026-12-03 |
| 23 | [The agent listens](23-the-agent-listens.md) | A Gemini ear hears the product's output beside the real original the script fetched; a major finding, quoted, fails the server's measurement and leads the repair, and the metrics back it up | In progress — decided with the owner on 2026-12-03; 23a, then 23b on `vtuber-ko-dub` |
| 24 | [Short proposals and measurement entry](24-proposals-and-measurement-entry.md) | Independent proposal limit, deferred evidence binding, per-episode listening sources and escalation routing in one PR | Planned |
| 26 | [Merge-as-you-go pipeline PR slices](26-pipeline-pr-slices.md) | R1 sets the backend merge policy. The run shows ordered slice PRs, S5 entry after the walking skeleton, targeted fixes and checkpoint-and-split rescue. | Done — 26a #624, 26b #623, 26c #652, 26d in this change. [Isolated API and Chromium checks](26-pipeline-pr-slices.md#verification-results) passed on 2026-12-21. |
| 27 | [Pipeline chapters and fault isolation](27-pipeline-chapters-fault-isolation.md) | Locate the first failing stage in each evaluation track, inspect intermediate evidence and save focused examples outside the contract | In progress |
| 28 | [Developer workbench and upstream diagnosis](28-dev-debug-workbench-and-omm-triage.md) | Inspect live checkpoints, report defects and preserve a PIN-protected workbench in releases | Implemented |
| 29 | [Invariant-preserving co-evolution for escalation proposals](29-invariant-preserving-co-evolution.md) | Cross-provider invariant arbiter, fail-closed post-repin diff critic, plain-Korean product-tradeoff cards, Outcome vs Realization split and server-verified Proof-Carrying Repin | Implemented |
| 30 | [Milestone-reset and pause-aware convergence clock](30-convergence-clock-and-pause-exclusions.md) | Monotonic one-time milestone clock resets, round-1 review repair protection, and server-verified pause exclusions during GPU queue waits, GPU jobs, pure tests, runtime locks and provider waits | Implemented |
| 31 | [Progress-based convergence, autonomous agent handoff and manual resume continuity](31-progress-based-convergence-and-resume-continuity.md) | Remove default wall-clock hard kills, replace flat 3-strike stalls with server-verified progress tracking, route technical convergence stalls to autonomous Research and Design Author tiers before parking on the owner, and preserve masked failure context on manual resume | Implemented |
| 32 | [Separate latency SLA targets from request-cutoff timeouts](32-sla-targets-vs-request-timeouts.md) | Mechanically reject unrequested SLA-matching request timeouts in design checks, surface production diff timeout advisories to independent review, and align all OneShot prompts around superseding cancellation, staleness checks and full latency measurement | Implemented |
| 33 | [Latency targets and inactivity guards across workflows](33-repo-wide-sla-timeout-and-activity-hygiene.md) | Check plans and production diffs for SLA cutoffs, share the measurement rule across workflows and renew desktop, preview and UI scan timers on progress | Implemented |
| 41 | [Finish the repair that interrupted the slice](41-slice-repair-and-measurement.md) | Keep local pin conflicts on the editing branch, carry forward approved measurements and preserve pipeline detail | Implemented |
| 42 | [Give build and escalation the current call contract](42-inherited-call-guidance.md) | Return permitted inherited call declarations to build using committed evidence | Implemented |
| 43 | [Let the diff critic see unchanged declarations](43-critic-evidence.md) | Use the candidate plan already available during build | Implemented |
| 44 | [Show the episode awaiting a decision](44-measured-track.md) | Keep owner attention on the measured subset | Implemented |
| 45 | [Accept a smoke input before the build needs it](45-build-inputs.md) | Let a stopped build receive its declared inputs | Implemented |
| 46 | [Keep repair instructions consistent on retry](46-repair-retry.md) | Preserve mandatory diagnosis instructions during a repair | Implemented |
| 47 | [Judge the outstanding repair against the reviewed candidate](47-critic-repair.md) | Keep the latest repair visible to the preliminary critic | Implemented |
| 48 | [Select methods against current evidence](48-method-choice.md) | Ground consequential choices in current evidence | Implemented |
| 49 | [Separate owner requirements from implementation choices](49-stack-context.md) | Carry explicit revisions into design sheets and worker turns | Implemented |
| 50 | [Avoid paying twice for the same smoke failure](50-method-decisions.md) | Reuse failed stage evidence across corrective messages | Implemented |
| 51 | [Use published evidence for technology selection](51-published-evidence.md) | Keep comparisons out of local product acceptance | Implemented |
| 52 | [Carry an explicit inherited test correction through the tests gate](52-inherited-pin-approval.md) | Bind a reviewed correction to exact content and retain the new pin | Implemented |
| 53 | [Retire an explicitly approved inherited model dependency](53-retire-model.md) | Preserve every remaining dependency and pin | Implemented |
| 54 | [Distinguish accepted design from implementation edits](54-critic-design-baseline.md) | Keep server-authored design changes out of the builder diff | Implemented |
| 55 | [Retain a reported stage failure for the next repair](55-stage-failure-evidence.md) | Distinguish a latency violation from a runner timeout | Implemented |
| 56 | [Keep unrelated feedback out of measurement](56-measurement-scope.md) | Limit measurement repairs to demonstrated misses in a passed metric | Implemented |
| 57 | [Read the owner's plan for the active slice](57-slice-plans.md) | Scope optional local guidance to one project, run and slice | Implemented |
| 58 | [Preserve an applied model retirement through a later design edit](58-retirement-after-retell.md) | Keep an unchanged approved dependency set pinned across retells | Implemented |
| 59 | [Distinguish current work from earlier changes after a retell](59-critic-after-retell.md) | Show the preliminary critic current changes and recent owner conditions first | Implemented |
| 60 | [Read live task snapshots with shared access](60-state-readers.md) | Release Windows state files before decoding and parsing | Implemented |
| 61 | [Carry binding decisions into the spec handoff](61-rulings-at-handoff.md) | Give the author the active ruling alongside preflight evidence | Implemented |
| 62 | [Preserve an approved dependency pin across successive tests](62-retirement-lineage.md) | Keep the validated contract after a runner omits its inherited manifest | Implemented |
| 63 | [Register additional tests on inherited runtime dependencies](63-inherited-runtime-consumers.md) | Admit only assigned consumers and pin the unchanged dependency definitions | Implemented |
| 64 | [Supply inherited tools required by assigned tests](64-assigned-test-tools.md) | Reuse tool dependencies without expanding service or secret access | Implemented |
| 65 | [Provide model paths to merged regression cases](65-regression-runtime-paths.md) | Include the pinned consumers sharing each active runtime tool | Implemented |
| 66 | [Run a full producer before a cold review consumer](66-gate-inputs.md) | Keep the supplied input private and share prepared output within the run | Implemented |
| 67 | [Package the tested candidate before startup](67-package-after-full.md) | Run the declared app build after a tests-only full gate | Implemented |
| 68 | [Reuse the full test report for a subsequent handoff](68-preflight-reuse.md) | Avoid a duplicate preflight without the producer input | Implemented |
| 69 | [Give the repair worker evidence when desktop startup stalls](69-desktop-timeout.md) | Capture job-scoped progress and wait locations once before cleanup | Implemented |
| 70 | [Separate test selection from desktop packaging](70-build-handoff.md) | Package an accepted build at a single handoff | Implemented |
| 71 | [Preserve verified startup recovery](71-startup-progress.md) | Retain the first recovery when a later smoke stage fails | Implemented |
| 72 | [Decide repair progress with binary criteria](72-binary-criteria.md) | Give workers a host-owned tree of required outcomes and missing evidence | Implemented |
| 73 | [Learn from partial repairs](73-partial-repairs.md) | Keep one proven reference and reuse complementary fixes without combining verdicts | Implemented |
| 74 | [Use the same evidence before retry](74-retry-evidence.md) | Prevent a different failure or a shorter run from resetting a stalled repair | Implemented |
| 75 | [Separate failed outcomes from useful edits](75-failure-evidence.md) | Show the failed requirement and withhold unsupported causal claims | Implemented |
| 76 | [Preserve the reference across test changes](76-stable-test-identity.md) | Match test cases across changed reports and flag missing evidence | Implemented |
| 77 | [Align the repair strategy with verified progress](77-stall-boundary.md) | Count new stalls after a verified partial recovery | Implemented |
| 78 | [Use measured smoke subconditions](78-smoke-criteria.md) | Compare existing observations with each declared bound and retain the stage verdict | Implemented |
| 79 | [Prevent recycled credit across evidence changes](79-comparison-boundary.md) | Start a new baseline when a changed comparison would hide an earlier recovery | Implemented |
| 80 | [Target the active repair](80-current-repair.md) | Keep current measurement gaps in the worker brief and retire initial test failures | Implemented |
| 81 | [Separate an unobserved measurement from a clean measurement](81-first-measurement.md) | Preserve a recovered gate when the first measurement exposes a different failure | Implemented |
| 82 | [Give the worker the same repair base the server uses](82-repair-anchor.md) | Identify the exact commit range for reporting files changed during a repair | Implemented |
| 83 | [Describe interrupted measurement evidence consistently](83-unobserved-metrics.md) | Separate missing observations from measured failures in repair guidance | Implemented |
| 84 | [Separate failed outcomes from evidence about a method](84-evidence-for-regression.md) | Distinguish repeated misses from proven losses and keep exact patch guards | Implemented |
| 85 | [Show the diff critic what actually failed](85-critic-repair-context.md) | Ground scope checks in the measured repair base and reserve rebuttals for review | Implemented |
| 86 | [Keep a complementary repair across an expanded test suite](86-complementary-case-alignment.md) | Show the gained and conflicting obligations using the reference test identities | Implemented |
| 87 | [Preserve the investigation on an interrupted repair](87-research-resume.md) | Restore a saved finding on resumption of the same measurement repair | Implemented |
| 88 | [Keep latency-sensitive decisions single-pass](88-single-pass.md) | Exclude duplicate inference and localize delays with existing evidence | Implemented |
| 89 | [Use earlier changes to choose the next measurement repair](89-measurement-history.md) | Pair measured misses with the changes already tried and locate the limiting step | Implemented |
| 90 | [Give automatic research the measured timing breakdown](90-research-timings.md) | Include retained scenario durations in the scoped investigation | Implemented |
| 91 | [Preserve the active slice when guidance returns](91-guidance-lane.md) | Keep the repair worker and RRSI context on the originating lane | Implemented |
| 92 | [Avoid blind resubmission after a host startup failure](92-host-prerequisites.md) | Distinguish unavailable resources from unnecessary startup dependencies | Implemented |
| 93 | [Target the current startup blocker](93-startup-target.md) | Prioritize a failed launch check on the same head while retaining earlier measurement evidence | Implemented |
| 94 | [Keep interrupted attempts from displacing repair evidence](94-measured-history.md) | Use four decided measurements after resuming a measured repair | Implemented |
| 95 | [Keep the proposed plan actionable on an owner card](95-plan-card.md) | Show an executable plan when a timing choice lacks a binding | Implemented |
| 96 | [Explain withheld gate inputs at the build boundary](96-gate-inputs.md) | Show the plan error that withholds a private gate binding | Implemented |
| 97 | [Scope escalation context to its slice](97-escalation-scope.md) | Separate past dependency failures from the current slice's evidence | Implemented |
| 98 | [Distinguish measurement identifiers from chapter identifiers](98-identifiers.md) | Show the existing identifier rules where the worker needs them | Implemented |
| 99 | [Apply related timing approvals in one tests turn](99-timing-set.md) | Confirm every pinned case before one contract handoff | Implemented |
| 100 | [Route a failed smoke stage with outstanding user input](100-smoke-input.md) | Surface a missing manual input linked to the failed stage before assigning a repair | Implemented |
