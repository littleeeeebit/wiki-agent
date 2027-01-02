"""The owner's phone, reached through an ADB server the run owns (`docs/plans/oneshot/7-android.md`, "Before
R3 — one round on the owner's phone"; step 7f1).

It is `android_owned`'s server with USB and mDNS discovery enabled, no emulator scan, its own
port, never the default 5037, cleaned on every exit by the same record. Every device command names the
serial the owner picked (`bind`), so a phone with another serial is never addressed, even when it is the
only one connected. Windows lets one ADB server hold a USB phone: when another server holds it, this one
lists nothing, and the screen says to close that server.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import android_owned
from common import masked

PHONE_ENV = {"ADB_USB": "1", "ADB_MDNS": "1", "ADB_MDNS_OPENSCREEN": "1"}
ENUMERATE_SECONDS = 3   # a fresh server's USB scan finds an attached phone within a second or two


def checked(adb: dict) -> dict:
    """The approved `adb` measured again, new enough to honour the variables that close its discovery."""

    file = Path(adb["path"])
    if not file.is_absolute() or file.is_symlink() or not file.is_file() or android_owned.sha256(file) != adb["sha256"]:
        raise ValueError("The approved adb is missing or changed")
    if android_owned.adb_version(file) < android_owned.MIN_ADB:
        raise ValueError("The approved adb is too old to close its discovery")
    return adb


@contextmanager
def serve(folder: Path, adb: dict, keys_dir: Path | None = None):
    """The server is temporary. Its wireless pairing keys survive the next phone round."""

    with android_owned.owning(folder, {"adb": adb}, kind="phone") as record:
        checked(adb)
        extra = PHONE_ENV.copy()
        if keys_dir is not None:
            (keys_dir / ".android").mkdir(parents=True, exist_ok=True)
            extra["ANDROID_USER_HOME"] = str(keys_dir)
        android_owned.serve(folder, record, extra)
        time.sleep(ENUMERATE_SECONDS)
        yield


def valid_endpoint(address: str) -> str:
    if not isinstance(address, str):
        raise ValueError("휴대폰 주소를 확인한다")
    host, _, port = address.rpartition(":")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("주소에 포트 번호를 넣는다 (1–65535)")
    if re.fullmatch(r"\[[0-9a-fA-F:.]+\]", host):
        ipaddress.IPv6Address(host[1:-1])
    elif re.fullmatch(r"[0-9.]+", host):
        ipaddress.IPv4Address(host)
    elif len(host) > 253 or not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
                                    for part in host.split(".")):
        raise ValueError("휴대폰의 IP 주소 또는 호스트 이름을 확인한다")
    return address


def valid_code(code: str) -> str:
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("페어링 코드는 숫자 6자리다")
    return code


def phone_endpoint(address: str) -> str:
    addr = valid_endpoint(address)
    if int(addr.rsplit(":", 1)[1]) == 5037:
        raise ValueError("기본 ADB 서버 포트로는 연결할 수 없다")
    return addr


def pair(folder: Path, address: str, code: str) -> str:
    addr, pin = phone_endpoint(address), valid_code(code)
    try:
        detail = android_owned.call(folder, ["pair", addr, pin], device=False, timeout=30)
    except Exception as exc:   # TimeoutExpired can include the full command line.
        raise ValueError(masked(str(exc), {pin: "[CODE]"})) from None
    detail = masked(detail.strip(), {pin: "[CODE]"})
    if "successfully paired" not in detail.lower() and re.search("failed|error", detail, re.I):
        raise ValueError(detail)
    return detail


def connect(folder: Path, address: str) -> str:
    addr = phone_endpoint(address)
    detail = android_owned.call(folder, ["connect", addr], device=False, timeout=20).strip()
    if re.search(r"\b(failed|cannot|unable|refused|bad|error)\b", detail, re.I):
        raise ValueError(detail)
    return detail


def reconnect(folder: Path, addresses) -> list[str]:
    connected = []
    for addr in dict.fromkeys(addresses):
        try:
            connect(folder, addr)
            connected.append(addr)
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
    return connected


def mdns_connect(folder: Path) -> list[str]:
    try:
        services = android_owned.call(folder, ["mdns", "services"], device=False, timeout=10)
    except (ValueError, OSError, subprocess.SubprocessError):
        return []
    endpoints = re.findall(r"_adb-tls-connect\._tcp\.?[ \t]+(\S+)", services)
    return reconnect(folder, endpoints)


def listed(folder: Path, addresses: list[str] = ()) -> list[dict]:
    """Reconnect paired phones on this fresh server, then list both wireless and USB devices."""

    connected = mdns_connect(folder)
    reconnect(folder, (addr for addr in addresses if addr not in connected))
    out = []
    for line in android_owned.call(folder, ["devices", "-l"], device=False).splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            info = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
            transport = "wifi" if ":" in parts[0] or "_adb-tls-connect" in parts[0] else "usb"
            out.append({"serial": parts[0], "state": parts[1], "model": info.get("model", "").replace("_", " "),
                        "transport": transport})
    return out


def bind(folder: Path, serial: str) -> None:
    """Every device command from here on names `serial`, the phone the owner picked."""

    record = android_owned.load(folder)
    record["serial"] = serial
    android_owned.save(folder, record)
