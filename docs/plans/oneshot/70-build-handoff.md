# Step 70 — Separate test selection from desktop packaging

The fast runner performed packaging inside its test helper. The full runner relied on a second decision inside the main build function. Changing which test ran first made a clean test pass reach startup without an executable. The subsequent repair kept two owners for that transition.

## One handoff

Keep runner choice and evidence validation in the existing test paths. Return the verified head and test evidence from either path. Move desktop packaging to a single call after successful testing and before the critic, startup and smoke. Keep the candidate equality check before any packaging or reuse. Use the existing command resolver. Resolve the runner suffix once for routing inside the main build function. Preserve the distinction between an exact runner, a command with a suffix and a mismatch. Keep the runner's trust-boundary check at execution.

For fast tests the declared app build takes precedence over the skipped suffix. Reuse a prior artifact only under the existing rules. For full tests only an exact tests-only runner needs the separate declared app build. A suffix already executed must not be executed again. Preserve legacy unmatched commands. Tests for review alone must not package or launch an app. Packaging never receives the private producer input.

Keep the one-use preflight cache with full test evidence. Remove direct cache bookkeeping from the route decision by putting invalidation with the cache helpers. Preserve invalidation on a new full attempt even when it fails and capture successful full evidence before possible package failure. Do not widen input eligibility, bypass test pins, repeat a green full command or change measurement timing.

## No oververification or reward hacking

Reduce decision sites. No new mode flags, framework, plan keys, project-specific conditions, parallel pipeline or speculative rewrites. Preserve failure handling and existing assertions. Adapt the private helper test if needed to exercise the same head mismatch at the shared boundary. Run only the existing directly affected offline packaging cases once, then stop. No extra tests of tests, live probes or app launches.
