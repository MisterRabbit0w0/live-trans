"""Local speech engines inside the worker process: Whisper (CTranslate2) & SenseVoice (ONNX).

Imports nothing from the app so an isolated runtime only needs numpy plus
faster-whisper (or onnxruntime for SenseVoice).
"""
from __future__ import annotations

import logging
import math
import os
import sys
from pathlib import Path

import numpy as np

from ..accel import default_onnx_threads, normalize_ct2_device
from ..models import (
    _has_parakeet_files,
    _has_sensevoice_files,
    _has_zipformer_files,
    is_parakeet,
    is_sensevoice,
    is_zipformer,
    model_architecture,
    select,
)

log = logging.getLogger("livetrans_stt.engines")

# Hallucination gate thresholds validated against BGM/non-speech stress fixtures.
NO_SPEECH_PROB_MAX = 0.60
AVG_LOGPROB_MIN = -0.95
COMPRESSION_RATIO_MAX = 2.40

# CPU Whisper models fast enough for live sliding-window drafts without backlog.
_FAST_CPU_WHISPER = frozenset({"tiny", "tiny.en", "base", "base.en"})


def _add_cuda_dll_directories():
    """Let ctranslate2 find cuBLAS/cuDNN from ``nvidia-*-cu12`` wheels on Windows."""
    if sys.platform != "win32":
        return
    for base in {Path(p) for p in sys.path if p.endswith("site-packages")}:
        for directory in base.glob("nvidia/*/bin"):
            try:
                os.add_dll_directory(str(directory))
            except OSError:
                pass
            os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")


def filter_whisper_segments(segments) -> str:
    """Drop Whisper hallucination segments based on per-segment confidence metadata."""
    kept: list[str] = []
    for seg in segments:
        nsp = float(getattr(seg, "no_speech_prob", 0.0))
        lp = float(getattr(seg, "avg_logprob", 0.0))
        cr = float(getattr(seg, "compression_ratio", 0.0))
        if not (math.isfinite(nsp) and math.isfinite(lp) and math.isfinite(cr)):
            continue
        if nsp > NO_SPEECH_PROB_MAX or lp < AVG_LOGPROB_MIN or cr > COMPRESSION_RATIO_MAX:
            continue
        text = getattr(seg, "text", "")
        if text:
            kept.append(text)
    return "".join(kept).strip()


class WhisperEngine:
    """faster-whisper engine with single-pass auto-language, hysteresis, and hallucination gate."""

    def __init__(
        self,
        model: str = "auto",
        device: str = "auto",
        cuda: bool = True,
        root: Path | None = None,
        *,
        language: str | None = None,
        hotwords: str = "",
        resolved: tuple[Path, str, str, str] | None = None,
    ):
        """``cuda=False`` never probes the GPU (CPU-only distributions)."""
        _add_cuda_dll_directories()
        from faster_whisper import WhisperModel

        self._whisper = WhisperModel
        path, self.model_name, device, compute = (
            resolved if resolved is not None else select(model, device, cuda, root, language)
        )
        # A directory path: faster-whisper never contacts the Hub for it.
        self._path = str(path)
        self._hotwords = hotwords.strip()
        self._confirmed_lang: str | None = None
        self._pending_flip: str | None = None
        self._last_prompt: str = ""
        self._last_prompt_lang: str | None = None
        try:
            ct2_device, ct2_compute = (
                normalize_ct2_device(device) if device in ("mps", "coreml") else (device, compute)
            )
            init_kwargs = {"device": ct2_device, "compute_type": ct2_compute}
            if ct2_device == "cpu":
                init_kwargs["cpu_threads"] = default_onnx_threads()
            try:
                self._model = WhisperModel(self._path, **init_kwargs)
            except TypeError:
                init_kwargs.pop("cpu_threads", None)
                self._model = WhisperModel(self._path, **init_kwargs)
            self.device = ct2_device
        except Exception:
            if device not in ("cuda", "mps"):
                raise
            log.exception("%s 初始化失败，回退到 CPU (int8)", device.upper())
            self._fallback_to_cpu()

    @property
    def supports_live_draft(self) -> bool:
        """True when hardware/model speed sustains live in-speech draft decodes."""
        return self.device in ("cuda", "mps") or self.model_name in _FAST_CPU_WHISPER

    def _fallback_to_cpu(self):
        self._model = self._whisper(self._path, device="cpu", compute_type="int8")
        self.device = "cpu"

    def _build_prompt(self, lang: str) -> str | None:
        # Keep hotwords strictly in the dedicated ``hotwords`` option; faster-whisper
        # concatenates both hotwords and initial_prompt after <|startofprev|>.
        if self._last_prompt and self._last_prompt_lang == lang:
            return self._last_prompt
        return None

    def _apply_hysteresis(
        self,
        lang_probs: list[tuple[str, float]],
        *,
        update_state: bool,
    ) -> tuple[str, float]:
        """2-strike hysteresis resists single-segment flips while preserving real code-switches."""
        top_tok, top_prob = lang_probs[0]
        raw_lang = top_tok[2:-2] if top_tok.startswith("<|") and top_tok.endswith("|>") else top_tok
        raw_prob = float(top_prob)
        lang, lang_prob = raw_lang, raw_prob

        if self._confirmed_lang is not None and raw_lang != self._confirmed_lang:
            prob_map = {
                (tok[2:-2] if tok.startswith("<|") and tok.endswith("|>") else tok): float(p)
                for tok, p in lang_probs[:6]
            }
            conf_p = prob_map.get(self._confirmed_lang, 0.0)
            if raw_prob >= 0.92 and conf_p < 0.05:
                if update_state:
                    self._confirmed_lang = raw_lang
                    self._pending_flip = None
            else:
                if update_state:
                    if self._pending_flip == raw_lang:
                        self._confirmed_lang = raw_lang
                        self._pending_flip = None
                    else:
                        self._pending_flip = raw_lang
                        lang, lang_prob = self._confirmed_lang, conf_p
                else:
                    lang, lang_prob = self._confirmed_lang, conf_p
        elif update_state:
            if raw_lang == self._confirmed_lang:
                self._pending_flip = None
            elif raw_prob >= 0.65:
                self._confirmed_lang = raw_lang
                self._pending_flip = None
        return lang, lang_prob

    def _transcribe_single_pass_auto(
        self,
        audio: np.ndarray,
        *,
        update_state: bool,
    ) -> tuple[list, str, float]:
        """Encode 30s Mel features ONCE and reuse encoder_output for both lang-ID and decode."""
        from faster_whisper.tokenizer import Tokenizer
        from faster_whisper.transcribe import TranscriptionOptions, get_suppressed_tokens

        features = self._model.feature_extractor(audio)
        nb_max = self._model.feature_extractor.nb_max_frames
        seg_feat = features[:, :nb_max]
        if seg_feat.shape[-1] < nb_max:
            seg_feat = np.pad(seg_feat, [(0, 0), (0, nb_max - seg_feat.shape[-1])])
        enc_out = self._model.encode(seg_feat)

        if not self._model.model.is_multilingual:
            lang, lang_prob = "en", 1.0
        else:
            lang_probs = self._model.model.detect_language(enc_out)[0]
            lang, lang_prob = self._apply_hysteresis(lang_probs, update_state=update_state)

        prompt = self._build_prompt(lang)
        try:
            tokenizer = Tokenizer(
                self._model.hf_tokenizer,
                self._model.model.is_multilingual,
                task="transcribe",
                language=lang,
            )
            options = TranscriptionOptions(
                beam_size=1,
                best_of=1,
                patience=1.0,
                length_penalty=1.0,
                repetition_penalty=1.0,
                no_repeat_ngram_size=0,
                log_prob_threshold=AVG_LOGPROB_MIN,
                no_speech_threshold=NO_SPEECH_PROB_MAX,
                compression_ratio_threshold=COMPRESSION_RATIO_MAX,
                condition_on_previous_text=False,
                prompt_reset_on_temperature=0.5,
                temperatures=[0.0],
                initial_prompt=prompt,
                prefix=None,
                suppress_blank=True,
                suppress_tokens=get_suppressed_tokens(tokenizer, [-1]),
                without_timestamps=True,
                max_initial_timestamp=1.0,
                word_timestamps=False,
                prepend_punctuations="\"'“¿([{-",
                append_punctuations="\"'.。,，!！?？:：”)]}、",
                multilingual=False,
                max_new_tokens=None,
                clip_timestamps=[0.0],
                hallucination_silence_threshold=None,
                hotwords=self._hotwords or None,
            )
            segs = list(
                self._model.generate_segments(
                    features, tokenizer, options, log_progress=False, encoder_output=enc_out
                )
            )
        except (TypeError, AttributeError):
            # External faster-whisper version with a different internal TranscriptionOptions API.
            segments_iter, _info = self._model.transcribe(
                audio,
                language=lang,
                beam_size=1,
                best_of=1,
                temperature=0.0,
                log_prob_threshold=AVG_LOGPROB_MIN,
                no_speech_threshold=NO_SPEECH_PROB_MAX,
                compression_ratio_threshold=COMPRESSION_RATIO_MAX,
                condition_on_previous_text=False,
                without_timestamps=True,
                initial_prompt=prompt,
                hotwords=self._hotwords or None,
            )
            segs = list(segments_iter)
        return segs, lang, lang_prob

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        *,
        draft: bool = False,
    ) -> tuple[str, str]:
        """audio: float32 mono @16kHz. Returns ``(language, text)``."""
        wav = np.nan_to_num(
            np.asarray(audio, dtype=np.float32).reshape(-1),
            nan=0.0,
            posinf=1.0,
            neginf=-1.0,
        )
        if len(wav) < 400:
            return (language or ""), ""
        update_state = not draft
        try:
            if language is None:
                segs, lang, lang_prob = self._transcribe_single_pass_auto(
                    wav, update_state=update_state
                )
            else:
                prompt = self._build_prompt(language)
                segments_iter, info = self._model.transcribe(
                    wav,
                    language=language,
                    beam_size=1,
                    best_of=1,
                    temperature=0.0,
                    log_prob_threshold=AVG_LOGPROB_MIN,
                    no_speech_threshold=NO_SPEECH_PROB_MAX,
                    compression_ratio_threshold=COMPRESSION_RATIO_MAX,
                    condition_on_previous_text=False,
                    without_timestamps=True,
                    initial_prompt=prompt,
                    hotwords=self._hotwords or None,
                )
                segs = list(segments_iter)
                lang = info.language or language
                lang_prob = float(getattr(info, "language_probability", 1.0))

            text = filter_whisper_segments(segs)
            if update_state and text:
                if lang_prob >= 0.70:
                    self._last_prompt = text[-100:]
                    self._last_prompt_lang = lang
                else:
                    self._last_prompt = ""
                    self._last_prompt_lang = None
            return lang, text
        except RuntimeError as e:
            err = str(e).lower()
            if self.device in ("cuda", "mps") and any(
                k in err for k in ("cuda", "cublas", "mps", "metal")
            ):
                log.warning("%s 推理失败，回退 CPU int8: %s", self.device.upper(), e)
                self._fallback_to_cpu()
                return self.transcribe(wav, language, draft=draft)
            raise


def load_engine(
    model: str = "auto",
    device: str = "auto",
    cuda: bool = True,
    root: Path | None = None,
    *,
    language: str | None = None,
    hotwords: str = "",
):
    """Select and load Zipformer2, Parakeet TDT, SenseVoice, StreamingOnnx, or WhisperEngine."""
    path, name, dev, compute = select(model, device, cuda, root, language=language)
    if is_parakeet(name) or _has_parakeet_files(path):
        from .parakeet import ParakeetTdtEngine

        return ParakeetTdtEngine(
            path, model_name=name, device=dev, hotwords=hotwords
        )
    if is_zipformer(name) or _has_zipformer_files(path):
        from .zipformer import ZipformerTransducerEngine

        return ZipformerTransducerEngine(
            path, model_name=name, device=dev, hotwords=hotwords
        )
    arch = model_architecture(path, name)
    if arch is not None:
        from .streaming_onnx import StreamingOnnxEngine

        return StreamingOnnxEngine(
            path,
            model_name=name,
            architecture=arch,
            device=dev,
            hotwords=hotwords,
        )
    if is_sensevoice(name) or _has_sensevoice_files(path):
        from .sensevoice import SenseVoiceEngine

        return SenseVoiceEngine(path, model_name=name, device=dev, hotwords=hotwords)
    return WhisperEngine(
        name,
        dev,
        cuda=cuda,
        root=root,
        language=language,
        hotwords=hotwords,
        resolved=(path, name, dev, compute),
    )
