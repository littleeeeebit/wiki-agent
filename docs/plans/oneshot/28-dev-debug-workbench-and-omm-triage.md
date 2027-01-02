# Step 28 — Developer workbench and upstream diagnosis

See [pipeline chapters](27-pipeline-chapters-fault-isolation.md) for the
chapter graph and [owner feedback](14-owner-speaks-mid-build.md) for the
handoff between measurement and repair.

## Inspect the measured product

Active multi-stage plans declare chapters, owned sources and intermediate
artifacts. Neither `ONESHOT_MEASURE=auto` nor `ONESHOT_MEASURE=owner` sets
`ONESHOT_DEV_UI=1` or feedback credentials. In both modes the product must
never mount the workbench or include `dev_ui` in `oneshot-state.json`.

The host runs `serve_check` in `auto` first, including a second desktop
start to detect repeated setup. Only then does it check the workbench in
`ONESHOT_MEASURE=dev` with `ONESHOT_DEV_UI=1`. The same flags apply to
`POST /dev-ui/open`. Choosing [개발자 점검 창 열기] stops an active measurement
and waits for teardown before opening a standalone window. Inspection never
attaches to a measurement. Closing the window, starting a measurement or
build, or shutting down the server retires the session.

Without an embedded `ONESHOT_DEV_LOCK_HASH`, development opens directly
without a PIN. Mount and wire visible DOM controls for `dev-ui:stages`,
`dev-ui:artifacts` and `dev-ui:feedback` on the local web route or embedded
desktop screen. The launch plan controls how the host starts the product.
The declared `dev_ui.mode` controls how it verifies the workbench.

- `serve` uses `route`. An `app` exposing a local HTTP workbench can also use
  `route`. Resolve the local path against the declared health origin for
  both automatic checks and manual inspection. Preserve the PC program's
  process, setup and `ready`/`tasks` checks. A PC route must return 404
  in auto, show the three visible markers in dev, and show `dev-ui:lock`
  without the workbench in a separate dev launch with a disposable verifier.
  The host never supplies the owner's release credentials during these checks.
- An `app` mounting its own screen declares `embedded`. Only after those
  controls work may it report `dev_ui.ready=true` and `dev_ui.skeleton`
  with all three keys true in `oneshot-state.json`.

Full measurements (`measure.command`) may emit `chapters.json` and real
`stages/<id>/intermediate/` files as each stage finishes. Both are required
for standalone tests (`ONESHOT_CHAPTER_ID`). The host checks paths, types
and sizes and masks private text. Run zero shows live results or the latest
record on the built revision, including other standalone artifacts since
the last full or interrupted measurement.

`ONESHOT_STAGE_IN` maps each dependency ID to a relative path under
`ONESHOT_STAGE_CACHE_DIR`. Reject absolute paths and `..` components.
Read `<ONESHOT_STAGE_CACHE_DIR>/<entry>/intermediate/` read-only.
Automatic repairs use only verified `<sha256>` entries. Standalone tests
can also use passing `checkpoints/<sha256>` entries. A cut preserves
evidence without authorizing reuse. Standalone tests never count toward
measurement approval or review.

## Report a defect

The product sends a loopback request with the session bearer token. Keep
the token in the product process and use its backend to relay browser
feedback. A report carries the symptom and optionally an episode, time
range, query, items, artifact path and chapter. The host saves a focused
case, pins an explicit chapter within the active slice and records the
report in the defect queue. Automatic measurement never waits for approval.
After an ordinary workbench repair the host reruns just the reported
stage if its command, inputs and upstream cache are ready. Otherwise it
waits for developer inspection. The owner can start a full measurement.

## Locate the first bad boundary

The host supplies the pipeline bindings and retained evidence in the
repair prompt. It keeps snapshots outside the product checkout and uses
the plan while a snapshot is pending. Evidence identifies the measured
revision even if a different revision is now being repaired.

For an unassigned symptom or owner rejection the agent inspects dependencies
first. The server checks the diagnosis against the graph, retained files
and changed paths. Fix the first faulty node and any shared or dependent
code needed to resolve the cause. List every edit in `owns_touched`,
including changes across node boundaries. Final verification requires all preceding stages to
pass. If two causes remain plausible the agent must ask the owner with
evidence before changing code. The latest diagnosis appears alongside
the chapter inspector.

## Keep the workbench in the shipped product

The split reserves `dev-debug` as a rarely used feature under advanced
settings. The first screen cannot contain it. Release packaging requires an owner PIN in Windows
Credential Manager. A fresh salt and 600,000 PBKDF2-HMAC-SHA256 rounds
produce the verifier supplied through `ONESHOT_DEV_LOCK_HASH`. The product
must verify the PIN before mounting the release workbench. Changing the
stored PIN takes effect on the next package build.

The six design and flow review skills retain their upstream sources,
licenses and per-file checksums. The two flow reviews record both the
incomplete revision in the request and the full upstream revision used.
