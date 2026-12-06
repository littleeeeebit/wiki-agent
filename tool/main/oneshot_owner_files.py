"""Files the owner names in a spec message, read by the server.

A spec turn runs read-only in the run's own folder: no model can open a path on the owner's PC, and a message
holds at most `oneshot_spec.MAX_TALK` characters, so a long document could be neither read nor pasted
(ad-video-maker, 2026-12-06). The server copies what a message names when it arrives: a PDF or text file as
text, an image as itself, sent beside the turn's text so the model sees it.
"""

import re
import shutil
import time
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

IMAGES = {".png", ".jpg", ".jpeg", ".webp"}   # `agent.chat_events.IMAGE_TYPES`: what every provider's serialiser takes
KINDS = {".pdf", ".txt", ".md", ".csv", ".json", ".yaml", ".yml", *IMAGES}
# A double-quoted path is whole; elsewhere a drive path runs to the first known extension (a name may hold spaces).
QUOTED = re.compile(r"\"([A-Za-z]:[\\/][^\"<>|?*\r\n]+)\"")
# It ends at kinds it refuses too (gif, docx, ...): one the owner names is reported, and never runs into the next path.
PATH = re.compile(r"[A-Za-z]:[\\/][^\"<>|?*\r\n]*?\.(?:pdf|txt|md|csv|json|ya?ml|png|jpe?g|webp|gif|bmp|docx?|xlsx?|pptx?|hwpx?|zip)\b", re.I)
MAX_BYTES = 30 * 1024 * 1024
MAX_CHARS = 60_000   # of one file's text in a turn
MAX_IMAGES = 8       # the latest ones, across the whole conversation
FOLDER = "owner-files"


def said(text: str, folder: Path) -> dict:
    """An owner's talk entry, with the files it names read now: the turn cannot reach the owner's PC."""

    entry = {"role": "owner", "text": text, "ts": time.time()}
    if files := named(text, folder):
        entry["files"] = files
    return entry


def named(text: str, folder: Path) -> list[dict]:
    """Every file `text` names, kept under `folder/owner-files`: `{"path", "kept", "kind"}`, or `{"path", "error"}`
    for one that cannot be read, so the turn tells the owner instead of guessing."""

    out, seen = [], set()
    quoted = [m.group(1) for m in QUOTED.finditer(text)]
    for path in [*quoted, *(m.group(0) for m in PATH.finditer(QUOTED.sub(" ", text)))]:
        if path in seen:
            continue
        seen.add(path)
        try:
            if Path(path).suffix.lower() not in KINDS:
                raise ValueError(f"읽을 수 있는 종류가 아니다 ({', '.join(sorted(KINDS))})")
            out.append(kept(Path(path), folder / FOLDER))
        except (OSError, ValueError, PyPdfError) as exc:
            out.append({"path": path, "error": str(exc) or type(exc).__name__})
    return out


def kept(source: Path, into: Path) -> dict:
    if not source.is_file():
        raise ValueError("파일이 없다")
    if source.stat().st_size > MAX_BYTES:
        raise ValueError(f"{MAX_BYTES // (1024 * 1024)} MB 보다 크다")
    into.mkdir(parents=True, exist_ok=True)
    stem = f"{len(list(into.iterdir())) + 1}-{source.stem}"
    suffix = source.suffix.lower()
    if suffix in IMAGES:
        target = into / (stem + suffix)
        shutil.copyfile(source, target)
        return {"path": str(source), "kept": target.name, "kind": "image"}
    if suffix == ".pdf":
        # ponytail: text layer only; a scanned PDF is refused by name, reading its pages would need a renderer
        pages = [p.extract_text() or "" for p in PdfReader(source).pages]
        if not "".join(pages).strip():
            raise ValueError("PDF 에 글자 층이 없다 (스캔본) — 쪽을 그림으로 저장해 그 경로를 적어라")
        body = "\n\n".join(f"[page {i}]\n{t.strip()}" for i, t in enumerate(pages, 1))
    else:
        body = source.read_text(encoding="utf-8")
    target = into / (stem + ".txt")
    target.write_text(body, encoding="utf-8")
    return {"path": str(source), "kept": target.name, "kind": "text"}


def section(talk: list[dict], folder: Path) -> tuple[str, tuple]:
    """The files every owner message named, for a turn: `(text, images)`."""

    parts, images = [], []
    for entry in talk:
        for f in entry.get("files") or []:
            if "error" in f:
                parts.append(f"### {f['path']}\n(the server could not read it: {f['error']})")
            elif f["kind"] == "image":
                images.append(str(folder / FOLDER / f["kept"]))
                parts.append(f"### {f['path']}\n(an image, attached to this turn)")
            else:
                body = (folder / FOLDER / f["kept"]).read_text(encoding="utf-8")
                cut = f"\n(cut at {MAX_CHARS} of {len(body)} characters)" if len(body) > MAX_CHARS else ""
                parts.append(f"### {f['path']}\n{body[:MAX_CHARS]}{cut}")
    if not parts:
        return "", ()
    return ("\n\nFiles the owner named, read by the server (this turn cannot open the owner's PC; "
            "these are their contents):\n\n" + "\n\n".join(parts)), tuple(images[-MAX_IMAGES:])
