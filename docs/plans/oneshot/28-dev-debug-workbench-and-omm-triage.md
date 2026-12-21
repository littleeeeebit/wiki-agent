# Step 28 — Developer workbench and upstream diagnosis

See [pipeline chapters](27-pipeline-chapters-fault-isolation.md) for the
chapter graph and [owner feedback](14-owner-speaks-mid-build.md) for the
handoff between measurement and repair.

## Inspect the measured product

Active multi-stage plans declare chapters with owned sources and intermediate
artifacts. The product exposes a developer workbench through an embedded PC
screen or a local web route. The build checks the declared stage list,
artifact viewer and feedback control. A completed episode must also provide
the chapter manifest and real evidence. A missing contract sends the next
measurement through plan repair. Completed historical runs remain readable.

The host owns the process tree. Opening inspection during measurement
attaches to the running product. A standalone session starts the product
without its measuring script. Closing it, starting a new measurement or build,
and shutting down the server retire the session. The workbench reads live
stage outputs and the most recent retained measurement, including a cut.
Run zero selects live evidence during measurement. The host checks file
paths, types and sizes and masks private text before serving or keeping it.
A cut preserves completed checkpoints separately from reusable stage inputs.
Only the normal measurement checks can authorize reuse.

## Report a defect

The product sends a loopback request with the session bearer token. Keep
the token in the product process and use its backend to relay browser
feedback. A report carries the symptom and optionally an episode, time
range, query, items, artifact path and chapter. The host saves a focused
case, pins an explicit chapter within the active slice and records the
report in the defect queue. Automatic measurement never waits for approval.
A report interrupts the measurement and follows the existing repair handoff.

## Locate the first bad boundary

The host supplies the pipeline bindings and retained evidence in the
repair prompt. It keeps snapshots outside the product checkout and uses
the plan while a snapshot is pending. Evidence identifies the measured
revision even if a different revision is now being repaired.

For an unassigned symptom or owner rejection the agent inspects dependencies
first. The server checks the diagnosis against the graph, retained files
and changed paths. Final verification requires all preceding stages to
pass. If two causes remain plausible the agent must ask the owner with
evidence before changing code. The latest diagnosis appears alongside
the chapter inspector.

## Keep the workbench in the shipped product

The split reserves `dev-debug` as a rarely used feature under advanced
settings. The first screen cannot contain it. Development and measurement
open directly. Release packaging requires an owner PIN in Windows
Credential Manager. A fresh salt and 600,000 PBKDF2-HMAC-SHA256 rounds
produce the verifier supplied through `ONESHOT_DEV_LOCK_HASH`. The product
must verify the PIN before mounting the release workbench. Changing the
stored PIN takes effect on the next package build.

The six design and flow review skills retain their upstream sources,
licenses and per-file checksums. The two flow reviews record both the
incomplete revision in the request and the full upstream revision used.
