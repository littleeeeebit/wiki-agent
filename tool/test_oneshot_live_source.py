"""Video correspondence is measured on the source audio timeline, even with independent clip timestamps."""

import threading
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from main import oneshot_live_source as source


@pytest.mark.parametrize("second,repeat,short,ready", [
    (20, False, False, True), (25, False, False, False), (15, False, False, False),
    (20, True, False, False), (20, False, True, False),
])
def test_piece_order_uses_decoded_scenes_and_audio_duration(tmp_path, second, repeat, short, ready):
    ref = tmp_path / "source.ts"
    ref.write_bytes(b"reference")
    scene = np.random.default_rng(19).integers(0, 256, (50, 256), dtype=np.uint8)
    if repeat:
        scene[:] = scene[0]
    pictures = {ref: scene[:15] if short else scene}
    files = []
    for seq, start in enumerate((10, second)):
        fragment = tmp_path / f"piece-{99-seq}.ts"
        fragment.write_bytes(bytes([seq]))
        pictures[fragment] = scene[start:start + 10]
        files.append({"path": fragment.name, "sha256": source.digest(fragment), "seq": 40 + seq})

    def frames(path, scratch, halt):
        return np.arange(len(pictures[path])) / 10, pictures[path]

    def decode(argv, *_):
        Path(argv[-1]).write_bytes(bytes(48000))
        return ""

    with patch.object(source, "frames", frames), patch.object(source.ear, "ran", decode):
        if ready:
            at, proof = source.align(ref, tmp_path, files, threading.Event())
            assert at == pytest.approx(1) and proof["coverage_s"] == [0, 2]
        else:
            with pytest.raises(ValueError):
                source.align(ref, tmp_path, files, threading.Event())
