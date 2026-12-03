# Review research — F13, cycle 1

Draft research before the fix of review round 20 of PR #486, written 2026-12-03. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

F13 breaks this invariant: while the native process retains a verified installer, an open Updates window must recover the install action for that exact version without another download or successful feed request. Temporary native contention may refuse installation, but must not permanently erase the window's knowledge of the retained installer. Round 20 violates this after a busy install refusal followed by replacement verification failure. [C1, C3]

Trigger: recurrence, rounds 17, 18, 19, 20.

- [P1] [P1] web/src/components/UpdateCard.tsx:185 — A busy install refusal hides the older verified installer if the replacement download then fails.

## Failed fixes

- After round 17 at 644e458, the fix preserved the prepared version separately from discovery results. Its receipt establishes manual and hourly feed failures within one window and installation of prepared 0.1.7 after discovery advances to 0.1.8. That repaired discovery coupling, but did not establish recovery after window recreation. [C2]
- After round 18 at b76492a, package_prepared and startup hydration exposed the process-owned cache to a new window. The recorded reopening case starts with 0.1.7 already prepared. It did not establish notification when preparation completes after the reopened window's initial empty snapshot. [C2, C4]
- After round 19 at 755af79, replace_prepared centralized native cache notifications, the window subscribed before reading its snapshot, and failed replacement stopped evicting the older installer. Those changes addressed actual cache changes. However, install still optimistically clears the frontend prepared value before native acceptance. Its catch/finally path never rereads the cache. A busy rejection and subsequent failed replacement both leave the native cache unchanged, so neither supplies the event needed to repair that frontend-only change. [C2, C3]
- The browser fixture treats package_install as successful cache consumption and has no native busy-refusal branch. Its reopening-during-preparation and failed-replacement cases therefore could not exercise the combined sequence reported in round 20. The native test exercises cache reads and mutations directly, rather than the rejecting package_install command. [C4]

## Sources

### S1 — InstalledUpdateCard snapshot, operations and rendering

- URL: web/src/components/UpdateCard.tsx
- Retrieved: 2026-12-03
- Locator: Lines 103-190 and 203-209
- Fragment: const value = await invoke<string | null>('package_prepared')
if (mine === generation.current && ticket === preparedRead.current) {
  setPrepared(value ?? '')
  setProgress(value ? '다운로드와 서명 확인을 마쳤습니다.' : '')
}
[...]
finally {
  if (mine === generation.current) { await readPrepared(mine); setBusy(false) }
}
[...]
preparedRead.current++
setPrepared(''); setProgress('Windows 설치 프로그램을 여는 중…')
await invoke('package_install', { version: prepared })
[...]
finally { if (mine === generation.current) setBusy(false) }
[...]
{prepared && <Btn tone="primary" disabled={busy} onClick={() => void install()}>업데이트 설치</Btn>}
- Applicability: Shows authoritative reads, guarded publication, the download finalizer's reconciliation, and the install finalizer's missing reconciliation.
- Counterevidence: Existing generation and ticket checks already reject stale reads; initial hydration and native event subscription already exist.
- Validation: The busy-refusal regression must recover Install through a guarded cache read in the same component lifetime.

### S2 — Native prepared cache and updater command boundaries

- URL: web/src-tauri/src/main.rs
- Retrieved: 2026-12-03
- Locator: Lines 30-32, 305-315, 334-388
- Fragment: fn package_prepared(app: AppHandle) -> Option<String> {
    app.state::<PreparedUpdate>().0.lock().unwrap().as_ref()
        .map(|(update, _)| update.version.clone())
}
[...]
let previous = std::mem::replace(&mut *app.state::<PreparedUpdate>().0.lock().unwrap(), value);
let _ = app.emit("package-prepared", ());
[...]
}, || {}).await.map_err(|e| e.to_string())?;
replace_prepared(&app, Some((update, bytes)));
[...]
async fn package_install(app: AppHandle, version: String) -> Result<(), String> {
    if UPDATING.swap(true, Ordering::SeqCst) { return Err("다른 창에서 업데이트 중이다".into()); }
    let result = (|| {
        let (update, bytes) = replace_prepared(&app, None)
            .filter(|(update, _)| update.version == version)
            .ok_or("검증된 다운로드가 없다. 업데이트를 다시 받으세요")?;
- Applicability: Busy installation exits before cache consumption; failed download exits before replacement. Later installation errors occur after consumption.
- Counterevidence: Successful replacement and consumption do emit notifications; not every rejected install retains the installer.
- Validation: Exercise both rejection before consumption and rejection after consumption; compare frontend state with package_prepared.

### S3 — Browser updater fixture and ordered regression cases

- URL: web/tests/preferences_browser.py
- Retrieved: 2026-12-03
- Locator: Lines 74-83, 148-192, 205-224, 302-398
- Fragment: def update_action(command, version):
    native["prepared"] = version if command == "package_prepare" else None
    native["pending"] = None
    native["actions"].append(command)
[...]
if(command==='package_prepare' || command==='package_install') {
  if(command==='package_prepare') {
    await window.__fixtureStartPrepare(args.version);
    if(window.__fixtureHoldPrepare) await new Promise(resolve => window.__resolveDownload = resolve);
  }
  if(command==='package_prepare' && window.__fixtureDownloadError) throw Error('fixture signature failure');
  (window.__updateActions ??= []).push(command);
  await window.__fixtureUpdateAction(command,args.version);
  window.__fixtureEmitPrepared();
  return null;
}
- Applicability: Install has no simulated busy refusal. The fixture covers preparation completion across reopening and failed replacement in separate sequences.
- Counterevidence: It already tests registration ordering, stale replies, discovery failures, cancellation and exact-version confirmation.
- Validation: Model pending process-wide preparation independently of page lifetime and add refusal without cache mutation or notification.

### S4 — Native cache reader and notification test

- URL: web/src-tauri/src/tests.rs
- Retrieved: 2026-12-03
- Locator: prepared_version_reads_preserve_the_native_cache_offline, lines 4-54
- Fragment: // Seed synthetic bytes after metadata parsing to exercise cache notifications independently of downloads.
[...]
replace_prepared(app.handle(), Some((update, b"fixture payload".to_vec())));
assert_eq!(received.recv_timeout(Duration::from_secs(3)).unwrap(), Some("9.0.1".into()));
[...]
let (_, bytes) = replace_prepared(app.handle(), None).unwrap();
assert_eq!(bytes, b"new fixture payload");
assert_eq!(received.recv_timeout(Duration::from_secs(3)).unwrap(), None);
assert_eq!(package_prepared(app.handle().clone()), None);
- Applicability: Proves intended cache-read and mutation-notification coverage, while revealing that command refusal is outside this test.
- Counterevidence: This uses a real native app handle and production mutation helper, rather than only a browser simulation.
- Validation: Invoke the actual busy-refusal command branch with synthetic cached bytes and verify preservation.

### S5 — Round 17 repair receipt

- URL: docs/release-review/round17/index.json
- Retrieved: 2026-12-03
- Locator: regression, lines 47-54; browserScope, line 146
- Fragment: "afterFix": "Manual and hourly discovery failures each leave Install visible and enabled without another preparation. Discovery of 0.1.8 preserves the verified 0.1.7 selection through cancellation and confirmed install."
[...]
"browserScope": "Fresh production frontend served over loopback in headless Chromium 149.0.7827.55. Native updater IPC is simulated. The trace contains the real browser actions and assertions. Historical native receipts cover unchanged native updater inputs; this browser run launches no Windows installer."
- Applicability: Records the scope established by the first repair.
- Counterevidence: It establishes the originally reported in-window discovery behavior; that repair was not ineffective within its tested scope.
- Validation: Preserve those discovery and version-selection cases while adding the missing ordering.

### S6 — Round 18 reopening and cache-reader receipt

- URL: docs/release-review/round18/index.json
- Retrieved: 2026-12-03
- Locator: observations, lines 15-21; nativeScope and property, lines 131-139
- Fragment: "reopenedOffline": true,
"preparedVersion": "0.1.7",
"installEnabled": true,
"prepareCalls": 1
[...]
"nativeScope": "Real Windows Tauri/Wry AppHandle and the production package_prepared reader. The fixture obtains metadata over loopback, closes that server, seeds synthetic staged bytes, checks two non-consuming reads, consumes the cache and checks None. It performs no installer download or installation."
[...]
"startupHydration": 1
- Applicability: Documents hydration and reopening with an already prepared installer.
- Counterevidence: The receipt also covers overlapping checks and stale replies, but does not establish completion after an empty reopened snapshot.
- Validation: Retain existing hydration coverage and test preparation completion and refusal across the recreated window.

### S7 — Round 19 native cache-boundary changes

- URL: docs/release-review/round19/native-input-impact.diff
- Retrieved: 2026-12-03
- Locator: Lines 5-19
- Fragment: +fn replace_prepared(app: &AppHandle, value: Option<(Update, Vec<u8>)>) -> Option<(Update, Vec<u8>)> {
+    let previous = std::mem::replace(&mut *app.state::<PreparedUpdate>().0.lock().unwrap(), value);
+    let _ = app.emit("package-prepared", ());
+    previous
+}
[...]
-        app.state::<PreparedUpdate>().0.lock().unwrap().take();
[...]
-        app.state::<PreparedUpdate>().0.lock().unwrap().replace((update, bytes));
+        replace_prepared(&app, Some((update, bytes)));
- Applicability: Shows actual mutation centralization and removal of early replacement eviction.
- Counterevidence: The mutation helper correctly notifies its callers; refusal before reaching it is a different boundary.
- Validation: Keep notification behavior and verify frontend recovery when this helper is never called.

### S8 — Round 19 authoritative-cache receipt and evidence scope

- URL: docs/release-review/round19/index.json
- Retrieved: 2026-12-03
- Locator: Observations, lines 150-170; property and scope, lines 174-191
- Fragment: "property": "The native cache is authoritative across window lifetimes. Subscribe before reading its snapshot; every production mutation notifies. Keep verified bytes until replacement verification succeeds, and offer the separately discovered available version without consuming the prepared installer."
[...]
"nativeScope": "Real Windows Tauri/Wry AppHandle, production cache reader and replacement boundary, and real native event listeners. After closing the loopback metadata server, synthetic staged bytes are read twice, atomically replaced with another version, then consumed. Each mutation delivers a notification whose callback reads the authoritative new state. No installer download or installation is performed."
- Applicability: States the intended ownership invariant and documents mutation-focused validation.
- Counterevidence: Its recorded cross-reopening completion and replacement-retention cases support the existing fixes within those boundaries.
- Validation: Extend the invariant to operation outcomes that do not mutate native cache state.

### S9 — React: useSyncExternalStore

- URL: https://react.dev/reference/react/useSyncExternalStore
- Retrieved: 2026-12-03
- Locator: Reference → Parameters → subscribe; Usage → Note
- Fragment: “When the store changes, it should invoke the provided callback, which will cause React to re-call getSnapshot and (if needed) re-render the component.”
- Applicability: Supplies the snapshot-and-subscription model for data owned outside React. Found through an actual web search and fetched from official documentation.
- Counterevidence: The documented hook requires a synchronous, immutable or cached snapshot. Tauri invocation is asynchronous, so this is an architectural analogy rather than a drop-in hook prescription.
- Validation: Render the authoritative version after reconciliation, retain notification-based rereads, and reject stale asynchronous responses.

### S10 — Tauri v2: Calling Rust from the Frontend

- URL: https://v2.tauri.app/develop/calling-rust/#error-handling
- Retrieved: 2026-12-03
- Locator: Error Handling, sentence following the Result example
- Fragment: “If the command returns an error, the promise will reject, otherwise, it resolves:”
- Applicability: Explains why native busy refusal reaches the frontend catch branch. Located through web research and fetched from official documentation.
- Counterevidence: This contract says nothing about cache preservation or consumption; those facts must come from the application's native handler.
- Validation: Test rejected invocations on both sides of the application's cache-consumption boundary.

## Claims

- C1 (interpretation; S1, S2, S8): The prepared installer belongs to the native process, and its exact-version install action should remain recoverable offline across window lifetimes and non-consuming refusals.
- C2 (source; S5, S6, S7, S8): Earlier receipts and native diffs record successive repairs for discovery errors, startup hydration, and mutation notifications with verified replacement retention; their established scopes differ.
- C3 (interpretation; S1, S2): The current install path clears its snapshot before invoking native installation, but a busy rejection preserves the cache and supplies no event; its finalizer does not reconcile.
- C4 (interpretation; S3, S4, S6, S8): Existing fixtures miss the combined busy-refusal ordering: browser installation always consumes successfully, and native coverage directly exercises cache helpers.
- C5 (source; S9): React describes external-store synchronization using a snapshot reader and a subscription that requests another read when the store changes.
- C6 (source; S10): Tauri represents command errors as rejected frontend promises.
- C7 (interpretation; S1, S2, S9, S10): Reconcile install settlement through the guarded authoritative reader rather than assuming either preservation or consumption; retain existing subscriptions and stale-result protection.
- C8 (interpretation; S1, S2, S3, S4): A deterministic regression must combine pending replacement, offline reopening, non-consuming busy refusal and replacement failure, with separate checks for successful replacement and consumed-cache failure.
- C9 (source; S4, S8): Recorded native cache evidence uses synthetic staged bytes and explicitly excludes complete installer download and installation.
- C10 (interpretation; S1, S2, S8): Existing mutation notifications and local busy controls work for their covered paths; the remaining mismatch requires a recreated window and an outcome before native cache mutation.

## Core theory

React documents external-store integration as reading an authoritative snapshot and subscribing to changes; notifications cause another snapshot read when the store changes. That mechanism alone cannot repair an independent local overwrite when the external store remains unchanged. Tauri documents command errors as rejected promises, without making rejection a description of application state. The need to reconcile this particular optimistic overwrite follows from those contracts and the native handler's different failure boundaries. [C5, C6, C7]

## Applicability

PreparedUpdate in the Rust process owns the installer; prepared in each Updates component is a rendering snapshot. Keep the existing subscription-before-snapshot ordering, generation checks, read tickets and mutation notifications. After an install attempt settles in the active window, reconcile through readPrepared(mine) before releasing local busy, analogous to download's existing finalizer. This covers a busy refusal without relying on a native mutation event. Do not blindly restore the version captured before installation: errors after replace_prepared(None), including recovery-record or installer-launch failures, leave an empty native cache. A fresh read must decide whether the UI shows the retained old version, a successfully verified replacement, or no installer. Preserve an actionable install error alongside that recovered state; the unconditional advice to download again is inappropriate when the read finds a prepared installer. React's synchronous external-store hook is explanatory evidence here, not a proposed direct replacement for asynchronous Tauri IPC. [C7]

## Hypothesis

The remaining cause is an unreconciled optimistic invalidation of a frontend snapshot. UpdateCard.tsx:184-186 invalidates pending reads and sets prepared to empty before invoking package_install. main.rs:364 can reject before touching PreparedUpdate. The frontend then clears busy but leaves prepared empty. When replacement preparation subsequently fails, no native mutation or notification occurs, leaving the mismatch indefinitely in that window. This does not require a lost event: there is no cache-change event to send. [C3]

## Counterevidence

- The round 19 subscription and centralized native mutation boundary are substantial improvements. Their receipts establish recovery when verification finishes across reopening and retention after replacement failure. The hypothesis is limited to a local invalidation followed by a non-mutating refusal. [C2, C10]
- Within the window that starts a download, local busy normally disables Install. The reported ordering becomes possible because reopening creates a component with busy=false while process-wide UPDATING remains true. Native contention protection is still necessary. [C3, C10]
- Some installation failures really consume the cache before returning an error. These oppose an unconditional rollback to the previously displayed version and support authoritative rereading instead. [C7, C10]

## Alternatives

- Remove the optimistic setPrepared('') and rely on native consumption events while busy disables interaction. This removes the immediate mismatch, but settled-state reconciliation remains useful for distinguishing retained versus consumed cache outcomes. Explicit reconciliation fits the existing download path. [C7]
- Emit package-prepared on busy refusals and failed preparations. This could trigger a reread, but broadens a cache-change notification to non-mutations and leaves frontend correctness dependent on every refusal remembering to notify. Reconcile the operation that invalidated its own snapshot first. [C7]
- Restore the captured prepared string in catch. Rejected installation can occur after cache consumption, so this would resurrect a nonexistent installer. A concurrent successful replacement can also make the captured version obsolete. [C7]
- Query the feed, redownload, or require another window reopening. Those can accidentally recover the UI but violate the offline, same-window invariant despite verified bytes remaining available. [C1, C7]
- Expose process-wide busy state or introduce a larger shared frontend store. These may improve presentation, but neither replaces native arbitration and neither is required to repair this mismatch. [C7]

## Experiment

Add a deterministic regression with process-owned simulated native state that implements the production contention and mutation boundaries. Prepare 0.1.7, then start and hold replacement preparation of 0.1.8. Close only Updates and reopen it offline while preparation remains pending. Wait until the new window has read 0.1.7; confirm Install and record the exact 0.1.7 argument. Reject package_install as busy without consuming the cache or emitting package-prepared. Before completing the replacement, assert that the same window rereads package_prepared and recovers enabled Install for 0.1.7 while reporting the refusal. Then fail replacement verification, again without a cache event; assert 0.1.7 remains accessible without reopening, another download, or a successful feed check. Release contention and retry installation, verifying exact-version consumption and disappearance of Install. The current implementation should fail at recovery immediately after the busy refusal. Add boundary variants where replacement succeeds and the reread must expose 0.1.8, and where installation consumes the cache before rejecting and the reread must expose none. Retain stale-response and retired-window guards. Complement the browser regression with a native command-level busy-refusal check using synthetic cached bytes: assert rejection preserves the cache and emits no mutation event. These checks are proposed, not executed. [C8]

## Result

Implementation experiment, still a draft and not independently verified: at regression commit `4abf711c139c9787ed0587e01e91ad278b881860`, `preferences_browser.py::main` failed waiting for an authoritative cache reread after the busy refusal, and `prepared_version_reads_preserve_the_native_cache_offline` failed because a wrong-version install removed the replacement. With the repair, the browser passed four settlement outcomes: retained old bytes after busy refusal and failed replacement, a completed replacement before refusal delivery, stale confirmation, and failure after consumption. It checked exact request versions, same-window offline recovery, no extra preparation or discovery, and exact-version retry. The Windows native test passed busy refusal and four nonmatching request forms without consumption or notification, then exercised matching consumption followed by a deliberately blocked recovery-record write; no installer ran. These local observations support the proposed reconciliation hypothesis. The fixed source revision, machine outputs, build identities and source comparisons are pinned in `docs/release-review/round20/index.json`; the failing baseline outputs are retained separately in that packet. [C3, C7, C8, C9]

## Unresolved limits

This is a read-only diagnosis; no files were changed and no tests were executed. Historical receipts describe simulated browser IPC and native cache tests with synthetic bytes, not complete signed-download or Windows installer execution. The repository contains the earlier receipts and native impact diffs; historical frontend behavior also comes from the supplied review findings. The proposed reconciliation depends on package_prepared answering successfully. A failed cache read must report uncertainty rather than infer an empty cache. Other possible updater races are outside this finding. [C4, C9]
