"""云端转写后端：OpenAI 兼容 /audio/transcriptions（OpenAI/Groq/SiliconFlow 等）。"""
from __future__ import annotations

import io
import ipaddress
import math
import threading
import wave
from urllib.parse import urlsplit

import httpx
import numpy as np

from ..types import SttEngine, SttResult
from . import AVG_LOGPROB_MIN, COMPRESSION_RATIO_MAX, NO_SPEECH_PROB_MAX

_CLOUD_LANG_NAME_TO_CODE = {
    "arabic": "ar",
    "cantonese": "yue",
    "chinese": "zh",
    "dutch": "nl",
    "english": "en",
    "french": "fr",
    "german": "de",
    "hindi": "hi",
    "indonesian": "id",
    "italian": "it",
    "japanese": "ja",
    "korean": "ko",
    "mandarin": "zh",
    "polish": "pl",
    "portuguese": "pt",
    "russian": "ru",
    "spanish": "es",
    "thai": "th",
    "turkish": "tr",
    "vietnamese": "vi",
}


def _is_loopback(base_url: str) -> bool:
    """Return True for localhost / loopback URLs so proxies do not hijack local ASR endpoints."""
    try:
        host = (urlsplit(str(base_url).strip()).hostname or "").lower()
    except ValueError:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _to_wav_bytes(audio: np.ndarray, rate: int = 16000) -> bytes:
    clean = np.nan_to_num(
        np.asarray(audio, dtype=np.float32).reshape(-1),
        nan=0.0,
        posinf=1.0,
        neginf=-1.0,
    )
    pcm = np.clip(clean, -1.0, 1.0)
    pcm = (pcm * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _normalize_request_language(language: str | None) -> str | None:
    if not language:
        return None
    code = language.strip().lower()
    if not code or code == "auto":
        return None
    if code == "yue":
        return "zh"
    if len(code) == 2 and code.isalpha():
        return code
    return None


def _parse_response_language(raw: object, fallback: str | None) -> str:
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned:
            return _CLOUD_LANG_NAME_TO_CODE.get(cleaned, cleaned)
    return fallback or ""


def _filter_cloud_segments(segments: list[dict]) -> str:
    kept: list[str] = []
    for seg in segments:
        nsp_raw = seg.get("no_speech_prob")
        lp_raw = seg.get("avg_logprob")
        cr_raw = seg.get("compression_ratio")
        try:
            nsp = 0.0 if nsp_raw is None else float(nsp_raw)
            lp = 0.0 if lp_raw is None else float(lp_raw)
            cr = 0.0 if cr_raw is None else float(cr_raw)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(nsp) and math.isfinite(lp) and math.isfinite(cr)):
            continue
        if nsp > NO_SPEECH_PROB_MAX or lp < AVG_LOGPROB_MIN or cr > COMPRESSION_RATIO_MAX:
            continue
        text = seg.get("text") or ""
        if text:
            kept.append(str(text))
    return "".join(kept).strip()


class CloudWhisper(SttEngine):
    _RETRY_DELAY = 0.25

    def __init__(self, base_url: str, api_key: str, model: str, *, prompt: str = ""):
        self._url = base_url.rstrip("/") + "/audio/transcriptions"
        self._model = model
        self._prompt = prompt.strip()
        self._response_format = "verbose_json"
        self._closed = False
        self._close_event = threading.Event()
        headers = {}
        key = (api_key or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        client_kwargs: dict = {"headers": headers, "timeout": 30.0}
        if _is_loopback(base_url):
            client_kwargs["trust_env"] = False
        self._client = httpx.Client(**client_kwargs)

    def _post_with_retry(self, data: dict[str, str], wav_bytes: bytes) -> httpx.Response:
        for attempt in range(2):
            if self._closed:
                raise RuntimeError("CloudWhisper is closed")
            try:
                resp = self._client.post(
                    self._url,
                    data=data,
                    files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                )
            except httpx.TransportError:
                if attempt == 0 and not self._closed:
                    if not self._close_event.wait(self._RETRY_DELAY) and not self._closed:
                        continue
                raise
            if 500 <= resp.status_code < 600 and attempt == 0 and not self._closed:
                if not self._close_event.wait(self._RETRY_DELAY) and not self._closed:
                    continue
            return resp
        raise AssertionError("unreachable")

    def transcribe(self, audio: np.ndarray, language: str | None = None) -> SttResult:
        wav_bytes = _to_wav_bytes(audio)
        req_lang = _normalize_request_language(language)

        def build_data(fmt: str) -> dict[str, str]:
            payload = {"model": self._model, "response_format": fmt}
            if req_lang:
                payload["language"] = req_lang
            if self._prompt:
                payload["prompt"] = self._prompt
            return payload

        fmt = self._response_format
        resp = self._post_with_retry(build_data(fmt), wav_bytes)
        if fmt == "verbose_json" and resp.status_code in (400, 422) and not self._closed:
            self._response_format = "json"
            resp = self._post_with_retry(build_data("json"), wav_bytes)
        resp.raise_for_status()
        body = resp.json()
        segments = body.get("segments")
        if isinstance(segments, list) and segments and all(isinstance(s, dict) for s in segments):
            text = _filter_cloud_segments(segments)
        else:
            text = (body.get("text") or "").strip()
        return SttResult(
            language=_parse_response_language(body.get("language"), language),
            text=text,
        )

    def close(self) -> None:
        self._closed = True
        self._close_event.set()
        self._client.close()
