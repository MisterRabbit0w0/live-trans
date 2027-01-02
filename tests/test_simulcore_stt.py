"""Offline unit tests for SimulCore Phase 1 + Phase 2 STT and streaming primitives:

- LocalAgreement-2 prefix stabilizer (EN/ZH/JA/KO/code-switching, monotonicity, edit_flicker_rate)
- Faster VAD draft cadence via VadSegmenter.reconfigure() & Transcriber.start()
- SenseVoice incremental Fbank cache exactness (< 1e-4) & invalidation
- SenseVoice pure-NumPy CTC hotword logit biasing (no silence hallucination) & post-ASR rules
- Pure-ONNX StreamingOnnxEngine (streaming_ctc cache carry-over + CTC boundary collapse & moonshine)
- Worker streaming protocol (stream_start / stream_chunk / stream_reset) & LocalWhisper client
- Transcriber stabilized draft output & O(1) chunk-streaming delta path
- Packaging sync and worker runtime isolation checks
"""
from __future__ import annotations

import ast
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from livetrans.asr.base import AsrEngine, AsrResult
from livetrans.asr.whisper_local import LocalWhisper
from livetrans.audio.vad import FRAME_SIZE, VadSegmenter
from livetrans.config import AppConfig
from livetrans.streaming.agreement import (
    LocalAgreementStabilizer,
    edit_flicker_rate,
    join_stabilized,
)
from livetrans.transcriber import Transcriber
from livetrans.worker import models
from livetrans.worker.client import WorkerProcess
from livetrans.worker.engine import load_engine
from livetrans.worker.protocol import read_frame, write_frame
from livetrans.worker.sensevoice import (
    SenseVoiceEngine,
    _FbankCache,
    apply_hotword_replacements,
    build_hotword_token_ids,
    decode_sensevoice_logits,
    kaldi_fbank,
    parse_hotword_rules,
)
from livetrans.worker.server import serve
from livetrans.worker.streaming_onnx import StreamingOnnxEngine


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


class _NoopCapture:
    device_name = "test-capture"

    def start(self) -> None:
        pass

    def stop(self) -> bool:
        return True


class LocalAgreementTests(unittest.TestCase):
    def test_english_word_boundaries_and_monotonic_stability(self):
        stab = LocalAgreementStabilizer()

        self.assertEqual(stab.update("The quick brown"), ("", "The quick brown"))
        self.assertEqual(
            stab.update("The quick brown fox jumps"),
            ("The quick brown", "fox jumps"),
        )
        # Revision in unstable tail keeps committed prefix intact.
        self.assertEqual(
            stab.update("The quick brown dog runs away"),
            ("The quick brown", "dog runs away"),
        )
        # Next agreement extends committed prefix monotonically.
        self.assertEqual(
            stab.update("The quick brown dog runs away fast"),
            ("The quick brown dog runs away", "fast"),
        )

        # Minor punctuation edit inside an already-committed word must NOT flicker backward.
        committed_before = stab.committed_text
        c_edit, u_edit = stab.update("The, quick brown dog runs away fast now")
        self.assertEqual(c_edit, committed_before)
        self.assertEqual(u_edit, "fast now")

        # Subsequent agreement past the aligned prefix still advances monotonically.
        c_next, u_next = stab.update("The, quick brown dog runs away fast now please")
        self.assertTrue(c_next.startswith(committed_before))
        self.assertEqual(c_next, "The quick brown dog runs away fast now")
        self.assertEqual(u_next, "please")

        # Empty or shortened hypothesis never erases committed text.
        self.assertEqual(stab.update(""), (c_next, ""))
        self.assertEqual(stab.update("The quick"), (c_next, ""))

        # Reset clears state for the next utterance.
        stab.reset()
        self.assertEqual(stab.committed_text, "")
        self.assertEqual(stab.update("New sentence"), ("", "New sentence"))

    def test_cjk_japanese_korean_and_mixed_codeswitching(self):
        # Chinese character-level boundaries without spaces.
        zh = LocalAgreementStabilizer()
        self.assertEqual(zh.update("今天天气真"), ("", "今天天气真"))
        self.assertEqual(zh.update("今天天气真不错"), ("今天天气真", "不错"))
        self.assertEqual(zh.update("今天天气真不错啊"), ("今天天气真不错", "啊"))

        # Japanese Kana + Kanji character-level boundaries.
        ja = LocalAgreementStabilizer()
        self.assertEqual(ja.update("今日はみんなと"), ("", "今日はみんなと"))
        self.assertEqual(ja.update("今日はみんなと一緒に"), ("今日はみんなと", "一緒に"))
        self.assertEqual(
            ja.update("今日はみんなと一緒にゲームをします"),
            ("今日はみんなと一緒に", "ゲームをします"),
        )

        # Korean Hangul preserves genuine word spaces.
        ko = LocalAgreementStabilizer()
        self.assertEqual(ko.update("안녕하세요 여러분"), ("", "안녕하세요 여러분"))
        self.assertEqual(
            ko.update("안녕하세요 여러분 오늘 방송"),
            ("안녕하세요 여러분", "오늘 방송"),
        )
        self.assertEqual(
            ko.update("안녕하세요 여러분 오늘 방송 시작합니다"),
            ("안녕하세요 여러분 오늘 방송", "시작합니다"),
        )

        # Mixed ZH + EN code-switching preserves spacing semantics.
        mix = LocalAgreementStabilizer()
        self.assertEqual(mix.update("今天用 ComfyUI 测试"), ("", "今天用 ComfyUI 测试"))
        c1, u1 = mix.update("今天用 ComfyUI 测试 SenseVoice 模型")
        self.assertEqual(c1, "今天用 ComfyUI 测试")
        self.assertEqual(u1, "SenseVoice 模型")
        self.assertTrue(mix.boundary_space)
        self.assertEqual(mix.full_text, "今天用 ComfyUI 测试 SenseVoice 模型")
        self.assertEqual(
            join_stabilized(c1, u1, space_between=mix.boundary_space),
            "今天用 ComfyUI 测试 SenseVoice 模型",
        )
        self.assertEqual(
            join_stabilized("今天用 ComfyUI 测试", " SenseVoice 模型"),
            "今天用 ComfyUI 测试 SenseVoice 模型",
        )
        c2, u2 = mix.update("今天用 ComfyUI 测试 SenseVoice 模型很好")
        self.assertEqual((c2, u2), ("今天用 ComfyUI 测试 SenseVoice 模型", "很好"))
        self.assertFalse(mix.boundary_space)
        self.assertEqual(mix.full_text, "今天用 ComfyUI 测试 SenseVoice 模型很好")

        # Mixed ZH + EN without source spacing keeps the tight boundary.
        tight = LocalAgreementStabilizer()
        tight.update("今天用ComfyUI测试")
        tc1, tu1 = tight.update("今天用ComfyUI测试SenseVoice模型")
        self.assertEqual((tc1, tu1), ("今天用ComfyUI测试", "SenseVoice模型"))
        self.assertFalse(tight.boundary_space)
        self.assertEqual(tight.full_text, "今天用ComfyUI测试SenseVoice模型")

        # Latin -> CJK boundary preserves source space presence/absence.
        en_zh = LocalAgreementStabilizer()
        en_zh.update("Hello ComfyUI")
        ec1, eu1 = en_zh.update("Hello ComfyUI 测试")
        self.assertEqual((ec1, eu1), ("Hello ComfyUI", "测试"))
        self.assertTrue(en_zh.boundary_space)
        self.assertEqual(en_zh.full_text, "Hello ComfyUI 测试")

        self.assertEqual(join_stabilized("今天用", "ComfyUI"), "今天用ComfyUI")
        self.assertEqual(join_stabilized("Hello world", "today"), "Hello world today")
        self.assertEqual(join_stabilized("안녕하세요 여러분", "오늘"), "안녕하세요 여러분 오늘")

    def test_edit_flicker_rate_measures_prefix_churn(self):
        self.assertEqual(edit_flicker_rate([], "Hello world"), 0.0)
        self.assertEqual(
            edit_flicker_rate(["Hello", "Hello world", "Hello world today"], "Hello world today"),
            0.0,
        )
        noisy_drafts = [
            "I think we go",
            "I think we should stay",
            "I think we could leave now",
            "I think we should stay here",
        ]
        raw_rate = edit_flicker_rate(noisy_drafts, "I think we should stay here")
        self.assertGreater(raw_rate, 0.1)
        self.assertLessEqual(raw_rate, 1.0)

        stab = LocalAgreementStabilizer()
        committed_trace = [stab.update(d)[0] for d in noisy_drafts]
        self.assertEqual(
            edit_flicker_rate(committed_trace, "I think we should stay here"),
            0.0,
        )


class VadFastDraftCadenceTests(unittest.TestCase):
    def test_vad_reconfigure_updates_draft_cadence_at_runtime(self):
        drafts_slow: list[np.ndarray] = []
        drafts_fast: list[np.ndarray] = []
        probs = [0.92] * 36 + [0.0] * 14  # 1.152s speech + silence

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
            vad_default = VadSegmenter(on_segment=lambda _a: None, on_draft=drafts_slow.append)
            vad_default.feed(np.zeros(FRAME_SIZE * len(probs), dtype=np.float32))

            vad_fast = VadSegmenter(on_segment=lambda _a: None, on_draft=drafts_fast.append)
            model_ref = vad_fast._model
            vad_fast.reconfigure(draft_min_ms=350, draft_interval_ms=280)
            self.assertIs(vad_fast._model, model_ref)
            vad_fast.feed(np.zeros(FRAME_SIZE * len(probs), dtype=np.float32))

        self.assertGreater(len(drafts_fast), len(drafts_slow))
        self.assertGreaterEqual(len(drafts_fast), 3)

    def test_transcriber_auto_tunes_vad_draft_cadence_for_fast_engine(self):
        class DummySilero:
            def reset(self):
                pass

            def prob(self, _frame):
                return 0.0

        class FastAsr(AsrEngine):
            supports_live_draft = True

            def transcribe(self, audio, language=None):
                return AsrResult("en", "ok")

        with mock.patch("livetrans.audio.vad._SileroOnnx", DummySilero):
            tr = Transcriber(
                AppConfig(audio_gain_enabled=False),
                on_speech=lambda *_a: None,
                report=lambda *_a: None,
                asr_factory=lambda _c: FastAsr(),
                capture_factory=lambda _c, _cb: _NoopCapture(),
                on_draft=lambda _r: None,
            )
            tr.start()
            try:
                self.assertEqual(tr._vad._draft_min_ms, 350)
                self.assertEqual(tr._vad._draft_interval_frames, int(280 * 16000 / 1000 / 512))
            finally:
                self.assertTrue(tr.stop())


class SenseVoiceSimulCoreTests(unittest.TestCase):
    def test_incremental_fbank_cache_matches_full_within_1e4_and_invalidates(self):
        rng = np.random.default_rng(42)
        full_audio = rng.normal(0.0, 0.12, 32000).astype(np.float32)  # 2.0s
        cache = _FbankCache()

        for length in (6400, 12800, 21120, 32000):
            prefix = full_audio[:length]
            inc = cache.compute(prefix, scale_to_int16=True)
            ref = kaldi_fbank(prefix, scale_to_int16=True)
            self.assertEqual(inc.shape, ref.shape)
            max_err = float(np.max(np.abs(inc - ref)))
            self.assertLess(max_err, 1e-4, msg=f"length={length} max_err={max_err}")

        self.assertEqual(cache.misses, 1)
        self.assertEqual(cache.hits, 3)

        # Unrelated new utterance invalidates the cache cleanly.
        other_audio = rng.normal(0.0, 0.12, 32000).astype(np.float32)
        inc_other = cache.compute(other_audio, scale_to_int16=True)
        ref_other = kaldi_fbank(other_audio, scale_to_int16=True)
        self.assertEqual(cache.misses, 2)
        self.assertLess(float(np.max(np.abs(inc_other - ref_other))), 1e-4)

        # Modifying an earlier sample inside a same-length prefix invalidates cleanly.
        mutated = other_audio.copy()
        mutated[0] += 0.5
        inc_mut = cache.compute(mutated, scale_to_int16=True)
        ref_mut = kaldi_fbank(mutated, scale_to_int16=True)
        self.assertEqual(cache.misses, 3)
        self.assertLess(float(np.max(np.abs(inc_mut - ref_mut))), 1e-4)

    def test_hotword_parsing_token_mapping_ctc_bias_and_replacements(self):
        raw = "ComfyUI, SenseVoice\n康菲UI => ComfyUI\n山寨语音 -> SenseVoice\ncomfy ui = ComfyUI"
        terms, rules = parse_hotword_rules(raw)
        self.assertEqual(terms, ["ComfyUI", "SenseVoice"])
        self.assertEqual(
            rules,
            [("康菲UI", "ComfyUI"), ("山寨语音", "SenseVoice"), ("comfy ui", "ComfyUI")],
        )

        tokens = {
            0: "<blk>",
            1: "<|en|>",
            2: "<|NEUTRAL|>",
            3: "<|Speech|>",
            4: "\u2581Comfy",
            5: "UI",
            6: "\u2581coffee",
            7: "c",  # 1-char Latin must be excluded
            8: "\u2581weather",
        }
        bias_ids = build_hotword_token_ids(["ComfyUI"], tokens, blank_id=0)
        self.assertEqual(bias_ids.tolist(), [4, 5])

        vocab = len(tokens)
        # Frames: 4 query slots + [blank/silence near hotword, competitive Comfy vs coffee,
        #                          blank, competitive UI, clear unrelated weather]
        logits = np.full((9, vocab), -6.0, dtype=np.float32)
        logits[0, 1] = 6.0  # <|en|>
        logits[1, 2] = 6.0  # <|NEUTRAL|>
        logits[2, 3] = 6.0  # <|Speech|>
        logits[3, 0] = 6.0
        # Frame 4 (text 0): blank wins (4.0) while hotword is close (3.5) -> must stay blank!
        logits[4, 0] = 4.0
        logits[4, 4] = 3.5
        # Frame 5 (text 1): non-blank speech, "coffee" (4.5) narrowly leads "Comfy" (3.8).
        logits[5, 6] = 4.5
        logits[5, 4] = 3.8
        # Frame 6 (text 2): blank
        logits[6, 0] = 5.0
        # Frame 7 (text 3): "UI" (4.0) competitive with "coffee" (4.4).
        logits[7, 6] = 4.4
        logits[7, 5] = 4.0
        # Frame 8 (text 4): clear unrelated "weather" (8.0), "Comfy" far behind (-3.0).
        logits[8, 8] = 8.0
        logits[8, 4] = -3.0

        # Without bias -> "coffee coffee weather"
        _, _, plain_text, _ = decode_sensevoice_logits(logits, tokens)
        self.assertEqual(plain_text, "coffee coffee weather")

        # With bias -> competitive frames flip to "ComfyUI", blank & clear frames untouched!
        det_lang, event, biased_text, _ = decode_sensevoice_logits(
            logits, tokens, bias_ids=bias_ids, bias_weight=1.5
        )
        self.assertEqual((det_lang, event), ("en", "Speech"))
        self.assertEqual(biased_text, "ComfyUI weather")

        # Pure silence/blank sequence never hallucinates hotwords even with strong bias.
        silence_logits = np.full((8, vocab), -4.0, dtype=np.float32)
        silence_logits[0, 1] = 6.0
        silence_logits[1, 2] = 6.0
        silence_logits[2, 3] = 6.0
        silence_logits[3:, 0] = 3.0
        silence_logits[4:, 4] = 2.6  # close to blank, still < blank!
        _, _, silent_text, _ = decode_sensevoice_logits(
            silence_logits, tokens, bias_ids=bias_ids, bias_weight=5.0
        )
        self.assertEqual(silent_text, "")

        # Deterministic post-ASR replacements (case-insensitive Latin w/ word guard, exact CJK).
        self.assertEqual(
            apply_hotword_replacements(
                "今天用康菲UI和 COMFY UI 以及 build ui",
                [("康菲UI", "ComfyUI"), ("comfy ui", "ComfyUI"), ("ui", "UI")],
            ),
            "今天用ComfyUI和 ComfyUI 以及 build UI",
        )

    def test_sensevoice_engine_uses_cache_and_hotwords_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "model.int8.onnx").write_bytes(b"fake")
            (model_dir / "tokens.txt").write_text(
                "\n".join([
                    "<blk> 0",
                    "<|zh|> 1",
                    "<|NEUTRAL|> 2",
                    "<|Speech|> 3",
                    "康 4",
                    "菲 5",
                    "UI 6",
                ])
                + "\n",
                encoding="utf-8",
            )
            (model_dir / models.MARKER).write_text(
                json.dumps({"name": "sensevoice-small"}), encoding="utf-8"
            )

            class FakeSession:
                def __init__(self, *_a, **_kw):
                    pass

                def get_modelmeta(self):
                    return SimpleNamespace(
                        custom_metadata_map={
                            "lfr_window_size": "7",
                            "lfr_window_shift": "6",
                            "normalize_samples": "0",
                            "neg_mean": ",".join(["0.0"] * 560),
                            "inv_stddev": ",".join(["1.0"] * 560),
                        }
                    )

                def run(self, _outs, _feed):
                    logits = np.full((1, 8, 7), -5.0, dtype=np.float32)
                    logits[0, 0, 1] = 6.0  # <|zh|>
                    logits[0, 1, 2] = 6.0
                    logits[0, 2, 3] = 6.0
                    logits[0, 3, 0] = 6.0
                    logits[0, 4, 4] = 6.0  # 康
                    logits[0, 5, 5] = 6.0  # 菲
                    logits[0, 6, 6] = 6.0  # UI
                    logits[0, 7, 0] = 6.0
                    return [logits]

            with mock.patch("livetrans.worker.sensevoice.ort.InferenceSession", FakeSession):
                eng = load_engine(
                    str(model_dir),
                    device="cpu",
                    cuda=False,
                    hotwords="康菲UI => ComfyUI",
                )
            self.assertIsInstance(eng, SenseVoiceEngine)
            rng = np.random.default_rng(7)
            wav = rng.normal(0.0, 0.1, 16000).astype(np.float32)

            lang_d, text_d = eng.transcribe(wav[:8000], draft=True)
            self.assertEqual((lang_d, text_d), ("zh", "ComfyUI"))
            self.assertEqual(eng._fbank_cache.misses, 1)
            self.assertEqual(eng._fbank_cache.hits, 0)

            lang_f, text_f = eng.transcribe(wav, draft=False)
            self.assertEqual((lang_f, text_f), ("zh", "ComfyUI"))
            self.assertEqual(eng._fbank_cache.hits, 1)
            # Final call resets the cache cleanly.
            self.assertIsNone(eng._fbank_cache._fbank)


class StreamingOnnxEngineTests(unittest.TestCase):
    def test_streaming_ctc_cache_carryover_ctc_boundary_collapse_and_reset(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder.int8.onnx").write_bytes(b"fake")
            (model_dir / "tokens.txt").write_text(
                "\n".join([
                    "<blk> 0",
                    "\u2581hello 1",
                    "\u2581world 2",
                    "\u2581chat 3",
                    "\u2581typo 4",
                ])
                + "\n",
                encoding="utf-8",
            )
            (model_dir / models.MARKER).write_text(
                json.dumps({
                    "name": "custom-streaming-ctc",
                    "architecture": "streaming_ctc",
                    "language": "en",
                    "chunk_frames": 8,
                    "right_context": 0,
                    "num_mel_bins": 80,
                }),
                encoding="utf-8",
            )

            # Synthetic encoder session verifying cache carry-over across 3 chunks and
            # CTC duplicate collapse across chunk 0 -> chunk 1 boundary:
            # Chunk 0 emits: [1 ("hello"), 1 ("hello")] (ends on token 1)
            # Chunk 1 emits: [1 ("hello" -> collapses across boundary!), 0 (<blk>), 2 ("world")]
            # Chunk 2 emits: [2 ("world" -> collapses!), 0 (<blk>), 3 ("chat"), 4 ("typo")]
            chunk_scripts = [
                [1, 1],
                [1, 0, 2],
                [2, 0, 3, 4],
            ]
            seen_cache_vals: list[float] = []
            seen_fbank_chunks: list[np.ndarray] = []

            class FakeCtcSession:
                def __init__(self, *_a, **_kw):
                    self.call_idx = 0

                def get_modelmeta(self):
                    return SimpleNamespace(custom_metadata_map={})

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="x", shape=[1, "T", 80], type="tensor(float)"),
                        SimpleNamespace(name="x_len", shape=[1], type="tensor(int64)"),
                        SimpleNamespace(name="cache_0", shape=[1, 2, 4], type="tensor(float)"),
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(name="logits", shape=[1, "T_out", 5], type="tensor(float)"),
                        SimpleNamespace(name="new_cache_0", shape=[1, 2, 4], type="tensor(float)"),
                    ]

                def run(self, _output_names, feed):
                    seen_fbank_chunks.append(feed["x"][0].copy())
                    cache_in = feed["cache_0"]
                    seen_cache_vals.append(float(cache_in[0, 0, 0]))
                    idx = min(self.call_idx, len(chunk_scripts) - 1)
                    self.call_idx += 1
                    toks = chunk_scripts[idx]
                    logits = np.full((1, len(toks), 5), -5.0, dtype=np.float32)
                    for t, tid in enumerate(toks):
                        logits[0, t, tid] = 6.0
                    next_cache = cache_in + np.float32(1.0)
                    return [logits, next_cache]

            with mock.patch("livetrans.worker.streaming_onnx.ort.InferenceSession", FakeCtcSession):
                eng = load_engine(
                    str(model_dir),
                    device="cpu",
                    cuda=False,
                    hotwords="typo => live",
                )

            self.assertIsInstance(eng, StreamingOnnxEngine)
            self.assertTrue(eng.supports_chunk_streaming)
            self.assertTrue(eng.supports_live_draft)

            sid = eng.stream_start("en")
            # Each chunk provides >= 8 Fbank frames (e.g. 1600 samples = 100ms).
            # 1600 samples = (1600-400)//160 + 1 = 8 frames; subsequent chunks carry 240 overlap.
            rng = np.random.default_rng(1)
            c0 = rng.normal(0.0, 0.1, 1600).astype(np.float32)  # 8 frames
            c1 = rng.normal(0.0, 0.1, 1280).astype(np.float32)  # +8 frames
            c2 = rng.normal(0.0, 0.1, 1280).astype(np.float32)  # +8 frames

            lang0, comm0, unst0 = eng.stream_chunk(sid, c0, is_final=False)
            self.assertEqual((lang0, comm0, unst0), ("en", "hello", ""))

            lang1, comm1, unst1 = eng.stream_chunk(sid, c1, is_final=False)
            # Token 1 across chunk 0->1 collapsed; token 2 appended!
            self.assertEqual((lang1, comm1, unst1), ("en", "hello world", ""))

            lang2, comm2, unst2 = eng.stream_chunk(sid, c2, is_final=True)
            # Token 2 collapsed, token 3 + post-ASR rule ("typo" => "live") applied!
            self.assertEqual((lang2, comm2, unst2), ("en", "hello world chat live", ""))

            # Cache incremented cleanly across exactly 3 chunks: 0.0 -> 1.0 -> 2.0!
            self.assertEqual(seen_cache_vals, [0.0, 1.0, 2.0])
            # Concatenated streaming Fbank frames match full batch kaldi_fbank identically.
            ref_fb = kaldi_fbank(np.concatenate([c0, c1, c2]), scale_to_int16=False)
            streamed_fb = np.vstack(seen_fbank_chunks)
            self.assertEqual(streamed_fb.shape, ref_fb.shape)
            self.assertLess(float(np.max(np.abs(streamed_fb - ref_fb))), 1e-4)
            # Finalized stream is removed automatically.
            self.assertEqual(eng._streams, {})

            # stream_reset clears active stream cleanly.
            sid2 = eng.stream_start("en")
            self.assertIn(sid2, eng._streams)
            eng.stream_reset(sid2)
            self.assertNotIn(sid2, eng._streams)

    def test_streaming_ctc_right_context_splits_committed_and_unstable(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder.onnx").write_bytes(b"fake")
            (model_dir / "tokens.txt").write_text(
                "<blk> 0\n你 1\n好 2\n吗 3\n", encoding="utf-8"
            )
            (model_dir / models.MARKER).write_text(
                json.dumps({
                    "name": "rc-ctc",
                    "architecture": "streaming_ctc",
                    "language": "zh",
                    "chunk_frames": 8,
                    "right_context": 4,
                }),
                encoding="utf-8",
            )

            class LookaheadSession:
                def __init__(self, *_a, **_kw):
                    self.calls = 0

                def get_modelmeta(self):
                    return SimpleNamespace(custom_metadata_map={})

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="x", shape=[1, "T", 80], type="tensor(float)"),
                        SimpleNamespace(name="cache_0", shape=[1, 4], type="tensor(float)"),
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(name="logits", shape=[1, "T_out", 4], type="tensor(float)"),
                        SimpleNamespace(name="cache_0", shape=[1, 4], type="tensor(float)"),
                    ]

                def run(self, _outs, feed):
                    self.calls += 1
                    seq = [1, 2, 3] if self.calls == 1 else [3]
                    logits = np.full((1, len(seq), 4), -5.0, dtype=np.float32)
                    for i, tid in enumerate(seq):
                        logits[0, i, tid] = 6.0
                    return [logits, feed["cache_0"]]

            with mock.patch(
                "livetrans.worker.streaming_onnx.ort.InferenceSession", LookaheadSession
            ):
                eng = StreamingOnnxEngine(model_dir, model_name="rc-ctc")

            sid = eng.stream_start("zh")
            # 12 frames = (12 - 1) * 160 + 400 = 2160 samples
            lang, comm, unst = eng.stream_chunk(
                sid, np.zeros(2160, dtype=np.float32), is_final=False
            )
            self.assertEqual(lang, "zh")
            self.assertEqual(comm, "你好")
            self.assertEqual(unst, "吗")

            # Finalizing flushes remaining buffered frames into committed and clears unstable.
            lang_f, comm_f, unst_f = eng.stream_chunk(
                sid, np.empty(0, dtype=np.float32), is_final=True
            )
            self.assertEqual((lang_f, comm_f, unst_f), ("zh", "你好吗", ""))

    def test_streaming_ctc_right_context_final_and_transcribe_never_duplicate_overlap(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder.int8.onnx").write_bytes(b"fake")
            (model_dir / "tokens.txt").write_text(
                "<blk> 0\n\u2581A 1\n\u2581B 2\n\u2581C 3\n\u2581D 4\n\u2581E 5\n",
                encoding="utf-8",
            )
            (model_dir / models.MARKER).write_text(
                json.dumps({
                    "name": "rc-ctc-multi",
                    "architecture": "streaming_ctc",
                    "language": "en",
                    "chunk_frames": 8,
                    "right_context": 4,
                }),
                encoding="utf-8",
            )

            rng = np.random.default_rng(123)
            # 20 frames = (20 - 1) * 160 + 400 = 3440 samples (5 blocks of 4 frames -> A B C D E)
            audio_20 = rng.normal(0.0, 0.15, 3440).astype(np.float32)
            ref_fb_20 = kaldi_fbank(audio_20, scale_to_int16=False)
            self.assertEqual(ref_fb_20.shape[0], 20)

            tc = self
            active_ref: list[np.ndarray] = [ref_fb_20]
            window_sizes: list[int] = []

            class FrameIndexedSession:
                def __init__(self, *_a, **_kw):
                    pass

                def get_modelmeta(self):
                    return SimpleNamespace(custom_metadata_map={})

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="x", shape=[1, "T", 80], type="tensor(float)"),
                        SimpleNamespace(name="cache_0", shape=[1, 4], type="tensor(float)"),
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(name="logits", shape=[1, "T_out", 6], type="tensor(float)"),
                        SimpleNamespace(name="cache_0", shape=[1, 4], type="tensor(float)"),
                    ]

                def run(self, _outs, feed):
                    x = feed["x"][0]
                    window_sizes.append(int(x.shape[0]))
                    ref = active_ref[0]
                    toks: list[int] = []
                    for pos in range(0, x.shape[0], 4):
                        diffs = np.max(np.abs(ref - x[pos]), axis=1)
                        frame_idx = int(np.argmin(diffs))
                        tc.assertLess(float(diffs[frame_idx]), 1e-4)
                        toks.append((frame_idx // 4) + 1)
                    logits = np.full((1, len(toks), 6), -5.0, dtype=np.float32)
                    for i, tid in enumerate(toks):
                        logits[0, i, tid] = 6.0
                    return [logits, feed["cache_0"]]

            with mock.patch(
                "livetrans.worker.streaming_onnx.ort.InferenceSession",
                FrameIndexedSession,
            ):
                eng = StreamingOnnxEngine(model_dir, model_name="rc-ctc-multi")

            # 1) transcribe() over 20 frames: [0:12] commits A B, [8:20] commits C D E (no flush).
            window_sizes.clear()
            self.assertEqual(eng.transcribe(audio_20), ("en", "A B C D E"))
            self.assertEqual(window_sizes, [12, 12])

            # 2) Multi-chunk stream_chunk with right_context on is_final=True.
            window_sizes.clear()
            sid = eng.stream_start("en")
            # Chunk 1: 2160 samples = 12 frames -> committed A B, unstable C
            self.assertEqual(
                eng.stream_chunk(sid, audio_20[:2160], is_final=False),
                ("en", "A B", "C"),
            )
            # Chunk 2: remaining 1280 samples (+8 frames, 12 buffered) -> is_last_window commits all
            self.assertEqual(
                eng.stream_chunk(sid, audio_20[2160:], is_final=True),
                ("en", "A B C D E", ""),
            )
            self.assertEqual(window_sizes, [12, 12])
            self.assertEqual(eng._streams, {})

            # 3) Non-aligned 16 frames (2800 samples): [0:12] commits A B, flush [8:16] commits C D.
            audio_16 = audio_20[:2800]
            active_ref[0] = kaldi_fbank(audio_16, scale_to_int16=False)
            window_sizes.clear()
            self.assertEqual(eng.transcribe(audio_16), ("en", "A B C D"))
            self.assertEqual(window_sizes, [12, 8])

            # 4) Exact single window 12 frames (2160 samples): commits A B C in one call, no flush.
            audio_12 = audio_20[:2160]
            active_ref[0] = kaldi_fbank(audio_12, scale_to_int16=False)
            window_sizes.clear()
            self.assertEqual(eng.transcribe(audio_12), ("en", "A B C"))
            self.assertEqual(window_sizes, [12])

    def test_streaming_ctc_encoder_discovery_ignores_decoder_joiner_and_prefers_int8(self):
        loaded_paths: list[str] = []

        class RecordingSession:
            def __init__(self, path, *_a, **_kw):
                loaded_paths.append(Path(path).name)

            def get_modelmeta(self):
                return SimpleNamespace(custom_metadata_map={})

            def get_inputs(self):
                return [SimpleNamespace(name="x", shape=[1, "T", 80], type="tensor(float)")]

            def get_outputs(self):
                return [SimpleNamespace(name="logits", shape=[1, "T", 2], type="tensor(float)")]

        def make_dir(root: Path, name: str, files: list[str]) -> Path:
            d = root / name
            d.mkdir()
            (d / "tokens.txt").write_text("<blk> 0\na 1\n", encoding="utf-8")
            (d / models.MARKER).write_text(
                json.dumps({"name": name, "architecture": "streaming_ctc"}),
                encoding="utf-8",
            )
            for fname in files:
                (d / fname).write_bytes(b"onnx")
            return d

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Prefers encoder*.int8.onnx even when decoder/joiner sort earlier alphabetically.
            d1 = make_dir(
                root,
                "case1",
                [
                    "decoder-epoch-99.int8.onnx",
                    "joiner-epoch-99.int8.onnx",
                    "encoder-epoch-99.onnx",
                    "encoder-epoch-99.int8.onnx",
                    "model.int8.onnx",
                ],
            )
            # Falls back to model*.int8.onnx over model*.onnx and ignores decoder/joiner.
            d2 = make_dir(
                root,
                "case2",
                ["decoder.onnx", "joiner.onnx", "model-ctc.onnx", "model-ctc.int8.onnx"],
            )
            # Falls back to generic *.onnx while excluding decoder* and joiner*.
            d3 = make_dir(
                root,
                "case3",
                ["decoder.onnx", "joiner.onnx", "custom_ctc_net.onnx"],
            )
            # Directory containing only decoder/joiner must fail instead of loading them.
            d4 = make_dir(root, "case4", ["decoder.onnx", "joiner.onnx"])

            with mock.patch(
                "livetrans.worker.streaming_onnx.ort.InferenceSession", RecordingSession
            ):
                StreamingOnnxEngine(d1)
                StreamingOnnxEngine(d2)
                StreamingOnnxEngine(d3)
                with self.assertRaises(FileNotFoundError):
                    StreamingOnnxEngine(d4)

        self.assertEqual(
            loaded_paths,
            ["encoder-epoch-99.int8.onnx", "model-ctc.int8.onnx", "custom_ctc_net.onnx"],
        )

    def test_stream_chunk_final_exception_removes_stream_state(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder.int8.onnx").write_bytes(b"fake")
            (model_dir / "tokens.txt").write_text("<blk> 0\nhi 1\n", encoding="utf-8")
            (model_dir / models.MARKER).write_text(
                json.dumps({
                    "name": "boom-ctc",
                    "architecture": "streaming_ctc",
                    "chunk_frames": 4,
                }),
                encoding="utf-8",
            )

            class ExplodingSession:
                def __init__(self, *_a, **_kw):
                    pass

                def get_modelmeta(self):
                    return SimpleNamespace(custom_metadata_map={})

                def get_inputs(self):
                    return [SimpleNamespace(name="x", shape=[1, "T", 80], type="tensor(float)")]

                def get_outputs(self):
                    return [SimpleNamespace(name="logits", shape=[1, "T", 2], type="tensor(float)")]

                def run(self, _outs, _feed):
                    raise RuntimeError("ort inference failure")

            with mock.patch(
                "livetrans.worker.streaming_onnx.ort.InferenceSession", ExplodingSession
            ):
                eng = StreamingOnnxEngine(model_dir)

            sid = eng.stream_start("en")
            self.assertIn(sid, eng._streams)
            with self.assertRaises(RuntimeError):
                eng.stream_chunk(sid, np.zeros(1600, dtype=np.float32), is_final=True)
            self.assertNotIn(sid, eng._streams)
            self.assertEqual(eng._streams, {})

    def test_moonshine_variable_length_encoder_and_kv_cache_decoder(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder_model.onnx").write_bytes(b"fake-enc")
            (model_dir / "decoder_model_merged.onnx").write_bytes(b"fake-dec")
            (model_dir / "tokenizer.json").write_text(
                json.dumps({
                    "model": {
                        "vocab": {
                            "<pad>": 0,
                            "<s>": 1,
                            "</s>": 2,
                            "\u2581Hello": 3,
                            "\u2581Moonshine": 4,
                        }
                    },
                    "added_tokens": [
                        {"id": 1, "content": "<s>", "special": True},
                        {"id": 2, "content": "</s>", "special": True},
                    ],
                }),
                encoding="utf-8",
            )
            (model_dir / models.MARKER).write_text(
                json.dumps({
                    "name": "moonshine-tiny",
                    "architecture": "moonshine",
                    "bos_token_id": 1,
                    "eos_token_id": 2,
                }),
                encoding="utf-8",
            )

            enc_shapes: list[tuple[int, ...]] = []
            dec_trace: list[dict] = []

            class FakeEncSession:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="input_values", shape=[1, "N"], type="tensor(float)")
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(
                            name="last_hidden_state", shape=[1, "T", 16], type="tensor(float)"
                        )
                    ]

                def run(self, _outs, feed):
                    arr = feed["input_values"]
                    enc_shapes.append(arr.shape)
                    return [np.ones((1, 5, 16), dtype=np.float32)]

            class FakeDecSession:
                def __init__(self):
                    self.step = 0
                    self.out_seq = [3, 4, 2]  # Hello, Moonshine, </s>

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="input_ids", shape=[1, "S"], type="tensor(int64)"),
                        SimpleNamespace(
                            name="encoder_hidden_states", shape=[1, "T", 16], type="tensor(float)"
                        ),
                        SimpleNamespace(name="use_cache_branch", shape=[1], type="tensor(bool)"),
                        SimpleNamespace(
                            name="past_key_values.0.decoder.key",
                            shape=[1, 2, "past_seq", 8],
                            type="tensor(float)",
                        ),
                        SimpleNamespace(
                            name="past_key_values.0.encoder.key",
                            shape=[1, 2, "enc_seq", 8],
                            type="tensor(float)",
                        ),
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(name="logits", shape=[1, 1, 5], type="tensor(float)"),
                        SimpleNamespace(
                            name="present.0.decoder.key",
                            shape=[1, 2, "new_seq", 8],
                            type="tensor(float)",
                        ),
                        SimpleNamespace(
                            name="present.0.encoder.key",
                            shape=[1, 2, "enc_seq", 8],
                            type="tensor(float)",
                        ),
                    ]

                def run(self, _outs, feed):
                    use_cache = bool(feed["use_cache_branch"][0])
                    dec_k_len = int(feed["past_key_values.0.decoder.key"].shape[2])
                    enc_k_len = int(feed["past_key_values.0.encoder.key"].shape[2])
                    dec_trace.append({
                        "input_id": int(feed["input_ids"][0, 0]),
                        "use_cache": use_cache,
                        "dec_k_len": dec_k_len,
                        "enc_k_len": enc_k_len,
                    })
                    tok = self.out_seq[self.step]
                    self.step += 1
                    logits = np.full((1, 1, 5), -5.0, dtype=np.float32)
                    logits[0, 0, tok] = 6.0
                    new_dec_k = np.ones((1, 2, dec_k_len + 1, 8), dtype=np.float32)
                    # Simulate Optimum merged decoder emitting empty encoder present on step >= 1!
                    new_enc_k = (
                        np.ones((1, 2, 5, 8), dtype=np.float32)
                        if not use_cache
                        else np.empty((1, 2, 0, 8), dtype=np.float32)
                    )
                    return [logits, new_dec_k, new_enc_k]

            def session_factory(path, *_a, **_kw):
                return FakeEncSession() if "encoder" in Path(path).name else FakeDecSession()

            with mock.patch(
                "livetrans.worker.streaming_onnx.ort.InferenceSession",
                side_effect=session_factory,
            ):
                eng = load_engine(str(model_dir), device="cpu", cuda=False)

            self.assertIsInstance(eng, StreamingOnnxEngine)
            self.assertEqual(eng.architecture, "moonshine")
            self.assertTrue(eng.supports_live_draft)
            self.assertFalse(eng.supports_chunk_streaming)

            # 1.2s audio (19200 samples) passed directly without 30s (480000) padding!
            lang, text = eng.transcribe(np.zeros(19200, dtype=np.float32))
            self.assertEqual((lang, text), ("en", "Hello Moonshine"))
            self.assertEqual(enc_shapes, [(1, 19200)])
            self.assertEqual(
                dec_trace,
                [
                    {"input_id": 1, "use_cache": False, "dec_k_len": 0, "enc_k_len": 0},
                    {"input_id": 3, "use_cache": True, "dec_k_len": 1, "enc_k_len": 5},
                    {"input_id": 4, "use_cache": True, "dec_k_len": 2, "enc_k_len": 5},
                ],
            )

    def test_models_catalog_keeps_sensevoice_default_and_recognizes_streaming_onnx(self):
        self.assertIn(models.MOONSHINE_TINY_MODEL, models.REPOS)
        self.assertIn(models.X_ASR_MODEL, models.REPOS)
        self.assertIn(models.X_ASR_STREAMING_MODEL, models.REPOS)
        self.assertIn(models.PARAKEET_V3_MODEL, models.REPOS)
        self.assertNotIn("zipformer-bilingual-zh-en", models.REPOS)
        self.assertNotIn("onnx/*.onnx", models.MOONSHINE_FILES)
        self.assertNotIn("*.onnx", models.MOONSHINE_FILES)
        self.assertIn("onnx/encoder_model_quantized.onnx", models.MOONSHINE_FILES)
        self.assertIn("onnx/decoder_model_merged_quantized.onnx", models.MOONSHINE_FILES)
        self.assertTrue(models.is_zipformer(models.X_ASR_MODEL))
        self.assertTrue(models.is_zipformer(models.X_ASR_STREAMING_MODEL))
        self.assertTrue(models.is_parakeet(models.PARAKEET_V3_MODEL))
        self.assertTrue(models.is_streaming_onnx("moonshine-tiny"))
        self.assertTrue(models.is_streaming_onnx("custom-streaming-ctc"))
        self.assertTrue(models.is_streaming_onnx("paraformer-streaming"))
        self.assertFalse(models.is_streaming_onnx("sensevoice-small"))
        self.assertEqual(models.pick_model(0, "auto")[0], models.SENSEVOICE_MODEL)
        self.assertEqual(models.pick_model(0, "zh")[0], models.X_ASR_MODEL)
        self.assertEqual(models.pick_model(0, "en")[0], models.X_ASR_MODEL)

        with tempfile.TemporaryDirectory() as td:
            custom = Path(td) / "colab-ctc"
            custom.mkdir()
            (custom / "model.int8.onnx").write_bytes(b"onnx")
            (custom / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
            (custom / models.MARKER).write_text(
                json.dumps({"name": "colab-ctc", "architecture": "streaming_ctc"}),
                encoding="utf-8",
            )
            self.assertTrue(models._has_required_files(custom))
            self.assertEqual(models.model_architecture(custom), "streaming_ctc")
            path, name, dev, comp = models.select(str(custom), "auto", cuda=False)
            self.assertEqual((path, name, dev, comp), (custom, str(custom), "cpu", "int8"))

            # Relative existing local model directories resolve cleanly while invalid names fail.
            prev_cwd = os.getcwd()
            try:
                os.chdir(td)
                self.assertEqual(models.resolve("colab-ctc"), custom.resolve())
                self.assertEqual(models.resolve("./colab-ctc"), custom.resolve())
                with self.assertRaises(ValueError):
                    models.resolve("../nonexistent-ctc-dir")
                with self.assertRaises(ValueError):
                    models.resolve("")
                with self.assertRaises(models.ModelMissing):
                    models.resolve("missing-model", root=Path(td) / "empty-root")
            finally:
                os.chdir(prev_cwd)


class WorkerStreamingProtocolTests(unittest.TestCase):
    def test_worker_server_streaming_ops_roundtrip(self):
        requests = io.BytesIO()
        write_frame(requests, {"op": "load", "id": 1, "model": "custom-streaming-ctc"})
        write_frame(requests, {"op": "stream_start", "id": 2, "language": "zh"})
        write_frame(
            requests,
            {"op": "stream_chunk", "id": 3, "stream_id": "s-1", "is_final": False},
            np.zeros(1600, dtype=np.float32).tobytes(),
        )
        write_frame(
            requests,
            {"op": "stream_chunk", "id": 4, "stream_id": "s-1", "is_final": True},
            np.zeros(800, dtype=np.float32).tobytes(),
        )
        write_frame(requests, {"op": "stream_reset", "id": 5, "stream_id": "s-1"})
        write_frame(requests, {"op": "shutdown"})
        requests.seek(0)
        replies = io.BytesIO()
        resets: list[str | None] = []

        class FakeStreamEngine:
            model_name = "custom-streaming-ctc"
            device = "cpu"
            supports_live_draft = True
            supports_chunk_streaming = True

            def stream_start(self, language=None):
                self._lang = language or "zh"
                return "s-1"

            def stream_chunk(self, stream_id, audio, is_final=False):
                if not is_final:
                    return (self._lang, "你好", "世")
                return (self._lang, "你好世界", "")

            def stream_reset(self, stream_id=None):
                resets.append(stream_id)

        self.assertEqual(serve(requests, replies, lambda *_a, **_kw: FakeStreamEngine()), 0)
        replies.seek(0)
        frames = [read_frame(replies)[0] for _ in range(6)]
        self.assertEqual(frames[0]["type"], "hello")
        self.assertEqual(frames[1]["type"], "loaded")
        self.assertTrue(frames[1]["fast_streaming"])
        self.assertTrue(frames[1]["chunk_streaming"])
        self.assertEqual(frames[2], {"id": 2, "type": "stream_started", "stream_id": "s-1"})
        self.assertEqual(
            frames[3],
            {
                "id": 3,
                "type": "stream_result",
                "stream_id": "s-1",
                "language": "zh",
                "committed": "你好",
                "unstable": "世",
                "text": "你好世",
                "is_final": False,
            },
        )
        self.assertEqual(
            frames[4],
            {
                "id": 4,
                "type": "stream_result",
                "stream_id": "s-1",
                "language": "zh",
                "committed": "你好世界",
                "unstable": "",
                "text": "你好世界",
                "is_final": True,
            },
        )
        self.assertEqual(frames[5], {"id": 5, "type": "stream_reset", "stream_id": "s-1"})
        self.assertEqual(resets, ["s-1"])

    def test_local_whisper_chunk_streaming_client_roundtrip(self):
        fake_worker_script = textwrap.dedent("""
            import sys
            from livetrans.worker import server

            class StreamEngine:
                model_name = "custom-streaming-ctc"
                device = "cpu"
                supports_live_draft = True
                supports_chunk_streaming = True

                def __init__(self):
                    self.total = 0

                def stream_start(self, language=None):
                    self.total = 0
                    return "st-42"

                def stream_chunk(self, stream_id, audio, is_final=False):
                    self.total += len(audio)
                    if not is_final:
                        return ("en", "hello", f"{self.total}")
                    return ("en", f"hello {self.total}", "")

                def stream_reset(self, stream_id=None):
                    self.total = 0

                def transcribe(self, audio, language=None, draft=False):
                    return ("en", f"full {len(audio)}")

            sys.exit(server.main(lambda *_a, **_kw: StreamEngine()))
        """)

        def popen(_args, **kwargs):
            return subprocess.Popen([sys.executable, "-c", fake_worker_script], **kwargs)

        with tempfile.TemporaryDirectory() as td:
            with mock.patch("livetrans.worker.client.config_dir", return_value=Path(td)):
                client = LocalWhisper(
                    "custom-streaming-ctc",
                    "cpu",
                    worker_factory=lambda rt: WorkerProcess(rt, popen=popen),
                )
                try:
                    self.assertTrue(client.supports_chunk_streaming)
                    self.assertTrue(client.supports_live_draft)
                    sid = client.stream_start("en")
                    self.assertEqual(sid, "st-42")
                    r1 = client.stream_chunk(sid, np.zeros(1000, dtype=np.float32), is_final=False)
                    self.assertEqual(r1, AsrResult("en", "hello 1000", "hello", "1000"))
                    r2 = client.stream_chunk(sid, np.zeros(600, dtype=np.float32), is_final=True)
                    self.assertEqual(r2, AsrResult("en", "hello 1600", "hello 1600", ""))
                    client.stream_reset(sid)
                finally:
                    client.close()


class TranscriberSimulCoreTests(unittest.TestCase):
    def test_transcriber_stabilizes_drafts_with_local_agreement_and_resets_between_utterances(self):
        drafts: list[AsrResult] = []
        finals: list[AsrResult] = []
        seq = iter([
            "Hello world",
            "Hello world how",
            "Hello world how are you",
            "Second utterance starts",
            "Second utterance starts now",
        ])

        class SlidingAsr(AsrEngine):
            supports_live_draft = True

            def transcribe_draft(self, audio, language=None):
                return AsrResult("en", next(seq))

            def transcribe(self, audio, language=None):
                return AsrResult("en", "FINAL")

        class ManualVad:
            def __init__(self, on_segment, on_draft=None, **_kw):
                self.on_segment = on_segment
                self.on_draft = on_draft

            def feed(self, _chunk):
                pass

        tr = Transcriber(
            AppConfig(audio_gain_enabled=False),
            on_speech=lambda r, *_a: finals.append(r),
            report=lambda *_a: None,
            asr_factory=lambda _c: SlidingAsr(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=ManualVad,
            on_draft=drafts.append,
        )
        tr.start()
        try:
            # Utterance 1: 3 progressive drafts -> committed grows monotonically.
            for n in (1, 2, 3):
                tr._vad.on_draft(np.ones(1600 * n, dtype=np.float32))
                _wait_until(lambda target=n: len(drafts) == target)

            self.assertEqual((drafts[0].committed, drafts[0].unstable), ("", "Hello world"))
            self.assertEqual((drafts[1].committed, drafts[1].unstable), ("Hello world", "how"))
            self.assertEqual(
                (drafts[2].committed, drafts[2].unstable),
                ("Hello world how", "are you"),
            )

            # Finalize utterance 1 -> resets stabilizer cleanly.
            tr._vad.on_segment(np.ones(6400, dtype=np.float32))
            _wait_until(lambda: len(finals) == 1)

            # Utterance 2 starts fresh without leaking utterance 1's committed prefix!
            tr._vad.on_draft(np.ones(1600, dtype=np.float32))
            _wait_until(lambda: len(drafts) == 4)
            self.assertEqual(
                (drafts[3].committed, drafts[3].unstable), ("", "Second utterance starts")
            )
            tr._vad.on_draft(np.ones(3200, dtype=np.float32))
            _wait_until(lambda: len(drafts) == 5)
            self.assertEqual(
                (drafts[4].committed, drafts[4].unstable),
                ("Second utterance starts", "now"),
            )
        finally:
            self.assertTrue(tr.stop())

    def test_transcriber_chunk_streaming_sends_incremental_deltas_and_resets_on_pause(self):
        drafts: list[AsrResult] = []
        finals: list[AsrResult] = []
        chunk_calls: list[tuple[str, int, bool]] = []
        resets: list[str | None] = []

        class FakeChunkEngine(AsrEngine):
            supports_live_draft = True
            supports_chunk_streaming = True

            def __init__(self):
                self._n = 0
                self._acc: dict[str, int] = {}

            def stream_start(self, language=None):
                self._n += 1
                sid = f"stream-{self._n}"
                self._acc[sid] = 0
                return sid

            def stream_chunk(self, stream_id, audio, is_final=False):
                chunk_calls.append((stream_id, len(audio), is_final))
                self._acc[stream_id] = self._acc.get(stream_id, 0) + len(audio)
                total = self._acc[stream_id]
                if not is_final:
                    return AsrResult("en", f"c{total} tail", committed=f"c{total}", unstable="tail")
                self._acc.pop(stream_id, None)
                return AsrResult("en", f"final-{total}", committed=f"final-{total}", unstable="")

            def stream_reset(self, stream_id=None):
                resets.append(stream_id)
                if stream_id is None:
                    self._acc.clear()
                else:
                    self._acc.pop(stream_id, None)

            def transcribe(self, audio, language=None):
                raise AssertionError("transcribe fallback should not be called on healthy stream")

        class ManualVad:
            def __init__(self, on_segment, on_draft=None, **_kw):
                self.on_segment = on_segment
                self.on_draft = on_draft

            def feed(self, _chunk):
                pass

            def reset(self):
                pass

        tr = Transcriber(
            AppConfig(audio_gain_enabled=False),
            on_speech=lambda r, *_a: finals.append(r),
            report=lambda *_a: None,
            asr_factory=lambda _c: FakeChunkEngine(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=ManualVad,
            on_draft=drafts.append,
        )
        tr.start()
        try:
            full = np.arange(5000, dtype=np.float32) * 1e-4
            tr._vad.on_draft(full[:1600])
            _wait_until(lambda: len(drafts) == 1)
            tr._vad.on_draft(full[:3200])
            _wait_until(lambda: len(drafts) == 2)
            tr._vad.on_segment(full)
            _wait_until(lambda: len(finals) == 1)

            # Verify true O(1) incremental deltas: 1600 + 1600 + 1800 == 5000 (no re-encode)!
            self.assertEqual(
                chunk_calls,
                [
                    ("stream-1", 1600, False),
                    ("stream-1", 1600, False),
                    ("stream-1", 1800, True),
                ],
            )
            self.assertEqual(drafts[0].committed, "c1600")
            self.assertEqual(drafts[0].unstable, "tail")
            self.assertEqual(drafts[1].committed, "c3200")
            self.assertEqual(finals[0].text, "final-5000")

            # Mid-utterance pause resets the active stream cleanly.
            tr._vad.on_draft(full[:1600])
            _wait_until(lambda: len(drafts) == 3)
            tr.set_paused(True)
            _wait_until(lambda: "stream-2" in resets)
        finally:
            self.assertTrue(tr.stop())

    def test_transcriber_preserves_mixed_cjk_latin_boundary_spacing_in_drafts(self):
        drafts: list[AsrResult] = []
        seq = iter([
            "今天用 ComfyUI 测试",
            "今天用 ComfyUI 测试 SenseVoice 模型",
            "今天用 ComfyUI 测试 SenseVoice 模型很好",
        ])

        class MixedSlidingAsr(AsrEngine):
            supports_live_draft = True

            def transcribe_draft(self, audio, language=None):
                return AsrResult("zh", next(seq))

            def transcribe(self, audio, language=None):
                return AsrResult("zh", "今天用 ComfyUI 测试 SenseVoice 模型很好")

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
            asr_factory=lambda _c: MixedSlidingAsr(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=ManualVad,
            on_draft=drafts.append,
        )
        tr.start()
        try:
            for n in (1, 2, 3):
                tr._vad.on_draft(np.ones(1600 * n, dtype=np.float32))
                _wait_until(lambda target=n: len(drafts) == target)

            self.assertEqual(drafts[1].committed, "今天用 ComfyUI 测试")
            self.assertEqual(drafts[1].unstable, "SenseVoice 模型")
            self.assertEqual(drafts[1].text, "今天用 ComfyUI 测试 SenseVoice 模型")
            self.assertEqual(
                edit_flicker_rate(
                    [d.text for d in drafts], "今天用 ComfyUI 测试 SenseVoice 模型很好"
                ),
                0.0,
            )
        finally:
            self.assertTrue(tr.stop())

    def test_transcriber_resets_stream_id_when_final_stream_chunk_raises(self):
        drafts: list[AsrResult] = []
        finals: list[AsrResult] = []
        resets: list[str | None] = []

        class FailingFinalChunkEngine(AsrEngine):
            supports_live_draft = True
            supports_chunk_streaming = True

            def __init__(self):
                self._n = 0

            def stream_start(self, language=None):
                self._n += 1
                return f"stream-{self._n}"

            def stream_chunk(self, stream_id, audio, is_final=False):
                if not is_final:
                    return AsrResult("en", "hello tail", committed="hello", unstable="tail")
                raise RuntimeError("final chunk failed")

            def stream_reset(self, stream_id=None):
                resets.append(stream_id)

            def transcribe(self, audio, language=None):
                return AsrResult("en", f"fallback-{len(audio)}")

        class ManualVad:
            def __init__(self, on_segment, on_draft=None, **_kw):
                self.on_segment = on_segment
                self.on_draft = on_draft

            def feed(self, _chunk):
                pass

        tr = Transcriber(
            AppConfig(audio_gain_enabled=False),
            on_speech=lambda r, *_a: finals.append(r),
            report=lambda *_a: None,
            asr_factory=lambda _c: FailingFinalChunkEngine(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=ManualVad,
            on_draft=drafts.append,
        )
        tr.start()
        try:
            # Case 1: active stream continued into final segment (active_stream_id cleared early).
            full = np.arange(3200, dtype=np.float32) * 1e-4
            tr._vad.on_draft(full[:1600])
            _wait_until(lambda: len(drafts) == 1)
            tr._vad.on_segment(full)
            _wait_until(lambda: len(finals) == 1)
            self.assertEqual(finals[0].text, "fallback-3200")
            self.assertIn("stream-1", resets)

            # Case 2: fresh final segment without prior draft also resets sid on error.
            tr._vad.on_segment(np.ones(2000, dtype=np.float32))
            _wait_until(lambda: len(finals) == 2)
            self.assertEqual(finals[1].text, "fallback-2000")
            self.assertIn("stream-2", resets)
        finally:
            self.assertTrue(tr.stop())


class PackagingAndIsolationTests(unittest.TestCase):
    def test_streaming_onnx_listed_in_spec_and_package_check_and_stays_isolated(self):
        root = Path(__file__).resolve().parents[1]
        spec_text = (root / "packaging" / "livetrans.spec").read_text(encoding="utf-8")
        check_text = (root / "scripts" / "check_windows_package.py").read_text(encoding="utf-8")
        self.assertIn("streaming_onnx.py", spec_text)
        self.assertIn("livetrans.worker.streaming_onnx", spec_text)
        self.assertIn("livetrans.translate.local_ct2", spec_text)
        self.assertIn("streaming_onnx.py", check_text)

        # Ensure streaming_onnx stays isolated from the host livetrans app and PyTorch.
        stt_engines = (
            root / "packages" / "livetrans-stt" / "src" / "livetrans_stt" / "engines"
        )
        for candidate in (
            root / "livetrans" / "worker" / "streaming_onnx.py",
            stt_engines / "streaming_onnx.py",
        ):
            tree = ast.parse(candidate.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        self.assertNotEqual(top, "torch")
                        self.assertNotEqual(top, "livetrans")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    top = mod.split(".", 1)[0]
                    self.assertNotEqual(top, "torch")
                    if node.level == 0:
                        self.assertNotEqual(top, "livetrans")


if __name__ == "__main__":
    unittest.main()
