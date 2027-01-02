# Step 78 — Carry measured smoke subconditions into repair guidance

An existing smoke stage measures two deadlines on the same event. One run exceeded both. A later run met the upper bound while missing the target. The host saw the same failing stage twice. Keep that stage failed. Let the worker preserve the upper bound without claiming a measurement pass.

## One optional binding using existing evidence

Allow a smoke stage to name `evidence_metrics`, a nonempty, duplicate-free list drawn from the plan's existing automatic numeric metric IDs. Bind the exact plan and stage in the existing comparison contract. Existing plans with no declaration keep their current behavior. No repo, method, metric name or unit specific code.

Read the ordinary stage output `{out}/report.json` only for these declarations, using the existing safe measurement reader and bound comparisons with the declared subset and no new process. The same product code can emit the raw values already observed before returning a nonzero exit. Accept finite numeric values with the existing type, privacy and file guards. Never trust claimed pass bits or a product-supplied limit, infer from prose, or expose arbitrary payloads. Treat missing, invalid and masked values as unobserved. Keep the existing conditions on host-observed startup/smoke, exact cache keys, interruption, stale credentials, dirty output and replay. No credit for an unrun, mismatched or replayed observation.

Expose criterion IDs and binary verdicts in the existing host tree with a distinct smoke-stage namespace and compact typed actual-versus-bound diagnostics for the next worker. Keep the main stage result and real measurement independent. Comparable, host-judged 0-to-1 changes can contribute to partial repair only under the same no-regression rule. Missing observations do not generate gains. A smoke artifact cannot approve a build, populate real measurement history, trigger another run, change cache policy or reset a deadline. No verification loops, new dependency, extra paid calls, product-specific branch, oververification or reward hacking.

One small offline sequence using the existing smoke transport with two bounds, same failed stage, one newly satisfied condition, and a missing value is sufficient. Keep new code small and reuse existing modules.
