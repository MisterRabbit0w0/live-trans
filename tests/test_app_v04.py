"""Comprehensive offline unit tests for LiveTrans v0.4 upgrades and bugfixes."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import asdict
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import patch

import httpx

from livetrans.app import system as app_system
from livetrans.app.controller import AppController
from livetrans.app.loop import Loop
from livetrans.app.models import ModelManager
from livetrans.app.preview import PreviewPipeline
from livetrans.app.records import RecordManager
from livetrans.app.runtime import RuntimeCoordinator
from livetrans.app.server import Server, setup_logging
from livetrans.app.settings import SettingsStore, engine_config, validate_config
from livetrans.app.subtitles import SubtitleBuffer
from livetrans.config import AppConfig, TranslateConfig
from livetrans.events import Utterance
from livetrans.record.summary import (
    SummaryService,
    export_transcript,
    generate_summary,
    load_summaries,
    load_summary,
    save_summary,
    summary_cache_key,
)
from livetrans.record.transcript import Recorder, load_transcript, parse_transcript
from livetrans.translate.base import Translator
from livetrans.translate.openai_compat import (
    OpenAICompatTranslator,
    _is_loopback,
    classify_http_error,
    list_models,
    parse_glossary,
    probe_translation,
)
from livetrans.translate.stage import TranslationStage


def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("Timed out waiting for condition")


class InlineLoop:
    def post(self, fn, *args):
        fn(*args)


class FakeRuntime:
    def __init__(self):
        self.on_event = lambda generation, event: None
        self.generation = 0
        self.starts = []
        self.stops = 0
        self.pauses = []
        self.reconfigured = []

    def start(self, cfg, paused=False, resume=False):
        self.generation += 1
        self.starts.append((asdict(cfg), paused, resume))
        return self.generation

    def stop(self):
        self.generation += 1
        self.stops += 1
        return self.generation

    def pause(self, paused):
        self.pauses.append(paused)

    def reconfigure(self, cfg):
        self.reconfigured.append(asdict(cfg))
        return self.generation

    def close(self):
        pass

    def send(self, kind, generation=None, **kwargs):
        self.on_event(
            self.generation if generation is None else generation,
            dict(kind=kind, **kwargs),
        )


def make_http_status_error(
    status_code: int,
    url: str = "https://secret.example.invalid/v1",
) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", url)
    resp = httpx.Response(status_code, request=req)
    return httpx.HTTPStatusError(f"HTTP {status_code} for {url}", request=req, response=resp)


class SettingsV04Tests(unittest.TestCase):
    def test_endpoint_rejects_port_zero(self):
        cfg = AppConfig()
        cfg.translate.base_url = "http://localhost:0/v1"
        errors = validate_config(cfg)
        self.assertIn("translate.base_url", errors)

        cfg.translate.base_url = "http://localhost:11434/v1"
        self.assertNotIn("translate.base_url", validate_config(cfg))

    def test_style_and_summary_max_chars_validation(self):
        cfg = AppConfig()
        for style in ("live", "meeting", "literal"):
            cfg.translate.style = style
            self.assertNotIn("translate.style", validate_config(cfg))
        cfg.translate.style = "poetic"
        self.assertIn("translate.style", validate_config(cfg))

        cfg.translate.style = "live"
        for bad in (0, 999, 2_000_001):
            cfg.record.summary_max_chars = bad
            self.assertIn("record.summary_max_chars", validate_config(cfg))
        for ok in (1000, 120_000, 2_000_000):
            cfg.record.summary_max_chars = ok
            self.assertNotIn("record.summary_max_chars", validate_config(cfg))

    def test_set_value_edge_cases(self):
        store = SettingsStore(AppConfig())

        # bool: real bool and "true"/"false" accepted; arbitrary truthy strings rejected.
        store.setValue("translate.enabled", "false")
        self.assertIs(store.draft["translate"]["enabled"], False)
        store.setValue("translate.enabled", "TRUE")
        self.assertIs(store.draft["translate"]["enabled"], True)
        store.setValue("translate.enabled", "yes")
        self.assertIn("translate.enabled", store.errors)
        store.setValue("translate.enabled", False)
        self.assertNotIn("translate.enabled", store.errors)
        self.assertIs(store.draft["translate"]["enabled"], False)

        # int: rejects bool, accepts "22.0", rejects fractional 22.5.
        store.setValue("subtitle.font_size", True)
        self.assertIn("subtitle.font_size", store.errors)
        store.setValue("subtitle.font_size", "28.0")
        self.assertNotIn("subtitle.font_size", store.errors)
        self.assertEqual(store.draft["subtitle"]["font_size"], 28)
        self.assertIs(type(store.draft["subtitle"]["font_size"]), int)

        # float: rejects bool, accepts numeric string.
        store.setValue("vad_threshold", False)
        self.assertIn("vad_threshold", store.errors)
        store.setValue("vad_threshold", "0.45")
        self.assertNotIn("vad_threshold", store.errors)
        self.assertAlmostEqual(store.draft["vad_threshold"], 0.45)

        # str: None coerces to "", never "None".
        store.setValue("translate.glossary", None)
        self.assertEqual(store.draft["translate"]["glossary"], "")
        self.assertNotIn("translate.glossary", store.errors)

    def test_vad_and_live_draft_are_hot_reconfigurable(self):
        cfg = AppConfig()
        before = engine_config(cfg)
        self.assertIn("vad", before)
        self.assertNotIn("vad_silence_ms", before["transcribe"])
        self.assertNotIn("live_draft", before["transcribe"]["asr"])
        self.assertEqual(before["vad"]["live_draft"], True)

        cfg.vad_silence_ms = 500
        cfg.vad_max_segment_s = 7.0
        cfg.vad_min_speech_ms = 200
        cfg.vad_threshold = 0.5
        cfg.audio_gain_enabled = False
        cfg.asr.live_draft = False
        after = engine_config(cfg)
        self.assertEqual(before["transcribe"], after["transcribe"])
        self.assertNotEqual(before["vad"], after["vad"])

        # Cloud backend ignores live_draft completely.
        cfg.asr.backend = "cloud"
        cloud_before = engine_config(cfg)
        cfg.asr.live_draft = True
        self.assertEqual(engine_config(cfg), cloud_before)


class OpenAICompatV04Tests(unittest.TestCase):
    def test_parse_glossary_variants_and_cap(self):
        raw = "\n".join([
            "# comment line",
            "",
            "ComfyUI",
            "Elden Ring = 艾尔登法环",
            "RAG -> 检索增强生成",
            "LiveTrans => 实时同传",
            "comfyui = duplicate-ignored",
            "   = ignored-empty-src",
        ])
        entries = parse_glossary(raw)
        self.assertEqual(entries, [
            ("ComfyUI", ""),
            ("Elden Ring", "艾尔登法环"),
            ("RAG", "检索增强生成"),
            ("LiveTrans", "实时同传"),
        ])

        huge = "\n".join(f"term{i} = 译{i}" for i in range(100))
        self.assertEqual(len(parse_glossary(huge)), 60)

    def test_style_and_glossary_prompts(self):
        for style, marker in (("live", "直播"), ("meeting", "会议"), ("literal", "直译")):
            tr = OpenAICompatTranslator(
                "http://localhost:11434/v1",
                "",
                "qwen2.5:7b",
                "中文",
                style=style,
                glossary="ComfyUI\nElden Ring = 艾尔登法环",
            )
            try:
                msgs = tr._build_messages("Play Elden Ring on ComfyUI", source_language="en")
                sys_prompt = msgs[0]["content"]
                self.assertIn(marker, sys_prompt)
                self.assertIn("ComfyUI（保留原词）", sys_prompt)
                self.assertIn("Elden Ring → 艾尔登法环", sys_prompt)
            finally:
                tr.close()

    def test_loopback_trust_env_and_empty_api_key_header(self):
        self.assertTrue(_is_loopback("http://localhost:11434/v1"))
        self.assertTrue(_is_loopback("http://127.0.0.1:11434/v1"))
        self.assertTrue(_is_loopback("http://[::1]:11434/v1"))
        self.assertFalse(_is_loopback("https://api.example.invalid/v1"))

        with patch("livetrans.translate.openai_compat.httpx.Client") as mock_client:
            tr = OpenAICompatTranslator("http://127.0.0.1:11434/v1", "   ", "m")
            tr.close()
            kwargs = mock_client.call_args.kwargs
            self.assertIs(kwargs.get("trust_env"), False)
            self.assertEqual(kwargs.get("headers"), {})

        with patch("livetrans.translate.openai_compat.httpx.Client") as mock_client:
            tr = OpenAICompatTranslator("https://api.example.invalid/v1", "test-key", "m")
            tr.close()
            kwargs = mock_client.call_args.kwargs
            self.assertNotIn("trust_env", kwargs)
            self.assertEqual(kwargs.get("headers"), {"Authorization": "Bearer test-key"})

    def test_translate_checks_http_200_error_body(self):
        class ErrClient:
            def post(self, url, json=None):
                return httpx.Response(
                    200,
                    json={"error": {"message": "invalid key"}},
                    request=httpx.Request("POST", url),
                )

            def close(self):
                pass

        tr = OpenAICompatTranslator(
            "http://localhost:11434/v1", "", "m", client=ErrClient()
        )
        with self.assertRaises(RuntimeError):
            tr.translate("hello")

    def test_classify_http_error_never_leaks_secrets(self):
        secret_url = "https://example-user:example-password@example.invalid/v1?token=example-token"
        cases = (
            (make_http_status_error(401, secret_url), "auth"),
            (make_http_status_error(403, secret_url), "auth"),
            (make_http_status_error(404, secret_url), "model_not_found"),
            (make_http_status_error(429, secret_url), "rate_limit"),
            (make_http_status_error(502, secret_url), "http_error"),
            (httpx.ReadTimeout(f"timeout for {secret_url}"), "timeout"),
            (httpx.ConnectError(f"failed {secret_url}"), "unreachable"),
        )
        for exc, expected_kind in cases:
            kind, msg = classify_http_error(exc)
            self.assertEqual(kind, expected_kind)
            self.assertNotIn("example-token", msg)
            self.assertNotIn("example-password", msg)
            self.assertNotIn("example.invalid", msg)

    def test_probe_translation_and_list_models(self):
        class FakeClient:
            def __init__(self, post_fn=None, get_fn=None):
                self._post = post_fn
                self._get = get_fn
                self.closed = False

            def post(self, url, json=None):
                return self._post(url, json)

            def get(self, url):
                return self._get(url)

            def close(self):
                self.closed = True

        ok_client = FakeClient(
            post_fn=lambda url, json: httpx.Response(
                200,
                json={"choices": [{"message": {"content": "<think>hi</think>你好，世界。"}}]},
                request=httpx.Request("POST", url),
            ),
            get_fn=lambda url: httpx.Response(
                200,
                json={"data": [{"id": "qwen2.5:7b"}, {"id": "gpt-4o-mini"}, {"id": "qwen2.5:7b"}]},
                request=httpx.Request("GET", url),
            ),
        )
        res = probe_translation(
            "http://localhost:11434/v1", "", "qwen2.5:7b", "中文", client=ok_client
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["sample"], "你好，世界。")
        self.assertEqual(res["error_kind"], "")
        self.assertFalse(ok_client.closed)  # caller-owned client stays open

        models_res = list_models("http://localhost:11434/v1", "", client=ok_client)
        self.assertTrue(models_res["ok"])
        self.assertEqual(models_res["models"], ["qwen2.5:7b", "gpt-4o-mini"])

        # Auth failure on probe returns classified kind without secrets.
        auth_client = FakeClient(
            post_fn=lambda url, json: httpx.Response(
                401, request=httpx.Request("POST", url)
            ),
            get_fn=lambda url: httpx.Response(
                401, request=httpx.Request("GET", url)
            ),
        )
        fail_probe = probe_translation(
            "https://api.example.invalid/v1", "test-secret", "m", "中文", client=auth_client
        )
        self.assertFalse(fail_probe["ok"])
        self.assertEqual(fail_probe["error_kind"], "auth")
        self.assertNotIn("test-secret", json.dumps(fail_probe))

        fail_models = list_models(
            "https://api.example.invalid/v1", "test-secret", client=auth_client
        )
        self.assertFalse(fail_models["ok"])
        self.assertEqual(fail_models["models"], [])
        self.assertNotIn("test-secret", json.dumps(fail_models))


class TranslationStageV04Tests(unittest.TestCase):
    def test_cancel_stops_immediately_without_second_attempt_and_notifies_drop(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []
        drops = []
        reports = []
        closed = threading.Event()

        class BlockingFailTranslator(Translator):
            def translate(self, text, source_language="", history=None):
                calls.append(text)
                entered.set()
                release.wait(3)
                raise httpx.ReadTimeout("timeout")

            def close(self):
                closed.set()
                release.set()

        stage = TranslationStage(
            TranslateConfig(target_language="中文"),
            on_translation=lambda _t: None,
            report=lambda *a: reports.append(a),
            translator_factory=lambda _c: BlockingFailTranslator(),
            on_drop=drops.append,
        )
        stage._RETRY_DELAY = 2.0
        stage.start()
        stage.submit(Utterance(1, "hello", "en", 0.0, 1.0))
        self.assertTrue(entered.wait(2.0))
        stage.request_stop()
        self.assertTrue(stage.wait_stopped(2.0))
        self.assertTrue(closed.is_set())
        self.assertEqual(len(calls), 1)  # NEVER issued attempt 1 after cancel!
        self.assertEqual(drops, [1])
        self.assertFalse(any(r[1] == "error" for r in reports))

    def test_401_and_404_skip_retry_and_report_classified_codes(self):
        def check(status_code: int, expected_code: str):
            calls = []
            drops = []
            reports = []

            class HttpFailTranslator(Translator):
                def translate(self, text, source_language="", history=None):
                    calls.append(text)
                    raise make_http_status_error(status_code)

            stage = TranslationStage(
                TranslateConfig(target_language="中文"),
                on_translation=lambda _t: None,
                report=lambda *a: reports.append(a),
                translator_factory=lambda _c: HttpFailTranslator(),
                on_drop=drops.append,
            )
            stage._RETRY_DELAY = 0.01
            stage.start()
            try:
                stage.submit(Utterance(7, "hello", "en", 0.0, 1.0))
                wait_until(lambda: drops == [7])
            finally:
                stage.stop()
            self.assertEqual(len(calls), 1)  # permanent error skipped retry
            self.assertIn(("translate", "error", expected_code), reports)

        for status_code, expected_code in (
            (401, "TranslateAuthError"),
            (404, "TranslateModelNotFound"),
        ):
            with self.subTest(status_code=status_code):
                check(status_code, expected_code)

    def test_retry_clears_stale_partial_before_attempt_one(self):
        partials = []
        finals = []

        class FlakyStreamTranslator(Translator):
            def __init__(self):
                self.attempts = 0

            def translate(self, text, source_language="", history=None):
                return "最终"

            def translate_stream(
                self, text, source_language="", history=None, *, on_delta=None, inflight_prev=None
            ):
                self.attempts += 1
                if self.attempts == 1:
                    if on_delta:
                        on_delta("残缺")
                    raise httpx.ReadTimeout("blip")
                if on_delta:
                    on_delta("完整译文")
                return "完整译文"

        stage = TranslationStage(
            TranslateConfig(target_language="中文"),
            on_translation=finals.append,
            report=lambda *_a: None,
            translator_factory=lambda _c: FlakyStreamTranslator(),
            on_partial=lambda t: partials.append((t.seq, t.text)),
        )
        stage._RETRY_DELAY = 0.01
        stage.start()
        try:
            stage.submit(Utterance(3, "hi", "en", 0.0, 1.0))
            wait_until(lambda: len(finals) == 1)
        finally:
            stage.stop()
        self.assertEqual(finals[0].text, "完整译文")
        self.assertEqual(partials, [(3, "残缺"), (3, ""), (3, "完整译文")])

    def test_queue_full_invokes_on_drop(self):
        drops = []
        stage = TranslationStage(
            TranslateConfig(target_language="中文"),
            on_translation=lambda _t: None,
            report=lambda *_a: None,
            on_drop=drops.append,
        )
        # Fill queue without starting workers to deterministically trigger queue.Full.
        for seq in range(1, 66):
            stage.submit(Utterance(seq, f"s{seq}", "en", 0.0, 1.0))
        self.assertEqual(drops, [65])


class RecordAndSummaryV04Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_record(
        self, name: str, entries: list[dict], session_t: float = 1_760_000_000.0
    ) -> Path:
        p = self.dir / name
        lines = [json.dumps({"type": "session", "version": 1, "t": session_t, "source": "system"})]
        for entry in entries:
            lines.append(json.dumps({
                "type": "utterance",
                "seq": entry["seq"],
                "start": entry["start"],
                "end": entry["end"],
                "language": entry.get("language", "en"),
                "text": entry["text"],
            }))
            if entry.get("translation"):
                lines.append(json.dumps({
                    "type": "translation",
                    "seq": entry["seq"],
                    "text": entry["translation"],
                }))
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p

    def test_crash_truncated_utf8_transcript_loads_cleanly(self):
        p = self.dir / "truncated.jsonl"
        valid = (
            json.dumps({"type": "session", "version": 1, "t": 100.0, "source": "system"}).encode()
            + b"\n"
            + json.dumps({
                "type": "utterance", "seq": 1, "start": 100.0, "end": 101.0,
                "language": "zh", "text": "正常语句",
            }, ensure_ascii=False).encode("utf-8")
            + b"\n"
            + b'{"type": "utterance", "seq": 2, "text": "\xe4\xb8'  # mid-UTF-8 crash cut
        )
        p.write_bytes(valid)
        parsed_bytes = parse_transcript(valid)
        parsed_file = load_transcript(p)
        self.assertEqual(len(parsed_bytes["entries"]), 1)
        self.assertEqual(parsed_file["entries"][0]["text"], "正常语句")

    def test_summary_strips_think_retries_422_and_honors_glossary_and_loopback(self):
        seen_kwargs = []
        seen_bodies = []

        class FakeClient:
            def __init__(self, **kwargs):
                seen_kwargs.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None):
                seen_bodies.append(dict(json))
                if "enable_thinking" in json:
                    return httpx.Response(422, request=httpx.Request("POST", url))
                return httpx.Response(
                    200,
                    json={
                        "choices": [{
                            "message": {
                                "content": "<think>chain of thought</think>### 纪要\n使用 ComfyUI"
                            },
                            "finish_reason": "stop",
                        }]
                    },
                    request=httpx.Request("POST", url),
                )

        svc = SummaryService(
            base_url="http://localhost:11434/v1",
            model="qwen3:8b",
            api_key="",
            glossary="ComfyUI\nRAG = 检索增强生成",
        )
        entries = [
            {"start": 10.0, "end": 12.0, "text": "Use ComfyUI", "translation": "使用 ComfyUI"}
        ]
        with patch("livetrans.record.summary.httpx.Client", FakeClient):
            result = generate_summary(entries, svc, mode="minutes", meta={"t": 10.0})
        self.assertEqual(result["content"], "### 纪要\n使用 ComfyUI")
        self.assertNotIn("chain of thought", result["content"])
        self.assertEqual(len(seen_bodies), 2)
        self.assertNotIn("enable_thinking", seen_bodies[1])
        self.assertIn("ComfyUI", seen_bodies[1]["messages"][0]["content"])
        self.assertIs(seen_kwargs[0].get("trust_env"), False)
        self.assertEqual(seen_kwargs[0].get("headers"), {})

        # Glossary change invalidates summary cache key.
        svc2 = SummaryService(
            base_url="http://localhost:11434/v1",
            model="qwen3:8b",
            api_key="",
            glossary="OtherTerm",
        )
        self.assertNotEqual(
            summary_cache_key(b"same", "minutes", svc),
            summary_cache_key(b"same", "minutes", svc2),
        )

    def test_v2_multi_mode_summary_storage_and_v1_compat(self):
        rec = self._write_record(
            "multi.jsonl", [{"seq": 1, "start": 1.0, "end": 2.0, "text": "hi"}]
        )
        # Legacy v1 file loads cleanly.
        summary_path = rec.with_suffix(".summary.json")
        summary_path.write_text(
            json.dumps({"mode": "minutes", "content": "旧纪要", "model": "old"}),
            encoding="utf-8",
        )
        self.assertEqual(load_summary(rec)["content"], "旧纪要")
        self.assertEqual(load_summary(rec, mode="minutes")["content"], "旧纪要")
        self.assertIsNone(load_summary(rec, mode="concise"))

        # Saving concise preserves existing minutes in v2 store.
        save_summary(rec, {"mode": "concise", "content": "极简摘要", "model": "new"})
        all_modes = load_summaries(rec)
        self.assertEqual(set(all_modes.keys()), {"minutes", "concise"})
        self.assertEqual(all_modes["minutes"]["content"], "旧纪要")
        self.assertEqual(all_modes["concise"]["content"], "极简摘要")

        # Non-OSError during serialization cleans up temp file.
        with self.assertRaises(TypeError):
            save_summary(rec, {"mode": "minutes", "content": object()})
        leftovers = list(self.dir.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_export_formats_tracks_and_timestamp_clamping(self):
        t0 = 1_760_000_000.0
        transcript = {
            "meta": {"t": t0, "source": "system"},
            "entries": [
                # Short cue (< 0.5s) bumped to +0.5s, and overlapping cue clamped to next start.
                {
                    "seq": 1, "start": t0 + 1.0, "end": t0 + 1.1,
                    "text": "Short", "translation": "短句",
                },
                {
                    "seq": 2, "start": t0 + 2.0, "end": t0 + 5.0,
                    "text": "Overlap", "translation": "重叠",
                },
                {
                    "seq": 3, "start": t0 + 3.5, "end": t0 + 4.5,
                    "text": "Fallback only", "translation": "",
                },
            ],
        }
        summary = {"content": "总结内容", "model": "m", "mode": "minutes"}

        ext, srt = export_transcript(transcript, summary, format="srt", track="bilingual")
        self.assertEqual(ext, "srt")
        self.assertIn("1\n00:00:01,000 --> 00:00:01,500\n短句\nShort", srt)
        self.assertIn("2\n00:00:02,000 --> 00:00:03,500\n重叠\nOverlap", srt)
        self.assertIn("3\n00:00:03,500 --> 00:00:04,500\nFallback only", srt)

        ext, vtt = export_transcript(transcript, summary, format="vtt", track="translation")
        self.assertEqual(ext, "vtt")
        self.assertTrue(vtt.startswith("WEBVTT\n\n"))
        self.assertIn("00:00:01.000 --> 00:00:01.500\n短句", vtt)
        self.assertNotIn("Short", vtt)
        self.assertIn("Fallback only", vtt)  # translation falls back to original

        ext, txt = export_transcript(transcript, summary, format="txt", track="original")
        self.assertEqual(ext, "txt")
        self.assertIn("[00:01] Short", txt)
        self.assertNotIn("短句", txt)

        ext, md = export_transcript(transcript, summary, format="md", track="bilingual")
        self.assertEqual(ext, "md")
        self.assertIn("总结内容", md)
        self.assertIn("**Short**", md)

    def test_record_manager_events_cache_hit_cancel_http_and_error_scrubbing(self):
        cfg = AppConfig()
        cfg.translate.base_url = "https://api.example.invalid/v1"
        cfg.translate.api_key = "test-top-secret"
        cfg.translate.model = "test-model"
        events = []
        mgr = RecordManager(
            cfg,
            InlineLoop(),
            records_directory=self.dir,
            config_provider=lambda: cfg,
            notify=lambda name, payload: events.append((name, payload)),
        )
        self._write_record("r1.jsonl", [
            {"seq": 1, "start": 100.0, "end": 102.0, "text": "Hello", "translation": "你好"},
        ], session_t=100.0)

        # 1) Completion event includes "summary", cache hit returns "summary" + cached=True.
        class OkClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None):
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": "纪要正文"}, "finish_reason": "stop"}]
                    },
                    request=httpx.Request("POST", url),
                )

        with patch("livetrans.record.summary.httpx.Client", OkClient):
            mgr.summarize_record("r1.jsonl", mode="minutes")
            wait_until(lambda: mgr.summary_status("r1.jsonl", mode="minutes")["status"] == "done")

        done_events = [p for n, p in events if n == "record.summary" and p["status"] == "done"]
        self.assertEqual(len(done_events), 1)
        self.assertEqual(done_events[0]["summary"]["content"], "纪要正文")

        cached = mgr.summarize_record("r1.jsonl", mode="minutes")
        self.assertEqual(cached["status"], "done")
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["summary"]["content"], "纪要正文")

        detail = mgr.get_record("r1.jsonl")
        self.assertIn("minutes", detail["summaries"])
        self.assertEqual(detail["summary"]["content"], "纪要正文")

        # 2) Cancel truly closes the in-flight HTTP client and aborts the call!
        client_entered = threading.Event()
        client_closed = threading.Event()

        class BlockingClient:
            def __init__(self, **_kw):
                self._aborted = threading.Event()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None):
                client_entered.set()
                self._aborted.wait(5)
                raise httpx.ReadError("client closed")

            def close(self):
                client_closed.set()
                self._aborted.set()

        with patch("livetrans.record.summary.httpx.Client", BlockingClient):
            mgr.summarize_record("r1.jsonl", mode="concise")
            self.assertTrue(client_entered.wait(2.0))
            res = mgr.summary_cancel("r1.jsonl", mode="concise")
            self.assertEqual(res["status"], "cancelled")
            self.assertTrue(client_closed.wait(2.0))

        # 3) Cancel race while queued: cancelled job must never transition to running.
        # Acquire all slots to hold the next job in "queued".
        for _ in range(4):
            mgr._job_slots.acquire()
        try:
            mgr.summarize_record("r1.jsonl", mode="concise", force=True)
            mgr.summary_cancel("r1.jsonl", mode="concise")
            job = mgr._jobs[("r1.jsonl", "concise")]
            self.assertEqual(job.status, "cancelled")
        finally:
            for _ in range(4):
                mgr._job_slots.release()
        # Give thread a beat to run _run_summary and confirm it stayed cancelled.
        time.sleep(0.05)
        self.assertEqual(mgr._jobs[("r1.jsonl", "concise")].status, "cancelled")

        # 4) HTTP error scrubbing & stale error invalidation when settings change.
        class AuthFailClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None):
                raise make_http_status_error(
                    401, "https://example-user:example-password@example.invalid/v1/chat/completions"
                )

        with patch("livetrans.record.summary.httpx.Client", AuthFailClient):
            mgr.summarize_record("r1.jsonl", mode="concise", force=True)
            wait_until(lambda: mgr.summary_status("r1.jsonl", mode="concise")["status"] == "error")
        err_status = mgr.summary_status("r1.jsonl", mode="concise")
        self.assertIn("鉴权失败", err_status["error"])
        self.assertNotIn("example-password", err_status["error"])
        self.assertNotIn("example.invalid", err_status["error"])

        # Changing model invalidates stale error status back to idle.
        cfg.translate.model = "fixed-model"
        self.assertEqual(mgr.summary_status("r1.jsonl", mode="concise")["status"], "idle")

        # 5) TOCTOU-safe list_records: vanishing file during stat() does not crash.
        ghost = self.dir / "vanished.jsonl"
        ghost.write_text('{"type": "session", "t": 200.0}\n', encoding="utf-8")
        real_stat = Path.stat

        def flaky_stat(path_self, *args, **kwargs):
            if path_self.name == "vanished.jsonl":
                raise FileNotFoundError("gone")
            return real_stat(path_self, *args, **kwargs)

        with patch.object(Path, "stat", flaky_stat):
            listed = mgr.list_records()
        self.assertEqual([r["name"] for r in listed], ["r1.jsonl"])

        # 6) Export via RecordManager supports srt/vtt/txt/md.
        srt_export = mgr.export_record("r1.jsonl", format="srt", track="bilingual")
        self.assertEqual(srt_export["filename"], "r1.srt")
        self.assertEqual(srt_export["format"], "srt")
        self.assertIn("你好\nHello", srt_export["content"])

    def test_record_manager_emits_running_before_done_and_delete_prunes_jobs(self):
        cfg = AppConfig()
        cfg.translate.base_url = "https://api.example.invalid/v1"
        cfg.translate.api_key = "test-key"
        cfg.translate.model = "test-model"
        statuses: list[tuple[str, str]] = []
        mgr = RecordManager(
            cfg,
            InlineLoop(),
            records_directory=self.dir,
            config_provider=lambda: cfg,
            notify=lambda name, payload: (
                statuses.append((payload["mode"], payload["status"]))
                if name == "record.summary"
                else None
            ),
        )
        self._write_record("seq.jsonl", [
            {"seq": 1, "start": 10.0, "end": 12.0, "text": "Hello", "translation": "你好"},
        ], session_t=10.0)

        class OkClient:
            def __init__(self, **_kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None):
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": "纪要"}, "finish_reason": "stop"}]},
                    request=httpx.Request("POST", url),
                )

        with patch("livetrans.record.summary.httpx.Client", OkClient):
            mgr.summarize_record("seq.jsonl", mode="minutes")
            wait_until(lambda: mgr.summary_status("seq.jsonl", mode="minutes")["status"] == "done")
            mgr.summarize_record("seq.jsonl", mode="concise")
            wait_until(lambda: mgr.summary_status("seq.jsonl", mode="concise")["status"] == "done")

        self.assertEqual(
            statuses,
            [("minutes", "running"), ("minutes", "done"),
             ("concise", "running"), ("concise", "done")],
        )
        self.assertIn(("seq.jsonl", "minutes"), mgr._jobs)
        self.assertIn(("seq.jsonl", "concise"), mgr._jobs)

        mgr.delete_record("seq.jsonl")
        self.assertFalse(any(rid == "seq.jsonl" for rid, _ in mgr._jobs))


class ControllerSubtitlesRuntimeModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.loop = Loop()
        self.runtime = FakeRuntime()
        self.events = []
        self.changes = 0
        self.c = AppController(
            AppConfig(),
            self.path,
            self.runtime,
            loop=self.loop,
            on_change=self._on_change,
            on_event=lambda name, payload: self.events.append((name, payload)),
        )

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def _on_change(self):
        self.changes += 1

    def _pump(self):
        while self.loop.process_pending(0.05):
            pass

    def test_snapshot_includes_notice_and_dismiss(self):
        self.assertEqual(self.c.snapshot()["notice"], "")
        self.c._message("保存成功")
        self.assertEqual(self.c.snapshot()["notice"], "保存成功")
        self.assertFalse(self.c.snapshot()["noticeIsError"])
        self.c.dismissNotice()
        self.assertEqual(self.c.snapshot()["notice"], "")

    def test_toggle_translation_and_record_sync_validate_and_rollback(self):
        # Quick toggle updates both _saved and _draft without dirtying settings.
        self.assertFalse(self.c.settings.dirty)
        self.c.toggleTranslation()
        self.assertFalse(self.c.cfg.translate.enabled)
        self.assertFalse(self.c.settings.dirty)

        # Invalid translation config blocks re-enabling with an error notice.
        self.c.cfg.translate.base_url = "not-a-url"
        self.c.toggleTranslation()
        self.assertFalse(self.c.cfg.translate.enabled)
        self.assertTrue(self.c.noticeIsError)
        self.assertIn("翻译配置", self.c.snapshot()["notice"])

        # Valid config re-enables cleanly.
        self.c.cfg.translate.base_url = "http://localhost:11434/v1"
        self.c.toggleTranslation()
        self.assertTrue(self.c.cfg.translate.enabled)
        self.assertFalse(self.c.settings.dirty)

        # Save OSError on toggleRecord restores persisted snapshot and rolls back on discard.
        with patch.object(AppConfig, "save", side_effect=PermissionError):
            self.c.toggleRecord()
        self.assertTrue(self.c.cfg.record.enabled)
        self.assertTrue(self.c.settings.dirty)
        self.assertTrue(self.c.noticeIsError)
        self.c.discardSettings()
        self.assertFalse(self.c.cfg.record.enabled)
        self.assertFalse(self.c.settings.dirty)

        # Busy guard prevents toggling while starting.
        self.c.start()
        self.assertTrue(self.c.busy)
        self.c.toggleRecord()
        self.assertFalse(self.c.cfg.record.enabled)

    def test_vad_settings_apply_triggers_hot_reconfigure_not_restart(self):
        self.c.start()
        self.runtime.send("started", device="dev", paused=False)
        self._pump()
        self.assertEqual(len(self.runtime.starts), 1)

        self.c.settings.setValue("vad_silence_ms", 550)
        self.c.settings.setValue("asr.live_draft", False)
        self.c.applySettings()
        self.assertEqual(len(self.runtime.starts), 1)  # NO session restart!
        self.assertEqual(len(self.runtime.reconfigured), 1)
        self.assertEqual(self.runtime.reconfigured[-1]["vad_silence_ms"], 550)
        self.assertFalse(self.runtime.reconfigured[-1]["asr"]["live_draft"])

    def test_subtitle_history_limit_and_clear(self):
        # Default buffer keeps only limit=3.
        default_buf = SubtitleBuffer(3)
        for i in range(1, 10):
            default_buf.add(i, f"s{i}", "en")
        self.assertEqual(len(default_buf.rows()), 3)

        # Controller buffer keeps history_limit=50.
        for i in range(1, 60):
            self.c.subtitles.add(i, f"s{i}", "en")
        self.assertEqual(len(self.c.subtitles.rows()), 50)
        self.assertEqual(self.c.subtitles.rows()[0]["id"], 10)
        self.c.clearSubtitles()
        self.assertEqual(self.c.subtitles.rows(), [])

    def test_audio_level_event_does_not_broadcast_state_and_resets_on_pause_stop(self):
        self.c.start()
        self.runtime.send("started", device="dev", paused=False)
        self._pump()
        changes_before = self.changes
        self.runtime.send("level", rms_db=-18.5, vad_prob=0.9, in_speech=True)
        self._pump()
        self.assertEqual(self.changes, changes_before)  # no state spam!
        level_events = [p for n, p in self.events if n == "audioLevel"]
        self.assertEqual(level_events[-1], {"rms_db": -18.5, "vad_prob": 0.9, "in_speech": True})

        self.c.togglePause()
        level_events = [p for n, p in self.events if n == "audioLevel"]
        self.assertEqual(level_events[-1], {"rms_db": -60.0, "vad_prob": 0.0, "in_speech": False})

        # Level events while paused are ignored.
        count_while_paused = len(level_events)
        self.runtime.send("level", rms_db=-10.0, vad_prob=0.9, in_speech=True)
        self._pump()
        self.assertEqual(len([p for n, p in self.events if n == "audioLevel"]), count_while_paused)

        self.c.stop()
        level_events = [p for n, p in self.events if n == "audioLevel"]
        self.assertEqual(level_events[-1], {"rms_db": -60.0, "vad_prob": 0.0, "in_speech": False})

    def test_classified_translate_error_status_detail(self):
        self.c.start()
        self.runtime.send("started", device="dev", paused=False)
        self._pump()
        for code, hint in (
            ("TranslateAuthError", "API Key"),
            ("TranslateModelNotFound", "模型"),
            ("TranslateRateLimit", "限流"),
            ("TranslateTimeout", "超时"),
            ("TranslateUnreachable", "无法连接"),
        ):
            self.runtime.send("stage", stage="translate", status="error", error=code)
            self._pump()
            self.assertIn(hint, self.c.statusDetail)

    def test_runtime_failed_start_removes_empty_recorder_file(self):
        rec_dir = Path(self.tmp.name) / "records"
        recorder = Recorder(rec_dir)
        events = []

        class FailingSession:
            def __init__(self, cfg, emit, cancel, *, ids, recorder):
                self._recorder = recorder

            def start(self, paused=False):
                self._recorder.open({"source": "system"})
                raise RuntimeError("boom")

            def stop(self):
                return True

        rt = RuntimeCoordinator(FailingSession, recorder, on_event=lambda g, e: events.append(e))
        try:
            rt.start(AppConfig())
            wait_until(lambda: any(e["kind"] == "failed" for e in events))
        finally:
            rt.close()
        self.assertFalse(recorder.active)
        self.assertIsNone(recorder.path)
        self.assertEqual(list(rec_dir.glob("*.jsonl")), [])

    def test_runtime_reconfigure_error_closes_recorder(self):
        rec_dir = Path(self.tmp.name) / "records_reconfig"
        recorder = Recorder(rec_dir)
        events = []

        class FailingReconfigSession:
            def __init__(self, cfg, emit, cancel, *, ids, recorder):
                self._emit = emit
                self._recorder = recorder

            def start(self, paused=False):
                self._recorder.open({"source": "system"})
                self._emit({"kind": "started", "device": "dev", "model": "m", "paused": paused})

            def reconfigure(self, cfg):
                raise RuntimeError("reconfigure boom")

            def stop(self):
                return True

        rt = RuntimeCoordinator(
            FailingReconfigSession, recorder, on_event=lambda g, e: events.append(e)
        )
        try:
            rt.start(AppConfig())
            wait_until(lambda: any(e["kind"] == "started" for e in events))
            self.assertTrue(recorder.active)
            rt.reconfigure(AppConfig())
            wait_until(lambda: any(e["kind"] == "failed" for e in events))
        finally:
            rt.close()
        self.assertFalse(recorder.active)
        self.assertIsNone(recorder.path)

    def test_model_manager_forwards_device_and_aborts_when_closed_during_start(self):
        seen_headers: list[dict] = []

        class DeviceWorker:
            def __init__(self, _runtime):
                pass

            def start(self):
                pass

            def request(self, header, timeout=None, on_progress=None):
                seen_headers.append(dict(header))
                if header["op"] in ("download", "delete"):
                    return {"type": "ok"}
                return {
                    "type": "models",
                    "dir": "/models",
                    "writable": True,
                    "recommended": "sensevoice-small" if header.get("device") == "cpu" else "small",
                    "auto": "",
                    "installed": [],
                }

            def stop(self):
                pass

            def kill(self):
                pass

        loop = Loop()
        mgr = ModelManager(loop, worker_factory=DeviceWorker)
        mgr.refresh("", language="auto", device="cpu")
        wait_until(lambda: (loop.process_pending(0.01), not mgr.busy)[1])
        self.assertEqual(seen_headers[-1]["device"], "cpu")
        self.assertEqual(mgr.recommended, "sensevoice-small")

        # Follow-up listing after download preserves device="cpu".
        mgr.download("", "small")
        wait_until(lambda: (loop.process_pending(0.01), not mgr.busy)[1])
        self.assertEqual(seen_headers[-1]["op"], "models")
        self.assertEqual(seen_headers[-1]["device"], "cpu")

        # Closing while worker.start() is running skips worker.request() and still stops worker.
        start_entered = threading.Event()
        start_release = threading.Event()
        requested = threading.Event()
        stopped = threading.Event()

        class SlowStartWorker:
            def __init__(self, _runtime):
                pass

            def start(self):
                start_entered.set()
                start_release.wait(3)

            def request(self, _req, timeout=None, on_progress=None):
                requested.set()
                return {}

            def kill(self):
                start_release.set()

            def stop(self):
                stopped.set()

        mgr2 = ModelManager(Loop(), worker_factory=SlowStartWorker)
        mgr2.refresh("")
        self.assertTrue(start_entered.wait(2.0))
        mgr2.close()
        self.assertTrue(stopped.wait(2.0))
        self.assertFalse(requested.is_set())

    def test_model_manager_close_kills_worker_in_loading_and_deleting_states(self):
        def check(action: str):
            entered = threading.Event()
            release = threading.Event()
            killed = threading.Event()

            class SlowWorker:
                def __init__(self, _runtime):
                    pass

                def start(self):
                    pass

                def request(self, _req, timeout=None, on_progress=None):
                    entered.set()
                    release.wait(5)
                    return {"dir": "", "installed": [], "recommended": "", "auto": ""}

                def kill(self):
                    killed.set()
                    release.set()

                def stop(self):
                    pass

            loop = Loop()
            mgr = ModelManager(loop, worker_factory=SlowWorker)
            if action == "loading":
                mgr.refresh("")
            else:
                mgr.remove("", "small")
            self.assertTrue(entered.wait(2.0))
            self.assertEqual(mgr.state, action)
            mgr.close()
            self.assertTrue(killed.is_set())

        for action in ("loading", "deleting"):
            with self.subTest(action=action):
                check(action)

    def test_preview_pipeline_emits_live_events_and_reconfigures(self):
        events = []
        cancel = threading.Event()
        cfg = AppConfig()
        pipeline = PreviewPipeline(cfg, events.append, cancel)
        with patch("livetrans.app.preview._DRAFT_STEP_S", 0.01), patch(
            "livetrans.app.preview._PARTIAL_STEP_S", 0.01
        ), patch("livetrans.app.preview._IDLE_STEP_S", 0.01):
            pipeline.start()
            wait_until(lambda: any(e["kind"] == "translation" for e in events))
            cfg2 = AppConfig()
            cfg2.translate.enabled = False
            pipeline.reconfigure(cfg2)
            pipeline.stop()
        kinds = {e["kind"] for e in events}
        expected = {"started", "level", "draft", "entry", "translation_partial", "translation"}
        self.assertTrue(expected <= kinds)
        self.assertIn({"kind": "stage", "stage": "translate", "status": "off"}, events)


class ServerV04Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        self.loop = Loop()
        self.runtime = FakeRuntime()
        self.writer = io.StringIO()
        self._read_fd, self._write_fd = os.pipe()
        self._reader = os.fdopen(self._read_fd, "rb")

        def factory(on_change, on_event):
            return AppController(
                AppConfig(),
                self.path,
                self.runtime,
                loop=self.loop,
                on_change=on_change,
                on_event=on_event,
            )

        self.server = Server(self.loop, factory, self._reader, self.writer)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    def tearDown(self):
        if self._write_fd is not None:
            os.close(self._write_fd)
            self._write_fd = None
        self.thread.join(5)
        self._reader.close()
        self.tmp.cleanup()

    def request(self, req_id, method, params=None):
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        os.write(self._write_fd, (json.dumps(msg) + "\n").encode("utf-8"))

    def messages(self):
        return [json.loads(line) for line in self.writer.getvalue().splitlines() if line.strip()]

    def wait_for(self, predicate, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msgs = self.messages()
            if predicate(msgs):
                return msgs
            time.sleep(0.01)
        raise AssertionError(f"timed out; got {self.writer.getvalue()!r}")

    def test_async_translate_probe_does_not_block_loop_and_new_app_methods(self):
        probe_entered = threading.Event()
        probe_release = threading.Event()

        def slow_probe(base_url=None, api_key=None, model=None, target_language=None):
            probe_entered.set()
            probe_release.wait(5)
            return {
                "ok": True,
                "latency_ms": 42,
                "sample": "你好",
                "error_kind": "",
                "message": "连接正常（42 ms）",
            }

        self.server.controller.testTranslation = slow_probe
        self.server.controller.listTranslateModels = lambda base_url=None, api_key=None: {
            "ok": True,
            "models": ["m1", "m2"],
            "latency_ms": 12,
            "message": "获取到 2 个模型",
        }

        # Start slow async probe, then verify app.snapshot answers immediately while blocked!
        self.request(1, "translate.test", {})
        self.assertTrue(probe_entered.wait(2.0))
        self.request(2, "app.snapshot")
        msgs = self.wait_for(lambda m: any(x.get("id") == 2 for x in m))
        # Snapshot responded while translate.test is still blocked.
        self.assertFalse(any(x.get("id") == 1 for x in msgs))

        probe_release.set()
        msgs = self.wait_for(lambda m: any(x.get("id") == 1 for x in m))
        [probe_resp] = [m for m in msgs if m.get("id") == 1]
        self.assertTrue(probe_resp["result"]["ok"])
        self.assertEqual(probe_resp["result"]["sample"], "你好")

        self.request(3, "translate.models", {})
        self.request(4, "app.showControlCenter")
        self.server.controller.subtitles.add(1, "hi", "en")
        self.request(5, "app.clearSubtitles")
        msgs = self.wait_for(
            lambda m: any(x.get("id") == 3 for x in m)
            and any(x.get("id") == 4 for x in m)
            and any(x.get("id") == 5 for x in m)
        )
        [models_resp] = [m for m in msgs if m.get("id") == 3]
        self.assertEqual(models_resp["result"]["models"], ["m1", "m2"])
        self.assertTrue(any(
            m.get("method") == "event" and m["params"]["name"] == "showRequested" for m in msgs
        ))
        self.assertEqual(self.server.controller.subtitles.rows(), [])

    def test_records_delete_user_error_returns_clean_message(self):
        rec_dir = Path(self.tmp.name) / "records"
        rec_dir.mkdir()
        active_file = rec_dir / "active.jsonl"
        active_file.write_text('{"type": "session", "t": 1.0}\n', encoding="utf-8")
        self.server.controller.records._dir = rec_dir
        self.server.controller.records._get_current_record_path = lambda: active_file
        self.request(10, "records.delete", {"name": "active.jsonl"})
        msgs = self.wait_for(lambda m: any(x.get("id") == 10 for x in m))
        [resp] = [m for m in msgs if m.get("id") == 10]
        self.assertEqual(resp["error"]["message"], "当前正在写入该记录文件，无法删除")

    def test_app_copy_text_dispatches_via_server_and_linux_fallback(self):
        with patch("livetrans.app.controller.system.copy_to_clipboard", return_value=True) as spy:
            self.request(11, "app.copyText", {"text": "实时字幕内容"})
            msgs = self.wait_for(lambda m: any(x.get("id") == 11 for x in m))
        [resp] = [m for m in msgs if m.get("id") == 11]
        self.assertEqual(resp["result"], {"ok": True})
        spy.assert_called_once_with("实时字幕内容")

        # Linux clipboard helper falls back across wl-copy -> xclip -> xsel cleanly.
        tried: list[list[str]] = []

        def fake_which(name):
            return f"/usr/bin/{name}" if name in ("wl-copy", "xclip") else None

        def fake_run(cmd, **_kw):
            tried.append(cmd)
            if cmd[0].endswith("wl-copy"):
                raise OSError("no wayland")
            return None

        with patch("livetrans.app.system.sys.platform", "linux"), \
                patch("livetrans.app.system.shutil.which", side_effect=fake_which), \
                patch("livetrans.app.system.subprocess.run", side_effect=fake_run):
            self.assertTrue(app_system.copy_to_clipboard("hello"))
        self.assertEqual(
            tried,
            [["/usr/bin/wl-copy"], ["/usr/bin/xclip", "-selection", "clipboard"]],
        )

    def test_send_handles_broken_pipe_cleanly(self):
        class BrokenWriter:
            def write(self, _s):
                raise BrokenPipeError("pipe closed")

            def flush(self):
                pass

        self.server._writer = BrokenWriter()
        # Must not raise and should initiate clean loop shutdown.
        self.server._send({"jsonrpc": "2.0", "method": "ping"})
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def test_setup_logging_uses_rotating_file_handler(self):
        with tempfile.TemporaryDirectory() as td, patch(
            "livetrans.app.server.config_dir", return_value=Path(td)
        ), patch("livetrans.app.server.logging.basicConfig") as mock_basic:
            setup_logging()
            handlers = mock_basic.call_args.kwargs["handlers"]
            rotating = [h for h in handlers if isinstance(h, RotatingFileHandler)]
            self.assertEqual(len(rotating), 1)
            self.assertEqual(rotating[0].maxBytes, 5 * 1024 * 1024)
            self.assertEqual(rotating[0].backupCount, 2)
            for h in rotating:
                h.close()


if __name__ == "__main__":
    unittest.main()
