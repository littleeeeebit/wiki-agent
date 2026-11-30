"""The muting of the server's own launches (plan 15b, `look_watch.Muter`), against fake endpoints: every session of a
job member on every output device muted and read back, from before the program runs; an endpoint added or become
active during the run registered; a session found playing before its mute, or a mute that fails, ending the launch.
The frames' PNG is checked by its bytes."""

import struct
import zlib

import look_watch


class Session:
    def __init__(self, pid, key, state=0, mutes=True, reads=None):
        self._pid, self._key, self._state, self.mutes, self.reads, self.is_muted = pid, key, state, mutes, reads, False

    def pid(self):
        return self._pid

    def key(self):
        return self._key

    def state(self):
        return self._state

    def mute(self):
        if not self.mutes:
            raise OSError("HRESULT 0x88890004")
        self.is_muted = True

    def muted(self):
        return self.is_muted if self.reads is None else self.reads


class Manager:
    def __init__(self, sessions=(), refuses=False):
        self.list, self.refuses, self.notified = list(sessions), refuses, []

    def notify(self, muter):
        if self.refuses:
            raise OSError("HRESULT 0x80070005")
        self.notified.append(muter)

    def sessions(self):
        return list(self.list)

    def created(self, session):   # what Core Audio's notice does: the new session, handed over
        self.list.append(session)
        for muter in self.notified:
            muter.handle(session, "created")

    def quiet(self, muter):
        self.notified.remove(muter)


class Devices:
    def __init__(self, managers, active):
        self.managers, self.on, self.watched = managers, list(active), []

    def watch(self, muter):
        self.watched.append(muter)

    def unwatch(self, muter):
        self.watched.remove(muter)

    def active(self):
        return list(self.on)

    def manager(self, id_):
        return self.managers.get(id_) if id_ in self.on else None


JOB = {100, 101}   # the program and its child


def muter(devices):
    failures = []
    m = look_watch.Muter(devices, lambda pid: pid in JOB, failures.append)
    return m, failures


def test_every_job_session_on_every_device_is_muted_and_read_back_from_before_the_program_runs():
    speakers = Manager([Session(7, "other app")])   # not the program's: left as it is
    headset = Manager()
    devices = Devices({"speakers": speakers, "headset": headset}, ["speakers", "headset"])
    m, failures = muter(devices)

    m.start()   # before the program runs: both endpoints registered, the endpoint notices too
    assert set(m.registered) == {"speakers", "headset"} and devices.watched == [m]
    assert speakers.notified == [m] and headset.notified == [m]

    program, child = Session(100, "program"), Session(101, "child")
    speakers.created(program)   # a session created after launch
    headset.created(child)      # a child's session, on the second output device
    assert program.is_muted and child.is_muted and not speakers.list[0].is_muted
    assert [(x["pid"], x["how"], x["muted"]) for x in m.muted] == [(100, "created", True), (101, "created", True)]
    m.turn()   # the sweep finds the same sessions again: each muted once
    assert len(m.muted) == 2 and failures == []

    m.stop()
    assert speakers.notified == [] and headset.notified == [] and devices.watched == []


def test_an_endpoint_added_or_become_active_during_the_run_is_registered_and_its_sessions_read():
    late = Manager([Session(100, "already there")])
    devices = Devices({"speakers": Manager(), "usb": late}, ["speakers"])
    m, failures = muter(devices)
    m.start()
    assert "usb" not in m.registered

    devices.on.append("usb")   # plugged in, or become active: the notice queues it, a turn registers it
    m.added("usb")
    m.turn()
    assert "usb" in m.registered and late.notified == [m]
    assert late.list[0].is_muted and failures == []
    m.added("usb")   # become default as well: registered once
    m.turn()
    assert late.notified == [m]


def test_a_session_found_playing_before_its_mute_was_verified_ends_the_launch():
    devices = Devices({"speakers": Manager([Session(100, "playing", state=look_watch.ACTIVE)])}, ["speakers"])
    m, failures = muter(devices)
    m.start()
    assert len(failures) == 1 and "이미 소리를 내고 있었다" in failures[0] and m.failure == failures[0]


def test_a_mute_that_fails_or_does_not_read_back_ends_the_launch():
    for session, said in ((Session(100, "refused", mutes=False), "음소거하지 못했다"),
                          (Session(100, "unread", reads=False), "음소거로 읽히지 않는다")):
        devices = Devices({"speakers": Manager()}, ["speakers"])
        m, failures = muter(devices)
        m.start()
        devices.managers["speakers"].created(session)
        assert len(failures) == 1 and said in failures[0]


def test_an_endpoint_it_cannot_register_on_ends_the_launch_and_only_the_first_failure_is_reported():
    devices = Devices({"speakers": Manager(refuses=True), "headset": Manager(refuses=True)}, ["speakers", "headset"])
    m, failures = muter(devices)
    m.start()
    assert len(failures) == 1 and "speakers" in failures[0] and "알림을 걸지 못했다" in failures[0]


def test_a_frame_is_a_png_of_the_bitmap_rows_top_first():
    # A 2×2 bottom-up BGRA bitmap: the bottom row blue, the top row red.
    bgra = bytes([255, 0, 0, 0] * 2 + [0, 0, 255, 0] * 2)
    data = look_watch.png(2, 2, bgra)
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", data[16:24])
    idat = data.index(b"IDAT")
    size = struct.unpack(">I", data[idat - 4:idat])[0]
    rows = zlib.decompress(data[idat + 4:idat + 4 + size])
    assert (width, height) == (2, 2) and rows == b"\0" + bytes([255, 0, 0] * 2) + b"\0" + bytes([0, 0, 255] * 2)
