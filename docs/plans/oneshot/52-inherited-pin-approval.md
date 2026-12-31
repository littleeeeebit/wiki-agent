# Step 52 — Carry an explicit inherited test correction through the tests gate

An owner revised a requirement during a later slice. A committed test correction removed two retired references. The server still rejected every byte different from the merged base before the ordinary tests gate could run. A design edit alone must never unlock a test file.

## Authority and scope

Use the existing stopped tests-stage server maintenance proposal and owner apply action. Allow the owner to opt into an exact inherited test correction by supplying the full candidate commit, affected relative path, before and after Git blob IDs and current design head along with the current proposal timestamp. Keep normal actions unchanged when absent. An agent report, generic maintenance approval, or proposed prose is never authorization. Support direct resume after applying the server fix.

The server must establish the active slice, revised design on its ancestry, original slice base, current candidate, and single inherited test named by the current proposal target. Match the original and committed blobs, including the actual working copy. Reject missing, deleted, renamed, mode-changed, symlink, configuration, unrelated or stale targets. Never allow a path supplied by a caller to escape the worktree. Preserve unrelated pending work.

## Enforcement

Bind the approval to the run, lane, base, current design and exact file contents using the existing owner action record. Only tests may apply it. Subsequent commits on the candidate may prepare other test files while the approved file stays byte-identical. Preserve the approved test in the new contract at successful pinning, so subsequent build and release checks protect it as usual. Keep other inherited files protected, all regression cases, runner checks, actual test execution and release gates intact. Clear or render the grant ineffective after repinning or a context change.

## Maintenance accepted before the update

An owner may already have accepted maintenance on the previous server. At this point the proposal is no longer displayed. Allow the same explicit correction on resume only against the current ready maintenance handoff, identified by its exact handoff ID and original proposal timestamp. Match the last owner action, current server maintenance target and stopped tests lane. Reuse the exact same validation and persistence. Preserve the original authorization record and readiness checks. Ordinary resume alone grants nothing. Exercise this distinct route once offline, including a stale handoff rejection, without repeating the earlier scenario.

## No oververification or reward hacking

No hardcoded paths or products, file-wide unlocks, inferred consent, rewriting history, new model rounds or rerunning green gates for this change. One offline scenario for an exact approval through pinning plus refusal of drift is enough. No product execution. Stop on success.
