# Step 33 — Latency targets and inactivity guards across workflows

[Step 32](32-sla-targets-vs-request-timeouts.md) protects OneShot backend
design and review. The [shared rule](../../../craft/separate-sla-from-request-timeout.md)
extends the same measurement contract to planning, implementation, screens,
refactoring, recovery and pull requests.

## Planning and review

Before publication, `planning.problems` checks the verified drafts against
the goal and outline requirements. In Contracts, Errors and Tests, a client
cutoff at or below 110% of the largest stated duration triggers a repair
with the file and line. Negated examples, upstream errors without a cutoff,
stale output checks and explicit owner timeout features remain valid.

Reviews with code criteria compare the merge base and reviewed commit.
The reviewer gets up to ten production locations with the cutoff and target
in milliseconds. Verify each call and report a P1 when an unrequested
cutoff hides measured latency. Leave independent transport guards intact.
Missing revisions or an unreadable diff yield no advisory.

## Response time and freshness

Keep the real service, the approved `elapsed_ms <= target` assertion and
every failed measurement. Both baseline and candidate must finish for a
latency comparison. Check for a client cutoff before tuning retries.
For latest-wins input, show progress, cancel superseded work and check the
sequence and freshness on arrival. Discard stale output and keep the timing.

## Host inactivity

| Operation | Evidence that renews the guard | When work stops |
| --- | --- | --- |
| Desktop screen inspection | Launch and capture steps finish within the guard | A step exceeds 30 minutes without progress |
| Android preview | The gate observes build activity | 30 minutes of inactivity |
| UI detection | The child writes more bytes to stdout or stderr | 180 seconds of silence |

Owner cancellation and process cleanup still apply. Explicit planning,
critic, recovery and subagent budgets, turn watchdogs and measurement
episode limits retain their original bounds.

## Verification

`tool/test_repo_timeout_hygiene.py` checks verified plan drafts, real Git
diffs, reviewer instructions, the shared rule and all affected prompts.
Simulated clocks exercise both continuing progress past the original limit
and a stall after the last completed capture or output write.
