"""oneshot step 7f1: the round on the owner's phone before R3 (`docs/plans/oneshot/7-android.md`, "Before R3 —
one round on the owner's phone").

A fake handset stands in for `adb` behind the run's own USB server: it lists phones by serial, holds the
packages installed on it, and answers the commands the round sends. `android_phone.serve` is replaced by a
context that only writes the server's record, so `bind` and the serial each device command names are real.
"""

import json
import re
import shlex
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import android_owned
import android_phone
from main import oneshot_brief as brief, oneshot_build, oneshot_critique as critique, oneshot_device as device, \
    oneshot_phone as phone_round, oneshot_review as review, oneshot_spec
from test_main import no_machine_settings  # noqa: F401 — isolate the spec store per test
from test_oneshot_device import (DEVICE, PKG, Phone, android_build, clean_app, phone)  # noqa: F401 — fixtures
from test_oneshot_front_build import git, o, spec, staged  # noqa: F401 — `staged` is a fixture
from test_oneshot_spec import world  # noqa: F401 — the temporary worktree's fixture

SERIAL, OTHER = "R5CR10ABCDE", "R3CN20XYZ"
WIFI, MDNS = "192.168.1.50:41221", "adb-xxx._adb-tls-connect._tcp"
TESTS = DEVICE["tests"]["runner"].split("/")[0]


class Handset(Phone):
    """The phones the run's server lists, and what is installed on the one each command names."""

    def __init__(self, screens):
        super().__init__(screens)
        self.phones = {SERIAL: ("device", "SM_G991N"), OTHER: ("device", "Pixel_8")}
        # What is installed: each package with the SHA-256 of the APK it was installed from.
        self.present, self.addressed, self.locked, self.gone, self.on_call = {}, [], False, False, None
        self.ids, self.root = {DEVICE["apk"]: PKG, DEVICE["tests"]["apk"]: TESTS}, "/data/app"
        # Each installation's number: the package manager's fresh code path, inode and mtime come from it.
        self.instances, self.installs = {}, 0
        self.commands, self.qemu = [], False

    def installed(self, package: str, digest: str) -> None:
        self.installs += 1
        self.present[package], self.instances[package] = digest, self.installs

    def which(self, package: str) -> str:
        n = self.instances.get(package, 0)
        return f"{self.root}/~~a{n}==/{package}-b2==/base.apk {4000 + n}:{1794780000 + n}"

    def server(self, args):
        if args[0] == "pair":
            return f"Successfully paired to {args[1]} {args[2]}"
        if args[0] == "connect":
            self.phones[args[1]] = ("device", "Pixel_8")
            return f"connected to {args[1]}"
        if args[0] == "mdns":
            return ""
        assert args == ["devices", "-l"]
        return "List of devices attached\n" + "".join(
            f"{s}\t{state} usb:1-1 product:x model:{model} device:y transport_id:1\n"
            for s, (state, model) in self.phones.items())

    def call(self, folder, args, *, device=True, timeout=0, binary=False, stream=False):
        self.commands.append(args)
        if not device:
            return self.server(args)
        serial = android_owned.load(folder)["serial"]
        assert serial, f"a device command before a phone was bound: {args}"
        self.addressed.append(serial)
        if self.gone:
            raise ValueError("adb: device 'R5CR10ABCDE' not found")
        if args[0] == "shell":   # `adb shell` joins its words with spaces, unquoted, for the phone's shell
            assert shlex.split(" ".join(args[1:])) == args[1:], f"the phone's shell would split {args}"
        if self.on_call:
            self.on_call(args)
        if args == ["shell", "getprop", "ro.kernel.qemu"]:
            return "1\n" if self.qemu else ""
        if args[:4] == ["shell", "pm", "list", "packages"]:
            return "".join(f"package:{p}\n" for p in sorted(self.present) if p.startswith(args[4]))
        if args[0] == "uninstall":
            self.present.pop(args[1], None)
            return "Success\n"
        if args[0] == "install":
            package = next(p for apk, p in self.ids.items() if args[-1].replace("\\", "/").endswith(apk))
            # As Android's package manager: it replaces an existing installation unless given `-R`.
            if package in self.present and "-R" in args:
                raise ValueError("Failure [INSTALL_FAILED_ALREADY_EXISTS]")
            self.installed(package, android_owned.sha256(Path(args[-1])))
            return "Success\n"
        if args[:3] == ["shell", "pm", "path"]:
            return f"package:{self.which(args[3]).split()[0]}\n" if args[3] in self.present else ""
        if args[:4] == ["shell", "stat", "-c", "%i:%Y"]:
            package = re.search(r"/~~a\d+==/(.+)-b2==/base\.apk$", args[4]).group(1)
            return self.which(package).split(" ", 1)[1] + "\n"
        if args[:2] == ["shell", "sha256sum"]:
            package = re.search(r"/~~a\d+==/(.+)-b2==/base\.apk$", args[2]).group(1)
            return f"{self.present[package]}  {args[2]}\n"
        if args[:3] == ["shell", "wm", "size"]:
            return "Physical size: 1080x2400\n"
        if args[:3] == ["shell", "wm", "density"]:
            return "Physical density: 420\n"
        if args[:3] == ["shell", "dumpsys", "window"]:
            return f"  mDreamingLockscreen={str(self.locked).lower()}\n"
        if args[:3] == ["shell", "dumpsys", "gfxinfo"]:
            return ("Total frames rendered: 120\nJanky frames: 6 (5.00%)\n50th percentile: 7ms\n"
                    "90th percentile: 14ms\n99th percentile: 32ms\n")
        if args[:3] == ["shell", "dumpsys", "meminfo"]:
            return "        TOTAL PSS:    85432            TOTAL RSS:   190000\n"
        return super().call(folder, args, device=device, timeout=timeout, binary=binary, stream=stream)


@pytest.fixture
def handset(android_build, phone, monkeypatch):  # noqa: F811 — the imported fixtures, requested by name
    h = Handset(clean_app())
    h.tree = android_build

    @contextmanager
    def serve(folder, adb, keys_dir):
        assert keys_dir == phone_round.oneshot.RUNS / "phone-adb-home"
        android_owned.save(folder, {"state": "owning", "kind": "phone", "serial": None})
        yield

    monkeypatch.setattr(android_owned, "call", h.call)
    monkeypatch.setattr(android_phone, "serve", serve)
    monkeypatch.setattr(phone_round, "adb_tool", lambda: {"path": "adb", "sha256": ""})
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=android_build, capture_output=True, text=True).stdout.strip()
    oneshot_spec.saved("budget", oneshot={"stage": "phone", "working": None, "stopped": None, "device": DEVICE,
                                          "apks": device.digests(android_build, DEVICE), "front_built_head": head,
                                          "front_build": "b1",   # the accepted build, as `front_build` saves it
                                          "critiques": [{"look": 1, "clean": True}, {"look": 1, "clean": True}],
                                          "phone": {"status": "waiting"}})
    return h


def played(h, serial=SERIAL, keep=False):
    """A round on `serial`, run in this thread as the worker would."""

    picked(serial, keep)
    phone_round.phone_round("budget")
    return o()


def picked(serial=SERIAL, keep=False):
    """What `pick` saves and clears before the worker starts."""

    phone_round._halts.setdefault("budget", threading.Event()).clear()
    phone_round._final.discard("budget")
    oneshot_spec.saved("budget", oneshot={"working": "phone", "phone": {**o()["phone"], "serial": serial, "keep": keep}})


def test_a_clean_round_on_the_picked_phone_opens_r3_and_leaves_nothing_on_it(handset):
    after = played(handset)
    assert after["stage"] == "r3" and not after.get("stopped") and after["r3"] == {"round": 1, "decisions": {}, "marks": {}}
    result = after["phone"]
    assert result["status"] == "passed" and result["head"] == after["front_built_head"] and result["apks"] == after["apks"]
    assert result["timing"]["janky_percent"] == 5.0 and result["timing"]["p90_ms"] == 14 and result["memory_kb"] == 85432
    assert (phone_round.base("budget") / "shots" / "p1" / "S1-phone-full.png").is_file()
    # Only the picked serial was ever addressed, and what the run installed is gone again.
    assert set(handset.addressed) == {SERIAL} and handset.present == {}
    assert after["phone_owned"][-1] | {"ts": 0} == {"serial": SERIAL, "model": "SM G991N", "packages": [PKG, TESTS],
                                                    "digests": {PKG: after["apks"][DEVICE["apk"]],
                                                                TESTS: after["apks"][DEVICE["tests"]["apk"]]},
                                                    "installed": {PKG: f"/data/app/~~a1==/{PKG}-b2==/base.apk 4001:1794780001",
                                                                  TESTS: f"/data/app/~~a2==/{TESTS}-b2==/base.apk 4002:1794780002"},
                                                    "state": "cleaned", "left": [],
                                                    "foreign": [], "unsure": [], "dump": False, "ts": 0}
    assert "phone_owned" not in phone_round.extra(spec())


@pytest.mark.parametrize("outcome", ["passed", "failed", "stopped"])
def test_managed_emulator_uses_only_its_own_device_and_cleans_up(handset, monkeypatch, outcome):
    root = phone_round.base("budget")
    boots, exits = [], []

    @contextmanager
    def boot(home, tools, device):
        boots.append((home, device))
        android_owned.save(home, {"kind": "emulator", "serial": "emulator-5586"})
        try:
            yield "emulator-5586"
        finally:
            exits.append(home)

    monkeypatch.setattr(android_owned, "boot", boot)
    monkeypatch.setattr(phone_round, "phone_server", lambda repo: pytest.fail("used physical phone server"))
    monkeypatch.setattr(oneshot_spec, "view", lambda s: s)
    monkeypatch.setattr(oneshot_spec, "start", lambda repo, work, **f: oneshot_spec.saved(repo, oneshot={"working": work, **f}))
    if outcome == "stopped":
        handset.on_call = lambda args: args[:3] == ["shell", "dumpsys", "meminfo"] and phone_round.stop("budget")
    elif outcome == "failed":
        handset.events = f"11-16 12:00:00.000 I am_crash: [123,0,{PKG},1,java.lang.IllegalStateException]\n"
        monkeypatch.setattr(oneshot_build, "send", lambda *a: None)
        monkeypatch.setattr(critique, "front_turn", lambda s: "fix")

    handset.phones.clear()
    oneshot_spec.saved("budget", oneshot={"phone": {"round": 1, "serial": SERIAL, "keep": True}})
    phone_round.pick("budget", phone_round.Pick(emulator=True, keep=True))
    assert o()["phone"] == {"status": "running", "emulator": True, "serial": "emulator", "keep": False,
                            "round": 1, "detail": ""}
    phone_round.phone_round("budget")
    after = o()
    result = after["phone"]
    assert len(boots) == 1 and exits == [boots[0][0]] and exits[0].parent == root / "emulator"
    assert boots[0][1] == {"width": 1080, "height": 2400, "dpi": 420}
    assert set(handset.addressed) == {"emulator-5586"} and set(handset.present) == {PKG, TESTS}
    assert not after.get("phone_owned") and not list((root / "apks").glob("r*"))
    if outcome == "stopped":
        assert after["stage"] == "phone" and result["status"] == "waiting" and "멈췄다" in result["detail"]
        assert "budget" not in phone_round._final
        return
    assert "budget" in phone_round._final
    assert result["status"] == outcome and result["round"] == 2 and result["emulator"] is True
    assert result["model"] == "에뮬레이터 (medium-phone)" and result["size"] == device.DEVICES["medium-phone"]
    assert result["timing"]["p90_ms"] == 14 and result["memory_kb"] == 85432
    assert result["head"] == after["front_built_head"] and result["apks"] == after["apks"] and result["front_build"] == "b1"
    if outcome == "passed":
        assert after["stage"] == "r3" and not after.get("stopped") and not after.get("working")
        assert (root / "shots" / "p2" / "S1-phone-full.png").is_file()
        assert any(a[:3] == ["shell", "am", "instrument"] for a in handset.commands)
    else:
        assert after["stage"] == "build-front" and "managed emulator" in after["fix"]["who"]
        assert any(f["severity"] == "high" for f in result["findings"])


def test_the_r3_sheet_after_a_phone_round_shows_the_phone_its_timing_and_each_core_scenario(handset):
    played(handset)
    oneshot_spec.saved("budget", oneshot={"looks": [{"round": 3, "head": "abc", "findings": []}]})
    sheet = critique.extra(spec())["r3_sheet"]
    assert "/api/oneshot/spec/budget/look/3/S1-phone-full.png" in sheet and "`notification`" in sheet
    assert "/api/oneshot/spec/budget/phone/shot/1/S1-phone-full.png" in sheet
    assert "/api/oneshot/spec/budget/phone/shot/1/S3-phone-error.png" in sheet
    assert "## 휴대폰에서 — SM G991N (1080×2400, 420dpi)" in sheet and "| 버벅인 프레임 | 6 (5%) |" in sheet
    assert "7ms · 14ms · 32ms" in sheet and "| 메모리(PSS) | 83.4MB |" in sheet
    assert "- R1 지출을 적으면 합계에 더해진다 — 끝나면: 합계가 늘었다" in sheet and "R2 알림" not in sheet
    assert str(phone_round.phone_shot("budget", 1, "S1-phone-full.png").path).endswith("S1-phone-full.png")
    # The brief's turn ran after the round (a stand-in that answers nothing): the review shows its sheet, the
    # phone's pictures and measurements are the brief's, and its writer must say how the phone went.
    shown, snap = critique.extra(spec())["r3_brief"], brief.snapshot(spec(), "r3")
    assert not spec()["oneshot"]["working"] and shown["failed"]
    assert shown["pictures"]["화면"][-1] == "/api/oneshot/spec/budget/phone/shot/1/S1-phone-full.png"
    assert snap["phone"]["model"] == "SM G991N" and snap["phone"]["timing"]["p90_ms"] == 14
    plain = {"sections": [{"name": "한 줄", "text": "알림을 받아 적습니다."}, {"name": "화면", "text": "첫 화면입니다."}], "confirm": []}
    with pytest.raises(ValueError, match="휴대폰 회차가 있었다"):
        brief.checked(plain, snap, brief.lines(snap), 1)
    for n, name in [(1, "S1-desktop-full.png"), (1, "../p1/S1-phone-full.png"), (2, "S1-phone-full.png")]:
        with pytest.raises(HTTPException):
            phone_round.phone_shot("budget", n, name)


def test_an_app_on_adopted_storage_is_checked_and_cleaned(handset):
    handset.root = "/mnt/expand/01234567-89ab-cdef-0123-456789abcdef/app"
    after = played(handset)
    assert after["phone"]["status"] == "passed" and handset.present == {}
    assert after["phone_owned"][-1]["state"] == "cleaned"


@pytest.mark.parametrize("root", ["/data/local/tmp", "/data/app/../local/tmp", "/data/app/x;reboot"])
def test_an_apk_path_outside_where_apps_are_kept_is_never_sent_to_the_phones_shell(handset, root):
    handset.root = root
    after = played(handset)
    assert after["phone"]["status"] == "waiting" and "다르다" in after["phone"]["detail"]
    assert not any(a[:2] == ["shell", "sha256sum"] for a in handset.sent)
    # Its installation cannot be identified: shown on the run, never removed.
    assert after["phone_owned"][-1]["state"] == "unsure" and PKG in handset.present


def test_a_passing_app_the_owner_keeps_stays_installed_and_its_record_is_released(handset):
    after = played(handset, keep=True)
    assert after["phone"]["status"] == "passed" and set(handset.present) == {PKG, TESTS}
    assert after["phone_owned"][-1]["state"] == "released"


def test_a_hierarchy_dump_left_on_a_kept_apps_phone_stays_owed_until_it_is_removed(handset):
    dump = ["shell", "rm", "-f", device.DUMP]
    late = []

    def unremovable(args):
        if args[:3] == ["shell", "dumpsys", "meminfo"]:   # the round's last read: only its own cleanup fails
            late.append(True)
        if late and args == dump:
            raise ValueError("adb: device 'R5CR10ABCDE' not found")

    handset.on_call = unremovable
    after = played(handset, keep=True)
    assert after["phone"]["status"] == "passed" and set(handset.present) == {PKG, TESTS}
    record = after["phone_owned"][-1]
    assert record["state"] == "released" and record["dump"] is True
    assert phone_round.extra(spec())["phone_owned"] == [record]   # shown on the run until it is removed
    handset.on_call, handset.sent = None, []
    listed = phone_round.devices("budget")
    assert listed["owned"] == [] and o()["phone_owned"][-1]["dump"] is False
    assert dump in handset.sent and set(handset.present) == {PKG, TESTS}   # the kept app stays


def test_a_high_finding_on_the_phone_goes_back_through_the_emulator_loop(handset, monkeypatch):
    sent = []
    monkeypatch.setattr(oneshot_build, "send", lambda *a: sent.append(a))
    monkeypatch.setattr(critique, "front_turn", lambda s: json.dumps(s["oneshot"]["fix"], ensure_ascii=False))
    handset.events = f"11-16 12:00:00.000 I am_crash: [123,0,{PKG},1,java.lang.IllegalStateException]\n"
    after = played(handset)
    assert after["stage"] == "build-front" and after["working"] == "build-front" and after["phone"]["status"] == "failed"
    # The critic's stop rule counts afresh, so the fix reaches the phone only after two clean emulator rounds.
    assert after["critique_base"] == 2 and "owner's phone (SM G991N)" in after["fix"]["who"]
    assert "앱이 죽거나 응답하지 않았다" in sent[-1][2] and handset.present == {}


def test_an_app_already_on_the_phone_is_never_installed_over_nor_removed(handset):
    handset.present = {PKG: "f" * 64}
    after = played(handset)
    assert after["stage"] == "phone" and after["phone"]["status"] == "waiting" and "이미 있다" in after["phone"]["detail"]
    assert handset.present == {PKG: "f" * 64} and not after.get("phone_owned")
    assert not any(a[0] == "install" for a in handset.sent)


@pytest.mark.parametrize("serial, state", [("NOPE123", None), (SERIAL, "unauthorized")])
def test_a_phone_not_listed_or_not_allowed_is_never_addressed(handset, serial, state):
    if state:
        handset.phones[SERIAL] = (state, "")
    after = played(handset, serial=serial)
    assert after["phone"]["status"] == "waiting" and "연결돼 있지 않거나" in after["phone"]["detail"]
    assert handset.addressed == []   # not even the only other phone connected


def test_another_connected_phone_is_never_addressed(handset):
    played(handset, serial=OTHER)
    assert set(handset.addressed) == {OTHER}


def test_a_locked_phone_is_asked_to_be_unlocked_and_nothing_is_installed(handset):
    handset.locked = True
    after = played(handset)
    assert "잠겨 있다" in after["phone"]["detail"] and handset.present == {}


def test_a_phone_pulled_out_mid_round_leaves_a_pending_cleanup_finished_when_it_returns(handset):
    def unplug(args):
        if args[:3] == ["shell", "am", "start"]:
            handset.gone = True

    handset.on_call = unplug
    after = played(handset)
    assert after["stage"] == "phone" and after["phone"]["status"] == "waiting" and "끝나지 못했다" in after["phone"]["detail"]
    record = after["phone_owned"][-1]
    assert record["state"] == "pending" and set(record["left"]) == {PKG, TESTS}
    assert phone_round.extra(spec())["phone_owned"] == [record]   # shown on the run until done
    handset.gone, handset.on_call = False, None
    listed = phone_round.devices("budget")   # the same serial reconnects: the cleanup finishes on the way
    assert {d["serial"] for d in listed["devices"]} == {SERIAL, OTHER} and listed["owned"] == []
    assert handset.present == {} and o()["phone_owned"][-1]["state"] == "cleaned"


def test_a_round_cut_by_a_restart_is_cleaned_on_the_next_listing(handset):
    mine = o()["apks"][DEVICE["apk"]]
    phone_round.recorded("budget", serial=SERIAL, model="", packages=[PKG, TESTS], digests={PKG: mine, TESTS: "a" * 64},
                         installed={PKG: handset.which(PKG), TESTS: handset.which(TESTS)}, state="owning", left=[])
    handset.present = {PKG: mine, TESTS: "b" * 64}   # the tests' id now holds another installer's APK
    phone_round.devices("budget")
    assert handset.present == {TESTS: "b" * 64}
    assert {"state": "cleaned", "left": [], "foreign": [TESTS]}.items() <= o()["phone_owned"][-1].items()


def test_a_round_cut_by_a_restart_still_owes_its_dump_and_the_next_listing_removes_it(handset):
    seen = []
    handset.on_call = lambda args: seen.append(o()["phone_owned"][-1].get("dump")) if args[0] == "install" else None
    played(handset)
    assert seen and all(seen)   # owed from the record's first save, before any read can leave one
    handset.on_call = None
    mine = o()["apks"][DEVICE["apk"]]
    phone_round.recorded("budget", serial=SERIAL, model="", packages=[PKG], digests={PKG: mine},
                         installed={PKG: handset.which(PKG)}, state="owning", left=[], dump=True)   # as the cut round left it
    handset.sent = []
    phone_round.devices("budget")
    assert ["shell", "rm", "-f", device.DUMP] in handset.sent
    assert {"state": "cleaned", "dump": False}.items() <= o()["phone_owned"][-1].items()


def test_the_same_apk_installed_by_the_owner_after_a_crash_is_never_removed(handset):
    """The server died after the record was saved and before an install was confirmed: the same bytes on the
    phone prove nothing about who installed them, so they stay, shown on the run until the owner removes them."""

    mine = o()["apks"][DEVICE["apk"]]
    phone_round.recorded("budget", serial=SERIAL, model="", packages=[PKG], digests={PKG: mine}, installed={},
                         state="owning", left=[])
    handset.present = {PKG: mine}
    assert [r["state"] for r in phone_round.devices("budget")["owned"]] == ["unsure"]
    assert handset.present == {PKG: mine} and phone_round.extra(spec())["phone_owned"][0]["unsure"] == [PKG]
    handset.present = {}   # the owner removed it
    assert phone_round.devices("budget")["owned"] == [] and o()["phone_owned"][-1]["state"] == "cleaned"


def test_an_installation_another_installer_made_after_the_check_is_never_replaced_nor_removed(handset):
    """The id taken between the check and the install: `-R` fails the install, as Android replaces by default,
    and the cleanup removes only a package this run is known to have installed."""

    def raced(args):
        if args[0] == "install" and PKG not in handset.present:
            handset.present[PKG] = "c" * 64
    handset.on_call = raced
    after = played(handset)
    assert after["stage"] == "phone" and "끝나지 못했다" in after["phone"]["detail"]
    assert handset.present == {PKG: "c" * 64}
    assert {"state": "cleaned", "foreign": [PKG], "installed": {}}.items() <= after["phone_owned"][-1].items()
    assert all(a[:3] == ["install", "-R", "-t"] for a in handset.sent if a[0] == "install")


def test_a_cleanup_left_pending_by_a_passing_round_is_finished_at_r3(handset):
    def unplug_at_memory(args):
        if args[:3] == ["shell", "dumpsys", "meminfo"]:
            handset.gone = True
    handset.on_call = unplug_at_memory
    after = played(handset)
    assert after["stage"] == "r3" and after["phone_owned"][-1]["state"] == "pending"
    assert phone_round.extra(spec())["phone_owned"]   # the notice stands at R3
    handset.gone, handset.on_call = False, None
    assert phone_round.devices("budget")["owned"] == []
    assert handset.present == {} and o()["phone_owned"][-1]["state"] == "cleaned"


def test_the_owners_reinstall_of_the_same_apk_while_cleanup_waits_is_never_removed(handset):
    """The run's installation removed and the same APK installed again by the owner while the phone was away:
    the cleanup sees another installation, not the run's, and leaves it."""

    def unplug_at_memory(args):
        if args[:3] == ["shell", "dumpsys", "meminfo"]:
            handset.gone = True
    handset.on_call = unplug_at_memory
    assert played(handset)["phone_owned"][-1]["state"] == "pending"
    handset.gone, handset.on_call = False, None
    handset.installed(PKG, handset.present.pop(PKG))   # the owner's uninstall and reinstall
    phone_round.devices("budget")
    assert PKG in handset.present and TESTS not in handset.present
    assert {"state": "unsure", "unsure": [PKG]}.items() <= o()["phone_owned"][-1].items()


def untracked(h):
    """The APKs as a real build leaves them: outputs Git ignores, which move neither HEAD nor the tree's state."""

    git(h.tree, "rm", "--cached", "-q", "--", *[apk for apk, _ in device.apks(DEVICE)])
    ignored = h.tree / ".gitignore"
    ignored.write_text((ignored.read_text(encoding="utf-8") if ignored.exists() else "") + "\napp/\n", encoding="utf-8")
    git(h.tree, "add", ".gitignore")
    git(h.tree, "commit", "-q", "-m", "Keep the APK outputs untracked")
    oneshot_spec.saved("budget", oneshot={"front_built_head": git(h.tree, "rev-parse", "HEAD")})


def test_a_missing_apk_goes_back_to_the_build(handset):
    untracked(handset)
    (handset.tree / DEVICE["apk"]).unlink()
    after = played(handset)
    assert after["stage"] == "build-front" and after["stopped"]["reason"] == "gate" and handset.present == {}


def test_an_apk_rebuilt_during_the_round_is_not_what_the_phone_installs(handset):
    untracked(handset)
    passed = o()["apks"]

    def rebuilt(args):
        if args[:3] == ["shell", "wm", "density"]:
            (handset.tree / DEVICE["apk"]).write_bytes(b"another build")
    installed = []
    handset.on_call = lambda args: rebuilt(args) or (args[0] == "install" and installed.append(
        android_owned.sha256(Path(args[-1]))))
    after = played(handset)
    assert after["phone"]["status"] == "passed" and installed[0] == passed[DEVICE["apk"]]
    assert not (phone_round.base("budget") / "apks").exists() or not any((phone_round.base("budget") / "apks").iterdir())


def test_a_stopped_round_removes_what_it_installed(handset):
    def stop_at_first_screen(args):
        if args[:3] == ["shell", "am", "start"]:
            phone_round._halts["budget"].set()

    handset.on_call = stop_at_first_screen
    after = played(handset)
    assert after["phone"]["status"] == "waiting" and after["phone"]["detail"] == "휴대폰 회차를 멈췄다"
    assert handset.present == {} and after["phone_owned"][-1]["state"] == "cleaned"


@pytest.mark.parametrize("late", [["shell", "am", "instrument"], ["shell", "dumpsys", "meminfo"], ["shell", "rm", "-f"]])
def test_a_stop_late_in_the_round_is_never_a_pass_and_the_kept_apps_come_off(handset, monkeypatch, late):
    monkeypatch.setattr(oneshot_spec, "view", lambda s: s)   # the test spec carries no sheet to render
    handset.on_call = lambda args: args[:3] == late and phone_round.stop("budget")
    after = played(handset, keep=True)
    assert after["stage"] == "phone" and after["phone"]["status"] == "waiting"
    assert after["phone"]["detail"] == "휴대폰 회차를 멈췄다"
    assert handset.present == {} and after["phone_owned"][-1]["state"] == "cleaned"


def test_a_stop_before_the_worker_starts_holds(handset, monkeypatch):
    """`pick` publishes the round before its thread runs: a stop in between is not cleared by the worker."""

    monkeypatch.setattr(oneshot_spec, "view", lambda s: s)
    picked(keep=True)
    phone_round.stop("budget")
    phone_round.phone_round("budget")
    assert o()["stage"] == "phone" and o()["phone"]["detail"] == "휴대폰 회차를 멈췄다" and handset.present == {}


def test_a_round_after_a_pc_look_of_no_current_freeze_goes_back_to_the_build(handset, monkeypatch):
    """A mixed run an earlier version saved at the phone prompt: its PC look names no freeze, so no phone round
    starts on it."""

    monkeypatch.setattr(oneshot_spec, "view", lambda s: s)
    picked(keep=True)
    oneshot_spec.saved("budget", oneshot={"looks": [{"round": 1, "head": "a" * 40, "findings": [], "build": "a" * 64}]})
    sent = []
    monkeypatch.setattr(review, "rebuild", lambda repo, store, why, stage: sent.append((why, stage)))
    phone_round.phone_round("budget")
    assert sent == [("마지막 화면 검사가 지금 얼린 PC 앱 빌드의 것이 아니다", "build-front")] and handset.present == {}


def test_a_round_that_settled_what_stays_on_the_phone_refuses_a_stop(handset, monkeypatch):
    """Past the round's own end, the worktree's last check still runs: a stop then is refused, never accepted
    and then ignored."""

    monkeypatch.setattr(oneshot_spec, "view", lambda s: s)
    refusals, moved = [], review.moved

    def stop_at_the_last_check(*args):
        if phone_round._final:
            with pytest.raises(HTTPException) as refused:
                phone_round.stop("budget")
            refusals.append(refused.value.status_code)
        return moved(*args)

    monkeypatch.setattr(review, "moved", stop_at_the_last_check)
    after = played(handset, keep=True)
    assert refusals and set(refusals) == {409}
    assert after["stage"] == "r3" and after["phone_owned"][-1]["state"] == "released"


def test_an_apk_that_changed_since_the_emulators_look_goes_back_to_the_build(handset):
    (handset.tree / DEVICE["apk"]).write_text("another build", encoding="utf-8")
    after = played(handset)
    assert after["stage"] == "build-front" and after["stopped"]["reason"] == "gate" and handset.present == {}


def test_the_pick_is_checked_and_a_restart_returns_to_the_same_prompt(handset, monkeypatch):
    monkeypatch.setattr(oneshot_spec, "view", lambda s: s)   # the test spec carries no sheet to render
    with pytest.raises(HTTPException) as bad:
        phone_round.pick("budget", phone_round.Pick(serial="R5 ; rm"))
    assert bad.value.status_code == 400
    with pytest.raises(HTTPException) as empty:
        phone_round.pick("budget", phone_round.Pick(serial="", emulator=False))
    assert empty.value.status_code == 400 and empty.value.detail == "휴대폰의 시리얼이 아니다"
    started = []
    monkeypatch.setattr(oneshot_spec, "start", lambda repo, work, **f: started.append((work, f)))
    phone_round.pick("budget", phone_round.Pick(serial=SERIAL, keep=True))
    work, fields = started[0]
    assert work == "phone" and fields["phone"]["serial"] == SERIAL and fields["phone"]["keep"] is True
    assert fields["phone"]["emulator"] is False
    oneshot_spec.saved("budget", oneshot={"working": "phone"})
    oneshot_spec.recover()
    assert o()["stopped"]["reason"] == "restart"
    oneshot_spec.resume("budget")
    assert o()["stage"] == "phone" and not o().get("stopped") and not o().get("working")
    with pytest.raises(HTTPException):   # nothing to stop once it is not running
        phone_round.stop("budget")


def test_the_phones_are_listed_with_their_state_and_model(monkeypatch, tmp_path):
    monkeypatch.setattr(android_owned, "call", lambda folder, args, device=True, **_: (
        "List of devices attached\nR5CR10ABCDE\tdevice usb:1-1 product:o1s model:SM_G991N device:o1s transport_id:2\n"
        "ZY22\tunauthorized usb:1-2 transport_id:3\n\n"))
    assert android_phone.listed(tmp_path) == [
        {"serial": "R5CR10ABCDE", "state": "device", "model": "SM G991N", "transport": "usb"},
        {"serial": "ZY22", "state": "unauthorized", "model": "", "transport": "usb"}]
    android_owned.save(tmp_path, {"kind": "phone", "serial": None})
    android_phone.bind(tmp_path, "R5CR10ABCDE")
    assert json.loads((tmp_path / android_owned.RECORD).read_text())["serial"] == "R5CR10ABCDE"


def test_the_phone_server_opens_usb_and_mdns_and_never_the_default_port(monkeypatch):
    monkeypatch.setenv("ANDROID_ADB_SERVER_PORT", "5037")
    env = android_owned.environment(android_phone.PHONE_ENV)
    assert env["ADB_USB"] == "1" and env["ADB_EMU"] == "0" and env["ADB_MDNS"] == env["ADB_MDNS_OPENSCREEN"] == "1"
    assert "ANDROID_ADB_SERVER_PORT" not in env   # the server's port is the record's, passed with `-P`


def test_wireless_arguments_are_validated_before_an_owned_call_and_the_code_never_escapes(monkeypatch, tmp_path):
    calls = []

    def adb(home, args, *, device, timeout):
        assert home == tmp_path and not device
        calls.append((args, timeout))
        if args[0] == "connect":
            return "Connection refused"
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args, 30)
        return f"ERROR: failed to pair with {args[2]}"

    monkeypatch.setattr(android_owned, "call", adb)
    for addr in ("-s:80", "a:0", "x:65536", "a b:2", "a;b:123", "x:8\n", "a..b:8", "10.0.0.999:5",
                 "a-:80", "a:５", "::1:42", "[:::]:5", "localhost:5037"):
        with pytest.raises(ValueError):
            android_phone.connect(tmp_path, addr)
        with pytest.raises(ValueError):
            android_phone.pair(tmp_path, addr, "123456")
    for pin in ("12345", "１２３４５６", "1234567", "12345x", "123456\n"):
        with pytest.raises(ValueError):
            android_phone.pair(tmp_path, WIFI, pin)
    assert calls == []
    for addr in (WIFI, "[2001:db8::1]:65535"):
        with pytest.raises(ValueError, match=r"\[CODE\]") as error:
            android_phone.pair(tmp_path, addr, "012345")
        assert "012345" not in str(error.value) and calls[-1] == (["pair", addr, "012345"], 30)
    with pytest.raises(ValueError, match="refused"):
        android_phone.connect(tmp_path, "phone-1.local:1")
    assert calls[-1] == (["connect", "phone-1.local:1"], 20)


def test_mdns_only_retries_connect_services_and_a_failed_discovery_still_lists(monkeypatch, tmp_path):
    attempts = []

    def adb(home, args, *, device, **kw):
        assert not device
        if args[0] == "mdns":
            if attempts:
                raise ValueError("unavailable")
            return ("a _adb-tls-pairing._tcp. 192.168.1.50:1\nb _adb-tls-connect._tcp broken:2\n"
                    f"c _adb-tls-connect._tcp. {WIFI}\n")
        if args[0] == "connect":
            attempts.append(args[1])
            return "failed" if args[1] == "broken:2" else "connected"
        return f"List of devices attached\n{MDNS} device model:Pixel\n"

    monkeypatch.setattr(android_owned, "call", adb)
    assert android_phone.listed(tmp_path, [WIFI, "-x:7"])[0]["transport"] == "wifi"
    assert attempts == ["broken:2", WIFI]
    assert android_phone.listed(tmp_path, [WIFI])[0]["serial"] == MDNS and attempts[-2:] == [WIFI, WIFI]


def test_wireless_routes_remember_five_connections_and_never_the_pairing_code(handset):
    app = FastAPI()
    app.include_router(phone_round.router)
    url = "/api/oneshot/spec/budget/phone"
    handset.phones[MDNS] = ("device", "Pixel")
    body = {"address": "192.168.1.50:34567", "code": "062914"}
    with TestClient(app) as client:
        paired = client.post(url + "/pair", json=body)
        assert paired.json()["ok"] and body["code"] not in paired.text and body["code"] not in json.dumps(o()["phone"])
        assert not o()["phone"].get("wifi_addresses")
        for addr in ["phone:1", "phone:2", WIFI, "phone:3", "phone:4", "phone:5", WIFI]:
            found = client.post(url + "/connect", json={"address": addr}).json()
        assert o()["phone"]["wifi_addresses"] == ["phone:2", "phone:3", "phone:4", "phone:5", WIFI]
        handset.phones.pop(WIFI)
        for result in (found, client.get(url + "/devices").json()):
            devices = {d["serial"]: d["transport"] for d in result["devices"]}
            assert devices[MDNS] == devices[WIFI] == "wifi" and devices[SERIAL] == "usb" and not result["owned"]
        picked()
        for route in ("/pair", "/connect"):
            assert client.post(url + route, json=body).status_code == 409
    assert not phone_round.SERIAL.fullmatch("-s") and phone_round.SERIAL.fullmatch(MDNS)


def test_an_emulator_over_wifi_never_reaches_install(handset):
    handset.qemu = True
    result = played(handset, serial=WIFI)
    assert result["stage"] == "phone" and "에뮬레이터" in result["phone"]["detail"]
    assert not handset.installs and not result.get("phone_owned")


def test_physical_pick_rejects_qemu_before_install(handset):
    handset.qemu = True
    picked()
    oneshot_spec.saved("budget", oneshot={"phone": {**o()["phone"], "emulator": False}})
    with phone_round.phone_server("budget") as home:
        result = phone_round.drive("budget", home, spec(), handset.tree, lambda: False)
    assert result["status"] == "emulator"
    assert ["shell", "getprop", "ro.kernel.qemu"] in handset.commands
    assert not handset.installs and not o().get("phone_owned")


def test_a_wifi_round_reconnects_binds_and_checks_the_physical_phone_before_install(handset):
    oneshot_spec.saved("budget", oneshot={"phone": {"wifi_addresses": ["other.local:1234"]}})
    result = played(handset, serial=WIFI)
    commands = handset.commands
    check = commands.index(["shell", "getprop", "ro.kernel.qemu"])
    assert ["connect", "other.local:1234"] in commands[:check] and ["connect", WIFI] in commands[:check]
    assert set(handset.addressed) == {WIFI} and not handset.present
    assert result["stage"] == "r3" and result["phone"]["memory_kb"] == 85432
    assert handset.installs == 2 and all("-R" in a for a in commands if a[0] == "install")
    assert sum(a[:2] == ["shell", "sha256sum"] for a in commands) >= 2
    assert result["phone_owned"][-1]["state"] == "cleaned" and result["phone_owned"][-1]["serial"] == WIFI
