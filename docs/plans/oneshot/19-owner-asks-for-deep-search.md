# Step 19 — The owner asks for a deep search

The overall design is in the [overview](0-overview.md). The owner's words
reach the build through [step 14](14-owner-speaks-mid-build.md); this step
adds a third kind of word, a request for research, and the loop that turns it
into a design word.

Goal. When dozens of build and measurement loops leave the same defect
standing, the owner asks for a deep search. The server writes down what was
said, what was tried and what the owner said back; a researcher with web
tools looks for how others already solved it; a critic sends back whatever
repeats a tried approach or stops at official documentation; and the owner
gets one converged answer to put into the design.

## Why this step exists

| What happened | What it showed |
| --- | --- |
| `vtuber-ko-dub`, 2026-12-01: 29 measurements and about 160 build commits, and the owner's P0s (Japanese lines left in, broken Korean voice, wrong speaker, no emotion) still stood | Repairs inside the design kept circling; the design model never looked outside its own knowledge |
| A defect report reaches only the build agent ([#476](14-owner-speaks-mid-build.md)), and the design model's turns have `Read,Glob,Grep` only | There was no way to ask the design side for research |
| The owner asked for a deep search by hand. Fed the raw record, the first round repeated approaches the owner had already rejected and leaned on small or official repositories | The record must be organised as said → tried → owner's reply, and a round must be checked against it |
| Three rebuttal rounds in a research cell converged on one pipeline the owner put into the design | The loop works; it should be the app's, not done by hand |

## Decided with the owner (2026-12-01)

| Question | Decision |
| --- | --- |
| Where the owner asks | A third choice beside 결함 보고 and 설계 말: 딥서칭 요청, with the owner's direction as its text |
| What the researcher reads | A dossier the server builds per problem: the owner's words (quoted, dated), the commits that tried something, and what the owner said after hearing each |
| Who researches | A `research` role whose model is set in the loop settings, by default Codex Astra, read-only, with web search and fetch |
| Who rebuts | A `rebut` role whose model is set in the loop settings, by default the run's design model, read-only, no web |
| What the critic sends back | Anything that repeats an approach the dossier shows was tried, anything resting only on official documentation or a README, and claims with no user repository or run behind them |
| When the loop stops | When the critic finds nothing to send back, or after four rounds |
| Where the answer goes | Shown to the owner first; [설계에 넣기] sends it as a design word, with step 14's semantics (a running measurement stops and the design model rewrites) |
| A defect report | Unchanged: it still goes only to the build agent |
| How it ships | One pull request |

## Design

### The request

`POST /api/oneshot/spec/{repo}/research` takes the owner's direction
(1–4000 characters) in the stages a design word is taken in. One research
runs per run at a time; a second request while one runs is refused. The
run's `oneshot.research` keeps the direction, its time, every round's text
and verdict, and the state (`dossier`, `research`, `rebut`, `done`,
`failed`, `applied`). A restart leaves a running research stopped and
resumable from its last finished round.

### The dossier

The server collects the run's `told` (with `defect` marks and dates), every
measurement's status, error and stage notes, and the worktree's commit
subjects from the first build commit. One design-model turn with no tools
groups them per problem into: what the owner asked or reported (quoted, with
the date), the commits that tried something, and what the owner said after
hearing the result. The server keeps the dossier as the run's file
`research/dossier.md` beside the spec; every later round reads it.

### Research and rebuttal rounds

Round 1 is a `research` turn in the run's worktree with
`Read,Glob,Grep,WebSearch,WebFetch`, the way the planner's research runs
(`docs/plans/reliability/7-planner.md`). Its prompt carries the dossier, the
owner's direction, and the rule that users' repositories come before
official ones; each claim says whether it was read in code, a user's run or
only a README or paper. The answer is the round's file.

A `rebut` turn reads the dossier and the round, with no tools beyond reading
the worktree, and answers in a block: `converged`, or a list of items each
naming what in the round repeats a dossier commit, rests only on official
documentation, or is unsupported, and what to look for instead. A
non-converged verdict becomes the next research turn's input together with
the previous round. The loop stops on `converged` or after four rounds; the
last research round is the answer either way, and the record says which.

### What the owner sees

The run's screen shows the research state while it runs, then the answer
with its rounds folded under it. [설계에 넣기] posts the answer through the
design-word path (`tell`), trimmed to its limit by the research turn's own
summary block, so the design model rewrites with it. Nothing is sent
without that press.

### Resources

Research turns are outside calls with no GPU. Web fetches go through the
download ceiling of [step 17](17-download-cap.md).

## Steps

| # | Step | Status |
| --- | --- | --- |
| 19 | The 딥서칭 요청 choice, the dossier, research and rebut roles in the loop settings, the round loop to convergence or four rounds, and [설계에 넣기] | Done (#480) |
