"""Scoped command execution performed by the app for one Windows role and its descendants."""

from __future__ import annotations

import ctypes as c
from contextlib import nullcontext
from ctypes import wintypes as w
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from common import shell

from .antigravity_winapi import Extended, Information, Windows
from . import antigravity_coding

GRANT = ("repo_command", "Bash")
MAX_OUTPUT = 60_000
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 300
MCP_SLICE_SECONDS = 120
POLL_SPEC = {
    "name": "repo_command_poll",
    "description": "Wait for a running command or cancel it. Repeat until you receive the final exit code.",
    "inputSchema": {"type": "object", "required": ["command_id"], "additionalProperties": False,
                    "properties": {"command_id": {"type": "string"}, "cancel": {"type": "boolean"},
                                   "wait": {"type": "integer", "minimum": 0, "maximum": MCP_SLICE_SECONDS}}},
}
SPEC = {
    "name": "repo_command",
    "description": ("Run PowerShell in the assigned working directory. Use relative checkout paths in coding commands. "
                    "Git staging and forward commits on the assigned task branch (git add, git rm, git mv, git reset, "
                    "git restore, git commit, standalone or chained with other commands) are supported and published "
                    "together with working-tree changes; history rewrites (--amend, rewinding HEAD) and branch switches "
                    "are rejected. "
                    "If running, use repo_command_poll with the returned command_id until complete."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "minLength": 1, "maxLength": 16000},
            "cwd": {"type": "string", "minLength": 1, "maxLength": 4096},
            "timeout": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT},
        },
        "required": ["command"],
        "additionalProperties": False,
    },
}


def granted(data: dict) -> bool:
    return "Bash" in data["tools"]


def command_sid() -> str:
    return "S-1-5-21-" + "-".join(str(int.from_bytes(uuid.uuid4().bytes[:4], "little")) for _ in range(4))


def _owned_shell() -> tuple[list[str], str]:
    """Select a non-WindowsApps PowerShell so every descendant remains in the caller's job."""
    detected = shell.detect()
    owned = [item for item in detected if "windowsapps" not in {p.lower() for p in Path(item.executable).parts}]
    if not owned:
        owned = list(detected)
    if not owned:
        raise ValueError("명령을 실행할 PowerShell을 찾을 수 없습니다")
    chosen = max(owned, key=lambda item: item.major)
    return chosen.prefix(), chosen.form


def _resolve_cwd(data: dict, raw_cwd: str | None) -> Path:
    repo = Path(data["repo"]).resolve(strict=True)
    verification = Path(data["verification"]).resolve(strict=True) if data.get("verification") else None
    read_roots = tuple(Path(p).resolve(strict=True) for p in data.get("read_roots", ()))
    if raw_cwd is None:
        if any(repo == root or repo.is_relative_to(root) for root in read_roots):
            raise ValueError("읽기 전용 참조 폴더에서는 명령을 실행할 수 없습니다")
        return repo
    candidate = Path(raw_cwd)
    target = candidate if candidate.is_absolute() else repo / candidate
    if target.drive.startswith("\\"):
        raise ValueError("네트워크 경로에서는 명령을 실행할 수 없습니다")
    resolved = target.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("작업 디렉터리가 폴더가 아닙니다")
    roots = [repo, *([verification] if verification is not None else [])]
    if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
        raise ValueError("할당된 저장소 범위 밖에서는 명령을 실행할 수 없습니다")
    if any(resolved == root or resolved.is_relative_to(root) for root in read_roots):
        raise ValueError("읽기 전용 참조 폴더에서는 명령을 실행할 수 없습니다")
    # Reject symlinks/reparse points inside the allowed root.
    if target.absolute() != resolved:
        raise ValueError("연결된 경로에서는 명령을 실행할 수 없습니다")
    return resolved


def prepare(data: dict, args: object) -> tuple[str, Path, int]:
    if os.name != "nt" or not granted(data) or not isinstance(args, dict):
        raise ValueError("명령 실행 권한 또는 인수가 올바르지 않습니다")
    if set(args) - {"command", "cwd", "timeout"} or "command" not in args:
        raise ValueError("명령 실행 인수가 올바르지 않습니다")
    command = args["command"]
    if not isinstance(command, str) or not command.strip() or len(command) > 16000 or "\0" in command:
        raise ValueError("실행할 명령을 올바른 문자열로 입력하세요")
    raw_cwd = args.get("cwd")
    if raw_cwd is not None and (not isinstance(raw_cwd, str) or not raw_cwd.strip() or len(raw_cwd) > 4096 or "\0" in raw_cwd):
        raise ValueError("작업 디렉터리 인수가 올바르지 않습니다")
    timeout = args.get("timeout", MAX_TIMEOUT if data.get("build_sid") else DEFAULT_TIMEOUT)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError(f"시간 제한은 1~{MAX_TIMEOUT}초 사이의 정수여야 합니다")
    cwd = _resolve_cwd(data, raw_cwd)
    return command, cwd, timeout


def run(data: dict, command: str, cwd: Path, timeout: int, *,
        extra_env: dict[str, str] | None, permit, on_output=None) -> tuple[int, str]:
    """Execute one PowerShell command inside a restricted token and kill-on-close job."""
    win = Windows()
    if data["write"] and not data.get("verification"):
        read_roots = tuple(Path(p).resolve(strict=True) for p in data.get("read_roots", ()))
        return antigravity_coding.run(win, Path(data["repo"]), cwd, command, timeout, extra_env=extra_env,
                                      build_sid=data.get("build_sid"), build_home=data.get("build_home"),
                                      permit=permit, on_output=on_output, spawn=_spawn_confined, read_roots=read_roots)
    prefix, form = _owned_shell()
    if form == "ps5":
        body = shell.ps5_chains(command)
    else:
        body = command
    script = (
        "$ErrorActionPreference = 'Continue'; "
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
        "$OutputEncoding = [Console]::OutputEncoding; $global:LASTEXITCODE = 0; "
        "& { " + body + "\n}; if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; "
        "if (-not $?) { exit 1 }; exit 0"
    )
    argv = [str(Path(prefix[0]).resolve(strict=True)), *prefix[1:], script]
    readonly = not data.get("write") or bool(data.get("verification"))
    sid = command_sid()
    temp_root = Path(os.environ["LOCALAPPDATA"]).resolve() / "Temp"
    cmd_tmp = Path(tempfile.mkdtemp(prefix="wiki-agy-cmd-", dir=temp_root))
    try:
        if readonly:
            win.set_low_integrity(cmd_tmp)
            if data.get("verification"):
                verify_dir = Path(data["verification"]).resolve(strict=True)
                if not verify_dir.is_relative_to(Path(data["repo"]).resolve(strict=True)):
                    win.set_low_integrity(verify_dir)
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("WIKI_AGY_", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_", "OPENAI_", "DEEPSEEK_"))}
        if extra_env:
            for k, v in extra_env.items():
                if not k.upper().startswith("WIKI_AGY_"):
                    env[str(k)] = str(v)
        env["TEMP"] = env["TMP"] = str(cmd_tmp)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return _spawn_confined(win, sid, argv, cwd, env, timeout=timeout, low_token=readonly,
                               permit=permit, on_output=on_output)
    finally:
        shutil.rmtree(cmd_tmp, ignore_errors=True)


def _pipe_chunks(stream, startup_warning):
    if startup_warning:
        expected = startup_warning.encode("utf-8")
        while (line := stream.readline(len(expected) + 2)) in (expected + b"\n", expected + b"\r\n"):
            continue
        if line:
            yield line
    yield from iter(lambda: stream.read(4096), b"")


def _spawn_confined(win: Windows, sid: str, argv: list[str], cwd: Path, env: dict[str, str], *,
                    timeout: int, low_token: bool, permit, on_output=None, capabilities=None,
                    startup_warning: str | None = None) -> tuple[int, str]:
    import msvcrt

    win.k.CreatePipe.argtypes = [c.c_void_p, c.c_void_p, c.c_void_p, w.DWORD]
    win.k.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
    win.k.InitializeProcThreadAttributeList.argtypes = [c.c_void_p, w.DWORD, w.DWORD, c.c_void_p]
    win.k.UpdateProcThreadAttribute.argtypes = [c.c_void_p, w.DWORD, c.c_size_t, c.c_void_p,
                                                c.c_size_t, c.c_void_p, c.c_void_p]
    win.k.DeleteProcThreadAttributeList.argtypes = [c.c_void_p]
    win.a.CreateProcessAsUserW.argtypes = [w.HANDLE, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                                           w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.c_void_p, c.c_void_p]
    u = c.WinDLL("user32", use_last_error=True)
    u.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.DWORD, w.DWORD, c.c_void_p]
    u.CreateDesktopW.restype = w.HANDLE
    u.CloseDesktop.argtypes = [w.HANDLE]
    u.CloseDesktop.restype = w.BOOL

    permit()
    if low_token == (capabilities is not None):
        raise ValueError("코딩 명령에 필요한 Windows 격리 권한이 없습니다")
    with (win.readonly_command_token(sid) if low_token else nullcontext(None)) as token, win.lifetime() as (_, job):
        handles, streams, initialized = set(), [], False
        info, attributes = Information(), None
        desktop_name = "wiki-agy-cmd-" + uuid.uuid4().hex
        desktop = None
        chunks: list[str] = []
        size_box = [0]
        truncated = [False]
        output_lock = threading.Lock()
        try:
            with win.security(launch_sid=sid, access=0x10000000, low=True, kernel=True) as dsec:
                desktop = u.CreateDesktopW(desktop_name, None, None, 0, 0x000f01ff, c.byref(dsec))
                win.check(desktop)
            pipes = []
            for _ in range(3):
                reader, writer = w.HANDLE(), w.HANDLE()
                with win.security(launch_sid=sid, low=low_token) as security:
                    security.inherit = True
                    win.check(win.k.CreatePipe(c.byref(reader), c.byref(writer), c.byref(security), 0))
                handles.update((reader.value, writer.value))
                pipes.append((reader.value, writer.value))
            child = (w.HANDLE * 3)(pipes[0][0], pipes[1][1], pipes[2][1])
            parents = [pipes[0][1], pipes[1][0], pipes[2][0]]
            for handle in parents:
                win.check(win.k.SetHandleInformation(handle, 1, 0))
            size = c.c_size_t()
            jobs = (w.HANDLE * 1)(job)
            values = [(0x20002, child), (0x2000d, jobs)]
            if capabilities is not None:
                # Opt out of the shared ALL APPLICATION PACKAGES grants for this private container.
                values.extend(((0x20009, capabilities), (0x2000f, w.DWORD(1))))
            win.k.InitializeProcThreadAttributeList(None, len(values), 0, c.byref(size))
            attributes = c.create_string_buffer(size.value)
            win.check(win.k.InitializeProcThreadAttributeList(attributes, len(values), 0, c.byref(size)))
            initialized = True
            for key, value in values:
                win.check(win.k.UpdateProcThreadAttribute(attributes, 0, key, c.byref(value),
                                                          c.sizeof(value), None, None))
            startup = Extended()
            startup.startup.cb, startup.startup.flags = c.sizeof(Extended), 0x101
            if desktop:
                startup.startup.desktop = f"WinSta0\\{desktop_name}"
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = child
            startup.attributes = c.cast(attributes, c.c_void_p)
            environment = c.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(
                env.items(), key=lambda item: item[0].upper())) + "\0\0")
            command_line = c.create_unicode_buffer(subprocess.list2cmdline(argv))
            permit()
            with win.security(launch_sid=sid, access=0x1fffff, low=low_token, kernel=True) as security:
                args = (argv[0], command_line, c.byref(security), c.byref(security),
                        True, 0x08080404, environment, str(cwd), c.byref(startup), c.byref(info))
                if capabilities is not None:
                    win.k.CreateProcessW.argtypes = win.a.CreateProcessAsUserW.argtypes[1:]
                    win.check(win.k.CreateProcessW(*args))
                else:
                    win.check(win.a.CreateProcessAsUserW(token, *args))
            for handle in child:
                win.k.CloseHandle(handle)
                handles.remove(handle)
            # Close child's stdin writer immediately so interactive prompts receive EOF.
            win.k.CloseHandle(parents[0])
            handles.remove(parents[0])
            for handle in parents[1:]:
                descriptor = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_RDONLY)
                handles.remove(handle)
                streams.append(os.fdopen(descriptor, "rb", buffering=0))

            def pump(stream):
                try:
                    for data in _pipe_chunks(stream, startup_warning if stream is streams[1] else None):
                        text = data.decode("utf-8", errors="replace")
                        with output_lock:
                            if size_box[0] < MAX_OUTPUT:
                                piece = text[:MAX_OUTPUT - size_box[0]]
                                chunks.append(piece)
                                size_box[0] += len(piece)
                                if len(piece) < len(text):
                                    truncated[0] = True
                                if on_output and piece:
                                    on_output(piece)
                            else:
                                truncated[0] = True
                except (OSError, ValueError):
                    pass

            readers = [threading.Thread(target=pump, args=(s,), daemon=True) for s in streams]
            for reader in readers:
                reader.start()
            if win.k.ResumeThread(info.thread) != 1:
                raise OSError("Cannot resume confined command process")
            deadline = time.monotonic() + timeout
            timed_out = False
            while True:
                wait = win.k.WaitForSingleObject(info.process, 50)
                if wait == 0:
                    break
                permit()
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
            code = w.DWORD(124 if timed_out else 1)
            if not timed_out:
                win.check(win.k.GetExitCodeProcess(info.process, c.byref(code)))
            win.retire_job(job)
            for reader in readers:
                reader.join(timeout=2)
            output = "".join(chunks)
            if truncated[0]:
                output += "\n(출력 제한: 60,000자 이후 생략)"
            if timed_out:
                output = (output + "\n" if output else "") + f"(시간 초과: {timeout}초)"
            return int(code.value), output
        finally:
            try:
                if info.process:
                    win.retire_job(job)
            finally:
                if info.process:
                    win.k.CloseHandle(info.thread)
                    win.k.CloseHandle(info.process)
                for stream in streams:
                    stream.close()
                for handle in handles:
                    win.k.CloseHandle(handle)
                if initialized:
                    win.k.DeleteProcThreadAttributeList(attributes)
                if desktop:
                    u.CloseDesktop(desktop)
