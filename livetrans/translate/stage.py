"""Translate utterances on background workers; one instance per translation configuration."""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from collections.abc import Callable

from ..config import TranslateConfig
from ..events import Translation, Utterance
from ..languages import target_lang_code
from ..lifecycle import Cleanup
from .base import TranslationHistory, Translator
from .openai_compat import OpenAICompatTranslator

log = logging.getLogger(__name__)


def build_translator(cfg: TranslateConfig):
    return OpenAICompatTranslator(cfg.base_url, cfg.api_key, cfg.model, cfg.target_language)


class TranslationStage:
    """``on_translation`` and ``on_partial`` run on worker/submit threads and must not block.

    ``report(stage, status, error=None)`` describes the ``translate`` stage.
    Keeps ``WORKERS = 2`` to prevent head-of-line blocking during rapid speech while
    preserving strict submission-order history commits and injecting the immediate
    in-flight predecessor's source text as context.
    """

    WORKERS = 2
    _DRAIN_TIMEOUT = 5.0
    _STOP_TIMEOUT = 5.0
    _HISTORY_LEN = 3
    _RETRY_DELAY = 0.5
    _PARTIAL_INTERVAL_S = 0.04
    _SUBMITTED_MAX = 64

    def __init__(
        self,
        cfg: TranslateConfig,
        on_translation: Callable[[Translation], None],
        report: Callable[..., None],
        *,
        translator_factory=build_translator,
        on_partial: Callable[[Translation], None] | None = None,
    ):
        self._cfg = cfg
        self._on_translation = on_translation
        self._on_partial = on_partial
        self._report = report
        self._factory = translator_factory
        self._target_code = target_lang_code(cfg.target_language)
        self._cancel = threading.Event()
        self._drain = threading.Event()
        self._queue = queue.Queue(maxsize=64)
        self._threads = []
        self._translator = None
        self._cleanup = Cleanup(self._release, "livetrans-translation-cleanup")
        # 有序上下文状态：按提交顺序推进水位线，避免双 worker 乱序污染历史。
        self._history: collections.deque[tuple[str, str, str]] = collections.deque(
            maxlen=self._HISTORY_LEN
        )
        self._history_seqs: collections.deque[int] = collections.deque(maxlen=self._HISTORY_LEN)
        self._pending_order: collections.deque[int] = collections.deque()
        self._submitted: collections.OrderedDict[int, tuple[str, str]] = collections.OrderedDict()
        self._prev_seq_of: dict[int, int] = {}
        self._last_submitted_seq: int | None = None
        self._completed: dict[int, tuple[str, str, str] | None] = {}
        self._history_lock = threading.Lock()

    def start(self):
        self._cleanup.arm()
        self._report("translate", "loading")
        try:
            self._translator = self._factory(self._cfg)
        except Exception as error:
            self._report("translate", "error", type(error).__name__)
            raise
        for index in range(self.WORKERS):
            thread = threading.Thread(
                target=self._worker,
                name=f"livetrans-translate-{index}",
                daemon=True,
            )
            self._threads.append(thread)
            thread.start()
        self._report("translate", "ready")

    def submit(self, utterance: Utterance) -> bool:
        """Queue without blocking; False once this stage is stopping."""
        if self._cancel.is_set() or self._drain.is_set():
            return False
        # Whisper's zh code carries no script information. Chinese targets
        # must still pass through translation for simplified/traditional conversion.
        if (
            self._target_code
            and self._target_code != "zh"
            and utterance.language == self._target_code
        ):
            self._register_submission(utterance)
            self._complete_ordered(
                utterance.seq, utterance.language, utterance.text, utterance.text
            )
            self._on_translation(Translation(utterance.seq, utterance.text))
            return True
        # Register and enqueue atomically under _history_lock so a worker cannot
        # pop and complete the utterance before it exists in _pending_order.
        with self._history_lock:
            try:
                self._queue.put_nowait(utterance)
            except queue.Full:
                log.warning("翻译处理不及，丢弃一句")
            else:
                self._register_submission_locked(utterance)
        return True

    def drain(self) -> list[Utterance]:
        """Take the pending utterances of a stopping stage for its replacement."""
        pending = []
        while True:
            try:
                pending.append(self._queue.get_nowait())
            except queue.Empty:
                return pending

    def stop(self):
        """正常停止：预算内处理完已入队的句子，超时转为中止。"""
        self.request_drain()
        if self.wait_stopped(self._DRAIN_TIMEOUT):
            return True
        log.warning("翻译排空超时，中止剩余在途工作")
        self.request_stop()
        return self.wait_stopped(self._STOP_TIMEOUT)

    def request_drain(self):
        """正常停止：不再接收新句，处理完已收到的句子。"""
        self._drain.set()
        self._cleanup.request()

    def request_stop(self):
        """中止路径：立即丢弃一切仍在途的工作。"""
        self._drain.set()
        self._cancel.set()
        self._cleanup.request()

    def wait_stopped(self, timeout):
        return self._cleanup.wait(timeout)

    def _register_submission_locked(self, utterance: Utterance) -> None:
        if self._last_submitted_seq is not None:
            self._prev_seq_of[utterance.seq] = self._last_submitted_seq
        self._last_submitted_seq = utterance.seq
        self._pending_order.append(utterance.seq)
        self._submitted[utterance.seq] = (utterance.language, utterance.text)
        while len(self._submitted) > self._SUBMITTED_MAX:
            old_seq, _ = self._submitted.popitem(last=False)
            self._prev_seq_of.pop(old_seq, None)

    def _register_submission(self, utterance: Utterance) -> None:
        with self._history_lock:
            self._register_submission_locked(utterance)

    def _context_for(self, seq: int) -> tuple[TranslationHistory, tuple[str, str] | None]:
        with self._history_lock:
            history = list(self._history)
            prev_seq = self._prev_seq_of.get(seq)
            inflight_prev = None
            if prev_seq is not None and prev_seq not in self._history_seqs:
                inflight_prev = self._submitted.get(prev_seq)
            return history, inflight_prev

    def _history_snapshot(self) -> TranslationHistory:
        with self._history_lock:
            return list(self._history)

    def _complete_ordered(
        self,
        seq: int,
        source_language: str,
        source_text: str,
        text: str | None,
    ) -> None:
        """Record completion and advance the ordered history watermark."""
        with self._history_lock:
            self._completed[seq] = None if text is None else (source_language, source_text, text)
            while self._pending_order and self._pending_order[0] in self._completed:
                head = self._pending_order.popleft()
                entry = self._completed.pop(head)
                if entry is not None:
                    self._history.append(entry)
                    self._history_seqs.append(head)
            # Clean up if submit was bypassed (e.g. direct unit test helper).
            if seq in self._completed and seq not in self._pending_order:
                entry = self._completed.pop(seq)
                if entry is not None:
                    self._history.append(entry)
                    self._history_seqs.append(seq)

    def _remember(self, source_language: str, source_text: str, text: str) -> None:
        with self._history_lock:
            self._history.append((source_language, source_text, text))

    @property
    def stopped(self):
        return self._cleanup.done.is_set()

    def _release(self):
        # A request in flight finishes before its client closes.
        for thread in self._threads:
            thread.join()
        self._threads.clear()
        if self._translator is not None:
            self._translator.close()
            self._translator = None

    def _worker(self):
        while not self._cancel.is_set():
            if self._drain.is_set() and self._queue.empty():
                return
            try:
                utterance = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._cancel.is_set():
                break
            history, inflight_prev = self._context_for(utterance.seq)
            text = None
            last_partial_t = 0.0
            emitted_partial = False

            def emit_partial(partial_text: str, seq=utterance.seq):
                nonlocal last_partial_t, emitted_partial
                if self._on_partial is None or self._cancel.is_set():
                    return
                now = time.monotonic()
                if not partial_text or now - last_partial_t >= self._PARTIAL_INTERVAL_S:
                    last_partial_t = now
                    emitted_partial = bool(partial_text)
                    self._on_partial(Translation(seq, partial_text))

            use_stream = (
                isinstance(self._translator, Translator)
                and type(self._translator).translate_stream is not Translator.translate_stream
            )
            for attempt in range(2):
                try:
                    if use_stream:
                        candidate = self._translator.translate_stream(
                            utterance.text,
                            source_language=utterance.language,
                            history=history,
                            on_delta=emit_partial if self._on_partial is not None else None,
                            inflight_prev=inflight_prev,
                        )
                    else:
                        candidate = self._translator.translate(
                            utterance.text,
                            source_language=utterance.language,
                            history=history,
                        )
                    cleaned = (candidate or "").strip()
                    if not cleaned:
                        raise ValueError("empty translation")
                    text = cleaned
                    break
                except Exception as error:
                    if attempt == 0 and not self._cancel.is_set():
                        # 瞬时网络抖动常见，快速重试一次；仍失败则丢弃本句。
                        time.sleep(self._RETRY_DELAY)
                        continue
                    self._report("translate", "error", type(error).__name__)
            if text is None:
                self._complete_ordered(utterance.seq, utterance.language, utterance.text, None)
                if emitted_partial and self._on_partial is not None:
                    self._on_partial(Translation(utterance.seq, ""))
                continue
            self._complete_ordered(utterance.seq, utterance.language, utterance.text, text)
            self._report("translate", "ready")
            self._on_translation(Translation(utterance.seq, text))
