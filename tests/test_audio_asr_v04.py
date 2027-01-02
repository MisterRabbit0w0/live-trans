"""Offline unit tests for Pillar A v0.4 audio DSP, VAD/AGC, ASR, worker & session hardening."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import httpx
import numpy as np

from livetrans.asr.base import AsrEngine, AsrResult
from livetrans.asr.whisper_cloud import CloudWhisper, _to_wav_bytes
from livetrans.audio.base import TARGET_RATE, to_mono_16k
from livetrans.audio.vad import FRAME_SIZE, ConservativeAGC, VadSegmenter, _SileroOnnx
from livetrans.config import AppConfig
from livetrans.events import Translation
from livetrans.session import Session
from livetrans.transcriber import Transcriber
from livetrans.worker import models
from livetrans.worker.client import (
    WORKER_LOG_MAX_BYTES,
    WorkerError,
    WorkerProcess,
    _open_worker_log,
)
from livetrans.worker.protocol import read_frame, write_frame
from livetrans.worker.sensevoice import clean_cjk_spacing, decode_sensevoice_logits
from livetrans.worker.server import serve


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


class ToMono16kTests(unittest.TestCase):
    def test_antialias_attenuates_ultrasonic_and_preserves_speech(self):
        for rate in (44100, 48000, 96000):
            n = rate // 10  # 100 ms
            t = np.arange(n, dtype=np.float32) / float(rate)

            low = np.sin(2.0 * np.pi * 1000.0 * t).astype(np.float32)
            out_low = to_mono_16k(low, rate, 1)
            self.assertEqual(out_low.dtype, np.float32)
            self.assertEqual(len(out_low), int(round(n * TARGET_RATE / rate)))
            rms_low_in = float(np.sqrt(np.mean(low**2)))
            rms_low_out = float(np.sqrt(np.mean(out_low[20:-20] ** 2)))
            low_db = 20.0 * np.log10(max(rms_low_out / rms_low_in, 1e-12))
            self.assertGreater(low_db, -0.5, msg=f"1 kHz attenuated too much at {rate} Hz")
            self.assertLess(low_db, 0.5, msg=f"1 kHz boosted too much at {rate} Hz")

            high = np.sin(2.0 * np.pi * 20000.0 * t).astype(np.float32)
            out_high = to_mono_16k(high, rate, 1)
            rms_high_in = float(np.sqrt(np.mean(high**2)))
            rms_high_out = float(np.sqrt(np.mean(out_high[20:-20] ** 2)))
            high_db = 20.0 * np.log10(max(rms_high_out / rms_high_in, 1e-12))
            self.assertLess(high_db, -40.0, msg=f"20 kHz aliased at {rate} Hz ({high_db:.1f} dB)")

    def test_edge_padding_preserves_dc_and_sanitizes_nonfinite(self):
        stereo = np.tile(np.array([[0.8, 0.2]], np.float32), (4800, 1)).reshape(-1)
        mono = to_mono_16k(stereo, 48000, 2)
        self.assertEqual(mono.dtype, np.float32)
        self.assertEqual(len(mono), 1600)
        self.assertTrue(np.allclose(mono, 0.5, atol=1e-5))

        corrupt = np.array([np.nan, np.inf, -np.inf, 0.25] * 120, dtype=np.float32)
        clean_48k = to_mono_16k(corrupt, 48000, 1)
        self.assertEqual(clean_48k.dtype, np.float32)
        self.assertTrue(np.all(np.isfinite(clean_48k)))

        clean_16k = to_mono_16k(corrupt, TARGET_RATE, 1)
        self.assertTrue(np.all(np.isfinite(clean_16k)))
        self.assertEqual(clean_16k[0], 0.0)
        self.assertEqual(clean_16k[3], 0.25)

        self.assertEqual(len(to_mono_16k(np.empty(0, np.float32), 48000, 2)), 0)
        self.assertEqual(len(to_mono_16k(np.ones(1, np.float32), 48000, 2)), 0)


class VadAndAgcTests(unittest.TestCase):
    def test_silero_onnx_configures_single_thread_pool(self):
        captured = {}

        class FakeSession:
            def __init__(self, path, opts, providers=None):
                captured["intra"] = opts.intra_op_num_threads
                captured["inter"] = opts.inter_op_num_threads
                captured["providers"] = providers

        with mock.patch("livetrans.audio.vad.ort.InferenceSession", FakeSession):
            _SileroOnnx()

        self.assertEqual(captured["intra"], 1)
        self.assertEqual(captured["inter"], 1)
        self.assertEqual(captured["providers"], ["CPUExecutionProvider"])

    def test_soft_split_keeps_probs_and_segment_aligned(self):
        emitted: list[np.ndarray] = []
        # 5 pre-roll low-prob frames -> speech onset -> speech up to max_frames with a dip inside
        # lookback window followed by 2 speech frames and 2 trailing silence frames.
        probs = (
            [0.05] * 5  # pre-roll (5 frames)
            + [0.90] * 10  # speech onset + 9 frames (total segment = 15)
            + [0.02]  # lowest prob in lookback -> exact cut point (index 15)
            + [0.85, 0.80, 0.10, 0.05]  # 4 tail frames after cut: 2 speech, 2 silence (total 20)
        )

        class FakeSilero:
            def __init__(self):
                self.i = 0

            def reset(self):
                self.i = 0

            def prob(self, _frame):
                val = probs[self.i] if self.i < len(probs) else 0.0
                self.i += 1
                return val

        with mock.patch("livetrans.audio.vad._SileroOnnx", FakeSilero):
            vad = VadSegmenter(
                on_segment=emitted.append,
                silence_ms=350,
                max_segment_s=20 * FRAME_SIZE / TARGET_RATE,
                min_speech_ms=100,
                pre_roll_ms=200,
                lookback_s=8 * FRAME_SIZE / TARGET_RATE,
            )
            vad.feed(np.zeros(FRAME_SIZE * len(probs), dtype=np.float32))

        self.assertEqual(len(emitted), 1)
        self.assertEqual(len(emitted[0]), 15 * FRAME_SIZE)
        # Remaining tail must be strictly aligned 1:1 between _segment and _probs.
        self.assertTrue(vad.in_speech)
        self.assertAlmostEqual(vad.last_prob, 0.05)
        self.assertEqual(len(vad._segment), 5)
        self.assertEqual(len(vad._probs), len(vad._segment))
        self.assertEqual(vad._probs, [0.02, 0.85, 0.80, 0.10, 0.05])
        self.assertEqual(vad._speech_frames, 2)
        self.assertEqual(vad._silence_run, 2)

    def test_vad_reconfigure_updates_parameters_without_recreating_session(self):
        emitted: list[np.ndarray] = []
        created = []

        class FakeSilero:
            def __init__(self):
                created.append(self)
                self.values = iter([0.50] * 10 + [0.0] * 10)

            def reset(self):
                pass

            def prob(self, _frame):
                return next(self.values, 0.0)

        with mock.patch("livetrans.audio.vad._SileroOnnx", FakeSilero):
            vad = VadSegmenter(on_segment=emitted.append, start_threshold=0.70, silence_ms=500)
            model_ref = vad._model
            # 0.50 < 0.70 -> no speech triggered yet.
            vad.feed(np.zeros(FRAME_SIZE * 2, dtype=np.float32))
            self.assertFalse(vad.in_speech)
            # Lower threshold and shorten silence_ms in place without recreating _model.
            vad.reconfigure(threshold=0.40, silence_ms=100, max_segment_s=4.0, min_speech_ms=64)
            self.assertIs(vad._model, model_ref)
            self.assertEqual(len(created), 1)
            vad.feed(np.zeros(FRAME_SIZE * 14, dtype=np.float32))

        self.assertEqual(len(emitted), 1)
        self.assertFalse(vad.in_speech)

    def test_vad_low_threshold_preserves_hysteresis_order(self):
        class DummySilero:
            def reset(self):
                pass

            def prob(self, _frame):
                return 0.0

        with mock.patch("livetrans.audio.vad._SileroOnnx", DummySilero):
            for th in (0.05, 0.10, 0.35):
                vad = VadSegmenter(on_segment=lambda _a: None, start_threshold=th)
                self.assertLess(vad._end_th, vad._start_th)
                self.assertAlmostEqual(vad._end_th, max(0.03, th * 0.65))
            vad = VadSegmenter(on_segment=lambda _a: None, start_threshold=0.35)
            for th in (0.05, 0.10):
                vad.reconfigure(threshold=th)
                self.assertLess(vad._end_th, vad._start_th)
                self.assertAlmostEqual(vad._end_th, max(0.03, th * 0.65))

    def test_agc_nan_inf_safety(self):
        agc = ConservativeAGC()
        bad = np.array([np.nan, np.inf, -np.inf, 0.1] * 40, dtype=np.float32)
        out = agc.process(bad)
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(np.all(np.isfinite(out)))
        self.assertTrue(np.isfinite(agc.current_gain))
        self.assertGreaterEqual(agc.current_gain, 1.0)

    def test_agc_time_normalized_ramp_consistency(self):
        # Decay (ramp up on quiet speech) must match between 10x10ms chunks and 1x100ms chunk.
        agc_100 = ConservativeAGC()
        agc_10 = ConservativeAGC()
        quiet_100 = np.full(1600, 0.05, dtype=np.float32)
        quiet_10 = np.full(160, 0.05, dtype=np.float32)
        agc_100.process(quiet_100)
        for _ in range(10):
            agc_10.process(quiet_10)
        self.assertAlmostEqual(agc_100.current_gain, agc_10.current_gain, places=5)

        # Attack (ramp down on sudden loud audio) must also match across chunk durations.
        loud_100 = np.full(1600, 0.40, dtype=np.float32)
        loud_10 = np.full(160, 0.40, dtype=np.float32)
        agc_100.process(loud_100)
        for _ in range(10):
            agc_10.process(loud_10)
        self.assertAlmostEqual(agc_100.current_gain, agc_10.current_gain, places=5)

    def test_agc_soft_knee_limiter_is_smooth_and_bounded(self):
        agc = ConservativeAGC()
        ramp = np.linspace(-3.0, 3.0, 601, dtype=np.float32)
        out = agc.process(ramp)
        self.assertEqual(out.dtype, np.float32)
        self.assertLessEqual(float(np.max(np.abs(out))), 0.98)
        # Strictly linear below knee (0.85) since desired_gain is 1.0 on loud ramp.
        linear_mask = np.abs(ramp) <= 0.85
        self.assertTrue(np.allclose(out[linear_mask], ramp[linear_mask], atol=1e-6))
        # Above knee: smoothly compressed and strictly monotonic (no flat clip in 0.9-1.4).
        y_09 = float(out[np.argmin(np.abs(ramp - 0.9))])
        y_11 = float(out[np.argmin(np.abs(ramp - 1.1))])
        y_14 = float(out[np.argmin(np.abs(ramp - 1.4))])
        self.assertTrue(0.85 < y_09 < y_11 < y_14 < 0.98)
        # Symmetry / sign preservation.
        self.assertTrue(np.allclose(out, -out[::-1], atol=1e-6))


class _NoopCapture:
    device_name = "test-device"

    def start(self):
        pass

    def stop(self):
        return True


class TranscriberHardeningTests(unittest.TestCase):
    def test_wall_clock_idle_silence_flush_finalizes_stuck_utterance(self):
        speeches: list[str] = []
        levels: list[tuple[float, float, bool]] = []

        class SpeechOnlySilero:
            def reset(self):
                pass

            def prob(self, _frame):
                return 0.92

        class EchoAsr(AsrEngine):
            def transcribe(self, audio, language=None):
                return AsrResult("en", f"len={len(audio)}")

        cfg = AppConfig(vad_silence_ms=120, vad_min_speech_ms=64, audio_gain_enabled=False)
        with mock.patch("livetrans.audio.vad._SileroOnnx", SpeechOnlySilero):
            tr = Transcriber(
                cfg,
                on_speech=lambda r, *_a: speeches.append(r.text),
                report=lambda *_a: None,
                asr_factory=lambda _c: EchoAsr(),
                capture_factory=lambda _c, _cb: _NoopCapture(),
                on_level=lambda rms, p, sp: levels.append((rms, p, sp)),
            )
            tr.start()
            try:
                # Feed 6 frames of speech, then stop sending audio completely (paused video).
                tr._on_audio_chunk(np.full(FRAME_SIZE * 6, 0.2, dtype=np.float32))
                _wait_until(lambda: len(speeches) == 1, timeout=2.0)
                self.assertEqual(speeches, [f"len={FRAME_SIZE * 6}"])
                self.assertTrue(any(sp for _, _, sp in levels))
            finally:
                self.assertTrue(tr.stop())

    def test_pause_resets_vad_and_agc_without_stitching(self):
        segments: list[int] = []

        class ScriptedSilero:
            def __init__(self):
                self.i = 0
                self.reset_count = 0

            def reset(self):
                self.reset_count += 1

            def prob(self, frame):
                # Non-zero audio = speech, zero audio = silence.
                return 0.95 if float(np.max(np.abs(frame))) > 0.01 else 0.0

        class LenAsr(AsrEngine):
            def transcribe(self, audio, language=None):
                segments.append(len(audio))
                return AsrResult("en", f"{len(audio)}")

        cfg = AppConfig(vad_silence_ms=128, vad_min_speech_ms=64, audio_gain_enabled=True)
        with mock.patch("livetrans.audio.vad._SileroOnnx", ScriptedSilero):
            tr = Transcriber(
                cfg,
                on_speech=lambda *_a: None,
                report=lambda *_a: None,
                asr_factory=lambda _c: LenAsr(),
                capture_factory=lambda _c, _cb: _NoopCapture(),
            )
            tr.start()
            try:
                # Pre-pause: quiet speech boosts AGC gain and enters VAD speech state.
                tr._on_audio_chunk(np.full(FRAME_SIZE * 4, 0.05, dtype=np.float32))
                _wait_until(lambda: tr._vad.in_speech and tr._agc.current_gain > 1.0)
                # Pause resets VAD buffer and AGC gain cleanly on the _vad_worker thread.
                tr.set_paused(True)
                _wait_until(lambda: not tr._vad.in_speech and tr._agc.current_gain == 1.0)
                self.assertGreaterEqual(tr._vad._model.reset_count, 1)
                # Resume and speak a new 5-frame utterance followed by silence.
                tr.set_paused(False)
                tr._on_audio_chunk(np.full(FRAME_SIZE * 5, 0.2, dtype=np.float32))
                tr._on_audio_chunk(np.zeros(FRAME_SIZE * 6, dtype=np.float32))
                _wait_until(lambda: len(segments) == 1)
                # Must hold only post-resume speech (+2 tail frames), never pre-pause audio.
                self.assertEqual(segments[0], FRAME_SIZE * 7)
            finally:
                self.assertTrue(tr.stop())

    def test_abort_closes_engine_before_joining_hung_asr_worker(self):
        entered = threading.Event()
        unblock = threading.Event()

        class HungAsr(AsrEngine):
            def transcribe(self, audio, language=None):
                entered.set()
                unblock.wait(timeout=30.0)
                raise RuntimeError("aborted by close")

            def close(self):
                unblock.set()

        class EmitVad:
            def __init__(self, on_segment, **_kw):
                self._cb = on_segment

            def feed(self, chunk):
                self._cb(chunk)

        tr = Transcriber(
            AppConfig(),
            on_speech=lambda *_a: None,
            report=lambda *_a: None,
            asr_factory=lambda _c: HungAsr(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=EmitVad,
        )
        tr.start()
        tr._on_audio_chunk(np.ones(1600, dtype=np.float32))
        self.assertTrue(entered.wait(2.0))
        started = time.monotonic()
        tr.request_stop()
        self.assertTrue(tr.wait_stopped(2.0))
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertTrue(unblock.is_set())

    def test_audio_ready_event_deduplicated_across_chunks(self):
        reports: list[tuple] = []
        fail_once = {"flag": True}

        class FlakyVad:
            def __init__(self, on_segment, **_kw):
                self.calls = 0

            def feed(self, _chunk):
                self.calls += 1
                if self.calls == 5 and fail_once["flag"]:
                    fail_once["flag"] = False
                    raise RuntimeError("transient vad error")

        tr = Transcriber(
            AppConfig(audio_gain_enabled=False),
            on_speech=lambda *_a: None,
            report=lambda *args: reports.append(args),
            asr_factory=lambda _c: mock.Mock(spec=AsrEngine, supports_live_draft=False),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=FlakyVad,
        )
        tr.start()
        try:
            for _ in range(10):
                tr._on_audio_chunk(np.ones(320, dtype=np.float32) * 0.1)
            _wait_until(lambda: tr._vad.calls == 10)
        finally:
            self.assertTrue(tr.stop())

        audio_events = [
            (st, err if err else None) for stage, st, *err in reports if stage == "audio"
        ]
        # loading -> ready (once on start) -> error (chunk 5) -> ready (once on recovery).
        self.assertEqual(
            audio_events,
            [("loading", None), ("ready", None), ("error", ["RuntimeError"]), ("ready", None)],
        )

    def test_stale_draft_cleared_even_when_next_draft_is_staged(self):
        drafts: list[str] = []
        final_started = threading.Event()
        release_final = threading.Event()

        class GatedAsr(AsrEngine):
            supports_live_draft = True

            def __init__(self):
                self.draft_n = 0

            def transcribe_draft(self, audio, language=None):
                self.draft_n += 1
                return AsrResult("en", f"draft-{self.draft_n}")

            def transcribe(self, audio, language=None):
                final_started.set()
                release_final.wait(timeout=3.0)
                return AsrResult("en", "")  # suppressed hallucination

        class ManualVad:
            def __init__(self, on_segment, on_draft=None, **_kw):
                self.on_segment = on_segment
                self.on_draft = on_draft

            def feed(self, _chunk):
                pass

        tr = Transcriber(
            AppConfig(audio_gain_enabled=False),
            on_speech=lambda *_a: None,
            report=lambda *_a: None,
            asr_factory=lambda _c: GatedAsr(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=ManualVad,
            on_draft=lambda r: drafts.append(r.text),
        )
        tr.start()
        try:
            # Utterance 1 displays draft-1.
            tr._vad.on_draft(np.ones(1600, dtype=np.float32))
            _wait_until(lambda: drafts == ["draft-1"])
            # Utterance 1 ends and enters transcribe(); while blocked, Utterance 2 stages a draft.
            tr._vad.on_segment(np.ones(1600, dtype=np.float32))
            self.assertTrue(final_started.wait(2.0))
            tr._vad.on_draft(np.ones(1600, dtype=np.float32))
            # Unblock Utterance 1's empty final -> must clear stale draft-1 before draft-2 renders!
            release_final.set()
            _wait_until(lambda: drafts == ["draft-1", "", "draft-2"])
        finally:
            self.assertTrue(tr.stop())

    def test_live_level_metering_is_throttled_and_paused_safe(self):
        levels: list[tuple[float, float, bool]] = []

        class StubVad:
            in_speech = True
            last_prob = 0.77

            def __init__(self, on_segment, **_kw):
                self.calls = 0

            def feed(self, _chunk):
                self.calls += 1

        tr = Transcriber(
            AppConfig(audio_gain_enabled=False),
            on_speech=lambda *_a: None,
            report=lambda *_a: None,
            asr_factory=lambda _c: mock.Mock(spec=AsrEngine, supports_live_draft=False),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=StubVad,
            on_level=lambda rms_db, p, sp: levels.append((rms_db, p, sp)),
        )
        tr.start()
        try:
            for _ in range(12):
                tr._on_audio_chunk(np.full(160, 0.1, dtype=np.float32))
            _wait_until(lambda: tr._vad.calls == 12)
            # All 12 chunks arrived within <100ms, so throttling limits emission to 1 sample.
            self.assertEqual(len(levels), 1)
            rms_db, prob, in_speech = levels[0]
            self.assertAlmostEqual(rms_db, -20.0, delta=0.2)
            self.assertAlmostEqual(prob, 0.77, places=3)
            self.assertTrue(in_speech)

            time.sleep(0.12)
            tr.set_paused(True)
            tr._on_audio_chunk(np.full(160, 0.5, dtype=np.float32))
            time.sleep(0.05)
            self.assertEqual(len(levels), 1)
        finally:
            self.assertTrue(tr.stop())

    def test_idle_silent_level_reset_emits_once_when_not_in_speech(self):
        levels: list[tuple[float, float, bool]] = []

        class NonSpeechVad:
            in_speech = False
            last_prob = 0.05

            def __init__(self, on_segment, **_kw):
                self.calls = 0

            def feed(self, _chunk):
                self.calls += 1

        tr = Transcriber(
            AppConfig(vad_silence_ms=80, audio_gain_enabled=False),
            on_speech=lambda *_a: None,
            report=lambda *_a: None,
            asr_factory=lambda _c: mock.Mock(spec=AsrEngine, supports_live_draft=False),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=NonSpeechVad,
            on_level=lambda rms_db, p, sp: levels.append((rms_db, p, sp)),
        )
        tr.start()
        try:
            tr._on_audio_chunk(np.full(160, 0.1, dtype=np.float32))
            _wait_until(lambda: len(levels) >= 2, timeout=2.0)
            self.assertGreater(levels[0][0], -30.0)
            self.assertEqual(levels[1], (-60.0, 0.0, False))
            # Stays quiet without repeating idle reset while paused in silence.
            time.sleep(0.16)
            self.assertEqual(len(levels), 2)
            # Next audio chunk re-arms the idle reset for the following pause.
            tr._on_audio_chunk(np.full(160, 0.2, dtype=np.float32))
            _wait_until(lambda: len(levels) >= 4, timeout=2.0)
            self.assertGreater(levels[2][0], -20.0)
            self.assertEqual(levels[3], (-60.0, 0.0, False))
        finally:
            self.assertTrue(tr.stop())

    def test_transcriber_reconfigure_hot_applies_vad_agc_and_live_draft(self):
        reconfigs: list[dict] = []
        drafts: list[str] = []

        class SpyVad:
            def __init__(self, on_segment, on_draft=None, **_kw):
                self.on_draft = on_draft

            def feed(self, _chunk):
                pass

            def reconfigure(self, **kw):
                reconfigs.append(kw)

        class FastAsr(AsrEngine):
            supports_live_draft = True

            def transcribe(self, audio, language=None):
                return AsrResult("en", "final")

            def transcribe_draft(self, audio, language=None):
                return AsrResult("en", "live")

        cfg = AppConfig(audio_gain_enabled=True, vad_silence_ms=350)
        cfg.asr.live_draft = False
        tr = Transcriber(
            cfg,
            on_speech=lambda *_a: None,
            report=lambda *_a: None,
            asr_factory=lambda _c: FastAsr(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=SpyVad,
            on_draft=lambda r: drafts.append(r.text),
        )
        tr.start()
        try:
            self.assertIsNotNone(tr._agc)
            # live_draft started False: draft audio is ignored.
            tr._vad.on_draft(np.ones(1600, dtype=np.float32))
            time.sleep(0.05)
            self.assertEqual(drafts, [])

            # Hot-enable live_draft, disable AGC, and update VAD thresholds.
            cfg2 = AppConfig(
                audio_gain_enabled=False,
                vad_silence_ms=600,
                vad_max_segment_s=8.0,
                vad_min_speech_ms=150,
                vad_threshold=0.55,
            )
            cfg2.asr.live_draft = True
            tr.reconfigure(cfg2)
            _wait_until(lambda: len(reconfigs) == 1 and tr._agc is None)
            self.assertEqual(
                reconfigs[0],
                {
                    "silence_ms": 600,
                    "max_segment_s": 8.0,
                    "min_speech_ms": 150,
                    "threshold": 0.55,
                },
            )
            # Now live drafts flow immediately!
            tr._vad.on_draft(np.ones(1600, dtype=np.float32))
            _wait_until(lambda: drafts == ["live"])

            # Hot-disabling live_draft clears the active draft on UI.
            cfg3 = AppConfig(audio_gain_enabled=True)
            cfg3.asr.live_draft = False
            tr.reconfigure(cfg3)
            _wait_until(lambda: drafts == ["live", ""] and tr._agc is not None)
        finally:
            self.assertTrue(tr.stop())


class SessionHardeningTests(unittest.TestCase):
    def test_session_emits_level_events_and_reconfigures_transcriber(self):
        events: list[dict] = []
        reconfigs: list[dict] = []

        class StubVad:
            in_speech = True
            last_prob = 0.6543

            def __init__(self, on_segment, **_kw):
                self.calls = 0

            def feed(self, _chunk):
                self.calls += 1

            def reconfigure(self, **kw):
                reconfigs.append(kw)

        cfg = AppConfig(audio_gain_enabled=False)
        cfg.translate.enabled = False
        session = Session(
            cfg,
            emit=events.append,
            asr_factory=lambda _c: mock.Mock(spec=AsrEngine, supports_live_draft=False),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=StubVad,
        )
        session.start()
        try:
            session._transcriber._on_audio_chunk(np.full(320, 0.1, dtype=np.float32))
            _wait_until(lambda: any(e["kind"] == "level" for e in events))
            level = next(e for e in events if e["kind"] == "level")
            self.assertAlmostEqual(level["rms_db"], -20.0, delta=0.2)
            self.assertEqual(level["vad_prob"], 0.654)
            self.assertTrue(level["in_speech"])

            cfg2 = AppConfig(vad_silence_ms=500, vad_threshold=0.5, audio_gain_enabled=False)
            cfg2.translate.enabled = False
            session.reconfigure(cfg2)
            _wait_until(lambda: len(reconfigs) == 1)
            self.assertEqual(reconfigs[0]["silence_ms"], 500)
            self.assertEqual(reconfigs[0]["threshold"], 0.5)
        finally:
            self.assertTrue(session.stop())

    def test_record_files_no_leak_when_translation_disabled_dropped_or_overflowed(self):
        events: list[dict] = []
        cfg = AppConfig()
        cfg.translate.enabled = False
        session = Session(
            cfg,
            emit=events.append,
            asr_factory=lambda _c: mock.Mock(spec=AsrEngine, supports_live_draft=False),
            capture_factory=lambda _c, _cb: _NoopCapture(),
        )
        # Translation disabled: _record_files stays empty across speeches.
        for i in range(20):
            session._on_speech(AsrResult("en", f"s{i}"), float(i), float(i + 1), f"rec-{i}")
        self.assertEqual(len(session._record_files), 0)

        # Failed submit cleans up _record_files immediately.
        class RejectStage:
            def submit(self, _u):
                return False

        session._translation = RejectStage()
        session._on_speech(AsrResult("en", "rejected"), 0.0, 1.0, "rec-r")
        self.assertEqual(len(session._record_files), 0)

        # Successful submit with drop callback / completion pops cleanly, and cap bounds to 512.
        class AcceptStage:
            def submit(self, _u):
                return True

        session._translation = AcceptStage()
        for i in range(session._MAX_RECORD_FILES + 25):
            session._on_speech(AsrResult("en", f"u{i}"), 0.0, 1.0, "rec-a")
        self.assertEqual(len(session._record_files), session._MAX_RECORD_FILES)
        oldest_seq = next(iter(session._record_files))
        session._on_translation_drop(oldest_seq)
        self.assertNotIn(oldest_seq, session._record_files)
        next_seq = next(iter(session._record_files))
        session._on_translation(Translation(next_seq, "译文"))
        self.assertNotIn(next_seq, session._record_files)

        # End-to-end check with a real failing TranslationStage invoking on_drop.
        class FailingTranslator:
            def translate(self, text, source_language="", history=None):
                raise RuntimeError("translate failed")

            def close(self):
                pass

        cfg_fail = AppConfig()
        cfg_fail.translate.enabled = True
        sess_fail = Session(
            cfg_fail,
            emit=lambda _e: None,
            asr_factory=lambda _c: mock.Mock(spec=AsrEngine, supports_live_draft=False),
            translator_factory=lambda _c: FailingTranslator(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
        )
        stage = sess_fail._start_translation(cfg_fail)
        stage._RETRY_DELAY = 0.005
        sess_fail._translation = stage
        try:
            sess_fail._on_speech(AsrResult("en", "will drop"), 0.0, 1.0, "rec-drop")
            _wait_until(lambda: len(sess_fail._record_files) == 0, timeout=2.0)
        finally:
            stage.stop()


class CloudWhisperTests(unittest.TestCase):
    def _make_cloud(self, api_key: str = "secret") -> CloudWhisper:
        proxy_vars = (
            "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
            "no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY",
        )
        clean_env = {k: v for k, v in os.environ.items() if k not in proxy_vars}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            cloud = CloudWhisper("https://api.example.com/v1", api_key, "whisper-large-v3-turbo")
        cloud._RETRY_DELAY = 0.0
        return cloud

    def test_verbose_json_extracts_language_filters_hallucinations_and_maps_yue(self):
        cloud = self._make_cloud("k")
        seen_data: list[dict] = []

        class FakeResp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "language": "japanese",
                    "text": " you Hello!",
                    "segments": [
                        {
                            "text": " you",
                            "no_speech_prob": 0.85,
                            "avg_logprob": -0.3,
                            "compression_ratio": 1.0,
                        },
                        {
                            "text": " garbage",
                            "no_speech_prob": 0.1,
                            "avg_logprob": -1.3,
                            "compression_ratio": 1.0,
                        },
                        {
                            "text": " こんにちは！",
                            "no_speech_prob": 0.05,
                            "avg_logprob": -0.2,
                            "compression_ratio": 1.0,
                        },
                    ],
                }

        class FakeClient:
            def post(self, url, data=None, files=None):
                seen_data.append(dict(data))
                return FakeResp()

            def close(self):
                pass

        cloud._client.close()
        cloud._client = FakeClient()

        res_auto = cloud.transcribe(np.zeros(1600, dtype=np.float32), language=None)
        self.assertEqual(res_auto, AsrResult(language="ja", text="こんにちは！"))
        self.assertEqual(seen_data[0]["response_format"], "verbose_json")
        self.assertNotIn("language", seen_data[0])

        # Cantonese "yue" must be mapped to "zh" for OpenAI/Groq compatibility.
        cloud.transcribe(np.zeros(1600, dtype=np.float32), language="yue")
        self.assertEqual(seen_data[1]["language"], "zh")

    def test_verbose_json_400_and_422_fallback_cached_to_json(self):
        for status in (400, 422):
            cloud = self._make_cloud("k")
            formats: list[str] = []

            class FakeResp:
                def __init__(self, code, payload):
                    self.status_code = code
                    self._payload = payload

                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise RuntimeError(f"HTTP {self.status_code}")

                def json(self):
                    return self._payload

            class FakeClient:
                def post(self, url, data=None, files=None, bad_code=status, seen=formats):
                    seen.append(data["response_format"])
                    if data["response_format"] == "verbose_json":
                        return FakeResp(bad_code, {})
                    return FakeResp(200, {"text": "fallback ok"})

                def close(self):
                    pass

            cloud._client.close()
            cloud._client = FakeClient()

            first = cloud.transcribe(np.zeros(1600, dtype=np.float32), language="en")
            second = cloud.transcribe(np.zeros(1600, dtype=np.float32), language="en")
            self.assertEqual(first, AsrResult(language="en", text="fallback ok"))
            self.assertEqual(second, AsrResult(language="en", text="fallback ok"))
            # First call falls back verbose_json -> json; second call uses cached json directly.
            self.assertEqual(formats, ["verbose_json", "json", "json"])

    def test_nan_sanitization_blank_api_key_and_transient_retry(self):
        cloud = self._make_cloud(api_key="   ")
        self.assertNotIn("Authorization", cloud._client.headers)
        cloud.close()

        # _to_wav_bytes sanitizes NaN/Inf cleanly into valid PCM16 WAV.
        wav_data = _to_wav_bytes(np.array([np.nan, np.inf, -np.inf, 0.5], dtype=np.float32))
        with wave.open(io.BytesIO(wav_data), "rb") as w:
            samples = np.frombuffer(w.readframes(4), dtype=np.int16)
        self.assertEqual(samples.tolist(), [0, 32767, -32767, 16383])

        # 503 and TransportError each retry once and succeed.
        cloud2 = self._make_cloud("k")
        calls = {"n": 0}

        class FakeResp:
            def __init__(self, code, payload):
                self.status_code = code
                self._payload = payload

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        class FlakyClient:
            def post(self, url, data=None, files=None):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise httpx.ConnectError("transient drop")
                if calls["n"] == 3:
                    return FakeResp(503, {})
                return FakeResp(200, {"language": "english", "text": "ok"})

            def close(self):
                pass

        cloud2._client.close()
        cloud2._client = FlakyClient()
        self.assertEqual(cloud2.transcribe(np.zeros(800, dtype=np.float32)), AsrResult("en", "ok"))
        self.assertEqual(calls["n"], 2)
        self.assertEqual(cloud2.transcribe(np.zeros(800, dtype=np.float32)), AsrResult("en", "ok"))
        self.assertEqual(calls["n"], 4)

    def test_loopback_sets_trust_env_false_and_remote_leaves_default(self):
        for url in (
            "http://localhost:8000/v1",
            "http://127.0.0.1:8000/v1",
            "http://[::1]:8000/v1",
        ):
            with mock.patch("livetrans.asr.whisper_cloud.httpx.Client") as mock_client:
                cw = CloudWhisper(url, "", "whisper-1")
                cw.close()
                self.assertIs(mock_client.call_args.kwargs.get("trust_env"), False)

        with mock.patch("livetrans.asr.whisper_cloud.httpx.Client") as mock_client:
            cw = CloudWhisper("https://api.example.invalid/v1", "k", "whisper-1")
            cw.close()
            self.assertNotIn("trust_env", mock_client.call_args.kwargs)


class SenseVoiceV04Tests(unittest.TestCase):
    def test_clean_cjk_spacing_punctuation_and_brackets(self):
        self.assertEqual(
            clean_cjk_spacing("你好， 世界！ 真的吗？ 是的； 第一： 第二、 第三。"),
            "你好，世界！真的吗？是的；第一：第二、第三。",
        )
        self.assertEqual(
            clean_cjk_spacing("今天 （ 测试 ） 【 标题 】 《 书名 》 「 对话 」 『 引用 』 结束"),
            "今天（测试）【标题】《书名》「对话」『引用』结束",
        )
        self.assertEqual(
            clean_cjk_spacing("（ Hello world ） and 안녕하세요 여러분"),
            "（Hello world） and 안녕하세요 여러분",
        )

    def test_decode_sensevoice_logits_separates_query_slots_from_ctc_text(self):
        # Construct logits where query slot 3 (index 3) has the SAME token ID as text frame 0
        # (index 4). Explicit slot separation must prevent slot 3 from collapsing text frame 0!
        tokens = {
            0: "<blk>",
            1: "<|zh|>",
            2: "<|NEUTRAL|>",
            3: "<|Speech|>",
            4: "你",
            5: "好",
        }
        vocab = len(tokens)
        # Frames: [slot0=<|zh|>, slot1=<|NEUTRAL|>, slot2=<|Speech|>, slot3="你",
        #          text0="你", text1="你", text2=<blk>, text3="好"]
        seq = [1, 2, 3, 4, 4, 4, 0, 5]
        logits = np.full((len(seq), vocab), -5.0, dtype=np.float32)
        for step, tok_id in enumerate(seq):
            logits[step, tok_id] = 5.0

        det_lang, event, text, mean_conf = decode_sensevoice_logits(logits, tokens)
        self.assertEqual(det_lang, "zh")
        self.assertEqual(event, "Speech")
        # Slot 3's "你" must neither duplicate into text nor swallow text frame 0's "你"!
        self.assertEqual(text, "你好")
        self.assertGreater(mean_conf, 0.99)


class ModelsAndWorkerClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "models"

    def _install_whisper(self, name: str) -> Path:
        path = models.folder(name, self.root)
        path.mkdir(parents=True, exist_ok=True)
        (path / "config.json").write_bytes(b"{}")
        (path / "model.bin").write_bytes(b"weights")
        (path / models.MARKER).write_text(json.dumps({"name": name}), "utf-8")
        return path

    def _install_sensevoice(self) -> Path:
        path = models.folder(models.SENSEVOICE_MODEL, self.root)
        path.mkdir(parents=True, exist_ok=True)
        (path / "model.int8.onnx").write_bytes(b"onnx")
        (path / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
        (path / models.MARKER).write_text(
            json.dumps({"name": models.SENSEVOICE_MODEL}), "utf-8"
        )
        return path

    def test_yue_never_selects_whisper_v1_v2(self):
        self.assertEqual(models.candidates(3000, "yue"), ([models.SENSEVOICE_MODEL], "cpu"))
        self.assertEqual(models.candidates(0, "yue"), ([models.SENSEVOICE_MODEL], "cpu"))
        self.assertEqual(
            models.candidates(8000, "yue"),
            (["large-v3-turbo", "large-v3", models.SENSEVOICE_MODEL], "cuda"),
        )
        self._install_whisper("small")
        self._install_whisper("medium")
        with mock.patch("livetrans.worker.models.detect_free_vram_mb", return_value=3000):
            with self.assertRaises(models.ModelMissing) as caught:
                models.select("auto", "auto", root=self.root, language="yue")
            self.assertEqual(str(caught.exception), models.SENSEVOICE_MODEL)
        with mock.patch("livetrans.worker.models.detect_free_vram_mb", return_value=8000):
            with self.assertRaises(models.ModelMissing) as caught_cpu:
                models.select("auto", "cpu", root=self.root, language="yue")
            self.assertEqual(str(caught_cpu.exception), models.SENSEVOICE_MODEL)

        self._install_sensevoice()
        with mock.patch("livetrans.worker.models.detect_free_vram_mb", return_value=3000):
            _, name, device, compute = models.select("auto", "auto", root=self.root, language="yue")
            self.assertEqual((name, device, compute), (models.SENSEVOICE_MODEL, "cpu", "int8"))

    def test_listing_device_cpu_reflects_cpu_recommendation(self):
        self._install_whisper("large-v3-turbo")
        self._install_sensevoice()
        with mock.patch("livetrans.worker.models.detect_free_vram_mb", return_value=8000):
            gpu_list = models.listing(root=self.root, language="auto", device="auto")
            self.assertEqual(gpu_list["recommended"], "large-v3-turbo")
            self.assertEqual(gpu_list["auto"], "large-v3-turbo")
            self.assertEqual(gpu_list["device"], "cuda")

            cpu_list = models.listing(root=self.root, language="auto", device="cpu")
            self.assertEqual(cpu_list["recommended"], models.SENSEVOICE_MODEL)
            self.assertEqual(cpu_list["auto"], models.SENSEVOICE_MODEL)
            self.assertEqual(cpu_list["device"], "cpu")

            cpu_de = models.listing(root=self.root, language="de", device="cpu")
            self.assertEqual(cpu_de["recommended"], "small")
            self.assertEqual(cpu_de["device"], "cpu")

    def test_installed_tolerates_corrupt_marker_and_atomic_marker_write(self):
        self._install_whisper("small")
        broken = models.folder("base", self.root)
        broken.mkdir(parents=True, exist_ok=True)
        (broken / "config.json").write_bytes(b"{}")
        (broken / "model.bin").write_bytes(b"weights")
        (broken / models.MARKER).write_text("{corrupt json", encoding="utf-8")

        self.assertFalse(models.is_installed(broken))
        with self.assertLogs("livetrans_stt.models", "WARNING"):
            items = models.installed(self.root)
        self.assertEqual([item["name"] for item in items], ["small"])

        models._write_marker_atomic(broken, {"name": "base", "repo": "Systran/faster-whisper-base"})
        self.assertTrue(models.is_installed(broken))
        self.assertEqual(list(broken.glob("*.tmp")), [])
        self.assertEqual([item["name"] for item in models.installed(self.root)], ["base", "small"])

    def test_worker_client_log_rotation_and_concurrent_close_safety(self):
        cfg_dir = Path(self.tmp.name) / "cfg"
        cfg_dir.mkdir(parents=True)
        log_path = cfg_dir / "worker.log"
        log_path.write_bytes(b"x" * (WORKER_LOG_MAX_BYTES + 128))

        with mock.patch("livetrans.worker.client.config_dir", return_value=cfg_dir):
            handle = _open_worker_log()
            try:
                handle.write(b"new\n")
                handle.flush()
            finally:
                handle.close()

        self.assertTrue((cfg_dir / "worker.log.1").is_file())
        self.assertEqual((cfg_dir / "worker.log.1").stat().st_size, WORKER_LOG_MAX_BYTES + 128)
        self.assertEqual(log_path.read_bytes(), b"new\n")

        # Concurrent _close_log() calls must never race or raise.
        wp = WorkerProcess()
        wp._log = open(log_path, "ab")
        errors: list[Exception] = []
        barrier = threading.Barrier(8)

        def closer():
            try:
                barrier.wait()
                wp._close_log()
            except Exception as err:
                errors.append(err)

        threads = [threading.Thread(target=closer) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5.0)
        self.assertEqual(errors, [])
        self.assertIsNone(wp._log)

    def test_worker_server_forwards_device_to_models_listing(self):
        requests = io.BytesIO()
        write_frame(requests, {"op": "models", "id": 1, "cuda": True, "language": "zh",
                               "device": "cpu"})
        write_frame(requests, {"op": "shutdown"})
        requests.seek(0)
        replies = io.BytesIO()
        seen = {}

        class FakeModels:
            ModelMissing = models.ModelMissing

            def models_dir(self):
                return self.root

            def listing(self, cuda=True, language=None, device="auto"):
                seen.update(cuda=cuda, language=language, device=device)
                return {
                    "dir": "/models",
                    "installed": [],
                    "recommended": models.SENSEVOICE_MODEL,
                    "auto": "",
                    "device": device,
                    "writable": True,
                }

        fake_models = FakeModels()
        fake_models.root = self.root
        self.assertEqual(serve(requests, replies, models=fake_models), 0)
        replies.seek(0)
        read_frame(replies)  # hello
        reply = read_frame(replies)[0]
        self.assertEqual(seen, {"cuda": True, "language": "zh", "device": "cpu"})
        self.assertEqual(reply["device"], "cpu")

    def test_worker_process_closes_log_and_pipes_on_eof_and_bad_handshake(self):
        cfg_dir = Path(self.tmp.name) / "cfg_eof"
        cfg_dir.mkdir(parents=True)

        class FakeProc:
            def __init__(self, stdout_bytes: bytes, returncode: int | None = 1):
                self.pid = 4242
                self._rc = returncode
                self.killed = False
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(stdout_bytes)

            def poll(self):
                return self._rc

            def kill(self):
                self.killed = True
                self._rc = -9

            def wait(self, timeout=None):
                return self._rc

        # Case 1: worker exits immediately before hello (reply is None).
        proc_eof = FakeProc(b"", returncode=2)
        with mock.patch("livetrans.worker.client.config_dir", return_value=cfg_dir):
            wp = WorkerProcess(popen=lambda *_a, **_kw: proc_eof)
            with self.assertRaises(WorkerError) as caught:
                wp.start()
        self.assertEqual(caught.exception.kind, "WorkerExited")
        self.assertIsNone(wp._log)
        self.assertTrue(proc_eof.stdin.closed)
        self.assertTrue(proc_eof.stdout.closed)

        # Case 2: incompatible hello protocol frame closes log and kills worker.
        bad_hello = io.BytesIO()
        write_frame(bad_hello, {"type": "hello", "version": 999})
        proc_bad = FakeProc(bad_hello.getvalue(), returncode=None)
        with mock.patch("livetrans.worker.client.config_dir", return_value=cfg_dir):
            wp2 = WorkerProcess(popen=lambda *_a, **_kw: proc_bad)
            with self.assertRaises(WorkerError):
                wp2.start()
        self.assertTrue(proc_bad.killed)
        self.assertIsNone(wp2._log)
        self.assertTrue(proc_bad.stdin.closed)
        self.assertTrue(proc_bad.stdout.closed)


if __name__ == "__main__":
    unittest.main()
