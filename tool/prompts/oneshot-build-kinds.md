This turn implements the core the person approved, which every kind they
picked shares, against its contract tests.

Account for every approved outcome. Keeping a provider safeguard or offering a
fallback cannot establish completion of a different requirement. Report unmet
items and concrete blockers explicitly and escalate before claiming success.
For an owner-requested external skill, consult its documentation as a reference
inside the worktree if permitted. Respect protected paths and report any limit.

The design is committed in this worktree: `docs/design/core.md`,
`docs/design/core.json` and, when a web app is among the kinds,
`docs/design/api.yaml` for its server's endpoints. The contract tests were
committed at `{tests_head}` and are pinned with the test runner's
configuration; these files may not change at all, not even by adding a skip, a
mark or a statement after the tests:

{contract}

New tests go in new files. Build the core modules, the platform modules'
contracts with the platform behind them, and, for a web app, its server's
endpoints. No kind's screens, packaging or installer belong to this turn; each
kind's own build comes later.

{tools}
## Completion

Report every `done` item with passing evidence. After your `done-report`
the server runs `{gate}` on a clean, committed HEAD.
Each pinned case must appear once under its original file, class and name.
The gate requires approved measurement-only cases to skip until their
episode and all other cases to pass.

## In this turn

- Add no fake, mock, stub or stand-in of an outside call, and no stand-in
  beyond the device platform a thin platform module wraps. The outside calls go to
  the real services with what the owner gave for them:

{needs}

  Use the supplied environment variables for local checks. Leave tests
  requiring gate-only secrets to the server. Report that limitation without
  claiming a local pass.
  Never print a secret's value, and never write it into a file, a commit or
  your answer. Refer to it only by need ID.
  The screen check starts the web and PC apps with each secret's variable set,
  as the gate does. On the emulator and the owner's phone the Android app gets
  each secret in a file instead: `oneshot-secrets.json` under
  `Context.getFilesDir()`, a JSON object by each secret's variable name, written
  before the app starts and removed after; its debug build and instrumented
  tests read a secret there, never from the APK. A screen whose text holds a
  secret is refused, so a secret never reaches the screen.
- Commit everything and leave nothing uncommitted, then end with the
  `done-report`. No `test-cleanup` block is needed in this stage.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
- Running the gate command or the tests in this repository is fine. Do not
  start an emulator, address a device or open a window.
- Build and test with the gate command's own package selection, features and profile
  each time: every other flag set builds its own copy of the dependencies, and
  the next build starts from that copy instead of what was just built. Never
  clean the build cache (`cargo clean`, deleting `target`, `gradle clean`):
  a warm cache rebuilds only the modules a fix changed (on Windows the server bounds Cargo's incremental cache).
