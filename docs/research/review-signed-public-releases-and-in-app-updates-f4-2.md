# Review research — F4, cycle 2

Draft research before the fix of review round 6 of PR #486, written 2026-12-02. It is not a verified fact or a shared rule: the review reads it with the fix.

## Problem

F4 first concerned whether the reviewer could inspect runtime evidence that applied to the reviewed commit. Round 6 credited the refreshed API, browser, desktop and offline artifacts, leaving one acceptance scenario open. The physical Android receipt records an in-app upgrade from 0.1.16 to 0.1.17 and a retained connection, but leaves the build of the PC serving that connection unknown. The release procedure requires an identified PC build and an observed live reconnection using the existing pairing. A reproducible receipt must tie both ends to the same run.

Trigger: recurrence, rounds 1, 2, 3, 5, 6.

- [P1] [P1] docs/release-review/round5/native.json:213 — paired Android upgrade evidence omits the PC build identity / when crediting the required phone update and reconnection / the tested PC-phone compatibility pair is unknown

## Failed fixes

- Round 1 at 5c03870 relied on implementation claims and public artifacts from 217e498c. The review could inspect the Ruff result. It lacked readable runtime outputs or a comparison showing which older observations still applied.
- By round 2 at 175d20a, release-review-evidence.json added a path comparison, commands, expected outcomes and observations. The packet still summarized the results without their underlying outputs. The repaired inventory verifier ran against a loopback fixture, while the live release observations predated the repair.
- By round 3 at e0a5b31, release-review-captures.json added structured totals, HTTP observations, browser actions and native stdout summaries for 175d20a. The referenced browser hash identified a JavaScript inventory. The reviewer still lacked the corresponding trace, raw JUnit output and native receipt. The Cloud catalog disagreement concerned the execution policy and left the evidence gap open.
- The tracked round3 packet improved inspectability by supplying execution attachments and digests. At round 5, its tested head was still e0a5b31, while review head 70c022e included changes to the release CLI, bundled frontend and browser fixture wiring. Its comparison stopped before those changes. The absence of F4 from round 4 did not carry the evidence forward.
- The round5 packet reviewed at d3f0b09 refreshed the focused outputs and documented reuse of unchanged release inputs. Round 6 confirmed that the attachment hashes matched. The Android portion reused a historical phone run and added a present-day read-only device observation and signer checks. None links the historical phone requests to the separately identified Windows rehearsal process. The native receipt and index explicitly leave the paired PC identity open.

## Sources

### S1 — F4 cycle 1 research

- URL: docs/research/review-signed-public-releases-and-in-app-updates-f4-1.md
- Retrieved: 2026-12-02
- Locator: Failed fixes, lines 15–18, and Result, line 186
- Fragment: The paired phone still held the verified 0.1.17 APK, and all three rehearsal and public APKs verified with the same signer. The historical phone upgrade receipts omit the paired PC build, so that part of acceptance remains open.
- Applicability: Records the earlier review history and the known gap after the round5 refresh.
- Counterevidence: It is a research draft. Its result describes the prior session's observations.
- Validation: Check the older indexes and the underlying current native receipt.

### S2 — Release review evidence summary

- URL: docs/release-review-evidence.json
- Retrieved: 2026-12-02
- Locator: impact and currentChecks, lines 5–39, and reusedObservations, line 62
- Fragment: The earlier runtime observations apply to the exact previously tested artifacts. They do not validate a new signed rebuild or the new anonymous inventory query.
- Applicability: Shows the first attempt to carry forward historical observations and the scope of the loopback API check.
- Counterevidence: The file gives commands and expected results that can support reproduction.
- Validation: Match each credited observation to its original run and input identities.

### S3 — Structured captures and round3 inspection index

- URL: docs/release-review/round3/index.json
- Retrieved: 2026-12-02
- Locator: Lines 2–8, 61–85
- Fragment: "testedHead": "e0a5b310a38fb911008b13892702de67a976b68d"; "artifactSource": "Captured by the implementation session. The local review server did not execute or independently sign these runs."
- Applicability: Shows the revision at which the tracked attachments and impact comparison stopped.
- Counterevidence: The tracked JUnit, HTTP, Playwright and native attachments improved inspectability.
- Validation: Compare the packet's inputs with the candidate's executable and test inputs before reuse.

### S4 — Round5 evidence index

- URL: docs/release-review/round5/index.json
- Retrieved: 2026-12-02
- Locator: Lines 2–28 and 41–63
- Fragment: "handoff": "Local implementation captures. The evidence commit adds review documents. Executable and test inputs retain the tested tree."; "The phone installation and reconnection receipts lack a paired PC build identity."
- Applicability: Shows how the later packet addressed freshness and which acceptance remained open.
- Counterevidence: The supplied round 6 review confirms the four credited artifact hashes matched their entries.
- Validation: Retain the verified scope and attach the paired-run receipt with its own input identities.

### S5 — Round5 native evidence

- URL: docs/release-review/round5/native.json
- Retrieved: 2026-12-02
- Locator: newWindowsRun, lines 4–42, and physicalAndroid, lines 131–214
- Fragment: "savedConnection": true; "pairingPrompt": false; "installedVersion": "0.1.17"; "productionInstalled": false; "pairedPcBuildDuringHistoricalUpgrade": null
- Applicability: Distinguishes the Windows package run, physical phone upgrade, later read-only package check and production APK digest.
- Counterevidence: The version, package hashes, signer and UI observations support a real phone upgrade with retained state.
- Validation: Recover contemporaneous serving-side records or capture both sides of one forward rehearsal.

### S6 — Mobile companion acceptance and fixed-address procedure

- URL: docs/mobile.md
- Retrieved: 2026-12-02
- Locator: Fixed address and Access and transport, lines 318–365, and Tauri migration acceptance, lines 451–478
- Fragment: Record the phone model, OS, WebView version, old/new APK SHA-256, package version codes, signing certificate, PC build revision and each observation. Keep pairing fragments and cookies out of committed evidence. A disposable emulator does not replace the physical phone. If no phone is connected, request owner participation and leave acceptance pending.
- Applicability: Defines the required PC identity, physical device and live workflow. The fixed-address procedure identifies the local origin listener.
- Counterevidence: The migration example names 0.1.5 and permits an in-place ADB install. The public release invites a different version pair and specifically requires the in-app path.
- Validation: Observe the existing pairing and live task updates on the physical phone, including the applicable network-change checks, and preserve only redacted evidence.

### S7 — Public Windows and Android release procedure

- URL: docs/public-release.md
- Retrieved: 2026-12-02
- Locator: Accept and publish, lines 72–108, and PC and phone compatibility, lines 130–145
- Fragment: For `v0.1.18`, the owner waived fresh-install acceptance on both platforms and the live Windows installer and automatic restart test. Use the signed Windows rehearsal packages to check download, cancellation, retry and data preservation across a manual restart. The paired phone still exercises the Android in-app upgrade and reconnection.
- Applicability: Preserves the waiver and the supported combination required for the remaining check.
- Counterevidence: The document explicitly allows disconnected Android release discovery. That observation exercises the feed path by itself.
- Validation: Identify the applicable compatibility row and match the connected rehearsal to it.

### S8 — Local verification handoff

- URL: docs/local-verification.md
- Retrieved: 2026-12-02
- Locator: Lines 107–119 and 132–142
- Fragment: Requested `api`, `browser` and `desktop` evidence remains mandatory, but registered execution runs only for Claude Code Cloud work. Local and external tasks never start registered execution from evidence labels, named flows, existing catalogs or local settings.
- Applicability: Explains why inspectable local captures can answer F4 and why ignored local receipts need a readable handoff.
- Counterevidence: Cloud work requires registered execution and current receipts. A matching local report alone does not certify behavior.
- Validation: Use the active task's handoff path and verify the reviewer can open the cited outputs at the candidate head and spec revision.

### S9 — Android in-app updater

- URL: android/app/src/main/java/dev/wikiagent/mobile/AndroidUpdate.java
- Retrieved: 2026-12-02
- Locator: check, download and verifyArchive, lines 56–122
- Fragment: transfer(new URL(BuildConfig.UPDATE_FEED), bytes, 64 * 1024);
- Applicability: The configured feed and verified download supply evidence about the APK. The companion connection uses a separate path.
- Counterevidence: The updater verifies digest, package, version and installed signer before offering the system installer, so those observations still matter.
- Validation: Capture the in-app handoff and installed-package transition alongside the live companion connection.

### S10 — Desktop build payload identity

- URL: tool/build_desktop.py
- Retrieved: 2026-12-02
- Locator: stage, lines 156–179, and payload inventory and package configuration, lines 243–260
- Fragment: (app / "release.json").write_text(json.dumps({"version": version, "revision": revision}) + "\n", encoding="utf-8")
- Applicability: The staged application records its version and revision and the build emits a payload digest inventory.
- Counterevidence: A receipt from an unrelated package or a digest of the desktop launcher alone leaves the serving Python resources unverified.
- Validation: Read the revision from the resource tree used by the actual listening backend and match the relevant resource digests to the retained build records.

### S11 — Cloudflare Tunnel routing

- URL: https://developers.cloudflare.com/tunnel/concepts/routing/
- Retrieved: 2026-12-02
- Locator: Published applications
- Fragment: A published application is a hostname-to-service mapping defined in your tunnel configuration. Each mapping tells `cloudflared` which local service should receive traffic for a given public hostname.
- Applicability: The stable phone origin can be traced to its local service. It is a routing identifier.
- Counterevidence: Even an unchanged mapping can reach a different process listening at the same local address.
- Validation: Capture the effective origin target and verify which process handled the phone's authenticated observation.

### S12 — Microsoft Get-NetTCPConnection

- URL: https://learn.microsoft.com/en-us/powershell/module/nettcpip/get-nettcpconnection?view=windowsserver2025-ps
- Retrieved: 2026-12-02
- Locator: Description, LocalPort and OwningProcess
- Fragment: The Get-NetTCPConnection cmdlet gets current TCP connections. ... Specifies the PID of the owning process of a TCP connection.
- Applicability: The Windows origin listener can be associated with a process during a new run.
- Counterevidence: This is current state. A lookup today cannot identify the historical process, and a relay process can be distinct from the application listener.
- Validation: Capture the actual backend PID, start time and resource identity during the same run as the authenticated phone observations.

### S13 — SLSA Build v1.2 artifact verification

- URL: https://slsa.dev/spec/v1.2/verifying-artifacts
- Retrieved: 2026-12-02
- Locator: Step 1 procedure and Build L3 trust limit
- Fragment: that statement’s `subject` matches the digest of the artifact in question. ... assuming you trust the build platform. ... SLSA Build L3 does not cover compromise of the build platform itself
- Applicability: The steps separate matching the measured bytes to the stated build from trusting the provenance source.
- Counterevidence: This is build provenance guidance. The local review policy and paired runtime observations determine acceptance here.
- Validation: Match the measured payload to the available build record and establish actual use through the serving process and correlated runtime observation.

## Claims

- C1 (interpretation; S1, S2, S3): The first fixes improved specificity and then inspectability. The initial runtime claims lacked accessible supporting outputs, and the tracked round3 packet stopped at e0a5b31 before the changes identified in round 5.
- C2 (source; S4, S5): The round5 index records the refreshed tested tree and explicitly leaves the paired PC identity open. The corresponding native field is null.
- C3 (interpretation; S1, S4, S5): The Windows rehearsal identity and later ADB read establish separate observations. Neither supplies a contemporaneous association between the historical phone session and a serving PC build.
- C4 (source; S6, S7): The owner waiver covers both fresh installs and live Windows installation and automatic restart. The paired Android in-app upgrade and reconnection remain in scope, and the mobile procedure requires the PC build revision and live task observations.
- C5 (source; S8): Local and external review assesses supplied evidence and keeps the runtime obligations. Claude Code Cloud work requires registered execution and current receipts.
- C6 (source; S11, S12, S13): Cloudflare maps public hostnames to services, Windows can associate current TCP sockets with their owning PIDs, and SLSA ties build provenance to an artifact digest under a configured trust model.
- C7 (interpretation; S5, S6, S7, S9, S11): The Android release feed and the saved companion origin serve separate functions. A verified APK and a retained hostname can coexist with an unidentified PC build.
- C8 (interpretation; S5, S6, S7, S9, S10, S11, S12, S13): A receipt can close the remaining gap by linking the in-app package transition and live authenticated reconnect to the actual serving PC build in one contemporaneous record. Bundle metadata and a listener-to-process lookup make that link feasible without adding a production endpoint.

## Core theory

Cloudflare documents that a published hostname routes to a configured local service. Windows can identify the process owning the origin's TCP connection. SLSA's build verification checks that provenance refers to the digest of the actual artifact and verifies its signature against a root of trust. Applied here by analogy, the route identifies where to look, the serving process links the observation to the running code, and the package receipt identifies that code's build. The live request and response still need to be captured in the same run.

## Applicability

AndroidUpdate.java gets the manifest from BuildConfig.UPDATE_FEED, validates the APK, and hands it to the system installer. Reopening the companion loads its saved PC origin. The two paths can succeed independently, and the companion status response reports pairing without identifying the serving revision. The documented fixed tunnel maps HTTPS to a loopback listener. A packaged PC run can be identified by tracing that listener to the actual Python sidecar and its resource root, then matching the staged app/release.json and the relevant backend and screen files to the retained build records. A source-run PC requires the actual serving checkout and its revision. The review head, APK build revision and serving PC revision describe different inputs. Use the supported pair required by the active spec and record why any older immutable inputs still apply.

## Hypothesis

The remaining failure is a missing link between the physical phone run and the PC service that handled it. The packet identifies the APKs and separately identifies Windows packages, but has no contemporaneous record linking either PC package or source checkout to the phone's authenticated requests during upgrade and reconnection. The same release revision on both sets of files, or a surviving saved hostname, can coexist with a different service running at that hostname.

## Counterevidence

- The phone record supports the upgrade and continuity observations in part. It records both APK digests, a common signer, the physical device and WebView, a system installer prompt, retained landscape mode, and a task or records view with no pairing prompt. The open question is which service supplied that view and whether the required live reconnection was captured.
- The separate Windows WebView2 run identifies versions and executable hashes. It could identify the paired PC too if original time-matched route, process and request records link that exact instance to the phone session. The tracked packet supplies no such linkage and marks the field null.
- The round5 index documents a rebuilt frontend matching the public bundle and says the review attachments are a documentation-only handoff from the tested tree. Round 6 credited the refreshed artifacts. This supports continuing from that evidence for unchanged flows.
- The local contract allows reviewers to assess inspectable implementation captures. Registered execution is mandatory for Claude Code Cloud work. The absence of a Cloud catalog alone does not explain the remaining physical-device finding.

## Alternatives

- Recover original machine outputs first. The phone receipt gives installation times on 2026-12-02. If contemporaneous PC startup or runtime records and phone or server events link an identified serving build to that same run before and after installation, attach those records and preserve the historical test scope. A timestamp, current PC version, shared release SHA or matching hostname alone leaves the pairing ambiguous.
- If the historical link cannot be recovered, run one forward in-app rehearsal on an authorized physical phone with a compatible signed baseline and an already working pairing. If the available phone has advanced beyond the rehearsal baseline, use an authorized separate physical test profile or an approved forward rehearsal pair. Preserve the existing installation and pairing data.
- An emulator, a read-only ADB package query, APK signature verification or an ADB install can establish their own device or package facts. The emulator cannot supply the physical-phone observation, and an ADB install bypasses the in-app updater required for this release rehearsal.
- Another public request, a full gate rerun, a Cloud catalog change or the waived live Windows installation would leave the missing phone-to-PC association unresolved. Reuse the credited evidence for unaffected flows and revisit it if their inputs change.

## Experiment

First check the historical run's local receipts for a defensible join between the recorded phone installation interval and the PC service. Require a time-correlated phone observation and serving-side record, the actual tunnel target and backend process, and a recorded build identity for that process. If this evidence cannot be recovered, record those facts contemporaneously during one authorized rehearsal. Before updating, identify the supported PC version and full revision from the running service's actual resources and build records, capture the physical phone model, OS, WebView, baseline and target APK hashes, version codes and signer, and show the existing authenticated connection and saved mode. Keep the HTTPS hostname and device authorization stable. Use the phone's in-app update and Android system confirmation, then verify the newly installed package and reopen without a new pairing or storage reset. Observe a uniquely identifiable PC-owned test task change on the phone across a network change and reconnect. Where required by the active acceptance, submit one approval, verify one server write and check that an unsent draft survives the network reconnect. Match the timed phone observation to a serving-side event from the identified build and record the service identity on both sides of the transition. Expose the redacted machine outputs in the candidate review packet with the tested checkout, artifact identities and attachment digests. As a negative control on the receipt, remove the PC revision or substitute a record from another process or time window. The reviewer should be able to reject that packet even when its APK hashes and hostname match.

## Result

The historical log search at `8d118884` found no pairing-to-PC join. The first forward run at `eea1fef1` verified the 0.1.18 in-app installation, and its pre-update pairing attempts were refused. At `3656fdf6`, a same-signer forward rehearsal captured authenticated task requests on the physical Samsung at 0.1.18 before making 0.1.19 available. Android installed the exact signed 0.1.19 APK through wiki-agent. It made authenticated requests to the same packaged 0.1.18 PC process before and after the move from Wi-Fi to cellular. The phone displayed the new PC-authored task `paired-pc-check-917` on cellular using the saved pairing. The receipt binds the phone install time, APK hashes, temporary HTTPS origin, listener, PC revision and running process. Across `test_pair_evidence_requires_same_authenticated_service_event` and `test_physical_forward_receipt_binds_the_same_authenticated_pc`, ten cases passed, including rejection of records with missing PC identity, a different process or an out-of-window event. See `docs/release-review/round6/paired-forward.json`.

## Unresolved limits

This was read-only research. No build, device run, live release check or attachment hash verification was performed here. Round 6 supplies the hash confirmation. The tracked files leave the historical serving revision unknown. Whether contemporaneous local originals survive, which authorized phone and signed baseline are available, and the exact accepted PC and phone pair in spec revision 4 remain unverified. The recorded 0.1.18 APK was checked on the physical phone as a file while 0.1.17 remained installed. That observation establishes a device-side digest for the production file.
