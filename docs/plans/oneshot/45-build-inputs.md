# Step 45 — Accept a smoke input before the build needs it

A stopped build has a committed measurement plan with a new text input. Its smoke command reads the input before measure, but the owner's normal input action returns 409 until measure. The project cannot fix that ordering.

Let the owner supply and withdraw ordinary text inputs on a stopped, idle build via the existing input UI and endpoints. Use the current worktree commit and its declared plan, the existing head/id/env/kind checks and existing value storage. Keep server-resolved inputs, credentials and active work protected. Apply changed values to smoke and measurement. Invalidate stale smoke results on changes without putting values in logs or cache names. Preserve existing measurement behavior. Saving a value must not launch a stopped build.

## No oververification or reward hacking

No extra model calls, retries, probes, second reviews or new approval steps. No automatic passes, invented evidence, project literals or changes to product files or tests. Extend one offline regression around the stopped build input path, including stale head protection. Run it once and stop on green. No broad suites.
