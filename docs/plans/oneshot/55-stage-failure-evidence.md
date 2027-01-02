# Step 55 — Retain a reported stage failure for the next repair

A completed command reported a latency violation on stderr and exited with status 1. The harness missed its explicit stage message because it lacked an exception keyword. The next diagnosis then cited a private log that the host could not accept, or an unrelated older measurement.

Keep a bounded masked stage diagnostic when a command exits unsuccessfully and the stage reports a concrete cause. Distinguish an observed latency limit violation from command timeout, cancellation, authentication and transient transport errors. Do not infer a cause from an empty exit, generic warning or exit code. Reuse step 50's existing history and protections. A reporting-only turn must not erase a real stage failure. Clear obsolete observations when a successful stage or changed input supersedes them.

Expose that existing observation with a stable reference to the failed trial and stage in the current repair's evidence and allow that reference for a fault only. Preserve valid upstream references and the original diagnosis requirements. Never present failed evidence as a pass or fetch arbitrary logs. When a local stage fails after paid setup, use existing inputs to isolate and repair that stage before requesting the ordinary host run. No additional gate.

## No oververification or reward hacking

No increased limits, private or raw logs, product-specific parsing, fabricated evidence, new live runs or repeated checks. One offline scenario for an explicit budget violation after a warning, a reporting correction and a subsequent repair is enough. Stop on success.
