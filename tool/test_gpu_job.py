"""The pretool hook's GPU step: the load line, the two GPU-job kinds, the session's own holders and the wrap
(plan 15a)."""

import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

import claude_pretool
import codex_pretool
import gpu_job
import gpu_queue
import native_process
from common import process

TOOL = Path(__file__).parent


def env(root: Path, kind: str, layout: str = "venv") -> Path:
    """A Python environment's interpreter, its site-packages holding `kind`: `cuda`, `cpu`, `nvidia`, `onnx`."""

    exe = root / ("Scripts/python.exe" if layout == "venv" else "python.exe")
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    if layout == "venv":
        (root / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    site = root / "Lib/site-packages"
    {"cuda": site / "torch-2.5.1+cu124.dist-info", "cpu": site / "torch-2.5.1.dist-info", "nvidia": site / "nvidia",
     "onnx": site / "onnxruntime_gpu-1.19.0.dist-info"}[kind].mkdir(parents=True)
    return exe


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An attached checkout outside the temporary roots, and a queue and a load of the test's own."""

    temp = tmp_path / "temp"
    temp.mkdir()
    for key in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(key, str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("WIKI_AGENT_MANAGED", "1")
    monkeypatch.delenv("WIKI_AGENT_JOB", raising=False)
    monkeypatch.delenv("WIKI_AGENT_ROLE", raising=False)
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    load(tmp_path, monkeypatch, [])
    monkeypatch.setattr(gpu_queue, "ancestry", lambda pid=None: (native_process.identity(os.getpid()), []))
    top = tmp_path / "work" / "repo"
    (top / ".git").mkdir(parents=True)
    (top / ".git/HEAD").write_text("ref: refs/heads/task\n", encoding="utf-8")
    (top / ".git/config").write_text('[remote "origin"]\n\turl = https://github.com/owner/repo.git\n', encoding="utf-8")
    (top / ".wiki").mkdir()
    (top / ".wiki/adapter.toml").write_text('[slots]\ngate_cmd = "python -m ruff check tool"\n', encoding="utf-8")
    return top


def load(tmp_path: Path, monkeypatch, holders: list[dict] | None) -> None:
    given = tmp_path / "load.json"
    given.write_text(json.dumps({"cpu": 5.0, "ram": [8, 32], "gpus": None if holders is None else
                                 [{"uuid": "a", "name": "A", "used": 1000, "total": 10240}], "holders": holders}),
                     encoding="utf-8")
    monkeypatch.setenv("WIKI_AGENT_LOAD_FILE", str(given))


def call(top: Path, command: str, tool: str = "Bash", host: str = "claude", **more) -> dict | None:
    payload = {"tool_name": tool, "tool_input": {("command" if host == "claude" else "cmd"): command, **more},
               "cwd": str(top)}
    return (claude_pretool if host == "claude" else codex_pretool).verdict(payload)


def out(answer: dict | None) -> dict:
    return (answer or {}).get("hookSpecificOutput") or {}


def test_both_kinds_and_a_cpu_torch(repo, tmp_path, monkeypatch):
    cuda, cpu = env(tmp_path / "cuda", "cuda"), env(tmp_path / "cpu", "cpu")
    conda = env(tmp_path / "conda", "nvidia", layout="conda")   # Anaconda: the interpreter beside `Lib`
    onnx = env(tmp_path / "onnx", "onnx")
    roots: dict = {}
    cwd = str(repo)
    for exe in (cuda, conda, onnx):
        assert gpu_job.kind([str(exe), "train.py"], cwd, roots) == "gpu", exe
        assert gpu_job.kind(["timeout", "60", exe.as_posix(), "-u", "x.py"], cwd, roots) == "gpu"
    assert gpu_job.kind([str(cpu), "train.py"], cwd, roots) == "program"
    monkeypatch.setenv("PATH", f"{cuda.parent}{os.pathsep}{os.environ['PATH']}")   # by `PATH`, as typed
    assert gpu_job.kind(["python", "train.py"], cwd, roots) == "gpu"
    assert gpu_job.kind(["uv", "run", "--with", "torch==2.5.1+cu124", "x.py"], cwd, roots) == "gpu"
    built = Path(tempfile.gettempdir()) / "build" / "app.exe"   # a build of the product, in the temporary folder
    built.parent.mkdir()
    built.write_bytes(b"")
    assert gpu_job.kind([str(built)], cwd, roots) == "gpu"
    where = Path(os.environ["SystemRoot"]) / "System32" / "where.exe"   # any other program
    assert gpu_job.kind([str(where), "x"], cwd, roots) == "program"
    for words in (["git", "status"], ["nvidia-smi"], ["sed", "-n", "1p", "f"], ["Get-ChildItem"], ["cd", "x"]):
        assert gpu_job.kind(words, cwd, roots) in ("inspect", "builtin"), words


@pytest.mark.parametrize("tool, command, ran", [
    # A hashtable or array literal runs nothing, at the top level and in a PowerShell child of Bash.
    ("PowerShell", "$map=@{powershell='value'}; Write-Output $map", [["Write-Output", "$map"]]),
    ("PowerShell", "$a=@(1,2); Write-Output $a", [["Write-Output", "$a"]]),
    ("PowerShell", "$a=,@(1,2); $b = ,@(3); $c=,(4); $a+=@(5); Write-Output $a", [["Write-Output", "$a"]]),
    ("PowerShell", "`,app.exe x", [[",app.exe", "x"]]),   # an escaped comma is part of a name
    ("Bash", "pwsh -Command '$map=@{a=1}; Write-Output $map'",
     [["pwsh", "-Command", "$map=@{a=1}; Write-Output $map"], ["Write-Output", "$map"]]),
    # A program named `@` is still a program, in either shell and under PowerShell's call operator.
    ("PowerShell", "& '@' x", [["@", "x"]]),
    ("Bash", "@ x", [["@", "x"]]),
    ("PowerShell", "bash -c '@ x'", [["bash", "-c", "@ x"], ["@", "x"]]),
])
def test_a_powershell_literal_is_no_program_and_a_program_named_like_it_is(tool, command, ran):
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": "."}
    assert [w for w, _ in gpu_job.programs(payload, "claude")[0]] == ran


def test_a_program_in_a_worktree_is_a_gpu_job(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    top = tmp_path / "real"
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    exe = top / "target" / "release" / "app.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert gpu_job.kind(["./target/release/app.exe"], str(top), {}) == "gpu"
    assert gpu_job.kind([str(env(tmp_path / "cuda", "cuda"))], str(top), {}) == "gpu"
    named = top / "bin" / "cat.exe"   # a program named like an inspection: by its path it is that file
    named.parent.mkdir()
    named.write_bytes(b"")
    assert gpu_job.kind(["./bin/cat.exe"], str(top), {}) == "gpu"
    assert gpu_job.kind([str(named)], str(top), {}) == "gpu"
    assert gpu_job.kind(["cat", "x"], str(top), {}) == "inspect"
    (top / "bin" / "timeout.exe").write_bytes(b"")   # named like a wrapper: never stripped as one
    assert gpu_job.kind(["./bin/timeout.exe"], str(top), {}) == "gpu"
    assert gpu_job.kind(["env", "A=1", "./bin/timeout.exe", "5"], str(top), {}) == "gpu"


def test_a_program_is_a_gpu_job_when_any_directory_it_may_run_in_makes_it_one(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    top = tmp_path / "real"
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    first, later = top / "a", top / "z"   # the guard's two places after a `cd` that may or may not succeed
    first.mkdir()
    (later / "bin").mkdir(parents=True)
    (later / "bin" / "app.exe").write_bytes(b"")   # only in the later one
    assert gpu_job.judged([(["./bin/app.exe"], [str(first), str(later)])], {}) == "gpu"
    assert gpu_job.judged([(["./bin/app.exe"], [str(first)])], {}) == "program"


def test_a_failed_lookup_anywhere_in_the_call_never_undoes_a_gpu_job(monkeypatch):
    def kind(words, d, roots):
        if d == "denied":
            raise PermissionError("access denied")
        return "gpu" if d == "gpu" else "program"
    monkeypatch.setattr(gpu_job, "kind", kind)
    assert gpu_job.judged([(["app"], ["gpu", "denied"])], {}) == "gpu"   # one program's two directories
    assert gpu_job.judged([(["app"], ["denied", "gpu"])], {}) == "gpu"
    assert gpu_job.judged([(["a"], ["gpu"]), (["b"], ["denied"])], {}) == "gpu"   # two programs in one call
    assert gpu_job.judged([(["a"], ["denied"]), (["b"], ["gpu"])], {}) == "gpu"
    with pytest.raises(PermissionError):   # none made it one: the lookup's error is the caller's
        gpu_job.judged([(["a"], ["plain"]), (["b"], ["denied"])], {})
    if os.name != "nt":   # the wrap is Windows'
        return
    # The hook itself: the GPU program is wrapped or refused, never let through for the other's error.
    monkeypatch.setattr(gpu_job, "programs", lambda payload, host: ([(["a"], ["gpu"]), (["b"], ["denied"])], "bash"))
    answer = gpu_job.verdict({"tool_name": "Bash", "tool_input": {"command": "a && b"}})
    out = (answer or {}).get("hookSpecificOutput") or {}
    assert out.get("permissionDecision") == "deny" or "updatedInput" in out


def test_off_windows_a_gpu_job_is_a_program_like_any_other(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_job, "programs", lambda payload, host: ([(["python", "train.py"], [str(tmp_path)])], "posix"))
    monkeypatch.setattr(gpu_job, "kind", lambda *a: "gpu")
    monkeypatch.setattr(gpu_queue, "ancestry", lambda *a: pytest.fail("the Windows process tree was read"))
    with monkeypatch.context() as m:
        m.setattr(gpu_job.os, "name", "posix")
        answer = gpu_job.verdict({"tool_name": "Bash", "tool_input": {"command": "python train.py"}})
    out = (answer or {}).get("hookSpecificOutput") or {}
    assert out.get("permissionDecision") != "deny" and "updatedInput" not in out


@pytest.mark.skipif(os.name != "nt", reason="Windows jobs")
def test_a_new_mark_removes_the_marks_whose_jobs_are_gone(tmp_path, monkeypatch):
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(tmp_path / "gpu"))
    live = f"live{os.getpid()}x{time.time_ns()}"
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=process.SUSPENDED)
    job = process.contained(proc, f"Local\\wiki-agent-session-{live}")
    try:
        closed = gpu_queue.wrapped("closed" + live)   # an owner's session that queued a job and closed
        closed.parent.mkdir(parents=True)
        closed.write_text("", encoding="utf-8")
        gpu_queue.wrapped("other" + live).write_text("", encoding="utf-8")
        monkeypatch.setenv("WIKI_AGENT_JOB", f"Local\\wiki-agent-session-{live}")
        gpu_job.mark()
        assert sorted(p.name for p in closed.parent.iterdir()) == [live]
    finally:
        process.terminated(job)


@contextlib.contextmanager
def session_job(monkeypatch, own: str):
    """A live job named as the app names a session's, told to the hook by `WIKI_AGENT_JOB`."""

    name = f"Local\\wiki-agent-session-{own}"
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=process.SUSPENDED)
    job = process.contained(proc, name)
    monkeypatch.setenv("WIKI_AGENT_JOB", name)
    try:
        yield
    finally:
        process.terminated(job)


@pytest.mark.skipif(os.name != "nt", reason="Windows jobs")
def test_a_session_whose_job_does_not_exist_is_refused_and_leaves_no_mark(repo, tmp_path, monkeypatch):
    cuda = env(tmp_path / "cuda", "cuda").as_posix()
    monkeypatch.setenv("WIKI_AGENT_JOB", "Local\\wiki-agent-session-" + "ef" * 16)   # its containment failed
    answer = out(call(repo, f"{cuda} train.py"))
    assert answer["permissionDecision"] == "deny" and "does not exist" in answer["permissionDecisionReason"]
    assert not gpu_queue.wrapped("ef" * 16).exists()


def test_non_gpu_commands_show_own_processes_and_count_the_rest(repo, tmp_path, monkeypatch):
    mine = {"gpu": "a", "pid": 42, "name": "ours.exe"}
    load(tmp_path, monkeypatch, [mine, {"gpu": "a", "pid": 43, "name": "unrelated.exe"}])
    monkeypatch.setattr(gpu_job, "own", lambda *_: [mine])
    line = out(call(repo, "python -m ruff check tool"))["additionalContext"]
    assert "on the GPU (2," in line and "unrelated.exe" not in line
    if os.name == "nt":
        assert "ours.exe 42" in line


def test_inspection_gets_nothing_and_a_program_gets_the_load_line(repo):
    assert call(repo, "git status && ls") is None
    line = out(call(repo, "python -m ruff check tool"))["additionalContext"]
    assert line.startswith("Load now: CPU 5%") and "updatedInput" not in out(call(repo, "python -m ruff check tool"))


def test_a_gpu_job_is_wrapped_in_the_background_on_claude(repo, tmp_path, monkeypatch):
    cuda = env(tmp_path / "cuda", "cuda").as_posix()
    with session_job(monkeypatch, "ab" * 16):
        answer = out(call(repo, f"{cuda} train.py --epochs 1"))
        ps = out(call(repo, f"& '{cuda}' train.py", tool="PowerShell"))["updatedInput"]["command"]
    given = answer["updatedInput"]
    assert given["run_in_background"] is True and "gpu_run.py --hold" in given["command"]
    assert "--shell \"$(cat /proc/$$/winpid)\"" in given["command"] and "--dialect posix" in given["command"]
    encoded = given["command"].rsplit(" ", 1)[1]
    assert base64.b64decode(encoded).decode() == f"{cuda} train.py --epochs 1"
    assert gpu_queue.wrapped("ab" * 16).exists()   # the server ends this turn's runners at its boundary
    assert "GPU queue" in answer["additionalContext"] and "Load now:" in answer["additionalContext"]
    assert ps.startswith("& '") and "--shell $PID" in ps and "--dialect ps" in ps


def test_an_agents_own_background_call_is_still_its_own(repo, tmp_path):
    cuda = env(tmp_path / "cuda", "cuda").as_posix()
    given = out(call(repo, f"{cuda} serve.py", run_in_background=True))["updatedInput"]
    assert given["run_in_background"] is True and "gpu_run.py --hold" in given["command"]


def until(test, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < deadline, "never happened"
        time.sleep(0.05)


SHELL = shutil.which("pwsh") or shutil.which("powershell")


@pytest.mark.skipif(os.name != "nt", reason="Windows jobs")
def test_a_wrapped_job_declares_the_queue_protocol_and_an_older_wrap_stays_legacy(repo, tmp_path):
    session = native_process.identity(os.getpid())
    release, taken = threading.Event(), []

    def blocker():
        with gpu_queue.held("blocker", request=gpu_queue.Request(compute="exclusive", cpu=0)):
            taken.append("blocker")
            release.wait(60)

    holder = threading.Thread(target=blocker, daemon=True)
    holder.start()
    until(lambda: taken == ["blocker"])
    queue = gpu_queue.home() / "queue"

    def run(line: str) -> subprocess.Popen:
        return subprocess.Popen([SHELL, "-NoLogo", "-NoProfile", "-Command", f"{line}; exit $LASTEXITCODE"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", env=os.environ.copy())

    newer = run(gpu_job.wrapped("Write-Output newer", "ps", session, "claude", {}, {}))
    try:
        until(lambda: (queue / "2.who").exists() or newer.poll() is not None)
        assert json.loads((queue / "2.who").read_text(encoding="utf-8"))["version"] == gpu_queue.PROTOCOL
        wrapped = gpu_job.wrapped("Write-Output older", "ps", session, "claude", {}, {})
        older = run(wrapped.replace(f" --protocol {gpu_queue.PROTOCOL}", ""))
        try:
            until(lambda: (queue / "3.who").exists() or older.poll() is not None)
            assert "version" not in json.loads((queue / "3.who").read_text(encoding="utf-8"))
        finally:
            release.set()
        text, _ = older.communicate(timeout=60)
        assert older.returncode == 0 and "older" in text, text
    finally:
        release.set()
    text, _ = newer.communicate(timeout=60)
    holder.join(30)
    assert newer.returncode == 0 and "newer" in text, text
    assert not list(queue.glob("*.who")) and not list((gpu_queue.home() / "grants").glob("*.json"))


def test_a_gpu_job_is_judged_by_every_other_check_first(repo, tmp_path):
    cuda = env(tmp_path / "cuda", "cuda").as_posix()
    denied = out(call(repo, f"{cuda} train.py && echo x > ../other/f"))
    assert denied["permissionDecision"] == "deny" and "updatedInput" not in denied and "write(" in denied[
        "permissionDecisionReason"]
    built = Path(tempfile.gettempdir()) / "app.exe"
    built.write_bytes(b"")
    denied = out(call(repo, f"{built.as_posix()} && echo x > ../other/f"))
    assert denied["permissionDecision"] == "deny" and "updatedInput" not in denied


def test_codex_waits_in_the_foreground_and_is_told_how_to_stop(repo, tmp_path):
    cuda = str(env(tmp_path / "cuda", "cuda"))
    payload = {"tool_name": "exec_command", "tool_input": {"cmd": f"& '{cuda}' train.py",
                                                           "sandbox_permissions": "require_escalated"},
               "cwd": str(repo), "permission_mode": "default"}
    answer = out(codex_pretool.verdict(payload))
    assert answer["permissionDecision"] == "allow" and "run_in_background" not in answer["updatedInput"]
    command = answer["updatedInput"]["cmd"]
    assert "--codex" in command and "--escalated" in command and "--ask" in command and "--shell $PID" in command
    assert answer["updatedInput"]["sandbox_permissions"] == "require_escalated"
    never = out(codex_pretool.verdict({**payload, "permission_mode": "bypassPermissions"}))["updatedInput"]["cmd"]
    assert "--ask" not in never   # the hint only where the policy can ask


def test_the_stop_command_is_neither_queued_nor_refused(repo, tmp_path, monkeypatch):
    cuda = env(tmp_path / "cuda", "cuda")
    monkeypatch.setenv("PATH", f"{cuda.parent}{os.pathsep}{os.environ['PATH']}")   # a CUDA Python first on `PATH`
    stop = f"& '{sys.executable}' '{TOOL / 'gpu_run.py'}' --stop 3"
    answer = out(call(repo, stop, tool="exec_command", host="codex"))
    assert "updatedInput" not in answer or "--hold" not in json.dumps(answer["updatedInput"])
    assert answer.get("permissionDecision") != "deny"


def test_no_session_and_an_unwritable_mark_refuse_and_never_run_the_original(repo, tmp_path, monkeypatch):
    cuda = env(tmp_path / "cuda", "cuda").as_posix()
    monkeypatch.setattr(gpu_queue, "ancestry", lambda pid=None: (None, []))
    assert "찾지 못해" in out(call(repo, f"{cuda} x.py"))["permissionDecisionReason"]
    monkeypatch.setattr(gpu_queue, "ancestry", lambda pid=None: (native_process.identity(os.getpid()), []))
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv("WIKI_AGENT_GPU_HOME", str(blocker))   # `wrapped\<uuid>` cannot be made under a file
    monkeypatch.setenv("WIKI_AGENT_JOB", "Local\\wiki-agent-session-" + "cd" * 16)
    for host, tool in (("claude", "Bash"), ("codex", "exec_command")):
        answer = out(call(repo, f"{cuda} x.py", tool=tool, host=host))
        assert answer["permissionDecision"] == "deny" and "updatedInput" not in answer, host


def sleeper(*, orphan: bool = False) -> int:
    """A live process below this one, or (`orphan`) one whose parent has already exited: its pid."""

    if not orphan:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        return proc.pid
    middle = subprocess.run([sys.executable, "-c", "import subprocess, sys; print(subprocess.Popen([sys.executable, "
                             "'-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"],
                            capture_output=True, text=True, check=True)
    return int(middle.stdout.strip())


def ended(pid: int) -> None:
    import psutil

    try:
        psutil.Process(pid).kill()
    except psutil.Error:
        pass


def test_a_job_behind_the_sessions_own_holder_is_refused_by_descent(repo, tmp_path, monkeypatch):
    cuda = env(tmp_path / "cuda", "cuda").as_posix()
    mine, orphan = sleeper(), sleeper(orphan=True)
    try:
        load(tmp_path, monkeypatch, [{"gpu": "a", "pid": mine, "name": "python.exe"}])
        answer = out(call(repo, f"{cuda} x.py"))
        assert answer["permissionDecision"] == "deny" and f"pid {mine} python.exe" in answer["permissionDecisionReason"]
        assert "time.sleep(60)" in answer["permissionDecisionReason"]   # its command line, for the agent to act on
        load(tmp_path, monkeypatch, [{"gpu": "a", "pid": orphan, "name": "python.exe"}])
        assert "--hold" in out(call(repo, f"{cuda} x.py"))["updatedInput"]["command"]   # dropped out of the tree
    finally:
        ended(mine)
        ended(orphan)


PROBE = """
import json, os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import gpu_job
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
middle = subprocess.run([sys.executable, "-c", "import subprocess, sys; print(subprocess.Popen([sys.executable, "
                         "'-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"],
                            capture_output=True, text=True)
orphan = int(middle.stdout)
time.sleep(0.5)
pids = gpu_job.job_pids()
print(json.dumps({"pids": sorted(pids) if pids is not None else None, "me": os.getpid(), "child": child.pid,
                  "orphan": orphan}))
child.kill()
os.kill(orphan, 9)
"""


def in_job(name: str | None, job_env: str) -> dict:
    """`PROBE` run inside a job of its own, named `name`, told `WIKI_AGENT_JOB=job_env`."""

    proc = subprocess.Popen([sys.executable, "-c", PROBE, str(TOOL)], stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "WIKI_AGENT_JOB": job_env}, creationflags=process.SUSPENDED)
    job = process.contained(proc, name)
    try:
        process.resumed(proc)
        text, _ = proc.communicate(timeout=60)
        return json.loads(text)
    finally:
        process.terminated(job)


@pytest.mark.skipif(os.name != "nt", reason="Windows jobs")
def test_the_apps_named_job_is_the_sessions_own_and_another_job_is_never_read():
    name = f"Local\\wiki-agent-session-test-{os.getpid()}-{time.time_ns()}"
    found = in_job(name, name)
    assert {found["me"], found["child"], found["orphan"]} <= set(found["pids"])   # an orphan stays the session's
    other = in_job(None, name + "-absent")   # a launcher's job it runs in, the named one not there
    assert other["pids"] is None
