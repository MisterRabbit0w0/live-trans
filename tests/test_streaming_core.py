"""Offline regression tests for v0.3 real-time streaming core capabilities:

- Pure-ONNX SenseVoice feature extraction, CJK spacing cleanup & hallucination gate
- Whisper hallucination gate & 2-strike language hysteresis
- Live draft VAD emission, strict final priority, stale draft discard & slow-engine guard
- SSE streaming translation, <think> chunk stripping & concurrent ordered history watermark
- SubtitleBuffer draft/streaming rows & non-destructive click-through toggle
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from livetrans.app.controller import AppController
from livetrans.app.loop import Loop
from livetrans.app.subtitles import DRAFT_ROW_ID, SubtitleBuffer
from livetrans.asr.base import AsrEngine, AsrResult
from livetrans.audio.vad import FRAME_SIZE, VadSegmenter
from livetrans.config import AppConfig, TranslateConfig
from livetrans.events import Utterance
from livetrans.record.transcript import Recorder, load_transcript
from livetrans.session import Session
from livetrans.translate.base import Translator
from livetrans.translate.openai_compat import OpenAICompatTranslator, _ThinkStripper
from livetrans.translate.stage import TranslationStage
from livetrans.worker.engine import WhisperEngine, filter_whisper_segments
from livetrans.worker.sensevoice import (
    apply_lfr,
    clean_cjk_spacing,
    filter_sensevoice_output,
    kaldi_fbank,
)


class SenseVoiceUnitTests(unittest.TestCase):
    def test_kaldi_fbank_and_lfr_produce_finite_560d_features(self):
        rng = np.random.default_rng(0)
        audio = rng.normal(0.0, 0.05, 16000).astype(np.float32)
        fb = kaldi_fbank(audio, scale_to_int16=True)
        self.assertEqual(fb.shape[1], 80)
        self.assertGreater(fb.shape[0], 90)
        self.assertTrue(np.all(np.isfinite(fb)))
        lfr = apply_lfr(fb, lfr_m=7, lfr_n=6)
        self.assertEqual(lfr.shape[1], 560)
        self.assertTrue(np.all(np.isfinite(lfr)))

        # Very short audio (< 1 frame) pads safely instead of crashing.
        tiny = kaldi_fbank(np.zeros(100, dtype=np.float32))
        self.assertEqual(tiny.shape, (1, 80))

    def test_clean_cjk_spacing_strips_cjk_gaps_and_keeps_english_and_korean_spaces(self):
        self.assertEqual(
            clean_cjk_spacing("今日は みん なと一緒 に 新しい ボス に 。"),
            "今日はみんなと一緒に新しいボスに。",
        )
        self.assertEqual(
            clean_cjk_spacing("Now I want to return to the conservation of energy."),
            "Now I want to return to the conservation of energy.",
        )
        # Korean Hangul requires genuine word spacing (띄어쓰기).
        self.assertEqual(
            clean_cjk_spacing("안녕하세요 여러분 오늘 방송 시작합니다"),
            "안녕하세요 여러분 오늘 방송 시작합니다",
        )

    def test_kaldi_fbank_sanitizes_nan_inf_and_2d_audio(self):
        bad = np.array([[np.nan, np.inf, -np.inf, 0.25] * 200], dtype=np.float32)
        fb = kaldi_fbank(bad)
        self.assertEqual(fb.shape[1], 80)
        self.assertTrue(np.all(np.isfinite(fb)))

    def test_filter_sensevoice_output_suppresses_hallucinations_and_keeps_bgm_speech(self):
        self.assertEqual(filter_sensevoice_output("anything", "nospeech", "Speech", 0.99), "")
        self.assertEqual(filter_sensevoice_output("anything", "en", "Speech", float("nan")), "")
        self.assertEqual(filter_sensevoice_output("...", "en", "Speech", 0.95), "")
        self.assertEqual(filter_sensevoice_output("I.", "en", "BGM", 0.80), "")
        self.assertEqual(filter_sensevoice_output("그.", "ko", "Speech", 0.40), "")
        # High-confidence short words over BGM must survive.
        self.assertEqual(filter_sensevoice_output("好的", "zh", "BGM", 0.94), "好的")
        self.assertEqual(filter_sensevoice_output("やばい", "ja", "BGM", 0.91), "やばい")
        self.assertEqual(
            filter_sensevoice_output("Let's fight this boss!", "en", "BGM", 0.72),
            "Let's fight this boss!",
        )


class WhisperGuardTests(unittest.TestCase):
    def test_filter_whisper_segments_drops_low_confidence_hallucinations(self):
        segs = [
            SimpleNamespace(
                text=" you", no_speech_prob=0.85, avg_logprob=-0.82, compression_ratio=0.27
            ),
            SimpleNamespace(
                text=" loop", no_speech_prob=0.10, avg_logprob=-0.20, compression_ratio=3.1
            ),
            SimpleNamespace(
                text=" garbage", no_speech_prob=0.10, avg_logprob=-1.20, compression_ratio=0.9
            ),
            SimpleNamespace(
                text=" Hello chat!",
                no_speech_prob=0.04,
                avg_logprob=-0.18,
                compression_ratio=0.95,
            ),
        ]
        self.assertEqual(filter_whisper_segments(segs), "Hello chat!")

    def test_two_strike_hysteresis_resists_single_accent_flip_but_allows_codeswitch(self):
        engine = object.__new__(WhisperEngine)
        engine._confirmed_lang = None
        engine._pending_flip = None

        # First confident English detection establishes session language.
        lang, _ = engine._apply_hysteresis([("<|en|>", 0.90), ("<|nl|>", 0.05)], update_state=True)
        self.assertEqual(lang, "en")

        # Single accented segment leans Dutch (0.75 vs en 0.18) -> held at English.
        lang, _ = engine._apply_hysteresis([("<|nl|>", 0.75), ("<|en|>", 0.18)], update_state=True)
        self.assertEqual(lang, "en")

        # Second consecutive Dutch segment confirms the switch.
        lang, _ = engine._apply_hysteresis([("<|nl|>", 0.76), ("<|en|>", 0.16)], update_state=True)
        self.assertEqual(lang, "nl")

        # Clear high-confidence code-switch (>= 0.92, old < 0.05) switches immediately.
        lang, _ = engine._apply_hysteresis([("<|ja|>", 0.98), ("<|nl|>", 0.01)], update_state=True)
        self.assertEqual(lang, "ja")

        # Low-confidence same-language segment clears stale _pending_flip so later glitch
        # does not trigger a false non-consecutive 2nd strike.
        lang, _ = engine._apply_hysteresis([("<|en|>", 0.72), ("<|ja|>", 0.20)], update_state=True)
        self.assertEqual(lang, "ja")
        self.assertEqual(engine._pending_flip, "en")
        lang, _ = engine._apply_hysteresis([("<|ja|>", 0.58), ("<|en|>", 0.30)], update_state=True)
        self.assertEqual(lang, "ja")
        self.assertIsNone(engine._pending_flip)
        lang, _ = engine._apply_hysteresis([("<|en|>", 0.72), ("<|ja|>", 0.20)], update_state=True)
        self.assertEqual(lang, "ja")

    def test_whisper_hotwords_not_duplicated_and_explicit_lang_uses_greedy_single_pass(self):
        # NaN stats must be dropped by filter_whisper_segments.
        self.assertEqual(
            filter_whisper_segments([
                SimpleNamespace(
                    text=" bad",
                    no_speech_prob=float("nan"),
                    avg_logprob=-0.2,
                    compression_ratio=1.0,
                )
            ]),
            "",
        )

        calls: list[dict] = []

        class FakeModel:
            def transcribe(self, audio, **kwargs):
                calls.append(kwargs)
                seg = SimpleNamespace(
                    text=" ComfyUI workflow",
                    no_speech_prob=0.05,
                    avg_logprob=-0.2,
                    compression_ratio=1.0,
                )
                return [seg], SimpleNamespace(language="en", language_probability=0.95)

        engine = object.__new__(WhisperEngine)
        engine._model = FakeModel()
        engine.device = "cpu"
        engine.model_name = "small"
        engine._hotwords = "ComfyUI, Elden Ring"
        engine._confirmed_lang = None
        engine._pending_flip = None
        engine._last_prompt = "previous text"
        engine._last_prompt_lang = "en"

        # Tiny audio short-circuits cleanly.
        self.assertEqual(
            engine.transcribe(np.zeros(100, dtype=np.float32), language="en"),
            ("en", ""),
        )
        self.assertEqual(calls, [])

        lang, text = engine.transcribe(np.zeros(1600, dtype=np.float32), language="en")
        self.assertEqual((lang, text), ("en", "ComfyUI workflow"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["initial_prompt"], "previous text")
        self.assertEqual(calls[0]["hotwords"], "ComfyUI, Elden Ring")
        self.assertEqual(calls[0]["best_of"], 1)
        self.assertEqual(calls[0]["temperature"], 0.0)


class LiveDraftPipelineTests(unittest.TestCase):
    def test_vad_emits_drafts_during_speech_and_clears_counter_on_emit(self):
        finals: list[np.ndarray] = []
        drafts: list[np.ndarray] = []
        probs = [0.9] * 40 + [0.0] * 15  # 1.28s speech + 0.48s silence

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
                on_segment=finals.append,
                on_draft=drafts.append,
                silence_ms=350,
                draft_interval_ms=320,
                draft_min_ms=320,
            )
            vad.feed(np.zeros(FRAME_SIZE * len(probs), dtype=np.float32))
        self.assertGreaterEqual(len(drafts), 2)
        self.assertEqual(len(finals), 1)

    def test_session_emits_draft_and_sse_partial_without_polluting_jsonl(self):
        class StreamingAsr(AsrEngine):
            supports_live_draft = True

            def transcribe_draft(self, audio, language=None):
                return AsrResult(language="en", text="Hello live...")

            def transcribe(self, audio, language=None):
                return AsrResult(language="en", text="Hello live stream!")

        class StreamingTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                return "你好直播间！"

            def translate_stream(self, text, source_language="", history=None, *,
                                 on_delta=None, inflight_prev=None):
                if on_delta is not None:
                    on_delta("你好")
                    time.sleep(0.06)
                    on_delta("你好直播间！")
                return "你好直播间！"

        class ScriptedVad:
            def __init__(self, on_segment, on_draft=None, **_kwargs):
                self._on_segment = on_segment
                self._on_draft = on_draft
                self._count = 0

            def feed(self, chunk):
                self._count += 1
                if self._count == 1 and self._on_draft is not None:
                    self._on_draft(chunk)
                elif self._count == 2:
                    self._on_segment(chunk)

            def finish(self):
                pass

        class ScriptedCapture:
            device_name = "test"

            def __init__(self, cb):
                self._cb = cb

            def start(self):
                def run():
                    self._cb(np.ones(1600, dtype=np.float32) * 0.1)
                    time.sleep(0.15)
                    self._cb(np.ones(3200, dtype=np.float32) * 0.1)

                threading.Thread(target=run, daemon=True).start()

            def stop(self):
                return True

        events: list[dict] = []
        with tempfile.TemporaryDirectory() as td:
            recorder = Recorder(Path(td))
            cfg = AppConfig()
            cfg.record.enabled = True
            cfg.asr.live_draft = True
            session = Session(
                cfg,
                emit=events.append,
                recorder=recorder,
                asr_factory=lambda _c: StreamingAsr(),
                translator_factory=lambda _c: StreamingTranslator(),
                capture_factory=lambda _c, cb: ScriptedCapture(cb),
                vad_factory=ScriptedVad,
            )
            try:
                session.start()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not any(
                    e["kind"] == "translation" for e in events
                ):
                    time.sleep(0.02)
                self.assertTrue(session.stop())
            finally:
                recorder.close()
            files = list(Path(td).glob("*.jsonl"))
            self.assertEqual(len(files), 1)
            data = load_transcript(files[0])

        kinds = [e["kind"] for e in events]
        self.assertIn("draft", kinds)
        self.assertIn("translation_partial", kinds)
        self.assertIn("entry", kinds)
        self.assertIn("translation", kinds)
        # Disk record holds ONLY final committed utterances & final translations.
        self.assertEqual(len(data["entries"]), 1)
        self.assertEqual(data["entries"][0]["text"], "Hello live stream!")
        self.assertEqual(data["entries"][0]["translation"], "你好直播间！")

    def test_empty_final_clears_active_draft_and_slow_engine_disables_draft(self):
        from livetrans.transcriber import Transcriber

        drafts_seen: list[str] = []
        speeches: list[str] = []

        class SuppressFinalAsr(AsrEngine):
            supports_live_draft = True

            def transcribe_draft(self, audio, language=None):
                return AsrResult(language="en", text="BGM stub...")

            def transcribe(self, audio, language=None):
                return AsrResult(language="en", text="")

        class TwoStepVad:
            def __init__(self, on_segment, on_draft=None, **_kwargs):
                self._on_segment = on_segment
                self._on_draft = on_draft
                self._step = 0

            def feed(self, chunk):
                self._step += 1
                if self._step == 1 and self._on_draft is not None:
                    self._on_draft(chunk)
                elif self._step == 2:
                    self._on_segment(chunk)

            def finish(self):
                pass

        class Capture:
            device_name = "test"

            def __init__(self, cb):
                self._cb = cb

            def start(self):
                def run():
                    self._cb(np.ones(1600, dtype=np.float32) * 0.1)
                    time.sleep(0.15)
                    self._cb(np.ones(1600, dtype=np.float32) * 0.1)

                threading.Thread(target=run, daemon=True).start()

            def stop(self):
                return True

        tr = Transcriber(
            AppConfig(),
            on_speech=lambda r, *_a: speeches.append(r.text),
            report=lambda *_a: None,
            asr_factory=lambda _c: SuppressFinalAsr(),
            capture_factory=lambda _c, cb: Capture(cb),
            vad_factory=TwoStepVad,
            on_draft=lambda r: drafts_seen.append(r.text),
        )
        tr.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and drafts_seen != ["BGM stub...", ""]:
            time.sleep(0.02)
        self.assertTrue(tr.stop())
        self.assertEqual(drafts_seen, ["BGM stub...", ""])
        self.assertEqual(speeches, [])

        # Slow engine (supports_live_draft=False) must never receive draft calls.
        slow_draft_calls = 0

        class SlowAsr(AsrEngine):
            supports_live_draft = False

            def transcribe_draft(self, audio, language=None):
                nonlocal slow_draft_calls
                slow_draft_calls += 1
                return AsrResult(language="en", text="should not run")

            def transcribe(self, audio, language=None):
                return AsrResult(language="en", text="final only")

        slow_drafts: list[str] = []
        tr2 = Transcriber(
            AppConfig(),
            on_speech=lambda r, *_a: speeches.append(r.text),
            report=lambda *_a: None,
            asr_factory=lambda _c: SlowAsr(),
            capture_factory=lambda _c, cb: Capture(cb),
            vad_factory=TwoStepVad,
            on_draft=lambda r: slow_drafts.append(r.text),
        )
        tr2.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not speeches:
            time.sleep(0.02)
        self.assertTrue(tr2.stop())
        self.assertEqual(slow_draft_calls, 0)
        self.assertEqual(slow_drafts, [])
        self.assertEqual(speeches, ["final only"])


class OrderedSSETranslationTests(unittest.TestCase):
    def test_think_stripper_handles_chunk_boundaries_and_prefilled_close(self):
        s = _ThinkStripper()
        out = []
        for chunk in ("<th", "ink>internal", " thoughts</th", "ink>你好", "世界"):
            out.append(s.feed(chunk))
        self.assertEqual(s.finish(), "你好世界")
        self.assertNotIn("internal", "".join(out))

        # Prefilled <think> templates emit reasoning followed only by </think>.
        s2 = _ThinkStripper()
        s2.feed("internal reasoning</th")
        after_close = s2.feed("ink>最终译文")
        self.assertEqual(after_close, "最终译文")
        self.assertEqual(s2.finish(), "最终译文")

    def test_build_messages_keeps_single_leading_system_message(self):
        tr = OpenAICompatTranslator("http://localhost:11434/v1", "k", "m", "中文")
        try:
            msgs = tr._build_messages(
                "second sentence",
                source_language="en",
                history=[("en", "zero", "第零句")],
                inflight_prev=("en", "first sentence"),
            )
        finally:
            tr.close()
        roles = [m["role"] for m in msgs]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertIn("first sentence", msgs[0]["content"])

    def test_sse_mid_stream_error_raises_and_422_retries_without_enable_thinking(self):
        class FakeStreamResp:
            def __init__(self, status_code, lines=None, content_type="text/event-stream"):
                self.status_code = status_code
                self._lines = lines or []
                self.headers = {"content-type": content_type}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def iter_lines(self):
                yield from self._lines

        class ErrorClient:
            def __init__(self):
                self.calls = 0

            def stream(self, method, url, json=None):
                self.calls += 1
                if "enable_thinking" in json:
                    return FakeStreamResp(422)
                return FakeStreamResp(200, [
                    'data: {"choices":[{"delta":{"content":"半句"}}]}',
                    'data: {"error":{"message":"rate limit"}}',
                ])

            def close(self):
                pass

        tr = OpenAICompatTranslator("http://localhost:11434/v1", "k", "m", "中文")
        tr._client.close()
        tr._client = ErrorClient()
        with self.assertRaises(RuntimeError):
            tr.translate_stream("Hello", source_language="en")
        self.assertEqual(tr._client.calls, 2)

    def test_openai_compat_translate_stream_and_400_fallback(self):
        class FakeStreamResp:
            def __init__(self, status_code, lines=None, content_type="text/event-stream"):
                self.status_code = status_code
                self._lines = lines or []
                self.headers = {"content-type": content_type}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def iter_lines(self):
                yield from self._lines

        seen_bodies: list[dict] = []

        class FakeClient:
            def stream(self, method, url, json=None):
                seen_bodies.append(dict(json))
                if "enable_thinking" in json:
                    return FakeStreamResp(400)
                return FakeStreamResp(200, [
                    'data: {"choices":[{"delta":{"content":"<think>hmm"}}]}',
                    'data: {"choices":[{"delta":{"content":"</think>你好"}}]}',
                    'data: {"choices":[{"delta":{"content":"，直播间"}}]}',
                    "data: [DONE]",
                ])

            def close(self):
                pass

        tr = OpenAICompatTranslator("http://localhost:11434/v1", "k", "m", "中文")
        tr._client.close()
        tr._client = FakeClient()
        deltas: list[str] = []
        result = tr.translate_stream(
            "Hello stream",
            source_language="en",
            inflight_prev=("en", "Welcome everyone"),
            on_delta=deltas.append,
        )
        self.assertEqual(result, "你好，直播间")
        self.assertEqual(deltas, ["你好", "你好，直播间"])
        self.assertEqual(len(seen_bodies), 2)
        self.assertTrue(seen_bodies[1]["stream"])
        self.assertNotIn("enable_thinking", seen_bodies[1])
        self.assertTrue(any("Welcome everyone" in m["content"] for m in seen_bodies[1]["messages"]))

    def test_concurrent_workers_order_history_and_pass_inflight_prev_without_stall(self):
        u1_started = threading.Event()
        release_u1 = threading.Event()
        calls: list[dict] = []
        lock = threading.Lock()

        class OutOfOrderStreamTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                return f"T:{text}"

            def translate_stream(self, text, source_language="", history=None, *,
                                 on_delta=None, inflight_prev=None):
                with lock:
                    calls.append({
                        "text": text,
                        "history": list(history or []),
                        "inflight_prev": inflight_prev,
                    })
                if text == "first":
                    u1_started.set()
                    release_u1.wait(timeout=3.0)
                if text == "fail_me":
                    raise RuntimeError("boom")
                return f"T:{text}"

        received = []
        stage = TranslationStage(
            TranslateConfig(target_language="中文"),
            on_translation=received.append,
            report=lambda *_a: None,
            translator_factory=lambda _c: OutOfOrderStreamTranslator(),
        )
        stage._RETRY_DELAY = 0.01
        stage.start()
        try:
            stage.submit(Utterance(1, "first", "en", 0.0, 1.0))
            self.assertTrue(u1_started.wait(timeout=2.0))
            # Submit #2 while #1 is still in flight -> #2 finishes BEFORE #1!
            stage.submit(Utterance(2, "second", "en", 1.0, 2.0))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not any(t.seq == 2 for t in received):
                time.sleep(0.01)
            # #2 must have received #1 as inflight_prev!
            c2 = next(c for c in calls if c["text"] == "second")
            self.assertEqual(c2["inflight_prev"], ("en", "first"))
            # History must NOT yet commit #2 ahead of #1.
            self.assertEqual(stage._history_snapshot(), [])
            release_u1.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(received) < 2:
                time.sleep(0.01)
            # Now history commits strictly in monotonic order: [first, second]!
            self.assertEqual(
                [h[1] for h in stage._history_snapshot()],
                ["first", "second"],
            )
            # A failing utterance (#3) must NOT stall subsequent utterance (#4) from committing!
            stage.submit(Utterance(3, "fail_me", "en", 2.0, 3.0))
            stage.submit(Utterance(4, "fourth", "en", 3.0, 4.0))
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and len(stage._history_snapshot()) < 3:
                time.sleep(0.02)
            self.assertEqual(
                [h[1] for h in stage._history_snapshot()],
                ["first", "second", "fourth"],
            )
        finally:
            stage.stop()

    def test_rapid_submit_never_deadlocks_watermark_and_failed_stream_clears_partial(self):
        class FastAndFailingTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                return f"T:{text}"

            def translate_stream(self, text, source_language="", history=None, *,
                                 on_delta=None, inflight_prev=None):
                if text == "partial_fail":
                    if on_delta is not None:
                        on_delta("半截译文")
                    raise RuntimeError("mid-stream disconnect")
                if text == "empty_output":
                    return "   "
                return f"T:{text}"

        partials: list[tuple[int, str]] = []
        finals: list[tuple[int, str]] = []
        stage = TranslationStage(
            TranslateConfig(target_language="中文"),
            on_translation=lambda t: finals.append((t.seq, t.text)),
            report=lambda *_a: None,
            translator_factory=lambda _c: FastAndFailingTranslator(),
            on_partial=lambda t: partials.append((t.seq, t.text)),
        )
        stage._RETRY_DELAY = 0.005
        stage.start()
        try:
            for seq in range(1, 31):
                stage.submit(Utterance(seq, f"u{seq}", "en", float(seq), float(seq) + 0.5))
            stage.submit(Utterance(31, "partial_fail", "en", 31.0, 31.5))
            stage.submit(Utterance(32, "empty_output", "en", 32.0, 32.5))
            stage.submit(Utterance(33, "after_failures", "en", 33.0, 33.5))
            self.assertTrue(stage.stop())
        finally:
            if not stage.stopped:
                stage.stop()

        # Watermark must drain completely with zero leak and no empty strings in history.
        self.assertEqual(len(stage._pending_order), 0)
        self.assertEqual(len(stage._completed), 0)
        self.assertEqual(
            [h[1] for h in stage._history_snapshot()],
            ["u29", "u30", "after_failures"],
        )
        # Failed stream that emitted a partial must emit "" to clear stuck streaming state.
        seq31_partials = [txt for seq, txt in partials if seq == 31]
        self.assertGreaterEqual(len(seq31_partials), 2)
        self.assertEqual(seq31_partials[0], "半截译文")
        self.assertEqual(seq31_partials[-1], "")


class SubtitleBufferAndClickThroughTests(unittest.TestCase):
    def test_subtitle_buffer_draft_and_streaming_states(self):
        buf = SubtitleBuffer(2)
        buf.set_draft("Hello live", "en")
        self.assertEqual(len(buf.rows()), 1)
        self.assertEqual(buf.rows()[0]["id"], DRAFT_ROW_ID)
        self.assertTrue(buf.rows()[0]["draft"])

        buf.add(1, "Hello live stream", "en")
        self.assertEqual(len(buf.rows()), 1)
        self.assertFalse(buf.rows()[0]["draft"])
        self.assertFalse(buf.rows()[0]["streaming"])

        buf.translate_partial(1, "你好")
        self.assertEqual(buf.rows()[0]["translation"], "你好")
        self.assertTrue(buf.rows()[0]["streaming"])

        buf.translate(1, "你好直播间")
        self.assertEqual(buf.rows()[0]["translation"], "你好直播间")
        self.assertFalse(buf.rows()[0]["streaming"])

        # Empty partial clears stuck streaming flag & partial text; clear_streaming resets all rows.
        buf.translate_partial(1, "半句")
        self.assertTrue(buf.rows()[0]["streaming"])
        buf.translate_partial(1, "")
        self.assertEqual(buf.rows()[0]["translation"], "")
        self.assertFalse(buf.rows()[0]["streaming"])
        buf.translate_partial(1, "流式")
        buf.clear_streaming()
        self.assertFalse(buf.rows()[0]["streaming"])

    def test_controller_draft_pause_guard_startup_sync_and_click_through_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = AppConfig()
            cfg.subtitle.click_through = True
            loop = Loop()
            changes = []
            controller = AppController(
                cfg, cfg_path, loop=loop, on_change=lambda: changes.append(1)
            )
            try:
                controller.startup()
                self.assertGreaterEqual(len(changes), 1)
                # Non-empty draft ignored when not running.
                controller._runtime_event(
                    controller._generation,
                    {"kind": "draft", "original": "stale", "language": "en"},
                )
                self.assertEqual(controller.subtitles.rows(), [])
                # Failed event clears active draft & streaming flag.
                controller._state = "running"
                controller.subtitles.add(1, "hello", "en")
                controller.subtitles.translate_partial(1, "你")
                controller.subtitles.set_draft("speaking", "en")
                controller._runtime_event(controller._generation, {"kind": "failed"})
                self.assertEqual(len(controller.subtitles.rows()), 1)
                self.assertFalse(controller.subtitles.rows()[0]["streaming"])
                # Save failure rolls back persisted click-through snapshot on discard.
                with mock.patch.object(AppConfig, "save", side_effect=PermissionError):
                    controller.toggleClickThrough()
                self.assertFalse(controller.subtitleClickThrough)
                self.assertTrue(controller.settings.dirty)
                controller.discardSettings()
                self.assertTrue(controller.subtitleClickThrough)
            finally:
                controller.close()

    def test_model_manager_forwards_language_and_v02_config_migrates_cleanly(self):
        from livetrans.app.models import ModelManager

        seen_headers: list[dict] = []

        class LangWorker:
            def __init__(self, runtime):
                self.runtime = runtime

            def start(self):
                pass

            def request(self, header, timeout=None, on_progress=None):
                seen_headers.append(dict(header))
                if header["op"] == "download":
                    return {"type": "downloaded"}
                lang = header.get("language")
                rec = "small" if lang == "de" else "sensevoice-small"
                return {
                    "type": "models",
                    "dir": "/models",
                    "writable": True,
                    "recommended": rec,
                    "auto": "",
                    "installed": [],
                }

            def stop(self):
                pass

            def kill(self):
                pass

        loop = Loop()
        mgr = ModelManager(loop, worker_factory=LangWorker)
        mgr.refresh("", language="de")
        deadline = time.monotonic() + 3.0
        while mgr.busy and time.monotonic() < deadline:
            loop.process_pending(0.01)
            time.sleep(0.01)
        self.assertEqual(seen_headers[-1].get("language"), "de")
        self.assertEqual(mgr.recommended, "small")

        mgr.refresh("", language="auto")
        deadline = time.monotonic() + 3.0
        while mgr.busy and time.monotonic() < deadline:
            loop.process_pending(0.01)
            time.sleep(0.01)
        self.assertNotIn("language", seen_headers[-1])
        self.assertEqual(mgr.recommended, "sensevoice-small")

        # Legacy v0.2.0 config without v0.3 fields loads cleanly with safe defaults.
        v02 = AppConfig.from_dict({
            "vad_silence_ms": 500,
            "vad_max_segment_s": 8.0,
            "asr": {"backend": "local", "model": "auto", "device": "auto", "language": "auto"},
            "subtitle": {"font_size": 22, "max_lines": 3, "show_original": True},
        })
        self.assertTrue(v02.asr.live_draft)
        self.assertEqual(v02.asr.hotwords, "")
        self.assertFalse(v02.subtitle.click_through)
        self.assertEqual(v02.vad_silence_ms, 500)
        self.assertEqual(v02.vad_max_segment_s, 8.0)

    def test_toggle_click_through_preserves_unsaved_draft_edits(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            loop = Loop()
            controller = AppController(AppConfig(), cfg_path, loop=loop)
            try:
                controller.settings.setValue("translate.model", "unsaved-model")
                self.assertTrue(controller.settings.dirty)
                self.assertFalse(controller.subtitleClickThrough)

                controller.toggleClickThrough()
                self.assertTrue(controller.subtitleClickThrough)
                self.assertTrue(controller.cfg.subtitle.click_through)
                # Unsaved edits on other pages stay intact!
                self.assertEqual(controller.settings.draft["translate"]["model"], "unsaved-model")
                self.assertTrue(controller.settings.dirty)
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertTrue(saved["subtitle"]["click_through"])
            finally:
                controller.close()


if __name__ == "__main__":
    unittest.main()
