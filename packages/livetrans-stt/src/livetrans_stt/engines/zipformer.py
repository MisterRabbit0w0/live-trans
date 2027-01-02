"""Pure-ONNX Zipformer2 Transducer (RNN-T) speech engine (offline & 480ms cache-aware streaming).

Supports 2026 k2-fsa / sherpa-onnx Zipformer2 Transducer INT8 exports such as:
- ``x-asr-zh-en`` (ZH/EN/code-switching + punctuation, 167 MB, ~1.8x faster than SenseVoice-Small)
- ``x-asr-zh-en-streaming`` (480ms cache-aware streaming Zipformer2 Transducer, 169 MB)

Runs strictly on ``numpy`` + ``onnxruntime`` + Python stdlib so external worker
runtimes remain completely self-contained without PyTorch, sherpa-onnx, or app imports.
"""
from __future__ import annotations

import itertools
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..accel import create_onnx_session, default_onnx_threads
from .sensevoice import (
    SAMPLE_RATE,
    _FbankCache,
    _kaldi_mel_banks,
    apply_ctc_logit_bias,
    apply_hotword_replacements,
    build_hotword_token_ids,
    clean_cjk_spacing,
    kaldi_fbank,
    parse_hotword_rules,
)

log = logging.getLogger("livetrans_stt.engines.zipformer")

ZIPFORMER_LANGUAGES = frozenset({"auto", "zh", "en"})

_ASCII_PUNCT_BEFORE_RE = re.compile(r"\s+([,.;:!?])")
_CJK_ASCII_PUNCT_RE = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff])\s*,\s*")
_HAS_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_HAS_WORD_RE = re.compile(r"[A-Za-z0-9\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_MAX_SYMBOLS_PER_FRAME = 8


def _find_onnx(model_dir: Path, patterns: tuple[str, ...]) -> Path | None:
    for pattern in patterns:
        matches = sorted(p for p in model_dir.glob(pattern) if p.is_file())
        if matches:
            return matches[0]
    return None


def _ort_dtype(ort_type: str):
    t = (ort_type or "").lower()
    if "int64" in t:
        return np.int64
    if "int32" in t:
        return np.int32
    if "float16" in t:
        return np.float16
    return np.float32


def _clean_transducer_text(raw: str) -> str:
    """Normalize SentencePiece output spacing and punctuation for ZH/EN/mixed speech."""
    text = raw.replace("\u2581", " ").strip()
    if not text:
        return ""
    text = _ASCII_PUNCT_BEFORE_RE.sub(r"\1", text)
    text = clean_cjk_spacing(text)
    if not _HAS_WORD_RE.search(text):
        return ""
    return text


def _infer_language(text: str, requested: str | None) -> str:
    req = (requested or "").strip().lower()
    if req and req != "auto":
        return req
    if not text:
        return ""
    if _HAS_CJK_CHAR_RE.search(text):
        return "zh"
    return "en"


def _load_tokens(tokens_path: Path) -> dict[int, str]:
    tokens: dict[int, str] = {}
    for line in tokens_path.read_text(encoding="utf-8").splitlines():
        parts = line.rsplit(None, 1)
        if len(parts) == 2:
            try:
                tokens[int(parts[1])] = parts[0]
            except ValueError:
                continue
    return tokens


@dataclass
class _ZipformerStreamState:
    language: str
    states: dict[str, np.ndarray]
    context: list[int]
    dec_out: np.ndarray
    audio_residual: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.float32))
    fbank_buffer: np.ndarray = field(default_factory=lambda: np.empty((0, 80), dtype=np.float32))
    emitted_tokens: list[int] = field(default_factory=list)
    chunks_processed: int = 0


class ZipformerTransducerEngine:
    """Pure-ONNX k2-fsa Zipformer2 Transducer engine (offline & streaming)."""

    supports_live_draft = True

    def __init__(
        self,
        model_dir: Path,
        model_name: str = "x-asr-zh-en",
        *,
        device: str = "auto",
        num_threads: int | None = None,
        hotwords: str = "",
        hotword_bias: float = 1.5,
    ) -> None:
        self._dir = Path(model_dir)
        self.model_name = model_name
        threads = default_onnx_threads() if num_threads is None else max(1, int(num_threads))

        enc_path = _find_onnx(
            self._dir,
            ("encoder*.int8.onnx", "encoder*.onnx"),
        )
        dec_path = _find_onnx(
            self._dir,
            ("decoder*.int8.onnx", "decoder*.onnx"),
        )
        joi_path = _find_onnx(
            self._dir,
            ("joiner*.int8.onnx", "joiner*.onnx"),
        )
        tokens_path = self._dir / "tokens.txt"

        if enc_path is None:
            raise FileNotFoundError(f"Zipformer 编码器缺失：{self._dir}")
        if dec_path is None:
            raise FileNotFoundError(f"Zipformer 解码器缺失：{self._dir}")
        if joi_path is None:
            raise FileNotFoundError(f"Zipformer 联合网络缺失：{self._dir}")
        if not tokens_path.is_file():
            raise FileNotFoundError(f"Zipformer 词表文件缺失：{tokens_path}")

        self._enc_sess, enc_dev = create_onnx_session(
            enc_path, device=device, intra_threads=threads, allow_coreml=False
        )
        # Stateless decoder & joiner are tiny (<15 MB) and fastest on CPU without EP transfer tax.
        self._dec_sess, _ = create_onnx_session(
            dec_path, device="cpu", intra_threads=min(2, threads), allow_coreml=False
        )
        self._joi_sess, _ = create_onnx_session(
            joi_path, device="cpu", intra_threads=min(2, threads), allow_coreml=False
        )
        self.device = enc_dev

        self._tokens = _load_tokens(tokens_path)
        self._blank_id = 0
        for tid, piece in self._tokens.items():
            if piece == "<blk>":
                self._blank_id = tid
                break

        enc_inputs = list(self._enc_sess.get_inputs())
        enc_outputs = list(self._enc_sess.get_outputs())
        self._enc_inputs = enc_inputs
        self._enc_out_names = [o.name for o in enc_outputs]
        self._enc_x_name = enc_inputs[0].name
        self._enc_meta = self._enc_sess.get_modelmeta().custom_metadata_map or {}

        self._dec_in = self._dec_sess.get_inputs()[0]
        self._dec_in_name = self._dec_in.name
        self._dec_in_dtype = _ort_dtype(getattr(self._dec_in, "type", "tensor(int64)"))
        dec_shape = getattr(self._dec_in, "shape", ()) or ()
        self._context_size = (
            int(dec_shape[1])
            if len(dec_shape) >= 2 and isinstance(dec_shape[1], int) and dec_shape[1] > 0
            else int(self._enc_meta.get("context_size", 2))
        )

        joi_inputs = list(self._joi_sess.get_inputs())
        self._joi_enc_name = joi_inputs[0].name
        self._joi_dec_name = joi_inputs[1].name

        # Detect cache-aware streaming Zipformer2 vs non-streaming Zipformer2.
        state_inputs = [
            inp for inp in enc_inputs[1:]
            if inp.name.startswith("cached_") or inp.name in ("embed_states", "processed_lens")
        ]
        self._state_inputs = state_inputs
        self._is_streaming = bool(state_inputs)
        self.supports_chunk_streaming = self._is_streaming
        # Non-streaming Zipformer2 runs identical decoding for draft and final, enabling
        # 0 ms draft-to-final reuse when the pre-endpoint draft matches the final segment.
        self.reusable_draft = not self._is_streaming

        if self._is_streaming:
            self._chunk_t = int(self._enc_meta.get("T", 61))
            self._chunk_shift = int(self._enc_meta.get("decode_chunk_len", 48))
            self._state_out_to_in: dict[str, str] = {}
            in_names = {inp.name for inp in state_inputs}
            for out_name in self._enc_out_names[1:]:
                cand = out_name.removeprefix("new_")
                if cand in in_names:
                    self._state_out_to_in[out_name] = cand
        else:
            self._enc_len_in = enc_inputs[1] if len(enc_inputs) > 1 else None
            self._enc_len_dtype = (
                _ort_dtype(getattr(self._enc_len_in, "type", "tensor(int64)"))
                if self._enc_len_in is not None
                else np.int64
            )
            self._chunk_t = 0
            self._chunk_shift = 0
            self._state_out_to_in = {}

        self._mel_banks = _kaldi_mel_banks(80, 512, SAMPLE_RATE)
        self._fbank_cache = _FbankCache(sample_rate=SAMPLE_RATE)
        self._frame_len = int(round(SAMPLE_RATE * 25.0 / 1000.0))
        self._frame_shift = int(round(SAMPLE_RATE * 10.0 / 1000.0))

        self._hotword_terms, self._hotword_replacements = parse_hotword_rules(hotwords)
        self._hotword_bias_ids = build_hotword_token_ids(
            self._hotword_terms, self._tokens, blank_id=self._blank_id
        )
        self._hotword_bias = float(hotword_bias)

        self._stream_counter = itertools.count(1)
        self._streams: dict[str, _ZipformerStreamState] = {}

        mode_label = (
            f"streaming T={self._chunk_t}/shift={self._chunk_shift}"
            if self._is_streaming
            else "offline"
        )
        log.info(
            "Zipformer2 Transducer ONNX 已加载 (%s, %s @ %s)",
            enc_path.name,
            mode_label,
            self.device,
        )

    def _run_decoder(self, context: list[int]) -> np.ndarray:
        y = np.array([context], dtype=self._dec_in_dtype)
        return self._dec_sess.run(None, {self._dec_in_name: y})[0]

    def _init_stream_states(self) -> dict[str, np.ndarray]:
        states: dict[str, np.ndarray] = {}
        for inp in self._state_inputs:
            dtype = _ort_dtype(getattr(inp, "type", "tensor(float)"))
            shape = tuple(
                int(d) if isinstance(d, int) and d >= 0 else 1
                for d in (getattr(inp, "shape", ()) or ())
            )
            states[inp.name] = np.zeros(shape, dtype=dtype)
        return states

    def _greedy_decode_frames(
        self,
        enc_out: np.ndarray,
        context: list[int],
        dec_out: np.ndarray,
        emitted: list[int],
    ) -> tuple[list[int], np.ndarray]:
        """Run greedy RNN-T decoding across encoder frames ``[T_out, D]``."""
        has_bias = self._hotword_bias > 0.0 and self._hotword_bias_ids.size > 0
        for t in range(enc_out.shape[0]):
            e_t = enc_out[t : t + 1]
            sym_count = 0
            while sym_count < _MAX_SYMBOLS_PER_FRAME:
                raw_logits = self._joi_sess.run(
                    None,
                    {self._joi_enc_name: e_t, self._joi_dec_name: dec_out},
                )[0]
                if has_bias:
                    biased = apply_ctc_logit_bias(
                        raw_logits.reshape(1, -1),
                        self._hotword_bias_ids,
                        self._hotword_bias,
                        blank_id=self._blank_id,
                    )[0]
                    tok = int(np.argmax(biased))
                else:
                    tok = int(np.argmax(raw_logits.reshape(-1)))
                if tok == self._blank_id:
                    break
                emitted.append(tok)
                sym_count += 1
                if self._context_size > 1:
                    context = [*context[1:], tok]
                else:
                    context = [tok]
                dec_out = self._run_decoder(context)
        return context, dec_out

    def _decode_tokens(self, token_ids: list[int]) -> str:
        if not token_ids:
            return ""
        raw = "".join(self._tokens.get(tid, "") for tid in token_ids if tid != self._blank_id)
        text = _clean_transducer_text(raw)
        if text and self._hotword_replacements:
            text = apply_hotword_replacements(text, self._hotword_replacements)
        return text

    # ------------------------------------------------------------------
    # True O(1) cache-aware streaming API (when _is_streaming is True)
    # ------------------------------------------------------------------

    def stream_start(self, language: str | None = None) -> str:
        if not self._is_streaming:
            raise RuntimeError(f"模型 {self.model_name} 不支持分块流式会话")
        stream_id = f"zf-{next(self._stream_counter)}"
        init_ctx = [self._blank_id] * self._context_size
        self._streams[stream_id] = _ZipformerStreamState(
            language=(language or "").strip(),
            states=self._init_stream_states(),
            context=init_ctx,
            dec_out=self._run_decoder(init_ctx),
        )
        return stream_id

    def _run_stream_chunk_window(self, window: np.ndarray, state: _ZipformerStreamState) -> None:
        x = window[None, :, :].astype(np.float32)
        feed: dict[str, np.ndarray] = {self._enc_x_name: x}
        feed.update(state.states)
        outs = self._enc_sess.run(self._enc_out_names, feed)
        enc_out = np.asarray(outs[0], dtype=np.float32)[0]
        for out_name, val in zip(self._enc_out_names[1:], outs[1:], strict=False):
            in_name = self._state_out_to_in.get(out_name)
            if in_name is not None:
                state.states[in_name] = np.asarray(val)
        state.context, state.dec_out = self._greedy_decode_frames(
            enc_out, state.context, state.dec_out, state.emitted_tokens
        )
        state.chunks_processed += 1

    def stream_chunk(
        self,
        stream_id: str,
        pcm_chunk: np.ndarray,
        is_final: bool = False,
    ) -> tuple[str, str, str]:
        if not self._is_streaming:
            raise RuntimeError(f"模型 {self.model_name} 不支持分块流式会话")
        state = self._streams.get(stream_id)
        if state is None:
            raise KeyError(f"未知的流式会话 ID: {stream_id}")
        try:
            wav_chunk = np.nan_to_num(
                np.asarray(pcm_chunk, dtype=np.float32).reshape(-1),
                nan=0.0,
                posinf=1.0,
                neginf=-1.0,
            )
            if wav_chunk.size > 0:
                wav = (
                    np.concatenate([state.audio_residual, wav_chunk])
                    if state.audio_residual.size > 0
                    else wav_chunk
                )
            else:
                wav = state.audio_residual

            if wav.size >= self._frame_len:
                n_frames = 1 + (wav.size - self._frame_len) // self._frame_shift
                used = (n_frames - 1) * self._frame_shift + self._frame_len
                fb = kaldi_fbank(
                    wav[:used],
                    sample_rate=SAMPLE_RATE,
                    scale_to_int16=False,
                    mel_banks=self._mel_banks,
                )
                state.audio_residual = wav[n_frames * self._frame_shift :]
                state.fbank_buffer = (
                    np.vstack([state.fbank_buffer, fb])
                    if state.fbank_buffer.shape[0] > 0
                    else fb
                )
            else:
                state.audio_residual = wav

            if is_final:
                if (
                    state.audio_residual.size > 0
                    and state.fbank_buffer.shape[0] == 0
                    and state.chunks_processed == 0
                ):
                    tail_fb = kaldi_fbank(
                        state.audio_residual,
                        sample_rate=SAMPLE_RATE,
                        scale_to_int16=False,
                        mel_banks=self._mel_banks,
                    )
                    state.fbank_buffer = tail_fb
                state.audio_residual = np.empty(0, dtype=np.float32)
                # Flush Zipformer2 streaming right-context lookahead cleanly.
                pad_frames = self._chunk_t + max(32, self._chunk_shift)
                tail_pad = np.zeros((pad_frames, 80), dtype=np.float32)
                state.fbank_buffer = (
                    np.vstack([state.fbank_buffer, tail_pad])
                    if state.fbank_buffer.shape[0] > 0
                    else tail_pad
                )

            while state.fbank_buffer.shape[0] >= self._chunk_t:
                window = state.fbank_buffer[: self._chunk_t]
                state.fbank_buffer = state.fbank_buffer[self._chunk_shift :]
                self._run_stream_chunk_window(window, state)

            full_text = self._decode_tokens(state.emitted_tokens)
            out_lang = _infer_language(full_text, state.language)
            if is_final or len(state.emitted_tokens) <= 1:
                return out_lang, (full_text if is_final else ""), ("" if is_final else full_text)
            # Keep all but the trailing piece committed during active streaming.
            committed = self._decode_tokens(state.emitted_tokens[:-1])
            unstable = (
                full_text[len(committed) :].strip() if full_text.startswith(committed) else ""
            )
            return out_lang, committed, unstable
        finally:
            if is_final:
                self._streams.pop(stream_id, None)

    def stream_reset(self, stream_id: str | None = None) -> None:
        if stream_id is None:
            self._streams.clear()
        else:
            self._streams.pop(stream_id, None)

    # ------------------------------------------------------------------
    # Full-utterance / draft transcription API
    # ------------------------------------------------------------------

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
            if not draft:
                self._fbank_cache.reset()
            return (language or ""), ""

        if self._is_streaming:
            sid = self.stream_start(language=language)
            try:
                lang, committed, unstable = self.stream_chunk(sid, wav, is_final=True)
                return lang, (committed or unstable)
            except Exception:
                self.stream_reset(sid)
                raise

        fbank = self._fbank_cache.compute(
            wav,
            scale_to_int16=False,
            mel_banks=self._mel_banks,
        )
        if not draft:
            self._fbank_cache.reset()

        # Small tail silence pad avoids subsampling edge truncation on final syllables.
        padded = np.vstack([fbank, np.zeros((16, 80), dtype=np.float32)])
        x = padded[None, :, :].astype(np.float32)
        feed: dict[str, np.ndarray] = {self._enc_x_name: x}
        if self._enc_len_in is not None:
            feed[self._enc_len_in.name] = np.array([padded.shape[0]], dtype=self._enc_len_dtype)

        enc_outs = self._enc_sess.run(None, feed)
        enc_out = np.asarray(enc_outs[0], dtype=np.float32)[0]
        if len(enc_outs) > 1:
            valid_t = int(np.asarray(enc_outs[1]).reshape(-1)[0])
            if 0 <= valid_t <= enc_out.shape[0]:
                enc_out = enc_out[:valid_t]

        context = [self._blank_id] * self._context_size
        dec_out = self._run_decoder(context)
        emitted: list[int] = []
        self._greedy_decode_frames(enc_out, context, dec_out, emitted)
        text = self._decode_tokens(emitted)
        return _infer_language(text, language), text
