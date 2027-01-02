"""Pure-ONNX SenseVoice-Small speech recognition engine (ZH / EN / JA / KO / YUE).

Runs directly on ``numpy`` + ``onnxruntime`` without PyTorch, FunASR, or
sherpa-onnx native bindings, and encodes variable-length audio without
Whisper's 30-second padding tax (~30-70 ms on CPU for typical utterances).
"""
from __future__ import annotations

import logging
import math
import re
from pathlib import Path

import numpy as np
import onnxruntime as ort

from ..accel import create_onnx_session, default_onnx_threads

log = logging.getLogger("livetrans_stt.engines.sensevoice")

SAMPLE_RATE = 16000
SUPPORTED_LANGUAGES = frozenset({"auto", "zh", "en", "ja", "ko", "yue"})

_SPECIAL_TAG_RE = re.compile(r"<\|([^|]+)\|>")
# SentencePiece encodes token boundaries with U+2581; replacing it with a space
# breaks Hanzi/Kana runs unless adjacent spaces are collapsed back.
# Korean Hangul (\uac00-\ud7af) uses genuine word spaces (띄어쓰기), so keep them!
_CJK_NO_SPACE_CLASS = r"\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_WORD_CLASS = _CJK_NO_SPACE_CLASS + r"\uac00-\ud7af"
_CJK_SPACE_RE = re.compile(rf"(?<=[{_CJK_NO_SPACE_CLASS}])\s+(?=[{_CJK_NO_SPACE_CLASS}])")
_CJK_PUNCT_BEFORE_RE = re.compile(r"\s+([。、！？，．：；）】》」』])")
_CJK_PUNCT_AFTER_RE = re.compile(r"([，。！？；：、．（【《「『])\s+")
_CJK_BRACKET_ADJ_RE = re.compile(
    rf"(?<=[{_CJK_NO_SPACE_CLASS}）】》」』])\s+(?=[{_CJK_NO_SPACE_CLASS}（【《「『])"
)
_HAS_WORD_RE = re.compile(rf"[A-Za-z0-9{_CJK_WORD_CLASS}]")
_HAS_CJK_RE = re.compile(rf"[{_CJK_WORD_CLASS}]")
_HOTWORD_SPLIT_RE = re.compile(r"[,，;；]+")
_HOTWORD_RULE_RE = re.compile(r"\s*(?:=>|->|=)\s*")
_ASCII_ALNUM_RE = re.compile(r"[A-Za-z0-9]")

_LANG_TAGS = frozenset({"zh", "en", "ja", "ko", "yue", "nospeech"})
_EVENT_TAGS = frozenset({
    "BGM", "Speech", "Applause", "Laughter", "Cry",
    "Sneeze", "Breath", "Cough", "Event_UNK",
})
_NON_SPEECH_EVENTS = frozenset({"BGM", "Applause", "Laughter"})


def _hz_to_mel(hz: float) -> float:
    return 1127.0 * math.log(1.0 + hz / 700.0)


def _kaldi_mel_banks(
    num_bins: int = 80,
    n_fft: int = 512,
    sample_rate: int = SAMPLE_RATE,
    low_freq: float = 20.0,
    high_freq: float = 8000.0,
) -> np.ndarray:
    """Kaldi triangular mel filterbank matrix ``[num_bins, n_fft // 2 + 1]``."""
    nyquist = 0.5 * sample_rate
    if high_freq <= 0.0:
        high_freq = nyquist + high_freq
    fft_bin_width = sample_rate / n_fft
    mel_low = _hz_to_mel(low_freq)
    mel_high = _hz_to_mel(high_freq)
    mel_delta = (mel_high - mel_low) / (num_bins + 1)

    num_fft_bins = n_fft // 2 + 1
    bins = np.zeros((num_bins, num_fft_bins), dtype=np.float32)
    freqs = np.arange(num_fft_bins, dtype=np.float64) * fft_bin_width
    mels = 1127.0 * np.log(1.0 + freqs / 700.0)
    for b in range(num_bins):
        left = mel_low + b * mel_delta
        center = mel_low + (b + 1) * mel_delta
        right = mel_low + (b + 2) * mel_delta
        up = (mels - left) / (center - left)
        down = (right - mels) / (right - center)
        bins[b] = np.maximum(0.0, np.minimum(up, down)).astype(np.float32)
    return bins


def kaldi_fbank(
    audio: np.ndarray,
    *,
    sample_rate: int = SAMPLE_RATE,
    num_mel_bins: int = 80,
    frame_length_ms: float = 25.0,
    frame_shift_ms: float = 10.0,
    preemph: float = 0.97,
    scale_to_int16: bool = True,
    mel_banks: np.ndarray | None = None,
) -> np.ndarray:
    """Kaldi-compatible 80-dim log-Mel filterbank (Hamming window, snip_edges=True)."""
    wav = np.nan_to_num(
        np.asarray(audio, dtype=np.float32).reshape(-1),
        nan=0.0,
        posinf=1.0,
        neginf=-1.0,
    )
    if scale_to_int16:
        wav = wav * 32768.0
    frame_len = int(round(sample_rate * frame_length_ms / 1000.0))
    frame_shift = int(round(sample_rate * frame_shift_ms / 1000.0))
    if len(wav) < frame_len:
        wav = np.pad(wav, (0, frame_len - len(wav)))
    n_frames = 1 + (len(wav) - frame_len) // frame_shift
    stride = wav.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        wav, shape=(n_frames, frame_len), strides=(frame_shift * stride, stride)
    ).copy()
    frames -= frames.mean(axis=1, keepdims=True)
    if preemph > 0.0:
        prev = np.concatenate([frames[:, :1], frames[:, :-1]], axis=1)
        frames = frames - preemph * prev
    idx = np.arange(frame_len, dtype=np.float32)
    window = 0.54 - 0.46 * np.cos(2.0 * np.pi * idx / (frame_len - 1))
    frames *= window[None, :]
    n_fft = 1 << (frame_len - 1).bit_length()
    spec = np.fft.rfft(frames, n=n_fft, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    if mel_banks is None:
        mel_banks = _kaldi_mel_banks(num_mel_bins, n_fft, sample_rate)
    mel_energies = np.maximum(power @ mel_banks.T, np.finfo(np.float32).eps)
    return np.log(mel_energies)


class _FbankCache:
    """Per-utterance incremental Kaldi Fbank cache for growing draft prefixes."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_length_ms: float = 25.0,
        frame_shift_ms: float = 10.0,
    ) -> None:
        self._sample_rate = sample_rate
        self._frame_length_ms = frame_length_ms
        self._frame_shift_ms = frame_shift_ms
        self._frame_len = int(round(sample_rate * frame_length_ms / 1000.0))
        self._frame_shift = int(round(sample_rate * frame_shift_ms / 1000.0))
        self.hits = 0
        self.misses = 0
        self._fbank: np.ndarray | None = None
        self._used_len = 0
        self._scale_to_int16 = True
        self._head_bytes = b""
        self._mid_bytes = b""
        self._tail_bytes = b""
        self._sum = 0.0
        self._sq_sum = 0.0

    def reset(self) -> None:
        self._fbank = None
        self._used_len = 0
        self._head_bytes = b""
        self._mid_bytes = b""
        self._tail_bytes = b""
        self._sum = 0.0
        self._sq_sum = 0.0

    @staticmethod
    def _fingerprint(wav: np.ndarray, used_len: int) -> tuple[bytes, bytes, bytes, float, float]:
        win = min(16, used_len)
        mid = max(0, (used_len - win) // 2)
        head = wav[:win].tobytes()
        middle = wav[mid : mid + win].tobytes()
        tail = wav[used_len - win : used_len].tobytes()
        sampled = wav[:used_len:32]
        s = float(np.sum(sampled, dtype=np.float64))
        sq = float(np.sum(sampled * sampled, dtype=np.float64))
        return head, middle, tail, s, sq

    def _matches(self, wav: np.ndarray) -> bool:
        if self._fbank is None or self._used_len <= 0 or len(wav) < self._used_len:
            return False
        return self._fingerprint(wav, self._used_len) == (
            self._head_bytes,
            self._mid_bytes,
            self._tail_bytes,
            self._sum,
            self._sq_sum,
        )

    def _store(self, wav: np.ndarray, fbank: np.ndarray, scale_to_int16: bool) -> None:
        used_len = (fbank.shape[0] - 1) * self._frame_shift + self._frame_len
        self._fbank = fbank
        self._used_len = used_len
        self._scale_to_int16 = scale_to_int16
        (
            self._head_bytes,
            self._mid_bytes,
            self._tail_bytes,
            self._sum,
            self._sq_sum,
        ) = self._fingerprint(wav, used_len)

    def compute(
        self,
        audio: np.ndarray,
        *,
        scale_to_int16: bool = True,
        mel_banks: np.ndarray | None = None,
    ) -> np.ndarray:
        wav = np.nan_to_num(
            np.asarray(audio, dtype=np.float32).reshape(-1),
            nan=0.0,
            posinf=1.0,
            neginf=-1.0,
        )
        if len(wav) < self._frame_len:
            self.reset()
            self.misses += 1
            return kaldi_fbank(
                wav,
                sample_rate=self._sample_rate,
                frame_length_ms=self._frame_length_ms,
                frame_shift_ms=self._frame_shift_ms,
                scale_to_int16=scale_to_int16,
                mel_banks=mel_banks,
            )

        if self._scale_to_int16 == scale_to_int16 and self._matches(wav):
            self.hits += 1
            assert self._fbank is not None
            n_cached = self._fbank.shape[0]
            n_total = 1 + (len(wav) - self._frame_len) // self._frame_shift
            if n_total <= n_cached:
                return self._fbank
            tail_wav = wav[n_cached * self._frame_shift :]
            tail_fbank = kaldi_fbank(
                tail_wav,
                sample_rate=self._sample_rate,
                frame_length_ms=self._frame_length_ms,
                frame_shift_ms=self._frame_shift_ms,
                scale_to_int16=scale_to_int16,
                mel_banks=mel_banks,
            )
            full_fbank = np.vstack([self._fbank, tail_fbank])
            self._store(wav, full_fbank, scale_to_int16)
            return full_fbank

        self.misses += 1
        full_fbank = kaldi_fbank(
            wav,
            sample_rate=self._sample_rate,
            frame_length_ms=self._frame_length_ms,
            frame_shift_ms=self._frame_shift_ms,
            scale_to_int16=scale_to_int16,
            mel_banks=mel_banks,
        )
        self._store(wav, full_fbank, scale_to_int16)
        return full_fbank


def parse_hotword_rules(raw: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Parse comma/newline-separated hotword terms and ``wrong => right`` correction rules."""
    if not raw or not raw.strip():
        return [], []
    terms: list[str] = []
    seen_terms: set[str] = set()
    replacements: list[tuple[str, str]] = []
    seen_rules: set[tuple[str, str]] = set()

    def add_term(term: str) -> None:
        cleaned = term.strip()
        if cleaned and cleaned not in seen_terms:
            seen_terms.add(cleaned)
            terms.append(cleaned)

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        for item in _HOTWORD_SPLIT_RE.split(line):
            entry = item.strip()
            if not entry:
                continue
            parts = _HOTWORD_RULE_RE.split(entry, maxsplit=1)
            if len(parts) == 2:
                wrong, right = parts[0].strip(), parts[1].strip()
                if wrong and right:
                    pair = (wrong, right)
                    if pair not in seen_rules:
                        seen_rules.add(pair)
                        replacements.append(pair)
                    add_term(right)
            else:
                add_term(entry)
    return terms, replacements


def build_hotword_token_ids(
    terms: list[str],
    tokens: dict[int, str],
    *,
    blank_id: int = 0,
) -> np.ndarray:
    """Map hotword terms to candidate CTC token IDs without biasing blanks or 1-char ASCII."""
    if not terms or not tokens:
        return np.empty(0, dtype=np.int64)

    piece_to_ids: dict[str, list[int]] = {}
    max_piece_len = 0
    for tid, raw_piece in tokens.items():
        if tid == blank_id or tid < 0:
            continue
        if raw_piece.startswith("<") and raw_piece.endswith(">"):
            continue
        piece = raw_piece.replace("\u2581", "").replace("\u0120", "").strip()
        if not piece or not _HAS_WORD_RE.search(piece):
            continue
        if len(piece) <= 1 and piece.isascii():
            continue
        key = piece.lower() if not _HAS_CJK_RE.search(piece) else piece
        piece_to_ids.setdefault(key, []).append(int(tid))
        if len(key) > max_piece_len:
            max_piece_len = len(key)

    if not piece_to_ids:
        return np.empty(0, dtype=np.int64)

    selected: set[int] = set()
    for term in terms:
        for word in term.split():
            if not word:
                continue
            n = len(word)
            pos = 0
            while pos < n:
                matched_len = 0
                upper = min(n, pos + max_piece_len)
                for end in range(upper, pos, -1):
                    sub = word[pos:end]
                    key = sub.lower() if not _HAS_CJK_RE.search(sub) else sub
                    ids = piece_to_ids.get(key)
                    if ids is not None:
                        selected.update(ids)
                        matched_len = end - pos
                        break
                if matched_len > 0:
                    pos += matched_len
                else:
                    pos += 1
            # Also include individual CJK characters so character-piece CTC outputs benefit.
            for ch in word:
                if _HAS_CJK_RE.match(ch):
                    ids = piece_to_ids.get(ch)
                    if ids is not None:
                        selected.update(ids)

    if not selected:
        return np.empty(0, dtype=np.int64)
    return np.array(sorted(selected), dtype=np.int64)


def apply_ctc_logit_bias(
    text_logits: np.ndarray,
    bias_ids: np.ndarray | list[int] | None,
    bias_weight: float,
    *,
    blank_id: int = 0,
    bias_margin: float = 3.0,
) -> np.ndarray:
    """Gently boost competitive hotword logits on non-blank frames only.

    Blank/silence frames (where ``blank_id`` already wins) are never modified,
    preventing hotword hallucinations on silence.
    """
    if (
        bias_ids is None
        or bias_weight <= 0.0
        or text_logits.ndim != 2
        or text_logits.shape[0] == 0
        or text_logits.shape[1] <= 1
    ):
        return text_logits

    ids_arr = np.asarray(bias_ids, dtype=np.intp).reshape(-1)
    vocab = text_logits.shape[1]
    ids_arr = ids_arr[(ids_arr >= 0) & (ids_arr < vocab) & (ids_arr != blank_id)]
    if ids_arr.size == 0:
        return text_logits

    out = np.array(text_logits, dtype=np.float32, copy=True)
    blank_scores = out[:, blank_id]
    if blank_id == 0:
        non_blank_max = np.max(out[:, 1:], axis=-1)
    else:
        mask = np.ones(vocab, dtype=bool)
        mask[blank_id] = False
        non_blank_max = np.max(out[:, mask], axis=-1)

    active = non_blank_max >= blank_scores
    if not np.any(active):
        return out

    cand = out[active][:, ids_arr]
    peaks = non_blank_max[active, None]
    competitive = cand >= (peaks - np.float32(bias_margin))
    cand = np.where(competitive, cand + np.float32(bias_weight), cand)
    out[np.ix_(active, ids_arr)] = cand
    return out


def apply_hotword_replacements(text: str, rules: list[tuple[str, str]]) -> str:
    """Apply deterministic ``wrong => right`` post-ASR corrections."""
    if not text or not rules:
        return text
    result = text
    for wrong, right in sorted(rules, key=lambda pair: len(pair[0]), reverse=True):
        if _HAS_CJK_RE.search(wrong):
            result = result.replace(wrong, right)
        else:
            prefix = r"(?<![A-Za-z0-9])" if _ASCII_ALNUM_RE.match(wrong[0]) else ""
            suffix = r"(?![A-Za-z0-9])" if _ASCII_ALNUM_RE.match(wrong[-1]) else ""
            pattern = re.compile(f"{prefix}{re.escape(wrong)}{suffix}", re.IGNORECASE)
            result = pattern.sub(lambda _m, repl=right: repl, result)
    return result


def apply_lfr(feats: np.ndarray, lfr_m: int = 7, lfr_n: int = 6) -> np.ndarray:
    """Low-Frame-Rate frame stacking matching FunASR / sherpa-onnx SenseVoice."""
    t, d = feats.shape
    t_lfr = int(math.ceil(t / lfr_n))
    left_pad = np.repeat(feats[:1], (lfr_m - 1) // 2, axis=0)
    feats = np.vstack([left_pad, feats])
    t_padded = feats.shape[0]
    out = np.empty((t_lfr, d * lfr_m), dtype=np.float32)
    for i in range(t_lfr):
        start = i * lfr_n
        if start + lfr_m <= t_padded:
            out[i] = feats[start : start + lfr_m].reshape(-1)
        else:
            chunk = feats[start:]
            pad = np.repeat(feats[-1:], lfr_m - len(chunk), axis=0)
            out[i] = np.vstack([chunk, pad]).reshape(-1)
    return out


def clean_cjk_spacing(text: str) -> str:
    """Collapse spurious SentencePiece spaces in Hanzi/Kana while keeping Korean/Latin spaces."""
    text = _CJK_SPACE_RE.sub("", text)
    text = _CJK_PUNCT_BEFORE_RE.sub(r"\1", text)
    text = _CJK_PUNCT_AFTER_RE.sub(r"\1", text)
    text = _CJK_BRACKET_ADJ_RE.sub("", text)
    return " ".join(text.split())


def decode_sensevoice_logits(
    logits: np.ndarray,
    tokens: dict[int, str],
    *,
    bias_ids: np.ndarray | list[int] | None = None,
    bias_weight: float = 0.0,
    bias_margin: float = 3.0,
) -> tuple[str, str, str, float]:
    """Decode SenseVoice ``[T+4, vocab]`` logits separating 4 query slots from CTC text frames."""
    query_logits = logits[:4]
    text_logits = apply_ctc_logit_bias(
        logits[4:],
        bias_ids,
        bias_weight,
        blank_id=0,
        bias_margin=bias_margin,
    )
    query_ids = np.argmax(query_logits, axis=-1).tolist() if len(query_logits) else []
    text_ids = np.argmax(text_logits, axis=-1).tolist() if len(text_logits) else []

    det_lang = ""
    event = ""
    query_raw = "".join(tokens.get(i, "") for i in query_ids if i != 0)
    for tag in _SPECIAL_TAG_RE.findall(query_raw):
        if tag in _LANG_TAGS:
            det_lang = tag
        elif tag in _EVENT_TAGS:
            event = tag

    collapsed_text_ids: list[int] = []
    text_confs: list[float] = []
    prev = -1
    for offset, token_id in enumerate(text_ids):
        if token_id != prev and token_id != 0:
            collapsed_text_ids.append(token_id)
            text_confs.append(_token_confidence(text_logits[offset], token_id))
        prev = token_id

    raw_text = "".join(tokens.get(i, "") for i in collapsed_text_ids).replace("\u2581", " ").strip()
    for tag in _SPECIAL_TAG_RE.findall(raw_text):
        if not det_lang and tag in _LANG_TAGS:
            det_lang = tag
        elif not event and tag in _EVENT_TAGS:
            event = tag

    text = clean_cjk_spacing(_SPECIAL_TAG_RE.sub("", raw_text))
    mean_conf = sum(text_confs) / len(text_confs) if text_confs else 0.0
    return det_lang, event, text, mean_conf


def _token_confidence(logits_row: np.ndarray, token_id: int) -> float:
    """Peak softmax probability of ``token_id`` on one CTC time step."""
    max_val = float(np.max(logits_row))
    if not math.isfinite(max_val):
        return 0.0
    shifted = logits_row - max_val
    # Stable softmax without allocating an unnecessary float64 copy.
    exp_sum = float(np.sum(np.exp(shifted, dtype=np.float32)))
    if not math.isfinite(exp_sum) or exp_sum <= 0.0:
        return 0.0
    return float(math.exp(float(logits_row[token_id]) - max_val) / exp_sum)


def filter_sensevoice_output(
    text: str,
    det_lang: str,
    event: str,
    mean_conf: float,
) -> str:
    """Suppress native non-speech / BGM hallucination stubs."""
    if det_lang == "nospeech" or not math.isfinite(mean_conf):
        return ""
    if not text or not _HAS_WORD_RE.search(text):
        return ""
    stripped = re.sub(r"[\s.,!?;:。，！？；：'\"`~…·-]+", "", text)
    if not stripped:
        return ""
    # Native BGM / applause / laughter event tag with uncertain or short low-confidence stub.
    if event in _NON_SPEECH_EVENTS and (
        mean_conf < 0.55 or (len(stripped) <= 3 and mean_conf < 0.85)
    ):
        return ""
    # Single-character / 2-character noise clicks ("I.", "그.") with low confidence.
    if len(stripped) <= 2 and mean_conf < 0.52:
        return ""
    if mean_conf < 0.28:
        return ""
    return text


class SenseVoiceEngine:
    """Pure-ONNX SenseVoice-Small inference engine for the model worker."""

    supports_live_draft = True
    reusable_draft = True

    def __init__(
        self,
        model_dir: Path,
        model_name: str = "sensevoice-small",
        *,
        device: str = "auto",
        num_threads: int | None = None,
        hotwords: str = "",
        hotword_bias: float = 1.5,
    ):
        self._dir = Path(model_dir)
        self.model_name = model_name

        model_path = self._dir / "model.int8.onnx"
        if not model_path.is_file():
            model_path = self._dir / "model.onnx"
        if not model_path.is_file():
            raise FileNotFoundError(f"SenseVoice 模型文件缺失：{model_path}")

        tokens_path = self._dir / "tokens.txt"
        if not tokens_path.is_file():
            raise FileNotFoundError(f"SenseVoice 词表文件缺失：{tokens_path}")

        threads = default_onnx_threads() if num_threads is None else max(1, int(num_threads))
        self._sess, self.device = create_onnx_session(
            model_path,
            device=device,
            intra_threads=threads,
            allow_coreml=False,
            session_cls=ort.InferenceSession,
        )
        meta = self._sess.get_modelmeta().custom_metadata_map
        self._lfr_m = int(meta.get("lfr_window_size", 7))
        self._lfr_n = int(meta.get("lfr_window_shift", 6))
        self._normalize_samples = int(meta.get("normalize_samples", 0))
        self._neg_mean = np.array(
            [float(x) for x in meta["neg_mean"].split(",")], dtype=np.float32
        )
        self._inv_stddev = np.array(
            [float(x) for x in meta["inv_stddev"].split(",")], dtype=np.float32
        )
        self._lang_map = {
            "auto": int(meta.get("lang_auto", 0)),
            "zh": int(meta.get("lang_zh", 3)),
            "en": int(meta.get("lang_en", 4)),
            "yue": int(meta.get("lang_yue", 7)),
            "ja": int(meta.get("lang_ja", 11)),
            "ko": int(meta.get("lang_ko", 12)),
        }
        self._with_itn = int(meta.get("with_itn", 14))
        self._without_itn = int(meta.get("without_itn", 15))
        self._mel_banks = _kaldi_mel_banks(80, 512, SAMPLE_RATE)
        self._fbank_cache = _FbankCache(sample_rate=SAMPLE_RATE)

        self._tokens: dict[int, str] = {}
        for line in tokens_path.read_text(encoding="utf-8").splitlines():
            parts = line.rsplit(" ", 1)
            if len(parts) == 2:
                self._tokens[int(parts[1])] = parts[0]

        self._hotword_terms, self._hotword_replacements = parse_hotword_rules(hotwords)
        self._hotword_bias_ids = build_hotword_token_ids(
            self._hotword_terms, self._tokens, blank_id=0
        )
        self._hotword_bias = float(hotword_bias)

        precision = "int8" if model_path.name == "model.int8.onnx" else "fp32"
        log.info("SenseVoice ONNX 已加载 (%s, %s/%s)", model_path.name, self.device, precision)

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        *,
        draft: bool = False,
    ) -> tuple[str, str]:
        """audio: float32 mono @16kHz. Returns ``(language, text)``."""
        if len(audio) < 400:
            if not draft:
                self._fbank_cache.reset()
            return (language or ""), ""
        fbank = self._fbank_cache.compute(
            audio,
            scale_to_int16=(self._normalize_samples == 0),
            mel_banks=self._mel_banks,
        )
        if not draft:
            self._fbank_cache.reset()
        feats = apply_lfr(fbank, self._lfr_m, self._lfr_n)
        feats = (feats + self._neg_mean[None, :]) * self._inv_stddev[None, :]

        x = feats[None, :, :].astype(np.float32)
        x_len = np.array([feats.shape[0]], dtype=np.int32)
        lang_key = (language or "auto").lower()
        if lang_key not in self._lang_map:
            lang_key = "auto"
        lang_id = np.array([self._lang_map[lang_key]], dtype=np.int32)
        itn_id = np.array([self._with_itn], dtype=np.int32)

        logits = self._sess.run(
            None,
            {"x": x, "x_length": x_len, "language": lang_id, "text_norm": itn_id},
        )[0][0]  # [T+4, vocab_size]

        det_lang, event, text, mean_conf = decode_sensevoice_logits(
            logits,
            self._tokens,
            bias_ids=self._hotword_bias_ids,
            bias_weight=self._hotword_bias,
        )
        filtered = filter_sensevoice_output(text, det_lang, event, mean_conf)
        if filtered and self._hotword_replacements:
            filtered = apply_hotword_replacements(filtered, self._hotword_replacements)
        out_lang = det_lang if (det_lang and det_lang != "nospeech") else (language or "")
        return out_lang, filtered
