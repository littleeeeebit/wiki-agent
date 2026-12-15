# Stage 1 — scanner and ratchet

Run `python tool/debt.py scan --top 15` to rank tracked and new code, skipping ignored files and symlinks. Physical lines, lines in repeated six-line blocks, longest indented body and 180-day Git churn are advisory. Each point of structural debt weighs more than the bounded size and duplication contribution at equal churn. Scan reports maximum CC and nesting, high-CC function count, cycle membership and deferred imports.

## Python checks

Production `.py` files outside the scanner's test patterns must parse. Each sync or async function starts at CC 1. Add one for each if (including elif), conditional expression, for or async for, while, except handler, assert, boolean link, comprehension generator or filter, and match case except an unguarded catch-all. Nesting counts if, for, while, try, with and match, including async and exception-group forms. An elif stays at its if's depth. A nested function starts fresh and class bodies do not count toward the enclosing function.

The default ceilings are CC 20 and nesting 5. Each function freezes only the metrics above their respective ceilings under its path and qualified name. For example, a function with CC 25 and nesting 2 stores only `{"cc": 25}`. Its nesting may still reach 5. Tightening removes each metric as it returns within its ceiling and drops the function after the last one clears. Repeated definitions have ordinal suffixes.

Every directed edge within a strongly connected component is frozen, including imports inside functions. Local relative imports and resolved same-package absolute imports are counted per function and target. The scanner resolves package names and the `tool` and `src` source roots. Other script directories support bare sibling imports without claiming an installed package of the same name. Static analysis does not execute dynamic imports.

## Adoption and maintenance

Run `python tool/debt.py init` once or `python tool/debt.py migrate` for an existing v1 file. Version 1 still protects opted-in test artifacts and ignores old code budgets. Version 2 stores limits, exclusions, over-limit function metrics, cyclic adjacency lists, deferred counts and fixture budgets. Only artifact budget changes retain the reason workflow.

The hub runs `check` after Ruff each round and in local and CI verification. During migration the scanner reads the v1 merge base’s Python blobs to establish its structural values. Added entries, increases, wider exclusions, downgrades and deletion fail. `tighten` lowers each frozen value independently, removes resolved entries and tracks eligible new test artifacts.

## Contracts

- `specs.required` appends `debt.command(spec base)` to the adapter gate, so
  the final gate, its digest and `proven` all include the ratchet. A repository
  without `.wiki/ratchet.json` passes. The base is passed only when it is a
  plain branch name; anything else is left out rather than quoted into a shell.
- `maintenance.prepare` runs `tighten` at Merge and commits a changed ratchet
  with the indexes (`git add -f`, since `.wiki/` is often ignored).
- The hub adopted its baseline in this PR; `.wiki/.gitignore` admits the file.

## Errors

Changing the gate command invalidates final results recorded before this
change once ("the command or environment changed"); the next final gate run
re-proves them. An unreadable base skips only the raise check and says so in
the output.

## Tests

`tool/test_debt.py` covers diagnostics, frozen metrics, migration, byte budgets, merge-base checks and the shell command.

## Rollback

Restore the matching scanner, verification commands and baseline together.
