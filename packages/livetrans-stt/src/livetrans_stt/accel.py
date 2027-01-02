"""Cross-platform hardware acceleration and thread budgeting for the model worker.

Uses only the Python standard library and optional ``onnxruntime`` so isolated
worker runtimes stay completely self-contained without PyTorch or app imports.
"""
from __future__ import annotations

import logging
import os
import platform
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("livetrans_stt.accel")


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64")


@lru_cache(maxsize=1)
def apple_p_core_count() -> int:
    """Return Apple Silicon performance-core count via ``sysctl``, or 0 if unavailable."""
    if not is_apple_silicon():
        return 0
    try:
        out = subprocess.run(
            ["sysctl", "-n", "hw.perflevel0.physicalcpu"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if out.returncode == 0:
            val = int(out.stdout.strip())
            if val > 0:
                return val
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return 0


def default_onnx_threads(*, max_threads: int = 4) -> int:
    """Pick an ONNX intra-op thread count that avoids starving audio/VAD or E-cores."""
    p_cores = apple_p_core_count()
    if p_cores > 0:
        # Leave at least 1 P-core for audio/VAD + translation while avoiding E-core stalls.
        return max(1, min(max_threads, p_cores - 1 if p_cores > 2 else p_cores))
    cpu = os.cpu_count() or 2
    return max(1, min(max_threads, cpu // 2))


def available_onnx_providers() -> tuple[str, ...]:
    try:
        import onnxruntime as ort

        return tuple(ort.get_available_providers())
    except Exception:
        return ("CPUExecutionProvider",)


def has_coreml_provider() -> bool:
    return is_macos() and "CoreMLExecutionProvider" in available_onnx_providers()


def has_cuda_onnx_provider() -> bool:
    return "CUDAExecutionProvider" in available_onnx_providers()


def normalize_ct2_device(device: str) -> tuple[str, str]:
    """Map user device choice to a valid ``(ct2_device, compute_type)`` pair.

    CTranslate2 supports ``cuda`` and ``cpu`` (with Apple Accelerate AMX on arm64
    macOS), not ``mps``. Mapping ``mps``/``coreml`` cleanly to ``cpu`` + ``int8``
    avoids spurious initialization failures on macOS.
    """
    req = (device or "auto").strip().lower() or "auto"
    if req in ("mps", "coreml"):
        return "cpu", "int8"
    if req == "cuda":
        if is_macos():
            return "cpu", "int8"
        return "cuda", "float16"
    return "cpu", "int8"


def create_onnx_session(
    model_path: Path | str,
    *,
    device: str = "auto",
    intra_threads: int | None = None,
    inter_threads: int = 1,
    allow_coreml: bool = False,
    session_cls=None,
):
    """Build an optimized ``onnxruntime.InferenceSession`` and return ``(session, device_label)``.

    ``allow_coreml`` defaults to ``False`` for dynamic-shape int8 RNN/Conformer graphs
    that can trigger CoreML recompilation overhead on variable-length speech; pass
    ``allow_coreml=True`` (or request ``device='mps'``/``'coreml'`` explicitly) to
    attempt CoreML with automatic fallback to CPU.
    """
    import onnxruntime as ort

    factory = ort.InferenceSession if session_cls is None else session_cls
    req = (device or "auto").strip().lower() or "auto"
    threads = default_onnx_threads() if intra_threads is None else max(1, int(intra_threads))

    def _make_opts() -> ort.SessionOptions:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = max(1, int(inter_threads))
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.enable_mem_pattern = True
        opts.enable_cpu_mem_arena = True
        opts.log_severity_level = 3
        return opts

    avail = available_onnx_providers()
    path_str = str(model_path)

    # 1. Explicit CUDA request (when CUDA EP is installed).
    if req == "cuda" and "CUDAExecutionProvider" in avail:
        try:
            sess = factory(
                path_str,
                _make_opts(),
                providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
            )
            return sess, "cuda"
        except Exception as exc:
            log.warning("ONNX CUDA 初始化失败 (%s)，回退到 CPU", type(exc).__name__)

    # 2. Apple Silicon CoreML EP (explicit mps/coreml or opted-in auto).
    use_coreml = is_apple_silicon() and "CoreMLExecutionProvider" in avail and (
        req in ("mps", "coreml") or (req == "auto" and allow_coreml)
    )
    if use_coreml:
        try:
            coreml_opts = {
                "ModelFormat": "MLProgram",
                "MLComputeUnits": "CPUAndNeuralEngine",
            }
            sess = factory(
                path_str,
                _make_opts(),
                providers=[("CoreMLExecutionProvider", coreml_opts), "CPUExecutionProvider"],
            )
            return sess, "coreml"
        except Exception as exc:
            log.warning("ONNX CoreML 初始化失败 (%s)，回退到 Apple Silicon CPU", type(exc).__name__)

    # 3. Optimized CPU fallback (Accelerate AMX on Apple Silicon, AVX/VNNI on x86).
    sess = factory(
        path_str,
        _make_opts(),
        providers=["CPUExecutionProvider"],
    )
    return sess, "cpu"
