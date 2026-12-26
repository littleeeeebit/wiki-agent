"""Run a restricted Windows coding shell with a private workspace."""

from contextlib import contextmanager, ExitStack, nullcontext
import ctypes as c
from ctypes import wintypes as w
import hashlib
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile

from common import shell, temp_reclaim
from common.process import background_options
from . import antigravity_workspace as workspace
from . import antigravity_git
from . import antigravity_packages
from .antigravity_windows import SidAttributes


class Capabilities(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("capabilities", c.c_void_p), ("count", w.DWORD), ("reserved", w.DWORD)]


_tools_capability = "wikiAgentCommandTools" + uuid.uuid4().hex
_preparing = threading.Lock()
_prepared = None
_history = None
_copying = threading.Lock()
_readers = {}


class Scratch(tempfile.TemporaryDirectory):
    def __init__(self, kind, parent):
        super().__init__(prefix=f"wiki-agy-{kind}-", ignore_cleanup_errors=kind != "coding", dir=parent)
        try:
            temp_reclaim.stamp_owner(Path(self.name), kind)
        except BaseException:
            self.cleanup()
            raise

    def cleanup(self):
        temp_reclaim.cleanup(Path(self.name))
        super().cleanup()


def _release_tools(temp):
    with _preparing:
        _readers[temp] -= 1
        if not _readers[temp]:
            del _readers[temp]
            if not _prepared or temp is not _prepared[1]:
                temp.cleanup()


def _borrow(pins):
    temp = _prepared[1]
    _readers[temp] = _readers.get(temp, 0) + 1
    pins.callback(_release_tools, temp)
    return _prepared


def _replace_tools(prepared, pins):
    global _prepared
    previous, _prepared = _prepared, prepared
    if previous and previous[1] not in _readers:
        previous[1].cleanup()
    return _borrow(pins)



@contextmanager
def identity(win, repo):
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
            tools_capability = _tools_capability + hashlib.sha256(os.fsencode(os.path.normcase(repo))).hexdigest()
            for capability in ("lpacInstrumentation", "registryRead", tools_capability):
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
                            text=True, encoding="utf-8", errors="replace", timeout=15, **background_options())
    home = Path(result.stdout.strip())
    if not home.is_absolute() or not (home / "pwsh.exe").is_file():
        raise ValueError("PowerShell 실행 폴더를 열 수 없습니다")
    return home


def python_source():
    # User-local interpreters are normally inaccessible to LPAC. Expose the interpreter and standard
    # library without granting the container access to the developer's home or global site packages.
    source = Path(sys.base_prefix)
    if getattr(sys, "frozen", False):
        candidate = shutil.which("python")
        if not candidate:
            return None
        source = Path(candidate).parent
    if not (source / "python.exe").is_file() or not ((source / "Lib/os.py").is_file() or any(source.glob("python*.zip"))):
        return None
    return source


def _python_binaries(source, runtime):
    for pattern in ("python.exe", "*.dll", "*.pyd", "python*.zip"):
        for file in source.glob(pattern):
            shutil.copyfile(file, runtime / file.name)


def python_runtime(tools, source, distributions, win, project_env):
    if source is None:
        return None
    runtime = tools / "python"
    runtime.mkdir()
    _python_binaries(source, runtime)
    for folder in ("DLLs", "Lib"):
        if (source / folder).is_dir():
            shutil.copytree(source / folder, runtime / folder, ignore=shutil.ignore_patterns("site-packages", "__pycache__"))
    antigravity_packages.copy(runtime, distributions, win, project_env)
    site = runtime / "Lib/site-packages"
    site.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("antigravity_python_site.py"), site / "_wiki_command_site.py")
    (site / "wiki_command.pth").write_text("import _wiki_command_site; _wiki_command_site.install()\n", encoding="utf-8")
    # Conda keeps native dependencies of standard-library extensions under Library/bin.
    available = {p.name.lower(): p for p in (source / "Library/bin").glob("*.dll")}
    pending = [*runtime.rglob("*.pyd"), *runtime.glob("*.dll"), *(runtime / "DLLs").glob("*.dll")]
    while available and pending:
        binary = pending.pop().read_bytes().lower()
        for suffix in re.finditer(rb"\.dll\x00", binary):
            stem = re.search(rb"[\w.+-]+$", binary[max(0, suffix.start()-200):suffix.start()])
            dep = available.pop(stem[0].decode("ascii") + ".dll", None) if stem else None
            if dep is not None and not (runtime / dep.name).exists():
                pending.append(Path(shutil.copyfile(dep, runtime / dep.name)))
    return source / "python.exe"


def toolchain(win, reader, tree, repo, command, pins):
    home = shell_home()
    source = python_source()
    prefixes = []
    project_env = repo / ".venv"
    if (project_env / "pyvenv.cfg").is_file():
        with ExitStack() as checked:
            for folder in (project_env, project_env / "Lib", project_env / "Lib/site-packages"):
                if not folder.is_dir():
                    break
                checked.enter_context(win.handle(folder, access=0x80))
            else:
                prefixes.append(project_env)
                pins.enter_context(checked.pop_all())
    prefixes.extend(p for p in (Path(sys.prefix), source) if p and p not in prefixes)
    distributions = antigravity_packages.installed(prefixes, antigravity_packages.requested(tree, command)) if source else []
    versions = tuple(sorted((str(d.locate_file("")), d.metadata["Name"], d.version) for d in distributions))
    key = (reader, home, (home / "pwsh.exe").stat().st_mtime_ns, source, Path(sys.executable).stat().st_mtime_ns, versions)
    with _preparing:
        if _prepared and _prepared[0] == key:
            return _borrow(pins)
        temp = Scratch("tools", Path(os.environ["LOCALAPPDATA"]) / "Temp")
        tools = Path(temp.name) / "runtime"
        try:
            with win.security(launch_sid=reader, access=0x1200a9, descendants=True) as attributes:
                win.check(win.k.CreateDirectoryW(str(tools), c.byref(attributes)))
            shutil.copytree(home, tools, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
                "Appx*", "Assets", "Microsoft.System.Package.Metadata"))
            python = python_runtime(tools, source, distributions, win, project_env)
            return _replace_tools((key, temp, tools, python), pins)
        except BaseException:
            temp.cleanup()
            raise


def validate_git_marker(repo):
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
        return linked
    return marker


def _copy_history(repo, metadata, invoke):
    """Keep one host-only bare clone. Every command still gets private files and a fresh index."""
    with _copying:
        _snapshot_history(repo, metadata, invoke)


def _snapshot_history(repo, metadata, invoke):
    global _history
    def refs():
        return invoke(["ls-remote", "--symref", "--", str(repo)])

    current = refs()
    cached = _history
    if cached and cached[:2] == (repo, current):
        bare = cached[2]
    else:
        temp = Path(os.environ["LOCALAPPDATA"]) / "Temp" if os.name == "nt" else None
        bare = Scratch("history", temp)
        try:
            # Keep owner metadata outside the Git view, which must start empty.
            where = Path(bare.name) / "bare"
            invoke(["clone", "--bare", "--no-local", "--no-hardlinks", "--", str(repo), str(where)])
            if current and not (where / "shallow").exists() and refs() == current:
                _history = repo, current, bare
                if cached:
                    cached[2].cleanup()
        except BaseException:
            bare.cleanup()
            raise
    try:
        shutil.copytree(Path(bare.name) / "bare", metadata, dirs_exist_ok=True, copy_function=shutil.copyfile)
    finally:
        if not _history or _history[2] is not bare:
            bare.cleanup()


_SAFE_EOL_CONFIG = {
    "core.autocrlf": frozenset({"true", "false", "input"}),
    "core.eol": frozenset({"lf", "crlf", "native"}),
    "core.safecrlf": frozenset({"true", "false", "warn"}),
}


def _copy_safe_config(git, repo, where, invoke, remaining):
    """Mirror benign host line-ending and author settings so sandbox `git status` and `git commit` match host."""
    host_env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH"}}
    host_env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="file")

    def host_config(key):
        done = subprocess.run([git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=NUL",
                               "-C", str(repo), "config", "--get", key],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=host_env, check=False,
                              timeout=remaining(), **background_options())
        return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""

    for key, allowed in _SAFE_EOL_CONFIG.items():
        value = host_config(key).lower()
        if value in allowed:
            invoke([*where, "config", key, value])
    for key, env_keys in (("user.name", ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME")),
                          ("user.email", ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"))):
        value = host_config(key) or next((os.environ.get(k, "").strip() for k in env_keys if os.environ.get(k, "").strip()), "")
        if value and not any(ch in value for ch in ("\0", "\r", "\n")):
            invoke([*where, "config", key, value])
    invoke([*where, "config", "commit.gpgsign", "false"])


def git_view(repo, tree, metadata, env, remaining):
    """Expose repository history and staging state in a private writable Git directory isolated from the owner's .git."""
    if not (repo / ".git").exists():
        return None
    gitdir = validate_git_marker(repo)
    git = shutil.which("git")
    if not git:
        raise ValueError("코딩 체크아웃의 Git 상태를 읽으려면 Git이 필요합니다")
    clean = {**env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
             "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"}
    def invoke(args, *, data=None, stdin=None, stdout=None):
        return subprocess.run([git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=NUL", *args],
                              input=data, stdin=stdin, stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE,
                              check=True, env=clean, timeout=remaining(), **background_options()).stdout
    _copy_history(repo, metadata, invoke)
    where = ["--git-dir", str(metadata), "--work-tree", str(tree)]
    invoke([*where, "config", "--unset-all", "remote.origin.url"])
    invoke([*where, "config", "core.bare", "false"])
    _copy_safe_config(git, repo, where, invoke, remaining)
    # A bare clone omits remote-tracking tips and the linked worktree's pending merge.
    if parent := antigravity_git.merge_head(gitdir):
        invoke([*where, "fetch", "--no-tags", "--no-write-fetch-head", "--", str(repo), parent.decode()])
        (metadata / "MERGE_HEAD").write_bytes(parent + b"\n")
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
    empty_config = metadata / "wiki-empty.gitconfig"
    empty_config.write_bytes(b"")
    try:
        target = os.path.relpath(metadata, tree).replace("\\", "/")
    except ValueError:
        target = metadata.as_posix()
    pointer = f"gitdir: {target}\n".encode("utf-8")
    (tree / ".git").write_bytes(pointer)
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    env.update(
        GIT_OPTIONAL_LOCKS="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=str(empty_config),
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="safe.directory",
        GIT_CONFIG_VALUE_0="*",
    )
    return pointer


def _checkout_name(repo: Path) -> str:
    name = repo.name
    if (name and name not in (".", "..") and "/" not in name and "\\" not in name
            and Path(name).parts == (name,) and not os.path.isreserved(name)):
        return name
    return "checkout"


def _remove_git_pointer(tree, git_pointer):
    dot_git = tree / ".git"
    try:
        info = dot_git.lstat()
        if (not (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_size == len(git_pointer)
                and dot_git.read_bytes() == git_pointer):
            dot_git.unlink()
    except OSError:
        pass


def _create_checkout(win, base, repo, sid, build, build_home):
    if base.is_relative_to(repo):
        raise ValueError("임시 실행 폴더와 코딩 체크아웃이 겹칩니다")
    # Test collectors stat the parents. The Low token also needs explicit directory traversal.
    box = base / "box"
    envelope = box / "work"
    for directory in (box, envelope):
        with win.security(launch_sid=sid, access=0xa0 if build else 0x80) as attributes:
            win.check(win.k.CreateDirectoryW(str(directory), c.byref(attributes)))
    tree, temp = envelope / _checkout_name(repo), base / "temp"
    writable = [tree, temp]
    if build and not Path(build_home).exists():
        writable.append(Path(build_home))
    for target in writable:
        with win.security(launch_sid=sid, access=0x1301bf, low=True, descendants=True) as attributes:
            win.check(win.k.CreateDirectoryW(str(target), c.byref(attributes)))
    return box, tree, temp


def _grep_python(source, temp):
    # A full toolchain copy can use up the search deadline. The isolated helper needs only pure stdlib modules.
    _python_binaries(source, temp)
    if (source / "Lib/os.py").is_file():
        lib = source / "Lib"
        with zipfile.ZipFile(temp / "stdlib.zip", "w") as archive:
            for folder in ("", "collections", "encodings", "pathlib", "re"):
                for file in (lib / folder).glob("*.py"):
                    archive.write(file, file.relative_to(lib))
        (temp / "python._pth").write_text("stdlib.zip\n", encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("antigravity_grep.py"), temp / "grep.py")
    return [str(temp / "python.exe"), "-I", "-S", "-X", "utf8", str(temp / "grep.py")]


def _grep(win, sid, caps, tree, temp, env, args, remaining, permit, spawn, on_output):
    git = shutil.which("git")
    if not git:
        raise ValueError("코딩 체크아웃의 Git 상태를 읽으려면 Git이 필요합니다")
    empty_config = temp / "wiki-empty.gitconfig"
    empty_config.write_bytes(b"")
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(empty_config), GIT_ATTR_NOSYSTEM="1",
               GIT_DIR=str(temp), GIT_WORK_TREE=str(tree))

    def confined(argv, report, startup_warning=None):
        return spawn(win, sid, argv, tree, env, timeout=remaining(), low_token=False,
                     capabilities=caps, permit=permit, on_output=report, startup_warning=startup_warning)

    denied = "fatal: could not open '/dev/null' for reading and writing: Permission denied"
    pending = ""

    def report(chunk):
        nonlocal pending
        if pending is None:
            on_output(chunk)
        else:
            pending += chunk
            if not denied.startswith(pending.rstrip("\r\n")):
                on_output(pending)
                pending = None

    code, output = confined([git, "grep", "--no-index", "--no-exclude-standard", *args], report if on_output else None)
    if code == 128 and output.rstrip("\r\n") == denied:
        # Some Git versions open NUL even with three connected pipes. Keep the same job limits and AppContainer.
        permit()
        if source := python_source():
            helper = _grep_python(source, temp)
            # CPython can run the private copy even when it cannot resolve its ancestors.
            return confined([*helper, *args], on_output, f"Failed to find real location of {helper[0]}")
    if pending:
        on_output(pending)
    return code, output


def rust_build_env(env):
    # Keep Cargo hard links and incremental outputs out of the published source tree.
    env["CARGO_TARGET_DIR"] = str(Path(env["HOME"]) / "target")
    # The private HOME hides rustup's default. Keep Cargo credentials and configuration private.
    rustup = Path(os.environ.get("RUSTUP_HOME") or Path.home() / ".rustup")
    if (rustup / "settings.toml").is_file():
        env["RUSTUP_HOME"] = str(rustup)
    if os.environ.get("RUSTUP_TOOLCHAIN"):
        env["RUSTUP_TOOLCHAIN"] = os.environ["RUSTUP_TOOLCHAIN"]
    # The restricted token cannot query the Visual Studio installer for link.exe.
    compilers = [p for key in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(key)
                 for p in (Path(os.environ[key]) / "Microsoft Visual Studio").glob(
                     "*/*/VC/Tools/MSVC/*/bin/Hostx64/x64/link.exe")]
    if not compilers or not os.environ.get("ProgramFiles(x86)"):
        return
    kits = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10"
    sdks = [p.name for p in (kits / "Lib").glob("10.*") if (p / "um/x64/kernel32.lib").is_file()]
    if not sdks:
        return
    vc = max(compilers, key=lambda p: p.parents[3].name).parents[3]
    sdk = max(sdks)
    env["PATH"] = os.pathsep.join([str(vc / "bin/Hostx64/x64"), str(kits / "bin" / sdk / "x64"), env["PATH"]])
    env["LIB"] = os.pathsep.join([str(vc / "lib/x64"), *(str(kits / "Lib" / sdk / folder)
                                                         for folder in ("ucrt/x64", "um/x64"))])
    env["INCLUDE"] = os.pathsep.join([str(vc / "include"), *(str(kits / "Include" / sdk / folder)
                                                             for folder in ("ucrt", "um", "shared"))])


def git_baseline(repo, operations: bool):
    """A repository's before-state for a Git operation: its HEAD, index path, signature and merge head.
    None without a Git directory, or when its history cannot be read and no operation depends on it."""

    if not (repo / ".git").exists():
        return None
    real_index = antigravity_git.invoke(repo, ["rev-parse", "--path-format=absolute", "--git-path", "index"])
    index = Path(real_index.stdout.decode().strip())
    try:
        ref, old = antigravity_git.head(repo)
    except ValueError:
        if operations:
            raise
        return None
    return (ref, old, index, antigravity_git.signature(index), antigravity_git.merge_head(index.parent))


def box_git(repo, metadata, tree, box_before, baseline, git_pointer, exclude_roots, window):
    """The sandbox's Git changes validated for publication, or None when the command ran without a checkout."""

    if git_pointer is None or metadata is None or box_before is None:
        return None
    box_after = antigravity_git.snapshot_box(metadata, tree)
    return antigravity_git.prepare_box(repo, metadata, tree, box_before, box_after, baseline,
                                       exclude_roots=exclude_roots, time_window=window)


def private_workdir(relative: Path, protected_rel: tuple) -> bool:
    """Whether the working directory is private to the tool or one of the read-only reference folders."""

    return workspace.private(relative) or any(relative == ex or ex in relative.parents for ex in protected_rel)


def run(win, repo, cwd, command, timeout, *, extra_env, permit, on_output, spawn, read_roots=(),
        build_sid=None, build_home=None):
    if not win.unelevated():
        raise ValueError("일반 사용자 권한으로 코딩 명령을 실행하세요")
    permit()
    repo = repo.resolve(strict=True)
    resolved_roots = tuple(Path(p).resolve(strict=True) for p in read_roots)
    if any(r == repo or r in repo.parents for r in resolved_roots):
        raise ValueError("읽기 전용 참조 폴더는 작업 폴더와 겹칠 수 없습니다")
    protected_rel = tuple(r.relative_to(repo) for r in resolved_roots if repo in r.parents)
    operations = antigravity_git.operation(command)
    grep = antigravity_git.worktree_grep(command) if cwd == repo and (repo / ".git").exists() else None
    if operations and not (repo / ".git").exists():
        raise ValueError("Git 저장소에서 실행하세요")
    deadline = time.monotonic() + timeout
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("격리된 코딩 명령의 실행 시간이 만료되었습니다")
        return left
    # Build tools need sockets and volume queries. Use the restricted Low token on the same private checkout.
    build = bool(build_sid and not grep and not operations)
    scope = nullcontext((build_sid, None, build_sid)) if build else identity(win, repo)
    with scope as (sid, caps, reader), ExitStack() as pins, Scratch("coding", Path(os.environ["LOCALAPPDATA"]) / "Temp") as name:
        for parent in [*reversed(repo.parents), repo]:
            pins.enter_context(win.handle(parent, access=0x80))
        base = Path(name)
        box, tree, temp = _create_checkout(win, base, repo, sid, build, build_home)
        next_check = 0
        def heartbeat():
            nonlocal next_check
            if time.monotonic() >= next_check:
                remaining()
                permit()
                next_check = time.monotonic() + 0.25
        validate_git_marker(repo)
        baseline = git_baseline(repo, operations)
        before = workspace.inventory(win, repo, destination=tree, permit=heartbeat, exclude_roots=protected_rel,
                                     tracked_paths=grep[1] if grep else None)
        relative = cwd.relative_to(repo)
        if private_workdir(relative, protected_rel):
            raise ValueError("보호된 폴더를 작업 디렉터리로 사용할 수 없습니다")
        for folder in [*reversed(relative.parents), relative]:
            if folder.parts and folder not in before:
                pins.enter_context(win.handle(repo / folder, access=0x80))
                (tree / folder).mkdir()
                before[folder] = None
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}}
        env.update({k: str(temp) for k in ("TEMP", "TMP", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA")})
        if build:
            pins.enter_context(win.handle(Path(build_home), access=0x80))
            # Windows JVMs derive user.home from the logon profile even when USERPROFILE is redirected.
            env.update(HOME=build_home, USERPROFILE=build_home, PSModuleAnalysisCachePath=str(temp / "ModuleAnalysisCache"),
                       JAVA_TOOL_OPTIONS=f'-Duser.home="{build_home}" -Djava.io.tmpdir="{temp}"')
            if (tree / "Cargo.toml").is_file() or re.search(r"\b(?:cargo|rustc|rustup)\b", command, re.I):
                rust_build_env(env)
        if grep:
            # Only the matching tracked files are present. Search inside the same container, then discard it.
            return _grep(win, sid, caps, tree, temp, env, grep[0], remaining, permit, spawn, on_output)
        git_pointer = None
        metadata = None
        box_before = None
        if (repo / ".git").exists():
            metadata = box / "git"
            with win.security(launch_sid=sid, access=0x1301bf, low=True, descendants=True) as attributes:
                win.check(win.k.CreateDirectoryW(str(metadata), c.byref(attributes)))
            git_pointer = git_view(repo, tree, metadata, env, remaining)
            if operations:
                permit()
                return antigravity_git.apply(operations, repo, cwd, tree, metadata, before, baseline, permit)
            box_before = antigravity_git.snapshot_box(metadata, tree)
        _, held_tools, tools, python = toolchain(win, reader, tree, repo, command, pins)
        # Explicit per-role inputs go only to the confined child, after all host-side Git preparation.
        reserved = set(k.upper() for k in env) | {"PSMODULEPATH", "PYTHONHOME", "PYTHONPATH", "WIKI_COMMAND_ROOT",
                                                   "WIKI_PYTHON_SOURCE", "WIKI_PYTHON_EXECUTABLE", "WIKI_COMMAND_DIRECTORY"}
        for key, value in (extra_env or {}).items():
            if key.upper() not in reserved and not key.upper().startswith(("WIKI_AGY_", "GIT_CONFIG")):
                env[key] = str(value)
        env.update(PSModulePath=str(tools / "Modules"), DOTNET_EnableDiagnostics="0",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        # LPAC blocks Windows PowerShell 5.1 (which hangs shell.detect()), so expose container pwsh without PS 5.1.
        env["PATH"] = os.pathsep.join([
            *([str(tools / "python/Scripts"), str(tools / "python")] if python else []),
            str(tools),
            *(p for p in env.get("PATH", "").split(os.pathsep) if p and "windowspowershell" not in p.lower()),
        ])
        if python:
            env["PYTHONHOME"] = str(tools / "python")
            env["WIKI_PYTHON_SOURCE"] = str(python)
            env["WIKI_PYTHON_EXECUTABLE"] = str(tools / "python/python.exe")
            env["PYTHONNOUSERSITE"] = "1"
            # Windows can deny the NUL device in an AppContainer; stream capture needs no device access.
            options = next((key for key in env if key.upper() == "PYTEST_ADDOPTS"), "PYTEST_ADDOPTS")
            env[options] = ("--capture=sys -p _wiki_command_site " + env.get(options, "")).rstrip()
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
        cmd_start = time.time()
        code, output = spawn(win, sid, argv, tree / cwd.relative_to(repo), env, timeout=remaining(), low_token=build,
                             capabilities=caps, permit=permit, on_output=on_output)
        cmd_end = time.time()
        permit()
        if code == 124:
            return code, output + "\n(시간 제한으로 코딩 파일 변경을 반영하지 않았습니다)"
        if git_pointer is not None:
            _remove_git_pointer(tree, git_pointer)
        after = workspace.inventory(win, tree, permit=heartbeat, output=True, git_repo=repo, previous=before,
                                    exclude_roots=protected_rel)
        prepared_git = box_git(repo, metadata, tree, box_before, baseline, git_pointer, protected_rel,
                               (cmd_start, cmd_end))
        workspace.publish(win, repo, tree, before, after, permit, exclude_roots=protected_rel)
        if prepared_git is not None:
            antigravity_git.publish_box(repo, metadata, tree, prepared_git, baseline, permit)
        return code, output
