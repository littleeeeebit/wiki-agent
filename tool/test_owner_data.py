"""The owner's real data folders: refused in a build session on both hosts, and watched (plan 15a)."""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

import claude_pretool
import codex_pretool
import owner_data

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the folders and the watch are Windows'")


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A worktree of the repository `budget`, a Tauri app `com.example.budget` named `Budget`, and AppData
    folders of the test's own."""

    roaming, local = tmp_path / "AppData" / "Roaming", tmp_path / "AppData" / "Local"
    roaming.mkdir(parents=True)
    local.mkdir(parents=True)
    monkeypatch.setattr(owner_data, "bases", lambda: [roaming, local])
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("WIKI_AGENT_ROLE", "build")
    top = tmp_path / "budget"
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    conf = top / "src-tauri" / "tauri.conf.json"
    conf.parent.mkdir(parents=True)
    conf.write_text(json.dumps({"identifier": "com.example.budget", "productName": "Budget"}), encoding="utf-8")
    ignored = top / "node_modules" / "x" / "tauri.conf.json"
    ignored.parent.mkdir(parents=True)
    ignored.write_text(json.dumps({"identifier": "not.this"}), encoding="utf-8")
    return top


def test_the_roots_are_the_repository_and_each_tauri_name_under_both_folders(tree, tmp_path):
    names = sorted(str(p.relative_to(tmp_path / "AppData")) for p in owner_data.roots(tree))
    assert names == sorted(f"{base}\\{name}" for base in ("Roaming", "Local")
                           for name in ("budget", "com.example.budget", "Budget"))


def shell(top: Path, command: str, host: str) -> dict | None:
    if host == "claude":
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(top)}
        return claude_pretool.verdict(payload)
    return codex_pretool.verdict({"tool_name": "exec_command", "tool_input": {"cmd": command}, "cwd": str(top)})


def denied(answer: dict | None) -> str:
    out = (answer or {}).get("hookSpecificOutput") or {}
    return out.get("permissionDecisionReason", "") if out.get("permissionDecision") == "deny" else ""


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_each_spelling_of_a_root_is_refused_and_a_variable_alone_is_not(tree, tmp_path, host):
    roaming = tmp_path / "AppData" / "Roaming"
    posix = "/" + roaming.as_posix().replace(":", "", 1)
    spellings = [f"cat '{roaming}\\budget\\db.sqlite'", f"cat {roaming.as_posix()}/Budget/x",
                 f"ls {posix[0:2].lower()}{posix[2:]}/com.example.budget",
                 "type %APPDATA%\\budget\\x", "cat $LOCALAPPDATA/budget/x", "Get-Content $env:APPDATA\\Budget\\x",
                 "Get-Content ${env:LOCALAPPDATA}/com.example.budget/x", f"cat {str(roaming).upper()}\\BUDGET\\x"]
    for command in spellings:
        reason = denied(shell(tree, command, host))
        assert "주인의 실제 데이터 폴더" in reason, command
    for command in ("echo $APPDATA", "ls %LOCALAPPDATA%", f"cat {roaming}\\budgetary\\x", "cat budget/x",
                    f"cat {roaming}\\budget-tools\\x", f"cat {roaming}\\budget_2\\x"):   # other names
        assert not denied(shell(tree, command, host)), command
    # Wide, by the owner's choice: quotes dropped, no shell grammar, so these are all refused, a sibling whose
    # name goes on after punctuation included.
    for command in (f"cat '{roaming}\\Budget.\\x'", f'type "{roaming}\\budget. "', f"dir {roaming}\\Budget. /s",
                    f"cd {roaming}\\budget&&dir", 'cat "$LOCALAPPDATA"/budget/x',
                    f"Get-ChildItem -Path {roaming}\\budget,C:\\work", f'type "{roaming}\\Budget Notes\\x"',
                    f"cat '{roaming}\\Budget&Notes\\x'"):
        assert "주인의 실제 데이터 폴더" in denied(shell(tree, command, host)), command


def test_an_argv_list_and_a_patchs_text_naming_a_root_are_refused(tree, tmp_path, monkeypatch):
    spaced = tmp_path / "App Data"   # a base whose name has a space
    spaced.mkdir()
    monkeypatch.setattr(owner_data, "bases", lambda: [spaced])
    argv = {"tool_name": "Bash", "tool_input": {"command": ["cat", str(spaced / "budget" / "db.sqlite")]},
            "cwd": str(tree)}
    assert "주인의 실제 데이터 폴더" in denied(owner_data.verdict(argv))
    patch = f"*** Begin Patch\n*** Add File: {tree / 'notes.md'}\n+see {spaced / 'budget'}\n*** End Patch"
    assert "주인의 실제 데이터 폴더" in denied(codex_pretool.verdict(
        {"tool_name": "apply_patch", "tool_input": {"input": patch}, "cwd": str(tree)}))


def test_a_base_at_a_drive_or_share_root_is_matched_by_its_absolute_path():
    for base in (Path("D:\\"), Path("\\\\server\\share\\")):
        found = [base / "budget"]
        assert owner_data.named(f"cat {base / 'budget' / 'db.sqlite'}", found) == found
        assert owner_data.named(f"cat {base / 'budgetary' / 'x'}", found) == []


def test_a_path_is_matched_as_win32_reads_it_and_a_share_only_at_its_start():
    for root in (Path(r"C:\fixture\AppData\Local\Owner's Budget"), Path(r"C:\fixture\O'Connor\AppData\Local\Budget")):
        assert owner_data.named(str(root / "settings.json"), [root]) == [root]   # an apostrophe in the root
    root = Path(r"C:\fixture\AppData\Local\Budget")
    for spelling in (r"\.\Budget\x", r"\Other\..\Budget\x", r"\.\.\Budget.\x", r"\\Budget\x"):
        assert owner_data.named(str(root.parent) + spelling, [root]) == [root], spelling
    share = Path(r"\\fileserver\profiles\localdata\Budget")
    assert owner_data.named(str(share / "fixture.json"), [share]) == [share]
    assert owner_data.named(f"+see {share}", [share]) == [share]   # a patch line
    assert owner_data.named(r"D:\work\fileserver\profiles\localdata\Budget\fixture.json", [share]) == []
    assert owner_data.named(f'Get-Item -LiteralPath:"{share}"', [share]) == [share]
    # Two paths on one line: folding one never hides the other.
    assert owner_data.named(fr"+See {root} and work\..\notes.md", [root]) == [root]
    assert owner_data.named(fr'Get-ChildItem -Path "{root}","work\..\notes.md"', [root]) == [root]
    # Git Bash's `/c/` only at a path's start; a dot before a one-letter folder is a `.` component.
    assert owner_data.named(r"D:\work\Reports (draft)\c\fixture\AppData\Local\Budget\x.json", [root]) == []
    assert owner_data.named("cat /c/fixture/AppData/Local/Budget/x.json", [root]) == [root]
    one = Path(r"C:\fixture\AppData\L\Budget")
    assert owner_data.named(r"C:\fixture\AppData\.\L\Budget\fixture.json", [one]) == [one]
    # The base's own folders may be spelled any way Win32 reads them: `..` inside it, a patch line's marker,
    # the extended share prefix, a trailing dot on the configured base, a `cd` into it and then a relative name.
    for spelling in (r"C:\fixture\scratch\..\AppData\Local\Budget\x.json", "+/c/fixture/AppData/Local/Budget",
                     fr'Set-Location "{root.parent}"; Get-ChildItem .\Budget',
                     r"Set-Location $env:LOCALAPPDATA; Get-ChildItem .\Budget"):
        assert owner_data.named(spelling, [root]) == [root], spelling
    assert owner_data.named(r"C:.\fixture\AppData\Local\Budget\x.json", [root]) == []   # relative to C:'s folder
    extended = Path(r"\\?\UNC\fileserver\profiles\localdata\Budget")
    for path in (f"+{share}", str(extended / "fixture.json")):
        assert owner_data.named(path, [share]) == [share], path
    assert owner_data.named(str(extended / "fixture.json"), [extended]) == [extended]
    assert owner_data.named(r"\\fileserver.backup.example\profiles\localdata\Budget\x.json", [share]) == []
    assert owner_data.named(f'+APP_DIR = r"{root}"', [root]) == [root]   # a raw string's prefix
    assert owner_data.named("Get-ChildItem ${env:APPDATA-BACKUP}/Budget", [root]) == []   # another variable
    assert owner_data.named("Get-ChildItem ${env:LOCALAPPDATA}/Budget", [root]) == [root]
    # A quoted value starts a path, inside a JSON array or after a raw string's prefix.
    for line, found in (('+{"roots":["//fileserver/profiles/localdata/Budget"]}', share),
                        (f'+APP_DIR = r"{share}"', share), ('+{"roots":["/c/fixture/AppData/Local/Budget"]}', root)):
        assert owner_data.named(line, [found]) == [found], line
    owners = Path(r"C:\fixture\AppData\Local\Owner's Budget")   # PowerShell doubles a quoted apostrophe
    assert owner_data.named(r"Get-ChildItem -LiteralPath 'C:\fixture\AppData\Local\Owner''s Budget'",
                            [owners]) == [owners]
    assert owner_data.named(r"D:\work\Writers'\c\fixture\AppData\Local\Budget\x.json", [root]) == []
    assert owner_data.named('cat "/c/fixture/AppData/Local/Budget/x.json"', [root]) == [root]
    my = Path(r"C:\fixture\AppData\Local\My Budget")   # a quoted suffix joined to the drive
    assert owner_data.named('cat C:"/fixture/AppData/Local/My Budget/x.json"', [my]) == [my]
    assert owner_data.named('cat C:".\\fixture\\AppData\\Local\\My Budget\\x.json"', [my]) == []
    assert owner_data.named('mkdir -p "$PWD/.scratch/$$APPDATA/Budget"', [root]) == []   # Bash's PID, then text
    assert owner_data.named('mkdir -p "$$$APPDATA/Budget"', [root]) == [root]   # the PID, then the variable
    dotted = Path(r"C:\fixture\RedirectedData.\Budget")
    assert owner_data.named(r"C:\fixture\RedirectedData\Budget\x.json", [dotted]) == [dotted]


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_a_redirected_local_folder_keeps_its_variable_refusal(tree, tmp_path, monkeypatch, host):
    redirected = tmp_path / "RedirectedData"   # the known Local folder and the variable both point here
    redirected.mkdir()
    monkeypatch.setattr(owner_data, "bases", lambda: [redirected])
    monkeypatch.setenv("LOCALAPPDATA", str(redirected))
    for command in ("cat $LOCALAPPDATA/budget/x", "Get-Content ${env:LOCALAPPDATA}\\com.example.budget\\x"):
        assert "주인의 실제 데이터 폴더" in denied(shell(tree, command, host)), command
    assert not denied(shell(tree, "ls $LOCALAPPDATA", host))


def test_a_file_already_at_a_roots_path_leaves_the_window_clean(tree, tmp_path):
    (tmp_path / "AppData" / "Local" / "com.example.budget").write_text("x", encoding="utf-8")   # untouched
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    assert watch.settled()["state"] == "clean" and watch.close()["state"] == "clean"


def test_a_file_at_a_roots_path_replaced_by_a_folder_is_changed(tree, tmp_path):
    root = tmp_path / "AppData" / "Local" / "com.example.budget"
    root.write_text("x", encoding="utf-8")
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    root.unlink()
    root.mkdir()
    (root / "db.sqlite").write_text("x", encoding="utf-8")
    assert watch.settled()["state"] == "changed" and watch.close()["state"] == "changed"


def test_a_long_name_with_a_tilde_is_not_taken_for_a_short_one(tmp_path, monkeypatch):
    roaming, local = tmp_path / "AppData" / "Roaming", tmp_path / "AppData" / "Local"
    roaming.mkdir(parents=True)
    local.mkdir()
    monkeypatch.setattr(owner_data, "bases", lambda: [roaming, local])
    top = tmp_path / "budget~2026-tools"   # a checkout's own name, its folders absent
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    watch = owner_data.Watch(owner_data.roots(top), top)
    assert watch.close()["state"] == "clean"


@pytest.mark.parametrize("name", ["BUDGET~1", "BUDGET~1 ", "BUDGET~1."])   # Win32 drops the trailing run
def test_a_name_in_short_form_is_incomplete(tree, name):
    conf = tree / "src-tauri" / "tauri.conf.json"
    conf.write_text(json.dumps({"identifier": name}), encoding="utf-8")   # may stand for a long name
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    result = watch.close()
    assert result["state"] == "incomplete" and "짧은 이름 꼴" in owner_data.reason(result)


@pytest.mark.parametrize("name", ["My App~1", "Budget~1.a b"])
def test_a_long_name_that_looks_short_stays_clean(tree, name):
    conf = tree / "src-tauri" / "tauri.conf.json"
    conf.write_text(json.dumps({"productName": name}), encoding="utf-8")   # a space: never 8.3
    assert owner_data.Watch(owner_data.roots(tree), tree).close()["state"] == "clean"


def test_a_name_win32_stores_under_another_spelling_is_still_watched(tree, tmp_path):
    local = tmp_path / "AppData" / "Local"
    conf = tree / "src-tauri" / "tauri.conf.json"
    conf.write_text(json.dumps({"identifier": "Spending."}), encoding="utf-8")   # no folder by it yet
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    (local / "Spending").mkdir()   # the folder Win32 stores for `Spending.`
    (local / "Spending" / "db.sqlite").write_text("x", encoding="utf-8")
    k = owner_data._k32()
    assert owner_data._file_id(k, local / "Spending.") == owner_data._file_id(k, local / "Spending") is not None
    states = watch.settled()["state"], watch.close()["state"]
    assert "clean" not in states
    assert "주인의 실제 데이터 폴더" in denied(shell(tree, f"cat {local}\\Spending\\db.sqlite", "claude"))


def test_an_edit_inside_a_root_is_refused_only_in_a_build_session(tree, tmp_path, monkeypatch):
    target = tmp_path / "AppData" / "Local" / "Budget" / "settings.json"
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(target), "content": "{}"}, "cwd": str(tree)}
    assert "주인의 실제 데이터 폴더" in denied(claude_pretool.verdict(payload))
    patch = f"*** Begin Patch\n*** Add File: {target}\n+{{}}\n*** End Patch"
    assert "주인의 실제 데이터 폴더" in denied(codex_pretool.verdict(
        {"tool_name": "apply_patch", "tool_input": {"input": patch}, "cwd": str(tree)}))
    monkeypatch.delenv("WIKI_AGENT_ROLE")
    assert owner_data.verdict(payload) is None   # the owner's own sessions are never refused this


def test_a_file_tools_path_is_read_exactly_as_one_windows_path(tree, tmp_path):
    local = tmp_path / "AppData" / "Local"

    def write(path):
        return owner_data.verdict({"tool_name": "Edit", "tool_input": {"file_path": str(path)}, "cwd": str(tree)})

    for path in (local / "Budget" / "x.json", f"{local}\\Other\\..\\Budget.\\x.json", f"{local}\\.\\BUDGET\\x",
                 "\\\\?\\" + str(local / "Budget" / "x")):
        assert "주인의 실제 데이터 폴더" in denied(write(path)), path
    relative = os.path.relpath(local / "Budget" / "x.json", tree)   # relative to the session's folder
    assert "주인의 실제 데이터 폴더" in denied(write(relative)), relative
    # Literal folder names never start a second path, and a sibling is another folder.
    for path in (f"D:\\work\\Reports for R'\\c\\{str(local)[3:]}\\Budget\\x.json",
                 f"D:\\work\\Reports (draft)'\\c\\{str(local)[3:]}\\Budget\\x.json",
                 local / "Budget Notes" / "x", local / "Budgetary" / "x"):
        assert write(path) is None, path


def test_a_file_path_is_decided_by_its_own_spelling_alone(monkeypatch):
    root, work = Path(r"C:\fixture\AppData\Local\Budget"), Path(r"C:\work")
    monkeypatch.setattr(owner_data.os.path, "realpath", None)   # no file system call is made
    assert owner_data.within("\\\\?\\" + str(root / "x.json"), [root], work) == [root]
    assert owner_data.within(r"\c\fixture\AppData\Local\Budget\x.json", [root], Path(r"D:\work")) == []   # D:\c
    assert owner_data.within("/c/fixture/AppData/Local/Budget/x.json", [root], Path(r"D:\work")) == [root]
    share = Path(r"\\fileserver\profiles\localdata\Budget")
    for prefix in ("\\\\?\\UNC\\", "\\\\?\\unc\\", "\\\\.\\UNC\\"):
        assert owner_data.within(prefix + r"fileserver\profiles\localdata\Budget\x", [share], work) == [share]
    assert owner_data.within("\\\\.\\" + str(root / "x.json"), [root], work) == [root]   # the device form
    assert owner_data.within("\\\\?\\" + str(root) + ".\\x.json", [root], work) == []   # `Budget.` as written
    assert owner_data.within(str(root) + ".\\x.json", [root], work) == [root]   # Win32 drops its dot
    strasse = Path(r"C:\fixture\AppData\Local\Strasse")
    assert owner_data.within(r"C:\fixture\AppData\Local\Straße\x", [strasse], work) == []   # two names to Windows
    assert owner_data.within(r"C:\FIXTURE\appdata\LOCAL\strasse\x", [strasse], work) == [strasse]
    index = Path(r"C:\fixture\AppData\Local\Index")
    assert owner_data.within(r"C:\fixture\AppData\Local\ındex\x", [index], work) == []   # dotless ı is its own


def test_the_watch_says_clean_changed_or_incomplete(tree, tmp_path):
    found = owner_data.roots(tree)
    db = found[0]
    db.mkdir()
    watch = owner_data.Watch(found)
    assert watch.result()["state"] == "clean"
    (db / "nested").mkdir()
    (db / "nested" / "data.db").write_text("x", encoding="utf-8")
    until(lambda: watch.result()["state"] == "changed")
    result = watch.close()
    assert any(p.endswith("data.db") for p in result["paths"]) and len(result["paths"]) <= owner_data.MOST
    assert "data.db" in owner_data.reason(result) and watch.close() == result   # a second close says it again
    assert owner_data.reason(owner_data.Watch(found).close()) == ""
    missing = [tmp_path / "gone" / "budget"]   # no folder to watch from: never taken for clean
    incomplete = owner_data.Watch(missing).close()
    assert incomplete["state"] == "incomplete" and "감시하지 못했다" in owner_data.reason(incomplete)


def test_a_read_of_a_folder_changed_before_the_window_is_no_change(tree):
    """Observed 2026-11-30: a trial failed on the owner's `librosa\\util\\__pycache__`, nothing in it written since
    11-26. NTFS copies a folder's time into its parent's listing lazily, and a later read reports it."""

    found = owner_data.roots(tree)
    cache = found[0] / "venv" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "m.pyc").write_bytes(b"x")
    time.sleep(1.5)
    (cache / "m.pyc.tmp").write_bytes(b"y")   # a pyc write that failed: the folder's time moves, its files do not
    (cache / "m.pyc.tmp").unlink()
    time.sleep(1.5)
    watch = owner_data.Watch(found)
    os.listdir(cache)
    (cache / "m.pyc").read_bytes()
    assert watch.settled()["state"] == "clean"
    (cache / "new.pyc").write_bytes(b"z")   # a write inside still counts, by its own name
    until(lambda: watch.result()["state"] == "changed")
    assert any(p.endswith("new.pyc") for p in watch.close()["paths"])


def test_a_write_finished_before_a_read_is_in_that_read(tree):
    found = owner_data.roots(tree)
    found[0].mkdir()
    for i in range(20):   # no wait between the write and the read: the read takes what was delivered first
        watch = owner_data.Watch(found)
        (found[0] / f"f{i}").write_text("x", encoding="utf-8")
        assert watch.settled()["state"] == "changed", i
        watch.close()


def test_a_failed_wait_is_never_taken_for_a_clean_window(tree, monkeypatch):
    real = owner_data._k32

    class Failing:   # the kernel, but every wait fails
        def __init__(self):
            self.k = real()

        def __getattr__(self, name):
            return getattr(self.k, name)

        def WaitForMultipleObjects(self, *args):  # noqa: N802 -- the kernel's own name
            return 0xFFFFFFFF   # WAIT_FAILED

    monkeypatch.setattr(owner_data, "_k32", Failing)
    watch = owner_data.Watch(owner_data.roots(tree))
    until(lambda: watch.result()["state"] == "incomplete")
    result = watch.close()
    assert result["state"] == "incomplete" and "감시가 멈췄다" in owner_data.reason(result)


def test_a_failed_wait_at_a_checkpoint_is_never_taken_for_caught_up(tree, monkeypatch):
    real = owner_data._k32

    class Failing:   # the kernel, but the tree watch sees a sync only between batches, and its checkpoint fails
        def __init__(self):
            self.k, self.handles, self.events = real(), set(), set()

        def __getattr__(self, name):
            return getattr(self.k, name)

        def CreateFileW(self, path, *rest):  # noqa: N802 -- the kernel's own name
            handle = self.k.CreateFileW(path, *rest)
            if path == str(tree):
                self.handles.add(handle)
            return handle

        def ReadDirectoryChangesW(self, handle, *rest):  # noqa: N802
            if handle in self.handles:
                self.events.add(rest[-2]._obj.event)
            return self.k.ReadDirectoryChangesW(handle, *rest)

        def WaitForMultipleObjects(self, n, handles, *rest):  # noqa: N802
            return self.k.WaitForMultipleObjects(2 if handles[0] in self.events else n, handles, *rest)

        def WaitForSingleObject(self, handle, ms):  # noqa: N802
            return 0xFFFFFFFF if ms == 100 else self.k.WaitForSingleObject(handle, ms)

    monkeypatch.setattr(owner_data, "_k32", Failing)
    watch, going = owner_data.Watch(owner_data.roots(tree), tree), threading.Event()
    out = tree / "target" / "debug"
    out.mkdir(parents=True)
    writer = threading.Thread(target=lambda: [(out / "o.rlib").write_bytes(b"x") for _ in iter(going.is_set, True)])
    writer.start()
    try:
        time.sleep(0.3)   # a stream: the sync is seen between batches, and the checkpoint's wait fails
        result = watch.settled()
    finally:
        going.set()
        writer.join(10)
    assert result["state"] == "incomplete" and "감시가 멈췄다" in owner_data.reason(result)
    watch.close()


def test_a_read_that_completes_while_the_close_cancels_it_is_still_read(tree, tmp_path, monkeypatch):
    local, real = tmp_path / "AppData" / "Local", owner_data._k32

    class Late:   # the kernel, but the base watch's cancel comes too late: its read completes instead
        def __init__(self):
            self.k, self.handles = real(), set()

        def __getattr__(self, name):
            return getattr(self.k, name)

        def CreateFileW(self, path, *rest):  # noqa: N802
            handle = self.k.CreateFileW(path, *rest)
            if path == str(local):
                self.handles.add(handle)
            return handle

        def CancelIoEx(self, handle, overlapped):  # noqa: N802
            return True if handle in self.handles else self.k.CancelIoEx(handle, overlapped)

    monkeypatch.setattr(owner_data, "_k32", Late)
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    closing = threading.Thread(target=lambda: setattr(closing, "result", watch.close()))
    closing.start()
    time.sleep(0.3)   # the close has asked every watch to stop
    (local / "com.example.budget").mkdir()   # a protected root made as the base watch's read is ended
    closing.join(15)
    assert closing.result["state"] == "changed"


def test_a_watched_base_folder_cannot_be_replaced_during_the_window(tree, tmp_path):
    local, appdata = tmp_path / "AppData" / "Local", tmp_path / "AppData"
    watch = owner_data.Watch(owner_data.roots(tree), tree)   # `com.example.budget` has no folder yet
    try:   # neither the base nor its parent moves aside, so no other folder takes its path, restored or not
        for folder in (local, appdata):
            with pytest.raises(OSError):
                folder.rename(folder.with_name(folder.name + "-aside"))
        (local / "com.example.budget").mkdir()   # inside it, everything still changes and is seen
    finally:
        result = watch.close()
    assert result["state"] == "changed"
    local.rename(local.with_name("Local-aside"))   # the hold ends with the window


def junctioned(tmp_path, monkeypatch):
    """The Local base as a junction naming `first`, a `second` folder, and `link(target)` to name another."""

    first, second, local = tmp_path / "first", tmp_path / "second", tmp_path / "Junction" / "Local"
    first.mkdir()
    second.mkdir()
    local.parent.mkdir()

    def link(target):
        subprocess.run(["cmd", "/c", "mklink", "/J", str(local), str(target)], check=True, capture_output=True)
    link(first)
    monkeypatch.setattr(owner_data, "bases", lambda: [tmp_path / "AppData" / "Roaming", local])
    return first, second, local, link


@pytest.mark.parametrize("left", [True, False])   # the junction left on the new folder, or put back before the read
def test_a_base_reached_through_a_junction_named_elsewhere_is_incomplete(tree, tmp_path, monkeypatch, left):
    first, second, local, link = junctioned(tmp_path, monkeypatch)
    watch = owner_data.Watch(owner_data.roots(tree), tree)   # `com.example.budget` has no folder yet
    os.rmdir(local)   # the junction itself, not the folder the watch holds
    link(second)
    (local / "com.example.budget").mkdir()   # the product's folder, reached through the configured path
    if not left:
        os.rmdir(local)
        link(first)
    result = watch.close()
    os.rmdir(local)
    # Left on the new folder, the window is refused (the base named elsewhere, and the root there now). Put back,
    # the owner's folder the path names at both reads was watched throughout, and the write went elsewhere.
    assert result["state"] != "clean" if left else \
        result["state"] == "clean" and not (first / "com.example.budget").exists()


def test_a_base_whose_junction_named_another_folder_as_its_watch_started_is_incomplete(tree, tmp_path, monkeypatch):
    first, second, local, link = junctioned(tmp_path, monkeypatch)
    start = owner_data.Watch._start

    def elsewhere(self, folder, mode):   # the junction names the second folder only while this watch opens
        if folder != local:
            return start(self, folder, mode)
        os.rmdir(local)
        link(second)
        start(self, folder, mode)
        os.rmdir(local)
        link(first)
    monkeypatch.setattr(owner_data.Watch, "_start", elsewhere)
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    (first / "com.example.budget").mkdir()   # the owner's folder, which the path names all through the window
    result = watch.close()
    os.rmdir(local)
    assert result["state"] != "clean"


def test_a_root_whose_junction_target_is_replaced_is_incomplete(tree, tmp_path):
    target, local = tmp_path / "target", tmp_path / "AppData" / "Local"
    target.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(local / "com.example.budget"), str(target)], check=True,
                   capture_output=True)
    watch = owner_data.Watch(owner_data.roots(tree), tree)   # the root is a junction in an ordinary base
    target.rename(tmp_path / "target-aside")   # the folder its watch holds, moved away outside the base
    target.mkdir()   # another at the same path: the junction, unchanged, names it
    (local / "com.example.budget" / "settings.json").write_text("{}", encoding="utf-8")
    result = watch.close()
    os.rmdir(local / "com.example.budget")
    assert result["state"] == "incomplete" and "가리키는 폴더가" in owner_data.reason(result)


def test_a_base_spelled_with_the_extended_prefix_reads_as_itself(tree, tmp_path, monkeypatch):
    roaming, local = tmp_path / "AppData" / "Roaming", tmp_path / "AppData" / "Local"
    monkeypatch.setattr(owner_data, "bases", lambda: [roaming, Path("\\\\?\\" + str(local))])
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    assert watch.settled()["state"] == "clean" and watch.close()["state"] == "clean"


def cased(folder: Path) -> Path:
    """`folder`, made case-sensitive, or the test skipped where the volume makes none."""

    folder.mkdir(parents=True, exist_ok=True)
    if subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", str(folder), "enable"], capture_output=True).returncode:
        pytest.skip("this volume makes no case-sensitive folder")
    return folder


def test_a_config_moved_to_a_folder_differing_only_in_case_is_incomplete(tree, tmp_path, monkeypatch):
    base = cased(tmp_path / "Cased")
    (base / "Original").mkdir()
    (base / "original").mkdir()   # both the owner's, both there before the window
    monkeypatch.setattr(owner_data, "bases", lambda: [base])
    conf = tree / "src-tauri" / "tauri.conf.json"
    conf.write_text(json.dumps({"identifier": "Original"}), encoding="utf-8")
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    conf.write_text(json.dumps({"identifier": "original"}), encoding="utf-8")   # kept on disk
    (base / "original" / "settings.json").write_text("{}", encoding="utf-8")
    states = watch.settled()["state"], watch.close()["state"]
    assert states == ("incomplete", "incomplete")


def test_bases_differing_only_in_case_are_both_kept(tmp_path, monkeypatch):
    parent = cased(tmp_path / "Cased")
    (parent / "Local").mkdir()
    (parent / "local").mkdir()
    monkeypatch.setattr(owner_data, "known", lambda which: parent / ("Local" if which == owner_data.LOCAL else "Roaming"))
    monkeypatch.setenv("APPDATA", str(parent / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(parent / "local"))
    assert [b.name for b in owner_data.bases()] == ["Roaming", "Local", "local"]


def test_a_junction_moved_to_a_folder_differing_only_in_case_is_incomplete(tree, tmp_path, monkeypatch):
    first, second, local, link = junctioned(tmp_path, monkeypatch)
    folders = cased(tmp_path / "cased")
    (folders / "Original").mkdir()
    (folders / "original").mkdir()
    os.rmdir(local)
    link(folders / "Original")
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    os.rmdir(local)
    link(folders / "original")   # left there: the path now leads to the other folder
    (local / "com.example.budget").mkdir()
    states = watch.settled()["state"], watch.close()["state"]
    os.rmdir(local)
    assert "clean" not in states


def test_a_root_named_during_the_window_is_covered(tree, tmp_path):
    local, conf = tmp_path / "AppData" / "Local", tree / "src-tauri" / "tauri.conf.json"
    watch = owner_data.Watch(owner_data.roots(tree))
    conf.write_text(json.dumps({"identifier": "com.example.renamed"}), encoding="utf-8")   # the turn renames the app
    (local / "com.example.renamed").mkdir()   # and its program makes its data folder
    result = watch.settled(owner_data.roots(tree))
    assert result["state"] == "changed" and any(r.endswith("com.example.renamed") for r in result["roots"])
    watch.close()
    (local / "com.example.older").mkdir()   # a name whose folder was there before the window: never watched inside
    watch = owner_data.Watch(owner_data.roots(tree))
    conf.write_text(json.dumps({"identifier": "com.example.older"}), encoding="utf-8")
    assert watch.close(owner_data.roots(tree))["state"] == "incomplete"
    watch = owner_data.Watch(owner_data.roots(tree))   # a name whose folder never came: nothing to see
    conf.write_text(json.dumps({"identifier": "com.example.never"}), encoding="utf-8")
    assert watch.close(owner_data.roots(tree))["state"] == "clean"


def test_a_name_used_only_between_two_reads_is_never_taken_for_clean(tree, tmp_path):
    local, conf = tmp_path / "AppData" / "Local", tree / "src-tauri" / "tauri.conf.json"
    original = conf.read_text(encoding="utf-8")
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    conf.write_text(json.dumps({"identifier": "com.example.trial"}), encoding="utf-8")   # a smoke test's name
    (local / "com.example.trial").mkdir()   # its program's data folder, made before or after the read
    # The read only has to come before the restore, as a build of the name takes longer than it does.
    until(lambda: any(r.endswith("com.example.trial") for r in watch.result()["roots"]))
    conf.write_text(original, encoding="utf-8")   # restored before the check reads anything
    result = watch.settled()
    assert result["state"] != "clean" and any(r.endswith("com.example.trial") for r in result["roots"])
    watch.close()
    older = local / "com.example.older"   # a name whose folder and settings were there before the window
    older.mkdir()
    (older / "settings.json").write_text("{}", encoding="utf-8")
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    conf.write_text(json.dumps({"identifier": "com.example.older"}), encoding="utf-8")
    (older / "settings.json").write_text('{"x": 1}', encoding="utf-8")   # run under it before any watch of its own
    until(lambda: str(older) in watch.result()["roots"])
    conf.write_text(original, encoding="utf-8")
    result = watch.close()
    assert result["state"] == "incomplete" and "com.example.older" in owner_data.reason(result)


class Kernel:
    """kernel32, with every read of one folder's watch delivering an overflow (`overflow`), or held until `go`
    is set, as a delivery that comes late."""

    def __init__(self, k, folder: Path, overflow: bool):
        self.k, self.folder, self.handles, self.overflow, self.go = k, str(folder), set(), overflow, threading.Event()

    def __getattr__(self, name):
        return getattr(self.k, name)

    def CreateFileW(self, path, *rest):
        handle = self.k.CreateFileW(path, *rest)
        if path == self.folder:
            self.handles.add(handle)
        return handle

    def GetOverlappedResult(self, handle, overlapped, size, wait):
        if not wait and handle in self.handles and not self.overflow:
            self.go.wait(30)
        ok = self.k.GetOverlappedResult(handle, overlapped, size, wait)
        if ok and not wait and handle in self.handles and self.overflow:
            size._obj.value = 0
        return ok


def kernel(tree, monkeypatch, overflow: bool) -> Kernel:
    held = Kernel(owner_data._k32(), tree, overflow)
    monkeypatch.setattr(owner_data, "_k32", lambda: held)
    return held


def test_a_config_changed_while_the_trees_notices_were_lost_is_incomplete(tree, tmp_path, monkeypatch):
    conf = tree / "src-tauri" / "tauri.conf.json"
    kernel(tree, monkeypatch, overflow=True)
    (tmp_path / "AppData" / "Local" / "budget").mkdir()
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    time.sleep(0.05)   # the config was written before the window
    (tree / "build.log").write_text("x", encoding="utf-8")   # a build's own write, lost with the rest
    assert watch.settled()["state"] == "clean"   # no config changed: an overflow alone refuses nothing
    conf.write_text(conf.read_text(encoding="utf-8") + "\n", encoding="utf-8")   # the same names, as now
    result = watch.settled()
    assert result["state"] == "incomplete" and "다 알 수 없다" in owner_data.reason(result)
    (tmp_path / "AppData" / "Local" / "budget" / "cache.bin").write_text("x", encoding="utf-8")
    assert watch.close()["state"] == "changed"   # the watch went on


def test_a_stream_of_a_builds_writes_never_holds_up_a_read_or_the_close(tree):
    watch, going = owner_data.Watch(owner_data.roots(tree), tree), threading.Event()
    out = tree / "target" / "debug"
    out.mkdir(parents=True)

    def build():   # a build's own writes, without a pause, for the whole read and close
        i = 0
        while not going.is_set():
            (out / f"o{i % 50}.rlib").write_bytes(b"x" * 64)
            i += 1
    writer = threading.Thread(target=build)
    writer.start()
    try:
        time.sleep(0.3)
        began = time.monotonic()
        assert watch.settled()["state"] == "clean" and time.monotonic() - began < 5
        began = time.monotonic()
        assert watch.close()["state"] == "clean" and time.monotonic() - began < 5
    finally:
        going.set()
        writer.join(10)


def test_the_names_taken_are_the_ones_in_the_bytes_kept(tree, tmp_path, monkeypatch):
    conf = tree / "src-tauri" / "tauri.conf.json"
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    # The file is saved again between the read of its bytes and anything that would read it a second time.
    monkeypatch.setattr(owner_data, "_state", lambda c: (json.dumps({"identifier": "com.example.first"}).encode(), 1))
    watch._reread(conf)
    assert str(tmp_path / "AppData" / "Local" / "com.example.first") in watch.close()["roots"]


def test_a_name_given_and_taken_back_before_its_notice_is_read_is_incomplete(tree, monkeypatch):
    conf = tree / "src-tauri" / "tauri.conf.json"
    original, held = conf.read_text(encoding="utf-8"), kernel(tree, monkeypatch, overflow=False)
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    time.sleep(0.05)   # the config was written before the window
    conf.write_text(json.dumps({"identifier": "com.example.trial"}), encoding="utf-8")
    conf.write_text(original, encoding="utf-8")   # restored before the notice is read
    held.go.set()
    result = watch.close()
    assert result["state"] == "incomplete" and "다 알 수 없다" in owner_data.reason(result)
    # A config made and removed before its notice is read, in a folder nobody watched for it.
    held.go.clear()
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    other = tree / "second" / "tauri.conf.json"
    other.parent.mkdir()
    other.write_text(json.dumps({"identifier": "com.example.second"}), encoding="utf-8")
    other.unlink()
    held.go.set()
    assert watch.close()["state"] == "incomplete"


def test_an_ordinary_config_edit_beside_another_programs_folder_stays_clean(tree, tmp_path):
    local, conf = tmp_path / "AppData" / "Local", tree / "src-tauri" / "tauri.conf.json"
    watch = owner_data.Watch(owner_data.roots(tree), tree)
    value = json.loads(conf.read_text(encoding="utf-8"))
    conf.write_text(json.dumps({**value, "app": {"windows": [{"width": 900}]}}), encoding="utf-8")   # same names
    (local / "elsewhere").mkdir()   # another program's folder: no name this tree ever gave
    assert watch.close()["state"] == "clean"


def test_off_windows_nothing_is_watched_and_nothing_is_claimed(monkeypatch):
    monkeypatch.setattr(owner_data, "_k32", lambda: pytest.fail("the Windows watch was started"))
    with monkeypatch.context() as m:
        m.setattr(owner_data.os, "name", "posix")
        watch = owner_data.Watch([])
    assert watch.settled()["state"] == "clean" and watch.close()["state"] == "clean"


@pytest.mark.parametrize("change", ["created", "replaced", "removed"])
def test_a_root_itself_created_replaced_or_removed_is_a_change(tree, change):
    found = owner_data.roots(tree)
    root = found[1]
    if change != "created":
        root.mkdir()
    watch = owner_data.Watch(found)
    if change == "created":
        root.mkdir()
    elif change == "replaced":
        shutil.rmtree(root)
        root.mkdir()
    else:
        root.rmdir()
    until(lambda: watch.result()["state"] == "changed")
    assert watch.close()["state"] == "changed"


def until(test, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < deadline, "never happened"
        time.sleep(0.05)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_approved_agent_folder_and_other_drive_repo_cache_are_allowed_while_traversal_and_roots_stay_denied(
        tree, tmp_path, monkeypatch, host):
    local = tmp_path / "AppData" / "Local"
    agent = local / "wiki-agent-data" / "oneshot" / "spec-budget" / "measure-app" / "agent"
    agent.mkdir(parents=True)
    monkeypatch.setattr(owner_data, "agent_folder", lambda _tree: str(agent))
    cache = "D:/wiki-agent-data/budget/model-cache"
    posix_agent = "/" + agent.as_posix().replace(":", "", 1)
    for command in (
        f'python scripts/prepare_models.py --data "{agent.as_posix()}" --cache "{cache}"',
        f'python scripts/prepare_models.py --data "{agent.as_posix()}/model-setup" --cache "{cache}"',
        f'python scripts/prepare_models.py --data "{agent}" --cache "{cache}"',
        f'python scripts/prepare_models.py --data "{posix_agent[0:2].lower()}{posix_agent[2:]}" --cache "{cache}"',
    ):
        assert not denied(shell(tree, command, host)), command
    for blocked in (
        f'python scripts/prepare_models.py --data "{agent.as_posix()}/../../../../budget" --cache "{cache}"',
        f'cd "{agent.as_posix()}"; cd ../../../..; ls budget',
        f'python scripts/prepare_models.py --data "{agent.as_posix()}" --other "{(local / "budget").as_posix()}"',
        f'cat "{(local / "budget" / "db.sqlite").as_posix()}"',
    ):
        assert "주인의 실제 데이터 폴더" in denied(shell(tree, blocked, host)), blocked
