"""Offline unit tests for LiveTrans SimulCore local MT, speculative drafts, and hybrid stage."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import numpy as np
from tokenizers import Tokenizer, decoders, models, pre_tokenizers

from livetrans.app.controller import AppController
from livetrans.app.loop import Loop
from livetrans.app.preview import PreviewPipeline
from livetrans.app.server import Server
from livetrans.app.settings import SettingsStore, engine_config, validate_config
from livetrans.app.subtitles import DRAFT_ROW_ID, SubtitleBuffer
from livetrans.asr.base import AsrEngine, AsrResult
from livetrans.config import AppConfig, TranslateConfig
from livetrans.events import Utterance
from livetrans.record.transcript import Recorder, load_transcript
from livetrans.session import Session
from livetrans.translate.base import Translator
from livetrans.translate.local_ct2 import (
    LocalCT2Translator,
    _resolve_ct2_device,
    apply_glossary_substitutions,
    default_intra_threads,
    to_nllb_code,
)
from livetrans.translate.local_models import (
    CATALOG,
    CATALOG_BY_NAME,
    MARKER,
    LocalTranslateModelManager,
    TranslateModelMissing,
    _detect_vram,
    _DownloadCancelled,
    _has_required_files,
    candidate_order,
    delete_local_model,
    download_local_model,
    folder,
    is_installed,
    recommended_model,
    resolve_local_model,
    write_marker_atomic,
)
from livetrans.translate.openai_compat import OpenAICompatTranslator
from livetrans.translate.stage import (
    MonotonicDraftStabilizer,
    SpeculativeDraftTranslator,
    TranslationStage,
)


def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


def _install_fake_model(
    root: Path,
    name: str,
    *,
    arch: str = "seq2seq",
    repo: str = "org/fake",
    with_marker: bool = True,
    config_payload: dict | None = None,
) -> Path:
    target = folder(name, root) if not Path(name).is_absolute() else Path(name)
    target.mkdir(parents=True, exist_ok=True)
    (target / "model.bin").write_bytes(b"fake-ct2-weights")
    (target / "tokenizer.json").write_text("{}", encoding="utf-8")
    if config_payload is not None:
        (target / "config.json").write_text(json.dumps(config_payload), encoding="utf-8")
    if with_marker:
        write_marker_atomic(
            target,
            {
                "name": target.name if Path(name).is_absolute() else name,
                "arch": arch,
                "format": "ctranslate2",
                "repo": repo,
                "src_langs": ["*"],
                "tgt_langs": ["*"],
                "prompt_template": "chatml" if arch == "causal" else "",
            },
        )
    return target


class FakeRuntime:
    def __init__(self):
        self.on_event = lambda generation, event: None
        self.generation = 0

    def start(self, cfg, paused=False, resume=False):
        self.generation += 1
        return self.generation

    def stop(self):
        self.generation += 1
        return self.generation

    def pause(self, paused):
        pass

    def reconfigure(self, cfg):
        return self.generation

    def close(self):
        pass

    def send(self, kind, **kwargs):
        self.on_event(self.generation, dict(kind=kind, **kwargs))


class LocalCT2TranslatorTests(unittest.TestCase):
    def test_nllb_language_mapping_and_thread_budget(self):
        self.assertEqual(to_nllb_code("en"), "eng_Latn")
        self.assertEqual(to_nllb_code("中文"), "zho_Hans")
        self.assertEqual(to_nllb_code("繁体中文"), "zho_Hant")
        self.assertEqual(to_nllb_code("ja"), "jpn_Jpan")
        self.assertEqual(to_nllb_code("ko"), "kor_Hang")
        self.assertEqual(to_nllb_code("yue"), "yue_Hant")
        self.assertEqual(to_nllb_code("fra_Latn"), "fra_Latn")
        threads = default_intra_threads()
        self.assertGreaterEqual(threads, 1)
        self.assertLessEqual(threads, 4)

    def test_seq2seq_nllb_and_glossary_substitution(self):
        calls: list[dict] = []

        class FakeSeq2SeqEngine:
            def translate_batch(self, source, **kwargs):
                calls.append({"source": source, "kwargs": kwargs})
                return [
                    SimpleNamespace(
                        hypotheses=[["zho_Hans", "▁玩", "▁Elden", "▁Ring", "▁with", "▁RAG", "</s>"]]
                    )
                ]

        class FakeSeq2SeqTokenizer:
            _vocab = {"eng_Latn": 1, "zho_Hans": 2, "</s>": 3}

            def token_to_id(self, tok: str):
                return self._vocab.get(tok)

            def encode(self, text: str, add_special_tokens: bool = False):
                return SimpleNamespace(tokens=[f"▁{w}" for w in text.split()])

            def decode_tokens(self, tokens):
                return "".join(tokens).replace("▁", " ").strip()

        tr = LocalCT2Translator(
            model="ct2-nllb-200-distilled-600m",
            target_language="中文",
            glossary="Elden Ring = 艾尔登法环\nRAG -> 检索增强生成\nAI = 人工智能",
            arch="seq2seq",
            ct2_engine=FakeSeq2SeqEngine(),
            tokenizer=FakeSeq2SeqTokenizer(),
            model_meta={"name": "ct2-nllb-200-distilled-600m", "lang_scheme": "nllb"},
        )
        out = tr.translate("Play Elden Ring with RAG", source_language="en")
        self.assertEqual(out, "玩 艾尔登法环 with 检索增强生成")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["source"][0][0], "eng_Latn")
        self.assertEqual(calls[0]["source"][0][-1], "</s>")
        self.assertEqual(calls[0]["kwargs"]["target_prefix"], [["zho_Hans"]])
        self.assertEqual(calls[0]["kwargs"]["beam_size"], 1)
        self.assertEqual(calls[0]["kwargs"]["max_decoding_length"], 128)

        # Word-boundary guard prevents partial ASCII word corruption.
        self.assertEqual(
            apply_glossary_substitutions("She said AI works", [("AI", "人工智能")]),
            "She said 人工智能 works",
        )

        # Stream wrapper on seq2seq invokes on_delta once with full output.
        deltas: list[str] = []
        streamed = tr.translate_stream(
            "Play Elden Ring", source_language="en", on_delta=deltas.append
        )
        self.assertEqual(deltas, [streamed])

    def test_seq2seq_opus_omits_nllb_prefix(self):
        seen: list[dict] = []

        class FakeOpusEngine:
            def translate_batch(self, source, **kwargs):
                seen.append({"source": source, "kwargs": kwargs})
                return [SimpleNamespace(hypotheses=[["▁你好", "▁世界", "</s>"]])]

        class FakeOpusTokenizer:
            def token_to_id(self, tok: str):
                return 0 if tok == "</s>" else None

            def encode(self, text: str, add_special_tokens: bool = False):
                return SimpleNamespace(tokens=text.split())

        tr = LocalCT2Translator(
            model="ct2-opus-en-zh",
            target_language="中文",
            arch="seq2seq",
            ct2_engine=FakeOpusEngine(),
            tokenizer=FakeOpusTokenizer(),
            model_meta={"name": "ct2-opus-en-zh", "lang_scheme": "opus"},
        )
        self.assertEqual(tr.translate("hello world", source_language="en"), "你好 世界")
        self.assertNotIn("target_prefix", seen[0]["kwargs"])
        self.assertEqual(seen[0]["source"], [["hello", "world", "</s>"]])

    def test_causal_chatml_prompt_streaming_and_think_stripping_with_real_tokenizer(self):
        # Build an in-memory HuggingFace tokenizers.Tokenizer where <think>/</think>
        # are registered as special tokens (matching Qwen3 behavior).
        vocab = {
            "<unk>": 0,
            "<|im_start|>": 1,
            "<|im_end|>": 2,
            "<think>": 3,
            "</think>": 4,
            "reason": 5,
            "你好": 6,
            "直播间": 7,
        }
        tok = Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
        tok.pre_tokenizer = pre_tokenizers.Whitespace()
        tok.decoder = decoders.Fuse()
        tok.add_special_tokens(["<|im_start|>", "<|im_end|>", "<think>", "</think>"])

        captured: dict = {}

        class FakeGenerator:
            def generate_tokens(self, prompt, **kwargs):
                captured["prompt"] = prompt
                captured["kwargs"] = kwargs
                sequence = [
                    ("<think>", 3),
                    ("reason", 5),
                    ("</think>", 4),
                    ("你好", 6),
                    ("直播间", 7),
                    ("<|im_end|>", 2),
                ]
                for step_idx, (token, tid) in enumerate(sequence):
                    step = SimpleNamespace(token=token, token_id=tid, step=step_idx, is_last=False)
                    cb = kwargs.get("callback")
                    if cb and cb(step):
                        break
                    yield step

        tr = LocalCT2Translator(
            model="ct2-qwen2.5-0.5b-mt",
            target_language="中文",
            style="meeting",
            glossary="LiveTrans = 实时同传",
            arch="causal",
            ct2_engine=FakeGenerator(),
            tokenizer=tok,
            model_meta={"name": "ct2-qwen2.5-0.5b-mt", "arch": "causal"},
        )
        prompt_text = tr.build_causal_prompt(
            "Welcome everyone",
            source_language="en",
            history=[("en", "Hi", "嗨")],
            inflight_prev=("en", "Next slide"),
        )
        self.assertIn("会议同传", prompt_text)
        self.assertIn("LiveTrans → 实时同传", prompt_text)
        self.assertIn("[en] Hi", prompt_text)
        self.assertIn("嗨", prompt_text)
        self.assertIn("Next slide", prompt_text)

        deltas: list[str] = []
        result = tr.translate_stream(
            "Welcome everyone",
            source_language="en",
            history=[("en", "Hi", "嗨")],
            on_delta=deltas.append,
        )
        self.assertEqual(result, "你好直播间")
        self.assertEqual(deltas, ["你好", "你好直播间"])
        self.assertFalse(any("reason" in d for d in deltas))

        tr.close()
        with self.assertRaises(RuntimeError):
            tr.translate("after close")

    def test_causal_holds_incomplete_utf8_bytes_during_streaming(self):
        class SplitUtf8Tokenizer:
            def encode(self, text: str, add_special_tokens: bool = False):
                return SimpleNamespace(tokens=["p"])

            def decode(self, ids, skip_special_tokens: bool = True):
                mapping = {
                    (1,): "你\ufffd",
                    (1, 2): "你好",
                    (1, 2, 3): "你好！",
                }
                return mapping[tuple(ids)]

        class SplitUtf8Generator:
            def generate_tokens(self, prompt, **kwargs):
                for idx, tid in enumerate((1, 2, 3)):
                    yield SimpleNamespace(token=f"t{tid}", token_id=tid, step=idx, is_last=False)

        tr = LocalCT2Translator(
            model="ct2-qwen2.5-0.5b-mt",
            arch="causal",
            ct2_engine=SplitUtf8Generator(),
            tokenizer=SplitUtf8Tokenizer(),
            model_meta={"name": "ct2-qwen2.5-0.5b-mt", "arch": "causal"},
        )
        deltas: list[str] = []
        result = tr.translate_stream("hi", source_language="en", on_delta=deltas.append)
        self.assertEqual(result, "你好！")
        self.assertEqual(deltas, ["你", "你好", "你好！"])
        self.assertFalse(any("\ufffd" in d for d in deltas))

    def test_missing_local_model_raises_translate_model_missing(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(TranslateModelMissing):
                LocalCT2Translator(model="auto", models_root=Path(td))

    def test_causal_system_prompt_matches_openai_compat_canonical_prompts(self):
        glossary = "LiveTrans = 实时同传\nComfyUI"
        for style in ("live", "meeting", "literal"):
            for target in ("中文", "繁体中文", "英语"):
                with self.subTest(style=style, target=target):
                    oai = OpenAICompatTranslator(
                        "http://localhost:11434/v1",
                        "",
                        "qwen2.5:7b",
                        target,
                        style=style,
                        glossary=glossary,
                    )
                    try:
                        ct2 = LocalCT2Translator(
                            model="ct2-qwen2.5-0.5b-mt",
                            target_language=target,
                            style=style,
                            glossary=glossary,
                            arch="causal",
                            ct2_engine=SimpleNamespace(
                                generate_tokens=lambda *_a, **_kw: iter(())
                            ),
                            tokenizer=SimpleNamespace(
                                encode=lambda _t, **_kw: SimpleNamespace(tokens=[])
                            ),
                            model_meta={"name": "ct2-qwen2.5-0.5b-mt", "arch": "causal"},
                        )
                        self.assertEqual(ct2._causal_system, oai._system)
                        prompt = ct2.build_causal_prompt(
                            "Hello",
                            source_language="en",
                            inflight_prev=("en", "Previous line"),
                        )
                        expected_sys = oai._build_messages(
                            "Hello",
                            source_language="en",
                            inflight_prev=("en", "Previous line"),
                        )[0]["content"]
                        self.assertIn(f"<|im_start|>system\n{expected_sys}<|im_end|>\n", prompt)
                    finally:
                        oai.close()

    def test_frozen_build_skips_cuda_probe_and_cuda_init_falls_back_to_cpu(self):
        # Frozen builds must never probe CUDA in auto mode.
        fake_ct2 = SimpleNamespace(
            get_cuda_device_count=lambda: (_ for _ in ()).throw(
                AssertionError("must not probe CUDA in frozen build")
            )
        )
        with patch.object(sys, "frozen", True, create=True), patch.dict(
            sys.modules, {"ctranslate2": fake_ct2}
        ):
            self.assertEqual(_resolve_ct2_device("auto"), ("cpu", "int8"))

        # CUDA Translator/Generator init failure falls back automatically to CPU int8.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for arch, attr in (("seq2seq", "Translator"), ("causal", "Generator")):
                with self.subTest(arch=arch):
                    model_dir = _install_fake_model(root, f"fake-{arch}", arch=arch)
                    attempts: list[tuple[str, str]] = []

                    def make_engine(
                        _path,
                        *,
                        device,
                        compute_type,
                        inter_threads,
                        intra_threads,
                        _attempts=attempts,
                    ):
                        _attempts.append((device, compute_type))
                        if device == "cuda":
                            raise RuntimeError("cublas64_12.dll not found")
                        return SimpleNamespace(device=device, compute_type=compute_type)

                    fake_mod = SimpleNamespace(
                        get_cuda_device_count=lambda: 1,
                        Translator=make_engine if attr == "Translator" else None,
                        Generator=make_engine if attr == "Generator" else None,
                    )
                    with patch.dict(sys.modules, {"ctranslate2": fake_mod}):
                        tr = LocalCT2Translator(
                            model=str(model_dir),
                            device="cuda",
                            arch=arch,
                            tokenizer=SimpleNamespace(
                                encode=lambda _t, **_kw: SimpleNamespace(tokens=[])
                            ),
                        )
                    self.assertEqual(attempts, [("cuda", "default"), ("cpu", "int8")])
                    self.assertEqual(tr._engine.device, "cpu")
                    self.assertEqual(tr._engine.compute_type, "int8")

    def test_aborted_causal_stream_raises_instead_of_returning_partial_tokens(self):
        class StubTokenizer:
            def encode(self, _text, add_special_tokens: bool = False):
                return SimpleNamespace(tokens=["p"])

            def decode(self, ids, skip_special_tokens: bool = True):
                return "".join("半" if i == 1 else "截" for i in ids)

        tr_holder: list[LocalCT2Translator] = []

        class AbortedGenerator:
            def generate_tokens(self, _prompt, **kwargs):
                yield SimpleNamespace(token="半", token_id=1, step=0, is_last=False)
                tr_holder[0].close()
                yield SimpleNamespace(token="截", token_id=2, step=1, is_last=False)

        tr = LocalCT2Translator(
            model="ct2-qwen2.5-0.5b-mt",
            arch="causal",
            ct2_engine=AbortedGenerator(),
            tokenizer=StubTokenizer(),
            model_meta={"name": "ct2-qwen2.5-0.5b-mt", "arch": "causal"},
        )
        tr_holder.append(tr)
        deltas: list[str] = []
        with self.assertRaises(RuntimeError):
            tr.translate_stream("hello", source_language="en", on_delta=deltas.append)
        self.assertEqual(deltas, ["半"])

    def test_causal_uses_static_prompt_kv_cache_and_recovers_from_lazy_cuda_error(self):
        with tempfile.TemporaryDirectory() as td:
            model_dir = _install_fake_model(Path(td), "colab-qwen-ct2", arch="causal")
            calls: list[dict] = []
            created: list[tuple[str, str]] = []

            class StubTokenizer:
                def encode(self, text, add_special_tokens: bool = False):
                    return SimpleNamespace(tokens=text.split())

                def decode(self, ids, skip_special_tokens: bool = True):
                    return "你好" if ids == [1] else ""

                def token_to_id(self, tok: str):
                    return 99 if tok == "<|im_end|>" else None

            def make_generator(_path, *, device, compute_type, **_kw):
                created.append((device, compute_type))

                class FakeGen:
                    def generate_tokens(
                        self,
                        prompt_tokens,
                        *,
                        static_prompt=None,
                        cache_static_prompt=False,
                        **_extra,
                    ):
                        calls.append({
                            "device": device,
                            "prompt": prompt_tokens,
                            "static_prompt": static_prompt,
                            "cache_static_prompt": cache_static_prompt,
                        })
                        if device == "cuda":
                            raise RuntimeError("Library libcublas.so.12 is not found")
                        yield SimpleNamespace(token="你好", token_id=1, step=0, is_last=True)

                return FakeGen()

            fake_ct2 = SimpleNamespace(
                get_cuda_device_count=lambda: 1,
                Generator=make_generator,
                Translator=None,
            )
            with patch.dict(sys.modules, {"ctranslate2": fake_ct2}):
                tr = LocalCT2Translator(
                    model=str(model_dir),
                    device="cuda",
                    arch="causal",
                    tokenizer=StubTokenizer(),
                )
                out = tr.translate("Hello", source_language="en")
            self.assertEqual(out, "你好")
            self.assertEqual(created, [("cuda", "default"), ("cpu", "int8")])
            self.assertEqual(len(calls), 2)
            self.assertTrue(calls[1]["cache_static_prompt"])
            self.assertTrue(calls[1]["static_prompt"])
            self.assertNotIn("<|im_start|>system", calls[1]["prompt"])

    def test_causal_hunyuan_and_qwen3_nothink_templates_and_autodetect(self):
        # 1. Hunyuan (Hy-MT3) template: static prefix, turns, stop tokens, control stripping.
        hy_calls: list[dict] = []

        class HyTokenizer:
            _vocab = {
                "<｜hy_User｜>": 10,
                "<｜hy_Assistant｜>": 11,
                "<｜hy_place▁holder▁no▁2｜>": 12,
                "<｜hy_place▁holder▁no▁8｜>": 13,
            }

            def token_to_id(self, tok: str):
                return self._vocab.get(tok)

            def encode(self, text: str, add_special_tokens: bool = False):
                return SimpleNamespace(tokens=[text])

            def decode(self, ids, skip_special_tokens: bool = True):
                mapping = {1: "草稿已出", 2: "<｜hy_place▁holder▁no▁2｜>"}
                return "".join(mapping.get(i, "") for i in ids)

        class HyGenerator:
            def generate_tokens(
                self,
                prompt_tokens,
                *,
                static_prompt=None,
                cache_static_prompt=False,
                end_token=None,
                **_kw,
            ):
                hy_calls.append({
                    "prompt": prompt_tokens,
                    "static_prompt": static_prompt,
                    "cache_static_prompt": cache_static_prompt,
                    "end_token": end_token,
                })
                hy_eos = "<｜hy_place▁holder▁no▁2｜>"
                yield SimpleNamespace(token="草稿已出", token_id=1, step=0, is_last=False)
                yield SimpleNamespace(token=hy_eos, token_id=12, step=1, is_last=True)

        # Auto-detects "hunyuan" from tokenizer tokens even without explicit prompt_template.
        tr_hy = LocalCT2Translator(
            model="custom-export",
            arch="causal",
            ct2_engine=HyGenerator(),
            tokenizer=HyTokenizer(),
            model_meta={"name": "custom-export", "arch": "causal"},
        )
        self.assertEqual(tr_hy.prompt_template, "hunyuan")
        full_hy = tr_hy.build_causal_prompt(
            "Testing now",
            source_language="en",
            history=[("en", "Hi", "嗨")],
        )
        self.assertTrue(full_hy.startswith("<｜hy_begin▁of▁sentence｜>"))
        self.assertIn("<｜hy_place▁holder▁no▁3｜><｜hy_User｜>[en] Hi", full_hy)
        self.assertIn("<｜hy_Assistant｜>嗨<｜hy_place▁holder▁no▁2｜>", full_hy)
        self.assertTrue(full_hy.endswith("<｜hy_User｜>[en] Testing now<｜hy_Assistant｜>"))

        res_hy = tr_hy.translate("Testing now", source_language="en")
        self.assertEqual(res_hy, "草稿已出")
        self.assertTrue(hy_calls[0]["cache_static_prompt"])
        self.assertIn("<｜hy_begin▁of▁sentence｜>", hy_calls[0]["static_prompt"][0])
        self.assertIn("<｜hy_place▁holder▁no▁2｜>", hy_calls[0]["end_token"])

        # 2. Qwen3 / Qwen3.5 non-thinking template prefill.
        q3_calls: list[dict] = []

        class Q3Tokenizer:
            def token_to_id(self, tok: str):
                return 99 if tok == "<|im_end|>" else None

            def encode(self, text: str, add_special_tokens: bool = False):
                return SimpleNamespace(tokens=[text])

            def decode(self, ids, skip_special_tokens: bool = True):
                return "你好" if ids == [1] else ""

        class Q3Generator:
            def generate_tokens(
                self,
                prompt_tokens,
                *,
                static_prompt=None,
                cache_static_prompt=False,
                **_kw,
            ):
                q3_calls.append({
                    "prompt": prompt_tokens,
                    "static_prompt": static_prompt,
                    "cache_static_prompt": cache_static_prompt,
                })
                yield SimpleNamespace(token="你好", token_id=1, step=0, is_last=True)

        tr_q3 = LocalCT2Translator(
            model="livetrans-spoken-mt-qwen35-0.8b-int8",
            arch="causal",
            ct2_engine=Q3Generator(),
            tokenizer=Q3Tokenizer(),
            model_meta={
                "name": "livetrans-spoken-mt-qwen35-0.8b-int8",
                "arch": "causal",
                "repo": "Qwen/Qwen3.5-0.8B",
            },
        )
        self.assertEqual(tr_q3.prompt_template, "qwen3_nothink")
        full_q3 = tr_q3.build_causal_prompt("Hello", source_language="en")
        self.assertTrue(full_q3.endswith("<|im_start|>assistant\n<think>\n\n</think>\n"))
        self.assertEqual(tr_q3.translate("Hello", source_language="en"), "你好")
        self.assertTrue(q3_calls[0]["cache_static_prompt"])
        self.assertTrue(
            q3_calls[0]["prompt"][0].endswith("<|im_start|>assistant\n<think>\n\n</think>\n")
        )

        # 3. CPU defaults to 1-turn causal history (bounded prefill); CUDA keeps 3 turns.
        hist3 = [
            ("en", "Turn 1", "第一句"),
            ("en", "Turn 2", "第二句"),
            ("en", "Turn 3", "第三句"),
        ]
        tr_cpu = LocalCT2Translator(
            model="custom-export",
            device="cpu",
            arch="causal",
            ct2_engine=HyGenerator(),
            tokenizer=HyTokenizer(),
            model_meta={"name": "custom-export", "arch": "causal"},
        )
        p_cpu = tr_cpu.build_causal_prompt("Now", source_language="en", history=hist3)
        self.assertNotIn("Turn 1", p_cpu)
        self.assertNotIn("Turn 2", p_cpu)
        self.assertIn("Turn 3", p_cpu)

        tr_gpu = LocalCT2Translator(
            model="custom-export",
            device="cuda",
            arch="causal",
            ct2_engine=HyGenerator(),
            tokenizer=HyTokenizer(),
            model_meta={"name": "custom-export", "arch": "causal"},
        )
        p_gpu = tr_gpu.build_causal_prompt("Now", source_language="en", history=hist3)
        self.assertIn("Turn 1", p_gpu)
        self.assertIn("Turn 2", p_gpu)
        self.assertIn("Turn 3", p_gpu)

    def test_resolve_auto_prefers_v2_hunyuan_and_infers_hunyuan_qwen35_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "translate"
            # Install an older chatml custom model and a newer hunyuan v2 model.
            old_dir = _install_fake_model(
                root, "livetrans-spoken-mt-qwen25-0.5b-int8", arch="causal"
            )
            new_dir = folder("livetrans-spoken-mt-hymt3-1.8b-int8", root)
            new_dir.mkdir(parents=True, exist_ok=True)
            (new_dir / "model.bin").write_bytes(b"ct2")
            (new_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
            write_marker_atomic(
                new_dir,
                {
                    "name": "livetrans-spoken-mt-hymt3-1.8b-int8",
                    "arch": "causal",
                    "format": "ctranslate2",
                    "repo": "tencent/Hy-MT3-1.8B",
                    "prompt_template": "hunyuan",
                    "lang_scheme": "hunyuan",
                },
            )
            self.assertTrue(old_dir.is_dir())
            picked_path, picked_meta = resolve_local_model("auto", device="cpu", root=root)
            self.assertEqual(picked_path, new_dir)
            self.assertEqual(picked_meta["prompt_template"], "hunyuan")

            # Markerless Hunyuan and Qwen3.5 directories infer correct prompt_template.
            hy_raw = Path(td) / "raw-hy-mt3"
            _install_fake_model(
                root,
                str(hy_raw),
                with_marker=False,
                config_payload={
                    "model_type": "hunyuan_v1_dense",
                    "architectures": ["HunYuanDenseV1ForCausalLM"],
                },
            )
            _, hy_meta = resolve_local_model(str(hy_raw), root=root)
            self.assertEqual(hy_meta["arch"], "causal")
            self.assertEqual(hy_meta["prompt_template"], "hunyuan")

            q35_raw = Path(td) / "raw-qwen35"
            _install_fake_model(
                root,
                str(q35_raw),
                with_marker=False,
                config_payload={
                    "model_type": "qwen3_5",
                    "architectures": ["Qwen3_5ForCausalLM"],
                },
            )
            _, q35_meta = resolve_local_model(str(q35_raw), root=root)
            self.assertEqual(q35_meta["arch"], "causal")
            self.assertEqual(q35_meta["prompt_template"], "qwen3_nothink")


class LocalTranslateModelManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "translate"

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_auto_gpu_cpu_custom_dir_and_path_traversal(self):
        # Empty directory raises TranslateModelMissing.
        with self.assertRaises(TranslateModelMissing):
            resolve_local_model("auto", device="cpu", root=self.root, free_vram_mb=0)

        # Install both fast and quality models.
        _install_fake_model(self.root, "ct2-opus-en-zh", arch="seq2seq")
        _install_fake_model(self.root, "ct2-qwen2.5-0.5b-mt", arch="causal")

        cpu_path, cpu_meta = resolve_local_model(
            "auto", device="cpu", root=self.root, free_vram_mb=0
        )
        self.assertEqual(cpu_meta["name"], "ct2-opus-en-zh")
        self.assertEqual(cpu_path.name, "ct2-opus-en-zh")

        gpu_path, gpu_meta = resolve_local_model(
            "auto", device="auto", root=self.root, free_vram_mb=8000
        )
        self.assertEqual(gpu_meta["name"], "ct2-qwen2.5-0.5b-mt")
        self.assertEqual(gpu_path.name, "ct2-qwen2.5-0.5b-mt")

        # Custom Colab-exported absolute directory works even without marker.
        colab_dir = Path(self.tmp.name) / "colab-qwen-export"
        _install_fake_model(
            self.root,
            str(colab_dir),
            with_marker=False,
            config_payload={"model_type": "qwen2", "architectures": ["Qwen2ForCausalLM"]},
        )
        custom_path, custom_meta = resolve_local_model(str(colab_dir), root=self.root)
        self.assertEqual(custom_path, colab_dir)
        self.assertEqual(custom_meta["arch"], "causal")

        # Path traversal names are rejected strictly.
        for bad in ("", "../escape", "a\\b", "/etc/passwd", "c:drive", "bad\x00name"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                folder(bad, self.root)

    def test_manager_snapshot_download_cancel_and_remove(self):
        loop = Loop()
        changes: list[int] = []
        started = threading.Event()
        release = threading.Event()

        def fake_download(name, progress=lambda d, t: None, *, cancel=None, root=None):
            progress(50 * 1024 * 1024, 100 * 1024 * 1024)
            started.set()
            release.wait(3.0)
            if cancel is not None and cancel.is_set():
                raise RuntimeError("cancelled")
            return _install_fake_model(root, name, arch="seq2seq")

        mgr = LocalTranslateModelManager(
            loop,
            on_change=lambda: changes.append(1),
            root=self.root,
            download_fn=fake_download,
            delete_fn=delete_local_model,
            vram_fn=lambda: 0,
        )
        snap = mgr.snapshot()
        self.assertEqual(snap["state"], "idle")
        self.assertFalse(snap["busy"])
        self.assertEqual(snap["installedNames"], [])
        self.assertEqual(len(snap["catalog"]), len(CATALOG))
        self.assertEqual(
            set(snap["catalog"][0].keys()),
            {
                "name",
                "label",
                "tier",
                "arch",
                "sizeHint",
                "languages",
                "downloadable",
                "installed",
                "installedSize",
            },
        )

        # Download + progress + completion.
        mgr.download("ct2-opus-en-zh")
        self.assertEqual(mgr.state, "downloading")
        self.assertTrue(started.wait(2.0))
        loop.process_pending(0.05)
        self.assertAlmostEqual(mgr.progress, 0.5, places=2)
        self.assertIn("50 MB", mgr.progressText)
        release.set()
        wait_until(lambda: (loop.process_pending(0.02), not mgr.busy)[1])
        self.assertEqual(mgr.snapshot()["installedNames"], ["ct2-opus-en-zh"])
        self.assertTrue(
            next(c for c in mgr.snapshot()["catalog"] if c["name"] == "ct2-opus-en-zh")["installed"]
        )
        self.assertTrue((folder("ct2-opus-en-zh", self.root) / MARKER).is_file())

        # Remove installed model.
        mgr.remove("ct2-opus-en-zh")
        wait_until(lambda: (loop.process_pending(0.02), not mgr.busy)[1])
        self.assertEqual(mgr.snapshot()["installedNames"], [])

        # Download cancellation never marks the model installed.
        started.clear()
        release.clear()
        mgr.download("ct2-nllb-200-distilled-600m")
        self.assertTrue(started.wait(2.0))
        mgr.cancel()
        release.set()
        wait_until(lambda: (loop.process_pending(0.02), not mgr.busy)[1])
        self.assertIn("取消", mgr.error)
        self.assertEqual(mgr.snapshot()["installedNames"], [])
        mgr.close()

    def test_catalog_downloadable_flags_recommended_filter_and_frozen_cuda_gate(self):
        self.assertTrue(CATALOG_BY_NAME["ct2-nllb-200-distilled-600m"].downloadable)
        self.assertFalse(CATALOG_BY_NAME["ct2-opus-en-zh"].downloadable)
        self.assertFalse(CATALOG_BY_NAME["ct2-qwen2.5-0.5b-mt"].downloadable)

        # recommended_model() must exclude downloadable=False specs on both CPU and GPU.
        self.assertEqual(
            recommended_model(device="cpu", free_vram_mb=0), "ct2-nllb-200-distilled-600m"
        )
        self.assertEqual(
            recommended_model(device="cuda", free_vram_mb=8000), "ct2-nllb-200-distilled-600m"
        )
        self.assertEqual(
            recommended_model(device="auto", free_vram_mb=8000), "ct2-nllb-200-distilled-600m"
        )

        # Non-downloadable catalog entries fail fast before touching HuggingFace.
        for non_dl in ("ct2-opus-en-zh", "ct2-qwen2.5-0.5b-mt"):
            with self.subTest(model=non_dl), self.assertRaises(RuntimeError):
                download_local_model(non_dl, root=self.root)

        # Snapshot exposes accurate downloadable flag per catalog item.
        mgr = LocalTranslateModelManager(Loop(), root=self.root, vram_fn=lambda: 8000)
        try:
            by_name = {row["name"]: row for row in mgr.snapshot()["catalog"]}
            self.assertTrue(by_name["ct2-nllb-200-distilled-600m"]["downloadable"])
            self.assertFalse(by_name["ct2-opus-en-zh"]["downloadable"])
            self.assertFalse(by_name["ct2-qwen2.5-0.5b-mt"]["downloadable"])
        finally:
            mgr.close()

        # Frozen builds gate CUDA auto-detection in candidate_order and _detect_vram.
        with patch.object(sys, "frozen", True, create=True), patch(
            "livetrans.translate.local_models.detect_free_vram_mb",
            side_effect=AssertionError("must not call nvidia-smi in frozen build"),
        ):
            self.assertEqual(_detect_vram(), 0)
            self.assertEqual(
                candidate_order(device="auto", free_vram_mb=8000)[0],
                "ct2-nllb-200-distilled-600m",
            )

    def test_tokenizer_json_required_and_relative_local_dir_resolution(self):
        # Model directory missing tokenizer.json must NOT be treated as installed.
        incomplete = folder("ct2-nllb-200-distilled-600m", self.root)
        incomplete.mkdir(parents=True, exist_ok=True)
        (incomplete / "model.bin").write_bytes(b"weights")
        (incomplete / "config.json").write_text("{}", encoding="utf-8")
        (incomplete / "vocabulary.json").write_text("[]", encoding="utf-8")
        write_marker_atomic(
            incomplete,
            {
                "name": "ct2-nllb-200-distilled-600m",
                "arch": "seq2seq",
                "format": "ctranslate2",
            },
        )
        self.assertFalse(_has_required_files(incomplete))
        self.assertFalse(is_installed(incomplete))
        with self.assertRaises(TranslateModelMissing):
            resolve_local_model("ct2-nllb-200-distilled-600m", root=self.root)

        # Adding tokenizer.json satisfies both local_models and local_ct2.
        (incomplete / "tokenizer.json").write_text("{}", encoding="utf-8")
        self.assertTrue(_has_required_files(incomplete))
        self.assertTrue(is_installed(incomplete))
        resolved_path, _ = resolve_local_model("ct2-nllb-200-distilled-600m", root=self.root)
        self.assertEqual(resolved_path, incomplete)

        # Relative local directory path resolves to canonical absolute path.
        rel_dir = Path(self.tmp.name) / "exports" / "colab-rel-qwen"
        _install_fake_model(
            self.root,
            str(rel_dir),
            with_marker=False,
            config_payload={"model_type": "qwen2", "architectures": ["Qwen2ForCausalLM"]},
        )
        prev_cwd = os.getcwd()
        try:
            os.chdir(self.tmp.name)
            path, meta = resolve_local_model("exports/colab-rel-qwen", root=self.root)
        finally:
            os.chdir(prev_cwd)
        self.assertEqual(path, rel_dir.resolve())
        self.assertEqual(meta["arch"], "causal")

    def test_refresh_runs_background_vram_scan_off_loop_and_accepts_device(self):
        loop = Loop()
        vram_entered = threading.Event()
        release_vram = threading.Event()
        vram_threads: list[int] = []
        changes: list[int] = []

        def slow_vram() -> int:
            vram_threads.append(threading.get_ident())
            vram_entered.set()
            release_vram.wait(3.0)
            return 8000

        mgr = LocalTranslateModelManager(
            loop,
            on_change=lambda: changes.append(1),
            root=self.root,
            vram_fn=slow_vram,
        )
        try:
            # Constructor scan must NOT invoke slow_vram.
            self.assertEqual(vram_threads, [])

            # Place a model on disk, then trigger refresh() off the loop thread.
            _install_fake_model(self.root, "ct2-nllb-200-distilled-600m", arch="seq2seq")
            started = time.monotonic()
            mgr.refresh(device="auto")
            self.assertLess(time.monotonic() - started, 0.2)
            self.assertTrue(vram_entered.wait(2.0))
            self.assertNotEqual(vram_threads[0], threading.get_ident())

            release_vram.set()
            wait_until(lambda: (loop.process_pending(0.02), bool(changes))[1])
            self.assertEqual(mgr.snapshot()["installedNames"], ["ct2-nllb-200-distilled-600m"])

            # Explicit device="cpu" skips VRAM probe completely.
            before_calls = len(vram_threads)
            changes.clear()
            mgr.refresh(device="cpu")
            wait_until(lambda: (loop.process_pending(0.02), bool(changes))[1])
            self.assertEqual(len(vram_threads), before_calls)
        finally:
            release_vram.set()
            mgr.close()

    def test_download_local_model_per_file_cancel_and_xet_cache_isolation(self):
        downloaded: list[str] = []
        observed_xet: list[str | None] = []
        cancel = threading.Event()

        class FakeHfApi:
            def model_info(self, _repo, files_metadata=True):
                return SimpleNamespace(
                    siblings=[
                        SimpleNamespace(rfilename="config.json", size=16),
                        SimpleNamespace(rfilename="tokenizer.json", size=32),
                        SimpleNamespace(rfilename="model.bin", size=64),
                    ]
                )

        def fake_hf_hub_download(_repo, *, filename, local_dir):
            observed_xet.append(os.environ.get("HF_XET_CACHE"))
            downloaded.append(filename)
            dest = Path(local_dir) / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x" * 16)
            if filename == "config.json" and cancel is not None:
                cancel.set()
            return str(dest)

        fake_hub = SimpleNamespace(HfApi=FakeHfApi, hf_hub_download=fake_hf_hub_download)
        sentinel = "/sentinel-hf-xet-cache"
        with patch.dict(os.environ, {"HF_XET_CACHE": sentinel}, clear=False), patch.dict(
            sys.modules, {"huggingface_hub": fake_hub}
        ):
            with self.assertRaises(_DownloadCancelled):
                download_local_model(
                    "ct2-nllb-200-distilled-600m",
                    cancel=cancel,
                    root=self.root,
                )
            self.assertEqual(os.environ.get("HF_XET_CACHE"), sentinel)
        # Stopped promptly after the first file without downloading remaining files.
        self.assertEqual(downloaded, ["config.json"])
        self.assertEqual(observed_xet, [str(self.root / ".cache" / "xet")])

        # Successful download restores originally unset HF_XET_CACHE and keeps persistent xet dir.
        downloaded.clear()
        cancel = None
        env_without_xet = {k: v for k, v in os.environ.items() if k != "HF_XET_CACHE"}
        with patch.dict(os.environ, env_without_xet, clear=True), patch.dict(
            sys.modules, {"huggingface_hub": fake_hub}
        ):
            target = download_local_model("ct2-nllb-200-distilled-600m", root=self.root)
            self.assertNotIn("HF_XET_CACHE", os.environ)
        self.assertEqual(downloaded, ["config.json", "tokenizer.json", "model.bin"])
        self.assertTrue(is_installed(target))
        self.assertTrue((self.root / ".cache" / "xet").is_dir())


class DraftStabilizerAndSpeculativeTests(unittest.TestCase):
    def test_monotonic_draft_stabilizer_prevents_single_frame_flicker(self):
        stab = MonotonicDraftStabilizer()
        self.assertEqual(stab.update("今天会议。"), "今天会议。")
        # Moving punctuation forward on extension is accepted immediately.
        self.assertEqual(stab.update("今天会议开始讨论。"), "今天会议开始讨论。")
        # Strong-prefix growing update is accepted immediately.
        self.assertEqual(stab.update("今天会议开始讨论架构方案"), "今天会议开始讨论架构方案")
        # Single-frame truncation wobble is suppressed.
        self.assertEqual(stab.update("今天会议开始"), "今天会议开始讨论架构方案")
        # Single-frame unrelated jump is suppressed.
        self.assertEqual(stab.update("完全不同的句子"), "今天会议开始讨论架构方案")
        # Second consecutive confirmation commits the genuine rewrite.
        self.assertEqual(stab.update("完全不同的句子继续扩展"), "完全不同的句子继续扩展")
        stab.reset()
        self.assertEqual(stab.current, "")
        self.assertEqual(stab.update("新一句"), "新一句")

    def test_speculative_draft_translator_coalesces_latest_only_and_guards_reset(self):
        first_entered = threading.Event()
        release_first = threading.Event()
        seen_inputs: list[str] = []
        outputs: list[str] = []

        class SlowLocalTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                seen_inputs.append(text)
                if len(seen_inputs) == 1:
                    first_entered.set()
                    release_first.wait(3.0)
                return f"中:{text}"

        worker = SpeculativeDraftTranslator(SlowLocalTranslator(), outputs.append)
        worker.start()
        try:
            # Tiny input below threshold does not trigger.
            self.assertFalse(worker.submit("Hi", "en", committed="Hi"))
            # Meaningful committed prefix triggers immediately.
            self.assertTrue(worker.submit("Hello world", "en", committed="Hello world"))
            self.assertTrue(first_entered.wait(2.0))

            # Flood 8 rapid updates while slot 1 is busy -> must coalesce to latest only!
            for idx in range(1, 9):
                worker.submit(
                    f"Hello world step {idx} extra",
                    "en",
                    committed=f"Hello world step {idx} extra",
                )
            release_first.set()
            wait_until(lambda: len(outputs) == 2)
            self.assertEqual(seen_inputs, ["Hello world", "Hello world step 8 extra"])
            self.assertEqual(outputs[-1], "中:Hello world step 8 extra")

            # Reset invalidates an in-flight translation so stale output never leaks.
            first_entered.clear()
            release_first.clear()
            seen_inputs.clear()
            before = len(outputs)
            self.assertTrue(
                worker.submit("New sentence starting", "en", committed="New sentence starting")
            )
            self.assertTrue(first_entered.wait(2.0))
            carried = worker.reset(emit_clear=False)
            self.assertEqual(carried, "中:Hello world step 8 extra")
            release_first.set()
            time.sleep(0.08)
            self.assertEqual(len(outputs), before)
        finally:
            release_first.set()
            worker.stop()

    def test_speculative_draft_skips_redundant_retranslate_on_shorter_committed_prefix(self):
        seen: list[str] = []
        outputs: list[str] = []

        class CountingLocal(Translator):
            def translate(self, text, source_language="", history=None):
                seen.append(text)
                return f"中:{text}"

        worker = SpeculativeDraftTranslator(CountingLocal(), outputs.append)
        worker.start()
        try:
            # Step 1: uncommitted draft triggers translation.
            self.assertTrue(worker.submit("Hello live audience", "en", committed=""))
            wait_until(lambda: outputs == ["中:Hello live audience"])

            # Step 2: transition to a shorter committed prefix must NOT re-translate.
            self.assertFalse(
                worker.submit("Hello live audience today", "en", committed="Hello live")
            )
            self.assertEqual(seen, ["Hello live audience"])

            # Step 3: once committed extends past the already translated text, translate again.
            self.assertTrue(
                worker.submit(
                    "Hello live audience today everyone",
                    "en",
                    committed="Hello live audience today",
                )
            )
            wait_until(lambda: len(outputs) == 2)
            self.assertEqual(seen, ["Hello live audience", "Hello live audience today"])
        finally:
            worker.stop()


class TranslationStageSimulCoreTests(unittest.TestCase):
    def test_local_backend_uses_local_factory_and_handles_missing_model(self):
        openai_called = []
        finals = []
        draft_outputs = []
        reports = []

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return f"本地:{text}"

        cfg = TranslateConfig(backend="local", local_model="ct2-opus-en-zh", draft_translate=True)
        stage = TranslationStage(
            cfg,
            on_translation=finals.append,
            report=lambda *a: reports.append(a),
            translator_factory=lambda _c: openai_called.append(1),
            local_translator_factory=lambda _c: FastLocal(),
            on_draft_translation=draft_outputs.append,
        )
        stage.start()
        try:
            self.assertEqual(openai_called, [])
            self.assertTrue(stage.supports_draft_translation)
            stage.submit_draft("Hello live stream", "en", committed="Hello live")
            wait_until(lambda: draft_outputs == ["本地:Hello live"])
            stage.submit(Utterance(1, "Hello live stream", "en", 0.0, 1.0))
            wait_until(lambda: len(finals) == 1)
            self.assertEqual(finals[0].text, "本地:Hello live stream")
        finally:
            stage.stop()

        # Missing local model reports TranslateModelMissing cleanly.
        err_reports = []
        missing_stage = TranslationStage(
            TranslateConfig(backend="local", local_model="ct2-opus-en-zh"),
            on_translation=lambda _t: None,
            report=lambda *a: err_reports.append(a),
            local_translator_factory=lambda _c: (_ for _ in ()).throw(
                TranslateModelMissing("ct2-opus-en-zh")
            ),
        )
        with self.assertRaises(TranslateModelMissing):
            missing_stage.start()
        self.assertIn(("translate", "error", "TranslateModelMissing"), err_reports)

    def test_hybrid_backend_instant_local_partial_then_llm_polish(self):
        partials: list[tuple[int, str]] = []
        finals: list[tuple[int, str]] = []

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return f"快译:{text}"

        class SlowPolishLLM(Translator):
            def translate(self, text, source_language="", history=None):
                return f"精修:{text}"

            def translate_stream(
                self, text, source_language="", history=None, *, on_delta=None, inflight_prev=None
            ):
                time.sleep(0.03)
                if on_delta:
                    on_delta("精修:")
                    time.sleep(0.05)
                    on_delta(f"精修:{text}")
                return f"精修:{text}"

        cfg = TranslateConfig(
            backend="hybrid", local_model="ct2-opus-en-zh", target_language="中文"
        )
        stage = TranslationStage(
            cfg,
            on_translation=lambda t: finals.append((t.seq, t.text)),
            report=lambda *_a: None,
            translator_factory=lambda _c: SlowPolishLLM(),
            local_translator_factory=lambda _c: FastLocal(),
            on_partial=lambda t: partials.append((t.seq, t.text)),
        )
        stage.start()
        try:
            stage.submit(Utterance(1, "Good morning", "en", 0.0, 1.0))
            wait_until(lambda: len(finals) == 1)
        finally:
            stage.stop()
        self.assertEqual(partials[0], (1, "快译:Good morning"))
        self.assertIn((1, "精修:Good morning"), partials)
        self.assertEqual(finals, [(1, "精修:Good morning")])
        self.assertEqual(stage._history_snapshot(), [("en", "Good morning", "精修:Good morning")])

    def test_hybrid_backend_gracefully_falls_back_to_local_when_llm_fails(self):
        partials: list[tuple[int, str]] = []
        finals: list[tuple[int, str]] = []
        reports: list[tuple] = []
        drops: list[int] = []

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return f"本地兜底:{text}"

        class TimeoutLLM(Translator):
            def translate(self, text, source_language="", history=None):
                raise httpx.ReadTimeout("llm timed out")

        cfg = TranslateConfig(
            backend="hybrid", local_model="ct2-opus-en-zh", target_language="中文"
        )
        stage = TranslationStage(
            cfg,
            on_translation=lambda t: finals.append((t.seq, t.text)),
            report=lambda *a: reports.append(a),
            translator_factory=lambda _c: TimeoutLLM(),
            local_translator_factory=lambda _c: FastLocal(),
            on_partial=lambda t: partials.append((t.seq, t.text)),
            on_drop=drops.append,
        )
        stage._RETRY_DELAY = 0.01
        stage.start()
        try:
            stage.submit(Utterance(1, "Keep going", "en", 0.0, 1.0))
            wait_until(lambda: len(finals) == 1)
        finally:
            stage.stop()
        self.assertEqual(partials, [(1, "本地兜底:Keep going")])
        self.assertEqual(finals, [(1, "本地兜底:Keep going")])
        self.assertEqual(drops, [])
        self.assertIn(("translate", "error", "TranslateTimeout"), reports)
        self.assertEqual(stage._history_snapshot(), [("en", "Keep going", "本地兜底:Keep going")])

    def test_hybrid_retry_restores_local_partial_instead_of_blanking(self):
        partials: list[tuple[int, str]] = []
        finals: list[tuple[int, str]] = []

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return "快译初稿"

        class FlakyLLM(Translator):
            def __init__(self):
                self.attempts = 0

            def translate(self, text, source_language="", history=None):
                return "最终精修"

            def translate_stream(
                self, text, source_language="", history=None, *, on_delta=None, inflight_prev=None
            ):
                self.attempts += 1
                if self.attempts == 1:
                    if on_delta:
                        on_delta("半截坏流")
                    raise httpx.ReadTimeout("blip")
                if on_delta:
                    on_delta("最终精修")
                return "最终精修"

        stage = TranslationStage(
            TranslateConfig(backend="hybrid", local_model="ct2-opus-en-zh"),
            on_translation=lambda t: finals.append((t.seq, t.text)),
            report=lambda *_a: None,
            translator_factory=lambda _c: FlakyLLM(),
            local_translator_factory=lambda _c: FastLocal(),
            on_partial=lambda t: partials.append((t.seq, t.text)),
        )
        stage._RETRY_DELAY = 0.01
        stage.start()
        try:
            stage.submit(Utterance(1, "Hello", "en", 0.0, 1.0))
            wait_until(lambda: len(finals) == 1)
        finally:
            stage.stop()
        # Never emitted an empty "" blank partial between local draft and retry!
        self.assertNotIn((1, ""), partials)
        self.assertEqual(
            partials,
            [(1, "快译初稿"), (1, "半截坏流"), (1, "快译初稿"), (1, "最终精修")],
        )
        self.assertEqual(finals, [(1, "最终精修")])

    def test_cancelled_stage_never_commits_truncated_or_hybrid_fallback_text(self):
        # Case 1: local/standard translator returns partial text after request_stop().
        entered = threading.Event()
        release = threading.Event()
        finals: list[tuple[int, str]] = []
        partials: list[tuple[int, str]] = []
        drops: list[int] = []

        class PartialReturnOnClose(Translator):
            def translate(self, text, source_language="", history=None):
                return "半截"

            def translate_stream(
                self, text, source_language="", history=None, *, on_delta=None, inflight_prev=None
            ):
                if on_delta:
                    on_delta("半截")
                entered.set()
                release.wait(3.0)
                return "半截"

            def close(self):
                release.set()

        stage = TranslationStage(
            TranslateConfig(backend="local", local_model="ct2-nllb-200-distilled-600m"),
            on_translation=lambda t: finals.append((t.seq, t.text)),
            report=lambda *_a: None,
            local_translator_factory=lambda _c: PartialReturnOnClose(),
            on_partial=lambda t: partials.append((t.seq, t.text)),
            on_drop=drops.append,
        )
        stage.start()
        stage.submit(Utterance(1, "Hello world", "en", 0.0, 1.0))
        self.assertTrue(entered.wait(2.0))
        stage.request_stop()
        self.assertTrue(stage.wait_stopped(2.0))
        self.assertEqual(finals, [])
        self.assertEqual(drops, [1])
        self.assertEqual(partials[-1], (1, ""))
        self.assertEqual(stage._history_snapshot(), [])

        # Case 2: hybrid stage cancelled while LLM is in flight must NOT commit local fallback.
        llm_entered = threading.Event()
        llm_release = threading.Event()
        hybrid_finals: list[tuple[int, str]] = []
        hybrid_drops: list[int] = []

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return "本地快译"

        class BlockedLLM(Translator):
            def translate(self, text, source_language="", history=None):
                llm_entered.set()
                llm_release.wait(3.0)
                raise httpx.ReadTimeout("aborted")

            def close(self):
                llm_release.set()

        hybrid = TranslationStage(
            TranslateConfig(backend="hybrid", local_model="ct2-nllb-200-distilled-600m"),
            on_translation=lambda t: hybrid_finals.append((t.seq, t.text)),
            report=lambda *_a: None,
            translator_factory=lambda _c: BlockedLLM(),
            local_translator_factory=lambda _c: FastLocal(),
            on_drop=hybrid_drops.append,
        )
        hybrid.start()
        hybrid.submit(Utterance(2, "Good evening", "en", 0.0, 1.0))
        self.assertTrue(llm_entered.wait(2.0))
        hybrid.request_stop()
        self.assertTrue(hybrid.wait_stopped(2.0))
        self.assertEqual(hybrid_finals, [])
        self.assertEqual(hybrid_drops, [2])
        self.assertEqual(hybrid._history_snapshot(), [])


class SessionBilingualDraftTests(unittest.TestCase):
    def test_session_emits_draft_translation_and_pause_clears_without_polluting_record(self):
        class DraftAsr(AsrEngine):
            supports_live_draft = True

            def __init__(self):
                self._draft_calls = 0

            def transcribe_draft(self, audio, language=None):
                self._draft_calls += 1
                if self._draft_calls == 1:
                    return AsrResult(language="en", text="Hello live audience")
                return AsrResult(language="en", text="Hello live audience today")

            def transcribe(self, audio, language=None):
                return AsrResult(language="en", text="Hello live audience today!")

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return f"中:{text}"

        class ScriptedVad:
            last_prob = 0.8
            in_speech = True

            def __init__(self, on_segment, on_draft=None, **_kwargs):
                self._on_segment = on_segment
                self._on_draft = on_draft
                self._step = 0

            def feed(self, chunk):
                self._step += 1
                if self._step in (1, 2) and self._on_draft:
                    self._on_draft(chunk)
                elif self._step == 3:
                    self._on_segment(chunk)

            def finish(self):
                pass

        class ScriptedCapture:
            device_name = "fake"

            def __init__(self, cb):
                self._cb = cb

            def start(self):
                def run():
                    self._cb(np.ones(1600, dtype=np.float32) * 0.1)
                    time.sleep(0.12)
                    self._cb(np.ones(2400, dtype=np.float32) * 0.1)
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
            cfg.translate.backend = "local"
            cfg.translate.draft_translate = True
            session = Session(
                cfg,
                emit=events.append,
                recorder=recorder,
                asr_factory=lambda _c: DraftAsr(),
                local_translator_factory=lambda _c: FastLocal(),
                capture_factory=lambda _c, cb: ScriptedCapture(cb),
                vad_factory=ScriptedVad,
            )
            try:
                session.start()
                wait_until(lambda: any(e["kind"] == "translation" for e in events))
                session.set_paused(True)
                self.assertTrue(session.stop())
            finally:
                recorder.close()
            [rec_file] = list(Path(td).glob("*.jsonl"))
            recorded = load_transcript(rec_file)

        draft_events = [e for e in events if e["kind"] == "draft"]
        draft_tr_events = [e for e in events if e["kind"] == "draft_translation"]
        self.assertTrue(any(e.get("committed") == "Hello live audience" for e in draft_events))
        self.assertTrue(any(e.get("unstable") == "today" for e in draft_events))
        self.assertIn("中:Hello live audience", [e["translation"] for e in draft_tr_events])
        # Finalization carries over the live draft translation as an immediate partial (zero blink).
        partials = [e["translation"] for e in events if e["kind"] == "translation_partial"]
        self.assertIn("中:Hello live audience", partials)
        # Pause cleared draft_translation cleanly.
        self.assertEqual(draft_tr_events[-1]["translation"], "")
        # Disk transcript records only the final committed utterance & translation.
        self.assertEqual(len(recorded["entries"]), 1)
        self.assertEqual(recorded["entries"][0]["translation"], "中:Hello live audience today!")

    def test_reconfigure_away_from_draft_capable_backend_clears_draft_translation(self):
        class StubAsr(AsrEngine):
            def transcribe(self, audio, language=None):
                return AsrResult("en", "hi")

        class FastLocal(Translator):
            def translate(self, text, source_language="", history=None):
                return f"本地:{text}"

        class StubOpenAI(Translator):
            def translate(self, text, source_language="", history=None):
                return f"云端:{text}"

        class IdleCapture:
            device_name = "fake"

            def start(self):
                pass

            def stop(self):
                return True

        events: list[dict] = []
        cfg = AppConfig()
        cfg.translate.backend = "local"
        cfg.translate.draft_translate = True
        session = Session(
            cfg,
            emit=events.append,
            asr_factory=lambda _c: StubAsr(),
            translator_factory=lambda _c: StubOpenAI(),
            local_translator_factory=lambda _c: FastLocal(),
            capture_factory=lambda _c, _cb: IdleCapture(),
            vad_factory=lambda on_segment, **_kw: SimpleNamespace(feed=lambda _a: None),
        )
        try:
            session.start()
            session._on_draft(
                AsrResult("en", "Hello live world", committed="Hello live", unstable="world")
            )
            wait_until(
                lambda: any(
                    e["kind"] == "draft_translation" and e["translation"] == "本地:Hello live"
                    for e in events
                )
            )
            # Switching to openai (no draft translation support) must clear stale draft immediately.
            cfg_openai = AppConfig()
            cfg_openai.translate.backend = "openai"
            session.reconfigure(cfg_openai)
            draft_trs = [e["translation"] for e in events if e["kind"] == "draft_translation"]
            self.assertEqual(draft_trs[-1], "")

            # Switch back to local, produce draft, then disable translation -> clears draft too.
            cfg_local = AppConfig()
            cfg_local.translate.backend = "local"
            cfg_local.translate.draft_translate = True
            session.reconfigure(cfg_local)
            session._on_draft(
                AsrResult("en", "Second draft line", committed="Second draft", unstable="line")
            )
            wait_until(
                lambda: any(
                    e["kind"] == "draft_translation" and e["translation"] == "本地:Second draft"
                    for e in events
                )
            )
            cfg_off = AppConfig()
            cfg_off.translate.enabled = False
            session.reconfigure(cfg_off)
            draft_trs = [e["translation"] for e in events if e["kind"] == "draft_translation"]
            self.assertEqual(draft_trs[-1], "")
        finally:
            self.assertTrue(session.stop())


class SubtitleSettingsControllerServerPreviewTests(unittest.TestCase):
    def test_subtitle_buffer_preserves_draft_translation_across_extensions(self):
        buf = SubtitleBuffer(3)
        buf.set_draft("Hello live", "en", unstable="live")
        self.assertEqual(buf.rows()[0]["id"], DRAFT_ROW_ID)
        self.assertEqual(buf.rows()[0]["unstable"], "live")

        buf.set_draft_translation("你好直播")
        self.assertEqual(buf.rows()[0]["translation"], "你好直播")
        self.assertTrue(buf.rows()[0]["streaming"])

        # Extending the draft text preserves existing translation without blanking!
        buf.set_draft("Hello live audience", "en", unstable="audience")
        self.assertEqual(buf.rows()[0]["translation"], "你好直播")
        self.assertTrue(buf.rows()[0]["streaming"])
        self.assertEqual(buf.rows()[0]["unstable"], "audience")

        # Unrelated draft text resets translation cleanly.
        buf.set_draft("Completely different topic", "en")
        self.assertEqual(buf.rows()[0]["translation"], "")
        self.assertFalse(buf.rows()[0]["streaming"])
        self.assertNotIn("unstable", buf.rows()[0])

        # clear_streaming() also clears _draft["streaming"] when the draft is streaming.
        changes: list[int] = []
        buf.on_change = lambda: changes.append(1)
        buf.set_draft_translation("完全不同的话题")
        self.assertTrue(buf.rows()[0]["streaming"])
        changes.clear()
        buf.clear_streaming()
        self.assertFalse(buf.rows()[0]["streaming"])
        self.assertEqual(len(changes), 1)
        # Second clear_streaming() is a no-op.
        buf.clear_streaming()
        self.assertEqual(len(changes), 1)

        # Final add() clears the draft row.
        buf.add(1, "Completely different topic.", "en")
        self.assertEqual(len(buf.rows()), 1)
        self.assertFalse(buf.rows()[0]["draft"])

    def test_settings_validation_for_local_hybrid_openai_and_sensevoice_hotwords(self):
        # local mode requires zero OpenAI/Ollama configuration!
        cfg = AppConfig()
        cfg.translate.backend = "local"
        cfg.translate.base_url = ""
        cfg.translate.model = ""
        cfg.translate.local_model = "auto"
        self.assertEqual(validate_config(cfg), {})

        # Empty local_model is rejected in local mode.
        cfg.translate.local_model = "   "
        self.assertIn("translate.local_model", validate_config(cfg))

        # hybrid mode requires BOTH external endpoint/model AND local_model.
        cfg.translate.backend = "hybrid"
        cfg.translate.local_model = "auto"
        errors = validate_config(cfg)
        self.assertIn("translate.base_url", errors)
        self.assertIn("translate.model", errors)
        self.assertNotIn("translate.local_model", errors)

        # Invalid backend & local_device are caught.
        cfg.translate.backend = "bogus"
        cfg.translate.local_device = "tpu"
        errors = validate_config(cfg)
        self.assertIn("translate.backend", errors)
        self.assertIn("translate.local_device", errors)

        # SettingsStore accepts new fields cleanly.
        store = SettingsStore(AppConfig())
        store.setValue("translate.backend", "local")
        store.setValue("translate.base_url", "")
        store.setValue("translate.model", "")
        store.setValue("translate.draft_translate", False)
        candidate = store.candidate()
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.translate.backend, "local")
        self.assertFalse(candidate.translate.draft_translate)

        # SenseVoice no longer drops hotwords from engine_config!
        sv_cfg = AppConfig()
        sv_cfg.asr.model = "sensevoice-small"
        sv_cfg.asr.hotwords = "LiveTrans, SimulCore"
        ec = engine_config(sv_cfg)
        self.assertEqual(ec["transcribe"]["asr"]["hotwords"], "LiveTrans, SimulCore")

    def test_controller_labels_draft_translation_and_missing_model_detail(self):
        with tempfile.TemporaryDirectory() as td:
            loop = Loop()
            runtime = FakeRuntime()
            cfg = AppConfig()
            cfg.translate.backend = "local"
            cfg.translate.local_model = "auto"
            ctrl = AppController(
                cfg,
                Path(td) / "config.json",
                runtime,
                loop=loop,
                translate_models=LocalTranslateModelManager(
                    loop, root=Path(td) / "translate", vram_fn=lambda: 0
                ),
            )
            try:
                self.assertEqual(ctrl.translationModelLabel, "内置本地 · 自动选择")
                ctrl.cfg.translate.local_model = "ct2-opus-en-zh"
                self.assertEqual(ctrl.translationModelLabel, "内置本地 · ct2-opus-en-zh")
                ctrl.cfg.translate.backend = "hybrid"
                ctrl.cfg.translate.model = "qwen2.5:7b-instruct"
                self.assertEqual(ctrl.translationModelLabel, "双层 · qwen2.5:7b-instruct")
                ctrl.cfg.translate.backend = "openai"
                self.assertEqual(ctrl.translationModelLabel, "qwen2.5:7b-instruct")

                ctrl.start()
                runtime.send("started", device="dev", paused=False)
                while loop.process_pending(0.05):
                    pass

                runtime.send(
                    "draft",
                    original="Hello stream",
                    language="en",
                    committed="Hello",
                    unstable="stream",
                )
                runtime.send("draft_translation", translation="你好直播")
                while loop.process_pending(0.05):
                    pass
                rows = ctrl.subtitles.rows()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["unstable"], "stream")
                self.assertEqual(rows[0]["translation"], "你好直播")

                runtime.send(
                    "stage", stage="translate", status="error", error="TranslateModelMissing"
                )
                while loop.process_pending(0.05):
                    pass
                self.assertEqual(
                    ctrl.statusDetail,
                    "所选本地翻译模型尚未下载，请在「翻译」页下载或切换到外部接口。",
                )
            finally:
                ctrl.close()

    def test_server_snapshot_and_translate_models_rpcs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "translate"
            loop = Loop()
            runtime = FakeRuntime()
            writer = io.StringIO()
            read_fd, write_fd = os.pipe()
            reader = os.fdopen(read_fd, "rb")

            def fake_download(name, progress=lambda d, t: None, *, cancel=None, root=None):
                progress(10 * 1024 * 1024, 10 * 1024 * 1024)
                return _install_fake_model(root, name, arch="seq2seq")

            def factory(on_change, on_event):
                tm = LocalTranslateModelManager(
                    loop,
                    on_change=on_change,
                    root=root,
                    download_fn=fake_download,
                    delete_fn=delete_local_model,
                    vram_fn=lambda: 0,
                )
                return AppController(
                    AppConfig(),
                    Path(td) / "config.json",
                    runtime,
                    loop=loop,
                    translate_models=tm,
                    on_change=on_change,
                    on_event=on_event,
                )

            server = Server(loop, factory, reader, writer)
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()

            def request(req_id, method, params=None):
                msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
                if params is not None:
                    msg["params"] = params
                os.write(write_fd, (json.dumps(msg) + "\n").encode("utf-8"))

            def messages():
                return [json.loads(line) for line in writer.getvalue().splitlines() if line.strip()]

            try:
                request(1, "app.snapshot")
                wait_until(lambda: any(m.get("id") == 1 for m in messages()))
                [snap_resp] = [m for m in messages() if m.get("id") == 1]
                tm_state = snap_resp["result"]["state"]["translateModels"]
                self.assertEqual(tm_state["state"], "idle")
                self.assertEqual(len(tm_state["catalog"]), len(CATALOG))

                request(2, "translate.models.refresh")
                request(3, "translate.models.download", {"name": "ct2-opus-en-zh"})
                wait_until(
                    lambda: any(
                        m.get("method") == "state"
                        and "ct2-opus-en-zh" in m["params"]["translateModels"]["installedNames"]
                        for m in messages()
                    )
                )

                request(4, "translate.models.remove", {"name": "ct2-opus-en-zh"})
                wait_until(
                    lambda: any(m.get("id") == 4 for m in messages())
                    and server.controller.translate_models.snapshot()["installedNames"] == []
                    and not server.controller.translate_models.busy
                )

                with patch("livetrans.translate.local_models.system.open_directory") as open_spy:
                    request(5, "translate.models.cancel")
                    request(6, "translate.models.openDirectory")
                    wait_until(lambda: any(m.get("id") == 6 for m in messages()))
                open_spy.assert_called_once()
            finally:
                os.close(write_fd)
                thread.join(5)
                reader.close()

    def test_preview_pipeline_emits_bilingual_drafts(self):
        events: list[dict] = []
        cancel = threading.Event()
        pipeline = PreviewPipeline(AppConfig(), events.append, cancel)
        with patch("livetrans.app.preview._DRAFT_STEP_S", 0.01), patch(
            "livetrans.app.preview._PARTIAL_STEP_S", 0.01
        ), patch("livetrans.app.preview._IDLE_STEP_S", 0.01):
            pipeline.start()
            wait_until(lambda: any(e["kind"] == "translation" for e in events))
            pipeline.stop()
        drafts = [e for e in events if e["kind"] == "draft"]
        draft_translations = [e for e in events if e["kind"] == "draft_translation"]
        self.assertTrue(drafts)
        self.assertTrue(any("unstable" in d and "committed" in d for d in drafts))
        self.assertTrue(any(dt["translation"] for dt in draft_translations))


if __name__ == "__main__":
    unittest.main()
