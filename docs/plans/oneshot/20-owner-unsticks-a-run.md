# Step 20 — The owner unsticks a run

The overall design is in the [overview](0-overview.md). The owner's words reach
the build through [step 14](14-owner-speaks-mid-build.md). This step gives the
owner a way to act when the run cannot get past a gate.

Goal. When a run is stuck on contract tests that contradict the design, the
owner can see why and act on it from the run's own screen:

- The contract tests that contradict the design are rewritten before the next
  build.
- A higher model's proposal is one press away from the design.
- A running work turn can be stopped at once.

## Why this step exists

| What happened | What it showed |
| --- | --- |
| `vtuber-ko-dub`, 2026-12-01 23:55: after a design rewrite, the tests turn changed the tests whose items changed (T35, T65, …). It left T29, T30, T56, T64, T78 and T85 asserting the replaced flow, and pinned them | The tests turn was told to change only "the tests the changed items touch", and was not told which items changed. Pinned tests can then demand opposite things, and no build passes the gate |
| The build escalated three times (00:41, 06:36, 06:49). The higher model twice proposed a design change rewriting those tests, and the server held it for the person (`handoff.person`) | The screen showed only the reason and `[재개]`. `[재개]` resends the same build instruction without the proposal, so the run circled for six hours. The proposal had to be copied by hand into a design word |
| The owner wanted a design word to act at once, during a build turn | A word said during a build turn waits until the turn ends (step 14). The run's screen had no stop for a build turn. The task window's stop needs the work run's own turn id, which is not the one the oneshot records |
| A design word whose rewrite moves no design item returns straight to the build (`stage = back` when nothing moved) | A word that only fixes contradicting tests never reaches the tests turn |

## Decided with the owner (2026-12-02)

| Question | Decision |
| --- | --- |
| Which defects | All three in one pull request: contradicting pinned tests, the held proposal with no way forward, no stop for a build turn |
| The proposal | Shown on the stopped run, with why the build agent stopped. `[제안 적용]` sends it as a design word |
| The stop | `[멈춤]` on the running work turn's card. The stage stops where `[재개]` picks it up, and words waiting are taken in first |

## Design

### The tests turn rewrites every test the design contradicts

After a rewrite, the tests turn (`oneshot_tell.AGAIN`) is told two things:

- Which design items changed (`retold[-1].changed`).
- To change every contract test that the current design or the owner's words contradict. No test may still assert a flow the design replaced, and no two tests may demand opposite things.

### A contract word always reaches the tests turn

A word sent by `[제안 적용]` carries `contract: true` (`oneshot_tell.take`). A rewrite that took such a word has the tests turn next even when no design item moved. For an approved `fixtures` proposal, the tests turn corrects the fixture against the existing design. When the same queue also holds a design change, the design turn reads all the words together before the tests run. Other words behave as in step 14.

### The held proposal

`oneshot_stuck.proposal` is in the run's view while all of these hold:

- The run is stopped.
- The last escalation's answer is a `spec-update` the server held for the person.
- No word was said since.

The proposal shows the reason and the changed design items. For older proposals the screen still shows added or changed done and out items. The owner can edit the text before applying it. The counter uses the same character limit as the server.

When the proposal exceeds 12,000 characters, the run's design model edits its full text. A fresh call to the same model compares the edit with the original, checks both directions for changed meaning and quotes the edited wording covering each source line. The server checks the length, literal references and quoted evidence. A rejected edit gets one correction attempt. If the model cannot preserve the meaning within the limit, the original stays available for review and retry.

New proposals start editing when the server holds them. Opening an older oversized proposal starts the same process. The owner can compare the verified edit with its original and apply it explicitly. A local draft survives the arrival of a model edit.

`POST /api/oneshot/spec/{repo}/proposal/apply`:

- It accepts the proposal timestamp and the edited text. It checks the timestamp under the run lock and sends the original proposal when an older client omits the text.
- It sends the word through `oneshot_tell.take(contract=True)`.
- It is bounded at three times `MAX_TELL`, since the server composed it and the owner did not type it.

A stopped run takes the word in at once, as any parked run does.

### The stop

`POST /api/oneshot/spec/{repo}/stop` ends the worktree's running work turn through `work.stop` with the work run's own turn id. It is 409 when no work turn runs.

The screen shows `[멈춤]` on the card of a work turn, not on a one-shot model call. The stage stops with its reason, and `[재개]` resumes it, taking in words waiting first.

## Steps

| Step | What | Status |
| --- | --- | --- |
| 20 | The tests turn names changed items and rewrites contradicted tests; contract words take the tests turn; the held proposal with `[제안 적용]`; `[멈춤]` for a work turn | Done (#482) |
