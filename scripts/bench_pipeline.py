"""Reproducible latency, RTF, draft responsiveness, simultaneous MT, and hallucination benchmark.

Measures the real local ASR pipeline (ConservativeAGC -> VadSegmenter -> ASR)
optionally paired with SimulCore LocalAgreement-2 prefix stabilization and
draft/final translation on either a 16 kHz mono 16-bit PCM WAV file or a
synthetic non-speech / BGM hallucination stress clip, and prints a Markdown
summary table (and optional JSON report).

Usage:
    python scripts/bench_pipeline.py --wav clip.wav --model sensevoice-small --realtime
    python scripts/bench_pipeline.py --wav clip.wav --model sensevoice-small --simul
    python scripts/bench_pipeline.py --wav clip.wav --simul --translate-backend local-ct2 \\
        --local-mt-model /path/to/ct2-model
    python scripts/bench_pipeline.py --synthetic-nonspeech --model sensevoice-small
"""
from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import statistics
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from livetrans.audio.vad import SAMPLE_RATE, ConservativeAGC, VadSegmenter  # noqa: E402
from livetrans.streaming.agreement import LocalAgreementStabilizer  # noqa: E402
from livetrans.worker.engine import load_engine  # noqa: E402


def _resolve_local_dir_arg(arg: str | None) -> str | None:
    """Resolve an existing local directory (including relative or ``~`` paths) to absolute."""
    if not arg:
        return arg
    candidate = Path(arg).expanduser()
    if candidate.is_dir():
        return str(candidate.resolve())
    return arg


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return ordered[int(pos)]
    return ordered[lo] * (hi - pos) + ordered[hi] * (pos - lo)


def common_prefix_chars(left: str, right: str) -> int:
    """Return the character length of the longest common prefix between two strings."""
    limit = min(len(left), len(right))
    i = 0
    while i < limit and left[i] == right[i]:
        i += 1
    return i


def compute_flicker_counts(sequence: list[str]) -> tuple[int, int]:
    """Return ``(erased_chars, displayed_chars)`` across consecutive non-empty updates."""
    cleaned = [s.strip() for s in sequence if s and s.strip()]
    if len(cleaned) < 2:
        return 0, 0
    erased = 0
    displayed = 0
    for prev, cur in zip(cleaned, cleaned[1:], strict=False):
        lcp = common_prefix_chars(prev, cur)
        erased += max(0, len(prev) - lcp)
        displayed += len(prev)
    return erased, displayed


def compute_draft_flicker_rate(sequence: list[str]) -> float:
    """Normalized character erasure rate across draft->final updates in ``[0.0, 1.0]``."""
    erased, displayed = compute_flicker_counts(sequence)
    if displayed <= 0:
        return 0.0
    return max(0.0, min(1.0, erased / displayed))


class _BenchTranslator:
    """Adapter returning ``(translated_text, latency_ms)`` for benchmark backends."""

    def translate_timed(
        self,
        text: str,
        *,
        source_language: str = "",
        history: list[tuple[str, str, str]] | None = None,
        is_draft: bool = False,
    ) -> tuple[str, float]:
        raise NotImplementedError

    def close(self) -> None:
        pass


class _SimulatedTranslator(_BenchTranslator):
    """Offline calibrated translator with zero network requirement."""

    def __init__(
        self,
        latency_ms: float = 30.0,
        final_latency_ms: float | None = None,
        *,
        target_language: str = "中文",
        realtime: bool = False,
    ) -> None:
        self._draft_ms = max(0.0, float(latency_ms))
        self._final_ms = (
            max(0.0, float(final_latency_ms))
            if final_latency_ms is not None
            else self._draft_ms
        )
        self._target_language = target_language
        self._realtime = realtime

    def translate_timed(
        self,
        text: str,
        *,
        source_language: str = "",
        history: list[tuple[str, str, str]] | None = None,
        is_draft: bool = False,
    ) -> tuple[str, float]:
        _ = (source_language, history)
        ms = self._draft_ms if is_draft else self._final_ms
        if self._realtime and ms > 0:
            time.sleep(ms / 1000.0)
        cleaned = (text or "").strip()
        if not cleaned:
            return "", 0.0
        # Deterministic prefix-preserving output so flicker strictly measures prefix stability.
        return f"[{self._target_language}] {cleaned}", ms


class _LiveTranslatorWrapper(_BenchTranslator):
    """Wrap any LiveTrans ``Translator`` instance and record wall-clock latency."""

    def __init__(self, translator) -> None:
        self._translator = translator

    def translate_timed(
        self,
        text: str,
        *,
        source_language: str = "",
        history: list[tuple[str, str, str]] | None = None,
        is_draft: bool = False,
    ) -> tuple[str, float]:
        _ = is_draft
        ts = time.perf_counter()
        out = self._translator.translate(text, source_language=source_language, history=history)
        dt_ms = (time.perf_counter() - ts) * 1000.0
        return (out or "").strip(), dt_ms

    def close(self) -> None:
        close = getattr(self._translator, "close", None)
        if callable(close):
            close()


class _StandaloneCT2Translator(_BenchTranslator):
    """Fallback local CTranslate2 translator using ``ctranslate2`` + ``tokenizers``."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        target_language: str = "中文",
        style: str = "live",
        glossary: str = "",
        device: str = "auto",
    ) -> None:
        import ctranslate2
        from tokenizers import Tokenizer

        from livetrans.translate.openai_compat import (
            STYLE_PROMPTS,
            _normalize_target_language,
            format_glossary_prompt,
        )

        self._dir = Path(model_dir)
        if not self._dir.is_dir():
            raise FileNotFoundError(f"本地翻译模型目录不存在：{self._dir}")

        manifest_path = self._dir / "livetrans-translate-model.json"
        manifest: dict = {}
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self._arch = str(manifest.get("arch", "causal")).lower()

        tok_path = self._dir / "tokenizer.json"
        if not tok_path.is_file():
            raise FileNotFoundError(f"缺少分词器文件：{tok_path}")
        self._tokenizer = Tokenizer.from_file(str(tok_path))

        dev = device if device in ("cpu", "cuda") else "auto"
        if self._arch == "seq2seq":
            self._engine = ctranslate2.Translator(str(self._dir), device=dev)
        else:
            self._engine = ctranslate2.Generator(str(self._dir), device=dev)

        target = _normalize_target_language(target_language)
        template = STYLE_PROMPTS.get((style or "live").strip().lower(), STYLE_PROMPTS["live"])
        system_prompt = template.format(target=target)
        glossary_block = format_glossary_prompt(glossary)
        if glossary_block:
            system_prompt = f"{system_prompt}\n\n{glossary_block}"
        self._system = system_prompt

    def _build_chatml(
        self,
        text: str,
        source_language: str,
        history: list[tuple[str, str, str]] | None,
    ) -> str:
        parts = [f"<|im_start|>system\n{self._system}<|im_end|>\n"]
        for hist_lang, hist_src, hist_dst in (history or [])[-2:]:
            hist_user = f"[{hist_lang}] {hist_src}" if hist_lang else hist_src
            parts.append(f"<|im_start|>user\n{hist_user}<|im_end|>\n")
            parts.append(f"<|im_start|>assistant\n{hist_dst}<|im_end|>\n")
        cur_user = f"[{source_language}] {text}" if source_language else text
        parts.append(f"<|im_start|>user\n{cur_user}<|im_end|>\n<|im_start|>assistant\n")
        return "".join(parts)

    def translate_timed(
        self,
        text: str,
        *,
        source_language: str = "",
        history: list[tuple[str, str, str]] | None = None,
        is_draft: bool = False,
    ) -> tuple[str, float]:
        ts = time.perf_counter()
        max_len = 96 if is_draft else 256
        if self._arch == "seq2seq":
            src_tokens = self._tokenizer.encode(text).tokens
            results = self._engine.translate_batch([src_tokens], max_decoding_length=max_len)
            hyp_tokens = results[0].hypotheses[0] if results and results[0].hypotheses else []
            ids = [
                tid
                for tok in hyp_tokens
                if (tid := self._tokenizer.token_to_id(tok)) is not None
            ]
            out = self._tokenizer.decode(ids, skip_special_tokens=True).strip()
        else:
            prompt = self._build_chatml(text, source_language, history)
            prompt_tokens = self._tokenizer.encode(prompt, add_special_tokens=False).tokens
            results = self._engine.generate_batch(
                [prompt_tokens],
                max_length=max_len,
                sampling_temperature=0.0,
                include_prompt_in_result=False,
            )
            gen_ids = results[0].sequences_ids[0] if results and results[0].sequences_ids else []
            out = self._tokenizer.decode(gen_ids, skip_special_tokens=True).strip()
        dt_ms = (time.perf_counter() - ts) * 1000.0
        return out, dt_ms


def build_benchmark_translator(
    backend: str,
    *,
    translate_latency_ms: float = 30.0,
    final_translate_latency_ms: float | None = None,
    local_mt_model: str | None = None,
    target_language: str = "中文",
    style: str = "live",
    glossary: str = "",
    device: str = "auto",
    openai_base_url: str = "http://localhost:11434/v1",
    openai_api_key: str = "",
    openai_model: str = "qwen2.5:7b-instruct",
    realtime: bool = False,
) -> _BenchTranslator:
    """Instantiate the selected benchmark translation backend."""
    if backend == "simulated":
        return _SimulatedTranslator(
            latency_ms=translate_latency_ms,
            final_latency_ms=final_translate_latency_ms,
            target_language=target_language,
            realtime=realtime,
        )
    if backend == "local-ct2":
        if not local_mt_model:
            raise ValueError("--translate-backend local-ct2 需要指定 --local-mt-model <path|name>")
        resolved_mt_model = _resolve_local_dir_arg(local_mt_model) or local_mt_model
        try:
            from livetrans.translate.local_ct2 import LocalCT2Translator

            sig = inspect.signature(LocalCT2Translator.__init__)
            kwargs: dict = {}
            for key, val in (
                ("model", resolved_mt_model),
                ("model_path", resolved_mt_model),
                ("target_language", target_language),
                ("style", style),
                ("glossary", glossary),
                ("device", device),
            ):
                if key in sig.parameters:
                    kwargs[key] = val
            if "model" in kwargs and "model_path" in kwargs:
                kwargs.pop("model_path")
            return _LiveTranslatorWrapper(LocalCT2Translator(**kwargs))
        except ImportError:
            return _StandaloneCT2Translator(
                resolved_mt_model,
                target_language=target_language,
                style=style,
                glossary=glossary,
                device=device,
            )
    if backend == "openai":
        from livetrans.translate.openai_compat import OpenAICompatTranslator

        api_key = openai_api_key or os.environ.get("OPENAI_API_KEY", "") or "ollama"
        return _LiveTranslatorWrapper(
            OpenAICompatTranslator(
                openai_base_url,
                api_key,
                openai_model,
                target_language=target_language,
                style=style,
                glossary=glossary,
            )
        )
    raise ValueError(f"未知翻译后端：{backend!r}")


def load_wav_16k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise SystemExit(
                f"需要 16kHz 单声道 16-bit PCM WAV，实际为 "
                f"{w.getframerate()}Hz / {w.getnchannels()}ch / {w.getsampwidth() * 8}-bit"
            )
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def make_synthetic_nonspeech(duration_s: float = 30.0, seed: int = 42) -> np.ndarray:
    """Deterministic harmonic BGM + percussive pulses + keyboard clicks (zero speech)."""
    rng = np.random.default_rng(seed)
    n = int(duration_s * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    pad = (
        0.5 * np.sin(2 * np.pi * 261.63 * t)
        + 0.35 * np.sin(2 * np.pi * 329.63 * t)
        + 0.3 * np.sin(2 * np.pi * 392.00 * t)
    )
    noise = rng.normal(0.0, 0.03, n).astype(np.float32)
    mix = (pad * 0.06 + noise).astype(np.float32)
    for pos in range(2000, n - 100, 4000):
        mix[pos : pos + 40] += rng.normal(0.0, 0.12, 40).astype(np.float32)
    return np.clip(mix, -0.95, 0.95)


def benchmark_audio(
    audio: np.ndarray,
    engine,
    *,
    language: str | None = None,
    silence_ms: int = 350,
    max_segment_s: float = 5.5,
    realtime: bool = False,
    enable_draft: bool = True,
    simul: bool = False,
    draft_interval_ms: int | None = None,
    draft_min_ms: int | None = None,
    translate_latency_ms: float = 30.0,
    final_translate_latency_ms: float | None = None,
    translate_backend: str = "simulated",
    translator: _BenchTranslator | None = None,
    v03_baseline_ttft_ms: float = 650.0,
    vad_factory=VadSegmenter,
) -> dict:
    agc = ConservativeAGC()
    chunk_samples = SAMPLE_RATE // 10  # 100 ms chunks, matching capture backends
    segments: list[dict] = []
    draft_infers: list[float] = []
    draft_first_offsets: list[float] = []
    first_draft_for_cur: list[float | None] = [None]
    samples_fed = [0]
    in_finish = [False]
    t0 = time.perf_counter()

    resolved_draft_interval = (
        draft_interval_ms if draft_interval_ms is not None else (350 if simul else 700)
    )
    resolved_draft_min = (
        draft_min_ms if draft_min_ms is not None else (450 if simul else 600)
    )

    owns_translator = False
    active_translator = translator
    if simul and active_translator is None:
        active_translator = _SimulatedTranslator(
            latency_ms=translate_latency_ms,
            final_latency_ms=final_translate_latency_ms,
            realtime=realtime,
        )
        owns_translator = True

    stabilizer = LocalAgreementStabilizer()
    history: list[tuple[str, str, str]] = []
    first_source_ms_list: list[float] = []
    first_trans_ms_list: list[float] = []
    final_trans_ms_list: list[float] = []
    v03_first_trans_ms_list: list[float] = []
    v03_final_trans_ms_list: list[float] = []
    cur_first_source_ms: list[float | None] = [None]
    cur_first_trans_ms: list[float | None] = [None]
    cur_last_confirmed: list[str] = [""]
    cur_draft_translations: list[str] = []
    total_flicker_erased = [0]
    total_flicker_displayed = [0]
    draft_mt_calls = [0]

    def on_draft(buf: np.ndarray):
        if not enable_draft or not getattr(engine, "supports_live_draft", False):
            return
        ts = time.perf_counter()
        lang, text = engine.transcribe(buf, language=language, draft=True)
        dt = time.perf_counter() - ts
        draft_infers.append(dt)
        if not text:
            return
        # Anchor onset to the start of the active speech buffer rather than the prior segment.
        onset_s = max(0.0, (samples_fed[0] - len(buf)) / SAMPLE_RATE)
        elapsed_s = (
            (time.perf_counter() - t0) - onset_s
            if realtime
            else (len(buf) / SAMPLE_RATE + dt)
        )
        if first_draft_for_cur[0] is None:
            first_draft_for_cur[0] = elapsed_s
            draft_first_offsets.append(elapsed_s)

        if simul and active_translator is not None:
            elapsed_ms = elapsed_s * 1000.0
            if cur_first_source_ms[0] is None:
                cur_first_source_ms[0] = elapsed_ms
            confirmed, _unstable = stabilizer.update(text)
            if confirmed and confirmed != cur_last_confirmed[0]:
                cur_last_confirmed[0] = confirmed
                draft_trans, draft_mt_ms = active_translator.translate_timed(
                    confirmed,
                    source_language=lang,
                    history=history[-2:],
                    is_draft=True,
                )
                draft_mt_calls[0] += 1
                if draft_trans:
                    cur_draft_translations.append(draft_trans)
                    if cur_first_trans_ms[0] is None:
                        cur_first_trans_ms[0] = elapsed_ms + draft_mt_ms

    def on_segment(seg_audio: np.ndarray):
        ts = time.perf_counter()
        lang, text = engine.transcribe(seg_audio, language=language, draft=False)
        dt = time.perf_counter() - ts
        dur_s = len(seg_audio) / SAMPLE_RATE
        asr_ms = dt * 1000.0
        entry: dict = {
            "dur_s": round(dur_s, 2),
            "infer_ms": round(asr_ms, 1),
            "rtf": round(dt / max(dur_s, 1e-6), 4),
            "lang": lang,
            "text": text,
        }

        if simul and active_translator is not None and text:
            vad_endpoint_ms = (
                0.0 if (in_finish[0] or dur_s >= max_segment_s * 0.95) else float(silence_ms)
            )
            final_trans, final_mt_ms = active_translator.translate_timed(
                text,
                source_language=lang,
                history=history[-2:],
                is_draft=False,
            )
            first_src_ms = (
                cur_first_source_ms[0]
                if cur_first_source_ms[0] is not None
                else (dur_s * 1000.0 + vad_endpoint_ms + asr_ms)
            )
            first_mt_ms = (
                cur_first_trans_ms[0]
                if cur_first_trans_ms[0] is not None
                else (dur_s * 1000.0 + vad_endpoint_ms + asr_ms + final_mt_ms)
            )
            final_total_ms = vad_endpoint_ms + asr_ms + final_mt_ms

            first_source_ms_list.append(first_src_ms)
            first_trans_ms_list.append(first_mt_ms)
            final_trans_ms_list.append(final_total_ms)

            v03_first_trans_ms_list.append(
                dur_s * 1000.0 + vad_endpoint_ms + asr_ms + v03_baseline_ttft_ms
            )
            v03_final_trans_ms_list.append(vad_endpoint_ms + asr_ms + v03_baseline_ttft_ms)

            seq = [*cur_draft_translations, final_trans] if final_trans else cur_draft_translations
            erased, displayed = compute_flicker_counts(seq)
            total_flicker_erased[0] += erased
            total_flicker_displayed[0] += displayed
            if final_trans:
                history.append((lang, text, final_trans))

            entry.update({
                "translation": final_trans,
                "first_source_ms": round(first_src_ms, 1),
                "first_translation_ms": round(first_mt_ms, 1),
                "final_translation_ms": round(final_total_ms, 1),
                "final_mt_ms": round(final_mt_ms, 1),
                "draft_translations": len(cur_draft_translations),
            })

        segments.append(entry)
        first_draft_for_cur[0] = None
        cur_first_source_ms[0] = None
        cur_first_trans_ms[0] = None
        cur_last_confirmed[0] = ""
        cur_draft_translations.clear()
        stabilizer.reset()

    vad_kwargs: dict = {
        "on_segment": on_segment,
        "silence_ms": silence_ms,
        "max_segment_s": max_segment_s,
        "on_draft": on_draft if enable_draft else None,
    }
    try:
        vad_params = inspect.signature(vad_factory).parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in vad_params.values())
        if "draft_interval_ms" in vad_params or has_var_kw:
            vad_kwargs["draft_interval_ms"] = resolved_draft_interval
        if "draft_min_ms" in vad_params or has_var_kw:
            vad_kwargs["draft_min_ms"] = resolved_draft_min
    except (TypeError, ValueError):
        pass

    vad = vad_factory(**vad_kwargs)

    try:
        total = len(audio)
        for pos in range(0, total, chunk_samples):
            end = min(total, pos + chunk_samples)
            if realtime:
                wait = t0 + (end / SAMPLE_RATE) - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
            samples_fed[0] = end
            vad.feed(agc.process(audio[pos:end]))
        in_finish[0] = True
        vad.finish()
    finally:
        if owns_translator and active_translator is not None:
            active_translator.close()

    infers = [s["infer_ms"] for s in segments]
    rtfs = [s["rtf"] for s in segments]
    nonempty = [s for s in segments if s["text"]]
    rtf_mean = round(statistics.mean(rtfs), 4) if rtfs else 0.0

    report: dict = {
        "model": engine.model_name,
        "device": engine.device,
        "supports_live_draft": bool(getattr(engine, "supports_live_draft", False)),
        "audio_duration_s": round(len(audio) / SAMPLE_RATE, 2),
        "vad_segments": len(segments),
        "nonempty_utterances": len(nonempty),
        "infer_p50_ms": round(_percentile(infers, 50), 1),
        "infer_p95_ms": round(_percentile(infers, 95), 1),
        "rtf_mean": rtf_mean,
        "rtf": rtf_mean,
        "draft_calls": len(draft_infers),
        "draft_p50_ms": round(_percentile(draft_infers, 50) * 1000.0, 1) if draft_infers else None,
        "onset_to_first_draft_p50_s": (
            round(_percentile(draft_first_offsets, 50), 2) if draft_first_offsets else None
        ),
        "segments": segments,
    }

    if simul:
        flicker_rate = (
            max(0.0, min(1.0, total_flicker_erased[0] / total_flicker_displayed[0]))
            if total_flicker_displayed[0] > 0
            else 0.0
        )
        first_trans_p50 = round(_percentile(first_trans_ms_list, 50), 1)
        v03_first_p50 = round(_percentile(v03_first_trans_ms_list, 50), 1)
        v03_final_p50 = round(_percentile(v03_final_trans_ms_list, 50), 1)
        report.update({
            "simul": True,
            "translate_backend": translate_backend,
            "draft_interval_ms": resolved_draft_interval,
            "draft_min_ms": resolved_draft_min,
            "translate_latency_ms": float(translate_latency_ms),
            "draft_mt_calls": draft_mt_calls[0],
            "first_source_p50_ms": round(_percentile(first_source_ms_list, 50), 1),
            "first_source_p95_ms": round(_percentile(first_source_ms_list, 95), 1),
            "first_translation_p50_ms": first_trans_p50,
            "first_translation_p95_ms": round(_percentile(first_trans_ms_list, 95), 1),
            "final_translation_p50_ms": round(_percentile(final_trans_ms_list, 50), 1),
            "final_translation_p95_ms": round(_percentile(final_trans_ms_list, 95), 1),
            "draft_flicker_rate": round(flicker_rate, 4),
            "v03_baseline": {
                "ttft_ms": float(v03_baseline_ttft_ms),
                "first_translation_p50_ms": v03_first_p50,
                "final_translation_p50_ms": v03_final_p50,
                "first_translation_saved_ms": round(max(0.0, v03_first_p50 - first_trans_p50), 1),
            },
        })
    return report


def benchmark_direct_nonspeech(audio: np.ndarray, engine, window_s: float = 5.0) -> dict:
    """Bypass VAD and feed non-speech windows directly into ASR to measure hallucination gating."""
    step = int(window_s * SAMPLE_RATE)
    windows, hallucinations = 0, []
    for pos in range(0, len(audio) - step + 1, step):
        windows += 1
        _lang, text = engine.transcribe(audio[pos : pos + step], language=None, draft=False)
        if text:
            hallucinations.append(text)
    return {
        "windows": windows,
        "hallucination_count": len(hallucinations),
        "hallucination_rate": round(len(hallucinations) / max(1, windows), 3),
        "samples": hallucinations,
    }


def format_markdown_report(report: dict) -> str:
    """Format benchmark report dict into concise Markdown tables."""
    load_s = float(report.get("load_s", 0.0))
    draft_ms = f"{report['draft_p50_ms']:.1f}ms" if report["draft_p50_ms"] is not None else "-"
    first_draft = (
        f"{report['onset_to_first_draft_p50_s']:.2f}s"
        if report["onset_to_first_draft_p50_s"] is not None
        else "-"
    )
    lines = [
        "",
        "| Model | Device | Load | VAD Segs | Nonempty | Infer p50 / p95 | Mean RTF "
        "| Live Draft p50 | First Draft p50 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        f"| `{report['model']}` | `{report['device']}` | {load_s:.2f}s "
        f"| {report['vad_segments']} | {report['nonempty_utterances']} "
        f"| {report['infer_p50_ms']:.1f}ms / {report['infer_p95_ms']:.1f}ms "
        f"| {report['rtf']:.4f} | {draft_ms} | {first_draft} |",
    ]
    if report.get("simul"):
        base = report["v03_baseline"]
        lines.extend([
            "",
            "| Backend | First Source p50 / p95 | First Translation p50 / p95 "
            "| Final Translation p50 / p95 | Draft Flicker | Nonempty | Infer p50 | RTF |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
            f"| `{report['translate_backend']}` "
            f"| {report['first_source_p50_ms']:.1f}ms / {report['first_source_p95_ms']:.1f}ms "
            f"| {report['first_translation_p50_ms']:.1f}ms / "
            f"{report['first_translation_p95_ms']:.1f}ms "
            f"| {report['final_translation_p50_ms']:.1f}ms / "
            f"{report['final_translation_p95_ms']:.1f}ms "
            f"| {report['draft_flicker_rate']:.2%} "
            f"| {report['nonempty_utterances']} "
            f"| {report['infer_p50_ms']:.1f}ms | {report['rtf']:.4f} |",
            "",
            f"SimulCore vs v0.3 Ollama ({base['ttft_ms']:.0f}ms TTFT): "
            f"First Translation p50 `{report['first_translation_p50_ms']:.1f}ms` vs "
            f"`{base['first_translation_p50_ms']:.1f}ms` "
            f"(saved `{base['first_translation_saved_ms']:.1f}ms`), "
            f"Final Translation p50 `{report['final_translation_p50_ms']:.1f}ms` vs "
            f"`{base['final_translation_p50_ms']:.1f}ms`.",
        ])
    if "direct_nonspeech" in report:
        ns = report["direct_nonspeech"]
        lines.append(
            f"\nDirect non-speech hallucination gate: "
            f"{ns['hallucination_count']}/{ns['windows']} ({ns['hallucination_rate']:.1%})"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", type=Path, help="16kHz 单声道 WAV 测试音频路径")
    parser.add_argument(
        "--synthetic-nonspeech",
        action="store_true",
        help="生成 30s 确定性纯非人声/BGM 样本，检验 VAD 与 ASR 幻觉拦截",
    )
    parser.add_argument("--model", default="auto", help="模型名或本地模型目录路径（默认 auto）")
    parser.add_argument("--device", default="auto", help="计算设备：auto | cuda | mps | cpu")
    parser.add_argument("--language", default="auto", help="源语言（默认 auto）")
    parser.add_argument("--models-root", type=Path, default=None, help="自定义模型根目录")
    parser.add_argument("--realtime", action="store_true", help="按 1x 实时速率回放")
    parser.add_argument("--no-draft", action="store_true", help="关闭实时草稿测量")
    parser.add_argument("--json", type=Path, default=None, help="将完整 JSON 结果写入指定路径")
    # Simultaneous STT + MT options
    parser.add_argument(
        "--simul",
        action="store_true",
        help="启用同传端到端评测（LocalAgreement-2 前缀稳定 + 草稿/定稿翻译延迟与跳字率）",
    )
    parser.add_argument(
        "--draft-interval-ms",
        type=int,
        default=None,
        help="流式草稿触发间隔（毫秒；--simul 默认 350ms，常规默认 700ms）",
    )
    parser.add_argument(
        "--draft-min-ms",
        type=int,
        default=None,
        help="首次草稿最短语音时长（毫秒；--simul 默认 450ms，常规默认 600ms）",
    )
    parser.add_argument(
        "--translate-latency-ms",
        type=float,
        default=30.0,
        help="模拟翻译单次延迟（毫秒，默认 30ms 对应本地 CTranslate2 int8；650ms 可模拟 Ollama）",
    )
    parser.add_argument(
        "--final-translate-latency-ms",
        type=float,
        default=None,
        help="模拟定稿翻译延迟（毫秒，默认与 --translate-latency-ms 相同；可模拟混合双层模式）",
    )
    parser.add_argument(
        "--translate-backend",
        choices=("simulated", "local-ct2", "openai"),
        default="simulated",
        help="同传评测翻译后端：simulated | local-ct2 | openai",
    )
    parser.add_argument(
        "--local-mt-model",
        type=str,
        default=None,
        help="本地 CTranslate2 翻译模型目录或名称（--translate-backend local-ct2 时使用）",
    )
    parser.add_argument("--target-language", default="中文", help="目标翻译语言（默认 中文）")
    parser.add_argument(
        "--style",
        choices=("live", "meeting", "literal"),
        default="live",
        help="翻译风格提示词（live | meeting | literal）",
    )
    parser.add_argument("--glossary", default="", help="可选术语表（多条用换行分隔）")
    parser.add_argument(
        "--openai-base-url",
        default="http://localhost:11434/v1",
        help="OpenAI 兼容接口地址（--translate-backend openai 时使用）",
    )
    parser.add_argument(
        "--openai-api-key",
        default="",
        help="OpenAI 兼容接口密钥（留空时读取环境变量 OPENAI_API_KEY）",
    )
    parser.add_argument(
        "--openai-model",
        default="qwen2.5:7b-instruct",
        help="OpenAI 兼容翻译模型名",
    )
    parser.add_argument(
        "--v03-baseline-ttft-ms",
        type=float,
        default=650.0,
        help="用于对照的 v0.3 Ollama 首字延迟基线（毫秒，默认 650ms）",
    )
    args = parser.parse_args(argv)

    if not args.wav and not args.synthetic_nonspeech:
        parser.error("请指定 --wav <path> 或 --synthetic-nonspeech")

    resolved_model = _resolve_local_dir_arg(args.model) or args.model
    resolved_local_mt_model = _resolve_local_dir_arg(args.local_mt_model)

    lang = None if args.language == "auto" else args.language
    t_load = time.perf_counter()
    engine = load_engine(
        resolved_model,
        args.device,
        cuda=(args.device != "cpu"),
        root=args.models_root,
        language=lang,
    )
    load_s = round(time.perf_counter() - t_load, 2)

    translator: _BenchTranslator | None = None
    if args.simul:
        translator = build_benchmark_translator(
            args.translate_backend,
            translate_latency_ms=args.translate_latency_ms,
            final_translate_latency_ms=args.final_translate_latency_ms,
            local_mt_model=resolved_local_mt_model,
            target_language=args.target_language,
            style=args.style,
            glossary=args.glossary,
            device=args.device,
            openai_base_url=args.openai_base_url,
            openai_api_key=args.openai_api_key,
            openai_model=args.openai_model,
            realtime=args.realtime,
        )

    audio = load_wav_16k(args.wav) if args.wav else make_synthetic_nonspeech()
    try:
        report = benchmark_audio(
            audio,
            engine,
            language=lang,
            realtime=args.realtime,
            enable_draft=not args.no_draft,
            simul=args.simul,
            draft_interval_ms=args.draft_interval_ms,
            draft_min_ms=args.draft_min_ms,
            translate_latency_ms=args.translate_latency_ms,
            final_translate_latency_ms=args.final_translate_latency_ms,
            translate_backend=args.translate_backend,
            translator=translator,
            v03_baseline_ttft_ms=args.v03_baseline_ttft_ms,
        )
    finally:
        if translator is not None:
            translator.close()

    report["load_s"] = load_s
    if args.synthetic_nonspeech:
        report["direct_nonspeech"] = benchmark_direct_nonspeech(audio, engine)

    print(format_markdown_report(report))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
