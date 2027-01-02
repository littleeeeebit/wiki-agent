# Step 92 — Avoid blind resubmission after a host startup failure

An unchanged candidate was re-submitted for a known missing host resource. The server had advised a blocked worker to retry the failed step, although submitting a complete report repeats the gate and packaging too. A requirement belonging to one feature can accidentally block a separate required path at startup.

Replace the existing ambiguous retry sentence in the shared blocker guidance. Use existing host evidence to distinguish a genuinely required resource from unnecessary eager coupling. Repair the latter at the shared production boundary when in scope. Preserve all real behavior, explicit failure of unavailable features, startup requirements, safety and measurement criteria. For an unchanged external prerequisite, require evidence it changed before resubmission. Use the existing escalation or owner route only for a genuine external dependency. Do not let a report-only correction expand into new work. Do not imply that any caller can retry just one failed step when resubmission repeats the entire gate.

Keep the guidance concise. No new branch, host or product names, reruns, polling, personal settings changes, fake substitutes, test weakening, verification bypass, automatic approval or extra questions. No oververification or reward hacking. Extend one existing offline assertion for blocked retries.
