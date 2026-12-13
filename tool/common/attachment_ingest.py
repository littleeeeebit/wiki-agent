"""Convert explicitly supplied bytes in a fresh, private batch directory."""

import io
import json
import re
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import xml.etree.ElementTree as ET
import wave
import zipfile

IMAGES = "png jpg jpeg webp gif bmp tif tiff avif heic heif ico svg".split()
OFFICE = "docx xlsx pptx odt ods odp hwpx epub".split()
AUDIO = "mp3 wav m4a aac ogg opus flac webm wma aiff aif amr mka".split()
VIDEO = "mp4 mov mkv webm avi m4v wmv flv ts mts m2ts 3gp ogv".split()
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


def office(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 1500 or sum(e.file_size for e in entries) > 24_000_000 or any(
                not safe(e.filename.rstrip("/")) or e.file_size > 8_000_000 or e.file_size > 300 * max(1, e.compress_size)
                for e in entries):
            raise ValueError("unsafe archive")
        parts = []
        shared = []
        for entry in sorted(entries, key=lambda e: not e.filename.endswith("sharedStrings.xml")):
            name = entry.filename
            if not name.lower().endswith((".xml", ".html", ".xhtml")):
                continue
            xml = archive.read(entry)
            if b"<!ENTITY" in xml.replace(b"\0", b"").upper():
                raise ValueError("entities")
            root = ET.fromstring(xml)
            if name.endswith("sharedStrings.xml"):
                shared = ["".join(si.itertext()) for si in root]
            if name.startswith("xl/worksheets/"):
                for cell in root.findall(".//{*}c[@t='s']/{*}v"):
                    try:
                        index = int(cell.text or "")
                    except ValueError:
                        continue
                    if 0 <= index < len(shared):
                        cell.text = shared[index][:2000]
            text = " ".join(t.strip() for t in root.itertext() if t.strip())
            if text:
                parts.append(f"[{name}]\n{text}")
            if sum(map(len, parts)) >= 100_000:
                break
        return "\n".join(parts)[:100_000]


def picture(image, path):
    image.thumbnail((1800, 1800))
    image.convert("RGB").save(path, "JPEG", quality=84)
    if path.stat().st_size > LIMIT:
        raise ValueError("large frame")


def pdf(data, folder, item):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages):
        if i >= 20:
            item["notice"] = "앞 20쪽까지만 추출"
            break
        pages.append((page.extract_text() or "")[:10000])
    if any(len(t.strip()) < 50 for t in pages):
        try:
            try:
                import pypdfium2 as renderer
                doc = renderer.PdfDocument(data)
                for i in range(min(len(doc), 4)):
                    page = doc[i]
                    picture(page.render(scale=min(2, 1600 / max(page.get_size()))).to_pil(), folder / f"{i}.jpg")
            except ImportError:
                import fitz
                with fitz.open(stream=data, filetype="pdf") as doc:
                    for i in range(min(len(doc), 4)):
                        page = doc[i]
                        scale = 1400 / max(page.rect.width, page.rect.height)
                        page.get_pixmap(matrix=fitz.Matrix(scale, scale)).save(str(folder / f"{i}.jpg"))
        except Exception:
            item["notice"] = "텍스트가 적은 PDF · 페이지 렌더링 불가"
            if shutil.which("pdftoppm"):
                subprocess.run(["pdftoppm", "-l", "4", "-scale-to", "1400", "-jpeg", str(folder / "original.bin"),
                                str(folder / "page")], capture_output=True, timeout=15, check=True)
                item.pop("notice")
    return "\n".join(f"[{i}] {t}" for i, t in enumerate(pages, 1))


def media(src, item):
    # Restrict demuxers so a disguised playlist cannot open another file or URL.
    args = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
            "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpegts,ogg,mp3,wav,aac,flac,aiff,amr", "-i", str(src)]
    if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        item["notice"] = "ffprobe 또는 ffmpeg 없음 · 미디어 변환 불가"
        suffix = Path(item["path"]).suffix.lower()
        if suffix in AUDIO_TYPES and src.stat().st_size <= LIMIT:
            audio_type(suffix, src.read_bytes())
            if suffix == ".wav":
                with wave.open(str(src), "rb") as wav:
                    duration = wav.getnframes() / wav.getframerate()
                    if duration > 70:
                        return
                    item["media"] = {"duration": duration, "channels": wav.getnchannels(),
                                     "sample_rate": wav.getframerate(), "codec": "pcm"}
            shutil.copyfile(src, src.parent / ("clip" + suffix))
            item.pop("notice")
        return
    result = subprocess.run(["ffprobe", *args, "-show_entries",
                             "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
                             "-of", "json"], capture_output=True, timeout=10, check=True)
    info = item["media"] = json.loads(result.stdout)
    streams = info["streams"]
    if len(streams) > 12:
        item.pop("media")
        raise ValueError("too many streams")
    duration = float(info.get("format", {}).get("duration", 0))
    command = ["ffmpeg", "-y", "-nostdin", "-threads", "1", *args]
    if any(t["codec_type"] == "video" for t in streams) and item["kind"] == "video":
        for i in range(6 if duration else 1):
            subprocess.run([*command, "-ss", str(duration * i / 6), "-an", "-vf",
                            "scale=1000:1000:force_original_aspect_ratio=decrease", "-frames:v", "1",
                            str(src.parent / f"{i}.jpg")], capture_output=True, timeout=12, check=True)
    elif item["kind"] == "video":
        item["kind"] = "audio"
    if any(t["codec_type"] == "audio" for t in streams):
        subprocess.run([*command, "-vn", "-t", "70", "-ac", "1", "-ar", "16000", str(src.parent / "clip.wav")],
                       capture_output=True, timeout=15, check=True)
        if duration > 70 or not duration:
            item["notice"] = "오디오는 최대 70초까지 제공"


def ingest(folder: Path, name: str, data: bytes):
    ext = Path(name).suffix.lower().lstrip(".")
    folder.mkdir()
    src = folder / "original.bin"
    src.write_bytes(data)
    item = dict(path=name, size=len(data), kind="document", original=f"{folder.name}/original.bin")
    text = ""
    try:
        if ext in IMAGES:
            item["kind"] = "image"
            if ext == "svg":
                text = data.decode("utf-8-sig")
                # Only self-contained geometry may be sent to a rasterizer.
                root = ET.fromstring(text)
                if any(el.tag.split("}")[-1] not in {"svg", "g", "path", "rect", "circle", "line", "polygon", "ellipse"}
                       or any("href" in k or "url" in v.lower() or k == "style" for k, v in el.attrib.items())
                       for el in root.iter()):
                    raise ValueError("external SVG")
                import cairosvg
                data = cairosvg.svg2png(bytestring=ET.tostring(root), output_width=1000, output_height=1000)
            if len(data) <= LIMIT and image_type("." + ext, data):
                (folder / ("0." + ext)).write_bytes(data)
            else:
                from PIL import Image
                with Image.open(io.BytesIO(data)) as image:
                    if image.width * image.height > 32_000_000:
                        raise ValueError("large image")
                    picture(image, folder / "0.jpg")
        elif ext == "pdf":
            item["kind"] = "pdf"
            text = pdf(data, folder, item)
        elif ext in OFFICE:
            text = office(data)
        elif ext in VIDEO + AUDIO and not (ext == "ts" and b"\0" not in data):
            item["kind"] = "video" if ext in VIDEO else "audio"
            media(src, item)
        elif ext in ("doc", "xls", "ppt", "hwp") or b"\0" in data:
            item["notice"] = "지원하지 않는 바이너리 형식"
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp949")
    except Exception:
        item["notice"] = "지원하지 않는 형식, 손상된 파일 또는 변환기 사용 불가"
    if item["kind"] == "image" and item.get("notice") and ext != "svg" and shutil.which("ffmpeg"):
        # Only pipe image decoders may consume the input, never a playlist or URL.
        try:
            out = subprocess.run(["ffmpeg", "-y", "-v", "error", "-protocol_whitelist", "pipe", "-f", "image2pipe",
                                  "-i", "pipe:0", "-frames:v", "1", "-vf", "scale=1200:1200:force_original_aspect_ratio=decrease",
                                  "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"], input=data, capture_output=True,
                                 check=True, timeout=12).stdout
            if out.startswith(b"\xff\xd8") and len(out) <= LIMIT:
                (folder / "0.jpg").write_bytes(out)
                item.pop("notice")
        except (OSError, subprocess.SubprocessError):
            pass
    if text:
        if len(text) > 100_000:
            item["notice"] = "앞 10만 자까지 제공"
        (folder / "text.txt").write_text(text[:100_000], encoding="utf-8")
        item["text"] = f"{folder.name}/text.txt"
    for key, suffixes in (("images", {".png", ".jpeg", ".jpg", ".webp"}), ("audio", AUDIO_TYPES)):
        item[key] = [f"{folder.name}/{p.name}" for p in sorted(folder.iterdir())
                     if p.suffix in suffixes and 0 < p.stat().st_size <= LIMIT]
    if not (text or item["images"] or item["audio"]):
        item.setdefault("notice", "추출 가능한 내용 없음")
    return item
