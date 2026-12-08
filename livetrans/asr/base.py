"""ASR 后端抽象接口。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np


@dataclass
class AsrResult:
    language: str  # 检测/指定的语言代码，如 en / ja
    text: str


class AsrEngine(ABC):
    supports_live_draft: bool = False

    @abstractmethod
    def transcribe(self, audio: np.ndarray, language: str | None = None) -> AsrResult:
        """audio: float32 mono @16kHz。language=None 表示自动检测。"""

    def transcribe_draft(self, audio: np.ndarray, language: str | None = None) -> AsrResult:
        """Non-committing live draft decode; subclasses may override to avoid mutating state."""
        return self.transcribe(audio, language)

    def close(self) -> None:  # noqa: B027
        pass
