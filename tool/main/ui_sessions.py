"""Effort selection and ownership of tool-free mockup sessions."""

import atexit
import hashlib
import re
import threading
import time
from pathlib import Path

from agent import deepseek
from common import errorlog

from . import channels, work

IDLE_TTL = 600.0
MAX_SESSIONS = 4
CURRENT = re.compile(r"Current screen `([^`]+)`:\n```html\n(.*?)\n```", re.S)
_lock = threading.Lock()
_slots = {}
_temporary = []
_timer = None


def isolated_for(role: dict) -> bool:
    return deepseek.provider(role.get("model")) in ("claude", "deepseek")


def refine_effort(role: dict, *, deep: bool = False, multi_screen: bool = False, take: bool = False) -> str:
    model, base = role.get("model") or "", role.get("effort") or ""
    if model.startswith("agy:"):
        return ""
    if deep:
        return base
    if model == deepseek.MODEL:
        target = (base or "high") if take or multi_screen else "low"
    elif base in ("high", "xhigh", "max"):
        target = "medium" if take or multi_screen else "low"
    else:
        target = "low" if not base and not take and not multi_screen else base
    try:
        supported = channels.efforts_of(model)
    except Exception:  # The saved role was validated before the model catalogue went offline.
        return base
    if target in supported:
        return target
    if target == "medium":
        choices = (base, "low", "high", "minimal", "xhigh", "max")
    else:
        choices = ("minimal", "low", "medium", "high", "xhigh", "max", base)
    return next((effort for effort in choices if effort in supported), "")


def _expire():
    global _timer
    with _lock:
        now = time.monotonic()
        expired = [key for key, slot in _slots.items() if not slot["busy"] and now - slot["used"] >= IDLE_TTL]
        chats = [_slots.pop(key)["chat"] for key in expired]
        _timer = None
        if _slots:
            _schedule()
    for chat in chats:
        chat.close()


def _schedule():
    global _timer
    if _timer is None:
        idle = [slot["used"] for slot in _slots.values() if not slot["busy"]]
        if idle:
            _timer = threading.Timer(max(0.1, min(idle) + IDLE_TTL - time.monotonic()), _expire)
            _timer.daemon = True
            _timer.start()


def acquire(key, factory):
    stale = []
    with _lock:
        now = time.monotonic()
        for k, value in list(_slots.items()):
            if not value["busy"] and (now - value["used"] >= IDLE_TTL or not value["chat"].alive):
                stale.append(_slots.pop(k)["chat"])
        slot = _slots.get(key)
        warm = slot is not None and not slot["busy"]
        if warm:
            slot["busy"] = True
        else:
            slot = {"chat": factory(), "busy": True, "used": now, "screens": {}}
            if key not in _slots:
                idle = [(v["used"], k) for k, v in _slots.items() if not v["busy"]]
                if len(_slots) >= MAX_SESSIONS and idle:
                    stale.append(_slots.pop(min(idle, key=lambda item: item[0])[1])["chat"])
                if len(_slots) < MAX_SESSIONS:
                    _slots[key] = slot
                    _schedule()
            if _slots.get(key) is not slot:
                _temporary.append((key, slot))
    for chat in stale:
        chat.close()
    return slot, warm


def prompt(slot, text, warm):
    screens = {}
    def replace(match):
        name, html = match.group(1), match.group(2)
        digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
        screens[name] = digest
        if warm and slot["screens"].get(name) == digest:
            return f"Use the HTML of screen '{name}' from our previous turn including your last patches. It is unchanged since then."
        return match.group(0)
    return CURRENT.sub(replace, text), screens


def release(key, slot, screens, ok, reply="", text=""):
    if ok and "```ui-patch" in reply:
        from . import ui_mockups

        # Only omit a document if applying the same patches reproduces its exact contents.
        sources = dict(CURRENT.findall(text))
        try:
            patched = ui_mockups.mockup_blocks(reply, list(sources), sources, partial=True)
        except ValueError:
            screens = {}
        else:
            screens = {name: hashlib.sha256(html.encode()).hexdigest() for name, html in patched.items()}
    elif ok:
        for name, html in re.findall(r"```ui-mockup:([^\r\n]+)\r?\n(.*?)```", reply, re.S):
            screens[name.strip()] = hashlib.sha256(html.strip().encode("utf-8")).hexdigest()
    with _lock:
        kept = _slots.get(key) is slot
        if kept and ok:
            slot["screens"] = screens
            slot["used"], slot["busy"] = time.monotonic(), False
            _schedule()
        elif kept:
            del _slots[key]
        else:
            _temporary[:] = [(k, value) for k, value in _temporary if value is not slot]
    if not kept or not ok:
        slot["chat"].close()


def _pop_slots(matches):
    with _lock:
        slots = [_slots.pop(key) for key, slot in list(_slots.items()) if matches(key, slot["chat"])]
        remaining = []
        for key, slot in _temporary:
            if matches(key, slot["chat"]):
                slots.append(slot)
            else:
                remaining.append((key, slot))
        _temporary[:] = remaining
    return slots


def _close_slots(slots, *, source: str, **context) -> None:
    first_error = None
    for slot in slots:
        try:
            slot["chat"].close()
        except Exception as exc:
            errorlog.record(source, exc, **context)
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error


def invalidate(repo_name, rid=None, cid=None):
    def matches(key, _chat):
        return key[0] == repo_name and (rid is None or key[1] == rid) and (cid is None or key[2] == cid)

    _close_slots(_pop_slots(matches), source="ui-sessions-invalidate", repo=repo_name, rid=rid, cid=cid)


def _anchors_under(chat, path: Path) -> bool:
    repo = getattr(chat, "repo", None)
    verification = getattr(chat, "verification", None)
    return (repo is not None and work._same_or_under(repo, path)
            or verification is not None and work._same_or_under(verification, path))


def invalidate_path(path: Path) -> None:
    slots = _pop_slots(lambda _key, chat: _anchors_under(chat, path))
    _close_slots(slots, source="ui-sessions-drop", path=str(path))


if invalidate_path not in work.DROPPING:
    work.DROPPING.append(invalidate_path)


def close_all():
    global _timer
    with _lock:
        slots = list(_slots.values())
        _slots.clear()
        slots += [slot for _, slot in _temporary]
        _temporary.clear()
        if _timer:
            _timer.cancel()
            _timer = None
    for slot in slots:
        slot["chat"].close()


atexit.register(close_all)
