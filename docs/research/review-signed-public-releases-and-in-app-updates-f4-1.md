# Review research — F4, cycle 1

Draft research before the fix of review round 5 of PR #486, written 2026-12-02. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

F4 is a recurring gap in review evidence. The API, browser, native desktop, and focused offline obligations need inspectable execution results that cover the reviewed head and the applicable environment. Round 5 reviewed 70c022e, but the newest evidence index names e0a5b31 and its published-release and phone observations refer to 217e498c. The supplied review history identifies Ruff as the only server-certified check at 70c022e. A result for the release, the checkout that ran the tests, and the build the tests actually exercised can each have a different revision.

Trigger: recurrence, rounds 1, 2, 3, 5.

- [P1] [P1] docs/release-review/round3/index.json:2 — required runtime evidence is bound to an older head / when reviewing 70c022e after release and frontend changes / mandatory behavior remains unverified

## Failed fixes

- Round 1 at 5c03870 was marked fixed after evidence was supplied for the published artifacts and other claimed checks. The review could locate only the Ruff result in the server handoff. The artifacts came from 217e498c, and no inspectable execution records or impact comparison established which observations carried forward.
- By round 2 at 175d20a, release-review-evidence.json added a path comparison, commands, environments, and expected and observed results. Its own comparison distinguished the older packaged runtime from the changed release tooling. The recorded '38 passed' and runtime descriptions still lacked inspectable execution outputs. The repaired inventory verifier was reported as exercised over loopback, while the live release observations predated that repair.
- By round 3 at e0a5b31, release-review-captures.json added structured results for 175d20a, including JUnit totals, HTTP entries, browser action summaries, and native stdout. It explicitly identified their origin as implementation captures. The hash cited in the review identifies a JavaScript inventory. A separate tracked trace, JUnit file, and native receipt were unavailable to that round. The disagreement about Cloud registration addressed which runner the host uses, while the reviewer still lacked enough evidence to check the claimed runs.
- The later round3 directory addressed visibility with tracked JUnit, HTTP JSONL, a Playwright extract, a native receipt, and an index with file digests. Round 5 exposed a separate freshness failure. The index's comparison ends at e0a5b31, and the round-5 review identifies subsequent changes to the release CLI, bundled App.tsx, and browser fixture wiring. The review received no corresponding focused execution evidence or current-head completion report. The attached native receipt still documents a rehearsal at 217e498c. The absence of F4 from round 4 does not establish that those later changes were covered.

## Sources

### S1 — SLSA v1.2 Build: Verifying artifacts

- URL: https://slsa.dev/spec/v1.2/verifying-artifacts
- Retrieved: 2026-12-02
- Locator: Step 1, Given an artifact and its provenance, and resulting threat mitigation
- Fragment: “that statement’s `subject` matches the digest of the artifact in question”; “assuming you trust the build platform.”
- Applicability: Separates artifact identity from trust in the service that produced the record.
- Counterevidence: The specification concerns build provenance. It does not define a local review rule or certify runtime assertions.
- Validation: Verify the producing run and match its referenced digest to the actual artifact and receipt.

### S2 — Playwright Tracing API

- URL: https://playwright.dev/docs/api/class-tracing
- Retrieved: 2026-12-02
- Locator: Tracing, introductory note
- Fragment: The `context.tracing` API captures browser operations and network activity, but it doesn't record test assertions (like `expect` calls).
- Applicability: Pair the Python browser trace or extract with machine-recorded assertion outcomes.
- Counterevidence: The same note recommends the Playwright Test configuration when available because it includes assertions.
- Validation: Inspect a successful assertion and a failing control alongside the corresponding browser events.

### S3 — Registered local verification

- URL: docs/local-verification.md
- Retrieved: 2026-12-02
- Locator: Lines 88–104, 107–145, and 195–205
- Fragment: Requested `api`, `browser` and `desktop` evidence remains mandatory, but registered execution runs only for Claude Code Cloud work. Local and external tasks never start registered execution from evidence labels, named flows, existing catalogs or local settings.
- Applicability: Explains local report review and why current observations and artifact visibility matter.
- Counterevidence: Cloud work requires registered execution and current receipts. Unaffected registered receipts can carry exact reuse reasons.
- Validation: Confirm the actual task mode and make the identified executions readable to the reviewer in that mode.

### S4 — Review contract evidence definitions and report rendering

- URL: tool/main/review_contract.py
- Retrieved: 2026-12-02
- Locator: EVIDENCE and render, lines 31–36 and 436–453
- Fragment: Assess supplied commands, artifacts and observations against this exact head, environment and acceptance. Distinguish machine observations from owner reports; inspect cited artifacts with permitted read-only tools.
- Applicability: Defines all four required results and suppresses completion reports for a mismatched head or spec revision.
- Counterevidence: Matching report identity only makes the report current for inspection. The prompt still labels its claims untrusted.
- Validation: Check the frozen instruction for the exact candidate report and readable evidence references.

### S5 — Round gate configuration

- URL: verification.toml
- Retrieved: 2026-12-02
- Locator: [verification], lines 2–6
- Fragment: round = "python -m ruff check tool laya"
- Applicability: Explains the narrow result shown in the reviews' Already run section.
- Counterevidence: The separate final command covers more checks and does not supply the required native observations.
- Validation: Read the actual current-head gate entry and check its executed command before crediting it.

### S6 — First release evidence record

- URL: docs/release-review-evidence.json
- Retrieved: 2026-12-02
- Locator: Impact and currentChecks, lines 2–44, and reusedObservations, lines 57–78
- Fragment: The earlier runtime observations apply to the exact previously tested artifacts. They do not validate a new signed rebuild or the new anonymous inventory query.
- Applicability: Shows the first impact argument and the difference between historical public observations and the isolated check.
- Counterevidence: Contains commands, environments and expected observations that can guide focused reproduction.
- Validation: Locate the original outputs or rerun each applicable scenario on verified inputs.

### S7 — Structured release captures

- URL: docs/release-review-captures.json
- Retrieved: 2026-12-02
- Locator: Lines 2–32, 231–265, and 299–304
- Fragment: The local server runs the declared round gate. Registered runtime execution is Cloud-only; these captures are not server attestations.
- Applicability: Records the origin of the structured captures and their earlier tested head. The hash at line 232 identifies the frontend JavaScript inventory.
- Counterevidence: The file adds concrete observed values and documents isolation and the live-query limit.
- Validation: Open the cited execution artifacts and link them to the producing run, assertions, and tested build.

### S8 — Round 3 inspection index

- URL: docs/release-review/round3/index.json
- Retrieved: 2026-12-02
- Locator: Lines 2–8, 29–60, and 61–90
- Fragment: "testedHead": "e0a5b310a38fb911008b13892702de67a976b68d"; "artifactSource": "Captured by the implementation session. The local review server did not execute or independently sign these runs."
- Applicability: Lists tracked attachments and digests, the older comparison, and the scope of the browser and native runs.
- Counterevidence: The attachments address the earlier visibility gap. A verified impact record could preserve genuinely unaffected observations.
- Validation: Compare the tested head with the review head, inspect the attachments, and verify any per-flow reuse through the latter head.

### S9 — Windows native rehearsal receipt

- URL: docs/release-review/round3/native-receipt.json
- Retrieved: 2026-12-02
- Locator: Lines 2–12
- Fragment: "revision": "217e498c1e354d0cb5594028845b1180d058421c"; "settingsSurvived": true; "taskRecordSurvived": true; "installerInvoked": false
- Applicability: Scopes the observation to the older 0.1.16 and 0.1.17 rehearsal packages and manual restart scenario.
- Counterevidence: The record documents some of the required observations, and the live Windows installer and automatic restart were explicitly waived for v0.1.18.
- Validation: Record the required real updater actions with the current binary, UI build, and disposable profile identities.

### S10 — Anonymous HTTP verifier test

- URL: tool/test_build_public_release.py
- Retrieved: 2026-12-02
- Locator: test_public_verifier_uses_anonymous_http_for_inventory_and_both_feeds, lines 113–162
- Fragment: The success assertion is `assert len(seen) == len(bodies) and set(seen) == {(path, None) for path in bodies}` after `public.verify_public(out, version, receipt_digest)`.
- Applicability: Exercises real isolated HTTP and negative cases through the Python function.
- Counterevidence: The call bypasses argument parsing and stdout and stderr setup in main.
- Validation: Run the changed CLI entry against equivalent fixture inputs and retain its result as well as the focused test output.

### S11 — Desktop preferences browser fixture

- URL: web/tests/preferences_browser.py
- Retrieved: 2026-12-02
- Locator: Lines 66–73 and 123–172
- Fragment: The test mounts `ROOT / "web/dist"` and supplies `window.__TAURI_INTERNALS__` with an `invoke` fixture.
- Applicability: Shows why the served bundle must be built and identified and which assertions run with simulated native calls.
- Counterevidence: It drives actual Chromium and asserts confirmation, cancellation, install handoff, and retry with controlled responses.
- Validation: Capture the served bundle identity, actions and assertion outcomes, then collect the native observations on the packaged host.

### S12 — Public Windows and Android release procedure

- URL: docs/public-release.md
- Retrieved: 2026-12-02
- Locator: Lines 74–79 and 100–128
- Fragment: For `v0.1.18`, the owner waived fresh-install acceptance on both platforms and the live Windows installer and automatic restart test.
- Applicability: Preserves the actual rehearsal scope and the separate anonymous verification of the published release.
- Counterevidence: The same section still calls for signed Windows rehearsal and an Android in-app upgrade and reconnection on the paired phone.
- Validation: Match every observation to the approved scope, exact artifacts and environment, and retain applicable waivers.

## Claims

- C1 (source; S1): SLSA verifies an artifact digest against a provenance statement and authenticates the statement through a trusted issuer. Its assurance depends on the build platform.
- C2 (interpretation; S2, S11): The browser evidence should pair captured actions with assertion output and identify the actual web/dist served by the test.
- C3 (source; S3, S4): Local and external review assesses supplied evidence without running registered flows. Cloud requires registered execution and receipts. The runtime evidence obligations remain mandatory.
- C4 (interpretation; S3, S4, S8): A matching completion report enables inspection. It does not authenticate a result or establish that the artifact under test came from that checkout.
- C5 (source; S5): The configured round command runs Ruff on tool and laya.
- C6 (interpretation; S6, S7): The first two files improve specificity and record an impact argument but leave review dependent on implementation-authored reports for the claimed executions.
- C7 (interpretation; S8, S9): The tracked index improves visibility but binds the focused runs to e0a5b31 and the legacy rehearsal to 217e498c. Its stated comparison does not establish applicability to 70c022e.
- C8 (interpretation; S4, S9, S11, S12): The simulated browser IPC and older Windows receipt address different parts of acceptance. The waiver removes the specified installer and fresh-install steps while leaving in-scope native behavior to be evidenced.
- C9 (interpretation; S10): The anonymous HTTP fixture invokes verify_public directly, leaving the changed CLI startup outside that case's coverage.

## Core theory

SLSA's artifact verification procedure checks a provenance statement's subject digest and authenticates its issuer against a configured root of trust. Its assurance depends on the trusted build platform. Applied by analogy, a digest can identify a receipt or build, while the execution record and its producer establish what that receipt demonstrates. Playwright documents a separate limitation of evidence content: context tracing captures browser and network events but omits test assertions. Revision identity, producer identity, and actual assertion coverage must each be checked.

## Applicability

The host requires focused offline checks at the reviewed head, actual isolated API requests with expected and observed assertions, real browser actions tied to the measured build, and actual native-host interaction. The server renders its configured round result under Already run. For local and external tasks, the host instead hands the reviewer supplied runtime artifacts and displays the completion report only when its recorded head and spec revision match. The isolated verifier test calls verify_public in-process, so it covers request and validation behavior but does not exercise the changed CLI entry point. The browser check serves web/dist and stubs Tauri IPC, so it can cover the rebuilt UI and its requests but cannot observe native package_prepare. The native attachment records closure, startup, and data preservation for the older packages, with no installer invocation. Those are distinct observations with distinct input identities.

## Hypothesis

The evidence was packaged as a series of documents without establishing a repeatable handoff from execution to independent review. Earlier rounds lacked inspectable outputs and reliable attribution. The later packet improved inspectability but retained an earlier tested head, and some recorded runs exercised older build artifacts or a narrower scenario than the obligation. The correction should freeze the candidate, verify the actual test inputs and build identities, collect machine outputs through an execution path the reviewer can inspect and attribute, and refresh the affected rows whenever a repair changes their inputs. The local report path is supported. The missing Cloud catalog is not the cause under that policy.

## Counterevidence

- The later packet materially improves inspection. It contains named pytest cases, 11 recorded HTTP requests, browser before and after events, and a native JSON record. The implementation captures and release data may describe genuine runs. The recorded provenance and scope limit what the reviewer can infer from them.
- Local and external report review is intentional and is covered by repository policy and a regression test. A reviewer can assess sufficiently grounded machine outputs in that mode. A missing registered catalog, a null artifact_root, and a missing server signature are therefore insufficient on their own to establish the defect. If the reviewer needs stronger execution attribution, the handoff must identify a supported source that provides it.
- Historical release and physical-phone observations may remain useful for the same immutable bytes and unchanged conditions, provided the original evidence is inspectable. The owner waivers recorded for v0.1.18 narrow the Windows installer and fresh-install scope. They leave the other runtime obligations in place.
- The reported CLI delta at line 184 may be limited to output encoding, and some frontend or fixture changes may leave an individual assertion unaffected. The available impact comparison does not reach 70c022e, and the API test bypasses CLI startup. These facts support targeted reruns and explicit reuse decisions.

## Alternatives

- Adding another JSON summary, updating testedHead by hand, or hashing the same attachments would improve presentation or byte identification while leaving execution attribution and revision coverage unresolved.
- Adding a Cloud catalog or changing environments is a larger change. Local and external tasks do not execute registered flows merely because a catalog is present. A supported independent runner or check record can strengthen provenance if the existing local evidence path cannot expose sufficient machine outputs. Its actual availability and native scope must be established first.
- Republishing, rerunning waived Windows installer steps, or rerunning the entire final gate would broaden the work beyond the evidence gap identified in rounds 3 and 5. Use the isolated fixture for the repaired verifier and retain historical public observations with their original identity. A current live check is separate if the active acceptance contract still requires one and no inspectable live result covers it.
- A report-recorder defect could also explain the missing current report. Check the stored report head and spec revision against the review snapshot after a valid repair completion. The absence of the report in round 5 alone cannot distinguish recorder failure from a missing report or a report superseded by later commits.

## Experiment

First verify the head and spec revision the next review will freeze, and confirm a supported execution and handoff path whose outputs the read-only reviewer can actually open. Compare e0a5b31 with 70c022e and with the final candidate if it differs. For any claimed reuse, compare the full inputs of the specific scenario, including CLI, fixture and build inputs, locks, tested artifact hashes, and relevant environment or external state. On the frozen candidate, run the affected pytest files and retain JUnit and command output. Run the anonymous verifier through its CLI against the disposable HTTP fixture as well as its existing in-process cases, capturing requests, lack of authorization, exact inventory and feed checks, and expected failures. Rebuild web/dist from the same candidate and run the preferences browser test with the current fixtures. Capture browser actions and assertion outcomes with the served build identity. On an authorized Windows host, use an identified packaged candidate and isolated profile to observe the real updater behaviors within the accepted scope, including verified download, failure or cancellation and retry, and preservation across the applicable manual restart. Record the executable and frontend identities, real native observations, and test environment. For any still-required physical Android assertion, use a receipt that identifies the phone, APKs, paired PC build and observed upgrade behavior, or leave it open. Keep the historical publication record tied to its original tag and asset digests. Submit the current-head completion report while the reporting turn owns the checkout and expose the outputs through a reviewer-readable channel. The hypothesis is supported if the reviewer can verify each assertion from the current output or a justified per-flow reuse record, and a dry comparison rejects the same evidence when its head, served build, or relevant input changes. If equally inspectable and attributable records already existed for 70c022e but were omitted from the review snapshot, the primary defect is handoff. If valid current records appear yet the finding persists solely because no Cloud signature exists, investigate a review-policy mismatch.

## Result

At `eebfd8a9`, which has the same executable and test inputs as `70c022e1`, the Android shell, public-release and mobile pytest files passed 38 tests. The isolated release CLI completed 11 anonymous requests for the approved inventory and both feeds, then refused each of three negative controls. The preferences browser test completed 12 traced actions against the rebuilt frontend. All 110 files matched the published Windows bundle, and the dry comparison rejected both a stale head and a different frontend digest. In Windows WebView2, the first close timed out. A fresh-profile rerun with explicit window labels exercised both native refusal paths twice and preserved a saved setting and sample task record across manual restart from the receipt-matched 0.1.16 to 0.1.17 package. The paired phone still held the verified 0.1.17 APK, and all three rehearsal and public APKs verified with the same signer. The historical phone upgrade receipts omit the paired PC build, so that part of acceptance remains open. The captured outputs and reuse limits are in `docs/release-review/round5/index.json`.

## Unresolved limits

This was read-only research. No tests, builds, device runs, live release requests, or attachment hash checks were performed. The review history supplies the round-5 head, changed paths, and certified check inventory. The available repository files independently show the earlier tested and release identities and the current entry points, but do not expose the server's historical snapshots, ignored outputs, or a complete e0a5b31-to-70c022e history. The actual task spec, exact owner waiver record beyond the checked-in descriptions, and availability of a reviewer-readable native execution channel remain to be confirmed.
