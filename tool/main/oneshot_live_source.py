"""Acquire an independent live reference and align retained product video to its audio timeline."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from common import process
from . import oneshot_ear as ear
from .oneshot_kept import plain


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Recording:
    def __init__(self, url, folder, halt):
        self.path = folder / "independent.ts"
        self.proc = self.job = None
        if Path(url).is_absolute() and Path(url).is_file():
            self.path = Path(url)
            self.broadcast = self.path.name
            return
        if not url.startswith(("https://", "http://")):
            raise ValueError("독립 녹화 원본의 입력 주소가 올바르지 않습니다")
        try:
            metadata = ear.ran([sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-warnings", "-J",
                                "-f", "best[vcodec!=none][acodec!=none]", "--", url], halt, 120, "생방송 원본 주소 확인 실패")
        except ear.Deaf:
            raise ValueError("독립 녹화에 필요한 생방송 영상과 소리 주소를 가져오지 못했습니다") from None
        if not metadata:
            raise ValueError("생방송 원본 주소 확인이 중단됐습니다")
        info = json.loads(metadata)
        if not info.get("is_live") or not info.get("id") or not str(info.get("url")).startswith(("http://", "https://")):
            raise ValueError("독립 녹화할 생방송의 식별자와 미디어 주소가 필요합니다")
        self.broadcast = info["id"]
        self.start(info["url"], halt)

    def start(self, url, halt):
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-rw_timeout", "20000000", "-i", url,
                "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-flush_packets", "1", "-f", "mpegts", str(self.path)]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=os.name != "nt", **{**process.background_options(), "creationflags":
                                     process.background_options().get("creationflags", 0) | process.SUSPENDED})
        try:
            self.job = process.contained(self.proc)
            if not self.job:
                raise ValueError("독립 녹화 프로세스를 실측 실행에 연결하지 못했습니다")
            process.resumed(self.proc)
            deadline = time.monotonic() + 45
            while not (self.path.exists() and self.path.stat().st_size):
                if self.proc.poll() is not None or halt.is_set() or time.monotonic() >= deadline:
                    raise ValueError("독립 녹화가 첫 영상 데이터를 받지 못했습니다")
                time.sleep(0.1)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.proc:
            try:
                if self.job and self.proc.poll() is None:
                    self.proc.communicate(b"q\n", timeout=8)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                process.terminated(self.job)
                if self.proc.poll() is None:
                    self.proc.kill()
                self.proc.wait()
                self.proc = self.job = None


def frames(path, scratch, halt):
    import numpy as np
    # Keep timestamps from decoded frames. Sampling with select preserves irregular media timestamps.
    target = scratch / "frames.gray"
    args = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-threads", "2", "-copyts", "-i", str(path), "-an",
            "-vf", "select='isnan(prev_selected_t)+gte(t-prev_selected_t,0.089)',scale=16:16,format=gray,showinfo",
            "-fps_mode", "passthrough", "-threads", "1", "-f", "rawvideo", str(target)]
    # showinfo is on stderr. Save the log to disk and keep only the selected timestamps.
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                                **process.background_options())
        try:
            while proc.poll() is None:
                if halt.is_set():
                    raise ValueError("영상 정렬이 중단됐습니다")
                time.sleep(0.1)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        if proc.returncode:
            raise ValueError("영상 정렬용 프레임을 디코딩하지 못했습니다")
        log.seek(0)
        times = [float(m[1]) for line in log if (m := re.search(rb"showinfo_.*?pts_time:([\d.eE+\-]+)", line))]
    pixels = np.fromfile(target, dtype=np.uint8).reshape(-1, 256)
    if len(times) < 2 or len(times) != len(pixels) or any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("영상 정렬용 프레임 시간표가 불완전합니다")
    probe = ear.ran(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=start_time",
                     "-of", "json", str(path)], halt, 120, "오디오 시작 시각을 읽지 못했습니다")
    audio = json.loads(probe or "{}").get("streams", [])
    if not audio or not math.isfinite(start := float(audio[0]["start_time"])):
        raise ValueError("원본 영상에 오디오 시작 시각이 없습니다")
    return np.array(times) - start, pixels


def align(original, root, files, halt):
    import numpy as np
    anchors, offset, prefix = [], [], 0.0
    if not files:
        raise ValueError("실제 출력에 사용한 영상 조각이 없습니다")
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        timeline, reference = frames(original, scratch, halt)
        previous = None
        for item in files:
            path = root / item["path"]
            if not path.resolve().is_relative_to(root.resolve()) or not plain(path) or digest(path) != item["sha256"]:
                raise ValueError("영상 정렬에 사용할 출력 조각의 경로나 해시가 일치하지 않습니다")
            seq = item.get("seq")
            if type(seq) is not int or previous is not None and seq <= previous:
                raise ValueError("출력 조각의 재생 순서를 확인하지 못했습니다")
            previous = seq
            ts, images = frames(path, scratch, halt)
            # Decoded audio length sets the next clip's audio zero, independently of transport timestamps.
            pcm = scratch / "audio.pcm"
            if ear.ran(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar",
                        "24000", "-f", "s16le", str(pcm)], halt, 600, "출력 조각의 소리 길이를 읽지 못했습니다") is None:
                raise ValueError("영상 정렬이 중단됐습니다")
            for i in sorted({*range(0, len(ts), 5), len(ts) - 1}):
                if halt.is_set():
                    raise ValueError("영상 정렬이 중단됐습니다")
                # Bound temporary arrays even for multi-hour broadcasts.
                errors = np.concatenate([np.square(chunk.astype(np.float32) - images[i]).mean(axis=1)
                                         for chunk in np.array_split(reference, max(1, math.ceil(len(reference) / 4096)))])
                best = int(errors.argmin())
                near = timeline[errors <= errors[best] + max(6.5, errors[best] * .25)]
                if errors[best] > 130 or near.max() - near.min() > .24:
                    raise ValueError("독립 원본에서 출력 장면을 한 시각으로 식별하지 못했습니다")
                at = float(ts[i]) + prefix
                matched = float(timeline[best])
                anchors.append({"output_s": at, "source_s": matched})
                offset.append(matched - at)
            prefix += pcm.stat().st_size / 48000
            if digest(path) != item["sha256"]:
                raise ValueError("영상 정렬 중에 출력 조각이 바뀌었습니다")
    if len(offset) < 3 or max(offset) - min(offset) > .24 or (start := (max(offset) + min(offset)) / 2) < 0:
        raise ValueError("첫 장면부터 마지막 장면까지 일관된 영상 정렬을 확인하지 못했습니다")
    return start, {"basis": "video-and-file-media-times", "precision_s": .12, "anchors": anchors,
                   "coverage_s": [0, prefix], "uncertainty": []}
