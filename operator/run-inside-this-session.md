---
scope: operator
severity: landmine
repeat: rule
triggers: ["pwsh", "powershell", "파워\\s*셸", "파워쉘", "Start-Process", "서버를? (띄|올|켜|실행|재시작)", "server 를? (띄|올|켜)", "uvicorn", "npm run dev", "런처", "\\.cmd 를?", "이 셀(에서|에|안)", "백그라운드로 (띄|돌)"]
slots: [server_stop]
sources: []
sources_withheld: true
links: [after-merge-cleanup, pick-up-async-results, hooks-fail-open, name-the-build-on-screen, command-guide]
---

# The shell is `pwsh`, and servers start inside this cell

Rule. When PowerShell is needed, use the `pwsh` instruction. The app's resolver
owns the executable and version choice: on a 5.1-only machine it supplies the
catalogue's `ps5` form and refuses a 7-only command with the `PowerShell 7 설치`
control named. Start servers inside this cell — not with `Start-Process`, not in a
detached window, not through a `.cmd` called from Git Bash; in the
background, as this cell's own background task. What the user has to run,
they type in this cell with the `!` prefix. Tell servers apart by port and
command line, never by process name, and never run `wsl --shutdown` to free a
port — start on a different port, and check not that `/health` returned 200
but that the response came from this project.

What goes wrong. **A failure does not look like one.** Git Bash calling a `.cmd`
returns `exit 0` without launching; `powershell` (5.1) and `pwsh` (7) differ
in `ConvertTo-Json` depth, `-ErrorAction`, `?.`, `Test-Json`, and encoding;
`wsl --shutdown` kills every Docker Desktop container across all projects.

## Cell ownership, stop command, and port check

Arm the async watch before starting a background server and do not end the
turn between start and watch ([[pick-up-async-results]]). Handing a running
build to a person belongs to [[name-the-build-on-screen]]; post-merge server
stop belongs to [[after-merge-cleanup]]. Enforced by `tool/command_repair.py`
(`tool/common/shell.py`), except `Start-Process` inside scripts and `.cmd`
under Git Bash which stay prose rules here ([[hooks-fail-open]]).

```
{server_stop}
```

```powershell
Get-CimInstance Win32_Process -Filter 'ProcessId=<pid>' |
  Select-Object -ExpandProperty CommandLine
```
