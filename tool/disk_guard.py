"""Watch disk headroom and audit new large copies at the turn's exit, without a cache size limit or eviction."""

from __future__ import annotations

import hashlib
import heapq
import os
import shutil
import stat
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

import netcap
from common import is_junction

MIN_FREE_BYTES = 20 * 1024**3
CRITICAL_FREE_BYTES = 10 * 1024**3
FLOOR_MIN_DROP_BYTES = 256 * 1024**2
FLOOR_LOCAL_BYTES = 64 * 1024**2
MAX_LOCAL_AMPLIFICATION_BYTES = 15 * 1024**3
LARGE_FILE_BYTES = 500 * 1024**2
NEAR_COPY_MIN_BYTES = 6 * 1024**3
ORPHAN_TMP_BYTES = 100 * 1024**2
WEIGHT_SUFFIXES = {".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".gguf", ".onnx"}
TMP_SUFFIXES = {".tmp", ".part", ".incomplete"}
HF_STANDARD_DIRS = {"hub", "datasets", "assets", "xet", "modules", "stored_tokens", "token"}
SKIP = {".git", "node_modules", "__pycache__"}


def shared_cache_roots() -> list[Path]:
    root = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface").expanduser()
    return [root]


def _files(roots: Iterable[Path], *, temporary=False):
    seen = set()
    for root in roots:
        if root.is_symlink() or is_junction(root):
            continue
        for parent, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if d not in SKIP and not (Path(parent) / d).is_symlink()
                       and not is_junction(Path(parent) / d)]
            for name in names:
                if temporary and not name.lower().endswith(tuple(TMP_SUFFIXES)):
                    continue
                path = Path(parent) / name
                if path in seen:
                    continue
                seen.add(path)
                try:
                    info = path.lstat()
                    if stat.S_ISREG(info.st_mode):
                        yield path, info
                except OSError:   # a file removed during enumeration has nothing left to audit
                    continue


def _stamp(stat) -> tuple[int, int]:
    return stat.st_size, stat.st_mtime_ns


def _same_inode(a, b) -> bool:
    return bool(a.st_ino) and (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _size(size: int) -> str:
    return f"{size / 1024**3:.2f} GiB ({size:,} bytes)"


def _ancestor(path: Path) -> Path:
    while not path.exists() and path.parent != path:
        path = path.parent
    return path.resolve()


def _drive_key(path: Path):
    drive = os.path.splitdrive(str(path))[0] if os.name == "nt" else ""
    return drive.upper() if drive else path.stat().st_dev


def _counter(value):
    return (None, value) if type(value) is int else value


def _absolute(path):
    return Path(os.path.normpath(Path(path).absolute()))


class DiskWatch:
    def __init__(self, watch_roots: Iterable[Path], drive_path: Path, hf_roots: Iterable[Path] = (),
                 on_trip: Callable[[str, str], None] | None = None, poll_interval: float = 5.0,
                 disk_usage_fn=None, net_bytes_fn=None, drive_key_fn=None,
                 extra_roots: Callable[[], Iterable[Path]] | None = None, *, min_free_bytes: int = MIN_FREE_BYTES,
                 critical_free_bytes: int = CRITICAL_FREE_BYTES, floor_min_drop_bytes: int = FLOOR_MIN_DROP_BYTES,
                 max_local_amplification_bytes: int = MAX_LOCAL_AMPLIFICATION_BYTES,
                 large_file_bytes: int = LARGE_FILE_BYTES, near_copy_min_bytes: int = NEAR_COPY_MIN_BYTES,
                 orphan_tmp_bytes: int = ORPHAN_TMP_BYTES, tmp_only_roots: Iterable[Path] = ()):
        self.tmp_only_roots = tuple(dict.fromkeys(_absolute(p) for p in tmp_only_roots))
        self.roots = list(dict.fromkeys(_absolute(p) for p in watch_roots))
        self.extra_roots = extra_roots
        self.drive_path = drive_path
        self.hf_roots = [_absolute(p) for p in hf_roots]
        self.on_trip, self.poll_interval = on_trip, poll_interval
        self.disk_usage = disk_usage_fn or shutil.disk_usage
        self.net_bytes = net_bytes_fn or netcap.download_counter
        self.drive_key = drive_key_fn or _drive_key
        self.free_before: dict[Path, int] = {}
        self._floor_recheck: dict[Path, tuple[int, int]] = {}
        self.net_before = self._net_token = self._net_last = None
        self._started = False
        self.min_free_bytes, self.critical_free_bytes = min_free_bytes, critical_free_bytes
        self.floor_min_drop_bytes = floor_min_drop_bytes
        self.max_local_amplification_bytes = max_local_amplification_bytes
        self.large_file_bytes, self.near_copy_min_bytes = large_file_bytes, near_copy_min_bytes
        self.orphan_tmp_bytes = orphan_tmp_bytes
        self.baseline: dict[Path, tuple[int, int]] = {}
        self.hf_existing: set[Path] = set()
        self._small = {}
        self.tripped: tuple[str, str] | None = None
        self._stop = threading.Event()
        self._poll_lock = threading.RLock()
        self._thread = None
        self._hashes = {}

    def start(self):
        with self._poll_lock:
            if self._started:
                return self
            roots, volumes = self._roots(), set()
            for root in [_absolute(self.drive_path), *roots, *self.tmp_only_roots]:
                try:
                    ancestor = _ancestor(root)
                    key = self.drive_key(ancestor)
                    if key not in volumes:
                        self.free_before[ancestor] = self.disk_usage(ancestor).free
                        volumes.add(key)
                except OSError:   # an unavailable auxiliary volume does not prevent watching the others
                    continue
            if (net := _counter(self.net_bytes())) is not None:
                self._net_token, self.net_before = net
                self._net_last = self.net_before
            floor = min(self.large_file_bytes, self.orphan_tmp_bytes, max(1, self.max_local_amplification_bytes // 4))
            for path, info in self._watched(roots):
                if info.st_size >= floor:
                    self.baseline[path] = _stamp(info)
                else:
                    self._small[path] = info.st_size
                for root in self.hf_roots:
                    if path.is_relative_to(root) and len(parts := path.relative_to(root).parts) > 1:
                        self.hf_existing.add(root / parts[0])
            self._started = True
            self.poll()   # a drive already below the critical floor must not wait for the first interval
            self._thread = threading.Thread(target=self._run, name="disk-watch", daemon=True)
            try:
                self._thread.start()
            except BaseException:
                self._thread = None
                raise
        return self

    __enter__ = start

    def __exit__(self, *_):
        self.close()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval):
            self.poll()

    def _roots(self) -> list[Path]:
        roots = list(self.roots)
        try:
            if self.extra_roots is not None:
                roots.extend(_absolute(p) for p in self.extra_roots())
        except OSError:   # discovering transient episode folders may race with their creation or removal
            pass
        return list(dict.fromkeys(roots))

    def poll(self) -> None:
        with self._poll_lock:
            self._poll()

    def _temporary(self, path):
        return any(path.is_relative_to(root) for root in self.tmp_only_roots)

    def _watched(self, roots):
        for path, info in _files(roots):
            if not self._temporary(path):
                yield path, info
        yield from _files(self.tmp_only_roots, temporary=True)

    def _growth(self, path, info):
        before = self.baseline.get(path)
        return info.st_size - (before[0] if before else self._small.get(path, 0))

    def _floor_growth(self, volume):
        """Count positive deltas and retain the largest three in the same scan. No readable files means unknown."""
        roots = self._roots()
        measured, total, top = False, 0, []
        try:
            for path, info in self._watched(roots):
                delta = self._growth(path, info)
                if (measured and delta <= 0) or not self._same_volume(path, volume):
                    continue
                measured = True
                if delta > 0:
                    total += delta
                    heapq.heappush(top, (delta, path))
                    if len(top) > 3:
                        heapq.heappop(top)
        except OSError:
            measured = False
        largest = "".join(f" — {path} (+{_size(delta)})" for delta, path in sorted(top, reverse=True))
        return total if roots and measured else None, largest

    def _nonstandard_changed(self) -> list[tuple[Path, os.stat_result, int]]:
        floor = min(self.orphan_tmp_bytes, max(1, self.max_local_amplification_bytes // 4))
        out = []
        for path, info in _files(self._roots()):
            if (info.st_size >= floor and (delta := self._growth(path, info)) > 0
                    and not self._temporary(path) and not self._standard(path)):
                out.append((path, info, delta))
        return out

    def _check_amplification(self, total: int, net_delta: int) -> tuple[str, str]:
        if total - net_delta < self.max_local_amplification_bytes:
            return "", ""
        grown = self._nonstandard_changed()
        local = sum(delta for _, _, delta in grown)
        amp = min(total, local) - net_delta
        if amp < self.max_local_amplification_bytes:
            return "", ""
        top = sorted(grown, key=lambda item: item[1].st_size, reverse=True)[:5]
        paths = "; ".join(f"{p} ({_size(s.st_size)})" for p, s, _ in top)
        return "amplification", f"다운로드를 제외한 로컬 디스크 쓰기가 과도하다: {_size(amp)} — {paths}"

    def _poll(self) -> None:
        if not self._started or self.tripped and self.tripped[0] == "disk_floor":
            return
        kind, why = "", ""
        total, complete = 0, True
        for path, before in self.free_before.items():
            try:
                free = self.disk_usage(path).free
            except OSError:
                complete = False
                continue
            used = max(0, before - free)
            total += used
            critical = free < self.critical_free_bytes
            if not critical:
                if free >= self.min_free_bytes or used < self.floor_min_drop_bytes:
                    self._floor_recheck.pop(path, None)
                    continue
                # Recheck on recovery too, so subsequent local writes cannot hide behind an earlier low point.
                if (window := self._floor_recheck.get(path)) and window[0] < free <= window[1] and not self._stop.is_set():
                    continue
            local, largest = self._floor_growth(path)
            limit = min(self.floor_min_drop_bytes, FLOOR_LOCAL_BYTES)
            if not critical and local is not None and local < limit:
                # Recheck after the remaining local allowance, without rebasing amplification's starting free space.
                self._floor_recheck[path] = free - (limit - local), free
                continue
            kind, why = "disk_floor", f"디스크 여유 공간이 부족하다: {path} — 남음 {_size(free)}, 감소 {_size(used)}"
            why += largest
            break
        if not kind and not self.tripped and complete and self.net_before is not None \
                and (net := _counter(self.net_bytes())) is not None:
            token, count = net
            if token != self._net_token or count < self._net_last:
                self.net_before = None   # a restarted proxy cannot account for this window's earlier downloads
                return
            self._net_last = count
            kind, why = self._check_amplification(total, count - self.net_before)
        if kind:
            self.tripped = kind, why
            if kind == "disk_floor":
                self._stop.set()
            # Keep the floor armed after amplification until the producer has actually stopped.
            if self.on_trip:
                self.on_trip(kind, why)

    def _changed(self, files=None) -> dict:
        return {p: s for p, s in (files.items() if files is not None else self._watched(self._roots()))
                if s.st_size >= self.orphan_tmp_bytes and (p not in self.baseline or s.st_size > self.baseline[p][0])}

    def _standard(self, path: Path) -> bool:
        for root in self.hf_roots:
            if path.is_relative_to(root):
                parts = path.relative_to(root).parts
                if len(parts) >= 4 and parts[0] == "hub" and parts[1].startswith("models--") \
                        and parts[2] in {"blobs", "snapshots"}:
                    return True
                if len(parts) >= 2 and parts[0] == "xet":
                    return True
        return False

    def _same_volume(self, a: Path, b: Path) -> bool:
        try:
            return self.drive_key(a) == self.drive_key(b)
        except OSError:
            return True

    def _digest(self, path: Path, stat, full=False):
        key = path, _stamp(stat), full
        if key not in self._hashes:
            digest = hashlib.sha256()
            with path.open("rb") as file:
                if full:
                    while data := file.read(1024 * 1024):
                        digest.update(data)
                else:
                    digest.update(file.read(1024 * 1024))
                    file.seek(max(0, stat.st_size - 1024 * 1024))
                    digest.update(file.read(1024 * 1024))
            if _stamp(path.stat()) != _stamp(stat):
                raise OSError("file changed during hashing")
            self._hashes[key] = digest.digest()
        return self._hashes[key]

    def _classify_copy(self, path: Path, stat, item: dict, existing: dict) -> tuple[dict | None, dict | None]:
        near = None
        for old, before in existing.items():
            if _same_inode(stat, before) or not self._same_volume(path, old):
                continue
            if stat.st_size == before.st_size:
                try:
                    if self._digest(path, stat) == self._digest(old, before) \
                            and self._digest(path, stat, True) == self._digest(old, before, True):
                        return {**item, "original": str(old)}, None
                except OSError:
                    continue
            if near is None and path.suffix.lower() in WEIGHT_SUFFIXES and stat.st_size >= self.near_copy_min_bytes \
                    and not self._standard(path) and (old.suffix.lower() in WEIGHT_SUFFIXES or self._standard(old)) \
                    and 0.90 * before.st_size <= stat.st_size <= 1.10 * before.st_size:
                near = {**item, "original": str(old)}
        return None, near

    def audit(self) -> dict:
        result = {"tripped": self.tripped, "duplicates": [], "near_copies": [], "cache_pollution": [], "orphan_temps": []}
        if not self._started:
            return result
        files = dict(self._watched(self._roots()))
        changed = self._changed(files)
        existing = {p: s for p, s in files.items() if p in self.baseline and p not in changed and not self._temporary(p)}
        for path in sorted(changed, key=lambda p: (not self._standard(p), str(p).casefold(), str(p))):
            stat = changed[path]
            item = {"path": str(path), "size": stat.st_size}
            if path.suffix.lower() in TMP_SUFFIXES:
                result["orphan_temps"].append(item)
            if self._temporary(path) or stat.st_size < self.large_file_bytes:
                continue
            for root in self.hf_roots:
                if path.is_relative_to(root) and len(parts := path.relative_to(root).parts) > 1 \
                        and parts[0] not in HF_STANDARD_DIRS \
                        and (root / parts[0] not in self.hf_existing or stat.st_size >= self.near_copy_min_bytes):
                    result["cache_pollution"].append(item)
                    break
            if any(_same_inode(stat, before) for before in existing.values()):
                existing[path] = stat
                continue
            dup, near = self._classify_copy(path, stat, item, existing)
            if dup is not None:
                result["duplicates"].append(dup)
            elif near is not None:
                result["near_copies"].append(near)
            existing[path] = stat
        return result

    def close(self) -> dict:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        if self._thread is not None:
            self.poll()   # a short turn can finish before the first polling interval
        return self.audit()


def reason(result: dict) -> str:
    found = [result["tripped"][1]] if result.get("tripped") else []
    for key, label in (("duplicates", "대형 파일 중복"), ("near_copies", "거의 같은 크기의 가중치 사본"),
                       ("cache_pollution", "공유 HF 캐시의 비표준 폴더"), ("orphan_temps", "남겨진 임시 파일")):
        for item in result.get(key, []):
            original = f" ← {item['original']}" if item.get("original") else ""
            found.append(f"{label}: {item['path']} ({_size(item['size'])}){original}")
    return ("; ".join(found) + ". 같은 볼륨에 이미 저장된 대형 가중치는 디스크에 사본을 중복 복제하지 말고 원본에서 직접 로드하세요"
            "(느린 HDD에서 빠른 SSD로의 1회성 이전은 예외). "
            "임시 `.tmp`/`.part`/`.incomplete` 파일은 종료 전 정리하세요. 캐시 크기 상한이나 자동 퇴거는 추가하지 마세요.") if found else ""
