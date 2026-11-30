"""What a launch on a desktop of its own is watched with (plan 15b): every audio session of the program's job muted on
every output device from before it runs to its end, and, while someone watches it (`[보기]`), a frame of its windows
every half second. Nothing of it is stored: the newest frame is held in memory only.

The muting is `Muter`, written against small device objects (`Endpoints`, below, is the Core Audio one) so its rules
are tested without a sound card: register on every active render endpoint and on each one that is added, becomes
active or becomes default; on each registration read the sessions already there; mute each session of a job member
as it is created or found and read the mute back. A session of a member already playing before its mute was
verified, a mute that cannot be set or read back as set, and an endpoint it cannot register on each fail the launch
with its reason. A process loopback capture taps a process's sound after its session's mute (plan 15b, measured on
this PC), so the watcher hears nothing, and `[보기]` shows frames only.
"""

from __future__ import annotations

import ctypes
import struct
import threading
import time
import uuid
import zlib
from ctypes import wintypes as w

ACTIVE = 1   # DEVICE_STATE_ACTIVE, and AudioSessionStateActive: the same value
PUMP = 0.05   # seconds between turns: queued endpoints registered, every endpoint's sessions swept
FRAME = 0.5   # seconds between frames while someone watches
WATCHED = 3.0   # a frame is taken only this long after the page last asked for one
READY_SECONDS = 15


class Muter:
    """The muting rules. `endpoints` lists and registers endpoints (`Endpoints`); `member(pid)` says whether a pid
    is in the program's job now; `failed(why)` is called once, on the first failure, from whichever thread found
    it."""

    def __init__(self, endpoints, member, failed):
        self.endpoints, self.member, self.failed = endpoints, member, failed
        self.lock = threading.Lock()
        self.registered: dict[str, object] = {}
        self.pending: list[str] = []
        self.seen: set[str] = set()
        self.muted: list[dict] = []
        self.failure = ""

    def fail(self, why: str) -> None:
        with self.lock:
            first, self.failure = not self.failure, self.failure or why
        if first:
            self.failed(why)

    def start(self) -> None:
        """Registered for new endpoints, then on every active one, its sessions read: before the program runs."""

        self.endpoints.watch(self)
        for id_ in self.endpoints.active():
            self.register(id_)

    def added(self, id_: str) -> None:   # an endpoint added, become active or become default: registered on a turn
        with self.lock:
            self.pending.append(id_)

    def turn(self) -> None:
        """Queued endpoints registered, then every endpoint's sessions read again: a session whose notice has not
        come yet is still found."""

        while True:
            with self.lock:
                if not self.pending:
                    break
                id_ = self.pending.pop(0)
            self.register(id_)
        with self.lock:
            managers = list(self.registered.values())
        for manager in managers:
            self.sweep(manager)

    def register(self, id_: str) -> None:
        with self.lock:
            if id_ in self.registered:
                return
        try:
            manager = self.endpoints.manager(id_)   # `None`: not active, so nothing plays on it
            if manager is None:
                return
            manager.notify(self)
        except Exception as exc:  # noqa: BLE001 -- any failed call: sound could reach the owner through it
            self.fail(f"출력 장치 {id_} 에 소리 세션 알림을 걸지 못했다 ({exc})")
            return
        with self.lock:
            self.registered[id_] = manager
        self.sweep(manager)

    def sweep(self, manager) -> None:
        try:
            sessions = manager.sessions()
        except Exception as exc:  # noqa: BLE001
            self.fail(f"출력 장치의 소리 세션을 읽지 못했다 ({exc})")
            return
        for session in sessions:
            try:
                self.handle(session, "found")
            finally:
                if (release := getattr(session, "release", None)) is not None:
                    release()

    def handle(self, session, how: str) -> None:
        """One session: muted and read back when a job member's, checked once by its instance id."""

        try:
            pid = session.pid()
            if not pid or not self.member(pid):
                return
            key = session.key()
            with self.lock:
                if key in self.seen:
                    return
                self.seen.add(key)
            before = session.state()
            session.mute()
            muted = session.muted()
        except Exception as exc:  # noqa: BLE001
            self.fail(f"프로그램의 소리 세션을 음소거하지 못했다 ({exc})")
            return
        with self.lock:
            self.muted.append({"pid": pid, "how": how, "state": before, "muted": muted})
        if not muted:
            self.fail(f"프로세스 {pid} 의 소리 세션이 음소거로 읽히지 않는다")
        elif before == ACTIVE:
            self.fail(f"프로세스 {pid} 의 소리 세션이 음소거되기 전에 이미 소리를 내고 있었다 — 주인에게 들렸을 수 있다")

    def stop(self) -> None:
        with self.lock:
            managers, self.registered = list(self.registered.values()), {}
        for manager in managers:
            try:
                manager.quiet(self)
            except Exception:  # noqa: BLE001 -- the program has ended: nothing is left to mute
                pass
        try:
            self.endpoints.unwatch(self)
        except Exception:  # noqa: BLE001
            pass


# -- Core Audio, through its vtables ----------------------------------------------------------------------

def _guid(text: str) -> ctypes.Array:
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


CLSID_ENUMERATOR = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_ENUMERATOR = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_MANAGER2 = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_CONTROL2 = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
IID_VOLUME = _guid("87CE5498-68D6-44E5-9215-6DA47EF883D8")
IID_UNKNOWN = uuid.UUID("00000000-0000-0000-C000-000000000046").bytes_le
IID_SESSION_NOTICE = uuid.UUID("641DD20B-4D41-49CC-ABA3-174B9477BB08").bytes_le
IID_DEVICE_NOTICE = uuid.UUID("7991EEC9-7E89-4D85-8390-6C703CEC60C0").bytes_le
HRESULT = ctypes.c_long


def _call(ptr, index: int, *args, types=()):
    """Method `index` of the COM object at `ptr`; an HRESULT failure raises `OSError` naming it."""

    vtable = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    method = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *types)(vtable[index])
    hr = method(ptr, *args)
    if hr < 0:
        raise OSError(f"HRESULT 0x{hr & 0xFFFFFFFF:08X}")
    return hr


def _release(ptr) -> None:
    if ptr:
        vtable = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])(ptr)


def _query(ptr, iid) -> ctypes.c_void_p:
    out = ctypes.c_void_p()
    _call(ptr, 0, ctypes.byref(iid), ctypes.byref(out), types=(ctypes.c_void_p, ctypes.c_void_p))
    return out


class _Callbacks:
    """A COM object implementing one notification interface, its methods `handlers` after IUnknown's three."""

    def __init__(self, iid: bytes, handlers: list):
        self.iid, self.refs = iid, 1
        query = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        count = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)

        def queried(this, iid_ptr, out):
            asked = ctypes.string_at(iid_ptr, 16)
            if asked in (IID_UNKNOWN, self.iid):
                out[0] = this
                return 0
            out[0] = None
            return -2147467262   # E_NOINTERFACE

        self.funcs = [query(queried), count(lambda this: 2), count(lambda this: 1), *handlers]
        self.vtable = (ctypes.c_void_p * len(self.funcs))(*[ctypes.cast(f, ctypes.c_void_p) for f in self.funcs])
        self.object = (ctypes.c_void_p * 1)(ctypes.cast(self.vtable, ctypes.c_void_p))
        self.ptr = ctypes.cast(self.object, ctypes.c_void_p)


class _Session:
    def __init__(self, control):
        self.control = control
        self.two = _query(control, IID_CONTROL2)
        self.volume = _query(control, IID_VOLUME)

    def pid(self) -> int:
        out = w.DWORD()
        _call(self.two, 14, ctypes.byref(out), types=(ctypes.c_void_p,))
        return out.value

    def key(self) -> str:
        out = w.LPWSTR()
        _call(self.two, 13, ctypes.byref(out), types=(ctypes.c_void_p,))
        try:
            return out.value or ""
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)

    def state(self) -> int:
        out = ctypes.c_int()
        _call(self.control, 3, ctypes.byref(out), types=(ctypes.c_void_p,))
        return out.value

    def mute(self) -> None:
        _call(self.volume, 5, 1, None, types=(w.BOOL, ctypes.c_void_p))

    def muted(self) -> bool:
        out = w.BOOL()
        _call(self.volume, 6, ctypes.byref(out), types=(ctypes.c_void_p,))
        return bool(out.value)

    def release(self) -> None:
        _release(self.two)
        _release(self.volume)


class _Manager:
    def __init__(self, ptr):
        self.ptr, self.notice = ptr, None

    def notify(self, muter: Muter) -> None:
        for control in self.sessions_raw():   # a registration takes effect only after one enumeration
            _release(control)

        def created(this, control):
            session = None
            try:
                session = _Session(control)
                muter.handle(session, "created")
            except Exception as exc:  # noqa: BLE001
                muter.fail(f"새 소리 세션을 읽지 못했다 ({exc})")
            finally:
                if session is not None:
                    session.release()
            return 0

        self.notice = _Callbacks(IID_SESSION_NOTICE,
                                 [ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p)(created)])
        _call(self.ptr, 6, self.notice.ptr, types=(ctypes.c_void_p,))

    def sessions_raw(self) -> list:
        listed, count = ctypes.c_void_p(), ctypes.c_int()
        _call(self.ptr, 5, ctypes.byref(listed), types=(ctypes.c_void_p,))
        try:
            _call(listed, 3, ctypes.byref(count), types=(ctypes.c_void_p,))
            found = []
            for i in range(count.value):
                control = ctypes.c_void_p()
                _call(listed, 4, i, ctypes.byref(control), types=(ctypes.c_int, ctypes.c_void_p))
                found.append(control)
            return found
        finally:
            _release(listed)

    def sessions(self) -> list:
        return [_Released(control) for control in self.sessions_raw()]

    def quiet(self, muter: Muter) -> None:
        if self.notice is not None:
            _call(self.ptr, 7, self.notice.ptr, types=(ctypes.c_void_p,))
        _release(self.ptr)


class _Released(_Session):
    """A swept session: its control's reference released with its queried ones."""

    def release(self) -> None:
        super().release()
        _release(self.control)


class Endpoints:
    """The render endpoints, through `IMMDeviceEnumerator`; used on the thread that called `CoInitializeEx`."""

    def __init__(self):
        self.ptr, self.notice = ctypes.c_void_p(), None
        ole = ctypes.windll.ole32
        ole.CoCreateInstance.argtypes = (ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, ctypes.c_void_p)
        hr = ole.CoCreateInstance(ctypes.byref(CLSID_ENUMERATOR), None, 23, ctypes.byref(IID_ENUMERATOR),
                                  ctypes.byref(self.ptr))
        if hr < 0:
            raise OSError(f"MMDeviceEnumerator HRESULT 0x{hr & 0xFFFFFFFF:08X}")

    def watch(self, muter: Muter) -> None:
        text = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, w.LPCWSTR)
        changed = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, w.LPCWSTR, w.DWORD)
        default = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, w.LPCWSTR)
        prop = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, w.LPCWSTR, ctypes.c_void_p)   # PROPERTYKEY, by reference
        self.notice = _Callbacks(IID_DEVICE_NOTICE, [
            changed(lambda this, id_, state: muter.added(id_) or 0 if state == ACTIVE else 0),
            text(lambda this, id_: muter.added(id_) or 0),
            text(lambda this, id_: 0),
            default(lambda this, flow, role, id_: muter.added(id_) or 0 if flow == 0 and id_ else 0),
            prop(lambda this, id_, key: 0)])
        _call(self.ptr, 6, self.notice.ptr, types=(ctypes.c_void_p,))

    def unwatch(self, muter: Muter) -> None:
        if self.notice is not None:
            _call(self.ptr, 7, self.notice.ptr, types=(ctypes.c_void_p,))
        _release(self.ptr)

    def active(self) -> list[str]:
        listed, count = ctypes.c_void_p(), ctypes.c_uint()
        _call(self.ptr, 3, 0, ACTIVE, ctypes.byref(listed), types=(ctypes.c_int, w.DWORD, ctypes.c_void_p))
        try:
            _call(listed, 3, ctypes.byref(count), types=(ctypes.c_void_p,))
            ids = []
            for i in range(count.value):
                device = ctypes.c_void_p()
                _call(listed, 4, i, ctypes.byref(device), types=(ctypes.c_uint, ctypes.c_void_p))
                try:
                    ids.append(self._id(device))
                finally:
                    _release(device)
            return ids
        finally:
            _release(listed)

    @staticmethod
    def _id(device) -> str:
        out = w.LPWSTR()
        _call(device, 5, ctypes.byref(out), types=(ctypes.c_void_p,))
        try:
            return out.value or ""
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)

    def manager(self, id_: str):
        device, state, out = ctypes.c_void_p(), w.DWORD(), ctypes.c_void_p()
        _call(self.ptr, 5, id_, ctypes.byref(device), types=(w.LPCWSTR, ctypes.c_void_p))
        try:
            _call(device, 6, ctypes.byref(state), types=(ctypes.c_void_p,))
            if state.value != ACTIVE:
                return None
            _call(device, 3, ctypes.byref(IID_MANAGER2), 23, None, ctypes.byref(out),
                  types=(ctypes.c_void_p, w.DWORD, ctypes.c_void_p, ctypes.c_void_p))
            return _Manager(out)
        finally:
            _release(device)


# -- Frames --------------------------------------------------------------------------------------------------

def png(width: int, height: int, bgra: bytes) -> bytes:
    """A PNG of a bottom-up 32-bit BGRA bitmap, written with the standard library only."""

    stride, rows = width * 4, []
    for y in range(height - 1, -1, -1):
        row = bgra[y * stride:(y + 1) * stride]
        rgb = bytearray(width * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]
        rows.append(b"\0" + bytes(rgb))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 3)) + chunk(b"IEND", b""))


class _Info(ctypes.Structure):   # BITMAPINFOHEADER
    _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD), ("bits", w.WORD),
                ("compression", w.DWORD), ("image", w.DWORD), ("x", w.LONG), ("y", w.LONG), ("used", w.DWORD),
                ("important", w.DWORD)]


def shot(member) -> bytes | None:
    """A PNG of the largest visible window of a job member on this thread's desktop, by `PrintWindow`, or `None`."""

    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    each = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    u.EnumWindows.argtypes = (each, w.LPARAM)
    u.GetWindowRect.argtypes = (w.HWND, ctypes.POINTER(w.RECT))
    u.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
    u.PrintWindow.argtypes = (w.HWND, w.HDC, w.UINT)
    u.GetDC.restype = g.CreateCompatibleDC.restype = g.CreateCompatibleBitmap.restype = w.HANDLE
    u.ReleaseDC.argtypes = (w.HWND, w.HANDLE)
    g.CreateCompatibleDC.argtypes = (w.HANDLE,)
    g.CreateCompatibleBitmap.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_int)
    g.SelectObject.argtypes = (w.HANDLE, w.HANDLE)
    g.DeleteObject.argtypes = g.DeleteDC.argtypes = (w.HANDLE,)
    g.GetDIBits.argtypes = (w.HANDLE, w.HANDLE, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT)
    best: list = []

    @each
    def seen(hwnd, _):
        pid, rect = w.DWORD(), w.RECT()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if u.IsWindowVisible(hwnd) and member(pid.value) and u.GetWindowRect(hwnd, ctypes.byref(rect)):
            area = (rect.right - rect.left) * (rect.bottom - rect.top)
            if area > 0 and (not best or area > best[0]):
                best[:] = [area, hwnd, rect.right - rect.left, rect.bottom - rect.top]
        return True

    u.EnumWindows(seen, 0)
    if not best:
        return None
    _, hwnd, width, height = best
    screen = u.GetDC(None)
    dc = g.CreateCompatibleDC(screen)
    bitmap = g.CreateCompatibleBitmap(screen, width, height)
    try:
        g.SelectObject(dc, bitmap)
        if not u.PrintWindow(hwnd, dc, 2):   # PW_RENDERFULLCONTENT
            return None
        info = _Info(size=ctypes.sizeof(_Info), width=width, height=height, planes=1, bits=32)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if not g.GetDIBits(dc, bitmap, 0, height, pixels, ctypes.byref(info), 0):
            return None
        return png(width, height, pixels.raw)
    finally:
        g.DeleteObject(bitmap)
        g.DeleteDC(dc)
        u.ReleaseDC(None, screen)


# -- One launch's watch --------------------------------------------------------------------------------------

class Watch:
    """A launch's muting and frames, on the look's own desktop (`desktop_session.Look.open`). `start(job)` is
    called while the program's root is still suspended; `failure` holds the first muting failure, which has
    already ended the program's job by then."""

    def __init__(self, look):
        self.look = look
        self.job = None
        self.failure = ""
        self.frame: bytes | None = None
        self.asked = 0.0
        self.ended = threading.Event()
        self.threads: list[threading.Thread] = []
        self.muter: Muter | None = None

    def member(self, pid: int) -> bool:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = w.HANDLE
        k.IsProcessInJob.argtypes = (w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL))
        handle = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            inside = w.BOOL()
            return bool(k.IsProcessInJob(handle, self.job.job, ctypes.byref(inside)) and inside.value)
        finally:
            k.CloseHandle(handle)

    def failed(self, why: str) -> None:
        """The first failure: the program's job ended at once, so it does not go on playing."""

        self.failure = self.failure or why
        k = ctypes.WinDLL("kernel32")
        k.TerminateJobObject.argtypes = (w.HANDLE, w.UINT)
        if self.job is not None and self.job.job:
            k.TerminateJobObject(self.job.job, 1)

    def start(self, job) -> None:
        """The muting registered on every active endpoint, before the program runs; `ValueError` when it cannot
        be, so the suspended root is rolled back. The frame thread starts on the look's desktop."""

        self.job = job
        ready, said = threading.Event(), []

        def muting() -> None:
            ctypes.windll.ole32.CoInitializeEx(None, 0)   # COINIT_MULTITHREADED
            try:
                try:
                    self.muter = Muter(Endpoints(), self.member, self.failed)
                    self.muter.start()
                except Exception as exc:  # noqa: BLE001
                    said.append(f"소리를 막을 준비를 하지 못했다 ({exc})")
                    return
                finally:
                    ready.set()
                while not self.ended.wait(PUMP):
                    self.muter.turn()
            finally:
                if self.muter is not None:
                    self.muter.stop()
                ctypes.windll.ole32.CoUninitialize()

        self.threads = [threading.Thread(target=muting, name="look-mute", daemon=True),
                        threading.Thread(target=self._frames, name="look-frames", daemon=True)]
        self.threads[0].start()
        if not ready.wait(READY_SECONDS):
            said.append(f"{READY_SECONDS}초 안에 소리 장치에 알림을 걸지 못했다")
        if said or self.failure:
            self.stop()
            raise ValueError("프로그램의 소리를 막지 못해 띄우지 않았다 — " + (said or [self.failure])[0])
        self.threads[1].start()

    def _frames(self) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetThreadDesktop.argtypes = (w.HANDLE,)
        if not u.SetThreadDesktop(self.look.desktop):
            return   # no frames: `[보기]` says it has none yet; the measurement runs on
        while not self.ended.wait(FRAME):
            if time.monotonic() - self.asked < WATCHED:
                try:
                    self.frame = shot(self.member)
                except Exception:  # noqa: BLE001 -- one frame lost; the next tries again
                    self.frame = None

    def view(self) -> bytes | None:
        """The newest frame, and a frame wanted for the next while: called by `[보기]` each time it asks."""

        self.asked = time.monotonic()
        return self.frame

    def stop(self) -> None:
        """Muting and frames ended, after the program's job has ended; the frame dropped."""

        self.ended.set()
        for thread in self.threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(5)
        self.frame = None
