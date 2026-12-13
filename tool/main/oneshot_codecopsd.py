"""Read-only CodecOPSD readiness check. Run with M7's GPU Python, never the build's pip."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

REFERENCE = "tests/contract/images/packaged_food.jpg"
TEST = "test_model_adapter_loads_default_fp8_models_and_supports_hot_swap"
TARGET = "tests/contract/test_core_contract.py::" + TEST
PACKAGES = {"codecopsd-codec": "0.1.0", "imageio-ffmpeg": "0.7.0"}
WIDTH, HEIGHT = 448, 768
# Only this approved dependency change can be verified without a server update.
APPROVAL = {
    "scope": "maintenance",
    "reason": (
        "R12·A5·T7의 실제 CodecOPSD 결합 실측에 필요한 패치 디코더가 지정 GPU 환경에 없고 imageio-ffmpeg는 0.6.0이다. 기존 빌드 "
        "단계의 패키지 설치 금지를 유지하면서 maintenance 단계에서만 해당 의존성 설치를 허용한다. 후속 build 단계에는 M6의 가지치기·LoRA 결합, "
        "M5의 토큰 계측, scripts/measure_core.py의 adapters 증거 생산 수정이 남는다."
    ),
    "changes": [{"id": "T7", "before": "", "after": (
        "maintenance 단계에서 M7의 gpu_python()이 선택하는 Windows CUDA 환경에 공식 호환 휠 codecopsd-codec 0.1.0과 "
        "imageio-ffmpeg 0.7.0을 설치한다. 같은 인터프리터에서 실제 참조 입력을 인코딩하고 패치 디코더가 가지치기에 필요한 정보를 읽는지 확인한다. "
        "adapters 에피소드의 기존 T7 판정은 유지하며 동일 Ref2VA 조건에서 대응 LoRA 적용과 실제 디노이저 참조 토큰 감소를 실측한다. 설치 "
        "확인만으로 T7을 통과 처리하지 않는다."
    )}],
}


def requested(spec: dict) -> bool:
    """Only the approved adapters dependency change can be satisfied without a server update."""
    o = spec["oneshot"]
    stop = o.get("stopped") or {}
    if stop.get("reason") != "maintenance" or o.get("stage") != "build" or stop.get("state") != "build":
        return False
    entry = (spec.get("escalations") or [{}])[-1]
    answer = entry.get("answer") or {}
    if answer.get("value") != APPROVAL or (entry.get("escalation") or {}).get("target") != TARGET:
        return False
    return any(t.get("id") == "T7" and t.get("test_name") == TEST and (t.get("after_measure") or {}).get("episode") == "adapters"
               for t in (o.get("design") or {}).get("tests", []))


def verify(spec: dict) -> str:
    from fastapi import HTTPException
    from . import oneshot_build, oneshot_stuck, specs

    o = spec["oneshot"]
    entry, approval = spec["escalations"][-1], (o.get("told") or [{}])[-1]
    answer, path = entry["answer"], Path(spec["worktree"])
    key = entry.get("conflict_key") or []
    try:
        detail = oneshot_stuck.word(spec, answer["value"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if (answer.get("kind") != "person" or answer.get("proposed") != "spec-update"
            or approval.get("text") != detail or detail != o["stopped"].get("detail")
            or not 0 < entry.get("ts", 0) <= approval.get("ts", 0) or approval.get("stage") != "build"
            or not o.get("tests_head") or not o.get("design_head") or len(key) < 5 or not key[2]
            or key[:5] != [TARGET, "maintenance", oneshot_build.head(path), o["tests_head"], o["design_head"]]
            or REFERENCE not in (o.get("contract") or []) or o.get("inflight")):
        raise HTTPException(409, "T7 유지보수 승인과 현재 빌드가 일치하지 않습니다.")

    # Mirror M7's selector without importing application code into the server.
    python = Path(sys.prefix) / "envs/ai-generation/python.exe"
    if override := os.environ.get("AD_VIDEO_MAKER_GPU_PYTHON"):
        python = Path(override).resolve()
    elif Path(o.get("toolpaths", {}).get("paths", {}).get("python", "")).resolve() != Path(sys.executable).resolve():
        raise HTTPException(409, "M7의 기준 Python이 이 서버와 다릅니다. AD_VIDEO_MAKER_GPU_PYTHON을 확인하세요.")
    elif not python.is_file():
        python = Path(sys.executable)
    try:
        if specs.sh(["git", "diff", "--quiet", o["tests_head"], "--", REFERENCE], path).returncode:
            raise HTTPException(409, "T7 참조 이미지가 고정된 검사와 다릅니다.")
        result = specs.sh([str(python), "-I", str(Path(__file__).resolve()), str(path / REFERENCE)], path, timeout=90)
        if result.returncode:
            raise ValueError((result.stderr.strip().splitlines() or [f"exit {result.returncode}"])[-1][:300])
        data = json.loads(result.stdout)
        if (Path(data["python"]).resolve() != python.resolve() or data["packages"] != PACKAGES
                or data["macroblocks"] != WIDTH * HEIGHT // 256
                or not 0 < data["nonzero_residuals"] <= data["macroblocks"]
                or data["reference_sha256"] != hashlib.sha256((path / REFERENCE).read_bytes()).hexdigest()
                or oneshot_build.head(path) != key[2]):
            raise ValueError("T7 reference or decoder result changed")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, f"M7의 CodecOPSD 참조 인코딩·디코딩 확인 실패 ({python}) — {exc}") from exc
    return ("M7 codec readiness verified: " + json.dumps(data) + ". Do not install packages in build. "
            "T7 is still pending. Implement M6 pruning and LoRA, measure M5 reference tokens at the denoiser, "
            "and emit paired Ref2VA evidence from scripts/measure_core.py in adapters. Keep the pinned T7 checks.")


def probe(source: bytes) -> dict:
    for name, required in PACKAGES.items():
        if (actual := version(name)) != required:
            raise ValueError(f"{name} {actual}, expected {required}")

    import imageio_ffmpeg
    import numpy as np
    import torch
    from codecopsd_codec import read
    from PIL import Image

    if not torch.cuda.is_available():
        raise ValueError("CUDA unavailable")
    # Use the Ref2VA reference size and CodecOPSD's image preset, including the fixed x264 thread count.
    width, height = WIDTH, HEIGHT
    with Image.open(io.BytesIO(source)) as image:
        rgb = image.convert("RGB").resize((width, height)).tobytes()
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "reference.mp4")
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                        "-s", f"{width}x{height}", "-r", "16", "-i", "-", "-an", "-c:v", "libx264",
                        "-preset", "superfast", "-crf", "35", "-g", "1", "-threads", str(height // 32),
                        "-pix_fmt", "yuv444p", "-x264-params", "keyint=1:min-keyint=1:scenecut=0:bframes=0:ref=1:aq-mode=0",
                        path], input=rgb, check=True, timeout=30)
        motion, residual, skip = read(path, 1, height, width, 1)
    shape = (height // 16, width // 16)
    motion = np.frombuffer(motion, np.int32).reshape(shape)
    residual = np.frombuffer(residual, np.int32).reshape(shape)
    skip = np.frombuffer(skip, np.uint8).reshape(shape)
    if (motion < 0).any() or (residual < 0).any() or (skip > 1).any() or not residual[skip == 0].any():
        raise ValueError("invalid motion, luma residual or skip data")
    return {"python": sys.executable, "packages": PACKAGES, "reference_sha256": hashlib.sha256(source).hexdigest(),
            "macroblocks": int(skip.size), "nonzero_residuals": int(np.count_nonzero(residual))}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(probe(Path(sys.argv[1]).read_bytes())))
