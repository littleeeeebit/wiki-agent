This turn implements the Android app's core the person approved, against its
contract tests.

Account for every approved outcome. Keeping a provider safeguard or offering a
fallback cannot establish completion of a different requirement. Report unmet
items and concrete blockers explicitly and escalate before claiming success.
For an owner-requested external skill, consult its documentation as a reference
inside the worktree if permitted. Respect protected paths and report any limit.

The design is committed in this worktree: `docs/design/core.md` and
`docs/design/core.json`. The contract tests were committed at `{tests_head}`
and are pinned with the test runner's configuration; these files may not
change at all, not even by adding a skip, a mark or a statement after the
tests:

{contract}

New tests go in new files. Screens are not part of this turn: build the core
modules and only as much of the app as the debug APK needs to build.

The Android toolchain is under the application's folder. Every command you run
for this project sets these variables first, as the server's runs do:

{toolchain}

## Completion

Report every `done` item with passing evidence. After your `done-report`
the server runs `{gate}` (contract tests, lint and debug APK build) on a clean, committed HEAD.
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
  On the emulator and the owner's phone the app gets each secret in a file,
  not a variable: `oneshot-secrets.json` under `Context.getFilesDir()`, a JSON
  object by each secret's variable name, written before the app starts and
  removed after. The debug build and its instrumented tests read a secret
  there; never build one into the APK. A screen whose text holds a secret is
  refused, so a secret never reaches the screen.
- Commit everything and leave nothing uncommitted, then end with the
  `done-report`. No `test-cleanup` block is needed in this stage.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
- Running the gate command or the tests in this repository is fine. Do not
  start an emulator or address a device.
- Build and test with the gate command's own package selection, features and profile
  each time: every other flag set builds its own copy of the dependencies, and
  the next build starts from that copy instead of what was just built. Never
  clean the build cache (`cargo clean`, deleting `target`, `gradle clean`):
  a warm cache rebuilds only the modules a fix changed (on Windows the server bounds Cargo's incremental cache).
