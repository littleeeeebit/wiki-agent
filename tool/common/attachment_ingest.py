"""Validate local media types and stored attachment names."""

import re
from pathlib import PureWindowsPath

LIMIT = 2_500_000


AUDIO_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
               ".flac": "audio/flac", ".m4a": "audio/mp4"}


def audio_type(suffix, data):
    if suffix == ".mp4":
        suffix = ".m4a"
    if ((suffix == ".wav" and data.startswith(b"RIFF") and data[8:12] == b"WAVE")
            or (suffix == ".mp3" and (data.startswith(b"ID3") or len(data) >= 2 and data[0] == 255 and data[1] & 224 == 224))
            or (suffix == ".ogg" and data.startswith(b"OggS"))
            or (suffix == ".flac" and data.startswith(b"fLaC"))
            or (suffix == ".m4a" and data[4:8] == b"ftyp" and (data[8:12] == b"M4A " or b"soun" in data))):
        return AUDIO_TYPES[suffix]
    raise ValueError("지원하지 않는 오디오 형식이다")


def image_type(suffix, data):
    if suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if suffix in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if suffix == ".webp" and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def safe(name):
    path = PureWindowsPath(name)
    return (0 < len(name) <= 240 and not path.anchor and "\\" not in name
            and all(part and not part.endswith((" ", ".")) and ":" not in part and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", part)
                    and all(ord(c) >= 32 for c in part) for part in name.split("/")))
