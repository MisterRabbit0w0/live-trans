"""Core speech-to-text data types and engine interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class SttResult:
    language: str  # Detected or requested ISO language code, e.g. en / ja / ko / zh
    text: str
    committed: str = ""
    unstable: str = ""


class SttEngine(ABC):
    supports_live_draft: bool = False
    supports_chunk_streaming: bool = False
    reusable_draft: bool = False

    @abstractmethod
    def transcribe(self, audio: np.ndarray, language: str | None = None) -> SttResult:
        """audio: float32 mono @16kHz. ``language=None`` triggers auto-detection."""

    def transcribe_draft(self, audio: np.ndarray, language: str | None = None) -> SttResult:
        """Non-committing live draft decode; subclasses may override to avoid mutating state."""
        return self.transcribe(audio, language)

    def stream_start(self, language: str | None = None) -> str | None:
        """Start a stateful chunk-streaming utterance; returns an opaque stream_id or None."""
        return None

    def stream_chunk(
        self,
        stream_id: str,
        audio: np.ndarray,
        is_final: bool = False,
    ) -> SttResult:
        """Feed one incremental PCM chunk into an active stream."""
        raise NotImplementedError("chunk streaming is not supported by this engine")

    def stream_reset(self, stream_id: str | None = None) -> None:  # noqa: B027
        """Discard state for one stream_id (or all active streams if None)."""

    def close(self) -> None:  # noqa: B027
        pass


# Legacy aliases retained for callers migrating from livetrans.asr.base.
AsrResult = SttResult
AsrEngine = SttEngine
