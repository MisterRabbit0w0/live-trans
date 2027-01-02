"""Standalone unit tests and zero-coupling AST checks for ``livetrans-stt``."""
from __future__ import annotations

import ast
import io
import json
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import livetrans_stt
import numpy as np
from livetrans_stt import (
    LocalAgreementStabilizer,
    SttResult,
    clean_cjk_spacing,
    models,
    nemo_mel_features,
    read_wav_mono_16k,
    transcribe_wav,
)
from livetrans_stt.__main__ import main as stt_cli_main
from livetrans_stt.worker.client import worker_command

PKG_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PKG_ROOT / "src" / "livetrans_stt"


def _imported_roots(tree: ast.AST) -> list[str]:
    roots: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                roots.append(node.module)
    return roots


class SttPackageIsolationTests(unittest.TestCase):
    def test_zero_coupling_to_host_app_or_mt_or_torch(self):
        py_files = sorted(SRC_ROOT.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 12)
        for path in py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for mod in _imported_roots(tree):
                top = mod.split(".", 1)[0]
                self.assertNotEqual(top, "livetrans", f"{path} must not import livetrans")
                self.assertNotEqual(top, "livetrans_mt", f"{path} must not import livetrans_mt")
                self.assertNotEqual(top, "torch", f"{path} must not import torch")

    def test_public_sdk_wav_helper_and_cli_models(self):
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "tone.wav"
            samples = (np.sin(np.linspace(0, 20, 3200)) * 8000).astype("<i2")
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(samples.tobytes())

            arr = read_wav_mono_16k(wav_path)
            self.assertEqual(arr.dtype, np.float32)
            self.assertEqual(len(arr), 3200)

            class FakeEngine:
                model_name = "fake-stt"
                device = "cpu"

                def transcribe(self, audio, language=None):
                    return (language or "ja"), f"len={len(audio)}"

            res = transcribe_wav(FakeEngine(), wav_path, language="ja")
            self.assertEqual(res, SttResult(language="ja", text="len=3200"))

        buf = io.StringIO()
        with mock.patch.object(models, "installed", return_value=[]):
            with redirect_stdout(buf):
                rc = stt_cli_main(["models", "--lang", "ja", "--cpu", "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["recommended"], models.PARAKEET_JA_MODEL)
        self.assertEqual(payload["device"], "cpu")

    def test_worker_command_targets_standalone_stt_worker(self):
        args, env = worker_command("")
        if not getattr(sys, "frozen", False):
            self.assertEqual(args[-2:], ["-m", "livetrans_stt.worker"])
            self.assertIn("PYTHONPATH", env)

    def test_stabilizer_and_features_smoke(self):
        stab = LocalAgreementStabilizer()
        self.assertEqual(stab.update("hello world"), ("", "hello world"))
        self.assertEqual(stab.update("hello world today"), ("hello world", "today"))
        self.assertEqual(clean_cjk_spacing("人 々 の 声"), "人々の声")
        feats = nemo_mel_features(np.zeros(4000, dtype=np.float32), n_mels=80)
        self.assertEqual(feats.shape[:2], (1, 80))
        self.assertTrue(hasattr(livetrans_stt, "load_engine"))


if __name__ == "__main__":
    unittest.main()
