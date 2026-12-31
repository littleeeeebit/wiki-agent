<!-- for: webapp -->
This turn writes the contract tests of a new backend, and nothing else.

The person approved the backend design. It is committed in this worktree:
`docs/design/backend.md` (the sheet they read) and `docs/design/api.yaml`
(the OpenAPI document). Leave backend implementation to the build turn.

The project's environment and stack: `{profile}`. Write the tests in the test
tool that stack uses, and set up what the tool needs to run them: the package
manifest, the environment, the tool's own configuration file.

<!-- for: android -->
This turn writes the contract tests of a new Android app's core, and the
project skeleton they need, and nothing else.
<!-- for: desktop -->
This turn writes the contract tests of a new Windows program's core, and the
project skeleton they need, and nothing else.
<!-- for: android desktop -->

The person approved the core design. It is committed in this worktree:
`docs/design/core.md` (the sheet they read) and `docs/design/core.json` (the
modules and the outside calls). Leave core implementation to the build turn.

<!-- for: android -->
The project's environment and stack: `{profile}`. Set up the project in that
stack: the build files, the wrapper, the app module, and the test runner's
configuration, so that a debug APK can be built once the core exists.

The Android toolchain is under the application's folder. Every command you run
for this project sets these variables first, as the server's runs do:

{toolchain}

<!-- for: desktop -->
The project's environment and stack: `{profile}`. Set up the project in that
stack: the build files, the program's project, and the test runner's
configuration, so that the program can be built once the core exists.

<!-- for: kinds -->
This turn writes the contract tests of the core a new product's kinds share,
and the project skeleton they need, and nothing else.

The person picked several kinds (a web app, an Android app, a Windows
program), and one repository holds them all. The person approved the core
design. It is committed in this worktree: `docs/design/core.md` (the sheet
they read) and `docs/design/core.json` (the modules, the outside calls and,
when a web app is among the kinds, its server's endpoints, also in
`docs/design/api.yaml`). Leave core implementation, screens and packaging to later
build turns.

The project's environment and stack: `{profile}`. Set up the project in that
stack: the workspace or build files for the shared core and the test runner's
configuration. Lay it out so each kind's own part can be added beside the
core later, as the stack's `<kind>.<part>` choices say.

<!-- for: desktop kinds -->
{tools}
<!-- for: all -->
## Outcome Assertion over Implementation Pin

Preserve every approved invariant. Assert observable results, shape and normalization, latency and accuracy thresholds,
real execution, and required runtime properties such as INT8 graph nodes, CPUExecutionProvider and
enable_cpu_mem_arena=False. Use the actual service and model. Realization details listed in realization_flexible
may change only within those limits. Resolve model files from ONESHOT_RUNTIME_PATHS[need_id] after parsing
the environment variable as JSON. Never depend on private attributes such as session._model_path, a guessed
filename or a transient cache location. Check an exact filename only if the approved design explicitly requires it.
A new artifact pin in setup-manifest.json should leave the outcome assertions unchanged.

Measure the real service through completion and assert `elapsed_ms <= target`.
Never weaken the approved latency SLA or pin it as a client request timeout
(`timeout=`) on the happy path. A slow completion must report its full duration
and fail the assertion. Test an explicitly requested cutoff and fallback separately.

## What to write

One test for each planned test below, named exactly its `test_name`, at the
<!-- for: webapp -->
top level of its file or class: not nested inside a suite or `describe` whose
name the report would put in front of it. Each test checks its `then` through
the endpoints it depends on, as `api.yaml` describes them. Reach the
application inside each test body, so tests can run before implementation.

Nothing in the tests is a fake, mock, stub or stand-in of anything. A call
that leaves the server is made for real, against the service itself, with what
the following dependencies provide:
<!-- for: android desktop kinds -->
top level of its file or class: not nested inside a group or `describe` whose
name the report would put in front of it. Each test checks its `then` against
<!-- for: android desktop -->
the contracts of the modules it depends on, as `core.json` describes them.
<!-- for: android -->
The tests run on this PC in the stack's own host-side runner, with no
emulator and no device: Gradle's JVM unit tests for Kotlin, `flutter test`
for Flutter, `cargo test` for a Rust core. Reach the module inside each test
body, so tests can run before implementation.

No outside call in the tests is a fake, mock, stub or stand-in. A call
that leaves the phone is made for real, against the service itself, with what
the following dependencies provide:
<!-- for: desktop -->
The tests run on this PC in the stack's own host-side runner, with no window
of their own and no Windows session: `cargo test` for a Rust core,
`dotnet test` for .NET, `vitest` or `jest` for TypeScript. Reach the module
inside each test body, so tests can run before implementation.

No outside call in the tests is a fake, mock, stub or stand-in. A call
that leaves the computer is made for real, against the service itself, with what
the following dependencies provide:
<!-- for: kinds -->
the contracts of the modules (or endpoints) it depends on, as `core.json`
describes them. The tests run on this PC in the stack's `tests` runner, with
no emulator, no device and no Windows session of their own: `cargo test` for a
Rust core, Gradle's JVM tests for Kotlin Multiplatform, and so on. Reach the
module inside each test body, so tests can run before implementation. A
platform module is tested through the contract the rest of the core relies
on.

No outside call in the tests is a fake, mock, stub or stand-in. A call
that leaves the app is made for real, against the service itself, with what
the following dependencies provide:
<!-- for: all -->

{needs}

Normal happy-path flows must call the real external services without fakes,
mocks, stubs or stand-ins. A local test HTTP server or fault-injection harness
is allowed only to verify explicit failure or edge-handling contracts that
cannot be forced on demand against a live external service (such as HTTP 429
with `Retry-After`, an empty HTTP 200 body, CAPTCHA or auth challenges,
malformed upstream payloads, or timeouts), and must never replace normal
happy-path flows.

A test reads a secret from its environment variable, which the server sets
whenever it runs the tests on this PC. When the variable is absent, as in CI,
the test skips with the need's id in its reason, such as `N1`.
<!-- for: webapp -->
A check that needs a browser belongs to the screen stages, not here. Never print a secret's
value, and never write it into a file, a test name or a message.
<!-- for: android -->
The one stand-in a test may use is for the Android framework a thin platform module wraps: the module's contract is
tested on this PC against it, and the phone round checks the real one. Never print a secret's
value, and never write it into a file, a test name or a message.
<!-- for: desktop -->
The one stand-in a test may use is for the Windows API a thin platform module wraps: the module's contract is
tested on this PC against it, and the stage that runs the app on this PC's screen checks the real one. Never print a secret's
value, and never write it into a file, a test name or a message.
<!-- for: kinds -->
The one stand-in a test may use is for the platform a kind's thin platform module wraps: the module's contract is
tested on this PC against it, and that kind's own device or screen stage checks the real one. Never print a secret's
value, and never write it into a file, a test name or a message.
<!-- for: all -->

```json
{tests}
```

## What to return

End the turn with one fenced block:

<!-- for: webapp desktop kinds -->
```oneshot-runner
{"command": "…{report}…", "contract": ["…"], "config": ["…"], "root": ""}
```

<!-- for: webapp -->
- `command`: run from the repository root, it runs every test and writes a
  JUnit XML report to `{report}`. It is plain commands joined only by
  ` && `: no `;`, `|`, `#`, backtick, `$(`, brackets, braces, lone `&` or new
  line, and no command that starts with a shell's own word such as `exit`,
  `exec`, `eval` or `iex`. The published gate appends more after it. Write `{report}` bare; the server
  puts a quoted path there. Most tools write JUnit with a flag or a reporter,
  some through a small wrapper (Go through `gotestsum`). Where the tool can,
  make each testcase carry its `file` attribute (pytest with
  `-o junit_family=xunit1`, jest-junit with `addFileAttribute`): without it a
  test in another file whose class and name read the same can stand in for
  a planned one.
- `root`: the folder, from the repository root, that the report's relative
  `file` paths start from. Leave it `""` when the tool runs at the root; write
  `web` when `command` runs it with `cd web && …` and it names files from
  there. The server reads every relative `file` from this folder.
- `contract`: every file that holds a planned test, or code a planned test
  runs from its own test code (a shared helper or base class).
- `config`: the files that only configure the test tool (`pytest.ini`,
  `vitest.config.ts` and the like). Keep the tool's configuration out of the
  package manifest, which the build will still change.
<!-- for: android -->
```oneshot-runner
{"command": "…{report}…", "lint": "…", "apk": "…", "contract": ["…"], "config": ["…"], "root": ""}
```

- `command`: run from the repository root, it runs every test and writes one
  JUnit XML report file to `{report}`. Gradle writes one file per class under
  `build/test-results`, so add a small task or script in the project that
  merges them into `{report}`. It is plain commands joined only by ` && `:
  no `;`, `|`, `#`, backtick, `$(`, brackets, braces, lone `&` or new line,
  and no command that starts with a shell's own word such as `exit`, `exec`,
  `eval` or `iex`. The published gate appends more after it. Write `{report}`
  bare; the server puts a quoted path there. Where the tool can, make each
  testcase carry its `file` attribute: without it a test in another file
  whose class and name read the same can stand in for a planned one.
- `lint`: the stack's lint for the app, under the same rules as `command`,
  such as `gradlew.bat lint` or `flutter analyze`.
- `apk`: the command that builds the debug APK, under the same rules, such
  as `gradlew.bat assembleDebug` or `flutter build apk --debug`.
<!-- for: desktop -->
- `command`: run from the repository root, it runs every test and writes one
  JUnit XML report file to `{report}`. It is plain commands joined only by
  ` && `: no `;`, `|`, `#`, backtick, `$(`, brackets, braces, lone `&` or new
  line, and no command that starts with a shell's own word such as `exit`,
  `exec`, `eval` or `iex`. Each command starts with a declared tool or a file
  in this worktree, as above. The published gate appends more after it. Write
  `{report}` bare; the server puts a quoted path there. Where the tool can,
  make each testcase carry its `file` attribute: without it a test in another
  file whose class and name read the same can stand in for a planned one.
<!-- for: kinds -->
- `command`: run from the repository root, it runs every test and writes one
  JUnit XML report file to `{report}`. Where the runner writes one file per
  class, add a small task or script in the project that merges them into
  `{report}`. It is plain commands joined only by ` && `: no `;`, `|`, `#`,
  backtick, `$(`, brackets, braces, lone `&` or new line, and no command that
  starts with a shell's own word such as `exit`, `exec`, `eval` or `iex`. The
  published gate appends more after it. Write `{report}` bare; the server puts
  a quoted path there. Where the tool can, make each testcase carry its
  `file` attribute: without it a test in another file whose class and name
  read the same can stand in for a planned one.
<!-- for: android desktop kinds -->
- `root`: the folder, from the repository root, that the report's relative
  `file` paths start from. Leave it `""` when they start at the root.
- `contract`: every file that holds a planned test, or code a planned test
  runs from its own test code (a shared helper, a platform stand-in, a base class).
<!-- for: android -->
- `config`: the files that only configure the test runner. Keep the runner's
  configuration out of the app's build file where the tool allows it, since
  the build will still change that file.
<!-- for: desktop -->
- `config`: the files that only configure the test runner. Keep the runner's
  configuration out of the program's build file where the tool allows it,
  since the build will still change that file.
<!-- for: kinds -->
- `config`: the files that only configure the test runner. Keep the runner's
  configuration out of the core's build file where the tool allows it, since
  the build will still change that file.
<!-- for: all -->

## Before handing off

List existing files only. Include every changed file naming a planned test in
`contract`. The server runs `command` once.
Report each planned case with a unique file, class and name. Skip only
approved measurement-only cases in this run, even on revisions. Configure
the runner to execute every other workspace case. Initially each workspace
case must fail or error. On a design revision it may already pass.
Use a focused local check to diagnose a change when necessary. Leave the
declared suites to the server, which returns the actual failures.
<!-- for: webapp desktop kinds -->
The build must pass `command` with those cases and files frozen.
<!-- for: android -->
The build must pass `command && lint && apk` with those cases and files frozen.
<!-- for: all -->

## In this turn

- Write no `done-report` and no `test-cleanup` block. Committing is optional;
  the server commits what you leave.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
<!-- for: webapp -->
- Running the tests in this repository is fine.
<!-- for: android -->
- Running the tests in this repository is fine. Do not start an emulator or
  address a device.
<!-- for: desktop -->
- Running the tests in this repository is fine. Do not start the program or
  open a window.
<!-- for: kinds -->
- Running the tests in this repository is fine. Do not start an emulator,
  address a device or open a window.
