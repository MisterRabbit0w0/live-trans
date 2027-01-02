"""Offline unit tests for macOS backend, Apple Silicon accel, 2026 STT engines & short-link opts."""
from __future__ import annotations

import ast
import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from livetrans.asr.base import AsrEngine, AsrResult
from livetrans.audio import macos as mac_audio
from livetrans.audio.base import _lowpass_kernel, to_mono_16k
from livetrans.audio.vad import FRAME_SIZE, VadSegmenter
from livetrans.config import AppConfig, TranslateConfig
from livetrans.events import Translation, Utterance
from livetrans.transcriber import Transcriber
from livetrans.translate.base import Translator
from livetrans.translate.local_ct2 import LocalCT2Translator, _resolve_ct2_device
from livetrans.translate.stage import SpeculativeDraftTranslator, TranslationStage
from livetrans.worker import accel, models
from livetrans.worker.engine import load_engine
from livetrans.worker.parakeet import ParakeetTdtEngine, nemo_mel_features
from livetrans.worker.sensevoice import clean_cjk_spacing
from livetrans.worker.streaming_onnx import _decode_pieces
from livetrans.worker.zipformer import ZipformerTransducerEngine

REPO_ROOT = Path(__file__).resolve().parents[1]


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


class MacOsBackendTests(unittest.TestCase):
    def test_macos_version_and_coreaudio_tap_threshold(self):
        with (
            mock.patch.object(mac_audio.sys, "platform", "darwin"),
            mock.patch.object(
                mac_audio.platform, "mac_ver", return_value=("14.2.1", ("", "", ""), "arm64")
            ),
        ):
            self.assertEqual(mac_audio.macos_version(), (14, 2))
            self.assertTrue(mac_audio.supports_coreaudio_tap())

        with (
            mock.patch.object(mac_audio.sys, "platform", "darwin"),
            mock.patch.object(
                mac_audio.platform, "mac_ver", return_value=("14.1", ("", "", ""), "arm64")
            ),
        ):
            self.assertEqual(mac_audio.macos_version(), (14, 1))
            self.assertFalse(mac_audio.supports_coreaudio_tap())

        with (
            mock.patch.object(mac_audio.sys, "platform", "darwin"),
            mock.patch.object(
                mac_audio.platform, "mac_ver", return_value=("15.3", ("", "", ""), "arm64")
            ),
        ):
            self.assertTrue(mac_audio.supports_coreaudio_tap())

        with mock.patch.object(mac_audio.sys, "platform", "linux"):
            self.assertEqual(mac_audio.macos_version(), (0, 0))
            self.assertFalse(mac_audio.supports_coreaudio_tap())

    def test_decode_pcm_bytes_handles_float32_int16_int32_planar_and_empty(self):
        self.assertEqual(
            mac_audio._decode_pcm_bytes(
                b"",
                rate=16000,
                channels=1,
                bits_per_channel=32,
                format_flags=mac_audio.FLAG_IS_FLOAT,
            ).size,
            0,
        )

        # Native 16 kHz mono float32 little-endian.
        src = np.linspace(-0.5, 0.5, 320, dtype=np.float32)
        out_f32 = mac_audio._decode_pcm_bytes(
            src.astype("<f4").tobytes(),
            rate=16000,
            channels=1,
            bits_per_channel=32,
            format_flags=mac_audio.FLAG_IS_FLOAT,
        )
        np.testing.assert_allclose(out_f32, src, atol=1e-6)

        # 16-bit signed integer PCM -> normalized float32.
        i16 = np.array([0, 16384, -16384, 32767], dtype="<i2")
        out_i16 = mac_audio._decode_pcm_bytes(
            i16.tobytes(),
            rate=16000,
            channels=1,
            bits_per_channel=16,
            format_flags=mac_audio.FLAG_IS_SIGNED_INT,
        )
        np.testing.assert_allclose(out_i16, np.array([0.0, 0.5, -0.5, 32767 / 32768.0]), atol=1e-4)

        # 32-bit signed integer big-endian PCM.
        i32 = np.array([0, 1 << 30, -(1 << 30)], dtype=">i4")
        out_i32 = mac_audio._decode_pcm_bytes(
            i32.tobytes(),
            rate=16000,
            channels=1,
            bits_per_channel=32,
            format_flags=mac_audio.FLAG_IS_SIGNED_INT | mac_audio.FLAG_IS_BIG_ENDIAN,
        )
        np.testing.assert_allclose(out_i32, np.array([0.0, 0.5, -0.5]), atol=1e-5)

        # Planar (non-interleaved) stereo 48 kHz -> mono 16 kHz.
        ch0 = np.full(480, 0.2, dtype=np.float32)
        ch1 = np.full(480, 0.6, dtype=np.float32)
        planar = np.concatenate([ch0, ch1]).astype("<f4").tobytes()
        out_planar = mac_audio._decode_pcm_bytes(
            planar,
            rate=48000,
            channels=2,
            bits_per_channel=32,
            format_flags=mac_audio.FLAG_IS_FLOAT | mac_audio.NON_INTERLEAVED,
        )
        self.assertEqual(len(out_planar), 160)
        np.testing.assert_allclose(out_planar, np.full(160, 0.4, dtype=np.float32), atol=1e-4)

    def test_coreaudio_tap_capture_streams_pcm_and_reports_startup_error(self):
        pcm = np.linspace(-0.25, 0.25, mac_audio.TAP_CHUNK_SAMPLES * 2, dtype="<f4")
        received: list[np.ndarray] = []
        seen_args: list[list[str]] = []

        class FakeProc:
            def __init__(self, args, **_kw):
                seen_args.append(list(args))
                self.stdout = io.BytesIO(pcm.tobytes())
                self.stderr = io.BytesIO(b"READY\n")
                self.returncode = None
                self.terminated = False

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

            def kill(self):
                self.returncode = -9

        with tempfile.TemporaryDirectory() as td:
            helper = Path(td) / "livetrans-audio-tap"
            helper.write_bytes(b"#!/bin/sh\n")
            helper.chmod(0o755)

            cap = mac_audio.CoreAudioTapCapture(
                received.append,
                helper_path=helper,
                app="Safari",
                pid=4242,
                popen=FakeProc,
            )
            cap.start()
            _wait_until(lambda: sum(len(c) for c in received) >= len(pcm))
            self.assertTrue(cap.stop())

            self.assertEqual(
                seen_args[0],
                [str(helper), "--sample-rate", "16000", "--channels", "1", "--pid", "4242"],
            )
            joined = np.concatenate(received)
            np.testing.assert_allclose(joined, pcm, atol=1e-6)

            # Startup failure before READY surfaces actionable permission message.
            class FailingProc(FakeProc):
                def __init__(self, args, **_kw):
                    super().__init__(args)
                    self.stdout = io.BytesIO(b"")
                    self.stderr = io.BytesIO(b"ERROR: tap permission denied\n")
                    self.returncode = 1

            bad_cap = mac_audio.CoreAudioTapCapture(
                received.append, helper_path=helper, popen=FailingProc
            )
            with self.assertRaises(RuntimeError) as err:
                bad_cap.start()
            self.assertIn("tap permission denied", str(err.exception))

    def test_mac_backend_auto_selects_coreaudio_tap_or_screencapturekit(self):
        backend = mac_audio.MacBackend()
        fake_helper = Path("/tmp/fake-livetrans-audio-tap")

        with (
            mock.patch.object(mac_audio, "supports_coreaudio_tap", return_value=True),
            mock.patch.object(mac_audio, "find_audio_tap_helper", return_value=fake_helper),
        ):
            self.assertIn("Core Audio Process Tap", backend.system_hint)
            sys_cap = backend.open_system(lambda _c: None)
            self.assertIsInstance(sys_cap, mac_audio.CoreAudioTapCapture)
            app_cap = backend.open_app(lambda _c: None, "Chrome")
            self.assertIsInstance(app_cap, mac_audio.CoreAudioTapCapture)
            # Explicit display selection falls back to ScreenCaptureKit.
            disp_cap = backend.open_system(lambda _c: None, device="2")
            self.assertIsInstance(disp_cap, mac_audio.ScreenCaptureKitCapture)

        with (
            mock.patch.object(mac_audio, "supports_coreaudio_tap", return_value=False),
            mock.patch.object(mac_audio, "find_audio_tap_helper", return_value=None),
        ):
            self.assertIn("ScreenCaptureKit", backend.system_hint)
            self.assertIsInstance(
                backend.open_system(lambda _c: None), mac_audio.ScreenCaptureKitCapture
            )
            self.assertIsInstance(
                backend.open_app(lambda _c: None, "Safari"), mac_audio.ScreenCaptureKitCapture
            )

        # list_apps returns NSWorkspace apps cleanly even when Screen Recording is denied.
        with (
            mock.patch.object(
                mac_audio,
                "_running_workspace_apps",
                return_value=[("Zoom", "us.zoom.xos", 101), ("Chrome", "com.google.Chrome", 102)],
            ),
            mock.patch.object(mac_audio, "check_screen_recording_permission", return_value=False),
        ):
            apps = backend.list_apps()
            self.assertEqual([a.name for a in apps], ["Chrome", "Zoom"])

    def test_screencapturekit_preflight_blocks_denied_permission(self):
        cap = mac_audio.ScreenCaptureKitCapture(lambda _c: None)
        with mock.patch.object(mac_audio, "check_screen_recording_permission", return_value=False):
            with self.assertRaises(RuntimeError) as err:
                cap.start()
            self.assertIn("屏幕录制权限", str(err.exception))


class AccelAndMacModelsTests(unittest.TestCase):
    def test_apple_silicon_thread_budget_and_ct2_normalization(self):
        accel.apple_p_core_count.cache_clear()
        with (
            mock.patch.object(accel, "is_apple_silicon", return_value=True),
            mock.patch.object(
                accel.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="8\n", stderr=""),
            ),
        ):
            self.assertEqual(accel.apple_p_core_count(), 8)
            self.assertEqual(accel.default_onnx_threads(max_threads=4), 4)
            self.assertEqual(accel.default_onnx_threads(max_threads=10), 7)
        accel.apple_p_core_count.cache_clear()

        self.assertEqual(accel.normalize_ct2_device("mps"), ("cpu", "int8"))
        self.assertEqual(accel.normalize_ct2_device("coreml"), ("cpu", "int8"))
        self.assertEqual(_resolve_ct2_device("mps"), ("cpu", "int8"))

    def test_create_onnx_session_coreml_and_fallback(self):
        calls: list[list] = []

        def fake_session(path, opts, providers):
            calls.append(list(providers))
            if any(
                (isinstance(p, tuple) and p[0] == "CoreMLExecutionProvider")
                or p == "CoreMLExecutionProvider"
                for p in providers
            ):
                raise RuntimeError("CoreML unsupported op")
            return SimpleNamespace(path=path, providers=providers)

        with (
            mock.patch.object(accel, "is_apple_silicon", return_value=True),
            mock.patch.object(
                accel,
                "available_onnx_providers",
                return_value=("CoreMLExecutionProvider", "CPUExecutionProvider"),
            ),
        ):
            sess, dev = accel.create_onnx_session(
                "model.onnx", device="mps", session_cls=fake_session
            )
            self.assertEqual(dev, "cpu")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], ["CPUExecutionProvider"])
            self.assertEqual(sess.path, "model.onnx")

    def test_frozen_macos_models_dir_uses_application_support(self):
        fake_home = Path("/Users/tester")
        with (
            mock.patch.object(models.sys, "frozen", True, create=True),
            mock.patch.object(models.sys, "platform", "darwin"),
            mock.patch.object(models.Path, "home", return_value=fake_home),
        ):
            self.assertEqual(
                models.models_dir(),
                fake_home / "Library" / "Application Support" / "livetrans" / "models",
            )

    def test_select_normalizes_mps_for_whisper_and_preserves_for_onnx(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Install Whisper small + X-ASR Zipformer2.
            w_dir = models.folder("small", root)
            w_dir.mkdir(parents=True)
            (w_dir / "config.json").write_text("{}", encoding="utf-8")
            (w_dir / "model.bin").write_bytes(b"bin")
            models._write_marker_atomic(w_dir, {"name": "small"})

            x_dir = models.folder(models.X_ASR_MODEL, root)
            x_dir.mkdir(parents=True)
            for fn in ("encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx"):
                (x_dir / fn).write_bytes(b"onnx")
            (x_dir / "tokens.txt").write_text("<blk> 0\n", encoding="utf-8")
            models._write_marker_atomic(x_dir, {"name": models.X_ASR_MODEL})

            _, w_name, w_dev, w_comp = models.select("small", "mps", cuda=False, root=root)
            self.assertEqual((w_name, w_dev, w_comp), ("small", "cpu", "int8"))

            _, x_name, x_dev, x_comp = models.select(
                models.X_ASR_MODEL, "mps", cuda=False, root=root
            )
            self.assertEqual((x_name, x_dev, x_comp), (models.X_ASR_MODEL, "mps", "int8"))


class ZipformerAndParakeetEngineTests(unittest.TestCase):
    def test_zipformer_offline_cache_hotwords_and_reusable_draft(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder-epoch-99-avg-1.int8.onnx").write_bytes(b"enc")
            (model_dir / "decoder-epoch-99-avg-1.onnx").write_bytes(b"dec")
            (model_dir / "joiner-epoch-99-avg-1.int8.onnx").write_bytes(b"joi")
            (model_dir / "tokens.txt").write_text(
                "\n".join([
                    "<blk> 0",
                    "\u2581Monday 1",
                    ", 2",
                    "\u2581coffee 3",
                    "\u2581Comfy 4",
                    "UI 5",
                ])
                + "\n",
                encoding="utf-8",
            )
            models._write_marker_atomic(model_dir, {"name": models.X_ASR_MODEL})

            class FakeEnc:
                def get_modelmeta(self):
                    return SimpleNamespace(custom_metadata_map={})

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="x", shape=["N", "T", 80], type="tensor(float)"),
                        SimpleNamespace(name="x_lens", shape=["N"], type="tensor(int64)"),
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(
                            name="encoder_out", shape=["N", "T", 512], type="tensor(float)"
                        ),
                        SimpleNamespace(name="encoder_out_lens", shape=["N"], type="tensor(int64)"),
                    ]

                def run(self, _outs, _feed):
                    # 4 encoder frames encoded by frame index 0, 1, 2, 3.
                    enc = np.zeros((1, 4, 512), dtype=np.float32)
                    for i in range(4):
                        enc[0, i, 0] = float(i)
                    return [enc, np.array([4], dtype=np.int64)]

            class FakeDec:
                def get_inputs(self):
                    return [SimpleNamespace(name="y", shape=["N", 2], type="tensor(int64)")]

                def run(self, _outs, feed):
                    last_tok = int(feed["y"][0, -1])
                    out = np.zeros((1, 512), dtype=np.float32)
                    out[0, 0] = float(last_tok)
                    return [out]

            class FakeJoi:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="encoder_out", shape=["N", 512], type="tensor(float)"),
                        SimpleNamespace(name="decoder_out", shape=["N", 512], type="tensor(float)"),
                    ]

                def run(self, _outs, feed):
                    t_idx = int(round(float(feed["encoder_out"][0, 0])))
                    last_tok = int(round(float(feed["decoder_out"][0, 0])))
                    logits = np.full((1, 6), -6.0, dtype=np.float32)
                    # Frame 0: Monday -> then blank
                    if t_idx == 0:
                        logits[0, 1 if last_tok == 0 else 0] = 6.0
                    # Frame 1: comma -> then blank
                    elif t_idx == 1:
                        logits[0, 2 if last_tok == 1 else 0] = 6.0
                    # Frame 2: "coffee" (4.5) narrowly ahead of hotword "Comfy" (3.8)
                    elif t_idx == 2:
                        if last_tok == 2:
                            logits[0, 3] = 4.5
                            logits[0, 4] = 3.8
                        else:
                            logits[0, 0] = 6.0
                    # Frame 3: UI -> then blank
                    else:
                        logits[0, 5 if last_tok in (3, 4) else 0] = 6.0
                    return [logits]

            def fake_create(path, **_kw):
                name = Path(path).name
                if "encoder" in name:
                    return FakeEnc(), "cpu"
                if "decoder" in name:
                    return FakeDec(), "cpu"
                return FakeJoi(), "cpu"

            with mock.patch(
                "livetrans.worker.zipformer.create_onnx_session", side_effect=fake_create
            ):
                eng = load_engine(
                    str(model_dir),
                    device="cpu",
                    cuda=False,
                    hotwords="ComfyUI, Monday => Tuesday",
                )

            self.assertIsInstance(eng, ZipformerTransducerEngine)
            self.assertTrue(eng.supports_live_draft)
            self.assertFalse(eng.supports_chunk_streaming)
            self.assertTrue(eng.reusable_draft)

            wav = np.random.default_rng(3).normal(0.0, 0.1, 16000).astype(np.float32)
            lang_d, text_d = eng.transcribe(wav[:8000], draft=True)
            self.assertEqual((lang_d, text_d), ("en", "Tuesday, ComfyUI"))
            self.assertEqual(eng._fbank_cache.misses, 1)

            lang_f, text_f = eng.transcribe(wav, draft=False)
            self.assertEqual((lang_f, text_f), ("en", "Tuesday, ComfyUI"))
            self.assertEqual(eng._fbank_cache.hits, 1)

    def test_zipformer_streaming_state_carryover_and_final_flush(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "encoder.int8.onnx").write_bytes(b"enc")
            (model_dir / "decoder.onnx").write_bytes(b"dec")
            (model_dir / "joiner.int8.onnx").write_bytes(b"joi")
            (model_dir / "tokens.txt").write_text(
                "<blk> 0\n你 1\n好 2\n吗 3\n", encoding="utf-8"
            )
            models._write_marker_atomic(model_dir, {"name": models.X_ASR_STREAMING_MODEL})

            seen_processed_lens: list[int] = []

            class FakeStreamEnc:
                def get_modelmeta(self):
                    return SimpleNamespace(
                        custom_metadata_map={"T": "12", "decode_chunk_len": "8"}
                    )

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="x", shape=["N", 12, 80], type="tensor(float)"),
                        SimpleNamespace(
                            name="cached_key_0", shape=[4, "N", 8], type="tensor(float)"
                        ),
                        SimpleNamespace(name="processed_lens", shape=["N"], type="tensor(int64)"),
                    ]

                def get_outputs(self):
                    return [
                        SimpleNamespace(
                            name="encoder_out", shape=["N", 2, 512], type="tensor(float)"
                        ),
                        SimpleNamespace(
                            name="new_cached_key_0", shape=[4, "N", 8], type="tensor(float)"
                        ),
                        SimpleNamespace(
                            name="new_processed_lens", shape=["N"], type="tensor(int64)"
                        ),
                    ]

                def run(self, _outs, feed):
                    step = int(feed["processed_lens"][0])
                    seen_processed_lens.append(step)
                    enc = np.zeros((1, 1, 512), dtype=np.float32)
                    enc[0, 0, 0] = float(step + 1)
                    return [enc, feed["cached_key_0"] + 1.0, feed["processed_lens"] + 1]

            class FakeDec:
                def get_inputs(self):
                    return [SimpleNamespace(name="y", shape=["N", 2], type="tensor(int64)")]

                def run(self, _outs, feed):
                    out = np.zeros((1, 512), dtype=np.float32)
                    out[0, 0] = float(feed["y"][0, -1])
                    return [out]

            class FakeJoi:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="encoder_out", shape=["N", 512], type="tensor(float)"),
                        SimpleNamespace(name="decoder_out", shape=["N", 512], type="tensor(float)"),
                    ]

                def run(self, _outs, feed):
                    step = int(round(float(feed["encoder_out"][0, 0])))
                    last = int(round(float(feed["decoder_out"][0, 0])))
                    logits = np.full((1, 4), -6.0, dtype=np.float32)
                    if 1 <= step <= 3 and last != step:
                        logits[0, step] = 6.0
                    else:
                        logits[0, 0] = 6.0
                    return [logits]

            def fake_create(path, **_kw):
                name = Path(path).name
                if "encoder" in name:
                    return FakeStreamEnc(), "cpu"
                if "decoder" in name:
                    return FakeDec(), "cpu"
                return FakeJoi(), "cpu"

            with mock.patch(
                "livetrans.worker.zipformer.create_onnx_session", side_effect=fake_create
            ):
                eng = load_engine(str(model_dir), device="cpu", cuda=False)

            self.assertIsInstance(eng, ZipformerTransducerEngine)
            self.assertTrue(eng.supports_chunk_streaming)
            self.assertFalse(eng.reusable_draft)

            sid = eng.stream_start("zh")
            # 20 frames (3440 samples) -> processes 2 windows (0, 1) -> tokens [1, 2]
            lang, comm, unst = eng.stream_chunk(
                sid, np.zeros(3440, dtype=np.float32), is_final=False
            )
            self.assertEqual((lang, comm, unst), ("zh", "你", "好"))
            # Finalizing flushes right context -> token 3 committed, stream cleaned up.
            lang_f, comm_f, unst_f = eng.stream_chunk(
                sid, np.empty(0, dtype=np.float32), is_final=True
            )
            self.assertEqual((lang_f, comm_f, unst_f), ("zh", "你好吗", ""))
            self.assertGreaterEqual(len(seen_processed_lens), 3)
            self.assertEqual(seen_processed_lens[:3], [0, 1, 2])
            self.assertEqual(eng._streams, {})

    def test_parakeet_tdt_duration_skipping_and_hotwords(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td)
            (model_dir / "nemo128.onnx").write_bytes(b"pre")
            (model_dir / "encoder-model.int8.onnx").write_bytes(b"enc")
            (model_dir / "decoder_joint-model.int8.onnx").write_bytes(b"dec")
            (model_dir / "vocab.txt").write_text(
                "<unk> 0\n\u2581Hello 1\n\u2581world 2\n! 3\n<blk> 4\n",
                encoding="utf-8",
            )
            (model_dir / "config.json").write_text(
                json.dumps({"decoder_layers": 2, "decoder_hidden_size": 8}),
                encoding="utf-8",
            )
            models._write_marker_atomic(model_dir, {"name": models.PARAKEET_V3_MODEL})

            visited_steps: list[int] = []

            class FakePre:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="waveforms"),
                        SimpleNamespace(name="waveforms_lens"),
                    ]

                def run(self, _outs, _feed):
                    return [
                        np.zeros((1, 128, 32), dtype=np.float32),
                        np.array([32], dtype=np.int64),
                    ]

            class FakeEnc:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="audio_signal"),
                        SimpleNamespace(name="length"),
                    ]

                def run(self, _outs, _feed):
                    out = np.zeros((1, 16, 6), dtype=np.float32)
                    for i in range(6):
                        out[0, 0, i] = float(i)
                    return [out, np.array([6], dtype=np.int64)]

            class FakeDecJoint:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="encoder_outputs"),
                        SimpleNamespace(name="targets"),
                        SimpleNamespace(name="target_length"),
                        SimpleNamespace(name="input_states_1"),
                        SimpleNamespace(name="input_states_2"),
                    ]

                def run(self, _outs, feed):
                    t = int(round(float(feed["encoder_outputs"][0, 0, 0])))
                    visited_steps.append(t)
                    # Vocab size 5 (0..4 where 4=<blk>) + 5 durations [0..4] = 10 logits.
                    logits = np.full((1, 1, 1, 10), -6.0, dtype=np.float32)
                    if t == 0:
                        logits[0, 0, 0, 1] = 6.0  # "Hello"
                        logits[0, 0, 0, 5 + 3] = 6.0  # skip +3 frames -> t=3!
                    elif t == 3:
                        logits[0, 0, 0, 2] = 6.0  # "world"
                        logits[0, 0, 0, 5 + 2] = 6.0  # skip +2 frames -> t=5!
                    elif t == 5:
                        logits[0, 0, 0, 3] = 6.0  # "!"
                        logits[0, 0, 0, 5 + 1] = 6.0  # skip +1 -> t=6 (done)
                    else:
                        logits[0, 0, 0, 4] = 6.0  # <blk>
                        logits[0, 0, 0, 5 + 1] = 6.0
                    return [
                        logits,
                        np.array([1], dtype=np.int32),
                        feed["input_states_1"],
                        feed["input_states_2"],
                    ]

            def fake_create(path, **_kw):
                name = Path(path).name
                if "nemo" in name:
                    return FakePre(), "cpu"
                if "encoder" in name:
                    return FakeEnc(), "cpu"
                return FakeDecJoint(), "cpu"

            with mock.patch(
                "livetrans.worker.parakeet.create_onnx_session", side_effect=fake_create
            ):
                eng = load_engine(
                    str(model_dir),
                    device="cpu",
                    cuda=False,
                    hotwords="world => LiveTrans",
                )

            self.assertIsInstance(eng, ParakeetTdtEngine)
            self.assertTrue(eng.reusable_draft)
            lang, text = eng.transcribe(np.zeros(8000, dtype=np.float32))
            self.assertEqual((lang, text), ("en", "Hello LiveTrans!"))
            # TDT duration jumps skipped frames 1, 2, 4 cleanly!
            self.assertEqual(visited_steps, [0, 3, 5])


class ShortLinkOptimizationTests(unittest.TestCase):
    def test_to_mono_16k_exact_integer_decimation_matches_interp(self):
        rng = np.random.default_rng(7)
        stereo_48k = rng.normal(0.0, 0.2, 4800 * 2).astype(np.float32)  # 100 ms stereo @ 48 kHz
        fast = to_mono_16k(stereo_48k, 48000, 2)
        self.assertEqual(len(fast), 1600)

        # Reference: explicit FIR + np.interp path.
        mono = stereo_48k.reshape(-1, 2).mean(axis=1)
        kernel = _lowpass_kernel(48000)
        pad = len(kernel) // 2
        filtered = np.convolve(np.pad(mono, pad, mode="edge"), kernel, mode="valid")
        x_old = np.linspace(0.0, 1.0, num=len(filtered), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=1600, endpoint=False)
        ref = np.interp(x_new, x_old, filtered).astype(np.float32)
        np.testing.assert_allclose(fast, ref, atol=1e-6)

    def test_vad_pre_endpoint_draft_matches_final_segment_bit_for_bit(self):
        drafts: list[np.ndarray] = []
        finals: list[np.ndarray] = []
        # 20 frames speech (640 ms) + 12 frames silence (384 ms > 350 ms silence_ms).
        probs = [0.9] * 20 + [0.0] * 12

        class ScriptedSilero:
            def __init__(self):
                self.i = 0

            def reset(self):
                self.i = 0

            def prob(self, _frame):
                v = probs[self.i] if self.i < len(probs) else 0.0
                self.i += 1
                return v

        audio = np.arange(FRAME_SIZE * len(probs), dtype=np.float32) * 1e-4
        with mock.patch("livetrans.audio.vad._SileroOnnx", ScriptedSilero):
            vad = VadSegmenter(
                on_segment=finals.append,
                on_draft=drafts.append,
                silence_ms=350,
                draft_min_ms=350,
                draft_interval_ms=320,
            )
            vad.feed(audio)

        self.assertEqual(len(finals), 1)
        self.assertGreaterEqual(len(drafts), 2)
        # The pre-endpoint speculative draft emitted at silence_run==3 is bit-for-bit
        # identical to the finalized segment emitted ~224 ms later!
        np.testing.assert_array_equal(drafts[-1], finals[0])

    def test_transcriber_reuses_exact_draft_in_zero_ms_only_when_reusable_draft_true(self):
        finals: list[AsrResult] = []
        draft_calls = 0
        final_calls = 0

        class ReusableAsr(AsrEngine):
            supports_live_draft = True
            reusable_draft = True

            def transcribe_draft(self, audio, language=None):
                nonlocal draft_calls
                draft_calls += 1
                return AsrResult("en", "Pre-endpoint match")

            def transcribe(self, audio, language=None):
                nonlocal final_calls
                final_calls += 1
                return AsrResult("en", "Should not rerun on exact match")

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
            asr_factory=lambda _c: ReusableAsr(),
            capture_factory=lambda _c, _cb: _NoopCapture(),
            vad_factory=ManualVad,
            on_draft=lambda _r: None,
        )
        tr.start()
        try:
            clip = np.linspace(-0.2, 0.2, 8000, dtype=np.float32)
            # 1) Exact same audio from pre-endpoint draft -> final reuses in 0 ms!
            tr._vad.on_draft(clip)
            _wait_until(lambda: draft_calls == 1)
            tr._vad.on_segment(clip)
            _wait_until(lambda: len(finals) == 1)
            self.assertEqual(finals[0].text, "Pre-endpoint match")
            self.assertEqual(final_calls, 0)

            # 2) Audio grew by > 64 ms (2000 samples) -> must run full transcribe!
            tr._vad.on_draft(clip)
            _wait_until(lambda: draft_calls == 2)
            tr._vad.on_segment(np.concatenate([clip, np.ones(2000, dtype=np.float32)]))
            _wait_until(lambda: len(finals) == 2)
            self.assertEqual(finals[1].text, "Should not rerun on exact match")
            self.assertEqual(final_calls, 1)
        finally:
            self.assertTrue(tr.stop())

    def test_local_ct2_cooperative_cancel_and_stage_exact_draft_reuse(self):
        # 1) LocalCT2Translator aborts cleanly on cancel event at the next token step.
        class FakeTok:
            def encode(self, text, add_special_tokens=False):
                return SimpleNamespace(tokens=text.split())

            def token_to_id(self, tok):
                return {"<|im_end|>": 99, "a": 1, "b": 2, "c": 3}.get(tok)

            def decode(self, ids, skip_special_tokens=True):
                m = {1: "你", 2: "好", 3: "世界"}
                return "".join(m.get(i, "") for i in ids)

        cancel_ev = threading.Event()
        steps_generated = 0

        class SlowGen:
            def generate_tokens(self, _prompt_tokens, **kwargs):
                nonlocal steps_generated
                cb = kwargs.get("callback")
                for tid, tok in ((1, "a"), (2, "b"), (3, "c")):
                    steps_generated += 1
                    step = SimpleNamespace(token_id=tid, token=tok)
                    if cb and cb(step):
                        break
                    yield step
                    cancel_ev.set()

        tr = LocalCT2Translator(
            model="custom-ct2",
            target_language="中文",
            arch="causal",
            ct2_engine=SlowGen(),
            tokenizer=FakeTok(),
            model_meta={"name": "custom-ct2", "arch": "causal"},
        )
        deltas: list[str] = []
        aborted = tr.translate_stream(
            "hello world", source_language="en", on_delta=deltas.append, cancel=cancel_ev
        )
        self.assertEqual(aborted, "")
        self.assertEqual(deltas, ["你"])
        self.assertLessEqual(steps_generated, 2)

        # 2) TranslationStage reuses exact completed draft translation in 0 ms in local mode.
        finals: list[Translation] = []
        draft_outs: list[str] = []
        translate_calls: list[str] = []

        class StreamableLocal(Translator):
            def translate(self, text, source_language="", history=None):
                translate_calls.append(f"sync:{text}")
                return f"译:{text}"

            def translate_stream(
                self,
                text,
                source_language="",
                history=None,
                *,
                on_delta=None,
                inflight_prev=None,
                cancel=None,
            ):
                translate_calls.append(f"stream:{text}")
                if on_delta:
                    on_delta(f"译:{text}")
                return f"译:{text}"

        stage = TranslationStage(
            TranslateConfig(backend="local", local_model="custom", draft_translate=True),
            on_translation=finals.append,
            report=lambda *_a: None,
            local_translator_factory=lambda _c: StreamableLocal(),
            on_draft_translation=draft_outs.append,
        )
        stage.start()
        try:
            stage.submit_draft("Exact utterance text", "en", committed="Exact utterance text")
            _wait_until(lambda: draft_outs == ["译:Exact utterance text"])
            # Simulate Session._on_speech: reset_draft then submit identical utterance.
            stage.reset_draft(emit_clear=False)
            stage.submit(Utterance(1, "Exact utterance text", "en", 0.0, 1.0))
            self.assertEqual(len(finals), 1)
            self.assertEqual(finals[0].text, "译:Exact utterance text")
            # Local translator ran ONCE (for draft), ZERO redundant final calls!
            self.assertEqual(translate_calls, ["stream:Exact utterance text"])
        finally:
            stage.stop()


class PackagingAndWorkerIsolationTests(unittest.TestCase):
    def test_worker_modules_stay_isolated_and_synced_across_windows_and_macos_specs(self):
        required_workers = (
            "accel.py",
            "zipformer.py",
            "parakeet.py",
            "sensevoice.py",
            "streaming_onnx.py",
            "engine.py",
            "models.py",
        )
        files_to_check = (
            REPO_ROOT / "packaging" / "livetrans.spec",
            REPO_ROOT / "packaging" / "livetrans-macos.spec",
            REPO_ROOT / "scripts" / "check_windows_package.py",
            REPO_ROOT / "scripts" / "check_macos_package.py",
        )
        for path in files_to_check:
            text = path.read_text(encoding="utf-8")
            for mod in required_workers:
                self.assertIn(mod, text, msg=f"{mod} missing in {path.name}")

        # Verify zero host app imports and zero torch imports in standalone STT engines.
        stt_src = REPO_ROOT / "packages" / "livetrans-stt" / "src" / "livetrans_stt"
        for candidate in (
            REPO_ROOT / "livetrans" / "worker" / "accel.py",
            REPO_ROOT / "livetrans" / "worker" / "zipformer.py",
            REPO_ROOT / "livetrans" / "worker" / "parakeet.py",
            stt_src / "accel.py",
            stt_src / "engines" / "zipformer.py",
            stt_src / "engines" / "parakeet.py",
        ):
            tree = ast.parse(candidate.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        self.assertNotEqual(top, "torch")
                        self.assertNotEqual(top, "livetrans")
                        self.assertNotEqual(top, "livetrans_mt")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    top = mod.split(".", 1)[0]
                    self.assertNotEqual(top, "torch")
                    if node.level == 0:
                        self.assertNotEqual(top, "livetrans")
                        self.assertNotEqual(top, "livetrans_mt")

        # Verify macOS Swift helper and workflow exist and are clean.
        self.assertTrue((REPO_ROOT / "packaging" / "macos" / "livetrans-audio-tap.swift").is_file())
        self.assertTrue((REPO_ROOT / "scripts" / "build_macos.py").is_file())
        self.assertTrue((REPO_ROOT / ".github" / "workflows" / "macos.yml").is_file())


class JapaneseAndKoreanSolutionTests(unittest.TestCase):
    def test_ja_ko_catalog_routing_and_patterns(self):
        self.assertIn(models.PARAKEET_JA_MODEL, models.REPOS)
        self.assertIn(models.KOTOBA_WHISPER_JA, models.REPOS)
        self.assertIn(models.WHISPER_TURBO_KO, models.REPOS)

        self.assertEqual(models.pick_model(0, "ja")[0], models.PARAKEET_JA_MODEL)
        self.assertEqual(
            models.pick_model(8000, "ja"), (models.KOTOBA_WHISPER_JA, "cuda", "float16")
        )
        self.assertEqual(models.pick_model(0, "ko")[0], models.SENSEVOICE_MODEL)
        self.assertEqual(
            models.pick_model(8000, "ko"), (models.WHISPER_TURBO_KO, "cuda", "float16")
        )

        # Patterns for parakeet-ja-dialogue match the split NeMo TDT INT8 files.
        self.assertIn("joiner.int8.onnx", models._patterns_for(models.PARAKEET_JA_MODEL))
        self.assertIn("nemo128.onnx", models._patterns_for(models.PARAKEET_V3_MODEL))

    def test_parakeet_ja_split_tdt_80mel_cjk_spacing_and_disambiguation(self):
        feats = nemo_mel_features(np.zeros(4000, dtype=np.float32), n_mels=80)
        self.assertEqual(feats.shape[0], 1)
        self.assertEqual(feats.shape[1], 80)
        self.assertGreater(feats.shape[2], 20)
        self.assertTrue(np.all(np.isfinite(feats)))

        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td) / "parakeet-ja-dialogue"
            model_dir.mkdir(parents=True)
            (model_dir / "encoder.int8.onnx").write_bytes(b"enc")
            (model_dir / "decoder.int8.onnx").write_bytes(b"dec")
            (model_dir / "joiner.int8.onnx").write_bytes(b"joi")
            (model_dir / "tokens.txt").write_text(
                "\u2581日本 0\n\u2581語 1\n\u2581です 2\n。 3\n<blk> 4\n",
                encoding="utf-8",
            )
            models._write_marker_atomic(
                model_dir,
                {"name": models.PARAKEET_JA_MODEL, "engine": "parakeet"},
            )
            # Must resolve as Parakeet, never misclassified as Zipformer.
            self.assertTrue(models._has_parakeet_files(model_dir))
            self.assertFalse(models._has_zipformer_files(model_dir))

            dec_calls: list[int] = []

            class FakeEnc:
                def get_modelmeta(self):
                    return SimpleNamespace(
                        custom_metadata_map={
                            "feat_dim": "80",
                            "pred_rnn_layers": "2",
                            "pred_hidden": "8",
                            "normalize_type": "per_feature",
                        }
                    )

                def get_inputs(self):
                    return [
                        SimpleNamespace(name="audio_signal", type="tensor(float)"),
                        SimpleNamespace(name="length", type="tensor(int64)"),
                    ]

                def run(self, _outs, feed):
                    self.last_feat_shape = feed["audio_signal"].shape
                    out = np.zeros((1, 16, 4), dtype=np.float32)
                    for i in range(4):
                        out[0, 0, i] = float(i)
                    return [out, np.array([4], dtype=np.int64)]

            class FakeDec:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="targets", type="tensor(int32)"),
                        SimpleNamespace(name="target_length", type="tensor(int32)"),
                        SimpleNamespace(name="states.1", type="tensor(float)"),
                        SimpleNamespace(name="states.2", type="tensor(float)"),
                    ]

                def run(self, _outs, feed):
                    tok = int(feed["targets"][0, 0])
                    dec_calls.append(tok)
                    return [
                        np.zeros((1, 8, 1), dtype=np.float32),
                        np.array([1], dtype=np.int32),
                        feed["states.1"],
                        feed["states.2"],
                    ]

            class FakeJoi:
                def get_inputs(self):
                    return [
                        SimpleNamespace(name="encoder_outputs", type="tensor(float)"),
                        SimpleNamespace(name="decoder_outputs", type="tensor(float)"),
                    ]

                def run(self, _outs, feed):
                    t = int(round(float(feed["encoder_outputs"][0, 0, 0])))
                    logits = np.full((1, 1, 1, 10), -6.0, dtype=np.float32)
                    if t in (0, 1, 2, 3):
                        logits[0, 0, 0, t] = 6.0
                        logits[0, 0, 0, 5 + 1] = 6.0
                    else:
                        logits[0, 0, 0, 4] = 6.0
                        logits[0, 0, 0, 5 + 1] = 6.0
                    return [logits]

            fake_enc = FakeEnc()

            def fake_create(path, **_kw):
                name = Path(path).name
                if "encoder" in name:
                    return fake_enc, "cpu"
                if "decoder" in name:
                    return FakeDec(), "cpu"
                return FakeJoi(), "cpu"

            with mock.patch(
                "livetrans.worker.parakeet.create_onnx_session", side_effect=fake_create
            ):
                eng = load_engine(
                    str(model_dir),
                    device="cpu",
                    cuda=False,
                    hotwords="日本語 => 日本語テスト",
                )

            self.assertIsInstance(eng, ParakeetTdtEngine)
            self.assertTrue(eng._split_tdt)
            lang, text = eng.transcribe(np.zeros(4000, dtype=np.float32))
            self.assertEqual(fake_enc.last_feat_shape[1], 80)
            self.assertEqual((lang, text), ("ja", "日本語テストです。"))
            # Decoder invoked once for initial <blk> (4) + once per emitted token (0,1,2,3).
            self.assertEqual(dec_calls, [4, 0, 1, 2, 3])

    def test_sov_clause_aware_speculative_draft_triggering(self):
        class DummyTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                return text

        tr = SpeculativeDraftTranslator(DummyTranslator(), lambda _t: None)
        # Japanese: holds mid-predicate fragment before negation morpheme, triggers at ending.
        self.assertFalse(tr._should_trigger("彼はその計画には", False, "ja"))
        self.assertFalse(tr._should_trigger("彼はその計画には賛成して", False, "ja"))
        self.assertTrue(tr._should_trigger("彼はその計画には賛成していない", False, "ja"))
        # Clause connector triggers early without waiting for full sentence.
        self.assertTrue(tr._should_trigger("昨日雨が降ったけど", False, "ja"))
        # Long monologue without clause connector still triggers via safety valve (16 chars).
        self.assertTrue(
            tr._should_trigger("あしたの会議の資料をみんなで確認する予定", False, "ja")
        )

        # Korean: holds before negation verb ending, triggers at clause/verb ending.
        self.assertFalse(tr._should_trigger("저는 그 제안에", False, "ko"))
        self.assertFalse(tr._should_trigger("저는 그 제안에 동의하지", False, "ko"))
        self.assertTrue(tr._should_trigger("저는 그 제안에 동의하지 않습니다", False, "ko"))
        self.assertTrue(tr._should_trigger("어제 비가 많이 왔는데", False, "ko"))

        # English / Chinese remain unaffected by SOV clause hold.
        self.assertTrue(tr._should_trigger("hello world", False, "en"))
        self.assertTrue(tr._should_trigger("今天天气不错", False, "zh"))

    def test_byte_fallback_decoding_and_japanese_iteration_mark_spacing(self):
        # UTF-8 bytes for "日本" (E6 97 A5 E6 9C AC) + normal piece "語"
        vocab = {
            1: "<0xE6>",
            2: "<0x97>",
            3: "<0xA5>",
            4: "<0xE6>",
            5: "<0x9C>",
            6: "<0xAC>",
            7: "語",
        }
        decoded = _decode_pieces([1, 2, 3, 4, 5, 6, 7], vocab, set())
        self.assertEqual(decoded, "日本語")
        self.assertEqual(clean_cjk_spacing("人 々 は 時 々 笑 う 。"), "人々は時々笑う。")

    def test_host_stt_and_mt_boundaries_stay_strictly_decoupled(self):
        def collect_imports(folder: Path) -> set[str]:
            found: set[str] = set()
            for py_file in sorted(folder.rglob("*.py")):
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            found.add(alias.name)
                    elif isinstance(node, ast.ImportFrom):
                        if node.level == 0 and node.module:
                            found.add(node.module)
                        elif node.level > 0 and node.module:
                            found.add("." * node.level + node.module)
            return found

        stt_imports = collect_imports(REPO_ROOT / "livetrans" / "stt")
        mt_imports = collect_imports(REPO_ROOT / "livetrans" / "mt")

        for imp in stt_imports:
            self.assertNotIn("livetrans_mt", imp)
            self.assertNotIn("translate", imp)
            self.assertFalse(imp.startswith("..mt"))
        for imp in mt_imports:
            self.assertNotIn("livetrans_stt", imp)
            self.assertNotIn("worker", imp)
            self.assertNotIn("asr", imp)
            self.assertFalse(imp.startswith("..stt"))


if __name__ == "__main__":
    unittest.main()
