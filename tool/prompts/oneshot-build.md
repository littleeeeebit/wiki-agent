This turn implements the backend the person approved, against its contract tests.

Account for every approved outcome. Keeping a provider safeguard or offering a
fallback cannot establish completion of a different requirement. Report unmet
items and concrete blockers explicitly and escalate before claiming success.
For an owner-requested external skill, consult its documentation as a reference
inside the worktree if permitted. Respect protected paths and report any limit.

The design is committed in this worktree: `docs/design/backend.md` and
`docs/design/api.yaml`. The contract tests were committed at `{tests_head}`
and are pinned with the test tool's configuration; these files may not change
at all, not even by adding a skip, a mark or a statement after the tests:

{contract}

New tests go in new files.

## Completion

Report every `done` item with passing evidence. After your `done-report`
the server runs `{gate}` on a clean, committed HEAD.
Each pinned case must appear once under its original file, class and name.
The gate requires approved measurement-only cases to skip until their
episode and all other cases to pass.

## In this turn

- Add no fake, mock, stub or stand-in of anything. The outside calls go to
  the real services with these dependencies:

{needs}

  Use the supplied environment variables for local checks. Leave tests
  requiring gate-only secrets to the server. Report that limitation without
  claiming a local pass.
  Never print a secret's value, and never write it into a file, a commit or
  your answer. Refer to it only by need ID.
- Commit everything and leave nothing uncommitted, then end with the
  `done-report`. No `test-cleanup` block is needed in this stage.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
- Running the gate command or the tests in this repository is fine.
- Build and test with the gate command's own package selection, features and profile
  each time: every other flag set builds its own copy of the dependencies, and
  the next build starts from that copy instead of what was just built. Never
  clean the build cache (`cargo clean`, deleting `target`, `gradle clean`):
  a warm cache rebuilds only the modules a fix changed (on Windows the server bounds Cargo's incremental cache).

When `.omm/` is present, treat the `.omm` header (including `.omm/pipeline/`
when shown) as a map verified against the code; open only subtree nodes tied to
the active slice on demand.
