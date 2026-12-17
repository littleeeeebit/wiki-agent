@echo off
rem app - open the wiki-agent window.
rem
rem ASCII only, on purpose. cmd.exe reads this file as CP949 and one non-ASCII
rem character has killed a hook in this repo before.
rem
rem Builds the Tauri shell when its source changed (the first build takes a few
rem minutes), then starts it and lets this window go. The shell starts the
rem Python server itself, on a free port, and takes it down when it closes.
rem
rem The window is kept open on any failure. Double-clicking a .cmd closes the
rem window the instant the script ends, so a one-line error looks like "it just
rem closed by itself". It did that once.

setlocal
chcp 65001 >nul
set "ROOT=%~dp0.."
rem Isolated Gemini turns need a private workspace outside Public Documents.
if /i "%TMPDIR%"=="%PUBLIC%\Documents\ESTsoft\CreatorTemp" set "TMPDIR=%LOCALAPPDATA%\Temp"
if "%~1"=="--after" call :after %2
call :running "%ROOT%" && goto :maintenance

if not exist "%ROOT%\web\dist\index.html" (
  echo Run: python "%~dp0setup_chat.py" install --agent both
  echo See docs\chat-setup.md.
  goto :halt
)

set "CARGO=cargo"
where cargo >nul 2>nul || set "CARGO=%USERPROFILE%\.cargo\bin\cargo.exe"
"%CARGO%" --version >nul 2>nul || (
  echo Rust is needed to build the window: https://rustup.rs
  goto :halt
)

"%CARGO%" build --release --quiet --manifest-path "%ROOT%\web\src-tauri\Cargo.toml"
if errorlevel 1 goto :halt
start "" "%ROOT%\web\src-tauri\target\release\wiki-agent.exe"

rem The maintenance app (docs\plans\maintenance\0-overview.md) is a second
rem clone of this repository at PARENT\NAME-maint\NAME, made by
rem tool\maintenance_app.py setup. It starts in a console of its own, which
rem builds it, unless this is that clone or it already runs.
:maintenance
if exist "%ROOT%\maintenance.json" exit /b 0
for %%I in ("%ROOT%") do set "MAINT=%%~dpI%%~nxI-maint\%%~nxI"
if not exist "%MAINT%\maintenance.json" exit /b 0
call :running "%MAINT%" && exit /b 0
start "" /d "%MAINT%\tool" cmd /c .\app.cmd
exit /b 0

rem Does the window built in checkout %1 run? Both windows are wiki-agent.exe,
rem only the path tells them apart, and tasklist does not show paths. A second
rem start of a running one meets its server lock and its locked exe.
:running
powershell -NoProfile -Command "if (Get-Process wiki-agent -ErrorAction SilentlyContinue | Where-Object Path -eq '%~f1\web\src-tauri\target\release\wiki-agent.exe') { exit 0 } else { exit 1 }"
exit /b %errorlevel%

rem The update card's restart starts this before the window it closes has
rem gone. Wait for it: its server holds the wiki's lock until then, and the
rem window's exe cannot be rebuilt while it runs. System32 by full path: Git
rem puts its own find and timeout ahead of them on PATH.
:after
echo Waiting for the closing window...
:waiting
tasklist /FI "PID eq %1" /NH | "%SystemRoot%\System32\find.exe" "%1" >nul || exit /b 0
"%SystemRoot%\System32\PING.EXE" -n 2 127.0.0.1 >nul
goto :waiting

:halt
echo.
echo ^(stopped. press any key to close this window^)
pause >nul
exit /b 1
