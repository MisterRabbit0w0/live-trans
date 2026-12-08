"""Reproducible latency, RTF, draft responsiveness, and hallucination benchmark for LiveTrans.

Measures the real local ASR pipeline (ConservativeAGC -> VadSegmenter -> ASR)
on either a 16 kHz mono 16-bit PCM WAV file or a synthetic non-speech / BGM
hallucination stress clip, and prints a Markdown summary table.

Usage:
    python scripts/bench_pipeline.py --wav clip.wav --model sensevoice-small --realtime
    python scripts/bench_pipeline.py --wav clip.wav --model small --device cpu
    python scripts/bench_pipeline.py --synthetic-nonspeech --model sensevoice-small
"""
from __future__ import annotations

import argparse
import json
import math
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
from livetrans.worker.engine import load_engine  # noqa: E402


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return ordered[int(pos)]
    return ordered[lo] * (hi - pos) + ordered[hi] * (pos - lo)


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
) -> dict:
    agc = ConservativeAGC()
    chunk_samples = SAMPLE_RATE // 10  # 100 ms chunks, matching capture backends
    segments: list[dict] = []
    draft_infers: list[float] = []
    draft_first_offsets: list[float] = []
    first_draft_for_cur: list[float | None] = [None]
    samples_fed = [0]
    t0 = time.perf_counter()

    def on_draft(buf: np.ndarray):
        if not enable_draft or not getattr(engine, "supports_live_draft", False):
            return
        ts = time.perf_counter()
        _lang, text = engine.transcribe(buf, language=language, draft=True)
        dt = time.perf_counter() - ts
        draft_infers.append(dt)
        if text and first_draft_for_cur[0] is None:
            # Anchor onset to the start of the active speech buffer rather than the prior segment.
            onset_s = max(0.0, (samples_fed[0] - len(buf)) / SAMPLE_RATE)
            first_draft_for_cur[0] = (
                (time.perf_counter() - t0) - onset_s
                if realtime
                else (len(buf) / SAMPLE_RATE + dt)
            )
            draft_first_offsets.append(first_draft_for_cur[0])

    def on_segment(seg_audio: np.ndarray):
        ts = time.perf_counter()
        lang, text = engine.transcribe(seg_audio, language=language, draft=False)
        dt = time.perf_counter() - ts
        dur_s = len(seg_audio) / SAMPLE_RATE
        segments.append({
            "dur_s": round(dur_s, 2),
            "infer_ms": round(dt * 1000.0, 1),
            "rtf": round(dt / max(dur_s, 1e-6), 4),
            "lang": lang,
            "text": text,
        })
        first_draft_for_cur[0] = None

    vad = VadSegmenter(
        on_segment=on_segment,
        silence_ms=silence_ms,
        max_segment_s=max_segment_s,
        on_draft=on_draft if enable_draft else None,
    )

    total = len(audio)
    for pos in range(0, total, chunk_samples):
        end = min(total, pos + chunk_samples)
        if realtime:
            wait = t0 + (end / SAMPLE_RATE) - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
        samples_fed[0] = end
        vad.feed(agc.process(audio[pos:end]))
    vad.finish()

    infers = [s["infer_ms"] for s in segments]
    rtfs = [s["rtf"] for s in segments]
    nonempty = [s for s in segments if s["text"]]
    return {
        "model": engine.model_name,
        "device": engine.device,
        "supports_live_draft": bool(getattr(engine, "supports_live_draft", False)),
        "audio_duration_s": round(total / SAMPLE_RATE, 2),
        "vad_segments": len(segments),
        "nonempty_utterances": len(nonempty),
        "infer_p50_ms": round(_percentile(infers, 50), 1),
        "infer_p95_ms": round(_percentile(infers, 95), 1),
        "rtf_mean": round(statistics.mean(rtfs), 4) if rtfs else 0.0,
        "draft_calls": len(draft_infers),
        "draft_p50_ms": round(_percentile(draft_infers, 50) * 1000.0, 1) if draft_infers else None,
        "onset_to_first_draft_p50_s": (
            round(_percentile(draft_first_offsets, 50), 2) if draft_first_offsets else None
        ),
        "segments": segments,
    }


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
    args = parser.parse_args(argv)

    if not args.wav and not args.synthetic_nonspeech:
        parser.error("请指定 --wav <path> 或 --synthetic-nonspeech")

    lang = None if args.language == "auto" else args.language
    t_load = time.perf_counter()
    engine = load_engine(
        args.model,
        args.device,
        cuda=(args.device != "cpu"),
        root=args.models_root,
        language=lang,
    )
    load_s = round(time.perf_counter() - t_load, 2)

    audio = load_wav_16k(args.wav) if args.wav else make_synthetic_nonspeech()
    report = benchmark_audio(
        audio,
        engine,
        language=lang,
        realtime=args.realtime,
        enable_draft=not args.no_draft,
    )
    report["load_s"] = load_s
    if args.synthetic_nonspeech:
        report["direct_nonspeech"] = benchmark_direct_nonspeech(audio, engine)

    draft_ms = f"{report['draft_p50_ms']:.1f}ms" if report["draft_p50_ms"] is not None else "-"
    first_draft = (
        f"{report['onset_to_first_draft_p50_s']:.2f}s"
        if report["onset_to_first_draft_p50_s"] is not None
        else "-"
    )
    print(
        "\n| Model | Device | Load | VAD Segs | Infer p50 / p95 | Mean RTF "
        "| Live Draft p50 | First Draft p50 |\n"
        "|---|---|---:|---:|---:|---:|---:|---:|\n"
        f"| `{report['model']}` | `{report['device']}` | {load_s:.2f}s "
        f"| {report['vad_segments']} "
        f"| {report['infer_p50_ms']:.1f}ms / {report['infer_p95_ms']:.1f}ms "
        f"| {report['rtf_mean']:.4f} | {draft_ms} | {first_draft} |"
    )
    if "direct_nonspeech" in report:
        ns = report["direct_nonspeech"]
        print(
            f"\nDirect non-speech hallucination gate: "
            f"{ns['hallucination_count']}/{ns['windows']} ({ns['hallucination_rate']:.1%})"
        )
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
