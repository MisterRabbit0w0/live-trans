"""Standalone unit tests and zero-coupling AST checks for ``livetrans-mt``."""
from __future__ import annotations

import ast
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import livetrans_mt
from livetrans_mt import (
    MonotonicDraftStabilizer,
    SpeculativeDraftTranslator,
    Translator,
    models,
    parse_glossary,
    strip_think,
    target_lang_code,
    to_nllb_code,
)
from livetrans_mt.__main__ import main as mt_cli_main

PKG_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PKG_ROOT / "src" / "livetrans_mt"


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


class MtPackageIsolationTests(unittest.TestCase):
    def test_zero_coupling_to_host_app_or_stt_or_torch(self):
        py_files = sorted(SRC_ROOT.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 8)
        for path in py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for mod in _imported_roots(tree):
                top = mod.split(".", 1)[0]
                self.assertNotEqual(top, "livetrans", f"{path} must not import livetrans")
                self.assertNotEqual(top, "livetrans_stt", f"{path} must not import livetrans_stt")
                self.assertNotEqual(top, "torch", f"{path} must not import torch")

    def test_public_sdk_helpers_and_sov_draft_gate(self):
        self.assertEqual(target_lang_code("中文"), "zh")
        self.assertEqual(to_nllb_code("ja"), "jpn_Jpan")
        self.assertEqual(to_nllb_code("ko"), "kor_Hang")
        self.assertEqual(parse_glossary("LiveTrans => 实时同传\n# comment\nGPU"), [
            ("LiveTrans", "实时同传"),
            ("GPU", ""),
        ])
        self.assertEqual(strip_think("<think>hmm</think>你好"), "你好")

        stab = MonotonicDraftStabilizer()
        self.assertEqual(stab.update("今天天气"), "今天天气")
        self.assertEqual(stab.update("今天天气不错"), "今天天气不错")

        class EchoTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                return f"[{source_language}] {text}"

        draft = SpeculativeDraftTranslator(EchoTranslator(), lambda _t: None)
        self.assertFalse(draft._should_trigger("彼はその計画には賛成して", False, "ja"))
        self.assertTrue(draft._should_trigger("彼はその計画には賛成していない", False, "ja"))
        self.assertFalse(draft._should_trigger("저는 그 제안에 동의하지", False, "ko"))
        self.assertTrue(draft._should_trigger("저는 그 제안에 동의하지 않습니다", False, "ko"))
        self.assertTrue(hasattr(livetrans_mt, "LocalCT2Translator"))

    def test_cli_models_and_translate(self):
        buf = io.StringIO()
        with mock.patch.object(models, "installed_models", return_value=[]):
            with redirect_stdout(buf):
                rc = mt_cli_main(["models", "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("recommended", payload)
        self.assertEqual(payload["installed"], [])

        class FakeLocal(Translator):
            def __init__(self, **_kw):
                pass

            def translate(self, text, source_language="", history=None):
                return f"译:{text}"

        out_buf = io.StringIO()
        with mock.patch("livetrans_mt.__main__.LocalCT2Translator", FakeLocal):
            with redirect_stdout(out_buf):
                rc2 = mt_cli_main(["translate", "hello", "--from", "en", "--to", "中文", "--json"])
        self.assertEqual(rc2, 0)
        tr_payload = json.loads(out_buf.getvalue())
        self.assertEqual(tr_payload["translation"], "译:hello")


if __name__ == "__main__":
    unittest.main()
