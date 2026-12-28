# Development and checks

How the parts fit and which document answers what is in
[architecture](architecture.md).

Packaged Windows users follow [chat setup](chat-setup.md). Building and
publishing a self-contained installer uses the separate
[Windows release procedure](windows-release.md); the commands below remain
the source-development workflow.

### Preparing evaluation inputs

The [retained snapshot](architecture.md#evaluation-inputs) supplies 79 ignored
JSON inputs. A full clone that has the snapshot commit and its history works
offline. For a shallow clone, provision the tag and history explicitly before
running checks. This is the only network step for restoration.

```powershell
git fetch --unshallow --no-tags origin refs/tags/eval-inputs-model-overlay-opt-01-v1:refs/tags/eval-inputs-model-overlay-opt-01-v1
```

For a full clone missing the tag's objects, omit `--unshallow`. The tag must
resolve to `9bbe22dda897a1839ff76b1e1d561f3f3b9be4f3`. A different tip cannot
substitute for the pinned commit.

```powershell
python tool/eval_inputs.py
python tool/eval/model_overlay_inputs.py
```

The first command restores the original paths and the second builds the two
[opt-01 inputs](self-improvement.md#model-overlay-optimization). Neither
command runs a model. If a file differs, inspect it and save your local
version separately before restoring. Rerun the same command after an
interruption. Pytest prepares the inventory before collecting guard and
replay tests. Only opt-01 tests need the additional builder. CI provisions
full history before the offline jobs, including the Windows worker checkout.

### Source checks

```powershell
python -m pip install -r requirements-dev.txt
python -m ruff check tool
python -m pytest -q tool/test_verify.py
python tool/lint.py --check
python tool/debt.py check
npm --prefix web ci
npm --prefix web run lint
npm --prefix web run build
python tool/graph.py
python tool/omm_scan.py
```

Inside a virtual environment, run with that environment's Python.
`graph.json` is generated from the shared rules and excluded from git.
The Android build runs separately and also needs Rust Android targets and NDK
27.2.12479018. It requires the original release key and verifies its pinned
certificate before delivery. See [mobile build and acceptance](mobile.md#android-apk).

Building the map against real projects can pull in those projects' paths and
state, so the result is not added to the public copy. Regenerate the map file
with the `python tool/graph.py` command above.

During development, select the changed test files or specific cases. Do not
repeat the server's declared round command. Direct whole-directory pytest is
refused before execution; the final-verification owner alone may start it.
Focused files, `-k`, `-m` and `--lf` stay serial by default; `-n 0` explicitly
selects serial diagnosis. Each hosted Windows shard uses four workers. The
local final owner samples Windows CPU and available memory once, selects one
to four workers and defaults to at most two when load is unknown.
Install `requirements-dev.txt` before running; the configuration requires xdist.
The scheduler balances cases with differing duration without dropping tests.
Small worker queues let a failed run stop after its first failure. Use
`--maxfail=0` when diagnosing every failure in one run.

On Windows, the test process uses `TEMP` for temporary repositories instead of
an inherited application-specific `TMPDIR`. Explicit pytest `--basetemp` still
selects the fixture root. Use `--durations=25` to profile setup, call and teardown
separately; avoid simultaneous full suites competing for the same machine.
See [verification runtime diagnosis](research/verification-runtime.md) for the
measured regression and the review runner's shared deadline.

## Reviewing a regression test

Trace the input through the product call to the observable result. Name a
specific defect that should fail the check. For a suspected ineffective test,
reproduce that defect locally with a temporary substitution. Check where the
test fails, then restore the real implementation and check that it passes.
A collection count, duration or passing run cannot establish this.

- When checking absence, also check what must survive. A redacted log should
  still contain the surrounding output and the replacement label.
- For a batch, account for the expected inputs before checking each result.
  For a callback, verify that the caller actually invoked it. Join workers and
  check their results in the test. Unhandled thread exceptions fail pytest.
- For a refusal, verify the attempted operation and the specific error. An
  earlier setup failure must fail the test.
- Compare the inputs and observable effects before consolidating two tests.
  Keep different boundary cases, share the repeated check, and start expensive
  scenarios at the earliest state the contract actually needs.

## Test costs

The Windows job assigns each discovered test module once, largest estimate
first, to the lightest of four shards. Each uses the checkout's
`.github/scripts/windows-costs.json` (worker seconds and case count per file).
The initial median times and maximum counts came from Actions runs
48436598285, 48947001706, 48971100622, 48977115704 and 48979441873.
New files receive the median module weight. Removing a file removes it from
the plan. A retry of a failed job keeps the original allocation.

Each Windows job uploads an attempt-specific `windows-costs-*` artifact for
90 days. Download one attempt per directory. The local final command records
`.pytest_cache/wiki-costs.json` for diagnosis. For a focused measurement use
`python -m pytest tool/test_verify.py -p tool.suite_cost --suite-report=.pytest_cache/focused.json`.
Setup, call and teardown include fixture time. Their sum across workers can
exceed elapsed time. Check outcomes before comparing timings.

The hosted check compares accumulated worker seconds with the reviewed
estimate for those modules. With at least five unchanged case counts on files
estimated at five seconds or more, the runner slowdown allowance is capped
at 1.5. After excluding the largest module supporting a slowdown, at least
two thirds of both remaining eligible files and their baseline seconds must
show that slowdown. Speedups never inflate measured cost. The shard's reference is its share of
the smaller of the snapshot total and the original 12,601 worker seconds.
Refreshing weights alone cannot raise that ceiling. Growth above both 25%
and 300 normalized worker seconds fails the shard. Inspect the largest increases and slow cases
before updating the baseline. A test failure retains its own exit code.
Use the following commands from the repository root with extracted artifacts.

```powershell
python -m tool.suite_cost artifacts/run1 artifacts/run2
python -m tool.suite_cost artifacts/run1 artifacts/run2 artifacts/run3 --candidate artifacts/proposed.json
```

Compare skipped and inconsistent outcomes across attempts of the same commit.
Investigate the original failure even when a retry succeeds. Review proposed
weights from at least three distinct, complete, successful runs. Each directory
must contain one commit, run ID and attempt. Keep partial retries separate for
diagnosis. Compare totals with the previous
snapshot and the initial 12,601 worker seconds. Keep the snapshot fixed until
the cost changes are understood. Check that new expensive cases exercise a
distinct failure mode. Test policy combinations directly and retain real
integration coverage for the boundaries they depend on.

## One final-verification owner

Implementation and repair use affected checks. After independent review allows
the final candidate, the application calls `tool/verify.py` once. The same
helper is available outside the application:

```powershell
python tool/verify.py final --base main
python tool/verify.py status --base main
```

`status` only reads proof; it cannot dispatch CI or start local tests. A successful
result is reused across sessions, sibling worktrees and merge clicks when the
commit, merge base, command and recorded environment still match. A failure or
interruption is retained and never automatically retried on the same identity.
After diagnosing and resolving a local environment failure, an intentional retry
uses `final --retry-reason "<cause and remedy>"`. The previous attempt remains in
history. CI retries use the existing GitHub run; neither path retries silently.
In the managed Cloud loop, resume requires a recorded investigation note after
a same-head failure. A new note authorizes one retry of a failed local final;
it never authorizes a CI retry or discards the original failure.

| Repository/setup | Final owner |
| --- | --- |
| Public, active configured GitHub workflow | GitHub-hosted CI |
| Private, missing/disabled CI, or no GitHub setup | One bounded local run |
| Explicit local mode | Local, without querying GitHub Actions |
| Task with a frozen local preservation contract | Local, including its mandatory preservation checks |
| CI already requested but failed/unavailable | Retain the CI owner; stop failed or pending, never duplicate locally |

The tracked `verification.toml` declares the round command, complete local
command and optional hosted workflow. It is read from the candidate worktree;
only the ignored local override comes from the original project checkout.
Existing projects without it retain their
adapter's final command, now under the same local owner. Unknown path mappings
run only a cheap patch check during repair and defer broad coverage to the final
owner. Frozen preservation checks remain mandatory.

To keep a clone local, including when a public repository becomes private,
create the ignored `.wiki/verification.toml`:

```toml
[verification]
mode = "local"
```

Auto mode decides before execution and records its choice. It does not dispatch
CI for private repositories. The hosted workflow also refuses private-repository
jobs. A confirmed missing/disabled workflow selects local; an uncertain workflow
lookup on a known public repository stops pending. No account token, paid runner or self-hosted runner is required for local
mode. Local execution holds the repository's final-run lock (in its git common
directory, so another repository's final run is not held up) and uses the existing
process-tree cancellation. A run is cut as stuck when its output has not grown for
ten minutes (`runtime.IDLE_SECONDS`), not by how long it has run: a suite that takes
19 minutes keeps printing, a stuck one does not. Gates run Python unbuffered so each
test's mark reaches the capture as it passes. Two hours (`verify.FINAL_SECONDS`) is
only a ceiling for a run that keeps printing without end; every other gate (rounds, a
refactor freeze's baseline) has the same ceiling (`specs.GATE_SECONDS`). Busy, interrupted and
unavailable verification stays pending instead of starting implementation fixes.

CI runs on an explicit final request, not every repair commit. PR updates cancel
the older candidate without starting another full run. On first installation,
the workflow is not yet on the default branch: after review, the `ci-final` PR
label can bootstrap one hosted run. Its commit and base must match the reviewed
candidate. A label run names the base tip; both its identity step and the local
result reader normalize that tip to the reviewed merge base. Only a new commit
or an explicit final request can cancel an older final run; unrelated labels
cannot cancel verification. Ordinary PR events do not run the suites. CI includes Windows Python
and native fixtures, lint, debt and frontend build/browser
checks. JUnit reports are retained for three days. See [test costs](#test-costs)
for longer-lived measurements and the Windows budget.

The app verifies the current run/attempt again before merge. Hosted native fixtures
do not establish that installed hooks or the person's actual app window work;
those need a scoped real-host check. Passing targeted checks does not grant merge.

The automatic checks use a temporary project. Real users' conversation records
are not test input. They confirm settings merging, reinstalling, paths with
Korean characters and spaces, and settings separation between same-named
checkouts. A real OAuth sign-in, the host's automatic events and the answer
quality review are not part of these results.

Having changed a hook implementation, follow the
[host confirmation procedure](hooks-setup.md) as well. Before publishing, run
the [public-copy update procedure](publishing.md) over the files and the git
history.

Terminal translation is manual: select output, remove private values in the
preview, then confirm sending it to the external translator. Merely enabling
the Korean overlay never uploads terminal output. Agent and Review progress
continue to use the selected overlay mode. Settings offers Off, Full and Partial.
Partial translates completed Agent and Review replies and question choices;
progress and tool descriptions retain their original language. The completed
reply is `Turn.text` after the provider's `done` event, including the interval
when the server is still running the gate. Wiki, retrospective and Next Task
conversations use the full overlay in Partial mode. Off suppresses every
automatic overlay request. Existing binary settings migrate to Full or Off.

The code-change disclosure lists every changed file, including binary and
untracked files, using Git's full numstat inventory. Each file has its own
keyboard-accessible toggle and loads a separate patch when expanded. The
200,000-character preview limit applies to that file, so a large earlier
patch cannot hide later files. Symlinks and large untracked files remain in
the list with an explicit content omission. Paths are selected from that
inventory and passed as literal Git pathspecs; the index is never changed.

Task model controls include a FAST switch, initially OFF. It requests native
CLI processing speed, independently of reasoning effort: Claude receives
process-local `--settings` with `fastMode`, and Codex receives `service_tier`
plus an explicit thread/turn service tier. OFF explicitly requests standard
speed even when the CLI account defaults to fast. A change resumes the same
conversation on the next turn. Queued instructions and the task's saved cell
carry the choice into subsequent implementation fixes. Unsupported models
disable the switch. An unresolved Claude default also disables it; choose
the Opus alias or a documented Opus 4.8, 5 or 5.5 identity to request FAST.
Unknown future model names do not imply support. Provider account access, billing and fallback remain
provider-owned. These mappings follow the
[Claude fast-mode documentation](https://code.claude.com/docs/en/fast-mode) and
[Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).
Local launch and protocol tests verify requested settings; they do not
measure paid account speed or prove that a provider granted the requested tier.

The center pane's App structure tab displays the selected repository's `.omm/`
documents. A repository without them offers an Add .omm button; reading the
tab does not create or regenerate documents. Explicit creation uses a native
model CLI to read source behavior, then the installed `omm` CLI to write
descriptions and labeled Mermaid diagrams. Install `oh-my-mermaid` first.
`python tool/omm_scan.py --repo <path> --model <model>` requests a manual scan;
without arguments it scans wiki-agent with the default Claude login.
Generation preserves existing maintainer fields and seeds staged CLI writes
with existing OMM metadata. Publication includes native history, timestamps,
update counts and parent children; unchanged fields are not rewritten. Staged
cleanup removes metadata-only obsolete generated elements and reconciles parent
registries, while elements with maintainer content remain. Existing maintainer
fields are not republished from a stale staging copy.
If document content, native metadata or tree membership changes during staging,
publication stops before replacing or pruning live files. The failed refresh
is recorded and requires an explicit retry rather than another automatic paid
scan. This detects staging conflicts, not a cross-process filesystem transaction.
The staged output is validated before publication. Diagrams initially fit both
dimensions of their viewport. Wheel zoom and the zoom buttons enlarge them;
right-button dragging moves an enlarged drawing. Zoom cannot go below the
fitted size and dragging is disabled there. The upper-left reset button restores
that fitted view. A box opens its saved child diagram or leaf description, and
the breadcrumb returns to a parent or the overall view. Keyboard users can
activate boxes with Enter or Space and use plus/minus, arrows and Home for the
viewport. The Korean overlay translates human node/edge labels before Mermaid
layout, perspective names and prose; source paths, node IDs and the Mermaid
original retain their source text. Frontend builds never run the scanner.
When the person clicks Merge, the server refreshes existing `.omm` documents
on the clean PR checkout (structure refresh, 구조 문서 새로 고침). It reads only
what the PR changed since its merge base, and only the nodes that own those
paths, on the model chosen in Settings; with no model chosen the refresh is
skipped, and an answer of no change leaves `.omm` as it is. Wiki lint repairs and
document indexes enter the same maintenance commit and PR. A changed head
receives another independent review and final gate before the clicked request
continues. Failure blocks merge and preserves the edits. Completed preparation
is reused for that exact head; no scan writes into the base after merge.
PowerShell instruction lint uses the PR worktree's command catalogue when that
worktree supplies one. It reads the documented command and PowerShell 7 requirement
lists as literal data alongside the running app's forms. Catalogue code is never
executed. If the file cannot be parsed, the app's existing catalogue still applies
and any unregistered instructions are reported.
Five-second polling only reads saved documents. Repositories without `.omm`
retain explicit creation through Add .omm. The wiki and evidence maps keep
their own purposes.

Frontend builds retain previous content-hashed assets because an open window
can still import an older Mermaid chunk. If a chunk is already missing, the
diagram error offers a screen reload to load the current build. A missing
JavaScript asset is separate from a repository without `.omm`. Retained build
assets may be pruned while the app is closed if storage becomes material.

The [mobile companion](mobile.md) shares the desktop server. Paired phones
keep a focused portrait pane and a compact PC-style landscape workspace. APK 0.1.3 selects screen orientation and
layout together from its native menu without orientation detection. Portrait
uses bottom navigation; landscape shows a foldable task rail plus conversation
and selected task, with optional full-width focused panes. These styles are remote-only; local PC windows retain their
existing breakpoints, including a single pane through 1100px. Secondary task settings and diff contents are disclosed
on demand. `python -m pytest -q tool/test_mobile.py`
checks pairing and the WebSocket bridge. With Playwright available,
`python web/tests/mobile_browser.py --live-tunnel` verifies phone layouts and
real HTTPS transport against a synthetic fixture, then stops its own tunnel.
`python web/tests/mobile_sync.py` checks two-client live conversation and
reconnect against real record/feed producers over a loopback-only TLS relay;
its model is stubbed and it never publishes user data. `tool/test_sync.py`
checks identifier-only invalidations and feed replay/restart cursors.
The Android build runs release pairing-link tests and lint, then verifies
signing, alignment and permissions before writing `raw/android/wiki-agent.apk`
and `raw/android/wiki-agent.aab`. Signing-key ownership, Galaxy installation
protection, prerequisites and device acceptance are in the same mobile guide.

The agent pane reads `GET /api/work/diff?path=…` every second during a turn
and every five seconds while idle. It includes staged, unstaged and untracked
files without changing the index. The collapsed panel replaces the right-side
specification summary above the task tabs, with added/deleted lines and file
counts. Its position is independent of transcript scrolling and the selected
tab. A task's base persists across turns,
commits and restarts; its current merge base excludes integrated upstream changes.
Git supplies totals independently of the capped preview. Binary files and unread
symlink targets are identified without claiming text line counts. Questions in
Agent, Next Task and Planner share chapter cards, Markdown examples and the
Korean overlay; submissions retain original option labels.

`GET /api/providers/{claude|codex}/usage?path=…` reports tokens and provider
status for the task model row. `GET /api/providers/usage` gathers account limits
from work, conversation and review sessions for the rail footer. Each provider's
quota windows are displayed separately, with only the reset date and time.
Codex reads its public account quota through app-server, cached for one minute.
Claude reads its existing CLI OAuth login's account quota, cached for five
minutes, including failures. It never refreshes or writes credentials. SDK
rate-limit events supplement this reading; missing utilization does not erase
a measured percentage for the same reset window. SDK events use a fraction,
while the account endpoint supplies a percentage. Missing account fields are
shown as unavailable.
The response's `provider` names the attached session even if the next-turn
model selector differs. Diff stdout is read to 200,001 characters and the Git
child is stopped at the limit; a ten-second watchdog reaps stalled children.
`python -m pytest -q tool/test_agent_panel.py` checks real Git changes, question
replay and both providers' event fields. Restart the app after rebuilding the
screen so its Python server loads the updated routes too.

New tasks create a branch with `git switch -c` in the selected repository;
they do not create another checkout or a `<repo>-worktrees` folder. Only one
branch can run in a checkout at a time. Starting or opening another branch
waits for active work/review. New task creation carries compatible staged,
unstaged and untracked changes through Git's ordinary switch; Git refuses
overwrites without committing or stashing anything. Explicitly reopening an
existing task still requires a clean checkout. Existing linked
worktrees remain readable, and external PR review can explicitly use one.
The original repository cannot be deleted through worktree cleanup.
New tasks started from another managed task use its saved base branch, so the
previous task's commits do not leak into the next PR. A restart releases an
interrupted survey's checkout reservation without replaying its writes.

Implementation sessions use full access: Claude starts with
`--dangerously-skip-permissions`; Codex uses `approval_policy="never"` and
`sandbox_mode="danger-full-access"` at process, thread and turn boundaries;
Gemini (`agy`) runs `agy acp` directly in the assigned checkout with full host
toolchains and environment (omitting ambient provider/gate-only secrets) inside
a kill-on-close job, without AppContainer, ACL leases, or shadow checkouts.
An old saved permission toggle cannot downgrade these sessions. Questions
about the intended result still wait for answers. Read-only review, Cloud
verification, and explicitly non-bypass write sessions keep their confined
execution scopes.

Implementation and repair agents may commit, push and open their task PR.
Reused PRs receive the current title, requirements and completion evidence.
Independent review approval and a passing final gate stop at Merge. Saved
`auto_merge` settings cannot authorize a merge. Clicking Merge prepares wiki
lint repairs, `.wiki/corpus.json`, `.wiki/graph.json` and existing `.omm` on the
PR branch, commits them and pushes to that PR. A changed head receives review
and a final gate. The clicked request names that exact head, PR, base and
specification revision; a later repair or revised requirement cancels it.
A queue waits for confirmed merge.
After merge, a clean shared task checkout returns to and fast-forwards its
base. The reviewed local branch is deleted only after its content is verified
on that base, with an atomic expected-head check. The remote branch is deleted
with a lease on the reviewed head. Busy or dirty checkouts, newer commits and
unrelated branches retain a visible cleanup-pending task. Ref removal waits
for base synchronization, and another shared-checkout task cannot start while
cleanup is incomplete. Cleanup is persisted and retried across restarts;
a merged task disappears from the rail only after
cleanup completes. Drafts remain under Start pending.
If that base is already open in a sibling worktree, the selected checkout uses
one reusable `wiki-base/<checkout-id>/<base>` branch tracking the remote base.
This creates only a Git ref, not a checkout. Merge cleanup also fast-forwards
the clean, idle sibling checkout holding the actual base. Busy or unpublished
base checkouts remain pending; unpublished local commits are preserved.
Survey handover validates this branch's actual upstream base and
repository too. New tasks may use a fetched fast-forward of their saved base
without changing an occupied branch.
Starting from a reopened merged task refuses an ahead or divergent saved base,
or an unverified upstream, before creating any branch. Resolve that history
explicitly; unpublished sibling work is never silently imported into the task.

A manually published PR whose branch is already open in the selected checkout
reuses that directory after verifying its clean state and exact PR head. It
keeps the branch-derived task ID, rather than using the repository folder name.
Busy checkouts and unpublished edits are refused before attaching metadata.
Cleanup closes the review cell and removes only that PR's `raw/review/<repo>/<pr>`
artifacts. Requirements, round verdicts and deferred P2 remain in the spec.

Review approval also requires a clean merge preview against the fetched base
tip. `git merge-tree --write-tree` checks this before review, around the final
gate and immediately before merge, without altering working files or the index.
A merge base alone cannot detect conflicting independent advances of `main`.
A conflict uses the existing implementation session for one integration repair
per base tip. The resulting commit must contain that base tip, pass checks and
receive new review. Cloud and external tasks retain their implementation owner;
planning tasks stop for preparation. A failed repair is persisted and cannot
silently restart the same attempt after a server restart. A failed automatic
merge clears its retry flag and remains visible. Diagnosis and regression scope
are in [architecture navigation and merge conflicts](research/architecture-navigation-merge-conflicts.md).

Errors are recorded locally in `raw/errors.jsonl`: HTTP refusals and exceptions,
agent/query failures, review startup and cleanup failures, uncaught server/thread
exceptions, and browser errors/rejected promises via `POST /api/errors`. Records
carry UTC time, source and workflow identifiers; exceptions include stack traces
without frame locals. Request bodies, prompts, headers and URL queries are not
recorded. Known credential formats and secret environment values are redacted.
Files use UTF-8 without BOM and rotate at 2 MB with three backups. Logging failure
falls back to redacted JSON on stderr and does not change the original response
or workflow result. Review blockers include task, PR, round and reason; caught
task-check exceptions retain their traceback. Browser reporting is
limited to twenty errors per loaded page. These local records are not uploaded.

Investigation and verification scope are recorded in
[task lifecycle recovery](research/task-lifecycle-recovery.md).

The server retains gate execution, PR recovery and independent review.
Ordinary completion and planner publication stop at the published PR until
the person explicitly starts Review Loop. Once requested, rounds and restart
recovery remain automatic within that loop.
An unfinished correction does not start another review on the same head.
Commands registered with `is_backgrounded=false` finish in the foreground turn,
even when they emit a terminal task notification; they create no pending
automatic reply. Later backgrounding updates restore background waiting.
Collected background commands without notifications also owe no extra reply.
Diagnosis and subprocess/review
reproductions are in [background lifecycle](research/background-lifecycle-architecture-refresh.md).
Empty answers are failed work turns; incomplete reports get one continuation
in the current round, then a visible stop if completion is still unverified.
Continue resumes the pending correction before a new review. Claimed fixes
require a new commit; evidence-backed disagreement can keep the same head.
One server per hub holds `raw/server.lock` before startup recovery, preventing
a second window or development server from stopping live tasks.
Startup automatically resumes active loops and tasks stopped by a previous
restart, rechecking current checkout, head and pending repairs. User stops and
genuine blockers remain stopped. The minute poller also reattaches active
states without a loop driver, and shuts down with its owning server.
The work prompt and review skill explicitly reject manual per-round clicking.
`python -m pytest -q tool/test_loop.py tool/test_runtime.py tool/test_agent_panel.py tool/test_suite.py`
checks correction ordering, automatic restart and orphan recovery, process
ownership, empty-answer failure and completion handoffs after publication errors.

The Suite tab beside App structure lists the selected repository's live cells
and 100 recent executions from existing work, planning, review and conversation
records. It refreshes every two seconds, filters by status and expands model,
time, prompt, steps, answer and error details. Existing records without new
metadata keep an explicit unknown label. An unmatched historical instruction
is interrupted, not completed. Task cells link to their Agent or Review pane;
portrait phones also have a Suite header button. `test_suite.py` checks project
isolation and live-to-history transitions; `web/tests/task_browser.py` checks
filters, polling, details, task links, recovery from read errors and mobile fit.

Every implementation ends with a test cleanup pass (`tool/prompts/work-spec.md`).
A task whose branch changes anything beyond Markdown, `.wiki/` and `docs/`
must send a `test-cleanup` block with its `done-report`: the test files it
audited and each test it removed, with the reason. A report without one gets
one follow-up turn asking for the cleanup; a second miss stops the task with a
fault. The accepted report goes into the PR body under 테스트 정리, and code
review grades a deleted live test P1 and a dead test left behind P2.
Repairs owe the same report: every repair turn the review loop sends (a
refused review, a failed gate, a merge conflict, a failed local verification)
goes through `loop.told`. When that turn's commits change code, it needs a
valid `test-cleanup` block, asked for once more before the loop stops, and the
report replaces the stored one (`sweep.held`). That stop leaves
`cleanup_owed` on the spec, so a resumed loop asks for the report before it
checks or reviews anything, measured from the commit before the repair.
`python -m pytest -q tool/test_specs.py -k cleanup` checks the follow-up, and
`python -m pytest -q tool/test_loop.py -n 0 -k "code_repair_owes or gate_repair"`
checks the repairs.
The app's update card is described in [chat setup](chat-setup.md#updates);
`tool/test_update.py` checks it against a temporary origin.

An idle task's requirements can be edited in its spec panel. During a turn,
later instructions can be recorded through a `spec-update` block before the
completion report. Revisions preserve prior requirements and invalidate old
review approval; the next agent turn receives the current spec.
`python -m pytest -q tool/test_task_workflow.py` verifies these transitions.

Markdown file links, including absolute paths and line numbers, open the
source drawer. HTTP/HTTPS links use the system browser in the Tauri window;
normal browser tabs keep their native link behavior.
A Markdown image with a local path in an agent's answer or question option is
drawn in the chat pane through `/api/image`, which serves only an image file
inside that worktree or the temporary folder. This is how an agent asking to
approve a visual change shows its before and after (`chat_session.CLAUDE_ASKS`,
`codex-choices.md`); a web address stays its alt text.
`python web/tests/task_browser.py` checks fixed diff visibility across scrolling
and tabs, translated specification reading and original editing, all CLI quota
windows, task tokens, native notification dispatch, compaction progress and
deletion across reload, plus file citations, an agent's local image decoding in
the chat pane and link dispatch using synthetic data.
`python web/tests/window_project_browser.py` checks that two pages on one server
keep their own projects, that the rail names another project's running turn by
the server's answer and shows its waiting approval, and that the close question
skips a window with another still open and counts every window's work.
`python web/tests/oneshot_browser.py` checks the oneshot run's screens on
synthetic runs: the rail marks a run that waits, a gate sheet needs every item
decided, folded or not, and records the folds opened, the re-shown sheet opens
what needs a decision again, the feature board moves a card by drag and by the
arrow keys, and a stopped run resumes. The start form keeps `PC 앱` shut until
the server says this host builds it, and never sends a shut kind.
`python web/tests/screen_state_browser.py` checks that a theme change repaints
the terminal without reopening its shell (stubbed `pty_open`/`pty_close`) and
that run details recover from a failed read with 다시 읽기.
`python web/tests/focus_switch_browser.py` checks that an answer still streaming
keeps its progress after a switch to another focus and back; the record's
question row carries the run id, so only a recorded answer of that run replaces it.

Refactoring is a conversation focus immediately after Next Task
(`docs/plans/refactor/7-purpose-modes.md`). Three mode cards pick one purpose:
`preserve`, `simplify` or `rework`. 리팩터링 시작 runs a read-only survey of the
selected repository on the focus's model. The survey shows its progress (with
Stop and Resume), the base commit's gate, its coverage and each pipeline
explained through the overlay. Its specs are ordinary cards below the
conversation. A survey card is refined only in the conversation, in place.
It lists why it cannot start and offers 다시 확인. Its Start picks the
execution model, defaulting to the survey's. Started, it is an ordinary task
with the 리팩터링 검증 table. A mode change keeps the conversation but locks the
unstarted cards of another mode. Runs of the earlier cleanup/restructure/full
workflow are listed read-only. Tests are `tool/test_refactor_survey.py`,
`tool/test_refactor_run.py`, `tool/test_refactor_profile.py` and
`web/tests/refactor_browser.py`.

The right-side specification summary is hidden; requirements and planning
controls remain in Next Task. Its selected task card also appears when the
original specification message is outside the loaded conversation. Generated
goal, exclusions, completion conditions and decisions use the Korean overlay;
editing and submitting preserve the originals.
The server-owned first completion condition is an executable gate and stays
verbatim, outside the prose overlay.

Task deletion uses `POST /api/specs/{sid}/delete`. It stops that task and archives
its specification in `raw/specs/<repo>/dropped/`. A shared repository, its branch
and uncommitted changes remain. Archived tasks stay hidden after restart, and a
late save from a deleted task cannot restore it or overwrite a new task with the
same name. Legacy worktree deletion retains its existing cleanup behavior.

Questions, execution completion/failure and conversation completion/failure emit
identifier-only notice events on the shared feed. Desktop delivery explicitly
uses Tauri's notification plugin, including permission checks; browsers use their
notification permission and service worker when available. Settings offers an
alert test and permission guidance. Feed cursors carry a process generation;
a reconnect to another generation replays its buffer, including notices
already emitted before reconnecting. The client suppresses duplicate notice
timestamps/sequences and ignores notices older than two minutes.
Codex compaction items and Claude status/
boundary events show start/end steps, retain them on replay and show an agent
banner while compaction runs. Browser checks cover native IPC dispatch with a
stub, not Windows notification-center delivery or a real model's compaction.

The native privacy regression uses Playwright/CDP and a separate fixture app,
not desktop control. With Playwright already available, run
`python web/tests/terminal_privacy.py --app <isolated test exe> --project <fixture project> --task <fixture task>`.
The executable must be built against the isolated checkout containing that
fixture; do not point it at a user's running app. The check starts and closes
its own app, refuses an occupied CDP port, and intercepts translation requests
locally so no test output goes to an external provider.

## Attaching this repository to the rules

This wiki is maintained too, so the same hooks hang on itself. The method is
the one in the [hooks install guide](hooks-setup.md); only `--project` differs,
pointing at this repository. Run it once per checkout.

Start by creating this repository's `.wiki/adapter.toml`. The public copy
keeps wiring files out of git (`tool/test_distribution.py` checks that), so
each checkout writes its own.

```toml
agents = ["claude", "codex"]

[slots]
review_dir = "artifacts/review"
gate_cmd = "python -m pytest tool"
live_cmd = "open a new Claude Code session and a new Codex session, and confirm the hooks actually run"
server_stop = "close the wiki-agent window (tool/app.cmd), or Ctrl+C in the terminal that ran python tool/main"
scratch_dirs = "artifacts/"
```

```powershell
python tool/setup_agents.py --project . --agent both
```

When the target is the wiki itself, the `.wiki/wiki-revision` pin and the
dirty check on the executing code are skipped. The pin answers "which wiki
version is this target bound to", and when the target is the wiki the answer
is always the current HEAD — so it goes stale on every commit and is always
dirty while the tools are being changed. Installing into another project keeps
both checks.

`.wiki/adapter.toml`, `.claude/settings.json`, `.codex/hooks.json` and
`.codex/config.toml` are all excluded from git. They carry absolute paths and
per-machine settings, and the public copy keeps runtime wiring outside version
control. Using Codex means putting `hooks = true` under `[features]` into your
own checkout's `.codex/config.toml` yourself.

On Windows, run the install and the checks from PowerShell. Run inside Git
Bash, `git` resolves to `mingw64/bin`, the installer cannot find Git Bash, and
`tool/test_codex_hooks.py` fails for the same reason. If it has to run in Git
Bash, point `CLAUDE_CODE_GIT_BASH_PATH` at the real `bash.exe`.

Records accumulate only in this repository's `.wiki/`. `corpus.json`,
`graph.json` and `decisions/` are per repository and do not mix with another
project's `.wiki/`. The root `graph.json` and `raw/` are separate — hub assets
used by the chat screen.
