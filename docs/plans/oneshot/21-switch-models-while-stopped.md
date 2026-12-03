# Step 21 — The owner switches models while a run is stopped

The overall design is in the [overview](0-overview.md). A run's models are
picked once, at its start (`oneshot.Models`). This step lets the owner change
them on a stopped run, so the run goes on after a subscription ends.

Goal. A run whose owner loses one provider, Claude or Codex, goes on to the
end on the other one:

- The spec, build, review and screen-critic models can be changed on a stopped run.
- The new model starts from a handoff the server writes from the run's records.
- A turn that fails because a provider's account is gone stops with that reason, and the card prefills a model the owner can still use.

## Why this step exists

| What happens | What it shows |
| --- | --- |
| An owner runs spec on Fable, build on Opus, review on GPT-6.2 and screen critique on Opus, then cancels one subscription | Every role on that provider fails from then on. The run's models are fixed at its start (`start` in `oneshot.py`; `cell` and `reviewer` in the spec past the commit), so no `[재개]` can get past it |
| The screen critic is hard-coded to Opus (`oneshot_critique.critic`) | Without Claude no run reaches the measurement: `ChatSession._say` refuses images on a Codex session |
| Deep search defaults to Codex's Astra (`oneshot_research.astra`) | Without Codex the automatic deep search a stuck run escalates to (#483) fails too |
| A turn on a logged-out CLI stops as `block`, "모델 턴이 실패했다 — …" | The owner has to read the CLI's message to learn the account is the cause |

## Decided with the owner (2026-12-02)

| Question | Decision |
| --- | --- |
| Which roles | Spec, build, review and screen critic. Deep search stays in its settings, and appears on the card only when its provider is the one lost |
| When | On any stopped run, whatever the reason, while no turn runs. Never mid-turn: a new model needs the handoff |
| Where | `[모델 바꾸기]` on the stopped run's card, with the start screen's model picker prefilled with the run's current models |
| How far | This run only. Past the PR it also moves the work cell and the Review Loop's reviewer |
| The handoff | Written by the server from the records, no model call: the spec and contract tests, the progress, the stop reason and recent failures with open findings. Not the earlier conversation |
| A saved partial or refused answer | The new model continues it, as `[재개]` does today |
| Review rounds | They continue: the new reviewer gets the open findings, and the round count goes on |
| A lost provider | Either provider. Its own stop reason, and the card prefills a model from the provider still logged in. The owner still presses the switch |
| The check on switching | Login and the model list only (`claude auth status`, `codex login status`, `channels.codex_models`), no model call |
| Verification | Tests, plus one real Codex critique call carrying images |
| What the screen shows | Beside each stage's record, the model that did it |
| Delivery | Three pull requests, 21a–21c; this plan rides in 21a |

## Design

### 21a — The switch and the handoff

`Models` gains `critic`, empty meaning today's default (`oneshot_critique.critic`). `GROUPS` maps `critic` to it. A Codex critic is taken like any other model (21b).

The start's model validation moves into one function that the start and the switch both call.

Two endpoints, one per store, both taking `Models`:

- `POST /api/oneshot/{rid}/models` for a run before its commit point. It writes `run["models"]`.
- `POST /api/oneshot/spec/{repo}/models` after it. It writes `oneshot.models`, the spec's `cell` from `build` and its `reviewer` from `review`. `work.session` and `loop.cell` read those already: a changed CLI starts a new session or cell, and the same CLI resumes with the new model.

Both refuse with 409 unless no turn runs (`oneshot_switch.switchable`):

- Nothing is `ending` (`oneshot_switch.ending`): no worker of the run or of its deep search is alive (a deep search is a worker before its state moves), and no turn holds the spec's worktree, such as the owner's own turn there. A holder's key is compared as the same directory, however it was spelled. The switch never takes the worktree itself, so an instruction queued for it is dispatched as before.
- Before the PR, the run is stopped, nothing is `working`, no `inflight` charge is pending and no deep search runs.
- Past the PR (`stage` `done`), the spec's own work is stopped.
- A run record whose bootstrap recorded the spec step is not switchable: the spec took its models, and `[재개]` only commits. The switch is made on the spec once the run moves. A bootstrap stopped after making the spec but before recording the step runs the step again, and that run writes the run's models, `switched` and `answering` into the spec it made.

The second read and the save hold `oneshot._lock` and `specs._files`, the lock the Review Loop moves the spec under, so a `[재개]` there wins. A switch saved by another window during the login check also wins: models that differ from the first read are refused.

Both views carry `switchable` and `ending` from one read of what runs (`oneshot_switch.state`); there `ending` means stopped, the Review Loop's stop past the PR included, with a turn still ending. The screen shows `[모델 바꾸기]` only when switchable: on the stopped card before the commit point, on a spec's stopped card, on the held board, on the measurement screen and on the summary past the PR. While a run is `ending`, the list and the open card read again until it ends; a stop only the owner can move is not read again. An open spec also reads again when a turn starts or ends in its worktree (`work-turn`), so a turn the owner starts there shuts the switch.

A switch of the spec group clears `design_author` and sets `spec_switched: {"routed"}`, whether a build's escalation had a model to go to before the switch rewrote what that is read from; the first switch's answer stands for later ones. A design revision the owner asks for later (`oneshot_tell.authored`) then runs on the new spec model. A build's escalation (`handoff.author_of`) goes to the new spec model, its CLI default included, when the task had a route then or an author was recorded since; a task with no route still goes to the owner. The recorded `author` stays as written. That escalation is the new spec model's turn too: it carries the handoff, which is marked taken only once the escalation's answer was applied (`handoff.served`); a failed, refused or stopped answer, or a proposal held for the owner, leaves it owed. A run record past its commit point refuses the run-store switch, since its turns are the spec's.

Before writing, each changed group's model, as `role_config` resolves it, must have its CLI report a login (`setup_chat.logged_in`: `claude auth status`, `codex login status`). A Codex model must also be in the model list. Neither check calls a model. A DeepSeek model runs on the relay's key and is not checked. A subscription that ended while the CLI stays logged in passes this check, and the first turn stops as in 21c.

The switch records `switched: {"ts", "roles": [...], "stopped"}`: the groups that changed, added to any still waiting, and the stop as it was, since `[재개]` clears the stop before the first turn reads the handoff. Past the PR, `review` is not listed: each Review Loop round's instruction is whole. The switch does not resume: the owner presses `[재개]`, as on any stop. The bootstrap carries a `switched` still owed, and `answering`, from the run record into the spec.

The handoff document (`oneshot_switch.document(store)`) is built from the records only:

- The owner's sentence and its restatement.
- The goal, the done and out items, the design as the R1 sheet renders it (cut to 12,000 characters) once R1 approved it (`design_head`), and the screens with their place and purpose once R2 approved them (`front_head`). A proposal still under review is not handed over.
- The contract tests and the gate command.
- The progress: the stage now, the PR, the commits on the run's branch since its start (the last 30; left out when git cannot read them), and the counts of build attempts, review rounds, critiques and measurements. Before the commit point: the run's step, whether the restatement is confirmed, and the environment card.
- The stop's reason and detail, the last broken check, the findings still to fix (`fix`), the last review's findings and the last deep search's answer. Each text is cut to 600 characters and each list to 30 entries.

The next turn of each listed group starts with the document, once:

- A one-call turn (`oneshot.turned`) has it before its text. Its accepted answer removes the group from `switched.roles`. A turn that fails keeps it, so the next try carries the document again.
- A build turn (`oneshot_build`) and a Review Loop repair of a oneshot (`loop.turn`, through `oneshot_switch.carried`) have it before the text sent to the work session. The send removes `build`, since the session keeps the turn from then on. That removal runs after the send and never raises into it: a failed save is logged and the handoff stays owed.

A saved partial or refused answer (`Partial`, `saved_again`) goes on as it does now. The continuation prompt carries the saved text, so the new model writes the rest.

`answering` holds the model of each role's last accepted turn; a build turn writes `build` as it is sent. The header lists the run's models with these folded under them (`단계별로 한 모델`).

### 21b — The critic on Codex

`ChatSession.say(images=...)` on a Codex `app-server` session sends each image as a `{"type": "localImage", "path": ...}` input item of `turn/start`, before the text, as Claude's turn carries them first; the item is the one the app-server schema that Codex 0.172 generates for itself lists (`LocalImageUserInput` in `v2/TurnStartParams.json`). The isolated Codex (`exec`) still refuses a turn with images. The switch, the start screen and `critique` no longer refuse a Codex critic. The critic's prompt and the parsing of its findings stay as they are. The default critic stays Opus.

A real call verified it once, with two real screenshots of the realtime-screen-translator run (`build/r1`, `S1-desktop-full.png` and `S3-desktop-error.png`), on `codex:gpt-6.2-sol` at `high` through the session `oneshot.ask` builds for a Codex critic. The text named only the files. The answer quoted the "번역 끄기" button, the error text "저장된 키를 읽지 못했습니다. 앱과 연결하지 못했습니다. 잠시 뒤 다시 해 주세요." word for word, and found that the stored key shows "없음" right above that error, all visible only in the images, and closed with a well-formed `oneshot-critique` block.

### 21c — A lost provider

A turn whose failure text starts with the CLI's own logged-out words stops with reason `provider` and the provider's name, instead of `block` (`oneshot_lost`). Only a turn's failure text is read, from its start, never a model's answer, which may quote anything: a turn Claude refused carries its notice first and the answer after it. A failed Claude result arrives as `done` with `error`, and the work session's turn reads it as well as an `error` event: the model turn in `oneshot.turned`, the work session's turn in `oneshot_build.Turn`, and the automatic deep search whose failure stops the run (`oneshot_escalate.resumed`). The words were read on 2026-12-03 by running each CLI against an empty config folder, so the owner's own logins were never touched:

| CLI | What it said |
| --- | --- |
| Claude Code 2.1.334 | `Not logged in · Please run /login` |
| Codex 0.172, `app-server` and `exec` | `unexpected status 401 Unauthorized: Missing bearer or basic authentication in header, …` |

What a CLI says when the login stays but the subscription has ended could not be produced here, so it is not recognised yet: such a turn still stops as `block`, and its words go into `oneshot_lost.SAID` once a real one is seen.

Reading Codex's words showed that `exec` reported a logged-out turn as `None`. It prints its own retries first as `error` events (`Reconnecting... 1/5 (…)`), and the session ended the turn on the first of them while reading the message from the wrong field. The session now skips the `error` events that are retries and ends on the first failure that is not one. In the run read here, that was the closing `error`, followed by `turn.failed` with the same words.

The view of a `provider` stop carries `lost` (`oneshot_switch.lost`): the provider gone, the run's roles on it, the provider still logged in, and `suggested`, which names for each of those roles that provider's model (Opus for Claude, Codex's own default for Codex). The logins are the switch's own check, read again at most once a minute while the card polls, with views read at the same time waiting on one check of the same provider. When no provider is logged in, `suggested` is empty and the card says to log in to either one. When one is logged in but its model list could not be read, `suggested` is empty too, and the card says the models were not filled in. Once every role has moved off the lost provider, the card says so and leaves `[재개]`.

The card says which provider was lost and that its roles were filled in. `[모델 바꾸기]` opens on the suggested models, and the owner still presses `[바꾸기]`. When the deep search's model is on the lost provider too, or the run already holds a deep-search model, the picker also shows a deep-search row, so a later switch never drops it unseen. Its value is saved as `oneshot.models.research`, which `GROUPS` maps so that `role_config("research")` takes it over the settings. An empty row is not saved, and the deep search then reads its settings as before; emptying a row set earlier is a change on its own. A row holding only an effort is kept and shown the same way. Emptying it is refused with the reason when the settings' model cannot be named, for example when Codex's model list cannot be read. A deep search starts from its own dossier, so a change to it carries no handoff.

## Steps

| Step | What | Status |
| --- | --- | --- |
| 21a | `critic` in `Models`; the switch endpoints on both stores; the login check; the server-written handoff sent once per changed group; each stage's model on the screen; this plan | Done (#488) |
| 21b | Codex sessions take images; the critic can run on Codex; one real call | Done |
| 21c | The `provider` stop with prefilled models from the provider still logged in; the deep-search field when its provider is lost | Done; an ended subscription's own words are not recognised yet |
