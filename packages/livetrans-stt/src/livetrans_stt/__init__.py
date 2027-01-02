"""Standalone speech-to-text SDK (pure ONNX + CTranslate2 + OpenAI-compatible cloud)."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from . import accel, models
from .agreement import LocalAgreementStabilizer, edit_flicker_rate, join_stabilized
from .engines import (
    AVG_LOGPROB_MIN,
    COMPRESSION_RATIO_MAX,
    NO_SPEECH_PROB_MAX,
    WhisperEngine,
    filter_whisper_segments,
    load_engine,
)
from .engines.cloud import CloudWhisper
from .engines.parakeet import ParakeetTdtEngine, nemo_mel_features
from .engines.sensevoice import SenseVoiceEngine, clean_cjk_spacing
from .engines.streaming_onnx import StreamingOnnxEngine
from .engines.zipformer import ZipformerTransducerEngine
from .types import AsrEngine, AsrResult, SttEngine, SttResult
from .worker.client import WorkerError, WorkerProcess
from .worker.proxy import LocalWhisper, ModelNotDownloaded, SubprocessSttEngine, cuda_allowed


def read_wav_mono_16k(path: str | Path) -> np.ndarray:
    """Read an uncompressed PCM WAV file and convert it to float32 mono @ 16 kHz."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sampwidth == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != 16000 and len(data) > 0:
        n_out = max(1, int(round(len(data) * 16000.0 / rate)))
        x_old = np.linspace(0.0, 1.0, num=len(data), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)
    return np.ascontiguousarray(data, dtype=np.float32)


def transcribe_wav(
    engine,
    wav_path: str | Path,
    *,
    language: str | None = None,
) -> SttResult:
    """Transcribe a WAV file using any ``livetrans_stt`` engine (in-process or subprocess)."""
    audio = read_wav_mono_16k(wav_path)
    out = engine.transcribe(audio, language=language)
    if isinstance(out, SttResult):
        return out
    lang, text = out
    return SttResult(language=str(lang or ""), text=str(text or "").strip())


__all__ = [
    "AVG_LOGPROB_MIN",
    "AsrEngine",
    "AsrResult",
    "COMPRESSION_RATIO_MAX",
    "CloudWhisper",
    "LocalAgreementStabilizer",
    "LocalWhisper",
    "ModelNotDownloaded",
    "NO_SPEECH_PROB_MAX",
    "ParakeetTdtEngine",
    "SenseVoiceEngine",
    "StreamingOnnxEngine",
    "SttEngine",
    "SttResult",
    "SubprocessSttEngine",
    "WhisperEngine",
    "WorkerError",
    "WorkerProcess",
    "ZipformerTransducerEngine",
    "accel",
    "clean_cjk_spacing",
    "cuda_allowed",
    "edit_flicker_rate",
    "filter_whisper_segments",
    "join_stabilized",
    "load_engine",
    "models",
    "nemo_mel_features",
    "read_wav_mono_16k",
    "transcribe_wav",
]
