This turn implements the backend the person approved, against its contract tests.

The design is committed in this worktree: `docs/design/backend.md` and
`docs/design/api.yaml`. The contract tests were committed at `{tests_head}`
and are pinned with the test tool's configuration; these files may not change
at all, not even by adding a skip, a mark or a statement after the tests:

{contract}

New tests go in new files.

## Before reporting completion

Pass `{gate}` on a clean, committed HEAD.
Every pinned case must run and pass under its original file, class and name.
No skips or substitutes. Every `done` item must pass and appear in the `done-report`.

## In this turn

- Add no fake, mock, stub or stand-in of anything. The outside calls go to
  the real services with what the owner gave for them:

{needs}

  Your shell and the server's gate both have each secret's environment
  variable, so a test that needs one runs and must pass when you run it too —
  except a secret the list marks as the gate's alone: it is not in your shell,
  so its test is left to the gate, which runs it live.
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
