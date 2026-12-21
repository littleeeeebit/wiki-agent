"""Inputs shared by smoke and measurement stage keys."""

import hashlib
import json

SKIPPED = ("docs/", ".wiki/")   # no stage reads them; `.wiki/measure.json`'s commands are hashed on their own


def digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()
