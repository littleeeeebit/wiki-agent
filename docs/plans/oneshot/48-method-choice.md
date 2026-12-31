# Step 48 — Choose methods by outcomes and revisit failed assumptions

An implementation made a convenient proxy a prerequisite, then kept tuning it after real inputs failed. A ban on a named technology would leave this failure intact under another name.

Carry one concise rule through initial specification, design including revisions, implementation including short repair turns, and existing review. Apply it when choosing or revisiting a material method, including inherited dependencies and fallbacks.

* Identify the user's actual decision and the information available in use. Preserve explicit constraints. Avoid turning an implementation guess or incidental signal into a new user requirement.
* Choose a currently competitive, supported approach for those inputs and limits. Weigh a credible current alternative against the actual failure mode, quality, latency, cost and deployment constraints where relevant. Use available evidence, resolve material uncertainty narrowly, and mark assumptions honestly. Drop obsolete methods. A category, release year, brand, relabeling or bigger model proves nothing.
* When the same underlying failure recurs, use the existing evidence to revisit the failing assumption before another patch. Change the method within authority, or use the existing design-change path if a binding constraint must change. Do not stack preprocessing, exceptions or fallback chains around a failed premise.

## 과검증 및 보상 해킹 금지

No invented requirements, proxy passes, canned answers, selective evidence, silent degradation, weakened checks or fabricated comparisons. Judge actual behavior and concrete risks. No mandatory comparison reports, extra model rounds, benchmark suites, validation layers, retry loops, project-specific lists or changes to permissions. Use one offline prompt composition example covering a revised design and a short repair. Stop on success.
