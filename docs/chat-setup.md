# Starting wiki-agent on team member PCs

Each person downloads it to their own PC and runs it with their own Codex CLI or Claude Code account.
It is not a method of connecting to the author's PC, CLI, or account. The server runs locally by default. To connect your own phone to your PC over mobile data or another Wi-Fi network, use the [mobile companion setup](mobile.md).

People read the Korean version of these steps in `overview/install.html`
(sections A and D). A change to installation, login, updates or troubleshooting
here changes that page in the same pull request.

## Windows setup executable

1. Download the versioned `wiki-agent_*_x64-setup.exe` from this project's
   [releases](https://github.com/littleeeeebit/wiki-agent/releases). Python, backend packages, the built screen,
   and the desktop shell are included; cloning or building the app is unnecessary.
2. Before running the setup, compare its SHA-256 with `release.json` from the
   same official release. If the receipt names a Windows publisher, verify it in
   Windows file properties. Stop if a required check fails. If `windowsPublisher`
   is `null`, the installer has no Authenticode signature and Windows may show an
   unknown-publisher or SmartScreen warning or block installation. Leave Windows
   protection enabled. After verifying the download, run it as your ordinary Windows user.
3. Open wiki-agent from the Start menu. Select Codex, Claude Code, or both and use
   the preparation screen to check existing installations. Install only missing
   tools. Installation output remains visible; cancel or retry a failed step.
   Git, PowerShell 7, GitHub CLI, fd and jq support the existing workflows.
   Agent installers require internet access; winget-based steps require Microsoft's
   App Installer. The Codex control uses its official standalone installer.
4. Open each selected agent's official login, approve your own account in the
   browser, and check the reported result. GitHub has a separate optional
   official login through GitHub CLI. Optional translation, Jev and Langfuse
   keys have their own preparation tab, without manual environment-file editing.
5. Choose the readiness check. It verifies executable compatibility and every
   selected agent's login. Project discovery is not part of preparation. In the
   app, open Projects and enter the repository path to connect it. Review the
   proposed hook changes and Codex trust separately.
   The real-session connection test uses agent quota; start it only when you
   intend that use. Installed settings alone do not prove that a hook fired.

The gear opens a separate Settings window. Account and PC preparation can add
another agent or GitHub later; changing categories preserves unsaved settings.
Updates opens its own window, reports when the app is current, and lists changes
by version before installation. The CLI owns its account tokens
in its normal user configuration. Service keys stay on this PC and are never
returned by the preparation status API.

### Records, import and uninstall

Installed program resources live inside the application directory. Writable
settings, conversations, tasks, logs, caches and optional service keys live
under `%LOCALAPPDATA%\wiki-agent-data`, beside the default program directory
`%LOCALAPPDATA%\wiki-agent`. A project's `.wiki/` remains in that project.
Replacing or uninstalling the program preserves these records and CLI logins.
Uninstall through Windows Settings → Apps; deleting records is a separate,
deliberate operation, not part of uninstall.

For an existing source installation, close its app and agent sessions first.
Before entering settings in the new app, expand the import control and select
the old wiki-agent folder. Import refuses an active source server or a destination
that already contains settings or history. It copies `raw/`, `.chat-local.json`,
`.env` and `.wiki/` to a timestamped `migrations/.../original` backup and records
SHA-256 hashes before converting relative workspace paths. The old installation
is left intact. Hub `.wiki/` knowledge stays available in that original project
and in the backup. Restart after import; an interrupted destination copy resumes
before task recovery. Existing logs are kept in the backup instead of replacing
the running app's log handles.

### Packaged updates and troubleshooting

The app checks the published Windows update feed automatically. In App Updates,
read the release notes and choose Download. The app verifies the installer
before enabling Install. Save work in every window, then choose Install and
confirm the restart. The app reports active work and closes the backend and
terminals before replacement. Personal data stays outside the application
directory. The app checks the installer's Tauri update signature. Source builds
continue to use the Git-based development tools below.

If download or signature verification fails, the running version remains usable.
Retry after checking internet access and the release feed. If an installer fails
after the app closes, reopen the installed version or run a verified newer setup.
Do not remove the user-data directory as a troubleshooting step.

Startup failures show a diagnostic window and the error-log location
`%LOCALAPPDATA%\wiki-agent-data\raw\main.err.log`. A second launch must not take over
an already-running server's records. Continue in the original window or close it
normally. If a prerequisite command exits successfully but still cannot run,
inspect its output and installation location, then retry the check. The preparation
screen refreshes the Windows user and machine PATH after an install.

## Development source installation

The remainder of this page is the explicit source-development workflow. It
requires the app build tools; packaged users follow the setup executable above.

## 1. Preparation first

- Install Git, Python 3.11 or higher, Node.js 22.12 or higher, and Rust (<https://rustup.rs>) to build the window.
- Prepare PowerShell 7 on Windows:

```powershell
winget install --id Microsoft.PowerShell --source winget
```

The connection screen reports this PC's PowerShell version. A PC with only
Windows PowerShell 5.1 can use the compatible command forms and offers
`PowerShell 7 설치`. The server owns that install task, shows its output, and
probes the version again when it ends. Without winget, the control opens the
[official download page](https://learn.microsoft.com/powershell/scripting/install/installing-powershell-on-windows)
and explains why. Restart the app if an installation in a custom folder has
not reached its PATH.

- Download this repository and the project to be queried using `git clone`. If the GitHub repository is private, access permissions are required.
- Install only the CLI you intend to use. There is no need to install both.

Installing Codex CLI in Windows PowerShell:

```powershell
npm install -g @openai/codex
```

Installing Claude Code in Windows PowerShell:

```powershell
winget install Anthropic.ClaudeCode
```

After installation, open a new terminal and verify that `codex --version` or `claude --version` runs. If there is an existing installation, update to the latest version using the official method for that CLI.
For macOS/Linux installation, follow the [Codex CLI official guide](https://learn.chatgpt.com/docs/codex/cli) and [Claude Code official guide](https://code.claude.com/docs/en/setup).
For the Claude Code Windows environment, also prepare Git for Windows according to the official guide.

## 2. Installation and logging into my account

In the terminal, navigate to this wiki folder and run **one** command suitable for the tool you are using.
If the command name is `python3` on macOS/Linux, use `python3` instead of `python` below.

```powershell
# Codex CLI만 사용
python tool/setup_chat.py install --agent codex

# Claude Code만 사용
python tool/setup_chat.py install --agent claude

# 둘 다 사용
python tool/setup_chat.py install --agent both
```

The command installs the Python packages required for `.venv` and runs `npm ci` and the screen build.
Then, check the login status of each CLI. If already logged in, maintain it; otherwise, open the official login screen. Check **your account** in the browser and complete the approval.
If the login is not verified, it will not be marked as installation complete.

By default, the project folder is the parent folder containing the wiki. If it is elsewhere, specify it directly.

```powershell
python tool/setup_chat.py install --agent codex --workspace "D:/팀 작업/프로젝트"
```

Spaces and Korean characters can be used. It searches for projects containing `.git` directly under that folder.
Even if the wiki is in a separate location, it is displayed in the list. The wiki is selected on the first run, and the last selection is restored thereafter. The repository chosen in 'Projects' on the left rail is applied to both the four focuses of wiki queries and the worktree list. Conversations and history are preserved per project and focus.

## 3. Running

The install already wrote the map file (`graph.json`). After modifying hub rules, generate it again; personal records are not needed.

```powershell
# Windows
.venv/Scripts/python tool/graph.py
```

On macOS/Linux, use `.venv/bin/python tool/graph.py`. Other repositories' maps are drawn when the map tab opens and need no file.

The window is wrapped with Tauri. To build it for the first time, Rust must be present (<https://rustup.rs>).

Windows:

```powershell
.\tool\app.cmd
```

macOS/Linux (you can also double-click in Finder):

```bash
tool/app.command
```

It takes a few minutes to build the window for the first time. The window launches the Python server directly on an empty port, and when the window is closed, the server, agent, and terminal also shut down. If the server does not start, the reason and the end of `raw/main.err.log` will appear in the window.

`tool/app.cmd` leaves a window that already runs alone. With the maintenance app
set up, it also starts that one, in a console of its own. The maintenance app is a
second clone that maintains wiki-agent itself
([plan](plans/maintenance/0-overview.md)). Make it once:

```powershell
python tool/maintenance_app.py setup
```

It clones this checkout, at the commit the main window runs, to
`..\wiki-agent-maint\wiki-agent`. It copies `.wiki/`, `graph.json` and this
repository's connection record there and builds the screen. Its records, server
lock and window are its own. Its window says `wiki-agent 유지보수` and has an amber
band at the top. Its project list holds wiki-agent alone. Each task gets a linked worktree
in `..\wiki-agent-maint\wiki-agent-worktrees`, so a task never switches the branch
the maintenance server runs from. The user-level hooks still point at this checkout, so its
connection reads `일부`. That does not stop its work.

A wiki-agent task the main app started moves over with both windows closed:

```powershell
python tool/maintenance_app.py move signed-public-releases-and-in-app-updates
```

The task's branch must be pushed, with the main checkout on another branch. The
command holds both servers' locks while it runs. It opens the branch in a linked
worktree of the clone and carries the spec, the work log and the action log over.
The main app's copy goes to `raw/specs/wiki-agent/dropped/` with `moved_to` set,
so it is kept, not deleted.

A fix made in the maintenance app is tried in the main app before it is
trusted. On the maintenance task, `[메인에서 확인]` asks for the task's
committed head. The main window then shows the request at the bottom of its
left rail; `[확인 시작]` checks that commit out in the main checkout, detached,
and restarts the window the way the update card does. While it runs, the card
reads `검증 중`, even after a crash, and the update card stays quiet. Judge it
with `[해결됨]` or `[안 됨]` (with a note): either one writes the verdict to the
maintenance task, checks `main` out again and restarts. The main checkout has
to be on `main` with no uncommitted changes, and the fix's branch has to
contain this feature, or the start is refused.

To use it in a browser without a window, run `python tool/main` and open `http://127.0.0.1:8787`.
Only the terminal is omitted, and the rest is the same. To exit, use `Ctrl+C`.
If only Codex is installed, the actual model queried during installation is selected by default. If both are installed, Claude is the default.
To select a different CLI on the screen, that CLI must also be installed and logged in.
DeepSeek Flash (DeepSeek V4.1 Flash) runs on the Claude CLI and reaches DeepSeek's Anthropic-compatible endpoint
through a loopback relay in the app server. It needs the Claude CLI and a `DEEPSEEK_API_KEY` in the hub's `.env`. Only
the relay reads the key. The CLI's endpoint is the relay, and its key is a token from `apiKeyHelper` that only the relay
accepts. So the commands and hooks the CLI starts never see the key. If a managed policy (managed settings, an MDM
profile, a signed-in gateway) sets where the Claude CLI sends its requests, a DeepSeek turn goes where the policy
sends it. That follows the administrator's choice, and only the token travels there, never the key. The relay forwards only DeepSeek's own headers, so a credential a policy adds
never reaches DeepSeek. With no effort chosen it thinks at `max`, and the
screen shows no account quota or cost for it, since both would be the Claude login's. Switching a conversation between
Claude and DeepSeek starts a new one: neither provider resumes the other's transcript.

### Source updates

The server checks GitHub's `origin/main` against the commit it started from,
at most once an hour. When `main` has moved on, a card at the bottom of the
rail lists the new commits. It never interrupts: "나중에" hides that version
only, and a failed check shows nothing. The server keeps that answer in
`raw/update-later`, because the window's page gets a new port, and so new
browser storage, every time it opens. "업데이트" fast-forwards a clean `main`
checkout. Then, for whatever changed since the running build, it reinstalls
`requirements-chat.txt`, reruns `npm ci` and rebuilds the screen. If one of
those fails, the card shows why and keeps its button, and pressing it again
retries them. A pull made by hand is prepared the same way. The running app
keeps its old code, so once that preparation has passed the card offers
"다시 시작". It asks about running tasks, review loops and answers being
written, in every window, the way closing the last window does, starts `tool/app.cmd`
(`tool/app.command`) and closes the window. The launcher waits until the old
window and its server are gone, rebuilds the window when the pull changed it
and opens it again. In a browser tab the card says to reopen
the app with that launcher instead. Another
branch, uncommitted tracked changes or a diverged `main` disable the button;
pull by hand then. A paired phone sees the card but cannot update.

### Windows

The 새 창 button in the rail (beside the settings gear, or among the icons of a
narrow window) opens another window on the same server. Each window keeps its own project, through a reload too; a new one
starts on the project picked last. A terminal belongs to the window that opened
it and ends when that window closes. Closing one of several windows asks
nothing and stops nothing. Closing the last one stops the server, so it asks
first when any window has work running. In a browser, another tab does the same.

To use a different project folder or port just once when using a browser, run as follows:

```bash
python tool/main --workspace "D:/다른 프로젝트들" --port 9090
```

## Checking login/Changing accounts

Run with the server turned off. Restart the server in the same user environment as the terminal used for login.
If you change accounts, be sure to restart so that the server does not continue using existing conversation sessions and model lists.
`check` below is a command to check the CLI login status and does not verify up to actual answer generation.

```powershell
python tool/setup_chat.py check --agent both
python tool/setup_chat.py login --agent codex
python tool/setup_chat.py login --agent claude

# 로그인 화면을 다시 열어 계정을 확인하거나 변경
python tool/setup_chat.py login --agent codex --force-login
python tool/setup_chat.py login --agent claude --force-login
```

The actual login commands used are `codex login`, `claude auth login`.
To check the current account/authentication method directly, use `codex login status`, `claude auth status`.
[Codex authentication guide](https://learn.chatgpt.com/docs/auth),
[Claude Code authentication command](https://code.claude.com/docs/en/cli-reference).
Model availability and usage follow the permissions/limits of the account each person logged in with.

The app runs the CLI found in `PATH`. It uses the existing CLI settings and environment variables such as `CODEX_HOME`, `CLAUDE_CONFIG_DIR` from that PC as they are. If there is a separately specified authentication environment, check it in the status of that CLI.
There is no step where the app reads account files, passwords, or tokens to copy them to GitHub or other team members. Since this app does not have a web account login screen or a feature to separate multiple users, each person runs it from a separate copy.

## Source updates and troubleshooting

- After updating the code, turn off the server and run the same `install` command again to re-prepare the necessary packages and screen. Existing CLI logins are maintained.
- `.chat-local.json` only stores this PC's project folder and default model. It is excluded from Git and does not need to be delivered to other team members.
- `.venv`, `web/node_modules`, `web/dist`, conversation history, and CLI authentication folders are also not copied. Run the installation command again on a new PC.
- If you have moved to a different drive or the project location has changed, specify `--workspace` and reinstall.
- If the CLI cannot be found, install the corresponding CLI and open a new terminal. If Node.js cannot be found, check the Node.js installation.
- If the login window is closed or installation fails, resolve the cause and run the same command again. The installation tool does not clear existing login information.
- If the screen code has changed but remains the same, restart the server and refresh the browser.

Common rules/hooks installation is separate. Follow [README's team member installation tool](hooks-setup.md).
This chat installation command does not replace project trust or hook approval.
Easy explanation quality has not yet [passed inspection criteria](quality.md).
