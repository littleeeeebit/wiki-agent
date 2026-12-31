<!-- for: webapp -->
This turn implements the backend the person approved, against its contract tests.
<!-- for: android -->
This turn implements the Android app's core the person approved, against its
contract tests.
<!-- for: desktop -->
This turn implements the Windows program's core the person approved, against
its contract tests.
<!-- for: kinds -->
This turn implements the core the person approved, which every kind they
picked shares, against its contract tests.
<!-- for: all -->

Account for every approved outcome. Keeping a provider safeguard or offering a
fallback cannot establish completion of a different requirement. Report unmet
items and concrete blockers explicitly and escalate before claiming success.
For an owner-requested external skill, consult its documentation as a reference
inside the worktree if permitted. Respect protected paths and report any limit.

<!-- for: webapp -->
The design is committed in this worktree: `docs/design/backend.md` and
`docs/design/api.yaml`. The contract tests were committed at `{tests_head}`
and are pinned with the test tool's configuration; these files may not change
at all, not even by adding a skip, a mark or a statement after the tests:
<!-- for: android desktop -->
The design is committed in this worktree: `docs/design/core.md` and
`docs/design/core.json`. The contract tests were committed at `{tests_head}`
and are pinned with the test runner's configuration; these files may not
change at all, not even by adding a skip, a mark or a statement after the
tests:
<!-- for: kinds -->
The design is committed in this worktree: `docs/design/core.md`,
`docs/design/core.json` and, when a web app is among the kinds,
`docs/design/api.yaml` for its server's endpoints. The contract tests were
committed at `{tests_head}` and are pinned with the test runner's
configuration; these files may not change at all, not even by adding a skip, a
mark or a statement after the tests:
<!-- for: all -->

{contract}

<!-- for: webapp -->
New tests go in new files.

<!-- for: android -->
New tests go in new files. Screens are not part of this turn: build the core
modules and only as much of the app as the debug APK needs to build.

The Android toolchain is under the application's folder. Every command you run
for this project sets these variables first, as the server's runs do:

{toolchain}

<!-- for: desktop -->
New tests go in new files. Screens, packaging and the installer are not part
of this turn: build the core modules, and the platform modules' contracts
with the Windows APIs behind them.
<!-- for: kinds -->
New tests go in new files. Build the core modules, the platform modules'
contracts with the platform behind them, and, for a web app, its server's
endpoints. No kind's screens, packaging or installer belong to this turn; each
kind's own build comes later.
<!-- for: desktop kinds -->

{tools}
<!-- for: all -->
## Completion

For a slice build or repair, the spec's `done` lists the gate and the
scenarios assigned to this slice. Report each once, using its exact text.
Leave other slices out. Describe pending server checks separately. This
handoff does not certify a measurement or the entire product.

<!-- for: webapp desktop kinds -->
Report every `done` item with passing evidence. After your `done-report`
the server runs `{gate}` on a clean, committed HEAD.
<!-- for: android -->
Report every `done` item with passing evidence. After your `done-report`
the server runs `{gate}` (contract tests, lint and debug APK build) on a clean, committed HEAD.
<!-- for: all -->
Each pinned case must appear once under its original file, class and name.
The gate requires approved measurement-only cases to skip until their
episode and all other cases to pass.
<!-- for: desktop -->
Use bare names for declared host tools. The server resolves their paths.
<!-- for: all -->

## In this turn

- Keep the latency SLA as a check on the full `elapsed_ms` of each real
  response. Never use it as an HTTP or SDK request timeout unless the
  owner explicitly requires that cutoff. For latest-wins flows, cancel
  superseded work when new input arrives. Log the duration even for late
  responses and discard stale output on arrival.
<!-- for: webapp -->
- Add no fake, mock, stub or stand-in of anything. The outside calls go to
  the real services with these dependencies:
<!-- for: android desktop kinds -->
- Add no fake, mock, stub or stand-in of an outside call, and no stand-in
  beyond the device platform a thin platform module wraps. The outside calls go to
  the real services with these dependencies:
<!-- for: all -->

{needs}

  Use the supplied environment variables for focused local checks. Do not
  duplicate the server suite. Leave tests requiring gate-only secrets to
  the server. Report that limitation without
  claiming a local pass.
  Never print a secret's value, and never write it into a file, a commit or
  your answer. Refer to it only by need ID.
<!-- for: android -->
  On the emulator and the owner's phone the app gets each secret in a file,
  not a variable: `oneshot-secrets.json` under `Context.getFilesDir()`, a JSON
  object by each secret's variable name, written before the app starts and
  removed after. The debug build and its instrumented tests read a secret
  there; never build one into the APK. A screen whose text holds a secret is
  refused, so a secret never reaches the screen.
<!-- for: desktop -->
  The screen check starts the PC app with each secret's variable set, as the
  gate does, and the app reads it there. A screen whose text holds a secret is
  refused, so a secret never reaches the screen.
<!-- for: kinds -->
  The screen check starts the web and PC apps with each secret's variable set,
  as the gate does. On the emulator and the owner's phone the Android app gets
  each secret in a file instead: `oneshot-secrets.json` under
  `Context.getFilesDir()`, a JSON object by each secret's variable name, written
  before the app starts and removed after; its debug build and instrumented
  tests read a secret there, never from the APK. A screen whose text holds a
  secret is refused, so a secret never reaches the screen.
<!-- for: all -->
- Commit everything and leave nothing uncommitted, then end with the
  `done-report`. No `test-cleanup` block is needed in this stage.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
<!-- for: android -->
- Do not start an emulator or address a device.
<!-- for: desktop -->
- Do not start the program or open a window.
<!-- for: kinds -->
- Do not start an emulator, address a device or open a window.
<!-- for: all -->
- Local builds and tests use the gate command's package selection, features and
  profile so they reuse its dependencies. Never
  clean the build cache (`cargo clean`, deleting `target`, `gradle clean`):
  a warm cache rebuilds only the modules a fix changed (on Windows the server bounds Cargo's incremental cache).
<!-- for: webapp -->

When `.omm/` is present, treat the `.omm` header (including `.omm/pipeline/`
when shown) as a map verified against the code; open only subtree nodes tied to
the active slice on demand.
