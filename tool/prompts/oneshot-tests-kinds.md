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

{tools}
## What to write

One test for each planned test below, named exactly its `test_name`, at the
top level of its file or class: not nested inside a group or `describe` whose
name the report would put in front of it. Each test checks its `then` against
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
The one stand-in a test may use is for the platform a kind's thin platform module wraps: the module's contract is
tested on this PC against it, and that kind's own device or screen stage checks the real one. Never print a secret's
value, and never write it into a file, a test name or a message.

```json
{tests}
```

## What to return

End the turn with one fenced block:

```oneshot-runner
{"command": "…{report}…", "contract": ["…"], "config": ["…"], "root": ""}
```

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
- `root`: the folder, from the repository root, that the report's relative
  `file` paths start from. Leave it `""` when they start at the root.
- `contract`: every file that holds a planned test, or code a planned test
  runs from its own test code (a shared helper, a platform stand-in, a base class).
- `config`: the files that only configure the test runner. Keep the runner's
  configuration out of the core's build file where the tool allows it, since
  the build will still change that file.

## Before handing off

List existing files only. Include every changed file naming a planned test in
`contract`. The server runs `command` once.
Report each planned case with a unique file, class and name. Skip only
approved measurement-only cases in this run, even on revisions. Run every
other case in the workspace. Initially each workspace case must fail or
error. On a design revision it may already pass.
The build must pass `command` with those cases and files frozen.

## In this turn

- Write no `done-report` and no `test-cleanup` block. Committing is optional;
  the server commits what you leave.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
- Running the tests in this repository is fine. Do not start an emulator,
  address a device or open a window.
