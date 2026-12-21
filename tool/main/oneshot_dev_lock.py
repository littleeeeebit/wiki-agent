"""Release-only verifier for the owner's embedded developer screen."""

import base64
import hashlib
import hmac
import secrets
from pathlib import Path

from . import credential_store
from .oneshot_evidence_files import committed, strict

ENV = "ONESHOT_DEV_LOCK_HASH"
MISSING = "정식 출시 전에 개발자 디버그 잠금 PIN을 설정해 주세요."


def pin_secret_name(repo):
    return f"wiki-agent/oneshot/{repo}/dev-lock-pin"


def set_pin(repo, pin):
    if not isinstance(pin, str) or not 4 <= len(pin) <= 128 or not pin.strip():
        raise ValueError("PIN 또는 비밀번호를 4~128자로 입력하세요.")
    credential_store.secret_write(pin_secret_name(repo), pin)


def has_pin(repo):
    try:
        return bool(credential_store.secret_read(pin_secret_name(repo)))
    except (OSError, ValueError):
        return False


def clear_pin(repo):
    credential_store.secret_delete(pin_secret_name(repo))


def encoded(pin, salt):
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf8"), salt, 600_000)
    return "pbkdf2_sha256$600000$" + "$".join(base64.b64encode(v).decode("ascii") for v in (salt, digest))


def lock_hash(repo, hide=None):
    pin = credential_store.secret_read(pin_secret_name(repo))
    if not pin:
        raise ValueError(MISSING)
    if hide is not None:
        hide[pin] = "[PIN]"
    return encoded(pin, secrets.token_bytes(16))


def verify_pin(pin, encoded_hash):
    try:
        salt = base64.b64decode(encoded_hash.split("$")[2], validate=True)
        return len(salt) == 16 and hmac.compare_digest(encoded(pin, salt), encoded_hash)
    except (ValueError, TypeError, IndexError, AttributeError):
        return False


def has_dev_ui(spec):
    o = spec["oneshot"]
    if o.get("dev_ui") or any(s.get("dev_ui") for s in o.get("slices") or []):
        return True
    if (head := o.get("built_head")) and spec.get("worktree"):
        try:
            raw = committed(Path(spec["worktree"]), head, ".wiki/measure.json")
            return bool(raw and strict(raw.decode("utf8")).get("dev_ui"))
        except (OSError, ValueError, AttributeError):
            return False
    return False


def release_env(spec, hide=None):
    if not has_dev_ui(spec):
        return {}
    if not has_pin(spec["repo"]):
        raise ValueError(MISSING)
    return {ENV: lock_hash(spec["repo"], hide)}


def status(spec):
    required = has_dev_ui(spec)
    return {"required": required, "configured": required and has_pin(spec["repo"])}
