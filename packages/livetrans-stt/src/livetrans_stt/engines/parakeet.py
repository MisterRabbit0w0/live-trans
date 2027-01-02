"""Pure-ONNX NVIDIA / DeNA Parakeet TDT 0.6B speech engine (EU 25 languages + JA dialogue).

Supports both ONNX export layouts strictly on ``numpy`` + ``onnxruntime`` + Python stdlib:
- Combined ``decoder_joint`` layout (``istupakov/parakeet-tdt-0.6b-v3-onnx`` with ``nemo128.onnx``)
- Split ``decoder`` + ``joiner`` NeMo TDT layout (``parakeet-ja-dialogue`` / sherpa-onnx NeMo
  exports with pure-NumPy 80-mel Slaney ``per_feature`` feature extraction)

Zero PyTorch, zero NeMo, and zero app imports so external worker runtimes remain
completely self-contained.
"""
from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..accel import create_onnx_session, default_onnx_threads
from .sensevoice import (
    apply_ctc_logit_bias,
    apply_hotword_replacements,
    build_hotword_token_ids,
    clean_cjk_spacing,
    parse_hotword_rules,
)

log = logging.getLogger("livetrans_stt.engines.parakeet")

# Parakeet TDT 0.6B v3 natively covers 25 European languages with auto punctuation/casing.
PARAKEET_LANGUAGES = frozenset({
    "auto", "en", "bg", "hr", "cs", "da", "nl", "et", "fi", "fr", "de",
    "el", "hu", "it", "lv", "lt", "mt", "pl", "pt", "ro", "sk", "sl",
    "es", "sv", "ru", "uk",
})
PARAKEET_JA_LANGUAGES = frozenset({"auto", "ja"})

_DEFAULT_DURATIONS = (0, 1, 2, 3, 4)
_MAX_SYMBOLS_PER_STEP = 10
_ASCII_PUNCT_BEFORE_RE = re.compile(r"\s+([,.;:!?])")
_CJK_CHAR_RE = re.compile(r"[\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_CHAR_RE = re.compile(r"[\u3040-\u30ff]")
_HAS_WORD_RE = re.compile(
    r"[A-Za-z0-9\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff"
    r"\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]"
)
_NEMO_LOG_GUARD = float(2.0 ** -24)


@lru_cache(maxsize=4)
def _slaney_mel_filterbank(
    sample_rate: int = 16000, n_fft: int = 512, n_mels: int = 80
) -> np.ndarray:
    """Librosa/NeMo Slaney-normalized triangular mel filterbank ``[n_mels, n_fft // 2 + 1]``."""
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = float(np.log(6.4) / 27.0)

    def hz_to_mel(freq: np.ndarray) -> np.ndarray:
        return np.where(
            freq >= min_log_hz,
            min_log_mel + np.log(np.maximum(freq, 1e-12) / min_log_hz) / logstep,
            freq / f_sp,
        )

    def mel_to_hz(mel: np.ndarray) -> np.ndarray:
        return np.where(
            mel >= min_log_mel,
            min_log_hz * np.exp(logstep * (mel - min_log_mel)),
            f_sp * mel,
        )

    fft_freqs = np.linspace(0.0, sample_rate / 2.0, n_fft // 2 + 1, dtype=np.float64)
    mel_pts = np.linspace(
        float(hz_to_mel(np.array([0.0]))[0]),
        float(hz_to_mel(np.array([sample_rate / 2.0]))[0]),
        n_mels + 2,
        dtype=np.float64,
    )
    mel_freqs = mel_to_hz(mel_pts)
    fdiff = np.diff(mel_freqs)
    ramps = mel_freqs[:, None] - fft_freqs[None, :]
    weights = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float64)
    for i in range(n_mels):
        lower = -ramps[i] / fdiff[i]
        upper = ramps[i + 2] / fdiff[i + 1]
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / (mel_freqs[2 : n_mels + 2] - mel_freqs[:n_mels])
    weights *= enorm[:, None]
    return weights.astype(np.float32)


@lru_cache(maxsize=2)
def _nemo_hann_window(n_fft: int = 512, win_length: int = 400) -> np.ndarray:
    """Center-padded periodic Hann window matching ``torch.hann_window(400, periodic=True)``."""
    win = np.zeros(n_fft, dtype=np.float32)
    pad = (n_fft - win_length) // 2
    win[pad : pad + win_length] = np.hanning(win_length + 1)[:-1].astype(np.float32)
    return win


def nemo_mel_features(
    audio: np.ndarray,
    *,
    n_mels: int = 80,
    sample_rate: int = 16000,
    n_fft: int = 512,
    win_length: int = 400,
    hop_length: int = 160,
    preemph: float = 0.97,
    normalize_type: str = "per_feature",
) -> np.ndarray:
    """Pure-NumPy NeMo log-Mel spectrogram ``[1, n_mels, T]``."""
    wav = np.nan_to_num(
        np.asarray(audio, dtype=np.float32).reshape(-1),
        nan=0.0,
        posinf=1.0,
        neginf=-1.0,
    )
    if preemph > 0.0 and len(wav) > 1:
        x = np.empty_like(wav)
        x[0] = wav[0]
        x[1:] = wav[1:] - preemph * wav[:-1]
    else:
        x = wav
    pad = n_fft // 2
    padded = np.pad(x, (pad, pad), mode="constant")
    if len(padded) < n_fft:
        padded = np.pad(padded, (0, n_fft - len(padded)), mode="constant")
    n_frames = 1 + (len(padded) - n_fft) // hop_length
    stride = padded.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        padded, shape=(n_frames, n_fft), strides=(hop_length * stride, stride)
    ).copy()
    frames *= _nemo_hann_window(n_fft, win_length)[None, :]
    spec = np.fft.rfft(frames, n=n_fft, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    fb = _slaney_mel_filterbank(sample_rate, n_fft, n_mels)
    mel = np.log(power @ fb.T + _NEMO_LOG_GUARD).astype(np.float32)  # [T, n_mels]
    norm = (normalize_type or "").strip().lower()
    if norm == "per_feature" and mel.shape[0] > 1:
        mean = mel.mean(axis=0, keepdims=True)
        std = mel.std(axis=0, ddof=1, keepdims=True) + 1e-5
        mel = (mel - mean) / std
    elif norm == "all_features" and mel.size > 1:
        mean = float(mel.mean())
        std = float(mel.std(ddof=1)) + 1e-5
        mel = (mel - mean) / std
    return np.ascontiguousarray(mel.T[None, :, :], dtype=np.float32)


def _find_file(model_dir: Path, candidates: tuple[str, ...]) -> Path | None:
    for rel in candidates:
        p = model_dir / rel
        if p.is_file():
            return p
    return None


def _load_vocab(vocab_path: Path) -> tuple[dict[int, str], int]:
    tokens: dict[int, str] = {}
    blank_id = -1
    for line in vocab_path.read_text(encoding="utf-8").splitlines():
        parts = line.rsplit(None, 1)
        if len(parts) == 2:
            try:
                tid = int(parts[1])
            except ValueError:
                continue
            piece = parts[0]
            tokens[tid] = piece
            if piece == "<blk>":
                blank_id = tid
    if blank_id < 0:
        blank_id = max(tokens) if tokens else 0
    return tokens, blank_id


def _clean_parakeet_text(raw: str) -> str:
    text = raw.replace("\u2581", " ").strip()
    if not text:
        return ""
    if _CJK_CHAR_RE.search(text):
        text = clean_cjk_spacing(text)
    else:
        text = _ASCII_PUNCT_BEFORE_RE.sub(r"\1", text)
        text = " ".join(text.split())
    if not _HAS_WORD_RE.search(text):
        return ""
    return text


def _np_dtype_from_ort(ort_type: str) -> np.dtype:
    return np.dtype(np.int32 if "int32" in ort_type else np.int64)


class ParakeetTdtEngine:
    """Pure-ONNX NVIDIA / DeNA Parakeet TDT (Token-and-Duration Transducer) engine."""

    supports_live_draft = True
    supports_chunk_streaming = False
    reusable_draft = True

    def __init__(
        self,
        model_dir: Path,
        model_name: str = "parakeet-tdt-0.6b-v3",
        *,
        device: str = "auto",
        num_threads: int | None = None,
        hotwords: str = "",
        hotword_bias: float = 1.5,
    ) -> None:
        self._dir = Path(model_dir)
        self.model_name = model_name
        threads = default_onnx_threads() if num_threads is None else max(1, int(num_threads))

        pre_path = _find_file(self._dir, ("nemo128.onnx", "preprocessor.onnx"))
        enc_path = _find_file(
            self._dir,
            ("encoder-model.int8.onnx", "encoder.int8.onnx", "encoder-model.onnx", "encoder.onnx"),
        )
        dec_joint_path = _find_file(
            self._dir,
            (
                "decoder_joint-model.int8.onnx",
                "decoder_joint.int8.onnx",
                "decoder_joint-model.onnx",
                "decoder_joint.onnx",
            ),
        )
        split_dec_path = _find_file(
            self._dir,
            ("decoder.int8.onnx", "decoder-model.int8.onnx", "decoder.onnx", "decoder-model.onnx"),
        )
        split_joi_path = _find_file(
            self._dir,
            ("joiner.int8.onnx", "joiner-model.int8.onnx", "joiner.onnx", "joiner-model.onnx"),
        )
        vocab_path = _find_file(self._dir, ("vocab.txt", "tokens.txt"))

        if enc_path is None:
            raise FileNotFoundError(f"Parakeet 编码器缺失：{self._dir}")
        if vocab_path is None:
            raise FileNotFoundError(f"Parakeet 词表缺失：{self._dir / 'vocab.txt'}")
        if dec_joint_path is None and (split_dec_path is None or split_joi_path is None):
            raise FileNotFoundError(f"Parakeet TDT 解码器缺失：{self._dir}")

        cfg: dict = {}
        cfg_path = self._dir / "config.json"
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg = loaded
            except (OSError, json.JSONDecodeError, ValueError):
                cfg = {}

        self._enc_sess, enc_dev = create_onnx_session(
            enc_path, device=device, intra_threads=threads, allow_coreml=False
        )
        self.device = enc_dev

        enc_meta: dict[str, str] = {}
        try:
            meta_obj = self._enc_sess.get_modelmeta()
            if meta_obj is not None and getattr(meta_obj, "custom_metadata_map", None):
                enc_meta = dict(meta_obj.custom_metadata_map)
        except Exception:
            enc_meta = {}

        self._dec_layers = int(
            cfg.get("decoder_layers", enc_meta.get("pred_rnn_layers", 2))
        )
        self._dec_hidden = int(
            cfg.get("decoder_hidden_size", enc_meta.get("pred_hidden", 640))
        )
        self._durations = tuple(int(d) for d in cfg.get("durations", _DEFAULT_DURATIONS))
        self._feat_dim = int(cfg.get("features_size", enc_meta.get("feat_dim", 80)))
        self._normalize_type = str(enc_meta.get("normalize_type", "per_feature"))

        self._pre_sess = None
        self._pre_in_names: list[str] = []
        if pre_path is not None:
            self._pre_sess, _ = create_onnx_session(
                pre_path, device="cpu", intra_threads=min(2, threads), allow_coreml=False
            )
            self._pre_in_names = [i.name for i in self._pre_sess.get_inputs()]

        self._enc_in_names = [i.name for i in self._enc_sess.get_inputs()]
        self._enc_len_dtype = _np_dtype_from_ort(
            getattr(self._enc_sess.get_inputs()[1], "type", "tensor(int64)")
        )

        self._split_tdt = dec_joint_path is None
        if not self._split_tdt:
            self._dec_sess, _ = create_onnx_session(
                dec_joint_path, device="cpu", intra_threads=min(2, threads), allow_coreml=False
            )
            self._joi_sess = None
            dec_ins = self._dec_sess.get_inputs()
            self._dec_enc_name = dec_ins[0].name
            self._dec_tgt_name = dec_ins[1].name
            self._dec_len_name = dec_ins[2].name
            self._dec_h_name = dec_ins[3].name
            self._dec_c_name = dec_ins[4].name
            self._tgt_dtype = _np_dtype_from_ort(getattr(dec_ins[1], "type", "tensor(int32)"))
            self._len_dtype = _np_dtype_from_ort(getattr(dec_ins[2], "type", "tensor(int32)"))
        else:
            self._dec_sess, _ = create_onnx_session(
                split_dec_path, device="cpu", intra_threads=min(2, threads), allow_coreml=False
            )
            self._joi_sess, _ = create_onnx_session(
                split_joi_path, device="cpu", intra_threads=min(2, threads), allow_coreml=False
            )
            dec_ins = self._dec_sess.get_inputs()
            joi_ins = self._joi_sess.get_inputs()
            self._dec_tgt_name = dec_ins[0].name
            self._dec_len_name = dec_ins[1].name
            self._dec_h_name = dec_ins[2].name
            self._dec_c_name = dec_ins[3].name
            self._joi_enc_name = joi_ins[0].name
            self._joi_dec_name = joi_ins[1].name
            self._tgt_dtype = _np_dtype_from_ort(getattr(dec_ins[0], "type", "tensor(int32)"))
            self._len_dtype = _np_dtype_from_ort(getattr(dec_ins[1], "type", "tensor(int32)"))

        self._tokens, self._blank_id = _load_vocab(vocab_path)
        self._vocab_size = self._blank_id + 1

        self._hotword_terms, self._hotword_replacements = parse_hotword_rules(hotwords)
        self._hotword_bias_ids = build_hotword_token_ids(
            self._hotword_terms, self._tokens, blank_id=self._blank_id
        )
        self._hotword_bias = float(hotword_bias)

        log.info(
            "Parakeet TDT ONNX 已加载 (%s, split=%s, mel=%d, vocab=%d, device=%s)",
            enc_path.name,
            self._split_tdt,
            128 if self._pre_sess is not None else self._feat_dim,
            self._vocab_size,
            self.device,
        )

    def _extract_features(self, wav: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if self._pre_sess is not None:
            feats, feats_len = self._pre_sess.run(
                None,
                {
                    self._pre_in_names[0]: wav[None, :],
                    self._pre_in_names[1]: np.array([len(wav)], dtype=np.int64),
                },
            )
            return np.asarray(feats, dtype=np.float32), np.asarray(
                feats_len, dtype=self._enc_len_dtype
            )
        feats = nemo_mel_features(
            wav, n_mels=self._feat_dim, normalize_type=self._normalize_type
        )
        feats_len = np.array([feats.shape[2]], dtype=self._enc_len_dtype)
        return feats, feats_len

    def _select_tok_and_step(self, joint: np.ndarray, has_bias: bool) -> tuple[int, int]:
        n_durs = len(self._durations)
        tok_logits = joint[: self._vocab_size]
        dur_logits = joint[self._vocab_size : self._vocab_size + n_durs]
        if has_bias:
            tok_logits = apply_ctc_logit_bias(
                tok_logits.reshape(1, -1),
                self._hotword_bias_ids,
                self._hotword_bias,
                blank_id=self._blank_id,
            )[0]
        tok = int(np.argmax(tok_logits))
        dur_idx = int(np.argmax(dur_logits)) if dur_logits.size > 0 else 1
        step = self._durations[dur_idx] if dur_idx < n_durs else 1
        return tok, step

    def _decode_tdt_combined(self, enc_out: np.ndarray, enc_len: int) -> list[int]:
        """Greedy TDT decoding with combined ``decoder_joint`` session."""
        emitted: list[int] = []
        h = np.zeros((self._dec_layers, 1, self._dec_hidden), dtype=np.float32)
        c = np.zeros((self._dec_layers, 1, self._dec_hidden), dtype=np.float32)
        last_tok = self._blank_id
        target_len = np.array([1], dtype=self._len_dtype)
        has_bias = self._hotword_bias > 0.0 and self._hotword_bias_ids.size > 0

        t = 0
        sym_on_step = 0
        while t < enc_len:
            enc_t = enc_out[:, :, t : t + 1]
            outputs = self._dec_sess.run(
                None,
                {
                    self._dec_enc_name: enc_t,
                    self._dec_tgt_name: np.array([[last_tok]], dtype=self._tgt_dtype),
                    self._dec_len_name: target_len,
                    self._dec_h_name: h,
                    self._dec_c_name: c,
                },
            )
            joint = np.asarray(outputs[0], dtype=np.float32).reshape(-1)
            tok, step = self._select_tok_and_step(joint, has_bias)
            if tok != self._blank_id:
                emitted.append(tok)
                last_tok = tok
                h = np.asarray(outputs[2], dtype=np.float32)
                c = np.asarray(outputs[3], dtype=np.float32)
                if step > 0:
                    t += step
                    sym_on_step = 0
                else:
                    sym_on_step += 1
                    if sym_on_step >= _MAX_SYMBOLS_PER_STEP:
                        t += 1
                        sym_on_step = 0
            else:
                t += max(1, step)
                sym_on_step = 0
        return emitted

    def _decode_tdt_split(self, enc_out: np.ndarray, enc_len: int) -> list[int]:
        """Greedy TDT decoding with split ``decoder`` + ``joiner`` sessions."""
        assert self._joi_sess is not None
        emitted: list[int] = []
        h = np.zeros((self._dec_layers, 1, self._dec_hidden), dtype=np.float32)
        c = np.zeros((self._dec_layers, 1, self._dec_hidden), dtype=np.float32)
        target_len = np.array([1], dtype=self._len_dtype)
        has_bias = self._hotword_bias > 0.0 and self._hotword_bias_ids.size > 0

        dec_outs = self._dec_sess.run(
            None,
            {
                self._dec_tgt_name: np.array([[self._blank_id]], dtype=self._tgt_dtype),
                self._dec_len_name: target_len,
                self._dec_h_name: h,
                self._dec_c_name: c,
            },
        )
        dec_vec = np.asarray(dec_outs[0], dtype=np.float32)
        h = np.asarray(dec_outs[2], dtype=np.float32)
        c = np.asarray(dec_outs[3], dtype=np.float32)

        t = 0
        sym_on_step = 0
        while t < enc_len:
            joint = np.asarray(
                self._joi_sess.run(
                    None,
                    {
                        self._joi_enc_name: enc_out[:, :, t : t + 1],
                        self._joi_dec_name: dec_vec,
                    },
                )[0],
                dtype=np.float32,
            ).reshape(-1)
            tok, step = self._select_tok_and_step(joint, has_bias)
            if tok != self._blank_id:
                emitted.append(tok)
                dec_outs = self._dec_sess.run(
                    None,
                    {
                        self._dec_tgt_name: np.array([[tok]], dtype=self._tgt_dtype),
                        self._dec_len_name: target_len,
                        self._dec_h_name: h,
                        self._dec_c_name: c,
                    },
                )
                dec_vec = np.asarray(dec_outs[0], dtype=np.float32)
                h = np.asarray(dec_outs[2], dtype=np.float32)
                c = np.asarray(dec_outs[3], dtype=np.float32)
                if step > 0:
                    t += step
                    sym_on_step = 0
                else:
                    sym_on_step += 1
                    if sym_on_step >= _MAX_SYMBOLS_PER_STEP:
                        t += 1
                        sym_on_step = 0
            else:
                t += max(1, step)
                sym_on_step = 0
        return emitted

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        *,
        draft: bool = False,
    ) -> tuple[str, str]:
        """audio: float32 mono @16kHz. Returns ``(language, text)``."""
        _ = draft
        wav = np.nan_to_num(
            np.asarray(audio, dtype=np.float32).reshape(-1),
            nan=0.0,
            posinf=1.0,
            neginf=-1.0,
        )
        if len(wav) < 400:
            return (language or ""), ""

        feats, feats_len = self._extract_features(wav)
        enc_out, enc_lens = self._enc_sess.run(
            None,
            {
                self._enc_in_names[0]: feats,
                self._enc_in_names[1]: feats_len,
            },
        )
        enc_len = int(np.asarray(enc_lens).reshape(-1)[0])
        enc_arr = np.asarray(enc_out, dtype=np.float32)
        token_ids = (
            self._decode_tdt_split(enc_arr, enc_len)
            if self._split_tdt
            else self._decode_tdt_combined(enc_arr, enc_len)
        )

        pieces = []
        for tid in token_ids:
            piece = self._tokens.get(tid, "")
            if piece and not (piece.startswith("<") and piece.endswith(">")):
                pieces.append(piece)
        text = _clean_parakeet_text("".join(pieces))
        if text and self._hotword_replacements:
            text = apply_hotword_replacements(text, self._hotword_replacements)
        out_lang = (language or "").strip().lower()
        if not out_lang or out_lang == "auto":
            if not text:
                out_lang = ""
            elif "ja" in self.model_name.lower() or _KANA_CHAR_RE.search(text):
                out_lang = "ja"
            else:
                out_lang = "en"
        return out_lang, text
