"""One session: a transcriber whose speech fans out to translation and recording.

Lifecycle methods run on the runtime coordinator, never on the GUI thread.
Stages exchange ``Utterance``/``Translation`` objects; only this class
speaks the structured dict events the UI consumes.
"""
from __future__ import annotations

import collections
import inspect
import itertools
import logging
import threading
import time
from collections.abc import Callable, Iterator

from .audio.vad import VadSegmenter
from .config import AppConfig
from .events import Translation, Utterance
from .mt import TranslationStage, build_local_translator, build_translator
from .record.transcript import Recorder
from .stt import SttResult as AsrResult
from .stt import Transcriber, build_asr, build_capture

log = logging.getLogger(__name__)


def _transcriber_hot_fields(cfg: AppConfig) -> tuple:
    return (
        cfg.vad_silence_ms,
        cfg.vad_max_segment_s,
        cfg.vad_min_speech_ms,
        getattr(cfg, "vad_threshold", 0.35),
        getattr(cfg, "audio_gain_enabled", True),
        getattr(cfg.asr, "live_draft", True),
    )


class Session:
    _STOP_TIMEOUT = 5.0
    _MAX_RECORD_FILES = 512

    def __init__(
        self, cfg: AppConfig, emit: Callable[[dict], None],
        cancel: threading.Event | None = None, *, ids: Iterator[int] | None = None,
        recorder: Recorder | None = None,
        asr_factory=build_asr, translator_factory=build_translator,
        local_translator_factory=build_local_translator,
        capture_factory=build_capture, vad_factory=VadSegmenter,
    ):
        self._cfg = cfg
        self._emit_callback = emit
        self._cancel = cancel if cancel is not None else threading.Event()
        # Numbering and the recorder outlive this session across engine restarts.
        self._ids = ids if ids is not None else itertools.count(1)
        self._recorder = recorder
        self._translator_factory = translator_factory
        self._local_translator_factory = local_translator_factory
        self._record_files: collections.OrderedDict[int, object] = collections.OrderedDict()
        self._carry_seqs: set[int] = set()
        self._record_files_lock = threading.Lock()
        self._transcriber = Transcriber(
            cfg, self._on_speech, self._report, self._cancel,
            asr_factory=asr_factory, capture_factory=capture_factory,
            vad_factory=vad_factory, tag_factory=self._record_tag,
            on_draft=self._on_draft, on_level=self._on_level,
        )
        self._translation: TranslationStage | None = None
        self._retired: list[TranslationStage] = []

    def _emit(self, kind, **data):
        if not self._cancel.is_set():
            self._emit_callback(dict(kind=kind, **data))

    def _report(self, stage, status, error=None):
        if error is None:
            self._emit("stage", stage=stage, status=status)
            return
        # Exception text can contain endpoint credentials; expose only its type.
        log.warning("%s 失败 (%s)", stage, error)
        self._emit("stage", stage=stage, status=status, error=error)

    def start(self, paused=False):
        try:
            if self._cancel.is_set():
                return
            self._configure_record(self._cfg)
            # Translation exists before the first utterance can arrive.
            self._translation = self._start_translation(self._cfg)
            self._transcriber.start(paused)
            if self._cancel.is_set():
                return
            self._record("mark", "started", device=self._transcriber.device_name,
                         model=self._transcriber.model_name, paused=paused)
            self._emit("started", device=self._transcriber.device_name,
                       model=self._transcriber.model_name, paused=paused)
        except Exception:
            self._cancel.set()
            raise
        finally:
            if self._cancel.is_set():
                self.stop()

    def stop(self):
        """Bound the caller's wait; only report success after every stage stops.

        正常停止（_cancel 未置位）先停采集，让转写排空已收工作后再让翻译
        排空（保证尾句仍能提交翻译）；cancel 已置位（故障/重启路径）或
        排空超时则立即中止，且不为没做完的部分声称全部保存。
        """
        rest = list(self._retired)
        if self._translation is not None:
            rest.append(self._translation)
        graceful = not self._cancel.is_set()
        if graceful:
            for stage in self._retired:
                stage.request_drain()
            self._transcriber.request_drain()
        else:
            for stage in [self._transcriber, *rest]:
                stage.request_stop()
        deadline = time.monotonic() + self._STOP_TIMEOUT
        def remaining():
            return max(0.0, deadline - time.monotonic())
        stopped = self._transcriber.wait_stopped(remaining())
        if graceful and self._translation is not None:
            # 尾句已产出后再开始翻译排空，避免被当作停止而拒收。
            self._translation.request_drain()
        stopped = all(stage.wait_stopped(remaining()) for stage in rest) and stopped
        if not stopped and not self._cancel.is_set():
            log.warning("停止排空超时，中止剩余在途工作")
            for stage in [self._transcriber, *rest]:
                stage.request_stop()
            stopped = all(stage.wait_stopped(remaining())
                          for stage in [self._transcriber, *rest]) and stopped
        self._cancel.set()
        return stopped

    def reconfigure(self, cfg: AppConfig):
        """Apply downstream changes in place; recognition keeps running."""
        if self._cancel.is_set():
            return
        previous, self._cfg = self._cfg, cfg
        if _transcriber_hot_fields(cfg) != _transcriber_hot_fields(previous):
            self._transcriber.reconfigure(cfg)
        if cfg.translate != previous.translate:
            self._replace_translation(cfg)
        if cfg.record != previous.record:
            self._configure_record(cfg)

    def _replace_translation(self, cfg: AppConfig):
        old = self._translation
        if not getattr(cfg.translate, "enabled", True):
            new = None
            self._report("translate", "off")
        else:
            try:
                new = self._start_translation(cfg)
            except Exception:
                # Already reported as a translation error; text keeps arriving untranslated.
                new = None
        self._translation = new
        if old is not None:
            if new is not None:
                old.request_drain()
            else:
                old.request_stop()
            self._retired = [stage for stage in self._retired if not stage.stopped] + [old]
            drained = old.drain()
            if new is not None:
                for utterance in drained:
                    if not new.submit(utterance):
                        self._on_translation_drop(utterance.seq)
            else:
                for utterance in drained:
                    self._on_translation_drop(utterance.seq)
        if new is None or not getattr(new, "supports_draft_translation", False):
            self._emit("draft_translation", translation="")

    def set_paused(self, paused):
        if paused != self._transcriber.paused:
            self._record("mark", "paused" if paused else "resumed")
        # Pause transcriber BEFORE clearing UI draft so an in-flight draft cannot
        # emit after the clear event.
        self._transcriber.set_paused(paused)
        if paused:
            stage = self._translation
            if stage is not None and hasattr(stage, "reset_draft"):
                stage.reset_draft(emit_clear=False)
            self._emit("draft", original="", language="", committed="", unstable="")
            self._emit("draft_translation", translation="")

    @property
    def paused(self):
        return self._transcriber.paused

    def _start_translation(self, cfg: AppConfig) -> TranslationStage | None:
        if not getattr(cfg.translate, "enabled", True):
            self._report("translate", "off")
            return None
        kwargs = {
            "translator_factory": self._translator_factory,
            "on_partial": self._on_translation_partial,
        }
        try:
            params = inspect.signature(TranslationStage.__init__).parameters
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if "on_drop" in params or has_var_kw:
                kwargs["on_drop"] = self._on_translation_drop
            if "local_translator_factory" in params or has_var_kw:
                kwargs["local_translator_factory"] = self._local_translator_factory
            if "on_draft_translation" in params or has_var_kw:
                kwargs["on_draft_translation"] = self._on_draft_translation
        except (TypeError, ValueError):
            pass
        stage = TranslationStage(
            cfg.translate,
            self._on_translation,
            self._report,
            **kwargs,
        )
        stage.start()
        return stage
    def _configure_record(self, cfg: AppConfig):
        recorder = self._recorder
        if recorder is None:
            return
        if not cfg.record.enabled:
            recorder.close()
            self._report("record", "off")
            return
        a = cfg.asr
        t = cfg.translate
        backend = getattr(t, "backend", "openai")
        if backend == "local":
            translate_model = getattr(t, "local_model", "auto")
        elif backend == "hybrid":
            translate_model = f"{getattr(t, 'local_model', 'auto')}+{t.model}"
        else:
            translate_model = t.model
        meta = dict(
            source=cfg.audio_process_name if cfg.audio_source_mode == "process" else "system",
            asr=a.cloud_model if a.backend == "cloud" else a.model, source_language=a.language,
            target_language=t.target_language, translate_model=translate_model,
        )
        try:
            recorder.open(meta)
        except OSError as error:
            # Recording is optional: report it and keep translating.
            self._report("record", "error", type(error).__name__)
        else:
            self._report("record", "ready")

    def _record(self, method, *args, **data):
        recorder = self._recorder
        if recorder is None or not recorder.active or self._cancel.is_set():
            return
        try:
            getattr(recorder, method)(*args, **data)
        except OSError as error:
            self._report("record", "error", type(error).__name__)

    def _record_tag(self):
        """入队时记录的录制文件身份；热切后迟到结果据此判定归属。"""
        recorder = self._recorder
        return None if recorder is None else recorder.path

    def _record_seq(self, method, tag, *args):
        """只写仍属原录制文件的结果；热切/关闭后的迟到结果丢弃，不串文件。"""
        recorder = self._recorder
        if recorder is None or not recorder.active or self._cancel.is_set():
            return
        if tag is None or recorder.path != tag:
            log.info("丢弃热切后来自旧记录的 %s", method)
            return
        try:
            getattr(recorder, method)(*args)
        except OSError as error:
            self._report("record", "error", type(error).__name__)

    def _on_level(self, rms_db: float, vad_prob: float, in_speech: bool):
        self._emit(
            "level",
            rms_db=round(rms_db, 1),
            vad_prob=round(vad_prob, 3),
            in_speech=bool(in_speech),
        )

    def _on_draft(self, result: AsrResult):
        # Tentative live draft while speaking: shown on overlay only, never recorded to disk.
        committed = getattr(result, "committed", "") or ""
        unstable = getattr(result, "unstable", "") or ""
        self._emit(
            "draft",
            original=result.text,
            language=result.language,
            committed=committed,
            unstable=unstable,
        )
        stage = self._translation
        if stage is None or not getattr(stage, "supports_draft_translation", False):
            return
        if not (result.text or "").strip():
            stage.reset_draft(emit_clear=True)
            return
        stage.submit_draft(result.text, result.language, committed=committed)

    def _on_draft_translation(self, translation: str):
        if translation and self._transcriber.paused:
            return
        self._emit("draft_translation", translation=translation)

    def _on_translation_drop(self, seq: int):
        with self._record_files_lock:
            self._record_files.pop(seq, None)
            had_carry = seq in self._carry_seqs
            self._carry_seqs.discard(seq)
        if had_carry:
            self._emit("translation_partial", id=seq, translation="")

    def _on_speech(self, result: AsrResult, started_at: float, ended_at: float,
                   record_file=None):
        stage = self._translation
        carry_translation = ""
        if stage is not None and hasattr(stage, "reset_draft"):
            carry_translation = stage.reset_draft(emit_clear=False)
        utterance = Utterance(next(self._ids), result.text, result.language, started_at, ended_at)
        self._record_seq("utterance", record_file, utterance)
        self._emit("entry", id=utterance.seq, original=utterance.text,
                   language=utterance.language)
        if stage is None:
            return
        with self._record_files_lock:
            self._record_files[utterance.seq] = record_file
            if carry_translation:
                self._carry_seqs.add(utterance.seq)
            while len(self._record_files) > self._MAX_RECORD_FILES:
                old_seq, _ = self._record_files.popitem(last=False)
                self._carry_seqs.discard(old_seq)
        if carry_translation:
            self._emit("translation_partial", id=utterance.seq, translation=carry_translation)
        submitted = stage.submit(utterance)
        if not submitted:
            # Replaced between the read and the submit; its successor takes it.
            stage = self._translation
            if stage is not None:
                submitted = stage.submit(utterance)
        if not submitted:
            self._on_translation_drop(utterance.seq)

    def _on_translation_partial(self, translation: Translation):
        # Streaming SSE tokens: update overlay live without appending partial lines to JSONL.
        self._emit("translation_partial", id=translation.seq, translation=translation.text)

    def _on_translation(self, translation: Translation):
        with self._record_files_lock:
            tag = self._record_files.pop(translation.seq, None)
            self._carry_seqs.discard(translation.seq)
        self._record_seq("translation", tag, translation)
        self._emit("translation", id=translation.seq, translation=translation.text)
