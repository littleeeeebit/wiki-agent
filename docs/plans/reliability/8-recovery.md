# PR 8 — research before another nonconverging fix

When serious findings repeat or alternate, stop the normal fix dispatch and
research the cause before editing again.

## Work

Persist finding identity, affected invariant/component, occurrence and disposition.
Initial trigger proposal: the same P0/P1 in two consecutive valid rounds; an A-B-A
reappearance across three rounds; or a refused round 7 that has not already had
recovery. Exclude stale results, dismissed findings with evidence, and deferred P2.
Record the evidence for a suspected match; do not equate identical counts with
identical issues. PR 6's identity contract is authoritative.

On trigger, code removes ordinary fix from the allowed candidates. Jev chooses
among legal research/context/clarification transitions; it cannot bypass required
research. The specification author searches host web tools before the implementer patches,
or stops visibly if search is unavailable. Research tools retain existing execution
permissions and budgets.

Preserve an evidence page in the current fix worktree using existing adoption
fields, extended only where needed: problem and failed hypotheses, core theory,
why it applies, exact source locators, interpretation versus source facts,
alternatives, counterevidence, constraints, proposed experiment, observed result,
and remaining uncertainty. Keep original quotations/identifiers as provenance;
summaries must not erase exceptions. Link it from the review disposition and plan.

The fix and research page enter the same PR. Draft research is not automatically
a shared rule or verified fact. Review both the reasoning and implementation before
adoption. Reuse source records/page rendering rather than creating another research
database or automatically opening a promotion PR.

## Limits and exit

At most two research-and-fix cycles per recurring issue. Persist counts across
refresh/restart; renamed headlines do not reset them. If unresolved, pause with
evidence and options. The existing round cap still applies and may pause earlier.
Failed research never silently falls through to fix.

Check repeated issue, oscillation, improving distinct findings, round 7, missing
search, stale rounds, restart and budget exhaustion. Show ordering evidence that
research precedes the next edit and the wiki page is included in the fix PR.

## Implementation blueprint

### Persisted issue and recovery state

PR 6 owns finding identities. Add `recovery` to each issue, not one counter shared
by every issue:

```json
{
  "issue_id": "<server-id>", "phase": "required",
  "trigger": {"kind": "repeat", "rounds": [3, 4], "heads": ["...", "..."]},
  "cycles_started": 0, "active_cycle": null,
  "limits": {"seconds": 0, "calls": 0, "tokens": 0},
  "spent": {"seconds": 0, "calls": 0, "tokens": 0},
  "attempts": []
}
```

A cycle attempt records source manifest, research artifact path/hash, hypothesis,
proposed experiment, fix HEAD, following review outcome and spend. Require positive
finite limits before research starts, as the owner selected. If absent, stop for
input; do not select arbitrary defaults.

These limits bound research only. A code loop has no enclosing time/call/token
budget today — only its round cap (`loop.MORE`, `loops.cap`), and each Jev choice
builds a fresh `Budget(**ACTION)` — and the owner chose not to add one here.
Every research turn of the issue, across both cycles, charges `spent` using PR 7's
usage normalization (missing usage stops with `budget_unknown`, never zero spend).
`spent` is persisted with the issue, so a restart resumes against
`limits - spent`, never a fresh allowance. Ordinary fix and review turns are not
charged; they stay bounded by the round cap alone.

### Trigger algorithm

Operate only on counted, non-stale rounds with validated issue identity.

1. An unresolved P0/P1 on the same ID in two consecutive valid rounds triggers.
2. The same ID on rounds n-2 and n, with a purported fix/resolution and another
   serious issue in between, triggers oscillation.
3. A refusal at round 7 or later with serious findings and no applicable completed
   recovery triggers the backstop. An unrelated new issue is evaluated separately.
4. Deferred P2, evidence-accepted dismissal and stale rounds do not trigger.
5. Uncertain identity does not silently merge findings. Pause for identity
   clarification or use the round backstop; keep the evidence.

The server decides that research is mandatory. Jev selects legal preparation
steps within that requirement; it never re-enables direct fix as an alternative.
The two-cycle cap remains per issue across restarts and headline changes.

### Wiring and dispatch barrier

| Location | Change |
| --- | --- |
| `loop.step` | After valid refused review, persist findings and evaluate trigger before calling fix_turn |
| `decisions.fix_offer/fix_turn` | Accept recovery-required state; remove direct fix and expose context/research/clarify candidates as available |
| `loop.told` / work dispatch | Refuse a normal correction turn while required research has not completed |
| `specs` storage | Atomically claim a cycle before dispatch so two workers cannot start it |
| Proposed `main/recovery.py` | Research phase orchestration and artifact validation; reuse PR 7's host source/artifact contracts |
| `loop.recover/proceed` | In-flight attempt becomes interrupted; explicit resume retains cycle count |
| Review UI | Show trigger evidence, cycle 1/2 or 2/2, research page and stopped alternatives |

The barrier is at the correction dispatch boundary, not merely in a prompt.
Mandatory research runs with read/search capabilities and no code editing. After
its output is validated and the evidence page is materialized, the ordinary write
session receives the experiment and findings. Do not force one runtime session to
switch permissions unsafely: the specification author researches in a separate
bounded read-only turn and the implementation model receives the committed page.

A spec reviewed under PR 6's plan profile (a PR 7 planning spec) uses the same
trigger and read-only research, but keeps PR 7's write boundary: no ordinary write
session is dispatched. The server materializes the research page inside the spec's
`planning.artifact_root` as `research-<issue>-<cycle>.md`, and the correction goes
to the reviser's read-only replacement-artifact turn, validated and written by the
server as in PR 7. Nothing is written under `docs/research/` or outside that folder.

### Research page and semantic preservation

For a code spec, write `docs/research/review-<spec>-<issue>-<cycle>.md` in the
existing worktree; a plan-profile spec uses the path in its artifact root above.
Use the existing adoption/page contract for source fields and these sections:
problem/invariant; failed fixes; sources; core theory; applicability; counterevidence;
alternatives; experiment; result; unresolved limits. Require claim-to-source IDs and
original source locators. A source summary must retain qualifying conditions and
counterexamples. Generated interpretation is explicitly marked as interpretation.

Before fixing, result is pending and adoption is draft. After the experiment,
append observed results and link to tests/commit. Stage it with the code fix, so
review evaluates both. A draft cannot become verified memory or a mandatory shared
rule automatically. This workflow does not call `knowledge.promote`, which would
create another worktree/PR.

### Failure and two-cycle handling

Increment cycles_started when a research dispatch is committed, not after it
succeeds; interrupted retries cannot reset the allowance. A resumed same attempt
continues only unfinished work against unchanged inputs and remaining budget.
A changed hypothesis/new research attempt consumes the next cycle.

If research is unavailable, malformed, empty or exhausted, stop with reason and
retain sources; never fall through to ordinary fix. After the first researched fix
is refused for the same issue, permit the second cycle. After the second refusal,
stop and present: revise goal/constraint, choose a documented alternative, or defer
the issue. Existing round cap may stop earlier; no automatic extra rounds.

### Acceptance scenarios

Use reviewer transcripts for A-A, A-B-A, A-B-C improving distinct issues, stale A,
dismissed A and round-7 new issue. Assert exact trigger round and issue ID. Intercept
the work dispatch to prove no edit-capable turn precedes the persisted research
artifact. Restart between claim/dispatch, between research/write, and after fix;
counts and artifacts remain coherent. Simulate two failures and assert a third
automatic cycle cannot start. Check the PR diff contains both evidence and fix.
Repeat A-A on a plan-profile spec: no write-capable turn is dispatched, and every
write lands inside its artifact root.

## Steps

| # | Step | Deliverable | Status |
| --- | --- | --- | --- |
| 1 | Barrier | Detect recurrence and gate ordinary fix dispatch | Done — `recovery.trigger`, `recovery.prepared` called from `loop.corrected` before `decisions.fix_turn` |
| 2 | Research page | Research and preserve evidence in the same PR | Done — `recovery.research`, `recovery-research.md`, page committed before the fix, `unrecorded` |
| 3 | Escalation | Verify two-cycle escalation and restart behavior | Done — `CYCLES`, `resumed`, `interrupted`; live host research left to PR 10 |

## Implementation notes

- `tool/main/recovery.py` holds the trigger, the barrier and the research turn.
  State is the spec's additive `recovery` field, one entry per issue id, written
  under `specs._files`.
- Since 2026-11-03 (`docs/plans/done/agent-commands/0-overview.md` step 3), one rule
  replaces the A-A, A-B-A and round-7 triggers. The trigger fires on a P0/P1
  finding id that a pull request raises for the fourth time (`recovery.FOURTH`,
  kind `recurrence`). A cycle starts with the settings' limits
  (`recovery.SETTINGS`, `/api/recovery/settings`: 600 seconds, 40 calls,
  200,000 tokens), so no person is asked first.

  A finding without a server id never matches another and is never researched.
  Specs recorded before then keep their old kinds, and the screen still names
  them.
- The barrier is code, not a Jev candidate list. `loop.corrected` asks
  `recovery.prepared` before `decisions.fix_turn`, and `prepared` researches
  every issue the round owes, one page each, before the one correction turn.
  Jev's own fix choices are unchanged and `decisions.VERSION` stays as it was.
- After a valid answer, a spend that is unknown, or over its token or seconds
  limit once the session has closed, still stops before the fix; the page is
  kept and `[계속]` goes on to the fix.
- On Codex, a session with exactly `Read,Glob,Grep,WebSearch,WebFetch` is
  `source_only` like the review cell (no shell, connectors or edits), with
  Codex's web search on. PR 7's planner uses the same tool list and gets the
  same boundary. `planning.NAME` takes `research-<issue>-<cycle>.md`, so the
  plan reviser can record a result on its page.
- A stop with `반복 발견 재조사` takes new `limits` on `[계속]`
  (`POST /api/specs/{id}/resume`). That stop covers spent limits, a deadline,
  an unknown spend (`unknown` replaces `budget_unknown`), a provider quota stop,
  no observed successful web action, a
  malformed answer after one retry, a page that could not be committed, and two
  exhausted cycles, which resume only with a note that becomes a ruling.
- Each research turn uses a separate read-only `ChatSession`. The review tab
  saves a project choice in `research_models[repo]`. A stopped research task
  can set its own `research_model` on resume, ahead of the project choice.
  An empty model restores inheritance. A quota stop can suggest another provider.
  Only resuming sends a request. Switching keeps the cycle, spend, author, worker
  and reviewer. A format retry repeats the full prompt and needs fresh web evidence.
- With neither override the default is the spec author's model and effort,
  resolved through `handoff.author_of`, including oneshot
  spec-model switches. Planning tasks use their planner when no author is recorded.
  Older ordinary tasks use the project's specification model settings and retain
  that selection on retry. An unavailable route stops before dispatch. Each attempt
  records the researcher, route source and session id. The prompt includes the task
  specification alongside the recurring findings and failed fixes.
  Its page is committed by the server under the worktree hold, so the
  fix's HEAD check compares against the page commit and the fix must fill the
  page's `## Result` before the next review.
- A cycle abandoned before its fix went out stays in `attempts` as `abandoned`
  and still counts. The fixed attempt is saved in the same write as the round's
  disposition, so a restart never sees one without the other. An outcome
  (`cleared` or `repeated`) is written by the next counted round, an allow
  included.
- Tests: `tool/test_recovery.py`.

## Sources

[Workflow routing and evaluator patterns](https://docs.langchain.com/oss/python/langgraph/workflows-agents).
The recurrence thresholds are this product's proposed policy, not externally
validated universal thresholds.
