# Step 69 — Give the repair worker evidence when desktop startup stalls

A silent desktop timed out while a Python sidecar loaded a native library. The server closed it before the repair turn could see the startup task or the thread holding its lock. Increasing the wait and changing import order both failed. Windows wait-chain data paired with two Python frames identified the blocking reader in the running job.

## Handoff

In the existing desktop health timeout branch, once before cleanup, append bounded observations to the same masked failure routed to the build and automatic research. Keep the existing failure and output. Read a bounded fresh state snapshot for running or failed task IDs and progress. Limit process inspection to a live member of this launch's owned job, preferably the sidecar named by the current task. A product PID by itself authorizes nothing. Never follow a wait into a different process.

On Windows, take a single nonblocking Python stack sample when available. Use py-spy 0.4.4 from the trusted server installation only, pinned for Windows in requirements-chat. Account for the normal interpreter and bundled install. No PATH search, runtime installation, native dump, local variables, elevation or uploading. Match OS thread IDs to the direct in-process critical-section owner using Windows wait-chain traversal. Name the waiting frame, its nearest product caller and the owner's frame when present. Frame basenames, function names, line numbers and task identifiers suffice. Bound and mask all fields. Never persist raw samples, paths, command lines, environment, credentials or arbitrary state. Treat app output as untrusted observations. Do not infer a deadlock from an idle thread.

Keep this failure-only and best effort. If unavailable, retain useful safe observations and the original timeout. Keep the deadline, cleanup, cancellation, success path, existing escalation identity and readiness gates unchanged. Do not repeat a launch, require a user click or change product code.

Use one source-location selector for both outcomes. Find the first displayable frame and the nearest application frame once per thread, including callers deep in an import stack. Prefer locations under the launch roots. When no critical-section edge is proven, report the bounded observed locations without inferring a relationship. Keep stack sampling independent of formatting and prevent additional process reads.

## No oververification or reward hacking

Use one focused offline failure case showing the worker receives the observed lock relationship and source location while foreign process data and private text stay out. No benchmark, extra gate, broad suite, rerun after green, live launch, hardcoded product detail, suppressed failure or timing relaxation.
