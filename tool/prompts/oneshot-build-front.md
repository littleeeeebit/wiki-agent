<!-- for: webapp -->
This turn builds the frontend the person approved, on the backend that is
built and reviewed.
<!-- for: android -->
This turn builds the Android app's screens the person approved, on the core
that is built and reviewed.
<!-- for: desktop -->
This turn builds the Windows program's screens the person approved, on the
core that is built and reviewed.
<!-- for: kinds -->
This turn builds the screens the person approved for each kind they picked,
{kinds}, on the one core that is built and reviewed.
<!-- for: all -->

Account for every approved outcome. Keeping a provider safeguard or offering a
fallback cannot establish completion of a different requirement. Report unmet
items and concrete blockers explicitly and escalate before claiming success.
For an owner-requested external skill, consult its documentation as a reference
inside the worktree if permitted. Respect protected paths and report any limit.

Keep loading or live progress visible while a slow call runs. Never
turn a latency SLA into a short request timeout with `AbortSignal.timeout`,
`fetch`, IPC, Tauri or an Android `ViewModel` unless the owner explicitly
requires a cutoff. For latest-wins input, cancel the previous
`AbortController` or coroutine `Job` when a new request supersedes it.
Record full `elapsed_ms` on completion and check sequence and freshness
before displaying results. Discard stale output.

## Consumer craft & motion

- Lead with the core task or open-ended input. Keep examples, presets and
  quick fills quiet and optional so newcomers never see them as the only choices.
  Give each intent one home. Merge competing controls even when labels differ.
- Improve the reference while preserving approved capabilities and decisions.
  Frame the focus with scale, tonal warmth, alignment and intentional negative
  space. Rebalance accidental voids. Carry the brand title, shell, header
  rhythm and type across sibling screens on each platform.
- Declare elevation once. Use tonal layers, a soft offset shadow or a hairline.
  Avoid nested cards. Never stack a 1dp/1px border under a shadow or draw the
  same wireframe box around every chip, input, button and row.
- Pair editorial display titles with a clean UI sans. Establish hierarchy with
  size, weight and muted opacity together. Align counts and check label fit.
- Draw purposeful vector icons and domain-specific empty states with a clear
  next action. Avoid emoji icons and blank grey placeholders. Use real imagery
  or typeset each item's title and creator or state with distinctive details.
  Never recycle generic clipart stamps across book covers or thumbnails.
- Use Apple/Emil motion. On pointer-down press to scale 0.97 in 100–160ms.
  Use critically damped springs (damping=1.0, ~0.8 only for momentum swipes)
  and interruptible velocity handoff for drags, cards and sheets. Keep hover
  feedback responsive. Use directional gradient shimmer for layout-matched
  skeletons, never flat opacity blinking. Show step progress for real work.
  Respect reduced motion and settle deterministically for look captures.
- Use natural consumer language. Keep backend pipeline jargon and raw module
  or API IDs out of visible copy.
- Use density-independent sizing (dp/sp for native touch layouts, logical units
  on desktop). Account for system bars and window insets. Keep 48dp touch
  targets reachable and footers visible at every supported DPI.

<!-- for: webapp -->
The design is committed in this worktree: `docs/design/frontend.md`, with the
mock pages under `docs/design/mock/` and their screenshots under
`docs/design/shots/`. The approved screens, states, type scale, spacing,
chosen palette, features and the owner's frequency map:
<!-- for: android desktop -->
The design is committed in this worktree: `docs/design/screens.md`, with the
mock sources under `docs/design/mock/` and their pictures under
`docs/design/shots/`. The approved screens, states, type scale, spacing,
chosen palette, features and the owner's frequency map:
<!-- for: kinds -->
The design is committed in this worktree: `docs/design/screens.md`, grouped by
kind, with adopted HTML mockups under `docs/design/mock/` (legacy previews
use `docs/design/mock/<kind>/`) and pictures under `docs/design/shots/`.
The chosen palette, type scale and
spacing, which every kind shares, then each kind's approved screens, states,
features and the owner's frequency map for those features:
<!-- for: all -->

```json
{design}
```

<!-- for: webapp kinds -->
The environment profile: `{profile}`.
<!-- for: webapp -->

The backend's contract tests were committed at `{tests_head}` and are
pinned; these files may not change at all:
<!-- for: android -->
The environment profile: `{profile}`. The reference phone is {device}.
<!-- for: desktop -->
The environment profile: `{profile}`. The look sets the program's main window
to {window} physical pixels, its frame included.
<!-- for: kinds -->
<!-- kind:webapp -->
The web screens are shot at {viewports}.
<!-- /kind -->
<!-- kind:android -->
The reference phone is {device}.
<!-- /kind -->
<!-- kind:desktop -->
The look sets the PC app's main window to {window} physical pixels, its
frame included.
<!-- /kind -->
<!-- for: android desktop kinds -->

The core's contract tests were committed at `{tests_head}` and are pinned
with the test runner's configuration; these files may not change at all:
<!-- for: all -->

{contract}
<!-- for: kinds -->
<!-- kind:android -->
<!-- for: all -->

<!-- for: android kinds -->
The Android toolchain is under the application's folder. Every command you run
for this project sets these variables first, as the server's runs do:

{toolchain}
<!-- for: desktop -->
{tools}
<!-- for: android desktop -->

<!-- for: webapp android desktop -->
## Conventions the server relies on

<!-- for: webapp -->
- The frontend follows the stack's `frontend` and `styling`, laid out
  wherever that stack puts it. Each screen opens at its own route as a
  path: the screen `/months` is served at `/months`, on a fresh load as well
  as by a link, and no screen route meets an API path.
- The app serves the built screens and the API on one port. It reads the port
  from the environment variable `PORT` and keeps all its data under the folder
  in `APP_DATA_DIR`, creating what it needs there; the backend's contract
  tests keep passing.
<!-- for: kinds -->
<!-- /kind -->
<!-- kind:desktop -->

{tools}
With a PC app among the kinds, this rule holds for every command of
`gate_cmd`: the core's, each kind's tests and each kind's build.
<!-- /kind -->
<!-- kind:webapp -->

## The web app

The web app follows the stack's `webapp.backend`, `webapp.frontend` and
`webapp.styling`, on the core.

- Each web screen opens at its own route as a path: the screen `/months` is
  served at `/months`, on a fresh load as well as by a link, and no screen
  route meets an API path.
- The app serves the built screens and the API on one port. It reads the port
  from the environment variable `PORT` and keeps all its data under the folder
  in `APP_DATA_DIR`, creating what it needs there; the core's contract tests
  keep passing.
<!-- for: webapp kinds -->
- Every control for a feature carries `data-feature="<feature id>"`. Each
  screen shows its states: empty, loading (while the API has not answered),
  error (the API answered 500) and full.
- `e2e/seed.json` lists the API calls that fill the app the way a person
  would, `[{"method": "POST", "path": "/…", "body": {…}}]`; each must succeed
  on an empty data folder.
<!-- for: webapp -->

## The adapter
<!-- for: android -->
The server installs the debug APK on an emulator it owns, at the reference
phone's size, and drives it with `adb` and UI Automator. It grants the app only
these permissions, the ones the approved requirements state: {permissions}.

- The screens follow the stack's `ui`. Each screen shows where its `surface`
  says: `screen` in the app's own activity, `overlay` drawn over another app,
  `notification` posted to the shade.
<!-- for: kinds -->
<!-- /kind -->
<!-- kind:android -->

## The Android app

The Android app follows the stack's `android.ui` and `android.build`, on the
core. The server installs the debug APK on an emulator it owns, at the
reference phone's size, and drives it with `adb` and UI Automator. It grants
the app only these permissions, the ones the approved Android requirements
state: {permissions}.

- Each screen shows where its `surface` says: `screen` in the app's own
  activity, `overlay` drawn over another app, `notification` posted to the
  shade.
<!-- for: android kinds -->
- The debug build opens a screen in a state when its launch activity is
  started with two string extras: `oneshot.screen` (a screen id such as `S2`)
  and `oneshot.state` (`empty`, `full`, `loading` or `error`). `full` shows the
  app filled with the debug build's own sample data, `empty` with none,
  `loading` as it stays while the work has not finished, and `error` as it
  shows a failed load. An `overlay` screen starts drawing its overlay and may
  leave its activity; a `notification` screen posts its notification. A
  release build ignores both extras.
- Every control for a feature is exported to the native hierarchy as
  `feature:<feature id>`: in Compose `Modifier.testTag("feature:<id>")` with
  `Modifier.semantics { testTagsAsResourceId = true }` on the hierarchy that
  holds it, in Flutter `Semantics(identifier: "feature:<id>")`. A
  notification's views carry it as their content description in the debug
  build. A `never` feature has no control anywhere, in any state.
<!-- for: android -->
- Each core scenario has an instrumented test named `scenario_<id>_…` (for
  `R3`, `scenario_R3_marksTheRegionTranslated`; `R30`'s never counts for
  `R3`), driving the app through UI Automator or the stack's test runner on
  the device. The run must finish: an aborted or crashed instrumentation fails
  every scenario.

{scenarios}

- Each check the backend review left for the phone has an instrumented test
  named `owed_<id>_…` (for `O1`, `owed_O1_overlayClearsTheStatusBar`) that
  drives the app on the device and asserts that check's postcondition. A
  missing or failing one sends the build back, as a scenario's does.
<!-- for: kinds -->
- Each Android core scenario has an instrumented test named `scenario_<id>_…`
  (for `R3`, `scenario_R3_marksTheRegionTranslated`; `R30`'s never counts for
  `R3`), driving the app on the device. The run must finish: an aborted or
  crashed instrumentation fails every scenario.

{scenarios}

- Each check the backend review left for the phone has an instrumented test
  named `owed_<id>_…` (for `O1`, `owed_O1_overlayClearsTheStatusBar`) that
  drives the app on the device and asserts that check's postcondition.
<!-- for: android kinds -->

{owed}

- The debug build's application id ends with `{suffix}`: in Gradle,
  `applicationIdSuffix = "{suffix}"` on the debug build type, the fixture
  viewer's too, and the instrumented tests' package follows the app's. Before
  R3 the run installs these exact APKs on the owner's phone, so no id may
  name an app already there.
<!-- for: android -->
- Does this app read another app's screen: {fixture}. When it does, the
  project builds a fixture viewer from its own test sources: a second app,
  with its own package id, that shows known pages (vertical-scroll chapters,
  swipe-paged chapters, and pages with sound-effect lettering), so the
  scenarios run against content whose correct answer is known.

## The adapter and the device block
<!-- for: desktop -->
<!-- shared:conventions -->
The server copies the program the gate builds out of this worktree and starts
the copy unpackaged, without elevation. Automated looks and build checks use
a private desktop. Automatic and owner episodes use the owner's desktop.
The server's own launches are muted only when the
owner's setting says so. The program never looks for the desktop it is on and
never mutes itself. It reads the program's controls through UI Automation and
acts only through automation patterns, never synthetic input.

- The screens follow the stack's `ui`. Each screen shows where its `surface`
  says: `window` is a window of the program's own, `dialog` is a dialog over
  one of them, `floating` is a window kept over another program's, and `tray`
  is the menu or flyout of its icon in the notification area.
- The debug build opens a screen in a state when it starts with two
  environment variables: `ONESHOT_SCREEN` (a screen id such as `S2`) and
  `ONESHOT_STATE` (`empty`, `full`, `loading` or `error`). `full` shows the
  program filled with the debug build's own sample data, `empty` with none,
  `loading` as it stays while the work has not finished, and `error` as it
  shows a failed load. A `window` screen is the program's main window. A
  `dialog`, `floating` or `tray` screen opens its dialog, its floating
  window, or its menu or flyout over a plain main window of the program's
  own, and that window is owned by the main window (its Win32 owner, such as
  WPF's `Owner`, set once the main window is shown, or a Tauri window's
  `parent`), so the look sizes the main window and shoots both. At startup
  the program shows one main window and no other window it does not own, and
  the main window owns one window at most. While either variable is set,
  lists, grids and trees are not virtualized (WPF's
  `VirtualizingPanel.IsVirtualizing="False"`, and a `DataGrid`'s
  `EnableRowVirtualization="False"`), so the look reads every item a list or
  an expanded branch holds. A release build ignores both variables.
- Every control for a feature has the `AutomationId` `feature:<feature id>`:
  in a web view, the element's `id`; in XAML,
  `AutomationProperties.AutomationId`. A `never` feature has no control
  anywhere, in any state.
- The main window takes the size the look sets, and the content follows it.
- The program keeps all its data under the folder the look names, writes
  nothing into its own folder, and never hands off to another instance: a second start opens its own window, and no
  session-wide lock or the owner's running copy keeps it from starting. The
  look also points `APPDATA`, `LOCALAPPDATA`, `TEMP` and `TMP` there; a web
  view stack reads its own setting as well, such as
  `WEBVIEW2_USER_DATA_FOLDER` for WebView2 or `--user-data-dir` for Electron.
<!-- /shared -->

## The adapter and the desktop block
<!-- for: kinds -->
- Does this app read another app's screen: {fixture}. When it does, the
  project builds a fixture viewer from its own test sources: a second app,
  with its own package id, that shows known pages, so the scenarios run
  against content whose correct answer is known.
<!-- /kind -->
<!-- kind:desktop -->

## The PC app

The PC app follows the stack's `desktop.ui`, on the core.

{desktop_conventions}
<!-- /kind -->

## The adapter and the blocks
<!-- for: all -->

During this turn you may write `.wiki/adapter.toml`, and only during it.
<!-- for: webapp -->
Fill `live_cmd` with one command that, run from the repository root, builds
the screens if needed and starts the app (it reads `PORT` itself). Extend
`gate_cmd` so it also runs the frontend's tests and build: it starts with
`{gate}` unchanged, and the frontend's commands follow, each after ` && `:
plain commands with no `;`, `|`, `#`, backtick, `$(`, brackets, braces, lone
`&` or new line, none starting with a shell's own word such as `exit` or
`exec`. Put anything more involved in a project script. Commit the adapter with the rest.
<!-- for: android -->
Extend `gate_cmd` so it also builds the instrumented test APK, and the
fixture viewer when there is one: it starts with `{gate}` unchanged, and the
new commands follow, each after ` && `: plain commands with no `;`, `|`, `#`,
backtick, `$(`, brackets, braces, lone `&` or new line, none starting with a
shell's own word such as `exit` or `exec`. For Gradle, add `--no-daemon`.
Commit the adapter with the rest.

End the turn with exactly one fenced block whose info string is
`oneshot-device`, holding JSON:

```oneshot-device
{"apk": "app/build/outputs/apk/debug/app-debug.apk", "package": "com.example.app{suffix}", "activity": "com.example.app.MainActivity",
 "tests": {"apk": "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk", "runner": "com.example.app{suffix}.test/androidx.test.runner.AndroidJUnitRunner"},
 "fixture": {"apk": "fixture/build/outputs/apk/debug/fixture-debug.apk", "package": "com.example.app.fixture{suffix}"}}
```
<!-- for: kinds -->
<!-- kind:webapp -->
Fill `live_cmd` with one command that, run from the repository root, builds
the web screens if needed and starts the web app (it reads `PORT` itself).
<!-- /kind -->

Extend `gate_cmd` so it also runs each kind's tests and build:

<!-- kind:webapp -->
- the web app's tests and build;
<!-- /kind -->
<!-- kind:android -->
- the Android app's debug APK, its instrumented test APK and the fixture
  viewer when there is one;
<!-- /kind -->
<!-- kind:desktop -->
- the PC app's debug program, built into a folder of its own;
<!-- /kind -->

It starts with `{gate}` unchanged, and the new commands follow, each after
` && `: plain commands with no `;`, `|`, `#`, backtick, `$(`, brackets,
braces, lone `&` or new line, none starting with a shell's own word such as
`exit` or `exec`. For Gradle, add `--no-daemon`. Put anything more involved
in a project script. Commit the adapter with the rest.
<!-- kind:android -->

The turn ends with one fenced block whose info string is `oneshot-device`,
holding JSON:

```oneshot-device
{"apk": "android/app/build/outputs/apk/debug/app-debug.apk", "package": "com.example.app{suffix}", "activity": "com.example.app.MainActivity",
 "tests": {"apk": "android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk", "runner": "com.example.app{suffix}.test/androidx.test.runner.AndroidJUnitRunner"},
 "fixture": {"apk": "android/fixture/build/outputs/apk/debug/fixture-debug.apk", "package": "com.example.app.fixture{suffix}"}}
```
<!-- for: android kinds -->

Paths are relative to the repository root and are what `gate_cmd` builds.
<!-- for: android -->
`activity` is the full class name: the suffix changes the package, not the
classes.
Leave `fixture` out when the app reads no other app's screen.
<!-- for: desktop -->
Extend `gate_cmd` so it also builds the debug program into a folder of its
own: it starts with `{gate}` unchanged, and the new commands follow, each
after ` && `: plain commands with no `;`, `|`, `#`, backtick, `$(`, brackets,
braces, lone `&` or new line, none starting with a shell's own word such as
`exit` or `exec`. Each command starts one of the host programs listed above,
or a file inside the worktree. Put anything more involved in a project
script. Commit the adapter with the rest.

End the turn with exactly one fenced block whose info string is
`oneshot-desktop`, holding JSON:

<!-- shared:block -->
```oneshot-desktop
{"run": {"folder": "dist-pc", "program": "app.exe", "args": [], "cwd": ".",
         "env": {"WEBVIEW2_USER_DATA_FOLDER": "{data}/webview", "APP_DATA_DIR": "{data}"}},
 "installer": "src-tauri/target/release/bundle/nsis/app-setup.exe",
 "checks": {"O1": {"screen": "S1", "state": "full", "steps": [
   {"name": "open", "action": "invoke", "id": "feature:translate", "expect": {"id": "translate-status"}},
   {"name": "on", "action": "toggle", "id": "translate-on", "expect": {"id": "translate-on", "toggle": "On"}}]}}}
```

- `run.folder` is the folder `gate_cmd` builds that holds everything the
  program loads from the build, its libraries and its resources, and nothing
  else: at most 5000 files and 1 GB, with no link inside it. Gather a
  stack's debug output there when its own build folder holds more.
- `run.program` is the debug `.exe` inside that folder, a real Windows
  program; `run.cwd` is its working directory, `.` or a folder inside it;
  `run.args` and `run.env` are its arguments and the environment it adds.
- `{data}` is the data folder the look gives each start. At least one
  argument or variable names it.
- Each argument or variable is one of two things, and the server refuses any
  other before the gate runs:
  - a whole remote URL (`http`, `https`, `ws`, `wss`) with a host, an
    optional `name=` before it and no `,`, `;` or `\` in it;
  - a value made only of letters, digits, spaces and `_-.,;=:+/`, naming
    the copy by a path relative to `run.cwd` written with `/`, or `{data}`.
    It holds no drive (`C:`), `:` followed by anything but a space (`file:`,
    `shell:`), path from a root (`/Users/...`), `//`, `..`, or Windows
    device name such as `NUL`. With no `%`, `\`,
    `$`, `~`, `@`, `#`, `?`, quote or brace, nothing in it expands,
    escapes, decodes or names a response file. `RUST_LOG` alone may name a
    module with `::`, such as `tauri=debug,myapp::ipc=trace`.
- `{data}` counts only in such a local value, never inside a URL. A variable
  that holds several switches, such as
  `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`, is one value: a URL switch cannot
  share it with another switch, so pass a URL switch alone or by `run.args`.
- Each variable name appears once whatever its case; it replaces any
  inherited spelling of the same name. `APPDATA`, `LOCALAPPDATA`, `TEMP`
  and `TMP` are the look's own and are never set here.
- `installer` is the file a release build packages for S8 to attach. The
  final gate builds it, not this turn's `gate_cmd`; this turn only names it,
  and it is never the program `run` starts.
- `checks` scripts, by its id, each check the backend review left for the
  look of the PC app or for the owner's desktop round, and nothing else;
  `{}` when there is none:

{desktop_owed}

  Each starts the debug build on its `screen` in its `state`, as the
  conventions say, and the look performs its `steps` in order, at most 20,
  through UI Automation patterns. A step has a `name` (letters, digits, `-`
  and `_`, unique in the check) and an `action`: `invoke`, `set_value` with
  its `value`, `toggle`, `select`, `expand`, `collapse` or
  `scroll_into_view`. Its `id` is the control's `AutomationId`, in the main
  window, or with `"in": "owned"` in the one window the main window owns.
  Its `expect` is the element the step leaves, by its `id`, with its
  `name`, `value` or `toggle` (`On`, `Off`, `Indeterminate`) as UI Automation
  reads them, in the main window, or with `"in": "owned"` in the one window
  the main window owns; the id names one element there. The last step is
  the check's `act` with the check's `expect` above, exactly as written;
  the steps before it lead there, and the look fails the check when its
  `expect` already holds before the last step. A value is at most 1000
  UTF-16 characters. A check marked for the owner's desktop round ends on
  its `act`, with an `expect` of your own that reads a name, value or
  toggle as any last step's does; the round runs it on the owner's
  desktop beside the server's fixture, a window titled `oneshot-fixture`
  showing a page of English words no one knows beforehand, and reads what
  its `observe` names. A `report` passes only when it holds that page as
  it reads, its words in the order shown. The fixture carries colour
  marks along its edges, 8 pixels deep; an overlay that covers them leaves
  a `composition` check pending.

`run.folder` and `installer` are relative to the repository root;
`run.program` and `run.cwd` are relative to `run.folder`. Every path uses
`/`, with no `.` or `..` part, no part ending in `.`, and no Windows device
name such as `NUL` or `COM1`.
<!-- /shared -->
<!-- for: kinds -->
`activity` is the full class name: the suffix changes the package, not the
classes. Leave `fixture` out when the app reads no other app's screen.
<!-- /kind -->
<!-- kind:desktop -->

The turn ends with one fenced block whose info string is `oneshot-desktop`,
holding JSON:

{desktop_block}
<!-- /kind -->
<!-- for: all -->

## When this turn ends

The server checks, in order:

<!-- for: webapp android desktop -->
1. The `done-report` covers every item of the spec's `done` (one per screen),
   each passing.
<!-- for: kinds -->
1. The `done-report` covers every item of the spec's `done` (one per screen
   of every kind), each passing.
<!-- for: all -->
2. Every pinned file is unchanged since `{tests_head}`.
3. The adapter's `gate_cmd` starts with `{gate}` and adds only ` && `
<!-- for: webapp -->
   commands, and `live_cmd` is filled.
4. The adapter's gate passes on a clean, committed HEAD, and every planned
   backend test passes by node id.
5. The server starts the app with `live_cmd` on a fresh data folder and again
   after `e2e/seed.json`, and shoots every screen at {viewports} in each
   state. A console or page error, a placement the owner's map forbids, a
   feature that never appears, or a `sometimes` feature not one click from
   the first screen is refused; a horizontal overflow is recorded.
<!-- for: android -->
   commands, and the `oneshot-device` block names each APK.
4. The adapter's gate passes on a clean, committed HEAD, every pinned core
   test passes by its class and name, and each APK the block names is there.
5. The server boots its own emulator, installs the APKs, and opens every
   screen in each state, shooting it and reading its hierarchy. A crash or
   ANR, a view past the screen's edge, a touch target under 48 dp, a control
   with no label, text without contrast, a placement the owner's map forbids,
   a feature whose `feature:<id>` never appears, a `never` feature with a
   control, or a `sometimes` feature not one tap from the first screen is
   refused. Then it runs the instrumented tests; a failed or missing scenario
   test is refused too.
<!-- for: desktop -->
   commands, each starting a listed host program or a worktree file, and the
   `oneshot-desktop` block has the shape above.
4. The adapter's gate passes on a clean, committed HEAD, every pinned core
   test passes by its class and name, and `run.folder` and `run.program` are
   there.
5. <!-- shared:freeze -->The server copies `run.folder` into a folder the run owns and checks the
   copy: a program Windows does not start as a 32- or 64-bit process (a
   library is not one), a packaged layout such as an MSIX folder around the
   program, or a manifest, embedded or beside the program, that asks for
   elevation is refused. `run.folder` is copied only under the name it is
   declared by, its case as stored on disk. The server then records every
   copied file's digest with the launch settings and names the build by
   them. A change to any file or setting is a new build.<!-- /shared -->
6. <!-- shared:look -->The server starts the frozen copy on a private desktop
   once for each screen and state, as the conventions above describe, and
   shoots and reads its windows. It refuses: a program that does not start,
   that shows no main window or more than one at startup, or that changes a
   file of its own copy, a screen's window missing or not one, a main window
   that does not take the size the look sets, a window not drawn or its
   controls not read, a control with no name, one outside its window or under
   24×24 physical pixels, a placement the owner's map forbids, a feature
   whose `feature:<id>` never appears, a `never` feature with a control, a
   virtualized list where absence must be read, a `sometimes` feature not
   one invocation from the first screen, and a `checks` scenario that fails
   or whose postcondition is not read. A look whose program or desktop the
   server cannot prove it ended and cleaned up stops the stage.<!-- /shared -->
<!-- for: kinds -->
   commands, at least one for each kind; {checked_blocks}.
4. The adapter's gate passes on a clean, committed HEAD and every planned
   core test passes.
<!-- kind:android -->
   Each APK the `oneshot-device` block names is there.
<!-- /kind -->
<!-- kind:desktop -->
   The PC app's `run.folder` and `run.program` are there.
   {desktop_freeze}
<!-- /kind -->
5. Each kind's screens are then checked in the order the owner picked the
   kinds, each against only the features that apply to it.
<!-- kind:webapp -->
   - The web app: the server starts it with `live_cmd` on a fresh data folder
     and again after `e2e/seed.json`, and shoots every web screen at
     {viewports} in each state. A console or page error, a placement the
     owner's map forbids, a feature that never appears, or a `sometimes`
     feature not one click from the first screen is refused.
<!-- /kind -->
<!-- kind:android -->
   - The Android app: the server boots its own emulator, installs the APKs,
     and opens every Android screen in each state, shooting it and reading its
     hierarchy. A crash or ANR, a view past the screen's edge, a touch target
     under 48 dp, a control with no label, text without contrast, a placement
     the owner's map forbids, a feature whose `feature:<id>` never appears, a
     `never` feature with a control, a `sometimes` feature not one tap from the
     first screen, or a failed or missing scenario or owed test is refused.
<!-- /kind -->
<!-- kind:desktop -->
   - The PC app: {desktop_look}
<!-- /kind -->

   A kind that fails sends its findings back here, and on the next HEAD every
   kind is checked again from the first.
<!-- for: all -->

A refusal comes back with the reason, at most three times in all.

## In this turn

<!-- for: webapp -->
- Commit everything and leave nothing uncommitted, then end with the
  `done-report`.
<!-- for: android -->
- Commit everything and leave nothing uncommitted, then end with the
  `done-report` and the `oneshot-device` block.
<!-- for: desktop -->
- Commit everything and leave nothing uncommitted, then end with the
  `done-report` and the `oneshot-desktop` block.
<!-- for: kinds -->
- Commit everything and leave nothing uncommitted, then end with the
  `done-report`{end_blocks}.
<!-- for: all -->
- Do not push or open a pull request. Decide within the approved design; ask
  the owner only a decision that is theirs, as the end of this message says.
<!-- for: android -->
- Running the gate command or the host-side tests is fine. Do not start an
  emulator or address a device: the server's emulator is the only one used.
<!-- for: desktop -->
- Running the gate command or the host-side tests is fine. Install nothing,
  and do not start the program yourself: the server starts it, on the owner's
  desktop where they see it.
<!-- for: kinds -->
- Running the gate command or the host-side tests is fine. Install nothing.
<!-- kind:android -->
- Do not start an emulator or address a device: the server's emulator is the
  only one used.
<!-- /kind -->
<!-- kind:desktop -->
- Do not start the PC app yourself: the server starts it, on the owner's
  desktop where they see it, and only there.
<!-- /kind -->
<!-- for: all -->
- Visible text follows the profile's `ui_language`; Korean text is written
  directly in Korean, never translated from English.
- Build and test with the gate command's own package selection, features and profile
  each time: every other flag set builds its own copy of the dependencies, and
  the next build starts from that copy instead of what was just built. Never
  clean the build cache (`cargo clean`, deleting `target`, `gradle clean`):
  a warm cache rebuilds only the modules a fix changed (on Windows the server bounds Cargo's incremental cache).
<!-- for: webapp desktop kinds -->

<!-- dev-ui -->
