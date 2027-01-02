"""True stateful chunk-streaming & variable-length pure-ONNX STT engines.

Runs strictly on ``numpy`` + ``onnxruntime`` + Python stdlib so external worker
runtimes remain completely self-contained without PyTorch or app imports.

Supported manifest architectures (``livetrans-model.json`` ``"architecture"``):
- ``"streaming_ctc"``: Chunk-cached streaming encoder-CTC / Paraformer-Streaming
  with O(1) incremental Fbank + ONNX cache tensor carry-over across chunks.
- ``"moonshine"``: Variable-length pure-ONNX encoder-decoder with greedy KV-cache
  decoding (zero 30-second padding tax).
"""
from __future__ import annotations

import itertools
import json
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import onnxruntime as ort

from ..accel import create_onnx_session, default_onnx_threads
from .sensevoice import (
    SAMPLE_RATE,
    _kaldi_mel_banks,
    apply_ctc_logit_bias,
    apply_hotword_replacements,
    build_hotword_token_ids,
    clean_cjk_spacing,
    kaldi_fbank,
    parse_hotword_rules,
)

log = logging.getLogger("livetrans_stt.engines.streaming_onnx")

_SPECIAL_TAG_RE = re.compile(r"<\|[^|]+\|>")
_BYTE_TOKEN_RE = re.compile(r"^<0x([0-9A-Fa-f]{2})>$")
_LENGTH_INPUT_NAMES = frozenset({
    "x_len",
    "x_length",
    "x_lens",
    "chunk_len",
    "chunk_lens",
    "length",
    "lengths",
    "speech_lengths",
    "feat_len",
    "feat_lens",
})
_LOGITS_OUTPUT_NAMES = frozenset({
    "logits",
    "log_probs",
    "ctc_logits",
    "encoder_out",
    "y",
    "output",
})
_CACHE_PREFIXES = (
    "cache",
    "cached_",
    "in_cache",
    "past_key_values",
    "past_",
    "state",
    "att_cache",
    "cnn_cache",
    "conv_cache",
    "kv_cache",
    "h_cache",
    "c_cache",
)


def _ort_type_to_numpy(ort_type: str):
    t = (ort_type or "").lower()
    if "float16" in t:
        return np.float16
    if "double" in t or "float64" in t:
        return np.float64
    if "int64" in t:
        return np.int64
    if "int32" in t:
        return np.int32
    if "bool" in t:
        return np.bool_
    return np.float32


def _is_cache_name(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.startswith(prefix) for prefix in _CACHE_PREFIXES)


def _match_cache_output_to_input(
    cache_in_names: list[str],
    candidate_out_names: list[str],
) -> dict[str, str]:
    """Map ONNX cache output names to cache input names across common export conventions."""
    mapping: dict[str, str] = {}
    remaining_ins = list(cache_in_names)
    remaining_outs = list(candidate_out_names)

    def bind(out_name: str, in_name: str) -> None:
        mapping[out_name] = in_name
        remaining_ins.remove(in_name)
        remaining_outs.remove(out_name)

    # Pass 1: exact or standard prefix-swapped name matches.
    for out_name in list(remaining_outs):
        candidates = [
            out_name,
            out_name.removeprefix("new_"),
            out_name.replace("present.", "past_key_values.", 1),
            out_name.replace("out_cache", "in_cache", 1),
            out_name.replace("cache_out", "cache_in", 1),
            out_name.replace("next_cache", "cache", 1),
            out_name.replace("out_", "", 1),
        ]
        for cand in candidates:
            if cand in remaining_ins:
                bind(out_name, cand)
                break

    # Pass 2: positional fallback for any remaining paired cache tensors.
    for out_name, in_name in zip(list(remaining_outs), list(remaining_ins), strict=False):
        bind(out_name, in_name)

    return mapping


def _init_cache_tensor(
    inp,
    *,
    shape_override: list[int] | None = None,
    dynamic_seq_zero: bool = False,
) -> np.ndarray:
    dtype = _ort_type_to_numpy(getattr(inp, "type", "tensor(float)"))
    if shape_override is not None:
        shape = tuple(int(d) for d in shape_override)
        return np.zeros(shape, dtype=dtype)
    raw_shape = getattr(inp, "shape", ()) or ()
    resolved: list[int] = []
    for axis, dim in enumerate(raw_shape):
        if isinstance(dim, int) and dim >= 0:
            resolved.append(dim)
        elif dynamic_seq_zero and axis > 0:
            resolved.append(0)
        elif isinstance(dim, str) and any(
            tok in dim.lower() for tok in ("past", "cache_len", "seq")
        ):
            resolved.append(0)
        else:
            resolved.append(1)
    return np.zeros(tuple(resolved), dtype=dtype)


def _find_first_file(model_dir: Path, candidates: list[str]) -> Path | None:
    for rel in candidates:
        if not rel:
            continue
        p = model_dir / rel
        if p.is_file():
            return p
    return None


def _is_excluded_encoder_name(path: Path) -> bool:
    low = path.name.lower()
    return low.startswith("decoder") or low.startswith("joiner")


def _find_ctc_encoder(model_dir: Path, manifest: dict) -> Path | None:
    explicit = str(manifest.get("encoder") or "").strip()
    if explicit:
        p = model_dir / explicit
        if p.is_file():
            return p
    search_dirs = [model_dir]
    onnx_sub = model_dir / "onnx"
    if onnx_sub.is_dir():
        search_dirs.append(onnx_sub)
    patterns = (
        "encoder.int8.onnx",
        "encoder*.int8.onnx",
        "encoder.onnx",
        "encoder*.onnx",
        "model.int8.onnx",
        "model*.int8.onnx",
        "model.onnx",
        "model*.onnx",
        "*.onnx",
    )
    for pattern in patterns:
        for directory in search_dirs:
            matches = sorted(
                p
                for p in directory.glob(pattern)
                if p.is_file() and not _is_excluded_encoder_name(p)
            )
            if matches:
                return matches[0]
    return None


def _load_vocab(model_dir: Path, manifest: dict) -> tuple[dict[int, str], set[int]]:
    """Load token ID -> piece map from ``tokens.txt`` or HuggingFace ``tokenizer.json``."""
    tokens: dict[int, str] = {}
    special_ids: set[int] = set()

    tokens_file = _find_first_file(
        model_dir, [str(manifest.get("tokens") or ""), "tokens.txt", "vocab.txt"]
    )
    if tokens_file is not None:
        for line in tokens_file.read_text(encoding="utf-8").splitlines():
            parts = line.rsplit(" ", 1)
            if len(parts) == 2:
                try:
                    tid = int(parts[1])
                except ValueError:
                    continue
                piece = parts[0]
                tokens[tid] = piece
                if piece.startswith("<") and piece.endswith(">"):
                    special_ids.add(tid)
        if tokens:
            return tokens, special_ids

    tok_json = _find_first_file(
        model_dir, [str(manifest.get("tokenizer") or ""), "tokenizer.json"]
    )
    if tok_json is not None:
        data = json.loads(tok_json.read_text(encoding="utf-8"))
        model_block = data.get("model") if isinstance(data, dict) else None
        vocab = model_block.get("vocab") if isinstance(model_block, dict) else None
        if isinstance(vocab, dict):
            for piece, tid in vocab.items():
                if isinstance(tid, int):
                    tokens[tid] = str(piece)
        elif isinstance(vocab, list):
            for tid, entry in enumerate(vocab):
                if isinstance(entry, list) and entry:
                    tokens[tid] = str(entry[0])
                elif isinstance(entry, str):
                    tokens[tid] = entry
        for added in data.get("added_tokens") or ():
            if not isinstance(added, dict):
                continue
            tid = added.get("id")
            content = added.get("content")
            if isinstance(tid, int) and isinstance(content, str):
                tokens[tid] = content
                if added.get("special"):
                    special_ids.add(tid)
        if tokens:
            return tokens, special_ids

    raise FileNotFoundError(f"词表文件缺失（需要 tokens.txt 或 tokenizer.json）：{model_dir}")


def _decode_pieces(token_ids: list[int], tokens: dict[int, str], special_ids: set[int]) -> str:
    pieces: list[str] = []
    byte_buf = bytearray()

    def flush_bytes() -> None:
        if byte_buf:
            pieces.append(byte_buf.decode("utf-8", errors="replace"))
            byte_buf.clear()

    for tid in token_ids:
        if tid in special_ids:
            flush_bytes()
            continue
        piece = tokens.get(tid, "")
        if not piece:
            continue
        byte_match = _BYTE_TOKEN_RE.match(piece)
        if byte_match is not None:
            byte_buf.append(int(byte_match.group(1), 16))
            continue
        flush_bytes()
        if piece.startswith("<") and piece.endswith(">"):
            continue
        pieces.append(piece)
    flush_bytes()
    raw = "".join(pieces).replace("\u2581", " ").replace("\u0120", " ")
    raw = _SPECIAL_TAG_RE.sub("", raw)
    return clean_cjk_spacing(raw)


def _read_manifest(model_dir: Path) -> dict:
    marker = model_dir / "livetrans-model.json"
    if not marker.is_file():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _read_config(model_dir: Path) -> dict:
    cfg = model_dir / "config.json"
    if not cfg.is_file():
        return {}
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


@dataclass
class _CtcStreamState:
    language: str
    audio_residual: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.float32))
    fbank_buffer: np.ndarray = field(default_factory=lambda: np.empty((0, 80), dtype=np.float32))
    caches: dict[str, np.ndarray] = field(default_factory=dict)
    prev_token_id: int = -1
    committed_tokens: list[int] = field(default_factory=list)
    unstable_tokens: list[int] = field(default_factory=list)
    lfr_left_padded: bool = False
    chunks_processed: int = 0


class StreamingOnnxEngine:
    """Pure-ONNX engine supporting ``streaming_ctc`` and ``moonshine`` architectures."""

    def __init__(
        self,
        model_dir: Path,
        model_name: str = "streaming-onnx",
        *,
        architecture: str | None = None,
        device: str = "auto",
        num_threads: int | None = None,
        hotwords: str = "",
        hotword_bias: float = 1.5,
    ) -> None:
        self._dir = Path(model_dir)
        self.model_name = model_name
        self._requested_device = device
        self.device = "cpu"
        self._manifest = _read_manifest(self._dir)
        self._config = _read_config(self._dir)
        self._num_threads = (
            default_onnx_threads() if num_threads is None else max(1, int(num_threads))
        )

        arch = (architecture or self._manifest.get("architecture") or "").strip().lower()
        if not arch:
            arch = self._infer_architecture()
        if arch not in ("streaming_ctc", "moonshine"):
            raise ValueError(f"不支持的 ONNX 流式架构：{arch!r}")
        self.architecture = arch
        self.supports_live_draft = True
        self.supports_chunk_streaming = arch == "streaming_ctc"
        self.reusable_draft = arch == "moonshine"

        self._default_language = str(
            self._manifest.get("language") or ("en" if arch == "moonshine" else "")
        )
        self._tokens, self._special_ids = _load_vocab(self._dir, self._manifest)
        self._blank_id = int(self._manifest.get("blank_id", 0))
        self._hotword_terms, self._hotword_replacements = parse_hotword_rules(hotwords)
        self._hotword_bias_ids = build_hotword_token_ids(
            self._hotword_terms, self._tokens, blank_id=self._blank_id
        )
        self._hotword_bias = float(hotword_bias)

        self._stream_counter = itertools.count(1)
        self._streams: dict[str, _CtcStreamState] = {}

        if arch == "streaming_ctc":
            self._init_streaming_ctc()
        else:
            self._init_moonshine()

    def _make_session(self, path: Path) -> ort.InferenceSession:
        sess, dev = create_onnx_session(
            path,
            device=self._requested_device,
            intra_threads=self._num_threads,
            allow_coreml=False,
            session_cls=ort.InferenceSession,
        )
        self.device = dev
        return sess

    def _infer_architecture(self) -> str:
        has_enc = _find_first_file(
            self._dir,
            [
                "encoder_model_quantized.onnx",
                "encoder_model.int8.onnx",
                "encoder_model.onnx",
                "onnx/encoder_model_quantized.onnx",
                "onnx/encoder_model.onnx",
            ],
        )
        has_dec = _find_first_file(
            self._dir,
            [
                "decoder_model_merged_quantized.onnx",
                "decoder_model_merged.int8.onnx",
                "decoder_model_merged.onnx",
                "decoder_model_quantized.onnx",
                "decoder_model.int8.onnx",
                "decoder_model.onnx",
                "onnx/decoder_model_merged_quantized.onnx",
                "onnx/decoder_model_merged.onnx",
                "onnx/decoder_model.onnx",
            ],
        )
        if has_enc is not None and has_dec is not None:
            return "moonshine"
        return "streaming_ctc"

    # ------------------------------------------------------------------
    # Architecture 1: streaming_ctc (Chunk-cached encoder-CTC)
    # ------------------------------------------------------------------

    def _init_streaming_ctc(self) -> None:
        enc_path = _find_ctc_encoder(self._dir, self._manifest)
        if enc_path is None:
            raise FileNotFoundError(f"流式 CTC ONNX 编码器缺失：{self._dir}")

        self._enc_sess = self._make_session(enc_path)
        meta = {}
        try:
            meta = self._enc_sess.get_modelmeta().custom_metadata_map or {}
        except Exception:
            meta = {}

        self._sample_rate = int(self._manifest.get("sample_rate", SAMPLE_RATE))
        self._num_mel_bins = int(self._manifest.get("num_mel_bins", 80))
        self._frame_len = int(round(self._sample_rate * 25.0 / 1000.0))
        self._frame_shift = int(round(self._sample_rate * 10.0 / 1000.0))
        self._scale_to_int16 = bool(self._manifest.get("scale_to_int16", False))
        self._lfr_m = int(self._manifest.get("lfr_m", meta.get("lfr_window_size", 1)))
        self._lfr_n = int(self._manifest.get("lfr_n", meta.get("lfr_window_shift", 1)))
        self._chunk_frames = max(
            1, int(self._manifest.get("chunk_frames", meta.get("chunk_size", 16)))
        )
        self._right_context = max(
            0, int(self._manifest.get("right_context", meta.get("right_context", 0)))
        )
        self._mel_banks = _kaldi_mel_banks(self._num_mel_bins, 512, self._sample_rate)

        self._neg_mean = self._parse_vector(self._manifest.get("neg_mean") or meta.get("neg_mean"))
        self._inv_stddev = self._parse_vector(
            self._manifest.get("inv_stddev") or meta.get("inv_stddev")
        )
        self._cache_shapes = self._manifest.get("cache_shapes") or {}

        inputs = list(self._enc_sess.get_inputs())
        outputs = list(self._enc_sess.get_outputs())

        self._ctc_x_input = None
        self._ctc_len_input = None
        self._ctc_cache_inputs = []
        for inp in inputs:
            low = inp.name.lower()
            if _is_cache_name(inp.name):
                self._ctc_cache_inputs.append(inp)
            elif low in _LENGTH_INPUT_NAMES or (
                "int" in (getattr(inp, "type", "") or "").lower() and len(inp.shape or ()) <= 1
            ):
                if self._ctc_len_input is None:
                    self._ctc_len_input = inp
            elif self._ctc_x_input is None:
                self._ctc_x_input = inp
        if self._ctc_x_input is None and inputs:
            self._ctc_x_input = inputs[0]

        feat_dim = self._num_mel_bins * self._lfr_m
        x_shape = getattr(self._ctc_x_input, "shape", ()) or ()
        self._ctc_transpose_dt = (
            len(x_shape) == 3
            and isinstance(x_shape[1], int)
            and x_shape[1] == feat_dim
            and not (isinstance(x_shape[2], int) and x_shape[2] == feat_dim)
        )

        self._ctc_output_names = [out.name for out in outputs]
        self._ctc_logits_idx = 0
        for idx, out in enumerate(outputs):
            if out.name.lower() in _LOGITS_OUTPUT_NAMES:
                self._ctc_logits_idx = idx
                break

        cache_out_candidates = [
            out.name
            for idx, out in enumerate(outputs)
            if idx != self._ctc_logits_idx and out.name.lower() not in _LENGTH_INPUT_NAMES
        ]
        self._ctc_cache_out_to_in = _match_cache_output_to_input(
            [inp.name for inp in self._ctc_cache_inputs],
            cache_out_candidates,
        )
        log.info(
            "Streaming CTC ONNX 已加载 (%s, chunk_frames=%d, caches=%d)",
            enc_path.name,
            self._chunk_frames,
            len(self._ctc_cache_inputs),
        )

    @staticmethod
    def _parse_vector(raw) -> np.ndarray | None:
        if raw is None:
            return None
        if isinstance(raw, str):
            vals = [float(v) for v in raw.split(",") if v.strip()]
            return np.array(vals, dtype=np.float32) if vals else None
        if isinstance(raw, (list, tuple)) and raw:
            return np.array([float(v) for v in raw], dtype=np.float32)
        return None

    def _new_ctc_caches(self) -> dict[str, np.ndarray]:
        caches: dict[str, np.ndarray] = {}
        for inp in self._ctc_cache_inputs:
            override = self._cache_shapes.get(inp.name)
            caches[inp.name] = _init_cache_tensor(inp, shape_override=override)
        return caches

    def _apply_chunk_lfr(self, feats: np.ndarray, state: _CtcStreamState) -> np.ndarray:
        if self._lfr_m <= 1 and self._lfr_n <= 1:
            return feats
        lfr_m, lfr_n = self._lfr_m, self._lfr_n
        if not state.lfr_left_padded and len(feats) > 0:
            left_pad = np.repeat(feats[:1], (lfr_m - 1) // 2, axis=0)
            feats = np.vstack([left_pad, feats])
            state.lfr_left_padded = True
        t, d = feats.shape
        t_lfr = max(1, int(math.ceil(t / lfr_n)))
        out = np.empty((t_lfr, d * lfr_m), dtype=np.float32)
        for i in range(t_lfr):
            start = i * lfr_n
            if start + lfr_m <= t:
                out[i] = feats[start : start + lfr_m].reshape(-1)
            else:
                piece = feats[start:]
                pad = np.repeat(feats[-1:], lfr_m - len(piece), axis=0)
                out[i] = np.vstack([piece, pad]).reshape(-1)
        return out

    def _run_ctc_chunk(self, feats: np.ndarray, state: _CtcStreamState) -> np.ndarray:
        x_2d = self._apply_chunk_lfr(feats, state)
        if self._neg_mean is not None and self._neg_mean.shape[0] == x_2d.shape[1]:
            x_2d = x_2d + self._neg_mean[None, :]
        if self._inv_stddev is not None and self._inv_stddev.shape[0] == x_2d.shape[1]:
            x_2d = x_2d * self._inv_stddev[None, :]

        x_dtype = _ort_type_to_numpy(getattr(self._ctc_x_input, "type", "tensor(float)"))
        x_3d = x_2d[None, :, :].astype(x_dtype)
        if self._ctc_transpose_dt:
            x_3d = np.transpose(x_3d, (0, 2, 1))

        feed: dict[str, np.ndarray] = {self._ctc_x_input.name: x_3d}
        if self._ctc_len_input is not None:
            len_dtype = _ort_type_to_numpy(getattr(self._ctc_len_input, "type", "tensor(int64)"))
            feed[self._ctc_len_input.name] = np.array([x_2d.shape[0]], dtype=len_dtype)
        feed.update(state.caches)

        outputs = self._enc_sess.run(self._ctc_output_names, feed)
        raw_logits = np.asarray(outputs[self._ctc_logits_idx], dtype=np.float32)
        if raw_logits.ndim == 3:
            raw_logits = raw_logits[0]

        for out_name, out_val in zip(self._ctc_output_names, outputs, strict=False):
            in_name = self._ctc_cache_out_to_in.get(out_name)
            if in_name is not None:
                state.caches[in_name] = np.asarray(out_val)

        state.chunks_processed += 1
        return apply_ctc_logit_bias(
            raw_logits,
            self._hotword_bias_ids,
            self._hotword_bias,
            blank_id=self._blank_id,
        )

    def _ctc_greedy_step(
        self,
        logits: np.ndarray,
        prev_token: int,
    ) -> tuple[list[int], int]:
        emitted: list[int] = []
        if logits.ndim != 2 or logits.shape[0] == 0:
            return emitted, prev_token
        ids = np.argmax(logits, axis=-1).tolist()
        for tid in ids:
            if tid != prev_token and tid != self._blank_id:
                emitted.append(tid)
            prev_token = tid
        return emitted, prev_token

    def stream_start(self, language: str | None = None) -> str:
        """Allocate a fresh streaming utterance state with zeroed ONNX encoder caches."""
        if not self.supports_chunk_streaming:
            raise RuntimeError(f"架构 {self.architecture} 不支持分块流式会话")
        stream_id = f"s-{next(self._stream_counter)}"
        lang = (language or self._default_language or "").strip()
        self._streams[stream_id] = _CtcStreamState(
            language=lang,
            fbank_buffer=np.empty((0, self._num_mel_bins), dtype=np.float32),
            caches=self._new_ctc_caches(),
        )
        return stream_id

    def stream_chunk(
        self,
        stream_id: str,
        pcm_chunk: np.ndarray,
        is_final: bool = False,
    ) -> tuple[str, str, str]:
        """Feed one incremental float32 @16kHz chunk; returns ``(lang, committed, unstable)``."""
        if not self.supports_chunk_streaming:
            raise RuntimeError(f"架构 {self.architecture} 不支持分块流式会话")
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

            new_frames: list[np.ndarray] = []
            if wav.size >= self._frame_len:
                n_frames = 1 + (wav.size - self._frame_len) // self._frame_shift
                used = (n_frames - 1) * self._frame_shift + self._frame_len
                fb = kaldi_fbank(
                    wav[:used],
                    sample_rate=self._sample_rate,
                    num_mel_bins=self._num_mel_bins,
                    scale_to_int16=self._scale_to_int16,
                    mel_banks=self._mel_banks,
                )
                new_frames.append(fb)
                state.audio_residual = wav[n_frames * self._frame_shift :]
            else:
                state.audio_residual = wav

            if (
                is_final
                and state.audio_residual.size > 0
                and state.fbank_buffer.shape[0] == 0
                and not new_frames
                and state.chunks_processed == 0
            ):
                tail_fb = kaldi_fbank(
                    state.audio_residual,
                    sample_rate=self._sample_rate,
                    num_mel_bins=self._num_mel_bins,
                    scale_to_int16=self._scale_to_int16,
                    mel_banks=self._mel_banks,
                )
                new_frames.append(tail_fb)
                state.audio_residual = np.empty(0, dtype=np.float32)

            if new_frames:
                stacked = np.vstack(new_frames)
                state.fbank_buffer = (
                    np.vstack([state.fbank_buffer, stacked])
                    if state.fbank_buffer.shape[0] > 0
                    else stacked
                )

            need = self._chunk_frames + self._right_context
            while state.fbank_buffer.shape[0] >= need:
                window = state.fbank_buffer[:need]
                if self._right_context > 0:
                    remaining_after = state.fbank_buffer.shape[0] - self._chunk_frames
                    is_last_window = is_final and remaining_after <= self._right_context
                    logits = self._run_ctc_chunk(window, state)
                    if not is_last_window and logits.shape[0] > 1:
                        state.fbank_buffer = state.fbank_buffer[self._chunk_frames :]
                        ratio = self._chunk_frames / float(need)
                        core_t = max(
                            1, min(logits.shape[0] - 1, int(round(logits.shape[0] * ratio)))
                        )
                        committed_new, state.prev_token_id = self._ctc_greedy_step(
                            logits[:core_t], state.prev_token_id
                        )
                        state.committed_tokens.extend(committed_new)
                        unstable_new, _ = self._ctc_greedy_step(
                            logits[core_t:], state.prev_token_id
                        )
                        state.unstable_tokens = unstable_new
                    else:
                        if is_last_window:
                            state.fbank_buffer = state.fbank_buffer[0:0]
                        else:
                            state.fbank_buffer = state.fbank_buffer[self._chunk_frames :]
                        committed_new, state.prev_token_id = self._ctc_greedy_step(
                            logits, state.prev_token_id
                        )
                        state.committed_tokens.extend(committed_new)
                        state.unstable_tokens = []
                else:
                    logits = self._run_ctc_chunk(window, state)
                    state.fbank_buffer = state.fbank_buffer[self._chunk_frames :]
                    committed_new, state.prev_token_id = self._ctc_greedy_step(
                        logits, state.prev_token_id
                    )
                    state.committed_tokens.extend(committed_new)
                    state.unstable_tokens = []

            if is_final and state.fbank_buffer.shape[0] > 0:
                rem = state.fbank_buffer
                state.fbank_buffer = np.empty((0, self._num_mel_bins), dtype=np.float32)
                logits = self._run_ctc_chunk(rem, state)
                committed_new, state.prev_token_id = self._ctc_greedy_step(
                    logits, state.prev_token_id
                )
                state.committed_tokens.extend(committed_new)
                state.unstable_tokens = []
            elif is_final:
                state.unstable_tokens = []

            committed_text = _decode_pieces(
                state.committed_tokens, self._tokens, self._special_ids
            )
            unstable_text = _decode_pieces(
                state.unstable_tokens, self._tokens, self._special_ids
            )
            if self._hotword_replacements:
                if committed_text:
                    committed_text = apply_hotword_replacements(
                        committed_text, self._hotword_replacements
                    )
                if unstable_text:
                    unstable_text = apply_hotword_replacements(
                        unstable_text, self._hotword_replacements
                    )

            return state.language, committed_text, unstable_text
        finally:
            if is_final:
                self._streams.pop(stream_id, None)

    def stream_reset(self, stream_id: str | None = None) -> None:
        if stream_id is None:
            self._streams.clear()
        else:
            self._streams.pop(stream_id, None)

    # ------------------------------------------------------------------
    # Architecture 2: moonshine (Variable-length encoder + KV-cache decoder)
    # ------------------------------------------------------------------

    def _init_moonshine(self) -> None:
        enc_path = _find_first_file(
            self._dir,
            [
                str(self._manifest.get("encoder") or ""),
                "encoder_model_quantized.onnx",
                "encoder_model.int8.onnx",
                "encoder_model.onnx",
                "encode.onnx",
                "onnx/encoder_model_quantized.onnx",
                "onnx/encoder_model.int8.onnx",
                "onnx/encoder_model.onnx",
            ],
        )
        dec_path = _find_first_file(
            self._dir,
            [
                str(self._manifest.get("decoder") or ""),
                "decoder_model_merged_quantized.onnx",
                "decoder_model_merged.int8.onnx",
                "decoder_model_merged.onnx",
                "decoder_model_quantized.onnx",
                "decoder_model.int8.onnx",
                "decoder_model.onnx",
                "decode.onnx",
                "onnx/decoder_model_merged_quantized.onnx",
                "onnx/decoder_model_merged.int8.onnx",
                "onnx/decoder_model_merged.onnx",
                "onnx/decoder_model_quantized.onnx",
                "onnx/decoder_model.onnx",
            ],
        )
        if enc_path is None:
            raise FileNotFoundError(f"Moonshine 编码器 ONNX 缺失：{self._dir}")
        if dec_path is None:
            raise FileNotFoundError(f"Moonshine 解码器 ONNX 缺失：{self._dir}")

        self._enc_sess = self._make_session(enc_path)
        self._dec_sess = self._make_session(dec_path)

        self._bos_id = int(
            self._manifest.get(
                "bos_token_id",
                self._config.get(
                    "decoder_start_token_id",
                    self._config.get("bos_token_id", 1),
                ),
            )
        )
        self._eos_id = int(
            self._manifest.get("eos_token_id", self._config.get("eos_token_id", 2))
        )
        self._max_new_tokens = max(
            1, int(self._manifest.get("max_new_tokens", self._config.get("max_length", 128)))
        )
        self._max_tokens_per_second = float(
            self._manifest.get("max_tokens_per_second", 12.0)
        )
        self._special_ids.update({self._bos_id, self._eos_id})

        enc_inputs = list(self._enc_sess.get_inputs())
        self._ms_enc_audio_input = enc_inputs[0]
        self._ms_enc_mask_input = next(
            (i for i in enc_inputs[1:] if "mask" in i.name.lower()), None
        )

        dec_inputs = list(self._dec_sess.get_inputs())
        dec_outputs = list(self._dec_sess.get_outputs())
        self._ms_dec_ids_input = next(
            (i for i in dec_inputs if "input_id" in i.name.lower() or "token" in i.name.lower()),
            dec_inputs[0],
        )
        self._ms_dec_enc_input = next(
            (
                i
                for i in dec_inputs
                if i is not self._ms_dec_ids_input
                and any(k in i.name.lower() for k in ("encoder_hidden", "encoder_out", "context"))
            ),
            None,
        )
        if self._ms_dec_enc_input is None:
            self._ms_dec_enc_input = next(
                (
                    i
                    for i in dec_inputs
                    if i is not self._ms_dec_ids_input
                    and not _is_cache_name(i.name)
                    and "use_cache" not in i.name.lower()
                    and "mask" not in i.name.lower()
                ),
                None,
            )
        self._ms_use_cache_input = next(
            (i for i in dec_inputs if "use_cache" in i.name.lower()), None
        )
        self._ms_dec_enc_mask_input = next(
            (i for i in dec_inputs if "encoder_attention_mask" in i.name.lower()), None
        )
        self._ms_kv_inputs = [i for i in dec_inputs if _is_cache_name(i.name)]

        self._ms_dec_output_names = [o.name for o in dec_outputs]
        self._ms_logits_idx = 0
        for idx, out in enumerate(dec_outputs):
            if "logit" in out.name.lower():
                self._ms_logits_idx = idx
                break
        kv_out_candidates = [
            o.name for idx, o in enumerate(dec_outputs) if idx != self._ms_logits_idx
        ]
        self._ms_kv_out_to_in = _match_cache_output_to_input(
            [i.name for i in self._ms_kv_inputs],
            kv_out_candidates,
        )
        log.info(
            "Moonshine ONNX 已加载 (%s + %s, kv_caches=%d)",
            enc_path.name,
            dec_path.name,
            len(self._ms_kv_inputs),
        )

    def _transcribe_moonshine(
        self,
        audio: np.ndarray,
        language: str | None = None,
    ) -> tuple[str, str]:
        wav = np.nan_to_num(
            np.asarray(audio, dtype=np.float32).reshape(-1),
            nan=0.0,
            posinf=1.0,
            neginf=-1.0,
        )
        out_lang = (language or self._default_language or "en").strip()
        if wav.size < 400:
            return out_lang, ""

        enc_dtype = _ort_type_to_numpy(getattr(self._ms_enc_audio_input, "type", "tensor(float)"))
        enc_feed: dict[str, np.ndarray] = {
            self._ms_enc_audio_input.name: wav[None, :].astype(enc_dtype)
        }
        if self._ms_enc_mask_input is not None:
            mask_dtype = _ort_type_to_numpy(
                getattr(self._ms_enc_mask_input, "type", "tensor(int64)")
            )
            enc_feed[self._ms_enc_mask_input.name] = np.ones((1, wav.size), dtype=mask_dtype)

        enc_hidden = np.asarray(self._enc_sess.run(None, enc_feed)[0])
        duration_s = wav.size / float(SAMPLE_RATE)
        max_steps = min(
            self._max_new_tokens,
            max(8, int(math.ceil(duration_s * self._max_tokens_per_second))),
        )

        use_kv = bool(self._ms_kv_inputs)
        kv_state: dict[str, np.ndarray] = {
            inp.name: _init_cache_tensor(inp, dynamic_seq_zero=True)
            for inp in self._ms_kv_inputs
        }
        ids_dtype = _ort_type_to_numpy(getattr(self._ms_dec_ids_input, "type", "tensor(int64)"))
        generated: list[int] = [self._bos_id]
        repeat_run = 0
        last_tok = self._bos_id

        for step in range(max_steps):
            if use_kv:
                step_ids = np.array([[generated[-1]]], dtype=ids_dtype)
            else:
                step_ids = np.array([generated], dtype=ids_dtype)
            dec_feed: dict[str, np.ndarray] = {self._ms_dec_ids_input.name: step_ids}
            if self._ms_dec_enc_input is not None:
                dec_feed[self._ms_dec_enc_input.name] = enc_hidden
            if self._ms_dec_enc_mask_input is not None:
                m_dtype = _ort_type_to_numpy(
                    getattr(self._ms_dec_enc_mask_input, "type", "tensor(int64)")
                )
                dec_feed[self._ms_dec_enc_mask_input.name] = np.ones(
                    (1, enc_hidden.shape[1]), dtype=m_dtype
                )
            if self._ms_use_cache_input is not None:
                dec_feed[self._ms_use_cache_input.name] = np.array(
                    [step > 0], dtype=np.bool_
                )
            if use_kv:
                dec_feed.update(kv_state)

            outputs = self._dec_sess.run(self._ms_dec_output_names, dec_feed)
            logits = np.asarray(outputs[self._ms_logits_idx], dtype=np.float32)
            if logits.ndim == 3:
                step_logits = logits[0, -1, :]
            elif logits.ndim == 2:
                step_logits = logits[-1, :]
            else:
                step_logits = logits.reshape(-1)
            next_tok = int(np.argmax(step_logits))

            if use_kv:
                for out_name, out_val in zip(self._ms_dec_output_names, outputs, strict=False):
                    in_name = self._ms_kv_out_to_in.get(out_name)
                    if in_name is None:
                        continue
                    arr = np.asarray(out_val)
                    # Merged decoders reuse encoder cross-attention KV from step 0 and may
                    # emit empty tensors for encoder present slots when use_cache_branch=True.
                    if step > 0 and ".encoder." in in_name and arr.size == 0:
                        continue
                    kv_state[in_name] = arr

            if next_tok == self._eos_id:
                break
            if next_tok == last_tok:
                repeat_run += 1
                if repeat_run >= 6:
                    break
            else:
                repeat_run = 0
                last_tok = next_tok
            generated.append(next_tok)

        text = _decode_pieces(generated[1:], self._tokens, self._special_ids)
        if text and self._hotword_replacements:
            text = apply_hotword_replacements(text, self._hotword_replacements)
        return out_lang, text

    # ------------------------------------------------------------------
    # Standard Engine Contract
    # ------------------------------------------------------------------

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        *,
        draft: bool = False,
    ) -> tuple[str, str]:
        """audio: float32 mono @16kHz. Returns ``(language, text)``."""
        _ = draft
        if self.architecture == "moonshine":
            return self._transcribe_moonshine(audio, language=language)
        if len(audio) < 400:
            return (language or self._default_language or ""), ""
        stream_id = self.stream_start(language=language)
        try:
            lang, committed, unstable = self.stream_chunk(stream_id, audio, is_final=True)
        except Exception:
            self.stream_reset(stream_id)
            raise
        if committed and unstable:
            text = clean_cjk_spacing(f"{committed} {unstable}")
        else:
            text = committed or unstable
        return lang, text
