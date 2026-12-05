"""Run a coding shell in a fresh Windows AppContainer with a private workspace."""

from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from common import shell
from common.process import background_options
from . import antigravity_workspace as workspace
from .antigravity_windows import SidAttributes


class Capabilities(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("capabilities", c.c_void_p), ("count", w.DWORD), ("reserved", w.DWORD)]


_tools_capability = "wikiAgentCommandTools" + uuid.uuid4().hex
_preparing = threading.Lock()
_prepared = None


@contextmanager
def identity(win):
    userenv = c.WinDLL("userenv", use_last_error=True)
    create = userenv.CreateAppContainerProfile
    create.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.DWORD, c.POINTER(c.c_void_p)]
    userenv.DeleteAppContainerProfile.argtypes = [w.LPCWSTR]
    name = "wikiagent.command." + uuid.uuid4().hex
    pointer = c.c_void_p()
    status = create(name, name, name, None, 0, c.byref(pointer))
    if status:
        raise OSError(f"Windows AppContainer identity: 0x{status & 0xffffffff:08x}")
    try:
        derive = c.WinDLL("kernelbase", use_last_error=True).DeriveCapabilitySidsFromName
        with ExitStack() as memory:
            sids = []
            for capability in ("lpacInstrumentation", "registryRead", _tools_capability):
                groups, caps = c.POINTER(c.c_void_p)(), c.POINTER(c.c_void_p)()
                ng, nc = w.DWORD(), w.DWORD()
                win.check(derive(capability, c.byref(groups), c.byref(ng), c.byref(caps), c.byref(nc)))
                for array, count in ((groups, ng.value), (caps, nc.value)):
                    memory.callback(win.k.LocalFree, array)
                    for i in range(count):
                        memory.callback(win.k.LocalFree, array[i])
                sids.extend(SidAttributes(caps[i], 4) for i in range(nc.value))
            enabled = (SidAttributes * len(sids))(*sids)
            yield win.sid_text(pointer), Capabilities(pointer, c.cast(enabled, c.c_void_p), len(sids), 0), win.sid_text(sids[-1].sid)
    finally:
        win.a.FreeSid.argtypes = [c.c_void_p]
        win.a.FreeSid(pointer)
        status = userenv.DeleteAppContainerProfile(name)
        if status:
            raise OSError(f"Windows AppContainer cleanup: 0x{status & 0xffffffff:08x}")


def shell_home():
    installed = next((item for item in shell.detect() if item.major >= 7), None)
    if installed is None:
        raise ValueError("격리된 코딩 명령에는 PowerShell 7이 필요합니다")
    result = subprocess.run([*installed.prefix(), "$PSHOME"], capture_output=True, check=True,
                            text=True, encoding="utf-8", timeout=15, **background_options())
    home = Path(result.stdout.strip())
    if not home.is_absolute() or not (home / "pwsh.exe").is_file():
        raise ValueError("PowerShell 실행 폴더를 열 수 없습니다")
    return home


def python_runtime(tools):
    # User-local interpreters are normally inaccessible to LPAC. Expose the interpreter and standard
    # library without granting the container access to the developer's home or global site packages.
    source = Path(sys.base_prefix)
    if getattr(sys, "frozen", False):
        candidate = shutil.which("python")
        if not candidate:
            return None
        source = Path(candidate).parent
    if not (source / "python.exe").is_file() or not (source / "Lib/os.py").is_file():
        return None
    runtime = tools / "python"
    runtime.mkdir()
    for pattern in ("python.exe", "*.dll"):
        for file in source.glob(pattern):
            shutil.copyfile(file, runtime / file.name)
    for folder in ("DLLs", "Lib"):
        if (source / folder).is_dir():
            shutil.copytree(source / folder, runtime / folder, ignore=shutil.ignore_patterns("site-packages", "__pycache__"))
    # Conda keeps native dependencies of standard-library extensions under Library/bin.
    available = {p.name.lower(): p for p in (source / "Library/bin").glob("*.dll")}
    pending = [*runtime.glob("*.dll"), *(runtime / "DLLs").glob("*.pyd"), *(runtime / "DLLs").glob("*.dll")]
    while available and pending:
        for name in re.findall(rb"(?<![\w.+-])[\w.+-]{1,200}\.dll\x00", pending.pop().read_bytes(), re.I):
            dep = available.pop(name[:-1].decode("ascii").lower(), None)
            if dep is not None and not (runtime / dep.name).exists():
                pending.append(Path(shutil.copyfile(dep, runtime / dep.name)))
    return source / "python.exe"


def toolchain(win, reader):
    global _prepared
    home = shell_home()
    key = (home, (home / "pwsh.exe").stat().st_mtime_ns, sys.base_prefix, Path(sys.executable).stat().st_mtime_ns)
    with _preparing:
        if _prepared and _prepared[0] == key:
            return _prepared
        temp = tempfile.TemporaryDirectory(prefix="wiki-agy-tools-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp")
        tools = Path(temp.name) / "runtime"
        try:
            with win.security(launch_sid=reader, access=0x1200a9, descendants=True) as attributes:
                win.check(win.k.CreateDirectoryW(str(tools), c.byref(attributes)))
            shutil.copytree(home, tools, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
                "Appx*", "Assets", "Microsoft.System.Package.Metadata"))
            _prepared = key, temp, tools, python_runtime(tools)
            return _prepared
        except BaseException:
            temp.cleanup()
            raise


def git_view(repo, tree, metadata, env, remaining):
    """Expose repository history and the real staging state without a writable link to the owner's Git directory."""
    if not (repo / ".git").exists():
        return
    marker = repo / ".git"
    if marker.is_symlink() or marker.is_junction():
        raise ValueError("연결된 Git 메타데이터 경로는 읽을 수 없습니다")
    if marker.is_file():
        prefix, _, gitdir = marker.read_text(encoding="utf-8").strip().partition(": ")
        linked = (repo / gitdir).resolve(strict=True)
        if (prefix != "gitdir" or linked.parent.name != "worktrees" or
                Path((linked / "gitdir").read_text(encoding="utf-8").strip()).resolve(strict=True) != marker or
                (linked / "commondir").read_text(encoding="utf-8").strip().replace("\\", "/") != "../.."):
            raise ValueError("Git 작업트리와 원본 저장소의 연결 정보가 일치하지 않습니다")
    git = shutil.which("git")
    if not git:
        raise ValueError("코딩 체크아웃의 Git 상태를 읽으려면 Git이 필요합니다")
    clean = {**env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
             "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"}
    def invoke(args, *, data=None, stdin=None, stdout=None):
        return subprocess.run([git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=NUL", *args],
                              input=data, stdin=stdin, stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE,
                              check=True, env=clean, timeout=remaining(), **background_options()).stdout
    # --no-local avoids hardlinks to the original objects, including for a linked worktree.
    invoke(["clone", "--bare", "--no-local", "--no-hardlinks", "--", str(repo), str(metadata)])
    where = ["--git-dir", str(metadata), "--work-tree", str(tree)]
    invoke([*where, "config", "--unset-all", "remote.origin.url"])
    index = invoke(["-C", str(repo), "ls-files", "--stage", "-z"])
    staged = set()
    for entry in index.split(b"\0"):
        if entry:
            mode, oid, _ = entry.split(b"\t", 1)[0].split()
            if mode != b"160000" and re.fullmatch(b"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                staged.add(oid)
    objects = b"\n".join(sorted(staged)) + b"\n" if staged else b""
    missing = invoke([*where, "cat-file", "--batch-check=%(objectname)"], data=objects)
    missing_oids = [line.split()[0] for line in missing.splitlines() if line.endswith(b" missing")]
    if missing_oids:
        with tempfile.TemporaryFile(dir=metadata.parent) as pack:
            invoke(["-C", str(repo), "pack-objects", "--stdout"], data=b"\n".join(missing_oids) + b"\n", stdout=pack)
            pack.seek(0)
            invoke([*where, "index-pack", "--stdin"], stdin=pack)
    invoke([*where, "update-index", "-z", "--index-info"], data=index)
    env.update(GIT_DIR=str(metadata), GIT_WORK_TREE=str(tree), GIT_OPTIONAL_LOCKS="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def run(win, repo, cwd, command, timeout, *, permit, on_output, spawn):
    if not win.unelevated():
        raise ValueError("일반 사용자 권한으로 코딩 명령을 실행하세요")
    permit()
    repo = repo.resolve(strict=True)
    deadline = time.monotonic() + timeout
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("격리된 코딩 명령의 실행 시간이 만료되었습니다")
        return left
    with identity(win) as (sid, caps, reader), ExitStack() as pins, tempfile.TemporaryDirectory(
            prefix="wiki-agy-coding-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp") as name:
        for parent in [*reversed(repo.parents), repo]:
            pins.enter_context(win.handle(parent, access=0x80))
        base = Path(name)
        if base.is_relative_to(repo):
            raise ValueError("임시 실행 폴더와 코딩 체크아웃이 겹칩니다")
        tree, temp = base / "checkout", base / "temp"
        for target in (tree, temp):
            with win.security(launch_sid=sid, access=0x1301bf, low=True, descendants=True) as attributes:
                win.check(win.k.CreateDirectoryW(str(target), c.byref(attributes)))
        next_check = 0
        def heartbeat():
            nonlocal next_check
            if time.monotonic() >= next_check:
                remaining()
                permit()
                next_check = time.monotonic() + 0.25
        before = workspace.inventory(win, repo, destination=tree, permit=heartbeat)
        _, held_tools, tools, python = toolchain(win, reader)
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}}
        env.update({k: str(temp) for k in ("TEMP", "TMP", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA")})
        if (repo / ".git").exists():
            metadata = base / "git"
            with win.security(launch_sid=sid, access=0x1200a9, descendants=True) as attributes:
                win.check(win.k.CreateDirectoryW(str(metadata), c.byref(attributes)))
            git_view(repo, tree, metadata, env, remaining)
        env.update(PSModulePath=str(tools / "Modules"), DOTNET_EnableDiagnostics="0",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        if python:
            env["PATH"] = str(tools / "python") + os.pathsep + env.get("PATH", "")
            env["WIKI_PYTHON_SOURCE"] = str(python)
            env["WIKI_PYTHON_EXECUTABLE"] = str(tools / "python/python.exe")
            env["PYTHONNOUSERSITE"] = "1"
            local = tree / ".venv/Lib/site-packages"
            if local.is_dir():
                env["PYTHONPATH"] = str(local)
        env["WIKI_COMMAND_ROOT"] = str(tree)
        env["WIKI_COMMAND_DIRECTORY"] = "Work:\\" + str(cwd.relative_to(repo))
        script = ("$ErrorActionPreference = 'Stop'; "
                  "New-PSDrive -Name Work -PSProvider FileSystem -Root $env:WIKI_COMMAND_ROOT | Out-Null; "
                  "Set-Location -LiteralPath $env:WIKI_COMMAND_DIRECTORY; "
                  "if ($env:WIKI_PYTHON_EXECUTABLE) { Set-Alias -Name $env:WIKI_PYTHON_SOURCE -Value $env:WIKI_PYTHON_EXECUTABLE }; "
                  "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                  "$OutputEncoding = [Console]::OutputEncoding; $global:LASTEXITCODE = 0; & { " + command
                  + "\n}; $ok = $?; if ($LASTEXITCODE) { exit $LASTEXITCODE }; if (!$ok) { exit 1 }")
        argv = [str(tools / "pwsh.exe"), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
        code, output = spawn(win, sid, argv, tree / cwd.relative_to(repo), env, timeout=remaining(), readonly=False,
                             capabilities=caps, permit=permit, on_output=on_output)
        permit()
        if code == 124:
            return code, output + "\n(시간 제한으로 코딩 파일 변경을 반영하지 않았습니다)"
        after = workspace.inventory(win, tree, permit=heartbeat, output=True)
        workspace.publish(win, repo, tree, before, after, permit)
        return code, output
