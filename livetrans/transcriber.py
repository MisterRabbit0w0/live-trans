"""Audio → VAD → speech recognition, independent of what consumes the text.

Lifecycle methods run on the runtime coordinator, never on the GUI thread.
Recognized speech leaves only through ``on_speech``; translation and
recording subscribe in the session, never here.
"""
from __future__ import annotations

import inspect
import logging
import queue
import threading
import time
from collections.abc import Callable

import numpy as np

from .asr.base import AsrEngine, AsrResult
from .audio import get_backend
from .audio.vad import SAMPLE_RATE, ConservativeAGC, VadSegmenter
from .config import AppConfig
from .lifecycle import Cleanup

log = logging.getLogger(__name__)


def build_asr(cfg: AppConfig) -> AsrEngine:
    hotwords = getattr(cfg.asr, "hotwords", "")
    if cfg.asr.backend == "cloud":
        from .asr.whisper_cloud import CloudWhisper

        return CloudWhisper(
            cfg.asr.cloud_base_url,
            cfg.asr.cloud_api_key,
            cfg.asr.cloud_model,
            prompt=hotwords,
        )
    from .asr.whisper_local import LocalWhisper

    language = None if cfg.asr.language == "auto" else cfg.asr.language
    return LocalWhisper(
        cfg.asr.model,
        cfg.asr.device,
        cfg.asr.runtime,
        language=language,
        hotwords=hotwords,
    )


def build_capture(cfg, callback):
    backend = get_backend()
    if cfg.audio_source_mode == "process":
        return backend.open_app(callback, cfg.audio_process_name)
    return backend.open_system(callback, cfg.audio_device)


class Transcriber:
    """Reads only the audio, recognition and VAD settings of ``cfg``.

    ``on_speech(result, started_at, ended_at, tag)`` runs on the recognition
    thread and must not block; ``tag`` is the value ``tag_factory`` returned
    when the audio was segmented, so results stay bound to the record that was
    open then. ``report(stage, status, error=None)`` describes the ``audio``
    and ``asr`` stages. After a failed ``start`` the owner calls ``stop``.

    A normal ``stop`` first stops capture, then drains buffered/queued work
    within ``_DRAIN_TIMEOUT`` before it may abort; ``request_stop`` alone is
    the abort path and drops anything still in flight.
    """

    _DRAIN_TIMEOUT = 5.0
    _STOP_TIMEOUT = 5.0
    _CAPTURE_RETRY_DELAY = 0.1

    def __init__(
        self, cfg: AppConfig, on_speech: Callable[[AsrResult, float, float], None],
        report: Callable[..., None], cancel: threading.Event | None = None, *,
        asr_factory=build_asr, capture_factory=build_capture, vad_factory=VadSegmenter,
        tag_factory: Callable[[], object] | None = None,
        on_draft: Callable[[AsrResult], None] | None = None,
    ):
        self._cfg = cfg
        self._on_speech = on_speech
        self._on_draft = on_draft
        self._report = report
        self._cancel = cancel if cancel is not None else threading.Event()
        # Set by request_drain: stop feeding new work, flush what is buffered.
        self._drain = threading.Event()
        self._vad_done = threading.Event()
        self._paused = False
        self._audio_q = queue.Queue(maxsize=256)
        self._asr_q = queue.Queue(maxsize=16)
        # Single-slot latest-only live draft buffer: never queues up, always yields to finals.
        self._draft_lock = threading.RLock()
        self._draft_audio: np.ndarray | None = None
        self._draft_gen = 0
        self._draft_active = False
        self._threads = []
        self._capture = None
        self._engine = None
        self._vad = None
        self._asr_factory = asr_factory
        self._capture_factory = capture_factory
        self._vad_factory = vad_factory
        self._tag_factory = tag_factory or (lambda: None)
        self._agc = (
            ConservativeAGC()
            if getattr(self._cfg, "audio_gain_enabled", True)
            else None
        )
        self._cleanup = Cleanup(self._release, "livetrans-transcriber-cleanup")

    @property
    def device_name(self):
        return self._capture.device_name if self._capture is not None else ""

    @property
    def model_name(self):
        a = self._cfg.asr
        return getattr(self._engine, "model_name",
                       a.cloud_model if a.backend == "cloud" else a.model)

    def start(self, paused=False):
        self._cleanup.arm()
        self._paused = paused
        stage = "asr"
        try:
            self._report(stage, "loading")
            if self._cancel.is_set():
                return
            self._engine = self._asr_factory(self._cfg)
            self._report(stage, "ready")
            if self._cancel.is_set():
                return
            stage = "audio"
            self._report(stage, "loading")
            vad_kwargs = {}
            if hasattr(self._cfg, "vad_threshold"):
                vad_kwargs["start_threshold"] = self._cfg.vad_threshold
            use_draft = (
                self._on_draft is not None
                and getattr(self._cfg.asr, "live_draft", True)
                and getattr(self._engine, "supports_live_draft", False)
            )
            if use_draft:
                try:
                    params = inspect.signature(self._vad_factory).parameters
                    if "on_draft" in params or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                    ):
                        vad_kwargs["on_draft"] = self._on_draft_audio
                except (TypeError, ValueError):
                    pass
            self._vad = self._vad_factory(
                on_segment=self._on_segment,
                silence_ms=self._cfg.vad_silence_ms,
                max_segment_s=self._cfg.vad_max_segment_s,
                min_speech_ms=self._cfg.vad_min_speech_ms,
                **vad_kwargs,
            )
            self._capture = self._capture_factory(self._cfg, self._on_audio_chunk)
            if self._cancel.is_set():
                return
            for target, name in ((self._vad_worker, "vad"), (self._asr_worker, "asr")):
                thread = threading.Thread(target=target, name=f"livetrans-{name}", daemon=True)
                self._threads.append(thread)
                thread.start()
            self._capture.start()
            self._report(stage, "ready")
        except Exception as error:
            self._report(stage, "error", type(error).__name__)
            raise

    def stop(self):
        """正常停止：先排空已接收的工作，超时转为中止。

        返回 False 表示预算用尽转入中止路径且清理仍未完成；调用方不应
        把 True 以外的结果解释为全部保存。
        """
        self.request_drain()
        if self.wait_stopped(self._DRAIN_TIMEOUT):
            return True
        log.warning("转写排空超时，中止剩余在途工作")
        self.request_stop()
        return self.wait_stopped(self._STOP_TIMEOUT)

    def request_drain(self):
        """正常停止的第一步：停止采集，缓冲与队列中的工作在预算内处理完。"""
        self._drain.set()
        self._cleanup.request()

    def request_stop(self):
        """中止路径：立即丢弃一切仍在途的工作。"""
        self._drain.set()
        self._cancel.set()
        self._cleanup.request()

    def wait_stopped(self, timeout):
        return self._cleanup.wait(timeout)

    def _release(self):
        # Keep native capture and clients reachable until they confirm completion.
        while self._capture is not None:
            if self._capture.stop() is False:
                time.sleep(self._CAPTURE_RETRY_DELAY)
                continue
            self._capture = None
        for thread in self._threads:
            thread.join()
        self._threads.clear()
        if self._engine is not None:
            self._engine.close()
            self._engine = None

    def set_paused(self, paused):
        with self._draft_lock:
            self._paused = paused
            if paused:
                self._draft_audio = None
                self._draft_gen += 1
                self._draft_active = False

    @property
    def paused(self):
        return self._paused

    def _accepting_audio(self):
        return not self._paused and not self._cancel.is_set() and not self._drain.is_set()

    def _on_audio_chunk(self, chunk: np.ndarray):
        if self._accepting_audio():
            self._put(self._audio_q, chunk)

    def _on_draft_audio(self, audio: np.ndarray):
        if not self._accepting_audio():
            return
        with self._draft_lock:
            self._draft_audio = audio

    def _on_segment(self, audio):
        # A final segment supersedes any pending or in-flight draft for the current utterance.
        with self._draft_lock:
            self._draft_audio = None
            self._draft_gen += 1
        # The VAD cuts a segment right after it ends; the queue delay before is small.
        ended_at = time.time()
        self._put(self._asr_q,
                  (audio, ended_at - len(audio) / SAMPLE_RATE, ended_at,
                   self._tag_factory()))

    def _put(self, target, value):
        if not self._cancel.is_set():
            try:
                target.put_nowait(value)
            except queue.Full:
                log.warning("处理不及音频产生速度，丢弃一段")

    def _items(self, source, flushed):
        """``flushed`` 在正常排空时返回 True，表示上游已无更多输入。"""
        while not self._cancel.is_set():
            if flushed() and source.empty():
                return
            try:
                value = source.get(timeout=0.1)
            except queue.Empty:
                continue
            if not self._cancel.is_set():
                yield value

    def _vad_worker(self):
        try:
            for chunk in self._items(self._audio_q, self._drain.is_set):
                try:
                    if self._agc is not None:
                        chunk = self._agc.process(chunk)
                    self._vad.feed(chunk)
                except Exception as error:
                    self._report("audio", "error", type(error).__name__)
                else:
                    self._report("audio", "ready")
            if self._drain.is_set() and not self._cancel.is_set():
                # 正常停止：把已收但未达静音阈值的尾段按既有规则收尾。
                finish = getattr(self._vad, "finish", None)
                if finish is not None:
                    try:
                        finish()
                    except Exception as error:
                        self._report("audio", "error", type(error).__name__)
        finally:
            self._vad_done.set()

    def _asr_worker(self):
        language = None if self._cfg.asr.language == "auto" else self._cfg.asr.language

        def flushed():
            return self._drain.is_set() and self._vad_done.is_set() and self._audio_q.empty()

        while not self._cancel.is_set():
            # Final segments always take strict priority over tentative live drafts.
            item = None
            try:
                item = self._asr_q.get_nowait()
            except queue.Empty:
                pass
            if item is None:
                if flushed() and self._asr_q.empty():
                    return
                draft_audio, draft_gen = None, 0
                allow_draft = (
                    self._on_draft is not None
                    and getattr(self._cfg.asr, "live_draft", True)
                    and getattr(self._engine, "supports_live_draft", False)
                    and self._accepting_audio()
                )
                if allow_draft:
                    with self._draft_lock:
                        if self._draft_audio is not None:
                            draft_audio = self._draft_audio
                            draft_gen = self._draft_gen
                            self._draft_audio = None
                elif self._draft_audio is not None:
                    with self._draft_lock:
                        self._draft_audio = None
                if draft_audio is not None:
                    try:
                        transcribe_draft = getattr(
                            self._engine, "transcribe_draft", self._engine.transcribe
                        )
                        result = transcribe_draft(draft_audio, language=language)
                    except Exception as error:
                        log.debug("实时草稿识别跳过 (%s)", type(error).__name__)
                    else:
                        with self._draft_lock:
                            still_current = (
                                draft_gen == self._draft_gen
                                and self._asr_q.empty()
                                and self._accepting_audio()
                            )
                            if still_current and result.text:
                                self._draft_active = True
                                self._on_draft(result)
                    continue
                try:
                    item = self._asr_q.get(timeout=0.05)
                except queue.Empty:
                    continue
            if self._cancel.is_set():
                return
            audio, started_at, ended_at, tag = item
            try:
                result = self._engine.transcribe(audio, language=language)
            except Exception as error:
                self._report("asr", "error", type(error).__name__)
                self._clear_stale_draft()
                continue
            self._report("asr", "ready")
            if result.text:
                with self._draft_lock:
                    if self._draft_audio is None:
                        self._draft_active = False
                self._on_speech(result, started_at, ended_at, tag)
            else:
                self._clear_stale_draft()

    def _clear_stale_draft(self) -> None:
        if self._on_draft is None:
            return
        with self._draft_lock:
            if self._draft_active and self._draft_audio is None:
                self._draft_active = False
                self._on_draft(AsrResult(language="", text=""))
