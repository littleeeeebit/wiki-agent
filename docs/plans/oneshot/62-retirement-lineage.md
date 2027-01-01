# Step 62 — Retain an approved dependency pin across successive test updates

Step 58 validated a descendant design but a later tests handoff changed tests_head again. The runner did not redeclare the already approved manifest. The server stopped recognizing the original grant and treated that identical file as a new inherited edit against the old slice base. This can recur on every subsequent design edit.

Distinguish applying a grant from recognizing its exact approved content on the same continuing slice history. Keep the strict original grant, including the original tests head and scope, immutable. When the host has since accepted a newer test commit, validate its provenance on the same run, real slice, base, approved candidate, design and current history. Check the exact approved file and mode at the later test anchor and checkout. An omitted declaration must never silently remove protection. A rejected clean build already in this state must resume normally without a new proposal, edited state file, product change or redoing tests. Retain protection through later tests, build, review and merge. Use the shared pin lifecycle and preserve all unrelated ownership.

## No oververification or reward hacking

No extra gates, repeated green checks, live runs, blanket exceptions, loosening initial grant checks, new authorizations, product-specific logic, state mutations outside the normal server flow, or ignoring mismatched files. Extend one existing focused offline case for successive handoffs with omitted manifest and a negative exact-content or ancestry check. Stop on success.
