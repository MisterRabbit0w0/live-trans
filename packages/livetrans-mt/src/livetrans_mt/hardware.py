"""Standalone hardware and filesystem helpers for ``livetrans-mt``.

Uses only the Python standard library so ``livetrans-mt`` stays decoupled from
both ``livetrans`` and ``livetrans-stt``.
"""
from __future__ import annotations

import os
import platform
import subprocess
import sys
from functools import lru_cache
from pathlib import Path


def models_dir() -> Path:
    """Base runtime directory containing model folders (shared convention with LiveTrans)."""
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "livetrans" / "models"
        return Path(sys.executable).resolve().parent / "models"
    return Path(sys.prefix) / "livetrans-models"


def detect_free_vram_mb() -> int:
    """Query free NVIDIA VRAM in MB via ``nvidia-smi``, returning 0 when unavailable."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=flags,
        )
        if out.returncode != 0:
            return 0
        return max(int(line) for line in out.stdout.split() if line.strip().isdigit())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


@lru_cache(maxsize=1)
def apple_p_core_count() -> int:
    """Return Apple Silicon performance-core count via ``sysctl``, or 0 if unavailable."""
    if sys.platform != "darwin" or platform.machine().lower() not in ("arm64", "aarch64"):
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


def open_directory(path: Path) -> None:
    """Open ``path`` in the platform file manager without host app dependencies."""
    target = Path(path)
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])
