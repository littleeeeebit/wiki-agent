# Step 57 — Read the owner's plan for the active slice

An amendment belongs in the normal design flow. Its history is shortened and scoped to the originating slice. A later worker still needs the owner's implementation notes for its own slice.

Let the local launcher opt in by setting WIKI_ONESHOT_PLANS to an absolute directory outside the product checkout. Read only <root>/<spec.repo>/<oneshot.run>/<active S id>.md when preparing tests, build and reviewer input. Reuse the active slice record. Treat the file as bounded UTF-8 context from the launcher, never a command, a contract override or a new acceptance criterion. Keep targeted repairs narrow. Review against approved requirements only. Do not copy files into the product, persist text in shared history or expose a local path in the prompt.

Use safe single components, a real numbered S slice and resolved containment. Absent or unusable input leaves existing behavior intact. No fallback to another slice, project, run, or checkout. On the next turn use the then-current plan once. No dependence on tell history, additional model calls, state transitions, new approvals or worker changes.

## No oververification or reward hacking

Do not change evidence, gates, budgets or outcomes, special-case a product, silently promote guidance to a requirement, or requeue successful work. One focused offline example switching slices and isolating another run is enough. Stop when it passes. No extra validation loops or live probes.
