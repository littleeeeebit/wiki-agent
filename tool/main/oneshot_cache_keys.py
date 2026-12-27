"""Inputs shared by smoke and measurement stage keys."""

import hashlib
import json

SKIPPED = ("docs/", ".wiki/")   # no stage reads them; `.wiki/measure.json`'s commands are hashed on their own


def revision(o: dict):
    # Retain existing keys for projects without exclusions. Never include a credential value.
    original = o.get("smoke_revision")
    return (original, o["source_exclusions"]) if o.get("source_exclusions") else original


def digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()
