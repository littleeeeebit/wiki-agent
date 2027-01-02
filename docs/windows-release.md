# Windows desktop release

This procedure covers the Windows x64 setup build and acceptance. Follow the
[combined release procedure](public-release.md) to prepare and publish both
platforms. The normal development launcher is `tool/app.cmd`.

## Build inputs

Use Windows with Python, Node, Rust, PowerShell 7 and the Visual C++ build tools. Install
`requirements-dev.txt` and run `npm --prefix web ci`. The locked Tauri CLI is a
development dependency. Python 3.14.10's embeddable x64 archive is downloaded
from Python.org and checked against the digest pinned in `tool/build_desktop.py`.
Backend dependencies are vendored as Windows wheels. The runtime's isolated
`._pth` excludes the developer's Python installation and user site packages.

Before staging, [provision the retained Git snapshot](development.md#preparing-evaluation-inputs)
on the build machine. `build_desktop.stage` verifies the six installer
blobs in `tool/eval-inputs.toml` independently of local JSON copies and
the Git index. The payload includes `policy.json` and `relation-policy.json`
under `eval/jev/`, `eval/jev/jev-1.14.0/` and `eval/jev/gemini-decision-2/`.
Missing or divergent snapshot objects fail the build. The installed
application uses these fitted resources in place, with no Git, restoration
step or write access to its resource directory.

The remaining payload includes tracked runtime code, shared rules, skills,
documentation and the built frontend. Personal adapters, `.env`,
`.wiki`, `raw/`, tests and developer environments are excluded. A payload hash
inventory accompanies each build. Build a publishable installer from a clean
commit; `--allow-dirty` exists solely for local development artifacts.

## Update key

Tauri's update key authenticates downloaded releases. It does not buy or supply
a Windows code-signing certificate. Keep the private key outside Git and back
it up securely before distributing any installer: later updates must use the
same key. The compiled installer contains only its public key.

Create an update key once with the locked CLI's `tauri signer generate --ci
--write-keys <ignored-private-key-path>` command. It can print key material;
keep its output local and do not paste it into task logs or issues. Use the
generated `.pub` file as the build's public key. Set `TAURI_SIGNING_PRIVATE_KEY`
to the private-key file path and, for a protected key,
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD` in the build process environment.

Run the `tool/build_desktop.py` Python script with these arguments:

| Argument | Example value | Meaning |
| --- | --- | --- |
| `--version` | `0.1.18` | The release version with matching release notes |
| `--updater-public-key` | `"C:/private/wiki-agent-update.key.pub"` | The generated public-key file; quote paths that contain spaces |
| `--revision` | Full Git commit SHA | Required for a production build |
| `--windows-signing` | `"C:/private/windows-signing.json"` | Optional Authenticode configuration, paired with `--publisher` |
| `--publisher` | Certificate display name | Expected publisher on the application and setup when using Authenticode |

Each version gets a new directory under `raw/desktop/releases/<version>/`.
Add that version's user-facing notes to `docs/windows-releases.json` before
building. Missing or duplicate versions are refused. The generated `latest.json`
includes current and older entries for the separate Updates window. A successful
check explicitly reports a current installation. A newer version enables Download.
Archive an incomplete build before retrying a version that has never been
published. Successful output includes the NSIS `*-setup.exe`, `.exe.sig`,
`latest.json`, the staged payload and `payload-sha256.json`. The setup installs
for the current user and bootstraps WebView2 when needed. App dependencies are
bundled; external agent tools are prepared through onboarding.

The default program directory is `%LOCALAPPDATA%\wiki-agent`; all writable
application data, including fallback fd/jq downloads, belongs to its sibling
`%LOCALAPPDATA%\wiki-agent-data`. Do not select the data directory as a custom
installation directory. Uninstall and update acceptance must use the default
data path, without a `WIKI_DATA_HOME` override that could hide a collision.

The package build uses `raw/desktop/target`, separate from the running source
window's Cargo target. Run its relocated-image check through the
`web/tests/packaged_desktop.py` Python script with these arguments, replacing
`<version>` with the built release version:

| Argument | Value | Meaning |
| --- | --- | --- |
| `--image` | `raw/desktop/releases/<version>` | The completed build directory |
| `--out` | `raw/desktop/acceptance/<version>` | The durable receipt and screenshot directory |

It copies the executable and payload to a temporary path with spaces and Korean
characters, removes developer tools from PATH, uses a disposable Windows user
home with the real default data-folder rule and disposable login
homes, and exercises real backend requests, terminal commands and two windows.
This is development-host evidence, separate from installing and uninstalling
on the owner's isolated Windows environment. `onboarding_browser.py` checks
screen wiring and layout against synthetic responses; it does not install tools
or log in to providers.

## Update discovery and installation

The Windows update feed is
`https://github.com/littleeeeebit/wiki-agent/releases/latest/download/latest.json`.
The manifest's platform key is `windows-x86_64`; its asset URL and signature
must name the exact installer from this build. Keep the update private key
separate from the release assets. Never turn off signature verification to
repair a broken release.

Tauri checks the feed in the installed window. Download rechecks the offered
version and verifies that the updater signature covers both the payload and
that version. Install is a separate click and confirmation after verification.
It reports active turns, loops, answers and terminals across windows before
closing them. The pre-install callback drains the Python backend and terminals.
Downloads and signature failures leave the running app usable. If launching
the installer fails after shutdown, the shell attempts to restore the backend
on the same port. If Windows installation itself fails after process exit,
reopen the app or run a verified setup. Check the installed version and records
after restart before recording success. The app reports an unfinished install
when it reopens below the attempted version. If the program and packaged backend
have different versions, the startup screen directs you to the official release and its installer checksum.

## Required acceptance

The owner chose an owner-run checklist and owner-run live hook probes. Use an
owner-provided disposable Windows environment with no app checkout,
Python, Node, Rust or app build tools. Start with no selected coding agent and
install its prerequisites through onboarding. The owner completes official
interactive login and runs the quota-consuming hook probes. These choices do
not authorize the implementation agent to start metered sessions.

1. Record the setup version, SHA-256, Windows version, clean initial tool state,
   and the disposable user profile. Install and launch from the Start menu.
2. Exercise prerequisite success, failure, cancellation and retry. Verify the
   displayed executable paths and versions after installation, not just exit codes.
3. Select either or both agents and complete each official login. Exercise the
   separate GitHub login. Complete preparation without choosing a project folder,
   then enter a disposable Git repository path with spaces and Korean characters
   in Projects. Capture actual desktop interactions and
   backend requests. Confirm real SessionStart and other supported hook events
   from new Claude and Codex sessions; direct script invocation is separate proof.
4. Open two windows on separate projects, exercise terminals, restart, and close
   one then the last window. Verify project isolation, one-server ownership and
   shutdown of backend and child processes.
5. Produce records, restart and confirm persistence. Import a stopped source
   fixture and compare backup hashes and original bytes; test interrupted import.
6. Upgrade between two installers with version-bound Tauri signatures. Use the
   production Authenticode mode and record any Windows publisher warning or block.
   Test unavailable and interrupted downloads, malformed metadata
   and a wrong signature, then retry and confirm a valid installation. Keep
   test update metadata on an isolated feed.
7. Uninstall through Windows and verify that conversations, task state, settings,
   project `.wiki/` and CLI credentials remain. Reinstall and confirm the records.
8. Reopen Settings in its separate window and add the other agent. Check compact
   controls, category changes with unsaved fields, and saved settings in the main
   window without changing its project. Open Updates separately, explicitly check
   a current version, and inspect changes grouped by version before a newer install.

Keep receipts and screenshots in ignored `raw/desktop/acceptance/`. Record the
exact commit and installer hash with every result. Unit and fixture-browser
checks do not establish this isolated desktop acceptance.

### Isolated HTTPS update feed

For a browser-only hosting procedure, starter files and the ordered failure
cases, follow [Hosting the Windows update test feed](windows-update-test-feed.md).

The owner selected a separate HTTPS feed for update acceptance. Supply both
test-feed options to the [combined release builder](public-release.md) before
building the two test versions. The Windows-only development builder uses
`--update-feed <https-url>` to embed the isolated endpoint and reference the
setup beside that JSON file. It rejects HTTP, credentials, query parameters
and fragments. Production builds keep the GitHub release feed above. Keep
test-feed builds on the isolated test host.

Build two increasing numeric versions from the same candidate commit and with
the same update key. Install the older test build, then place the newer build's
`latest.json` and matching setup on the isolated HTTPS host. Keep the host's
normal trusted certificate checks enabled. The signature is already in the
manifest; retain the `.exe.sig` beside the build for audit. Hosting or changing
remote assets requires the owner's publication authorization.

For unavailable-download and signature-failure cases, the owner changes only
the isolated feed: first point its asset URL at a missing file, then serve an
invalid signature for the real setup. Record each displayed error and continued
backend availability. Restore the exact generated manifest and perform the
successful retry. Confirm the new version, original records and CLI login after
restart. Keep the two installer hashes, feed URL and failure/success evidence
with the Windows checklist. An expected error alone does not pass the upgrade.
