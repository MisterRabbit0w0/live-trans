"""Audio → VAD → speech recognition, independent of what consumes the text.

Lifecycle methods run on the runtime coordinator, never on the GUI thread.
Recognized speech leaves only through ``on_speech``; translation and
recording subscribe in the session, never here.
"""
from __future__ import annotations

import collections
import inspect
import logging
import math
import queue
import threading
import time
from collections.abc import Callable

import numpy as np
from livetrans_stt.agreement import LocalAgreementStabilizer, join_stabilized
from livetrans_stt.types import AsrEngine, AsrResult

from ..audio import get_backend
from ..audio.vad import SAMPLE_RATE, ConservativeAGC, VadSegmenter
from ..config import AppConfig
from ..lifecycle import Cleanup

log = logging.getLogger(__name__)

_PAUSE_RESET = object()
_VAD_WAKE = object()
_FAST_DRAFT_MIN_MS = 350
_FAST_DRAFT_INTERVAL_MS = 280
_STREAM_DRAFT_MIN_MS = 240
_STREAM_DRAFT_INTERVAL_MS = 200
_DRAFT_REUSE_MAX_EXTRA_SAMPLES = 1024  # <= 64 ms tail diff reuses matching draft ASR in 0 ms


def _audio_prefix_fp(audio: np.ndarray, length: int) -> tuple[int, bytes, bytes, float]:
    """Fast deterministic prefix fingerprint for incremental audio extension checks."""
    if length <= 0:
        return (0, b"", b"", 0.0)
    prefix = np.asarray(audio[:length], dtype=np.float32)
    win = min(16, length)
    head = prefix[:win].tobytes()
    tail = prefix[length - win : length].tobytes()
    checksum = float(np.sum(prefix[::32], dtype=np.float64))
    return (length, head, tail, checksum)


def build_asr(cfg: AppConfig) -> AsrEngine:
    hotwords = getattr(cfg.asr, "hotwords", "")
    if cfg.asr.backend == "cloud":
        from livetrans_stt.engines.cloud import CloudWhisper

        return CloudWhisper(
            cfg.asr.cloud_base_url,
            cfg.asr.cloud_api_key,
            cfg.asr.cloud_model,
            prompt=hotwords,
        )
    from livetrans_stt.worker.proxy import SubprocessSttEngine as LocalWhisper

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
    _LEVEL_INTERVAL_S = 0.1
    _ASR_QUEUE_MAX = 16

    def __init__(
        self, cfg: AppConfig, on_speech: Callable[[AsrResult, float, float], None],
        report: Callable[..., None], cancel: threading.Event | None = None, *,
        asr_factory=build_asr, capture_factory=build_capture, vad_factory=VadSegmenter,
        tag_factory: Callable[[], object] | None = None,
        on_draft: Callable[[AsrResult], None] | None = None,
        on_level: Callable[[float, float, bool], None] | None = None,
    ):
        self._cfg = cfg
        self._on_speech = on_speech
        self._on_draft = on_draft
        self._on_level = on_level
        self._report = report
        self._cancel = cancel if cancel is not None else threading.Event()
        # Set by request_drain: stop feeding new work, flush what is buffered.
        self._drain = threading.Event()
        self._vad_done = threading.Event()
        self._paused = False
        self._pause_lock = threading.Lock()
        self._pause_reset_fallback = threading.Event()
        self._config_lock = threading.Lock()
        self._pending_config: tuple[int, float, int, float, bool] | None = None
        self._engine_lock = threading.Lock()
        self._audio_ready = False
        self._silence_timeout_s = max(0.05, float(cfg.vad_silence_ms) / 1000.0)
        self._live_draft_enabled = bool(getattr(cfg.asr, "live_draft", True))
        self._audio_q = queue.Queue(maxsize=256)
        # Single condition guards final segments (strict priority) and single-slot live drafts.
        self._draft_lock = threading.RLock()
        self._asr_cond = threading.Condition(self._draft_lock)
        self._asr_queue: collections.deque = collections.deque()
        self._draft_audio: np.ndarray | None = None
        self._draft_gen = 0
        self._draft_shown_gen: int | None = None
        self._draft_active = False
        self._stabilizer = LocalAgreementStabilizer()
        self._stabilizer_gen: int | None = None
        self._stream_reset_needed = False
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
        engine = self._engine
        return getattr(engine, "model_name",
                       a.cloud_model if a.backend == "cloud" else a.model)

    def start(self, paused=False):
        self._cleanup.arm()
        self._paused = paused
        self._audio_ready = False
        self._silence_timeout_s = max(0.05, float(self._cfg.vad_silence_ms) / 1000.0)
        self._live_draft_enabled = bool(getattr(self._cfg.asr, "live_draft", True))
        with self._asr_cond:
            self._stabilizer.reset()
            self._stabilizer_gen = None
            self._stream_reset_needed = False
        self._agc = (
            ConservativeAGC()
            if getattr(self._cfg, "audio_gain_enabled", True)
            else None
        )
        stage = "asr"
        try:
            self._report(stage, "loading")
            if self._cancel.is_set():
                return
            engine = self._asr_factory(self._cfg)
            with self._engine_lock:
                self._engine = engine
            self._report(stage, "ready")
            if self._cancel.is_set():
                return
            stage = "audio"
            self._report(stage, "loading")
            vad_kwargs = {}
            if hasattr(self._cfg, "vad_threshold"):
                vad_kwargs["start_threshold"] = self._cfg.vad_threshold
            chunk_streaming = getattr(engine, "supports_chunk_streaming", False) is True
            fast_draft = getattr(engine, "supports_live_draft", False) is True
            # Wire on_draft whenever the engine supports drafts or chunk streaming so
            # live_draft can hot-toggle without recreating VAD.
            wire_draft = chunk_streaming or (self._on_draft is not None and fast_draft)
            if wire_draft:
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
            if fast_draft or chunk_streaming:
                reconfig = getattr(self._vad, "reconfigure", None)
                if reconfig is not None:
                    try:
                        rparams = inspect.signature(reconfig).parameters
                    except (TypeError, ValueError):
                        rparams = {}
                    if "draft_interval_ms" in rparams and "draft_min_ms" in rparams:
                        if chunk_streaming:
                            reconfig(
                                draft_min_ms=_STREAM_DRAFT_MIN_MS,
                                draft_interval_ms=_STREAM_DRAFT_INTERVAL_MS,
                            )
                        else:
                            reconfig(
                                draft_min_ms=_FAST_DRAFT_MIN_MS,
                                draft_interval_ms=_FAST_DRAFT_INTERVAL_MS,
                            )
            self._capture = self._capture_factory(self._cfg, self._on_audio_chunk)
            if self._cancel.is_set():
                return
            for target, name in ((self._vad_worker, "vad"), (self._asr_worker, "asr")):
                thread = threading.Thread(target=target, name=f"livetrans-{name}", daemon=True)
                self._threads.append(thread)
                thread.start()
            self._capture.start()
            if not self._audio_ready:
                self._audio_ready = True
                self._report(stage, "ready")
        except Exception as error:
            self._report(stage, "error", type(error).__name__)
            raise

    def reconfigure(self, cfg: AppConfig) -> None:
        """Hot-apply VAD, AGC and live-draft settings without restarting capture or ASR."""
        self._cfg = cfg
        live_draft = bool(getattr(cfg.asr, "live_draft", True))
        with self._asr_cond:
            was_enabled = self._live_draft_enabled
            self._live_draft_enabled = live_draft
            if was_enabled and not live_draft:
                self._draft_audio = None
                self._draft_gen += 1
                self._stabilizer.reset()
                self._stabilizer_gen = None
                if self._draft_shown_gen is not None and self._on_draft is not None:
                    self._draft_shown_gen = None
                    self._draft_active = False
                    self._on_draft(AsrResult(language="", text=""))
            self._asr_cond.notify_all()
        pending = (
            int(cfg.vad_silence_ms),
            float(cfg.vad_max_segment_s),
            int(cfg.vad_min_speech_ms),
            float(getattr(cfg, "vad_threshold", 0.35)),
            bool(getattr(cfg, "audio_gain_enabled", True)),
        )
        with self._config_lock:
            self._pending_config = pending
        self._wake_vad()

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
        self._wake_vad()
        self._wake_asr()
        self._cleanup.request()

    def request_stop(self):
        """中止路径：立即丢弃一切仍在途的工作。"""
        self._drain.set()
        self._cancel.set()
        self._wake_vad()
        self._wake_asr()
        self._cleanup.request()

    def wait_stopped(self, timeout):
        return self._cleanup.wait(timeout)

    def _wake_vad(self) -> None:
        if self._vad_done.is_set() or not self._audio_q.empty():
            return
        try:
            self._audio_q.put_nowait(_VAD_WAKE)
        except queue.Full:
            pass

    def _wake_asr(self) -> None:
        with self._asr_cond:
            self._asr_cond.notify_all()

    def _close_engine(self) -> None:
        with self._engine_lock:
            engine = self._engine
            self._engine = None
        if engine is not None:
            try:
                engine.close()
            except Exception:
                log.debug("关闭识别引擎失败", exc_info=True)

    def _release(self):
        # Keep native capture and clients reachable until they confirm completion.
        while self._capture is not None:
            if self._capture.stop() is False:
                time.sleep(self._CAPTURE_RETRY_DELAY)
                continue
            self._capture = None
        self._wake_vad()
        self._wake_asr()
        # On abort, close the ASR engine BEFORE joining worker threads so any
        # hung worker request or slow cloud HTTP call unblocks immediately.
        if self._cancel.is_set():
            self._close_engine()
        for thread in list(self._threads):
            while thread.is_alive():
                if self._cancel.is_set():
                    self._close_engine()
                thread.join(timeout=0.05)
        self._threads.clear()
        self._close_engine()

    def _enqueue_pause_reset(self) -> None:
        if self._cancel.is_set():
            return
        try:
            self._audio_q.put_nowait(_PAUSE_RESET)
        except queue.Full:
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._audio_q.put_nowait(_PAUSE_RESET)
            except queue.Full:
                self._pause_reset_fallback.set()

    def set_paused(self, paused):
        with self._pause_lock:
            was_paused = self._paused
            self._paused = paused
            if paused and not was_paused:
                self._enqueue_pause_reset()
        with self._asr_cond:
            if paused:
                self._draft_audio = None
                self._draft_gen += 1
                self._draft_shown_gen = None
                self._draft_active = False
                self._stabilizer.reset()
                self._stabilizer_gen = None
                self._stream_reset_needed = True
                self._asr_cond.notify_all()

    @property
    def paused(self):
        return self._paused

    def _accepting_audio(self):
        return not self._paused and not self._cancel.is_set() and not self._drain.is_set()

    def _on_audio_chunk(self, chunk: np.ndarray):
        with self._pause_lock:
            if not self._accepting_audio():
                return
            self._put(self._audio_q, chunk)

    def _on_draft_audio(self, audio: np.ndarray):
        if not self._accepting_audio():
            return
        engine = self._engine
        chunk_streaming = getattr(engine, "supports_chunk_streaming", False) is True
        if not self._live_draft_enabled and not chunk_streaming:
            return
        with self._asr_cond:
            self._draft_audio = audio
            self._asr_cond.notify()

    def _on_segment(self, audio):
        # A final segment supersedes any pending or in-flight draft for the current utterance.
        ended_at = time.time()
        started_at = ended_at - len(audio) / SAMPLE_RATE
        tag = self._tag_factory()
        with self._asr_cond:
            self._draft_audio = None
            self._draft_gen += 1
            seg_gen = self._draft_gen
            if not self._cancel.is_set():
                if len(self._asr_queue) < self._ASR_QUEUE_MAX:
                    self._asr_queue.append((audio, started_at, ended_at, tag, seg_gen))
                else:
                    log.warning("处理不及音频产生速度，丢弃一段")
            self._asr_cond.notify()

    def _put(self, target, value):
        if not self._cancel.is_set():
            try:
                target.put_nowait(value)
            except queue.Full:
                log.warning("处理不及音频产生速度，丢弃一段")

    def _apply_pending_config(self) -> None:
        with self._config_lock:
            pending = self._pending_config
            self._pending_config = None
        if pending is None:
            return
        silence_ms, max_segment_s, min_speech_ms, threshold, gain_enabled = pending
        self._silence_timeout_s = max(0.05, silence_ms / 1000.0)
        if self._vad is not None:
            reconfig = getattr(self._vad, "reconfigure", None)
            if reconfig is not None:
                reconfig(
                    silence_ms=silence_ms,
                    max_segment_s=max_segment_s,
                    min_speech_ms=min_speech_ms,
                    threshold=threshold,
                )
        if gain_enabled:
            if self._agc is None:
                self._agc = ConservativeAGC()
        else:
            self._agc = None

    def _reset_vad_and_agc(self) -> None:
        if self._vad is not None:
            reset = getattr(self._vad, "reset", None)
            if reset is not None:
                try:
                    reset()
                except Exception as error:
                    self._audio_ready = False
                    self._report("audio", "error", type(error).__name__)
        if self._agc is not None:
            self._agc.reset()

    def _flush_vad_idle(self) -> None:
        finish = getattr(self._vad, "finish", None)
        if finish is None:
            return
        try:
            finish()
        except Exception as error:
            self._audio_ready = False
            self._report("audio", "error", type(error).__name__)

    def _emit_level(self, rms_db: float, vad_prob: float, in_speech: bool) -> None:
        if self._on_level is None:
            return
        try:
            self._on_level(rms_db, vad_prob, in_speech)
        except Exception:
            log.debug("电平回调异常", exc_info=True)

    def _emit_chunk_level(self, chunk: np.ndarray) -> None:
        if len(chunk):
            rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float32))))
            if not math.isfinite(rms):
                rms = 0.0
        else:
            rms = 0.0
        rms_db = max(-60.0, min(0.0, 20.0 * math.log10(max(rms, 1e-6))))
        raw_prob = getattr(self._vad, "last_prob", 0.0)
        vad_prob = float(raw_prob) if isinstance(raw_prob, (int, float)) else 0.0
        in_speech = getattr(self._vad, "in_speech", False) is True
        self._emit_level(rms_db, vad_prob, in_speech)

    def _vad_worker(self):
        last_chunk_at = 0.0
        last_level_at = -1.0
        level_idle_sent = False
        try:
            while not self._cancel.is_set():
                self._apply_pending_config()
                if self._pause_reset_fallback.is_set():
                    self._pause_reset_fallback.clear()
                    self._reset_vad_and_agc()
                    last_chunk_at = 0.0
                    level_idle_sent = False
                if self._drain.is_set() and self._audio_q.empty():
                    break
                timeout = min(0.1, max(0.02, self._silence_timeout_s / 2.0))
                try:
                    item = self._audio_q.get(timeout=timeout)
                except queue.Empty:
                    self._apply_pending_config()
                    if self._pause_reset_fallback.is_set():
                        self._pause_reset_fallback.clear()
                        self._reset_vad_and_agc()
                        last_chunk_at = 0.0
                        level_idle_sent = False
                        continue
                    now = time.monotonic()
                    if (
                        not self._paused
                        and not self._drain.is_set()
                        and not self._cancel.is_set()
                        and last_chunk_at > 0.0
                        and (now - last_chunk_at) >= self._silence_timeout_s
                    ):
                        if getattr(self._vad, "in_speech", False):
                            # Capture stopped delivering packets (e.g. paused media): finalize.
                            self._flush_vad_idle()
                        last_chunk_at = 0.0
                        if self._on_level is not None and not level_idle_sent:
                            level_idle_sent = True
                            last_level_at = now
                            self._emit_level(-60.0, 0.0, False)
                    continue
                if self._cancel.is_set():
                    break
                if item is _VAD_WAKE:
                    self._apply_pending_config()
                    continue
                if item is _PAUSE_RESET:
                    self._reset_vad_and_agc()
                    last_chunk_at = 0.0
                    level_idle_sent = False
                    continue
                self._apply_pending_config()
                try:
                    chunk = item
                    if self._agc is not None:
                        chunk = self._agc.process(chunk)
                    self._vad.feed(chunk)
                except Exception as error:
                    self._audio_ready = False
                    self._report("audio", "error", type(error).__name__)
                else:
                    last_chunk_at = time.monotonic()
                    level_idle_sent = False
                    if not self._audio_ready:
                        self._audio_ready = True
                        self._report("audio", "ready")
                    if (
                        self._on_level is not None
                        and not self._paused
                        and not self._cancel.is_set()
                        and last_chunk_at - last_level_at >= self._LEVEL_INTERVAL_S
                    ):
                        last_level_at = last_chunk_at
                        self._emit_chunk_level(chunk)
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
            self._wake_asr()

    def _asr_worker(self):
        language = None if self._cfg.asr.language == "auto" else self._cfg.asr.language
        active_stream_id: str | None = None
        active_stream_gen = -1
        stream_sent_samples = 0
        stream_prefix_fp: tuple[int, bytes, bytes, float] | None = None
        last_draft_gen = -1
        last_draft_len = 0
        last_draft_fp: tuple[int, bytes, bytes, float] | None = None
        last_draft_result: AsrResult | None = None

        def reset_last_draft() -> None:
            nonlocal last_draft_gen, last_draft_len, last_draft_fp, last_draft_result
            last_draft_gen = -1
            last_draft_len = 0
            last_draft_fp = None
            last_draft_result = None

        def reset_stream_id(eng, stream_id: str | None) -> None:
            if stream_id is not None and eng is not None:
                stream_reset = getattr(eng, "stream_reset", None)
                if stream_reset is not None:
                    try:
                        stream_reset(stream_id)
                    except Exception:
                        log.debug("重置流式会话失败", exc_info=True)

        def reset_active_stream(eng) -> None:
            nonlocal active_stream_id, active_stream_gen, stream_sent_samples, stream_prefix_fp
            reset_stream_id(eng, active_stream_id)
            active_stream_id = None
            active_stream_gen = -1
            stream_sent_samples = 0
            stream_prefix_fp = None

        def emit_stabilized_draft(result: AsrResult, draft_gen: int, *, pre_split: bool) -> None:
            if self._on_draft is None:
                return
            with self._asr_cond:
                still_current = (
                    draft_gen == self._draft_gen
                    and not self._asr_queue
                    and self._accepting_audio()
                    and self._live_draft_enabled
                )
                if not still_current:
                    return
                if pre_split and (result.committed or result.unstable):
                    committed = result.committed
                    unstable = result.unstable
                    full = result.text or join_stabilized(committed, unstable)
                elif result.text:
                    if self._stabilizer_gen != draft_gen:
                        self._stabilizer.reset()
                        self._stabilizer_gen = draft_gen
                    committed, unstable = self._stabilizer.update(result.text)
                    full = join_stabilized(
                        committed,
                        unstable,
                        space_between=self._stabilizer.boundary_space,
                    )
                else:
                    return
                if not full:
                    return
                self._draft_shown_gen = draft_gen
                self._draft_active = True
                self._on_draft(
                    AsrResult(
                        language=result.language,
                        text=full,
                        committed=committed,
                        unstable=unstable,
                    )
                )

        def flushed():
            return self._drain.is_set() and self._vad_done.is_set()

        try:
            while not self._cancel.is_set():
                item = None
                draft_audio = None
                draft_gen = 0
                need_stream_reset = False
                with self._asr_cond:
                    while True:
                        if self._cancel.is_set():
                            return
                        if self._stream_reset_needed:
                            self._stream_reset_needed = False
                            need_stream_reset = True
                            break
                        # Final segments always take strict priority over tentative live drafts.
                        if self._asr_queue:
                            item = self._asr_queue.popleft()
                            break
                        if flushed():
                            return
                        engine = self._engine
                        chunk_streaming = (
                            getattr(engine, "supports_chunk_streaming", False) is True
                        )
                        allow_draft = self._accepting_audio() and (
                            chunk_streaming
                            or (
                                self._on_draft is not None
                                and self._live_draft_enabled
                                and getattr(engine, "supports_live_draft", False) is True
                            )
                        )
                        if self._draft_audio is not None:
                            if allow_draft:
                                draft_audio = self._draft_audio
                                draft_gen = self._draft_gen
                                self._draft_audio = None
                                break
                            self._draft_audio = None
                        self._asr_cond.wait(timeout=0.5)

                if self._cancel.is_set():
                    return
                engine = self._engine
                if engine is None:
                    return

                if need_stream_reset:
                    reset_active_stream(engine)
                    reset_last_draft()
                    continue

                chunk_streaming = getattr(engine, "supports_chunk_streaming", False) is True

                if draft_audio is not None:
                    if chunk_streaming:
                        try:
                            if active_stream_id is not None and active_stream_gen != draft_gen:
                                reset_active_stream(engine)
                            if (
                                active_stream_id is not None
                                and len(draft_audio) >= stream_sent_samples
                                and _audio_prefix_fp(draft_audio, stream_sent_samples)
                                == stream_prefix_fp
                            ):
                                delta = draft_audio[stream_sent_samples:]
                            else:
                                reset_active_stream(engine)
                                active_stream_id = engine.stream_start(language=language)
                                active_stream_gen = draft_gen
                                delta = draft_audio
                            if active_stream_id is not None and len(delta) > 0:
                                result = engine.stream_chunk(
                                    active_stream_id, delta, is_final=False
                                )
                                stream_sent_samples = len(draft_audio)
                                stream_prefix_fp = _audio_prefix_fp(
                                    draft_audio, stream_sent_samples
                                )
                                emit_stabilized_draft(result, draft_gen, pre_split=True)
                        except Exception as error:
                            if self._cancel.is_set():
                                return
                            reset_active_stream(engine)
                            log.debug("流式分块草稿跳过 (%s)", type(error).__name__)
                        continue

                    try:
                        transcribe_draft = getattr(engine, "transcribe_draft", engine.transcribe)
                        result = transcribe_draft(draft_audio, language=language)
                    except Exception as error:
                        if self._cancel.is_set():
                            return
                        reset_last_draft()
                        log.debug("实时草稿识别跳过 (%s)", type(error).__name__)
                    else:
                        if getattr(engine, "reusable_draft", False) is True and result.text:
                            last_draft_gen = draft_gen
                            last_draft_len = len(draft_audio)
                            last_draft_fp = _audio_prefix_fp(draft_audio, last_draft_len)
                            last_draft_result = result
                        else:
                            reset_last_draft()
                        emit_stabilized_draft(result, draft_gen, pre_split=False)
                    continue

                audio, started_at, ended_at, tag, seg_gen = item
                try:
                    if chunk_streaming:
                        reset_last_draft()
                        can_continue = (
                            active_stream_id is not None
                            and active_stream_gen == seg_gen - 1
                            and len(audio) >= stream_sent_samples
                            and _audio_prefix_fp(audio, stream_sent_samples) == stream_prefix_fp
                        )
                        sid: str | None = None
                        try:
                            if can_continue:
                                delta = audio[stream_sent_samples:]
                                sid = active_stream_id
                                active_stream_id = None
                                active_stream_gen = -1
                                stream_sent_samples = 0
                                stream_prefix_fp = None
                                result = engine.stream_chunk(sid, delta, is_final=True)
                            else:
                                reset_active_stream(engine)
                                sid = engine.stream_start(language=language)
                                if sid is not None:
                                    result = engine.stream_chunk(sid, audio, is_final=True)
                                else:
                                    result = engine.transcribe(audio, language=language)
                        except Exception:
                            if sid is not None:
                                reset_stream_id(engine, sid)
                            if self._cancel.is_set():
                                return
                            reset_active_stream(engine)
                            result = engine.transcribe(audio, language=language)
                    else:
                        can_reuse_draft = (
                            getattr(engine, "reusable_draft", False) is True
                            and last_draft_result is not None
                            and last_draft_gen == seg_gen - 1
                            and last_draft_len > 0
                            and last_draft_len <= len(audio)
                            and (len(audio) - last_draft_len) <= _DRAFT_REUSE_MAX_EXTRA_SAMPLES
                            and _audio_prefix_fp(audio, last_draft_len) == last_draft_fp
                        )
                        if can_reuse_draft:
                            result = last_draft_result
                            reset_last_draft()
                        else:
                            reset_last_draft()
                            result = engine.transcribe(audio, language=language)
                except Exception as error:
                    if self._cancel.is_set():
                        return
                    self._report("asr", "error", type(error).__name__)
                    self._clear_stale_draft(seg_gen)
                    continue
                self._report("asr", "ready")
                with self._asr_cond:
                    self._stabilizer.reset()
                    self._stabilizer_gen = None
                if result.text:
                    with self._asr_cond:
                        if self._draft_shown_gen is not None and self._draft_shown_gen < seg_gen:
                            self._draft_shown_gen = None
                            self._draft_active = False
                    self._on_speech(result, started_at, ended_at, tag)
                else:
                    self._clear_stale_draft(seg_gen)
        finally:
            reset_active_stream(self._engine)

    def _clear_stale_draft(self, seg_gen: int) -> None:
        with self._asr_cond:
            self._stabilizer.reset()
            self._stabilizer_gen = None
            if self._on_draft is None:
                return
            if self._draft_shown_gen is not None and self._draft_shown_gen < seg_gen:
                self._draft_shown_gen = None
                self._draft_active = False
                self._on_draft(AsrResult(language="", text=""))


build_stt = build_asr
