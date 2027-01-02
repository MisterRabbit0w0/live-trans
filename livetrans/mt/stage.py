"""Translate utterances on background workers; thin host stage over ``livetrans-mt``.

Supports three translation backends:
- ``openai``: external OpenAI-compatible SSE streaming LLM (Ollama or cloud)
- ``local``: built-in pure-local CTranslate2 engine (Seq2Seq int8 or Causal int8)
- ``hybrid``: instant local draft via ``on_partial`` followed by async LLM polish,
  with graceful fallback to the local translation if the external LLM fails.

Speculative mid-sentence draft translation and SOV clause-boundary gating live
in ``livetrans_mt.draft`` and are re-exported here for convenience.
"""
from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from collections.abc import Callable

from livetrans_mt.base import TranslationHistory, Translator
from livetrans_mt.draft import (
    _JA_CLAUSE_END_RE,
    _KO_CLAUSE_END_RE,
    MonotonicDraftStabilizer,
    SpeculativeDraftTranslator,
    _common_prefix_len,
    _detect_sov_lang,
    _ends_with_punct,
    _has_clause_punct,
    _word_count,
)
from livetrans_mt.languages import target_lang_code
from livetrans_mt.local_ct2 import LocalCT2Translator
from livetrans_mt.models import TranslateModelMissing
from livetrans_mt.openai_compat import OpenAICompatTranslator, classify_http_error

from ..config import TranslateConfig
from ..events import Translation, Utterance
from ..lifecycle import Cleanup

log = logging.getLogger(__name__)

_STAGE_ERROR_CODES = {
    "auth": "TranslateAuthError",
    "model_not_found": "TranslateModelNotFound",
    "rate_limit": "TranslateRateLimit",
    "timeout": "TranslateTimeout",
    "unreachable": "TranslateUnreachable",
}


def build_translator(cfg: TranslateConfig) -> Translator:
    return OpenAICompatTranslator(
        cfg.base_url,
        cfg.api_key,
        cfg.model,
        cfg.target_language,
        style=getattr(cfg, "style", "live"),
        glossary=getattr(cfg, "glossary", ""),
    )


def build_local_translator(cfg: TranslateConfig) -> Translator:
    return LocalCT2Translator(
        model=getattr(cfg, "local_model", "auto") or "auto",
        target_language=cfg.target_language,
        device=getattr(cfg, "local_device", "auto") or "auto",
        style=getattr(cfg, "style", "live"),
        glossary=getattr(cfg, "glossary", ""),
    )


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
        local_translator_factory=build_local_translator,
        on_partial: Callable[[Translation], None] | None = None,
        on_drop: Callable[[int], None] | None = None,
        on_draft_translation: Callable[[str], None] | None = None,
    ):
        self._cfg = cfg
        self._backend = (getattr(cfg, "backend", "openai") or "openai").strip().lower()
        self._on_translation = on_translation
        self._on_partial = on_partial
        self._on_drop = on_drop
        self._on_draft_translation = on_draft_translation
        self._report = report
        self._factory = translator_factory
        self._local_factory = local_translator_factory
        self._target_code = target_lang_code(cfg.target_language)
        self._cancel = threading.Event()
        self._drain = threading.Event()
        self._queue = queue.Queue(maxsize=64)
        self._threads = []
        self._translator: Translator | None = None
        self._local_translator: Translator | None = None
        self._draft_translator: SpeculativeDraftTranslator | None = None
        self._close_lock = threading.Lock()
        self._translator_closed = False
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
        self._history_version = 0
        self._history_lock = threading.Lock()

    @property
    def supports_draft_translation(self) -> bool:
        return self._draft_translator is not None

    def start(self):
        self._cleanup.arm()
        self._report("translate", "loading")
        try:
            if self._backend == "local":
                self._local_translator = self._local_factory(self._cfg)
                self._translator = self._local_translator
            elif self._backend == "hybrid":
                self._local_translator = self._local_factory(self._cfg)
                try:
                    self._translator = self._factory(self._cfg)
                except Exception:
                    try:
                        self._local_translator.close()
                    except Exception:
                        log.debug("关闭本地翻译引擎失败", exc_info=True)
                    self._local_translator = None
                    raise
            else:
                self._local_translator = None
                self._translator = self._factory(self._cfg)
            self._translator_closed = False
        except Exception as error:
            self._report("translate", "error", type(error).__name__)
            raise

        if (
            self._local_translator is not None
            and getattr(self._cfg, "draft_translate", True)
            and self._on_draft_translation is not None
        ):
            self._draft_translator = SpeculativeDraftTranslator(
                self._local_translator,
                self._on_draft_translation,
                target_code=self._target_code,
                history_provider=self._draft_history_snapshot,
            )
            self._draft_translator.start()

        for index in range(self.WORKERS):
            thread = threading.Thread(
                target=self._worker,
                name=f"livetrans-translate-{index}",
                daemon=True,
            )
            self._threads.append(thread)
            thread.start()
        self._report("translate", "ready")

    def submit_draft(self, text: str, language: str = "", *, committed: str = "") -> bool:
        """Forward a live mid-sentence draft to the speculative local translator."""
        if self._cancel.is_set() or self._drain.is_set():
            return False
        draft_tr = self._draft_translator
        if draft_tr is None:
            return False
        return draft_tr.submit(text, language, committed=committed)

    def reset_draft(self, *, emit_clear: bool = False) -> str:
        """Reset speculative draft state on utterance finalization or pause."""
        draft_tr = self._draft_translator
        if draft_tr is None:
            return ""
        return draft_tr.reset(emit_clear=emit_clear)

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
        # Local exact-match short-circuit: when speculative draft translation
        # already finished translating this exact finalized text under the same
        # history state (and no earlier utterance is still pending), reuse it in 0 ms.
        if self._backend == "local" and self._draft_translator is not None:
            with self._history_lock:
                can_reuse = not self._pending_order
                h_ver = self._history_version
            if can_reuse:
                reused = self._draft_translator.consume_exact_match(
                    utterance.text, utterance.language, history_ver=h_ver
                )
                if reused:
                    self._register_submission(utterance)
                    self._complete_ordered(
                        utterance.seq, utterance.language, utterance.text, reused
                    )
                    self._report("translate", "ready")
                    self._on_translation(Translation(utterance.seq, reused))
                    return True
        # Register and enqueue atomically under _history_lock so a worker cannot
        # pop and complete the utterance before it exists in _pending_order.
        dropped = False
        with self._history_lock:
            try:
                self._queue.put_nowait(utterance)
            except queue.Full:
                log.warning("翻译处理不及，丢弃一句")
                dropped = True
            else:
                self._register_submission_locked(utterance)
        if dropped:
            self._notify_drop(utterance.seq)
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
        if self._draft_translator is not None:
            self._draft_translator.reset(emit_clear=False)
        self._cleanup.request()

    def request_stop(self):
        """中止路径：立即丢弃一切仍在途的工作，并关闭底层客户端以解除阻塞。"""
        self._drain.set()
        self._cancel.set()
        if self._draft_translator is not None:
            self._draft_translator.reset(emit_clear=False)
        self._close_translator()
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

    def _draft_history_snapshot(self) -> tuple[TranslationHistory, int]:
        with self._history_lock:
            return list(self._history), self._history_version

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
                    self._history_version += 1
            # Clean up if submit was bypassed (e.g. direct unit test helper).
            if seq in self._completed and seq not in self._pending_order:
                entry = self._completed.pop(seq)
                if entry is not None:
                    self._history.append(entry)
                    self._history_seqs.append(seq)
                    self._history_version += 1

    def _remember(self, source_language: str, source_text: str, text: str) -> None:
        with self._history_lock:
            self._history.append((source_language, source_text, text))

    def _notify_drop(self, seq: int) -> None:
        if self._on_drop is not None:
            try:
                self._on_drop(seq)
            except Exception:
                log.debug("on_drop 回调异常", exc_info=True)

    def _close_translator(self) -> None:
        with self._close_lock:
            if self._translator_closed:
                return
            primary = self._translator
            local = self._local_translator
            self._translator_closed = True
        for instance in (primary, local if local is not primary else None):
            if instance is None:
                continue
            try:
                instance.close()
            except Exception:
                log.debug("关闭翻译客户端失败", exc_info=True)

    @property
    def stopped(self):
        return self._cleanup.done.is_set()

    def _release(self):
        if self._draft_translator is not None:
            self._draft_translator.stop()
            self._draft_translator = None
        if self._cancel.is_set():
            self._close_translator()
        # A request in flight finishes before its client closes on graceful drain.
        for thread in self._threads:
            thread.join()
        self._threads.clear()
        self._close_translator()
        self._translator = None
        self._local_translator = None

    def _run_fast_local(
        self, utterance: Utterance, history: TranslationHistory
    ) -> str:
        local_tr = self._local_translator
        if local_tr is None or self._cancel.is_set():
            return ""
        try:
            candidate = local_tr.translate(
                utterance.text,
                source_language=utterance.language,
                history=history,
            )
            return (candidate or "").strip()
        except Exception as error:
            log.debug("混合模式本地快译跳过 (%s)", type(error).__name__)
            return ""

    def _worker(self):
        translator = self._translator
        is_hybrid = self._backend == "hybrid" and self._local_translator is not None
        while not self._cancel.is_set():
            if self._drain.is_set() and self._queue.empty():
                return
            try:
                utterance = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._cancel.is_set():
                self._complete_ordered(utterance.seq, utterance.language, utterance.text, None)
                self._notify_drop(utterance.seq)
                break
            history, inflight_prev = self._context_for(utterance.seq)
            text = None
            last_partial_t = 0.0
            emitted_partial = False
            llm_emitted_partial = False
            local_fast = ""

            if is_hybrid:
                local_fast = self._run_fast_local(utterance, history)
                if local_fast and self._on_partial is not None and not self._cancel.is_set():
                    self._on_partial(Translation(utterance.seq, local_fast))
                    emitted_partial = True

            def emit_partial(partial_text: str, seq=utterance.seq):
                nonlocal last_partial_t, emitted_partial, llm_emitted_partial
                if self._on_partial is None or self._cancel.is_set():
                    return
                now = time.monotonic()
                if not partial_text or now - last_partial_t >= self._PARTIAL_INTERVAL_S:
                    last_partial_t = now
                    emitted_partial = bool(partial_text)
                    llm_emitted_partial = bool(partial_text)
                    self._on_partial(Translation(seq, partial_text))

            use_stream = (
                isinstance(translator, Translator)
                and type(translator).translate_stream is not Translator.translate_stream
            )
            for attempt in range(2):
                if self._cancel.is_set():
                    break
                try:
                    if use_stream:
                        candidate = translator.translate_stream(
                            utterance.text,
                            source_language=utterance.language,
                            history=history,
                            on_delta=emit_partial if self._on_partial is not None else None,
                            inflight_prev=inflight_prev,
                        )
                    else:
                        candidate = translator.translate(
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
                    if self._cancel.is_set():
                        break
                    if isinstance(error, TranslateModelMissing):
                        self._report("translate", "error", "TranslateModelMissing")
                        break
                    error_kind, _ = classify_http_error(error)
                    error_code = _STAGE_ERROR_CODES.get(error_kind, type(error).__name__)
                    if error_kind in ("auth", "model_not_found"):
                        self._report("translate", "error", error_code)
                        break
                    if attempt == 0:
                        if emitted_partial and self._on_partial is not None:
                            if is_hybrid and local_fast:
                                if llm_emitted_partial:
                                    llm_emitted_partial = False
                                    last_partial_t = 0.0
                                    self._on_partial(Translation(utterance.seq, local_fast))
                            else:
                                emitted_partial = False
                                llm_emitted_partial = False
                                last_partial_t = 0.0
                                self._on_partial(Translation(utterance.seq, ""))
                        # 瞬时网络抖动常见，快速重试一次；取消时立即退出。
                        if self._cancel.wait(self._RETRY_DELAY) or self._cancel.is_set():
                            break
                        continue
                    self._report("translate", "error", error_code)
            if self._cancel.is_set():
                self._complete_ordered(utterance.seq, utterance.language, utterance.text, None)
                if emitted_partial and self._on_partial is not None:
                    self._on_partial(Translation(utterance.seq, ""))
                self._notify_drop(utterance.seq)
                break
            if text is None:
                if is_hybrid and local_fast and not self._cancel.is_set():
                    # Graceful fallback: preserve the local fast translation instead of dropping.
                    self._complete_ordered(
                        utterance.seq, utterance.language, utterance.text, local_fast
                    )
                    self._on_translation(Translation(utterance.seq, local_fast))
                    continue
                self._complete_ordered(utterance.seq, utterance.language, utterance.text, None)
                if emitted_partial and self._on_partial is not None:
                    self._on_partial(Translation(utterance.seq, ""))
                self._notify_drop(utterance.seq)
                continue
            self._complete_ordered(utterance.seq, utterance.language, utterance.text, text)
            self._report("translate", "ready")
            self._on_translation(Translation(utterance.seq, text))


__all__ = [
    "MonotonicDraftStabilizer",
    "SpeculativeDraftTranslator",
    "TranslationStage",
    "_JA_CLAUSE_END_RE",
    "_KO_CLAUSE_END_RE",
    "_common_prefix_len",
    "_detect_sov_lang",
    "_ends_with_punct",
    "_has_clause_punct",
    "_word_count",
    "build_local_translator",
    "build_translator",
]
