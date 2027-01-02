# Step 71 — Preserve verified startup recovery across a later smoke failure

An actual Windows run failed three times during startup. A later candidate fixed the blocking pipe, completed startup, and failed combat smoke. RRSI recorded another unqualified failure at level zero. The prior blocker looked unresolved and the startup repair could become a forbidden path.

## One progress decision

Use the actual server-owned startup check, the existing attempt history and the existing RRSI progress decision. Record only the minimum comparable evidence to distinguish failed real startup, passed real startup and no observation. Ignore delegated, skipped or packaging-only checks. Within the same RRSI scope and unchanged relevant setup and input contract, a changed candidate that completes a previously failed real startup for the first time has verified partial progress even if the subsequent smoke fails. Keep the smoke failure, rejected verdict, level and all mandatory gates. Use this one decision consistently in the stall signal and failed-path pruning. Avoid independent retry counters, new stage machinery or a second scoring system.

## No oververification or reward hacking

Never grant credit for a model claim, message, edited deadline, a nearer error, replay, interrupted or blocked attempt, missing evidence, changed contract, or a repeated recovery after a regression. No new checks in the running app. No timing, approval, retry-budget or acceptance change. Keep the existing rules for unrelated progress and smoke failures. Use one offline sequence with a genuine observed failure, first recovery with failed smoke, and a later repeat without renewed credit. Stop on success.
