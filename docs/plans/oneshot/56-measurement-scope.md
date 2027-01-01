# Step 56 — Keep unrelated feedback out of measurement

After a passing automated run, the triage prompt orders a measurement upgrade even for a later offline test correction. This can add unrelated work to every future real episode.

Apply the same rule to full and partial passes. A new measurement gap requires an observed user-facing failure that a specific passed metric was meant to catch. Give triage the passed metric IDs with their existing scope when available. Require a reference to that passed metric for new gaps and honor it only when supported by the host result. An unsupported suggestion must leave the ordinary defect intact and proceed without a measurement change or another model turn. Preserve existing saved briefs and genuine missed scenarios.

Align the system and turn instructions. A resume, budget clarification, offline regression, or missing proof about a different behavior does not by itself justify adding a live check. Reuse the appropriate existing check. Keep the ordinary gate and real acceptance criteria intact.

## No oververification or reward hacking

No new measurement, reviewer, retry, approval, product-specific exception, relaxed threshold or hidden failure. Do not relabel a real defect to bypass measurement. One focused offline example contrasting an unrelated correction with a genuine miss is enough. Stop on success.
