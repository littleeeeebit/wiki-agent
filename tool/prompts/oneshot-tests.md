This turn writes the contract tests of a new backend, and nothing else.

The person approved the backend design. It is committed in this worktree:
`docs/design/backend.md` (the sheet they read) and `docs/design/api.yaml`
(the OpenAPI document). Leave backend implementation to the build turn.

The project's environment and stack: `{profile}`. Write the tests in the test
tool that stack uses, and set up what the tool needs to run them: the package
manifest, the environment, the tool's own configuration file.

## What to write

One test for each planned test below, named exactly its `test_name`, at the
top level of its file or class: not nested inside a suite or `describe` whose
name the report would put in front of it. Each test checks its `then` through
the endpoints it depends on, as `api.yaml` describes them. Reach the
application inside each test body, so tests can run before implementation.

Nothing in the tests is a fake, mock, stub or stand-in of anything. A call
that leaves the server is made for real, against the service itself, with what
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
A check that needs a browser belongs to the screen stages, not here. Never print a secret's
value, and never write it into a file, a test name or a message.

```json
{tests}
```

## What to return

End the turn with one fenced block:

```oneshot-runner
{"command": "…{report}…", "contract": ["…"], "config": ["…"], "root": ""}
```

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
- Running the tests in this repository is fine.
