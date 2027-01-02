"""本地 faster-whisper 后端：模型运行在独立进程中，崩溃或卡死时自动重启。

只加载运行环境中已下载的模型，从不隐式联网；下载由模型管理显式触发。
"""
from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

import numpy as np

from ..types import SttEngine, SttResult
from .client import WorkerError, WorkerProcess

log = logging.getLogger(__name__)

LOAD_TIMEOUT = 5 * 60.0  # a large model from a slow disk; never a download
TRANSCRIBE_TIMEOUT = 120.0  # a CPU fallback on a long segment stays well below this
RESTARTS = 2  # per request; a model that keeps crashing is reported, not looped


def cuda_allowed(runtime: str) -> bool:
    # Frozen releases omit CUDA DLLs. Avoid selecting a GPU model just
    # because a graphics driver is present on the user's machine.
    return bool(runtime) or not getattr(sys, "frozen", False)


class ModelNotDownloaded(RuntimeError):
    """The selected model is not in the runtime environment; ``model`` names it."""

    def __init__(self, model: str):
        super().__init__(f"模型 {model} 尚未下载")
        self.model = model


class SubprocessSttEngine(SttEngine):
    """``runtime`` selects the worker's Python ("" = the app's own)."""

    def __init__(self, model: str = "auto", device: str = "auto", runtime: str = "",
                 worker_factory: Callable[[str], WorkerProcess] = WorkerProcess,
                 *, language: str | None = None, hotwords: str = ""):
        self._request = {
            "op": "load",
            "model": model,
            "device": device,
            "cuda": cuda_allowed(runtime),
            "language": language,
            "hotwords": hotwords,
        }
        self._runtime = runtime
        self._factory = worker_factory
        self._lock = threading.Lock()
        self._closed = False
        self._worker = None
        self.model_name = model
        self.device = device
        self.supports_live_draft = False
        self.supports_chunk_streaming = False
        self.reusable_draft = False
        self._spawn()

    def _spawn(self):
        worker = self._factory(self._runtime)
        self._worker = worker
        worker.start()
        try:
            reply = worker.request(self._request, timeout=LOAD_TIMEOUT)
        except WorkerError as error:
            worker.kill()
            if error.kind == "ModelMissing":
                raise ModelNotDownloaded(str(error)) from None
            raise
        except Exception:
            worker.kill()
            raise
        self.model_name, self.device = reply["model"], reply["device"]
        self.supports_live_draft = bool(reply.get("fast_streaming", False))
        self.supports_chunk_streaming = bool(reply.get("chunk_streaming", False))
        self.reusable_draft = bool(reply.get("reusable_draft", False))
        # A crash after this point restarts with what actually loaded, not "auto".
        self._request.update(model=self.model_name, device=self.device)

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        *,
        draft: bool = False,
    ) -> SttResult:
        payload = np.ascontiguousarray(audio, dtype=np.float32).tobytes()
        with self._lock:
            for attempt in range(RESTARTS + 1):
                if self._closed:
                    raise WorkerError("识别已停止", "WorkerClosed")
                try:
                    if not self._worker.alive:
                        log.warning("模型进程已退出，正在重启")
                        self._spawn()
                    header = {"op": "transcribe", "language": language}
                    if draft:
                        header["draft"] = True
                    reply = self._worker.request(
                        header, payload, timeout=TRANSCRIBE_TIMEOUT
                    )
                except WorkerError as error:
                    if error.kind not in ("WorkerExited", "WorkerTimeout"):
                        raise
                    # Reap it now; a crashed child can still look alive until waited on.
                    self._worker.kill()
                    if self._closed:
                        raise WorkerError("识别已停止", "WorkerClosed") from error
                    if attempt == RESTARTS:
                        raise
                    continue
                if "device" in reply:
                    self.device = reply["device"]
                    self._request["device"] = self.device
                if "fast_streaming" in reply:
                    self.supports_live_draft = bool(reply["fast_streaming"])
                if "chunk_streaming" in reply:
                    self.supports_chunk_streaming = bool(reply["chunk_streaming"])
                if "reusable_draft" in reply:
                    self.reusable_draft = bool(reply["reusable_draft"])
                return SttResult(language=reply.get("language") or (language or ""),
                                 text=(reply.get("text") or "").strip())
        raise AssertionError("unreachable")

    def transcribe_draft(self, audio: np.ndarray, language: str | None = None) -> SttResult:
        return self.transcribe(audio, language=language, draft=True)

    def stream_start(self, language: str | None = None) -> str | None:
        if not self.supports_chunk_streaming:
            return None
        with self._lock:
            for attempt in range(RESTARTS + 1):
                if self._closed:
                    raise WorkerError("识别已停止", "WorkerClosed")
                try:
                    if not self._worker.alive:
                        log.warning("模型进程已退出，正在重启")
                        self._spawn()
                        if not self.supports_chunk_streaming:
                            return None
                    reply = self._worker.request(
                        {"op": "stream_start", "language": language},
                        timeout=TRANSCRIBE_TIMEOUT,
                    )
                except WorkerError as error:
                    if error.kind not in ("WorkerExited", "WorkerTimeout"):
                        raise
                    self._worker.kill()
                    if self._closed:
                        raise WorkerError("识别已停止", "WorkerClosed") from error
                    if attempt == RESTARTS:
                        raise
                    continue
                sid = reply.get("stream_id")
                return str(sid) if sid else None
        raise AssertionError("unreachable")

    def stream_chunk(
        self,
        stream_id: str,
        audio: np.ndarray,
        is_final: bool = False,
    ) -> SttResult:
        payload = np.ascontiguousarray(audio, dtype=np.float32).tobytes()
        with self._lock:
            if self._closed:
                raise WorkerError("识别已停止", "WorkerClosed")
            if self._worker is None or not self._worker.alive:
                raise WorkerError("模型进程未运行", "WorkerExited")
            try:
                reply = self._worker.request(
                    {"op": "stream_chunk", "stream_id": stream_id, "is_final": bool(is_final)},
                    payload,
                    timeout=TRANSCRIBE_TIMEOUT,
                )
            except WorkerError as error:
                if error.kind in ("WorkerExited", "WorkerTimeout"):
                    self._worker.kill()
                    if self._closed:
                        raise WorkerError("识别已停止", "WorkerClosed") from error
                raise
            return SttResult(
                language=reply.get("language") or "",
                text=(reply.get("text") or "").strip(),
                committed=(reply.get("committed") or "").strip(),
                unstable=(reply.get("unstable") or "").strip(),
            )

    def stream_reset(self, stream_id: str | None = None) -> None:
        with self._lock:
            if self._closed or self._worker is None or not self._worker.alive:
                return
            try:
                self._worker.request(
                    {"op": "stream_reset", "stream_id": stream_id},
                    timeout=5.0,
                )
            except WorkerError:
                pass

    def close(self) -> None:
        self._closed = True
        if self._lock.acquire(blocking=False):
            # Idle: let the worker free its model and exit on its own.
            try:
                if self._worker is not None:
                    self._worker.stop()
                    self._worker = None
            finally:
                self._lock.release()
            return
        # A request is in flight: kill so it returns, then wait for it.
        worker = self._worker
        if worker is not None:
            worker.kill()
        with self._lock:
            if self._worker is not None:
                self._worker.kill()
                self._worker = None


LocalWhisper = SubprocessSttEngine
