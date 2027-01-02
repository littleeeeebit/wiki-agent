# Step 64 — Supply inherited tools required by assigned tests

An assigned test depends directly on a merged module that calls an outside registry with a tool need. The new slice's implementation modules do not call that registry. The ordinary design projection omits its tool, so the host selects zero dependencies despite valid active consumers and the offline runner cannot start.

Resolve runtime tool needs for active assigned tests from the existing module and outside-call relationships, including directly required inherited modules available in the slice dependency graph. Share this scoped resolution between manifest provisioning and launch environment paths. Preserve ordinary runtime selection. Keep only tool needs, respect the active test mappings, reuse existing locks and caches. Do not add unrelated, unmerged or future tools, new credentials, measurement call permissions, user inputs, design edits or any wider implementation scope. Keep existing behavior for unsliced runs, old pins, fixes and normal valid paths.

## No oververification or reward hacking

Do not work around missing provisioning in the product, inject paths, bypass the locked runtime, install from an offline test, or expand permissions. Do not hardcode IDs. One offline case showing the previously omitted inherited environment and model are selected and available in launch paths, without admitting unrelated tools or secrets, is sufficient. No downloads, live runs, additional model calls or repeated green checks.
