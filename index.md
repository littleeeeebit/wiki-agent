# Index

`UserPromptSubmit` injects `landmine` and `contract` pages when an utterance
matches their `triggers`; `preference` pages stay here until opened
([`ENFORCEMENT.md`](ENFORCEMENT.md)). Schema and update rules live in
[`SCHEMA.md`](SCHEMA.md) and [`MAINTENANCE.md`](MAINTENANCE.md). Program docs:
[architecture](docs/architecture.md), [hooks setup](docs/hooks-setup.md), and
[Jev maintenance](docs/jev-maintenance.md).

## operator — follows the person

| Page | Severity |
| --- | --- |
| [Cleanup after a merge](operator/after-merge-cleanup.md) | `contract` |
| [Do not multiply subagents](operator/agent-delegation.md) | `contract` |
| [Ask as options](operator/ask-with-arrow-key-options.md) | `contract` |
| [Cloud implements, local verifies](operator/cloud-local-review.md) | `contract` |
| [The Codex review loop](operator/codex-review-loop.md) | `landmine` |
| [Which command for which work](operator/command-guide.md) | `contract` |
| [Compact before stepping away](operator/compact-before-idle.md) | `contract` |
| [A command its timeout moved is waited on or stopped](operator/decide-moved-background-commands.md) | `landmine` |
| [Edit files as diffs](operator/edit-files-as-diffs.md) | `contract` |
| [The agent writes English, the person reads the mirror](operator/english-progress.md) | `landmine` |
| [A saved memory says what happened in plain words](operator/memory-stays-neutral.md) | `landmine` |
| [Handing over a screen starts with naming the build](operator/name-the-build-on-screen.md) | `contract` |
| [Report, but do not end the turn](operator/report-without-stopping.md) | `landmine` |
| [The shell is `pwsh`, and servers start inside this cell](operator/run-inside-this-session.md) | `landmine` |

## craft — follows the technique

| Page | Severity |
| --- | --- |
| [Client lifecycle in one scope](craft/client-lifecycle-in-one-scope.md) | `landmine` |
| [Comments carry the why, not the history](craft/comments-carry-why.md) | `contract` |
| [Declared continuation](craft/declared-continuation.md) | `landmine` |
| [Block the git that cannot be undone](craft/destructive-git-guards.md) | `contract` |
| [Ask what actually ran, first](craft/diagnose-from-what-ran.md) | `landmine` |
| [Do the whole instruction](craft/do-the-whole-instruction.md) | `contract` |
| [Emphasis only works while it is scarce](craft/emphasis-is-scarce.md) | `landmine` |
| [An error names the symptom site](craft/error-names-the-symptom-site.md) | `landmine` |
| [Gate the exit, not the callers](craft/gate-the-exit-not-the-callers.md) | `landmine` |
| [A hook never stops the session](craft/hooks-fail-open.md) | `landmine` |
| [Measure after the value changes last](craft/measure-after-the-last-change.md) | `landmine` |
| [Keep latency targets separate from request timeouts](craft/separate-sla-from-request-timeout.md) | `landmine` |
| [Load large weights from their stored source](craft/no-duplicate-large-weights.md) | `landmine` |
| [Pick up async results immediately](craft/pick-up-async-results.md) | `landmine` |
| [What a run writes stays off git](craft/results-stay-off-git.md) | `contract` |
| [A screen follows its purpose, polish follows an order](craft/screen-follows-the-purpose.md) | `contract` |
| [Screen ownership before wiring](craft/screen-ownership-before-wiring.md) | `landmine` |
| [Measure narrow, go wide once at the end](craft/verify-narrow-then-wide.md) | `landmine` |

## skills — repeated instructions set into a procedure

| Skill | What |
| --- | --- |
| [`after-merge`](skills/after-merge/SKILL.md) | Cleanup steps and wiki lint after merge |
| [`dashboard-design`](skills/dashboard-design/SKILL.md) | Vendored from abdiraimov-otabek/dashboard-design-skill |
| [`happy-path-audit`](skills/happy-path-audit/SKILL.md) | Vendored from Trystan-SA/product-engineer-skills |
| [`interface-design`](skills/interface-design/SKILL.md) | Vendored from Dammyjay93/interface-design |
| [`shadcn`](skills/shadcn/SKILL.md) | Vendored from shadcn-ui/ui |
| [`unhappy-paths`](skills/unhappy-paths/SKILL.md) | Vendored from Trystan-SA/product-engineer-skills |
| [`web-design-guidelines`](skills/web-design-guidelines/SKILL.md) | Vendored from vercel-labs/agent-skills |
| [`design-pass`](skills/design-pass/SKILL.md) | Five-step UI design and measurement order |
| [`retrospect`](skills/retrospect/SKILL.md) | Count session friction into wiki candidates |
| [`review-loop`](skills/review-loop/SKILL.md) | Review round procedure and result format |
| [`write-markdown`](skills/write-markdown/SKILL.md) | Formatting judgment for Markdown documents |

External UI skills referenced by [screen-follows-the-purpose](craft/screen-follows-the-purpose.md):
`jakubkrehel/skills` (still screens) and `emilkowalski/skill` (motion).
Policy graph (`graph.json`) is built by `python tool/graph.py`.
