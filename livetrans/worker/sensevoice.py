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

log = logging.getLogger("livetrans.worker.sensevoice")

SAMPLE_RATE = 16000
SUPPORTED_LANGUAGES = frozenset({"auto", "zh", "en", "ja", "ko", "yue"})

_SPECIAL_TAG_RE = re.compile(r"<\|([^|]+)\|>")
# SentencePiece encodes token boundaries with U+2581; replacing it with a space
# breaks Hanzi/Kana runs unless adjacent spaces are collapsed back.
# Korean Hangul (\uac00-\ud7af) uses genuine word spaces (띄어쓰기), so keep them!
_CJK_NO_SPACE_CLASS = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_WORD_CLASS = _CJK_NO_SPACE_CLASS + r"\uac00-\ud7af"
_CJK_SPACE_RE = re.compile(rf"(?<=[{_CJK_NO_SPACE_CLASS}])\s+(?=[{_CJK_NO_SPACE_CLASS}])")
_CJK_PUNCT_SPACE_RE = re.compile(r"\s+([。、！？，．：；）】》」』])")
_HAS_WORD_RE = re.compile(rf"[A-Za-z0-9{_CJK_WORD_CLASS}]")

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
    text = _CJK_PUNCT_SPACE_RE.sub(r"\1", text)
    return " ".join(text.split())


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

    def __init__(self, model_dir: Path, model_name: str = "sensevoice-small",
                 *, num_threads: int = 4):
        self._dir = Path(model_dir)
        self.model_name = model_name
        self.device = "cpu"

        model_path = self._dir / "model.int8.onnx"
        if not model_path.is_file():
            model_path = self._dir / "model.onnx"
        if not model_path.is_file():
            raise FileNotFoundError(f"SenseVoice 模型文件缺失：{model_path}")

        tokens_path = self._dir / "tokens.txt"
        if not tokens_path.is_file():
            raise FileNotFoundError(f"SenseVoice 词表文件缺失：{tokens_path}")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(num_threads))
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self._sess = ort.InferenceSession(
            str(model_path), opts, providers=["CPUExecutionProvider"]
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

        self._tokens: dict[int, str] = {}
        for line in tokens_path.read_text(encoding="utf-8").splitlines():
            parts = line.rsplit(" ", 1)
            if len(parts) == 2:
                self._tokens[int(parts[1])] = parts[0]
        precision = "int8" if model_path.name == "model.int8.onnx" else "fp32"
        log.info("SenseVoice ONNX 已加载 (%s, cpu/%s)", model_path.name, precision)

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        *,
        draft: bool = False,
    ) -> tuple[str, str]:
        """audio: float32 mono @16kHz. Returns ``(language, text)``."""
        _ = draft  # SenseVoice is stateless per call; drafts never pollute state.
        if len(audio) < 400:
            return (language or ""), ""
        fbank = kaldi_fbank(
            audio,
            scale_to_int16=(self._normalize_samples == 0),
            mel_banks=self._mel_banks,
        )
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

        ids = np.argmax(logits, axis=-1)
        collapsed_ids: list[int] = []
        text_confs: list[float] = []
        prev = -1
        for step, token_id in enumerate(ids.tolist()):
            if token_id != prev and token_id != 0:
                collapsed_ids.append(token_id)
                # First 4 output frames are query slots (lang/emo/event/itn).
                if step >= 4:
                    text_confs.append(_token_confidence(logits[step], token_id))
            prev = token_id

        pieces = [self._tokens.get(i, "") for i in collapsed_ids]
        raw = "".join(pieces).replace("\u2581", " ").strip()

        det_lang = ""
        event = ""
        for tag in _SPECIAL_TAG_RE.findall(raw):
            if tag in _LANG_TAGS:
                det_lang = tag
            elif tag in _EVENT_TAGS:
                event = tag

        text = clean_cjk_spacing(_SPECIAL_TAG_RE.sub("", raw))
        mean_conf = sum(text_confs) / len(text_confs) if text_confs else 0.0
        filtered = filter_sensevoice_output(text, det_lang, event, mean_conf)
        out_lang = det_lang if (det_lang and det_lang != "nospeech") else (language or "")
        return out_lang, filtered
