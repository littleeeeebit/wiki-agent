This turn builds the frontend the person approved, on the backend that is
built and reviewed.

Account for every approved outcome. Keeping a provider safeguard or offering a
fallback cannot establish completion of a different requirement. Report unmet
items and concrete blockers explicitly and escalate before claiming success.
For an owner-requested external skill, consult its documentation as a reference
inside the worktree if permitted. Respect protected paths and report any limit.

The design is committed in this worktree: `docs/design/frontend.md`, with the
mock pages under `docs/design/mock/` and their screenshots under
`docs/design/shots/`. The approved screens, states, type scale, spacing,
chosen palette, features and the owner's frequency map:

```json
{design}
```

The environment profile: `{profile}`.

The backend's contract tests were committed at `{tests_head}` and are
pinned; these files may not change at all:

{contract}

## Conventions the server relies on

- The frontend follows the stack's `frontend` and `styling`, laid out
  wherever that stack puts it. Each screen opens at its own route as a
  path: the screen `/months` is served at `/months`, on a fresh load as well
  as by a link, and no screen route meets an API path.
- The app serves the built screens and the API on one port. It reads the port
  from the environment variable `PORT` and keeps all its data under the folder
  in `APP_DATA_DIR`, creating what it needs there; the backend's contract
  tests keep passing.
- Every control for a feature carries `data-feature="<feature id>"`. Each
  screen shows its states: empty, loading (while the API has not answered),
  error (the API answered 500) and full.
- `e2e/seed.json` lists the API calls that fill the app the way a person
  would, `[{"method": "POST", "path": "/…", "body": {…}}]`; each must succeed
  on an empty data folder.

## The adapter

During this turn you may write `.wiki/adapter.toml`, and only during it.
Fill `live_cmd` with one command that, run from the repository root, builds
the screens if needed and starts the app (it reads `PORT` itself). Extend
`gate_cmd` so it also runs the frontend's tests and build: it starts with
`{gate}` unchanged, and the frontend's commands follow, each after ` && `:
plain commands with no `;`, `|`, `#`, backtick, `$(`, brackets, braces, lone
`&` or new line, none starting with a shell's own word such as `exit` or
`exec`. Put anything more involved in a project script. Commit the adapter with the rest.

## When this turn ends

The server checks, in order:

1. The `done-report` covers every item of the spec's `done` (one per screen),
   each passing.
2. Every pinned file is unchanged since `{tests_head}`.
3. The adapter's `gate_cmd` starts with `{gate}` and adds only ` && `
   commands, and `live_cmd` is filled.
4. The adapter's gate passes on a clean, committed HEAD, and every planned
   backend test passes by node id.
5. The server starts the app with `live_cmd` on a fresh data folder and again
   after `e2e/seed.json`, and shoots every screen at {viewports} in each
   state. A console or page error, a placement the owner's map forbids, a
   feature that never appears, or a `sometimes` feature not one click from
   the first screen is refused; a horizontal overflow is recorded.

A refusal comes back with the reason, at most three times in all.

## In this turn

- Commit everything and leave nothing uncommitted, then end with the
  `done-report`.
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
- Visible text follows the profile's `ui_language`; Korean text is written
  directly in Korean, never translated from English.
- Build and test with the gate command's own package selection, features and profile
  each time: every other flag set builds its own copy of the dependencies, and
  the next build starts from that copy instead of what was just built. Never
  clean the build cache (`cargo clean`, deleting `target`, `gradle clean`):
  a warm cache rebuilds only the modules a fix changed (on Windows the server bounds Cargo's incremental cache).

When the measurement plan declares dev_ui, retain the developer workbench as a separate
dev-debug feature (class rarely, sole inventory entry dev-debug). Place it under
설정 / 고급 > 개발자 디버그 and mention settings in the screen purpose. Never place it on S1
or the primary screen. At packaging embed only ONESHOT_DEV_LOCK_HASH. Before mounting any
release debug view or serving its data, verify the owner's UTF-8 PIN against
pbkdf2_sha256$600000$base64-salt$base64-digest using PBKDF2-HMAC-SHA256, 32 bytes and
constant-time comparison. Release builds must fail closed without the verifier. Never
log or persist the PIN. Only non-release builds with ONESHOT_DEV_UI=1 and no release
hash can open it directly. Test successful unlock, wrong PIN and blocked direct navigation.
