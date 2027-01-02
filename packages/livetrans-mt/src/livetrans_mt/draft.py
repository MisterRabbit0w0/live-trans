"""Speculative mid-sentence draft translation with anti-flicker and SOV clause gating."""
from __future__ import annotations

import inspect
import logging
import re
import threading
import time
from collections.abc import Callable

from .base import TranslationHistory, Translator

log = logging.getLogger(__name__)

_TRAILING_PUNCT = "。！？，、；：….,!?;: "
_CLAUSE_PUNCT = frozenset("。！？，、；：.,!?;:")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
# SOV languages (Japanese / Korean) place verbs and negation morphemes at the
# end of clauses; waiting for clause connectors or sentence-final endings avoids
# affirmative -> negative polarity flips and reduces draft flicker.
_JA_CLAUSE_END_RE = re.compile(
    r"(?:けど|けれど|けれども|から|ので|のに|なら|たら|ます|ました|ません|"
    r"です|でした|ない|なかった|だよ|だね|よね|かな|かも|ありがとう)$"
)
_KO_CLAUSE_END_RE = re.compile(
    r"(?:는데|은데|ㄴ데|지만|니까|으니까|해서|아서|어서|면서|으면|다면|"
    r"어요|아요|해요|예요|에요|습니다|ㅂ니다|네요|군요|지요|까요|나요|"
    r"잖아|잖아요|거든|거든요|죠|요|다)$"
)


def _detect_sov_lang(language: str, text: str) -> str:
    lang = (language or "").strip().lower()
    if lang in ("ja", "ko"):
        return lang
    if not lang or lang == "auto":
        if _KANA_RE.search(text):
            return "ja"
        if _HANGUL_RE.search(text):
            return "ko"
    return ""


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    idx = 0
    while idx < limit and a[idx] == b[idx]:
        idx += 1
    return idx


def _word_count(text: str) -> int:
    return len([part for part in text.strip().split() if part])


def _has_clause_punct(text: str) -> bool:
    return any(ch in _CLAUSE_PUNCT for ch in text)


def _ends_with_punct(text: str) -> bool:
    stripped = text.rstrip()
    return bool(stripped) and stripped[-1] in _CLAUSE_PUNCT


class MonotonicDraftStabilizer:
    """Anti-flicker filter for live speculative draft translations.

    Accepts monotonic extensions and strong-prefix refinements immediately, while
    holding the displayed draft across single-frame truncation wobbles or sudden
    rewrites until confirmed on consecutive updates.
    """

    def __init__(self, *, min_prefix_ratio: float = 0.5, confirm_flips: int = 2) -> None:
        self._min_prefix_ratio = float(min_prefix_ratio)
        self._confirm_flips = max(1, int(confirm_flips))
        self._last = ""
        self._pending = ""
        self._diverge_count = 0

    @property
    def current(self) -> str:
        return self._last

    def reset(self) -> None:
        self._last = ""
        self._pending = ""
        self._diverge_count = 0

    def _accept(self, text: str) -> str:
        self._last = text
        self._pending = ""
        self._diverge_count = 0
        return text

    def update(self, candidate: str) -> str:
        cand = (candidate or "").strip()
        if not cand:
            return self._last
        prev = self._last
        if not prev:
            return self._accept(cand)
        if cand == prev:
            self._pending = ""
            self._diverge_count = 0
            return prev

        # Pure monotonic extension, allowing trailing sentence punctuation to move forward.
        prev_core = prev.rstrip(_TRAILING_PUNCT)
        if cand.startswith(prev) or (
            prev_core and cand.startswith(prev_core) and len(cand) >= len(prev_core)
        ):
            return self._accept(cand)

        lcp = _common_prefix_len(prev, cand)
        shortest = max(1, min(len(prev), len(cand)))
        ratio = lcp / shortest
        strong_prefix = lcp >= 2 and ratio >= self._min_prefix_ratio

        # Growing candidate that keeps a strong prefix is a normal refinement.
        if strong_prefix and len(cand) >= len(prev):
            return self._accept(cand)

        # Shorter or divergent candidate: require confirmation across consecutive updates.
        if self._pending:
            pend_lcp = _common_prefix_len(self._pending, cand)
            pend_ratio = pend_lcp / max(1, min(len(self._pending), len(cand)))
            agrees = cand == self._pending or cand.startswith(self._pending) or (
                pend_lcp >= 2 and pend_ratio >= self._min_prefix_ratio
            )
            if agrees:
                self._diverge_count += 1
                self._pending = cand
            else:
                self._diverge_count = 1
                self._pending = cand
        else:
            self._diverge_count = 1
            self._pending = cand

        if self._diverge_count >= self._confirm_flips:
            return self._accept(cand)
        return prev


class SpeculativeDraftTranslator:
    """Single-slot, latest-only background translator for live mid-sentence drafts.

    Never builds a queue and never blocks finalized utterance translation. Stale
    in-flight drafts from before ``reset()`` or ``stop()`` are discarded via a
    monotonic generation counter.
    """

    def __init__(
        self,
        translator: Translator,
        on_draft_translation: Callable[[str], None],
        *,
        target_code: str = "",
        min_chars: int = 4,
        min_words: int = 2,
        min_uncommitted_chars: int = 6,
        history_provider: Callable[[], tuple[TranslationHistory, int]] | None = None,
    ) -> None:
        self._translator = translator
        self._on_draft_translation = on_draft_translation
        self._target_code = target_code
        self._min_chars = max(1, int(min_chars))
        self._min_words = max(1, int(min_words))
        self._min_uncommitted_chars = max(self._min_chars, int(min_uncommitted_chars))
        self._history_provider = history_provider

        self._cond = threading.Condition()
        self._emit_lock = threading.Lock()
        self._pending: tuple[str, str, int] | None = None
        self._gen = 0
        self._last_submitted_source = ""
        self._last_emitted = ""
        self._active_cancel: threading.Event | None = None
        # Exact completed draft cache: (source, lang, translation, history_ver)
        self._last_completed: tuple[str, str, str, int] | None = None
        self._last_reset_completed: tuple[str, str, str, int] | None = None
        self._stop = False
        self._stabilizer = MonotonicDraftStabilizer()
        self._thread: threading.Thread | None = None
        self._use_stream, self._stream_accepts_cancel = self._probe_stream_support()

    def _probe_stream_support(self) -> tuple[bool, bool]:
        tr = self._translator
        if not (
            isinstance(tr, Translator)
            and type(tr).translate_stream is not Translator.translate_stream
        ):
            return False, False
        try:
            params = inspect.signature(tr.translate_stream).parameters
            accepts_cancel = "cancel" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts_cancel = False
        return True, accepts_cancel

    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(
                target=self._worker, name="livetrans-draft-translate", daemon=True
            )
            self._thread.start()

    def _should_trigger(
        self, source: str, from_committed: bool, language: str = ""
    ) -> bool:
        prev = self._last_submitted_source
        if source == prev:
            return False
        if from_committed and prev and prev.startswith(source):
            return False

        sov_lang = _detect_sov_lang(language, source)
        if sov_lang:
            return self._should_trigger_sov(source, prev, sov_lang)

        if not prev:
            char_gate = self._min_chars if from_committed else self._min_uncommitted_chars
            return (
                len(source) >= char_gate
                or _word_count(source) >= self._min_words
                or _ends_with_punct(source)
            )
        if source.startswith(prev):
            delta = source[len(prev) :].strip()
            if not delta:
                return False
            return (
                len(delta) >= self._min_chars
                or _word_count(delta) >= self._min_words
                or _has_clause_punct(delta)
            )
        # Source prefix was revised; re-translate when sufficiently substantial.
        return (
            len(source) >= self._min_chars
            or _word_count(source) >= self._min_words
            or _ends_with_punct(source)
        )

    def _should_trigger_sov(self, source: str, prev: str, sov_lang: str) -> bool:
        """Clause-boundary trigger for SOV (Japanese / Korean) speculative drafts."""
        safe_re = _JA_CLAUSE_END_RE if sov_lang == "ja" else _KO_CLAUSE_END_RE
        max_init_chars = 16 if sov_lang == "ja" else 18
        max_delta_chars = 10 if sov_lang == "ja" else 12
        min_clause_chars = 4 if sov_lang == "ja" else 5

        if not prev:
            if _ends_with_punct(source) or (
                len(source) >= min_clause_chars and bool(safe_re.search(source))
            ):
                return True
            return len(source) >= max_init_chars or (
                sov_lang == "ko" and _word_count(source) >= 5
            )
        if source.startswith(prev):
            delta = source[len(prev) :].strip()
            if not delta:
                return False
            if _has_clause_punct(delta) or (
                len(delta) >= 3 and bool(safe_re.search(delta))
            ):
                return True
            return len(delta) >= max_delta_chars
        # Revised SOV prefix: require clause boundary or long-monologue safety valve.
        return (
            _ends_with_punct(source)
            or (len(source) >= min_clause_chars and bool(safe_re.search(source)))
            or len(source) >= max_init_chars
        )

    def submit(self, text: str, language: str = "", *, committed: str = "") -> bool:
        committed_clean = (committed or "").strip()
        if committed_clean:
            source = committed_clean
            from_committed = True
        else:
            source = (text or "").strip()
            from_committed = False
        if not source:
            return False

        with self._cond:
            if self._stop or not self._should_trigger(source, from_committed, language):
                return False
            self._last_submitted_source = source
            gen = self._gen
            # Same-language non-Chinese drafts can bypass local MT immediately.
            if self._target_code and self._target_code != "zh" and language == self._target_code:
                stabilized = self._stabilizer.update(source)
                if stabilized and stabilized != self._last_emitted:
                    self._last_emitted = stabilized
                    emit_text = stabilized
                else:
                    emit_text = ""
            else:
                # Single slot: overwrite any stale pending draft and cooperatively
                # cancel an obsolete streaming generation so no backlog ever forms.
                self._pending = (source, language, gen)
                if self._stream_accepts_cancel and self._active_cancel is not None:
                    self._active_cancel.set()
                self._cond.notify()
                return True

        if emit_text:
            self._emit_if_current(gen, emit_text)
        return True

    def _emit_if_current(self, gen: int, text: str) -> None:
        with self._emit_lock:
            with self._cond:
                if self._stop or gen != self._gen:
                    return
            try:
                self._on_draft_translation(text)
            except Exception:
                log.debug("draft_translation 回调异常", exc_info=True)

    def consume_exact_match(
        self, text: str, language: str, *, history_ver: int = 0
    ) -> str:
        """Return a completed draft translation if source, language, and history match exactly."""
        cleaned = (text or "").strip()
        if not cleaned:
            return ""
        with self._cond:
            for attr in ("_last_reset_completed", "_last_completed"):
                cached = getattr(self, attr)
                if cached is None:
                    continue
                src, lang, trans, h_ver = cached
                if src == cleaned and lang == language and h_ver == history_ver and trans:
                    setattr(self, attr, None)
                    return trans
        return ""

    def reset(self, *, emit_clear: bool = False) -> str:
        with self._emit_lock:
            with self._cond:
                previous = self._last_emitted
                self._last_reset_completed = self._last_completed
                self._last_completed = None
                self._gen += 1
                self._pending = None
                self._last_submitted_source = ""
                self._last_emitted = ""
                if self._active_cancel is not None:
                    self._active_cancel.set()
                self._stabilizer.reset()
                self._cond.notify_all()
            if emit_clear:
                try:
                    self._on_draft_translation("")
                except Exception:
                    log.debug("清空 draft_translation 回调异常", exc_info=True)
            return previous

    def stop(self, timeout: float = 2.0) -> None:
        with self._cond:
            self._stop = True
            self._gen += 1
            self._pending = None
            self._last_submitted_source = ""
            self._last_emitted = ""
            self._last_completed = None
            self._last_reset_completed = None
            if self._active_cancel is not None:
                self._active_cancel.set()
            self._stabilizer.reset()
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._stop and self._pending is None:
                    self._cond.wait(timeout=0.5)
                if self._stop:
                    return
                item = self._pending
                self._pending = None
                cancel_ev = threading.Event()
                self._active_cancel = cancel_ev
            if item is None:
                continue
            source, language, gen = item
            history: TranslationHistory | None = None
            history_ver = 0
            if self._history_provider is not None:
                try:
                    history, history_ver = self._history_provider()
                except Exception:
                    history, history_ver = None, 0

            last_delta_t = 0.0

            def on_stream_delta(partial_text: str, _gen=gen, _cancel=cancel_ev) -> None:
                nonlocal last_delta_t
                if _cancel.is_set():
                    return
                now = time.monotonic()
                if now - last_delta_t < 0.04:
                    return
                cleaned_partial = (partial_text or "").strip()
                if not cleaned_partial:
                    return
                emit_partial = ""
                with self._cond:
                    if self._stop or _gen != self._gen or _cancel.is_set():
                        return
                    stabilized = self._stabilizer.update(cleaned_partial)
                    if stabilized and stabilized != self._last_emitted:
                        self._last_emitted = stabilized
                        emit_partial = stabilized
                        last_delta_t = now
                if emit_partial:
                    self._emit_if_current(_gen, emit_partial)

            try:
                if self._use_stream:
                    kwargs: dict = {
                        "source_language": language,
                        "history": history,
                        "on_delta": on_stream_delta,
                    }
                    if self._stream_accepts_cancel:
                        kwargs["cancel"] = cancel_ev
                    candidate = self._translator.translate_stream(source, **kwargs)
                else:
                    if history:
                        candidate = self._translator.translate(
                            source, source_language=language, history=history
                        )
                    else:
                        candidate = self._translator.translate(source, source_language=language)
            except Exception as error:
                log.debug("实时草稿翻译跳过 (%s)", type(error).__name__)
                continue
            finally:
                with self._cond:
                    if self._active_cancel is cancel_ev:
                        self._active_cancel = None
            if cancel_ev.is_set() and (
                self._stop or gen != self._gen or self._stream_accepts_cancel
            ):
                continue
            cleaned = (candidate or "").strip()
            if not cleaned:
                continue
            emit_text = ""
            with self._cond:
                if self._stop or gen != self._gen:
                    continue
                self._last_completed = (source, language, cleaned, history_ver)
                stabilized = self._stabilizer.update(cleaned)
                if stabilized and stabilized != self._last_emitted:
                    self._last_emitted = stabilized
                    emit_text = stabilized
            if emit_text:
                self._emit_if_current(gen, emit_text)
