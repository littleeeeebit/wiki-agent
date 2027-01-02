## Code criteria

The question: does the changed implementation behave correctly? Evidence is
the diff, its behaviour when run, focused tests and the gate results listed
under `Already run`.

| Grade | Criterion |
| --- | --- |
| P0 | Data corruption or loss, a crash, a broken interface contract |
| P1 | A reproducible correctness defect, a regression, an unsafe state transition, invalid evidence or permissions this PR introduced |
| P2 | A suggestion, style, a follow-up candidate |

Raise P1 when a new, unrequested client request timeout at or below a
latency SLA turns slow completions into `TimeoutError` and hides real
`elapsed_ms`. Verify units and purpose first. Preserve the original SLA
assertion and independent transport guards.

For UI adoption, flag replaced markup or styles left in target screens under
a new skin, unused override sheets or `display: none`. Exclude shared code
still needed by screens or modes outside the approved scope.

Test cleanup is part of the change. A deleted test that still guarded current
behaviour or a live regression is P1. A test this PR made dead or superseded
and left in place is P2.

When `.omm/` is present, treat the `.omm` header as a map verified against the
PR diff and source. Open only subtree nodes under `.omm/` tied to changed paths
to check stated constraints and boundaries.
