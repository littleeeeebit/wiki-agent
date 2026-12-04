# Step 24 — Short design proposals and a path back to real measurement

Deliver the proposal change and all three measurement repairs in one wiki-agent pull request. Implement the measurement repairs in the order below. The field check ends when the server starts a new measurement of the current candidate and records the actual verdict of the evidence-dependent contract.

## Starting evidence

On 2026-12-04 at 18:36 KST, the retained `vtuber-ko-dub` run was working on contract tests. Its last measurement was episode run 43, interrupted on December 3 after the owner reported a defect. Since the recorded model switch at 06:31 on December 4, the run had started no new measurement. Its approved T129 described checking evidence from `dub13`, but its stored design had no `after_measure` binding. The listening plan named three episodes and supplied only `what` in its top-level `listen`.

Two recent proposals occupied 12,375 and 15,345 characters after server composition. The first spent 4,157 and 6,016 characters on the replacement text for just two fixtures. Editing and checking the two proposals took four and two model calls respectively. These are replay cases for the change.

## Proposal writing and acceptance

The author should stop as soon as the person can decide and the receiving stage can act. Give one reason for the decision. For each independent change, identify the target, quote the smallest existing clause that locates the edit, and give its replacement. An addition or deletion uses the existing empty-side convention. Name the responsible stage and the check that distinguishes correct behavior. Include a threshold, exception, dependency or prohibition when it changes or when omitting it would permit the wrong implementation. Refer to other approved conditions by stable ID or file and symbol. Explain a shared constraint once.

Use paired examples in the generation prompt. The examples below show the content of a change. The production response still uses the existing Korean proposal fields and JSON shape.

| Decision | Bad example | Good example |
| --- | --- | --- |
| Correct a fixture coordinate | “Use the selected background clock. Re-document all fourteen ranges, hash generation, serialization, output identifiers, synthesis and rendering rates, and every recovery limit.” | “Tests stage, `contract.rs::recovery_authorization`. Replace the fixture's 24,000 Hz range clock with the selected stem's 1,000 Hz clock. Verify that 42–44 s maps to samples 42,000–44,000.” |
| Move an assertion to the stage that produces its evidence | “Reproduce T129's speech-duration and quality rules, then describe the full build, server launch, source selection and audio pipeline again.” | “T129 keeps its approved assertions. Move execution from the ordinary gate to the server's `dub13` episode. The gate reports T129 skipped. The evidence runner must fail if this build's episode evidence is missing.” |

- [x] Remove the numerical writing target and the promise of a later editor from `handoff.question`. Add the item boundary and paired examples to the unfinished-oneshot instructions in `tool/prompts/escalation.md`. Keep ordinary task escalation behavior intact.
- [x] Set the server proposal limit to 30,000 characters independently of the owner's `MAX_TELL`. Check the final composed or owner-edited text, including separators. Keep the existing faithful-edit fallback above the limit and preserve its source on failure.
- [x] Exercise the card, shorten endpoint and apply endpoint at 29,999, 30,000 and 30,001 characters. Include Korean text and a non-BMP character to catch differences between browser and Python counts. Verify stale proposals cannot be applied.
- [x] Replay the two recorded proposal sizes. Opening and applying an unchanged in-limit proposal must make zero editing or equivalence calls. Check the assembled author prompt has both example pairs and no length target. Inspect a generated fixture correction for its target, changed value, stage and check.

## 1. Bind the evidence-dependent contract

- [x] Read the saved design, pinned JUnit identity, declared episode and candidate revision from a copy of the affected run. Reproduce the ordinary gate asking for evidence that the server has yet to produce.
- [x] Carry the approved timing through the normal design revision and save path. For the existing run, present the missing binding against its pinned classname, test name, file and episode for confirmation. If a match is ambiguous, show what needs resolution. Keep product-specific test IDs out of generic runtime policy.
- [x] Verify the binding survives a subsequent partial design edit, reload and resume. A legacy run without deferred tests must retain its current gate behavior.
- [x] At the ordinary gate, verify exactly the bound case is reported skipped and all other required cases run and pass. Reject an unexpected skip, duplicate identity or falsely reported pass.
- [x] After the designated episode, execute the bound assertion with that candidate's evidence. Reject stale build or test revisions, a different episode and missing evidence. Persist the actual JUnit verdict.

## 2. Resolve the listening source for each episode

- [x] Trace `oneshot_measure_plan` through episode execution, output collection and `oneshot_ear`. Specify how an episode selects a whole source binding and optionally overrides the common output path. Preserve existing single-source, silent and text-only plans.
- [x] Validate every effective binding before launching the product. Check the input ID, output path and finite nonnegative offset in seconds. For live input whose origin is known only at capture, define the run-owned evidence that supplies the offset and validate it before cutting audio.
- [x] Pass the selected binding through fetch, output lookup and audio comparison. Record the episode, input ID, resolved offset and output artifact with the verdict so a wrong-source comparison can be diagnosed.
- [x] Exercise `video`, `live` and `dub13` with distinguishable sources and offsets. Assert the consumer opens each episode's own output and cuts the matching original. Cover missing live origin, missing output, and a legacy top-level binding.
- [x] Update the build agent's plan instructions to describe the supported fields. Verify the existing project's plan can be corrected through its build stage and accepted by the same parser the server runs.

### Independent live acquisition and consumer contract

- [x] Launch a separate audio/video capture before the product command, verify the first media bytes arrived, and release its process on success, failed alignment, stop, or product failure.
- [x] Match retained product scenes against the independent recording on the decoded audio timeline. Verify a mid-broadcast start, different transport timestamps, repeated scenes, gaps, overlapping ranges and insufficient reference footage.
- [x] Run the project's Node consumer contract against the host's production controller. Verify source selection, callback order, stale-run rejection, unsupported versions, and cleanup.
- [x] Freeze the historical source and producer identity for the actual version-two project. Verify its committed plan, input binding, and output report against the host parser and consumer.

## 3. Route a conflict to the stage that can resolve it

| Conflict | Destination | Expected next action |
| --- | --- | --- |
| Approved product behavior, incorrect pinned fixture | Contract tests | Revalidate the fixture and repin it against the approved check. |
| Product requirement or acceptance criterion changes | Owner, then design | Approve the changed item and update affected tests. |
| Project measurement plan uses supported server features incorrectly | Project build | Correct the plan or output producer and rerun plan validation. |
| Required behavior is missing from wiki-agent itself | wiki-agent maintenance | Surface the missing server capability and affected episode. Resume the product once the running server supports it. |

- [x] Carry the destination from the escalation answer through validation, the held proposal, the card and application. Reuse the fixture route. Handle older saved answers and owner edits without granting a destination the edited text no longer justifies.
- [x] Make each route perform the transition in the table. In particular, a missing server capability must be visible to the owner without sending the product back through a design rewrite or repeatedly asking its builder to implement a host feature.
- [x] Recognize a repeated conflict from its affected check or capability, destination and relevant code or contract revision. Show the previous decision when the same unresolved conflict returns. Allow a fresh attempt after the relevant revision or capability changes.
- [x] Replay the fixture pin refusals and the listening-plan escalation. Verify the selected destination, the next actual worker and the absence of another identical author call. Repeat after a restart and after a changed candidate.

## Verification for the single PR

- [x] Run the targeted handoff, proposal API/card, contract gate, episode, ear and routing tests on the final diff. Record which previously failing cases now pass.
- [x] On the server build containing the change, re-read the live run before resuming it. Record the server revision, candidate and test heads, previous measure number and effective bindings. Use the normal approval and resume paths.
- [ ] Observe a new server measurement start. Record its number, candidate and episode artifacts, the listening source actually consumed and T129's actual verdict against fresh `dub13` evidence. If an earlier episode fails, report its evidence and leave the T129 field check open.
- [x] Keep the changes and these check results on one PR. Distinguish code verification, observed measurement entry and product quality in the PR record.

## T156 before the ordinary gate

- [x] Recover the approved interval IDs and exact sample coordinates from the inspection linked in the owner's original decision. Verify the inspection and source digests.
- [x] Bind the existing approval to a durable manifest and the product's permanent call-ledger location. Reject missing history, changed coordinates and over-budget calls before starting inference.
- [x] Reconcile reservations against the installed stage packages, app run history and product-agent execution traces. Preserve the original approval, the prior count and the audit beside the permanent ledger.
- [x] Resume the same live task from the approved maintenance decision into its tests stage. Route only the two previously accepted fixture changes tied to the current baseline.
- [x] Verify the committed fixture diff, the two nested transcription requests, T140 after completed synthesis and T162 early rejection. Record the app's new tests baseline and build entry.
- [x] Observe the app invoke the committed Node producer with the frozen executable and approved cached input. Record the actual diagnostic, its failure details or its successful evidence handoff, and the number of ordinary gate invocations.
- [x] Exercise successful preparation, missing or invalid history, cancellation and repeat attempts. Record the actual project's readiness and diagnostic result separately from the test fixtures.

At 14:28:19 KST on December 4, the owner selected `Authorize bounded WeSep` on the result from product commit `8b04f34`. Its inspection records fourteen finding IDs and their source sample intervals at 44,100 Hz. The adapter preserves those values in [approved-ranges.json](../../../adapters/vtuber-ko-dub/approved-ranges.json). The raw inspection SHA-256 starts with `e3a04d1d570d`, the cached audio with `44ff17852f8a`. All 25 cached input files matched the inventory retained before inspection.

Paths below are relative to the run's `measure-app` directory under `%LOCALAPPDATA%/wiki-agent-data/oneshot/spec-vtuber-ko-dub`.

| File | Purpose |
| --- | --- |
| `data/background-recovery/approved-ranges.json` | Installed immutable manifest. Its full SHA-256 is `091af9925fc1b0aecf53738c706aa1b520beba7b62bfb0267c828fc67bc7e95b`. |
| `data/background-recovery/<manifest-sha256>-calls.json` | The product's permanent extraction ledger. Reservations, failures and completions all consume a call. |
| `data/background-recovery/recovery-<sha256-of-authorization-id>` | Product binding of the original authorization, manifest hash and absolute ledger path. The server checks this before inference. |
| `data/background-recovery/observed-calls.json` | The server's last observed prefix of the original ledger. A rollback blocks further calls. |
| `data/background-recovery/history-reconstruction.json` | One-time prior-use investigation, including the original approval, installed package hashes and the execution trace that identified the synthetic calls. |
| `data/recovery-authorization.json` | The descriptor read by the product's smoke binary. Its original linked manifest and ledger are retained when already configured. |
| `agent/results/background-repair/gate/<candidate>/<tests-head>/` | A single attempt with the cached input, raw product report, range evidence and completion receipt. An interrupted attempt retains its output. |

After the fixtures are repinned, the build server validates the original approval and ledger, builds the committed executable offline and writes its candidate, build and binary hashes into an absolute options file. It invokes `node scripts/background-repair-gate.mjs <options>`. The producer runs the declared smoke.dub command, assembles the diagnostic and passes its absolute path to the ordinary contract runner only on success. The host checks the returned JUnit against the existing pins and reuses the receipt on a subsequent completion report for the same candidate and pin. A failed or unverified diagnostic stops before that ordinary runner.

The December 4 prior-use audit established zero registered reservations for this approval. The twelve installed worker copies used by the isolated stages predated approval and lacked the recovery code. Among 510 post-approval product tool results, both extraction log entries belonged to the synthetic enrollment fixture and its temporary ledger. The product's first recovery implementation reserves an ordinal before inference. The host and product evidence roots had no earlier field run with this approval. The local audit SHA-256 is `ca8ccf1246162fb89c23e52970e657baf8bb1adceb258ab075aec3239ddbd08d`. Registration held the product's own ledger lock and preserved the original total allowance of 42.

The audit's hash for the append-only agent transcript covers its first 54,826,958 bytes. Before this audit, verification on product candidate `a890873` and pin `7b60538` installed the approved manifest and stopped at the missing ledger. The retained field measurement, interrupted attempt and smoke predate the approval.

The live project resumed its build at 20:42 KST. Its Node reporter (SHA-256 prefix `6cec9984ccc0`) read the earlier host invocation format with the real cached source in a temporary directory. With no ledger or render, it exited 1 and retained both owner-reported intervals and all 14 original IDs as unverified. The product later committed the single-gate producer at `de39aa1`. On server `abb4452b`, the registered main app resumed through its normal API and moved the same task from build to retell to tests.

## Verification evidence

- The registered app on `abb4452b` reproduced a second refusal: three earlier handoff documents quoted planned test names, so the tests stage asked to add them to the pins. Server `de5816c4` used the original fixture start, kept the existing runner and checked the same case identities. The server repinned product commit `83bc91a510e38abdd64b36336b394aab6c1f8453` and entered build with 43 files and 163 cases. Only `contract.rs` and `watch_completion.rs` changed. The focused product execution passed T140, T162 and the two nested transcription requests with `more.len() == [0, 0]`.
- The actual Node CLI on the product worktree rejected a wrong Git candidate and a wrong executable hash in separate runs. Each exited 1 before creating an output directory, writing JUnit or spending a reservation.
- On December 4 at 21:37 KST the main app sidecar (PID 27188) launched Node (PID 31140), which launched the real smoke executable (PID 15100). Its own report matched source `44ff17852f8a` and build `5ee391dbc381`. The executable SHA-256 began `d93ebeaff51e`. Runtime setup refreshed the shipped worker from local sources. The native main thread then overflowed its stack at the start of separation, exit `0xC00000FD`. The producer retained the negative diagnostic, spent zero WeSep reservations and started the ordinary gate zero times. The server recorded exit 1 and returned the failure to the build worker.
- Product candidate `cd16ddd4ba28` reduced the nested Windows debug stack frames and passed 15 focused checks. In the second app-owned diagnostic it processed the same original, produced three candidate inspections and wrote a verified reference for broadcast cluster 2. The final selected revision still had seven confirmed residuals and seven uncertain intervals. All seven confirmed residuals intersected approved ranges and had a null speaker ID. The recovery planner required a matching speaker ID, so the run exited 1 before reserving an extraction. The original 42 calls remained available and the ordinary gate did not start.
- Product commit `dc3bc5fa89bc` records why the sole reference cannot identify the seven 220–900 ms residuals. The spec author proposed a separate M4/M5 identification step in 2,479 characters. It would check the original frame activity for a continuous single speaker containing the entire residual, require at least 1.5 seconds of usable speech, and compare the embedding against every temporary speaker under the existing A4 thresholds. The app recorded acceptance of the exact proposal at 22:10 KST and dispatched the product build. The last diagnostic and the open field check still stand.
- At 22:51 KST the main app recorded candidate `8023e31e46ca` with build `7fe33fa1cc20`. The source-bound identity worker saved the census and seven unverified records, then rejected the input before comparing any speakers. The 1,440,999-byte original staged as `input/source.wav` begins with the EBML signature `1a45dfa3`. The new reader treated it as a sound file and failed with “Format not recognised”. The producer retained the failure and the ledger still showed 0/42. The product build received the failing case and the original-media decoder location.
- At 23:10 KST the app finished the pre-gate diagnostic for product `cbf43ac51ee7`, build `b87fdf26fdc7`. The decoder accepted the same original. The identity report completed and verified one of seven residuals as cluster 4 (cosine 0.63888, runner-up 0.40589). Five lacked continuous single-speaker activity across the residual and one lacked 1.5 seconds of solo context. All ten enrollment candidates failed the continuous-speech check. In cluster 4's two candidate turns the longest single-speaker runs in the selected dialogue were 2.24 and 1.48 seconds, below the three-second minimum. The original and all intermediate evidence remain available under `producer/smoke/work/recovery-target-identity` in the candidate's gate directory. The server recorded exit 1, zero ordinary gates, lifetime WeSep consumption 0/42 and T129 `not_run`.
- At 23:20 KST the server stopped the same build for an owner decision (`scope=design`, `blocks_resume=true`, 2,411 characters). Product `efbe654` records the reference-source conflict. The proposed A3 exception would separate only 74.870–82.080 s of the original once to evaluate 76.870–80.080 s as a cluster-4 reference, using the installed DBS-BSRNN-DnR model, a separate one-use ledger and at most eight channel-window evaluations. Existing A4 quality criteria and the WeSep lifetime cap would still apply. The proposal covers only the verified target. Six unidentified residuals require a separate decision.

- Historical composed proposals of 12,375 and 15,345 characters were accepted without an editor. The browser and API boundary checks include Korean and a supplementary Unicode character. The regenerated fixture correction names the contract tests, the 1,000 Hz sample clock and the 42,000–44,000 sample interval.
- Reconstructing the 14 held design proposals in this run produced three over 12,000 characters, including both most recent proposals. The format writes the reason once, then both sides of each changed item. The prior prompt aimed for the server limit, requested every condition and promised a later edit. The saved designs support replacement by stable item identity. There is no fixed increment per revision.
- The retained design and 163 pinned cases reproduced the T129 ordinary-gate failure. Binding the exact classname, name and file to `dub13` accepted the same report. The timing regression reloads the binding and preserves it through a later partial edit. Episode tests exercise the actual JUnit evidence path with a matching and a failing fixture.
- Plan, fixture, design and host-maintenance cases cover stage transitions, owner-edited proposals, repeated target and revision, and a changed checkout.
- The product's Node contract ran the host controller with three episode bindings and rejected stale, unsupported and unverified inputs. FFmpeg independently recorded 220,336 bytes from a local HTTP media feed. Normal and mid-broadcast MPEG-TS fixtures aligned at 2.09 s against the 2.10 s reference. Ambiguous, gapped, overlapping and insufficient recordings were rejected.
- The working product plan parsed with video M4, historical dub13 M8 and live M5. The registered history and marker were present, with input document SHA-256 prefix `553157188445`. These checks used no field measurement verdict.
- A producer integration replay passed the host's actual invocation file into the project's `frozenListeningRun` and `assertListeningRun` for video and dub13. The product accepted the host's plan, producer and source identities. Its implementation was committed at `3f05da1`.
- Draft PR [#517](https://github.com/littleeeeebit/wiki-agent/pull/517) carries the changes. The main app restarted on `a3efcef7`. Before resume its saved build was `b56833caa88c`, pinned tests were `300d7997da8d` and design was `58d604af5e13`. Measurement 42 was the last judged attempt and 43 was interrupted on December 3. The new server resolved and accepted the named T129 pin through its timing endpoint. It committed design `6c3da0a018a1`, reloaded the `dub13` binding and launched the contract-test turn.
- All 316 targeted Python tests passed in 1,024 s with two workers. Coverage includes handoff, proposal editing and approval, ear and episodes, gating, retell and routing, credential handling, updates and alignment. An ordinary measurement retains its original environment. A product build session exposes the adapter and still drops or masks secrets on rotation. The web production build, Chromium proposal flow, project Node consumer contract and frozen producer contract passed.
- On December 4 at 19:42 KST, the live server repinned the tests at `7b605380177f` with T129 deferred to `dub13`. The ordinary runner reported nine other product test failures. The server advanced to the build worker to repair them. All eight required measurement inputs were available.
- The build worker brought the nine failures down to six, then reproduced three remaining failures on candidate `a890873`. At 20:14 KST the server held a 2,132-character proposal with zero editor calls. It grouped two contract fixture corrections with a T156 diagnostic under one project-plan approval. The author instructions now describe the actual gate order and ask for independent fixture corrections in a single tests-stage decision.
- The two fixture corrections concern the transcription request inside `WithStems` and uncertainty injected after the final render. T156 requires a 92.061-second cached source, its previously approved 14 ranges and the permanent WeSep call ledger with at most 42 calls including past attempts. The retained diagnostic and its rerun lack the authorization and ledger. The ordinary gate runs before the server smoke, so changing the project's smoke plan cannot generate this evidence in time. The run paused before a new measurement. Fresh episode artifacts and a field T129 verdict are still outstanding.
- Replaying the same escalation read-only on the configured spec author with the revised prompt returned a 1,199-character `fixtures` proposal. Its two changes target `watch_completion` and T140. The reason identifies T156 separately. All 42 handoff and held-proposal tests also passed on this revision. The replay left the live 20:14 owner decision untouched.
