# Step 68 — Reuse the full test report for a subsequent handoff

A clean build passed the full gate, then failed during startup. The proposal preflight reran the same tests without their approved full-runner inputs and reported producer and consumer failures. The tests handoff already supplies a bounded, one-use JUnit cache to this preflight, but the successful full build does not.

Use the existing one-use preflight cache for the successful full runner report on the exact clean candidate after accepted test evidence and before downstream packaging or startup. Match tree, runner, design, run and relevant input revision. Preserve masking. Never reuse missing, failed, targeted, review-only, deferred or unrelated evidence. Do not treat this preflight reuse as an approval, skip a real gate, or widen private input access. On a true miss a preflight that cannot reproduce the producer's environment must not report spurious product failures. Keep the authorized full command boundary.

## No oververification or reward hacking

No second green rerun, new gate, persistent evidence store, unrelated changes or repeated checks. Use one focused offline case for a clean successful report followed by preflight with no duplicate test command. Stop on success.
