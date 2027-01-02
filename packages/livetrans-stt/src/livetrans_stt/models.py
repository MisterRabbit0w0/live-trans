"""Speech models stored inside the runtime environment.

Loading never touches the network: a model is used only after an explicit
``download`` put it under ``models_dir()``, next to the interpreter that runs
it. A source checkout keeps them in ``<venv>/livetrans-models``, a frozen
build in ``models/`` beside the executable, an external runtime in its own
environment, so each model sits with the packages that can run it.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

log = logging.getLogger("livetrans_stt.models")

SENSEVOICE_MODEL = "sensevoice-small"
SENSEVOICE_LANGUAGES = frozenset({"auto", "zh", "en", "ja", "ko", "yue"})
X_ASR_MODEL = "x-asr-zh-en"
X_ASR_STREAMING_MODEL = "x-asr-zh-en-streaming"
X_ASR_LANGUAGES = frozenset({"auto", "zh", "en"})
PARAKEET_V3_MODEL = "parakeet-tdt-0.6b-v3"
PARAKEET_JA_MODEL = "parakeet-ja-dialogue"
KOTOBA_WHISPER_JA = "kotoba-whisper-v2"
WHISPER_TURBO_KO = "whisper-turbo-ko"
PARAKEET_LANGUAGES = frozenset({
    "auto", "en", "bg", "hr", "cs", "da", "nl", "et", "fi", "fr", "de",
    "el", "hu", "it", "lv", "lt", "mt", "pl", "pt", "ro", "sk", "sl",
    "es", "sv", "ru", "uk",
})
MOONSHINE_TINY_MODEL = "moonshine-tiny"
STREAMING_ONNX_ARCHITECTURES = frozenset({"streaming_ctc", "moonshine"})

REPOS = {
    X_ASR_MODEL: "csukuangfj2/sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03",
    X_ASR_STREAMING_MODEL: (
        "lorneluo/sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05"
    ),
    PARAKEET_V3_MODEL: "istupakov/parakeet-tdt-0.6b-v3-onnx",
    PARAKEET_JA_MODEL: "ktat/sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-dialogue-int8",
    KOTOBA_WHISPER_JA: "kotoba-tech/kotoba-whisper-v2.0-faster",
    WHISPER_TURBO_KO: "twtsummery/ghost613-whisper-large-v3-turbo-korean-ct2",
    SENSEVOICE_MODEL: "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
    MOONSHINE_TINY_MODEL: "onnx-community/moonshine-tiny-ONNX",
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "base.en": "Systran/faster-whisper-base.en",
    "small.en": "Systran/faster-whisper-small.en",
    "medium.en": "Systran/faster-whisper-medium.en",
}
# What faster-whisper itself fetches; weights in other formats are skipped.
FILES = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
REQUIRED = ("config.json", "model.bin")
SENSEVOICE_FILES = ["model.int8.onnx", "tokens.txt"]
SENSEVOICE_REQUIRED = ("model.int8.onnx", "tokens.txt")
ZIPFORMER_FILES = [
    "encoder*.int8.onnx",
    "decoder*.int8.onnx",
    "decoder*.onnx",
    "joiner*.int8.onnx",
    "tokens.txt",
    "livetrans-model.json",
]
PARAKEET_FILES = [
    "nemo128.onnx",
    "encoder-model.int8.onnx",
    "decoder_joint-model.int8.onnx",
    "vocab.txt",
    "config.json",
    "livetrans-model.json",
]
PARAKEET_JA_FILES = [
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "joiner.int8.onnx",
    "tokens.txt",
    "livetrans-model.json",
]
MOONSHINE_FILES = [
    "onnx/encoder_model_quantized.onnx",
    "onnx/decoder_model_merged_quantized.onnx",
    "encoder_model*.onnx",
    "decoder_model*.onnx",
    "tokenizer.json",
    "tokens.txt",
    "config.json",
]
STREAMING_CTC_FILES = [
    "encoder*.int8.onnx",
    "encoder*.onnx",
    "model*.int8.onnx",
    "model*.onnx",
    "onnx/encoder*.onnx",
    "tokens.txt",
    "tokenizer.json",
    "livetrans-model.json",
]
MARKER = "livetrans-model.json"
PROGRESS_INTERVAL = 0.5

GPU_LARGE = [
    "large-v3-turbo", "large-v3", "medium", "small",
    X_ASR_MODEL, PARAKEET_V3_MODEL, SENSEVOICE_MODEL, "base", "tiny",
]
GPU_SMALL = ["small", X_ASR_MODEL, SENSEVOICE_MODEL, "base", "tiny"]
CPU_SMALL = [
    SENSEVOICE_MODEL, X_ASR_MODEL, X_ASR_STREAMING_MODEL,
    PARAKEET_V3_MODEL, "small", "base", "tiny",
]
CPU_ZH = [
    X_ASR_MODEL, X_ASR_STREAMING_MODEL, SENSEVOICE_MODEL, "small", "base", "tiny",
]
CPU_EN = [
    X_ASR_MODEL, PARAKEET_V3_MODEL, X_ASR_STREAMING_MODEL,
    SENSEVOICE_MODEL, "small", "base", "tiny",
]
CPU_JA = [PARAKEET_JA_MODEL, SENSEVOICE_MODEL, "small", "base", "tiny"]
CPU_KO = [SENSEVOICE_MODEL, "small", "base", "tiny"]
JA_GPU_LARGE = [
    KOTOBA_WHISPER_JA, "large-v3-turbo", "large-v3",
    PARAKEET_JA_MODEL, SENSEVOICE_MODEL, "medium", "small",
]
JA_GPU_SMALL = ["small", PARAKEET_JA_MODEL, SENSEVOICE_MODEL, "base", "tiny"]
KO_GPU_LARGE = [
    WHISPER_TURBO_KO, "large-v3-turbo", "large-v3",
    SENSEVOICE_MODEL, "medium", "small",
]
KO_GPU_SMALL = ["small", SENSEVOICE_MODEL, "base", "tiny"]
SMALL = ["small", "base", "tiny"]
SMALL_EU = ["small", PARAKEET_V3_MODEL, "base", "tiny"]
# Whisper v1/v2 (tiny/base/small/medium) lack <|yue|>; Cantonese requires v3 or SenseVoice.
YUE_GPU_LARGE = ["large-v3-turbo", "large-v3", SENSEVOICE_MODEL]
YUE_FALLBACK = [SENSEVOICE_MODEL]


def is_sensevoice(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered == SENSEVOICE_MODEL or "sense-voice" in lowered or "sensevoice" in lowered


def is_zipformer(name: str) -> bool:
    lowered = name.strip().lower()
    if lowered in (X_ASR_MODEL, X_ASR_STREAMING_MODEL):
        return True
    if "zipformer-ctc" in lowered:
        return False
    return "x-asr" in lowered or "zipformer-transducer" in lowered or "zipformer2" in lowered


def is_parakeet(name: str) -> bool:
    lowered = name.strip().lower()
    return (
        lowered in (PARAKEET_V3_MODEL, PARAKEET_JA_MODEL)
        or "parakeet-tdt" in lowered
        or "parakeet" in lowered
    )


def _is_parakeet_ja(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered == PARAKEET_JA_MODEL or ("parakeet" in lowered and "ja" in lowered)


def is_moonshine(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered == MOONSHINE_TINY_MODEL or "moonshine" in lowered


def is_streaming_ctc(name: str) -> bool:
    lowered = name.strip().lower()
    return (
        "streaming-ctc" in lowered
        or "streaming_ctc" in lowered
        or "paraformer-streaming" in lowered
        or "zipformer-ctc" in lowered
    )


def is_streaming_onnx(name: str) -> bool:
    return is_moonshine(name) or is_streaming_ctc(name)


def is_onnx_model(name: str) -> bool:
    return (
        is_sensevoice(name)
        or is_zipformer(name)
        or is_parakeet(name)
        or is_streaming_onnx(name)
    )


def _read_marker(path: Path) -> dict:
    try:
        data = json.loads((path / MARKER).read_text("utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _has_vocab_file(path: Path, manifest: dict | None = None) -> bool:
    meta = manifest or {}
    for rel in (meta.get("tokens"), meta.get("tokenizer"), "tokens.txt", "tokenizer.json"):
        if rel and (path / str(rel)).is_file():
            return True
    return False


def _has_moonshine_files(path: Path, manifest: dict | None = None) -> bool:
    meta = manifest or {}
    if not _has_vocab_file(path, meta):
        return False
    enc_override = meta.get("encoder")
    dec_override = meta.get("decoder")
    has_enc = bool(enc_override and (path / str(enc_override)).is_file()) or any(
        (path / rel).is_file()
        for rel in (
            "encoder_model_quantized.onnx",
            "encoder_model.int8.onnx",
            "encoder_model.onnx",
            "encode.onnx",
            "onnx/encoder_model_quantized.onnx",
            "onnx/encoder_model.int8.onnx",
            "onnx/encoder_model.onnx",
        )
    )
    has_dec = bool(dec_override and (path / str(dec_override)).is_file()) or any(
        (path / rel).is_file()
        for rel in (
            "decoder_model_merged_quantized.onnx",
            "decoder_model_merged.int8.onnx",
            "decoder_model_merged.onnx",
            "decoder_model_quantized.onnx",
            "decoder_model.int8.onnx",
            "decoder_model.onnx",
            "decode.onnx",
            "onnx/decoder_model_merged_quantized.onnx",
            "onnx/decoder_model_merged.int8.onnx",
            "onnx/decoder_model_merged.onnx",
            "onnx/decoder_model_quantized.onnx",
            "onnx/decoder_model.onnx",
        )
    )
    return has_enc and has_dec


def _is_ctc_encoder_candidate(path: Path) -> bool:
    low = path.name.lower()
    return path.is_file() and not (low.startswith("decoder") or low.startswith("joiner"))


def _is_parakeet_dir(path: Path) -> bool:
    meta = _read_marker(path)
    if meta.get("engine") == "parakeet":
        return True
    marker_name = meta.get("name")
    if isinstance(marker_name, str) and is_parakeet(marker_name):
        return True
    return "parakeet" in path.name.lower()


def _has_parakeet_files(path: Path, *, allow_split: bool = False) -> bool:
    has_vocab = (path / "vocab.txt").is_file() or (path / "tokens.txt").is_file()
    if not has_vocab:
        return False
    has_enc = any(
        (path / fn).is_file()
        for fn in (
            "encoder-model.int8.onnx",
            "encoder.int8.onnx",
            "encoder-model.onnx",
            "encoder.onnx",
        )
    )
    if not has_enc:
        return False
    has_dec_joint = any(
        (path / fn).is_file()
        for fn in (
            "decoder_joint-model.int8.onnx",
            "decoder_joint.int8.onnx",
            "decoder_joint-model.onnx",
            "decoder_joint.onnx",
        )
    )
    if has_dec_joint:
        return True
    if not (allow_split or _is_parakeet_dir(path)):
        return False
    has_split_dec = any(
        (path / fn).is_file()
        for fn in (
            "decoder.int8.onnx",
            "decoder-model.int8.onnx",
            "decoder.onnx",
            "decoder-model.onnx",
        )
    )
    has_split_joi = any(
        (path / fn).is_file()
        for fn in (
            "joiner.int8.onnx",
            "joiner-model.int8.onnx",
            "joiner.onnx",
            "joiner-model.onnx",
        )
    )
    return has_split_dec and has_split_joi


def _has_zipformer_files(path: Path) -> bool:
    if _has_parakeet_files(path):
        return False
    if not (path / "tokens.txt").is_file():
        return False
    has_enc = any(path.glob("encoder*.onnx"))
    has_dec = any(path.glob("decoder*.onnx"))
    has_joi = any(path.glob("joiner*.onnx"))
    return has_enc and has_dec and has_joi


def _has_streaming_ctc_files(path: Path, manifest: dict | None = None) -> bool:
    meta = manifest if manifest is not None else _read_marker(path)
    if meta.get("architecture") != "streaming_ctc" and (
        _has_zipformer_files(path) or _has_parakeet_files(path)
    ):
        return False
    if not _has_vocab_file(path, meta):
        return False
    enc_override = meta.get("encoder")
    if enc_override and (path / str(enc_override)).is_file():
        return True
    search_dirs = [path]
    if (path / "onnx").is_dir():
        search_dirs.append(path / "onnx")
    if meta.get("architecture") == "streaming_ctc":
        return any(
            _is_ctc_encoder_candidate(p)
            for d in search_dirs
            for p in d.glob("*.onnx")
        )
    return any(
        _is_ctc_encoder_candidate(p)
        for d in search_dirs
        for p in d.glob("encoder*.onnx")
    )


def model_architecture(path: Path, name: str | None = None) -> str | None:
    """Return ``'streaming_ctc'`` or ``'moonshine'`` when ``path``/``name`` is a streaming ONNX."""
    meta = _read_marker(path)
    arch = meta.get("architecture")
    if isinstance(arch, str) and arch.strip().lower() in STREAMING_ONNX_ARCHITECTURES:
        return arch.strip().lower()
    if name is not None:
        if is_zipformer(name) or is_parakeet(name):
            return None
        if is_moonshine(name):
            return "moonshine"
        if is_streaming_ctc(name):
            return "streaming_ctc"
    if _has_zipformer_files(path) or _has_parakeet_files(path):
        return None
    if _has_moonshine_files(path, meta):
        return "moonshine"
    if _has_streaming_ctc_files(path, meta):
        return "streaming_ctc"
    return None


def _patterns_for(name: str) -> list[str]:
    if is_zipformer(name):
        return ZIPFORMER_FILES
    if _is_parakeet_ja(name):
        return PARAKEET_JA_FILES
    if is_parakeet(name):
        return PARAKEET_FILES
    if is_sensevoice(name):
        return SENSEVOICE_FILES
    if is_moonshine(name):
        return MOONSHINE_FILES
    if is_streaming_ctc(name):
        return STREAMING_CTC_FILES
    return FILES


def _required_for(name: str) -> tuple[str, ...]:
    if is_sensevoice(name):
        return SENSEVOICE_REQUIRED
    if is_zipformer(name) or is_parakeet(name) or is_streaming_onnx(name):
        return ()
    return REQUIRED


def _has_sensevoice_files(path: Path) -> bool:
    return (path / "tokens.txt").is_file() and (
        (path / "model.int8.onnx").is_file() or (path / "model.onnx").is_file()
    )


def _has_required_files(path: Path, name: str | None = None) -> bool:
    meta = _read_marker(path)
    arch = meta.get("architecture")
    if isinstance(arch, str):
        arch = arch.strip().lower()
    if name is not None:
        if is_zipformer(name):
            return _has_zipformer_files(path)
        if is_parakeet(name):
            return _has_parakeet_files(path, allow_split=True)
        if is_sensevoice(name):
            return _has_sensevoice_files(path)
        if is_moonshine(name):
            return _has_moonshine_files(path, meta)
        if is_streaming_ctc(name):
            return _has_streaming_ctc_files(path, meta)
        if arch == "moonshine":
            return _has_moonshine_files(path, meta)
        if arch == "streaming_ctc":
            return _has_streaming_ctc_files(path, meta)
        return all((path / f).is_file() for f in REQUIRED)
    if arch == "moonshine":
        return _has_moonshine_files(path, meta)
    if arch == "streaming_ctc":
        return _has_streaming_ctc_files(path, meta)
    return (
        all((path / f).is_file() for f in REQUIRED)
        or _has_zipformer_files(path)
        or _has_parakeet_files(path)
        or _has_sensevoice_files(path)
        or _has_moonshine_files(path, meta)
        or _has_streaming_ctc_files(path, meta)
    )


class ModelMissing(RuntimeError):
    """The requested model is not in this environment; ``str()`` is its name."""


def models_dir() -> Path:
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            # Signed macOS .app bundles are read-only; store weights in Application Support.
            return Path.home() / "Library" / "Application Support" / "livetrans" / "models"
        return Path(sys.executable).resolve().parent / "models"
    return Path(sys.prefix) / "livetrans-models"


def detect_free_vram_mb() -> int:
    """通过 nvidia-smi 查询空闲显存(MB)，无 NVIDIA 显卡返回 0。"""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, creationflags=flags,
        )
        if out.returncode != 0:
            return 0
        return max(int(line) for line in out.stdout.split() if line.strip().isdigit())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def candidates(free_vram_mb: int, language: str | None = None) -> tuple[list[str], str]:
    """Models that suit the hardware, best first, and the device to run them on.

    注意：Blackwell (RTX 50xx) 等新架构显卡上 int8_float16 可能触发
    cuBLAS 兼容性错误，CUDA 统一使用 float16 更安全。
    无 NVIDIA 显存时优先推荐纯 ONNX 变长模型：
    - 中文/英语：推荐 2026 X-ASR Zipformer2（更快更准且带标点）
    - 日语：CPU/Mac 优先 Parakeet 日语对话 TDT（3.93% CER），GPU 优先 Kotoba-Whisper v2
    - 韩语：CPU/Mac 优先 SenseVoice Small（0.92% CER），GPU 优先 Whisper Turbo Korean
    - 自动检测/粤语：推荐 SenseVoice（原生覆盖 5 语种）
    - 欧洲语言：提供 Whisper + Parakeet TDT v3
    """
    lang = (language or "auto").strip().lower() or "auto"
    if lang == "yue":
        if free_vram_mb >= 5_000:
            return YUE_GPU_LARGE, "cuda"
        return YUE_FALLBACK, "cpu"
    if lang == "ja":
        if free_vram_mb >= 5_000:
            return JA_GPU_LARGE, "cuda"
        if free_vram_mb >= 2_000:
            return JA_GPU_SMALL, "cuda"
        return CPU_JA, "cpu"
    if lang == "ko":
        if free_vram_mb >= 5_000:
            return KO_GPU_LARGE, "cuda"
        if free_vram_mb >= 2_000:
            return KO_GPU_SMALL, "cuda"
        return CPU_KO, "cpu"
    allow_sv = lang in SENSEVOICE_LANGUAGES
    allow_xasr = lang in X_ASR_LANGUAGES
    allow_pk = lang in PARAKEET_LANGUAGES
    if free_vram_mb >= 5_000:
        names = [
            n
            for n in GPU_LARGE
            if (allow_sv or not is_sensevoice(n))
            and (allow_xasr or not is_zipformer(n))
            and (allow_pk or not is_parakeet(n))
        ]
        return names, "cuda"
    if free_vram_mb >= 2_000:
        names = [
            n
            for n in GPU_SMALL
            if (allow_sv or not is_sensevoice(n))
            and (allow_xasr or not is_zipformer(n))
        ]
        return names, "cuda"
    if lang == "zh":
        return CPU_ZH, "cpu"
    if lang == "en":
        return CPU_EN, "cpu"
    if allow_sv:
        return CPU_SMALL, "cpu"
    return (SMALL_EU if allow_pk else SMALL), "cpu"


def pick_model(free_vram_mb: int, language: str | None = None) -> tuple[str, str, str]:
    """根据空闲显存推荐 (model, device, compute_type)。"""
    names, device = candidates(free_vram_mb, language=language)
    if is_onnx_model(names[0]):
        return names[0], "cpu", "int8"
    return names[0], device, "float16" if device == "cuda" else "int8"


def repo_for(name: str) -> str:
    if "/" in name:
        return name  # a CTranslate2 conversion on the Hugging Face Hub
    try:
        return REPOS[name]
    except KeyError:
        raise ValueError(f"未知模型 {name}，可填写 {', '.join(REPOS)} 或 组织/仓库名") from None


def folder(name: str, root: Path | None = None) -> Path:
    name = name.strip()
    if not name or "\\" in name or ".." in name or name.startswith("/") or ":" in name:
        raise ValueError(f"无效的模型名 {name!r}")
    return (root or models_dir()) / name.replace("/", "--")


def _read_marker_name(path: Path) -> str | None:
    try:
        data = json.loads((path / MARKER).read_text("utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip()


def _write_marker_atomic(target: Path, payload: dict) -> None:
    marker = target / MARKER
    fd, temporary = tempfile.mkstemp(prefix=MARKER + ".", suffix=".tmp", dir=target)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, marker)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def is_installed(path: Path) -> bool:
    if not (path / MARKER).is_file():
        return False
    if _read_marker_name(path) is None:
        return False
    return _has_required_files(path)


def _size(path: Path, partial: bool = False) -> int:
    total = 0
    for file in path.rglob("*"):
        # Hub resume data lives under .cache; it only counts while downloading.
        if file.is_file() and (partial or ".cache" not in file.relative_to(path).parts):
            try:
                total += file.stat().st_size
            except OSError:
                pass
    return total


def installed(root: Path | None = None) -> list[dict]:
    root = root or models_dir()
    items = []
    if root.is_dir():
        for path in sorted(root.iterdir()):
            if not path.is_dir() or not (path / MARKER).is_file():
                continue
            name = _read_marker_name(path)
            if name is None:
                log.warning("忽略损坏的模型标记文件：%s", path / MARKER)
                continue
            if _has_required_files(path):
                items.append({"name": name, "size": _size(path)})
    return items


def _writable(root: Path) -> bool:
    return os.access(root if root.exists() else root.parent, os.W_OK)


def listing(cuda: bool = True, root: Path | None = None,
            language: str | None = None, device: str = "auto") -> dict:
    root = root or models_dir()
    requested = (device or "auto").strip().lower() or "auto"
    vram = detect_free_vram_mb() if cuda and requested not in ("cpu", "mps") else 0
    names, resolved_device = candidates(vram, language=language)
    items = installed(root)
    have = {item["name"] for item in items}
    return {"dir": str(root), "installed": items, "recommended": names[0],
            "auto": next((n for n in names if n in have), ""), "device": resolved_device,
            "writable": _writable(root)}


def resolve(model: str, root: Path | None = None) -> Path:
    """Directory of an installed model; an existing model directory path is used as is."""
    raw = model.strip()
    if raw:
        direct = Path(raw).expanduser()
        if direct.is_absolute():
            if direct.is_dir() and _has_required_files(direct):
                return direct
            raise ModelMissing(model)
        if direct.is_dir() and _has_required_files(direct):
            return direct.resolve()
    path = folder(model, root)
    if not is_installed(path):
        raise ModelMissing(model)
    return path


def select(model: str = "auto", device: str = "auto", cuda: bool = True,
           root: Path | None = None, language: str | None = None) -> tuple[Path, str, str, str]:
    """Resolve settings to ``(path, model name, device, compute type)`` without downloading."""
    root = root or models_dir()
    vram = detect_free_vram_mb() if cuda and device not in ("cpu", "mps") else 0
    names, auto_device = candidates(vram, language=language)
    if device == "auto":
        device = auto_device
    if device == "cpu":
        names, _ = candidates(0, language=language)
    if model == "auto":
        found = next((n for n in names if is_installed(folder(n, root))), None)
        if found is None:
            raise ModelMissing(names[0])
        model = found
    path = resolve(model, root)
    arch = model_architecture(path, model)
    is_onnx_path = (
        arch is not None
        or is_zipformer(model)
        or _has_zipformer_files(path)
        or is_parakeet(model)
        or _has_parakeet_files(path)
        or is_sensevoice(model)
        or _has_sensevoice_files(path)
    )
    if is_onnx_path:
        # Preserve explicit macOS Apple Silicon CoreML/MPS request; otherwise default to CPU.
        if device not in ("mps", "coreml"):
            device = "cpu"
        has_int8 = any(
            "int8" in f.name.lower() or "quantized" in f.name.lower()
            for f in path.rglob("*.onnx")
        )
        compute = "int8" if has_int8 else "fp32"
    else:
        if device == "mps":
            # CTranslate2 runs via Apple Accelerate AMX on arm64 CPU, not MPS.
            device = "cpu"
            compute = "int8"
        else:
            compute = "float16" if device == "cuda" else "int8"
    log.info("空闲显存 %d MB → 模型 %s @ %s (%s)", vram, model, device, compute)
    return path, model, device, compute


def _cached_snapshot(hub, repo: str, patterns: list[str],
                     required: tuple[str, ...], name: str | None = None) -> Path | None:
    """A copy in the user's Hugging Face cache, from before models lived in the environment."""
    try:
        path = Path(hub.snapshot_download(repo, allow_patterns=patterns, local_files_only=True))
    except Exception:
        return None
    if required:
        return path if all((path / f).is_file() for f in required) else None
    return path if _has_required_files(path, name) else None


def _remote_size(hub, repo: str, patterns: list[str]) -> int:
    try:
        info = hub.HfApi().model_info(repo, files_metadata=True)
    except Exception:
        return 0  # progress without a total is still progress
    return sum(s.size or 0 for s in info.siblings or ()
               if any(fnmatch.fnmatch(s.rfilename, p) for p in patterns))


def _copy(source: Path, target: Path):
    for file in source.rglob("*"):
        if file.is_file():
            destination = target / file.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, destination)  # follows cache symlinks


def download(name: str, progress=lambda done, total: None, root: Path | None = None) -> Path:
    """Fetch ``name`` into the environment; an interrupted download resumes next time."""
    repo = repo_for(name)
    patterns = _patterns_for(name)
    required = _required_for(name)
    target = folder(name, root)
    target.mkdir(parents=True, exist_ok=True)
    (target / MARKER).unlink(missing_ok=True)
    # hf_xet reads its cache (including logs) from the process env, not local_dir.
    os.environ["HF_XET_CACHE"] = str(target / ".cache" / "xet")
    import huggingface_hub as hub

    cached = _cached_snapshot(hub, repo, patterns, required, name=name)
    total = sum(f.stat().st_size for f in cached.rglob("*") if f.is_file()) if cached \
        else _remote_size(hub, repo, patterns)
    stop = threading.Event()

    def report():
        while not stop.wait(PROGRESS_INTERVAL):
            progress(_size(target, partial=True), total)

    reporter = threading.Thread(target=report, name="livetrans-model-progress", daemon=True)
    reporter.start()
    try:
        if cached is not None:
            log.info("从 Hugging Face 缓存复制 %s → %s", repo, target)
            _copy(cached, target)
        else:
            log.info("下载 %s → %s", repo, target)
            hub.snapshot_download(repo, local_dir=target, allow_patterns=patterns)
    finally:
        stop.set()
        reporter.join()
    if required:
        missing = [f for f in required if not (target / f).is_file()]
        if missing:
            expected = "SenseVoice ONNX" if is_sensevoice(name) else "faster-whisper"
            raise RuntimeError(f"{repo} 缺少 {', '.join(missing)}，不是 {expected} 模型")
    elif not _has_required_files(target, name):
        raise RuntimeError(f"{repo} 缺少所需 ONNX 模型或词表文件，不是有效的流式 ONNX 模型")
    shutil.rmtree(target / ".cache", ignore_errors=True)
    marker_payload = _read_marker(target)
    marker_payload.update(name=name, repo=repo)
    if is_parakeet(name):
        marker_payload["engine"] = "parakeet"
    arch = model_architecture(target, name)
    if arch is not None and "architecture" not in marker_payload:
        marker_payload["architecture"] = arch
    _write_marker_atomic(target, marker_payload)
    size = _size(target)
    progress(size, max(total, size))
    return target


def delete(name: str, root: Path | None = None) -> None:
    target = folder(name, root)
    if target.is_dir():
        shutil.rmtree(target)
