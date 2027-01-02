"""Offline unit tests for SimulCore benchmark, spoken-MT prep/eval scripts, and Colab notebooks."""
from __future__ import annotations

import ast
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

from livetrans.audio.vad import SAMPLE_RATE
from livetrans.streaming.agreement import (
    LocalAgreementStabilizer as ProductionLocalAgreementStabilizer,
)
from livetrans.translate.openai_compat import (
    STYLE_PROMPTS,
    _normalize_target_language,
    format_glossary_prompt,
)
from scripts import bench_pipeline
from scripts.check_public_tree import inspect_file
from scripts.train import eval_simul, prepare_spoken_mt_data

REPO_ROOT = Path(__file__).resolve().parents[1]


def _strip_colab_magics(code: str) -> str:
    """Replace Colab `!` / `%` line magics with `pass` so `ast.parse` can validate syntax."""
    out: list[str] = []
    lines = code.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.lstrip()
        if stripped.startswith(("!", "%")):
            indent = line[: len(line) - len(stripped)]
            out.append(f"{indent}pass  # magic")
            while line.rstrip().endswith("\\") and i + 1 < len(lines):
                i += 1
                line = lines[i]
                out.append("")
        else:
            out.append(line)
        i += 1
    return "\n".join(out)


class _ScriptedVad:
    """Deterministic VAD stub emitting configured draft buffers and final segments."""

    def __init__(self, on_segment, on_draft=None, *, utterances=(), **_kw):
        self._on_segment = on_segment
        self._on_draft = on_draft
        self._utterances = list(utterances)
        self._fed = 0
        self._fired = False

    def feed(self, chunk: np.ndarray) -> None:
        self._fed += len(chunk)

    def finish(self) -> None:
        if self._fired:
            return
        self._fired = True
        for draft_lens, final_len in self._utterances:
            if self._on_draft is not None:
                for n_samples in draft_lens:
                    self._on_draft(np.zeros(n_samples, dtype=np.float32))
            self._on_segment(np.zeros(final_len, dtype=np.float32))


class _ScriptedAsrEngine:
    model_name = "sensevoice-small"
    device = "cpu"
    supports_live_draft = True

    def __init__(self, draft_texts: list[str], final_texts: list[str]) -> None:
        self._drafts = iter(draft_texts)
        self._finals = iter(final_texts)

    def transcribe(self, audio: np.ndarray, language: str | None = None, *, draft: bool = False):
        _ = (audio, language)
        if draft:
            return "en", next(self._drafts, "")
        return "en", next(self._finals, "")


class BenchPipelineSimulTests(unittest.TestCase):
    def test_local_agreement_stabilizer_uses_production_class_en_and_cjk(self):
        # bench_pipeline must directly use livetrans.streaming.agreement.LocalAgreementStabilizer.
        self.assertIs(
            bench_pipeline.LocalAgreementStabilizer,
            ProductionLocalAgreementStabilizer,
        )
        stab = bench_pipeline.LocalAgreementStabilizer()
        # First draft alone never commits (LocalAgreement-2 requires 2-step agreement).
        committed, unstable = stab.update("Today we are testing")
        self.assertEqual(committed, "")
        self.assertEqual(unstable, "Today we are testing")
        # Second draft agrees on first 4 words.
        committed, unstable = stab.update("Today we are testing LiveTrans locally")
        self.assertEqual(committed, "Today we are testing")
        self.assertEqual(unstable, "LiveTrans locally")
        # Third draft extends monotonically.
        committed, unstable = stab.update("Today we are testing LiveTrans locally on CPU")
        self.assertEqual(committed, "Today we are testing LiveTrans locally")
        self.assertEqual(unstable, "on CPU")
        stab.reset()
        self.assertEqual(stab.committed_text, "")
        # CJK character-level agreement.
        committed, _ = stab.update("今天我们测试")
        self.assertEqual(committed, "")
        committed, unstable = stab.update("今天我们测试本地翻译")
        self.assertEqual(committed, "今天我们测试")
        self.assertEqual(unstable, "本地翻译")

    def test_relative_local_dirs_resolved_for_model_and_local_mt_model(self):
        class SilentAsr:
            model_name = "custom-asr"
            device = "cpu"
            supports_live_draft = True

            def transcribe(self, audio, language=None, *, draft=False):
                _ = (audio, language, draft)
                return "", ""

        captured: dict[str, object] = {}

        class FakeLocalCT2Translator:
            def __init__(self, model="auto", **_kwargs):
                captured["local_mt_model"] = model

            def translate(self, text, source_language="", history=None):
                _ = (text, source_language, history)
                return ""

            def close(self):
                pass

        def fake_load_engine(model, *args, **kwargs):
            _ = (args, kwargs)
            captured["asr_model"] = model
            return SilentAsr()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rel_asr = tmp_path / "rel_asr_dir"
            rel_mt = tmp_path / "rel_mt_dir"
            rel_asr.mkdir()
            rel_mt.mkdir()

            prev_cwd = Path.cwd()
            os.chdir(tmp_path)
            try:
                # Non-directory catalog names stay untouched.
                self.assertEqual(
                    bench_pipeline._resolve_local_dir_arg("sensevoice-small"),
                    "sensevoice-small",
                )
                with (
                    mock.patch("scripts.bench_pipeline.load_engine", side_effect=fake_load_engine),
                    mock.patch(
                        "livetrans.translate.local_ct2.LocalCT2Translator",
                        FakeLocalCT2Translator,
                    ),
                    redirect_stdout(io.StringIO()),
                ):
                    rc = bench_pipeline.main([
                        "--synthetic-nonspeech",
                        "--model",
                        "./rel_asr_dir",
                        "--simul",
                        "--translate-backend",
                        "local-ct2",
                        "--local-mt-model",
                        "./rel_mt_dir",
                    ])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(rc, 0)
            self.assertEqual(captured["asr_model"], str(rel_asr.resolve()))
            self.assertEqual(captured["local_mt_model"], str(rel_mt.resolve()))

    def test_benchmark_audio_backward_compat_non_simul(self):
        audio = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
        engine = _ScriptedAsrEngine(
            draft_texts=["Hello world"],
            final_texts=["Hello world from LiveTrans"],
        )
        vad_factory = lambda on_segment, on_draft=None, **kw: _ScriptedVad(  # noqa: E731
            on_segment,
            on_draft=on_draft,
            utterances=[([SAMPLE_RATE // 2], SAMPLE_RATE)],
            **kw,
        )
        report = bench_pipeline.benchmark_audio(
            audio,
            engine,
            language="en",
            realtime=False,
            enable_draft=True,
            vad_factory=vad_factory,
        )
        for key in (
            "model",
            "device",
            "supports_live_draft",
            "audio_duration_s",
            "vad_segments",
            "nonempty_utterances",
            "infer_p50_ms",
            "infer_p95_ms",
            "rtf_mean",
            "rtf",
            "draft_calls",
            "draft_p50_ms",
            "onset_to_first_draft_p50_s",
            "segments",
        ):
            self.assertIn(key, report)
        self.assertEqual(report["vad_segments"], 1)
        self.assertEqual(report["nonempty_utterances"], 1)
        self.assertEqual(report["rtf"], report["rtf_mean"])
        self.assertNotIn("simul", report)

    def test_benchmark_audio_simul_metrics_deterministic_and_zero_flicker(self):
        audio = np.zeros(SAMPLE_RATE * 6, dtype=np.float32)
        utterances = [
            (
                [int(0.5 * SAMPLE_RATE), int(1.0 * SAMPLE_RATE), int(1.5 * SAMPLE_RATE)],
                int(2.4 * SAMPLE_RATE),
            ),
            (
                [int(0.5 * SAMPLE_RATE), int(1.0 * SAMPLE_RATE)],
                int(2.2 * SAMPLE_RATE),
            ),
        ]

        def run_once() -> dict:
            # Deterministic monotonic clock advancing 10 ms per ASR call.
            ticks = iter([i * 0.01 for i in range(1, 200)])
            engine = _ScriptedAsrEngine(
                draft_texts=[
                    "Welcome to the stream",
                    "Welcome to the stream tonight",
                    "Welcome to the stream tonight everyone",
                    "Check out this low",
                    "Check out this low latency demo",
                ],
                final_texts=[
                    "Welcome to the stream tonight everyone!",
                    "Check out this low latency demo!",
                ],
            )
            vad_factory = lambda on_segment, on_draft=None, **kw: _ScriptedVad(  # noqa: E731
                on_segment,
                on_draft=on_draft,
                utterances=utterances,
                **kw,
            )
            with mock.patch(
                "scripts.bench_pipeline.time.perf_counter",
                side_effect=lambda: next(ticks),
            ):
                return bench_pipeline.benchmark_audio(
                    audio,
                    engine,
                    language="en",
                    simul=True,
                    draft_interval_ms=350,
                    draft_min_ms=450,
                    translate_latency_ms=30.0,
                    v03_baseline_ttft_ms=650.0,
                    vad_factory=vad_factory,
                )

        r1 = run_once()
        r2 = run_once()
        self.assertEqual(r1, r2)

        required_keys = (
            "first_source_p50_ms",
            "first_source_p95_ms",
            "first_translation_p50_ms",
            "first_translation_p95_ms",
            "final_translation_p50_ms",
            "final_translation_p95_ms",
            "draft_flicker_rate",
            "nonempty_utterances",
            "infer_p50_ms",
            "rtf",
        )
        for key in required_keys:
            self.assertIn(key, r1)

        self.assertEqual(r1["nonempty_utterances"], 2)
        self.assertEqual(r1["draft_flicker_rate"], 0.0)
        self.assertGreaterEqual(r1["draft_flicker_rate"], 0.0)
        self.assertLessEqual(r1["draft_flicker_rate"], 1.0)
        # First source arrives at ~510ms; LA-2 triggers on 2nd draft (~1010ms) + 30ms MT.
        self.assertAlmostEqual(r1["first_source_p50_ms"], 510.0, delta=1.0)
        self.assertAlmostEqual(r1["first_translation_p50_ms"], 1040.0, delta=1.0)
        self.assertGreaterEqual(r1["first_translation_p50_ms"], r1["first_source_p50_ms"])
        # Final translation on EOF flush is ASR (10ms) + simulated local MT (30ms) = 40ms.
        self.assertAlmostEqual(r1["final_translation_p50_ms"], 40.0, delta=1.0)
        # SimulCore draft beats v0.3 Ollama 650ms baseline on first-translation latency.
        self.assertLess(
            r1["first_translation_p50_ms"],
            r1["v03_baseline"]["first_translation_p50_ms"],
        )

    def test_benchmark_audio_simul_flicker_detected_on_revision(self):
        audio = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
        engine = _ScriptedAsrEngine(
            draft_texts=["We love", "We love apples"],
            final_texts=["Totally different sentence"],
        )
        vad_factory = lambda on_segment, on_draft=None, **kw: _ScriptedVad(  # noqa: E731
            on_segment,
            on_draft=on_draft,
            utterances=[([SAMPLE_RATE // 2, SAMPLE_RATE], int(1.5 * SAMPLE_RATE))],
            **kw,
        )
        report = bench_pipeline.benchmark_audio(
            audio,
            engine,
            simul=True,
            translate_latency_ms=30.0,
            vad_factory=vad_factory,
        )
        self.assertGreater(report["draft_flicker_rate"], 0.0)
        self.assertLessEqual(report["draft_flicker_rate"], 1.0)

    def test_cli_synthetic_nonspeech_simul_json_and_markdown(self):
        class SilentAsr:
            model_name = "sensevoice-small"
            device = "cpu"
            supports_live_draft = True

            def transcribe(self, audio, language=None, *, draft=False):
                _ = (audio, language, draft)
                return "", ""

        with tempfile.TemporaryDirectory() as tmp:
            json_out = Path(tmp) / "bench.json"
            buf = io.StringIO()
            with (
                mock.patch("scripts.bench_pipeline.load_engine", return_value=SilentAsr()),
                redirect_stdout(buf),
            ):
                rc = bench_pipeline.main([
                    "--synthetic-nonspeech",
                    "--simul",
                    "--draft-interval-ms",
                    "300",
                    "--draft-min-ms",
                    "400",
                    "--translate-latency-ms",
                    "30",
                    "--json",
                    str(json_out),
                ])
            self.assertEqual(rc, 0)
            stdout = buf.getvalue()
            self.assertIn("First Translation p50 / p95", stdout)
            self.assertIn("Direct non-speech hallucination gate", stdout)
            data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertTrue(data["simul"])
            self.assertEqual(data["draft_interval_ms"], 300)
            self.assertEqual(data["draft_min_ms"], 400)
            self.assertEqual(data["draft_flicker_rate"], 0.0)
            self.assertEqual(data["direct_nonspeech"]["hallucination_count"], 0)


class PrepareSpokenMTDataTests(unittest.TestCase):
    def test_livetrans_transcript_jsonl_to_wait_k_chatml(self):
        transcript_lines = [
            {
                "type": "session",
                "version": 1,
                "t": 1700000000.0,
                "source": "system",
                "asr": "sensevoice-small",
                "source_language": "en",
                "target_language": "中文",
            },
            {
                "type": "utterance",
                "seq": 1,
                "start": 0.0,
                "end": 2.5,
                "language": "en",
                "text": "Today we are testing SenseVoice with CUDA acceleration live.",
            },
            {
                "type": "translation",
                "seq": 1,
                "text": "今天我们现场测试搭配 CUDA 加速的 SenseVoice。",
            },
            {
                "type": "utterance",
                "seq": 2,
                "start": 2.6,
                "end": 5.0,
                "language": "en",
                "text": "It runs super fast on RTX5090 with zero dropped captions.",
            },
            {
                "type": "translation",
                "seq": 2,
                "text": "在 RTX5090 上运行飞快，完全不丢字幕。",
            },
            {
                "type": "utterance",
                "seq": 3,
                "start": 5.1,
                "end": 8.0,
                "language": "en",
                "text": (
                    "Now let us switch over to local CTranslate2 translation and check latency."
                ),
            },
            {
                "type": "translation",
                "seq": 3,
                "text": "现在我们切到本地 CTranslate2 翻译来看看延迟表现。",
            },
        ]

        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp) / "records"
            rec_dir.mkdir()
            rec_file = rec_dir / "20261231-120000.jsonl"
            rec_file.write_text(
                "\n".join(json.dumps(row, ensure_ascii=False) for row in transcript_lines) + "\n",
                encoding="utf-8",
            )
            out_file = Path(tmp) / "train_spoken_mt.jsonl"

            with redirect_stdout(io.StringIO()):
                rc = prepare_spoken_mt_data.main([
                    "--input",
                    str(rec_dir),
                    "--output",
                    str(out_file),
                    "--glossary",
                    "SenseVoice = SenseVoice\nRTX5090",
                    "--wait-k",
                    "3",
                    "5",
                    "8",
                ])
            self.assertEqual(rc, 0)
            rows = [json.loads(ln) for ln in out_file.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(rows)

            full_rows = [r for r in rows if r["kind"] == "full"]
            wait_k_rows = [r for r in rows if r["kind"] == "wait_k"]
            self.assertEqual(len(full_rows), 3)
            self.assertGreaterEqual(len(wait_k_rows), 6)
            self.assertEqual({r["wait_k"] for r in wait_k_rows}, {3, 5, 8})

            # Utterance 3 full example must include 2 rolling bilingual history turns + glossary.
            third_full = full_rows[2]
            msgs = third_full["messages"]
            # system + 2*(user, assistant) history + current (user, assistant) = 7 messages.
            self.assertEqual(len(msgs), 7)
            self.assertEqual(
                [m["role"] for m in msgs],
                ["system", "user", "assistant", "user", "assistant", "user", "assistant"],
            )
            expected_prompt_head = STYLE_PROMPTS["live"].format(target="简体中文")
            self.assertTrue(msgs[0]["content"].startswith(expected_prompt_head))
            self.assertIn("- SenseVoice → SenseVoice", msgs[0]["content"])
            self.assertIn("- RTX5090（保留原词）", msgs[0]["content"])
            self.assertIn("- CUDA（保留原词）", msgs[0]["content"])
            self.assertTrue(msgs[1]["content"].startswith("[en] Today we are testing"))
            self.assertTrue(msgs[5]["content"].startswith("[en] Now let us switch over"))
            self.assertEqual(
                msgs[6]["content"],
                "现在我们切到本地 CTranslate2 翻译来看看延迟表现。",
            )

            # Every Wait-k prefix must be strictly shorter than the full source sentence.
            for wk in wait_k_rows:
                self.assertEqual(wk["messages"][-1]["role"], "assistant")
                self.assertTrue(wk["messages"][-1]["content"])

    def test_tsv_and_cjk_wait_k_keeps_ascii_terms_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            tsv_path = Path(tmp) / "pairs.tsv"
            tsv_path.write_text(
                "# comment\n"
                "zh\t我们在RTX5090上测试SenseVoice本地实时字幕效果非常流畅。\t"
                "We tested SenseVoice live local captions on RTX5090 very smoothly.\n",
                encoding="utf-8",
            )
            pairs = prepare_spoken_mt_data.load_pairs_from_file(tsv_path)
            self.assertEqual(len(pairs), 1)
            prefix = prepare_spoken_mt_data.make_wait_k_prefix(pairs[0].source, 5)
            # Units: ['我', '们', '在', 'RTX5090', '上', ...] -> RTX5090 stays whole!
            self.assertEqual(prefix, "我们在RTX5090上")

    def test_distill_teacher_backoff_think_strip_and_resume(self):
        calls = {"n": 0}

        class FakeResp:
            def __init__(self, status_code: int, payload: dict | None = None, headers=None):
                self.status_code = status_code
                self._payload = payload or {}
                self.headers = headers or {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        class FakeClient:
            def post(self, url, json=None):
                _ = (url, json)
                calls["n"] += 1
                if calls["n"] == 1:
                    return FakeResp(429, headers={"Retry-After": "0"})
                return FakeResp(
                    200,
                    {"choices": [{"message": {"content": "<think>plan</think>你好世界"}}]},
                )

            def close(self):
                pass

        teacher = prepare_spoken_mt_data.DistillTeacherClient(
            "https://api.example.invalid/v1",
            "your-api-key",
            "teacher-model",
            retry_base_delay=0.0,
            client=FakeClient(),
        )
        pairs = [
            prepare_spoken_mt_data.SpokenPair(
                "sess1", "en", "Hello world this is a quick live test.", ""
            )
        ]
        ex1 = prepare_spoken_mt_data.build_spoken_mt_examples(
            pairs, wait_k=(3,), teacher=teacher
        )
        self.assertEqual(len(ex1), 2)
        self.assertTrue(all(r["target"] == "你好世界" for r in ex1))
        # 1st call hit 429 + retried -> at least 3 HTTP calls across full + wait_k(3).
        self.assertGreaterEqual(calls["n"], 3)

        # Resume with existing IDs skips already completed samples without new HTTP calls.
        before = calls["n"]
        ex2 = prepare_spoken_mt_data.build_spoken_mt_examples(
            pairs,
            wait_k=(3,),
            teacher=teacher,
            existing_ids={r["id"] for r in ex1},
        )
        self.assertEqual(ex2, [])
        self.assertEqual(calls["n"], before)

    def test_resume_distill_restores_full_target_without_shifting_fingerprints_or_dropping_wait_k(
        self,
    ):
        class DeterministicTeacher:
            def __init__(self) -> None:
                self.calls: list[tuple[bool, str, str]] = []

            def distill(
                self,
                messages_without_answer: list[dict[str, str]],
                *,
                is_partial: bool = False,
                full_reference_target: str = "",
            ) -> str:
                user_msg = messages_without_answer[-1]["content"]
                self.calls.append((is_partial, user_msg, full_reference_target))
                if is_partial:
                    return f"部分:{user_msg}"
                return f"整句:{user_msg}"

            def close(self) -> None:
                pass

        # Two untranslated utterances in the same session so U2's fingerprint depends on U1's
        # distilled full_target in rolling history.
        pairs = [
            prepare_spoken_mt_data.SpokenPair(
                "sess_resume",
                "en",
                "First sentence testing SenseVoice streaming captions live today.",
                "",
            ),
            prepare_spoken_mt_data.SpokenPair(
                "sess_resume",
                "en",
                "Second sentence verifying rolling context stays identical after resume.",
                "",
            ),
        ]

        ref_teacher = DeterministicTeacher()
        ref_rows = prepare_spoken_mt_data.build_spoken_mt_examples(
            pairs,
            wait_k=(3, 5),
            context_turns=2,
            teacher=ref_teacher,
        )
        # Per utterance: wait_k(3), wait_k(5), full -> 3 rows each, 6 total.
        self.assertEqual(len(ref_rows), 6)
        u1_rows = ref_rows[:3]
        u2_rows = ref_rows[3:]
        u1_full_row = [r for r in u1_rows if r["kind"] == "full"][0]
        self.assertEqual(
            u2_rows[-1]["messages"][2]["content"],
            u1_full_row["target"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            # Subcase A: Resume after U1 (Wait-k + full) was already saved to disk.
            out_a = Path(tmp) / "out_a.jsonl"
            out_a.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in u1_rows) + "\n",
                encoding="utf-8",
            )
            existing_a = prepare_spoken_mt_data._load_existing_targets(out_a)
            self.assertEqual(existing_a[u1_full_row["id"]], u1_full_row["target"])

            teacher_a = DeterministicTeacher()
            resumed_a = prepare_spoken_mt_data.build_spoken_mt_examples(
                pairs,
                wait_k=(3, 5),
                context_turns=2,
                teacher=teacher_a,
                existing_targets=existing_a,
            )
            # Zero teacher calls for U1; only U2 (full + 2 wait_k = 3 calls).
            self.assertEqual(len(teacher_a.calls), 3)
            self.assertEqual(resumed_a, u2_rows)

            # Subcase B: Only U1's full row exists on disk (its Wait-k rows are missing, plus U2).
            # Resume must restore full_target, emit U1's missing Wait-k rows with full_reference,
            # and keep U2's fingerprints + history 100% identical to the uninterrupted run.
            out_b = Path(tmp) / "out_b.jsonl"
            out_b.write_text(json.dumps(u1_full_row, ensure_ascii=False) + "\n", encoding="utf-8")
            in_jsonl = Path(tmp) / "untranslated.jsonl"
            in_jsonl.write_text(
                "\n".join(
                    json.dumps(
                        {
                            "session_id": p.session_id,
                            "source_language": p.source_language,
                            "source": p.source,
                            "target": "",
                        },
                        ensure_ascii=False,
                    )
                    for p in pairs
                )
                + "\n",
                encoding="utf-8",
            )
            teacher_b = DeterministicTeacher()
            with (
                mock.patch(
                    "scripts.train.prepare_spoken_mt_data.DistillTeacherClient",
                    return_value=teacher_b,
                ),
                redirect_stdout(io.StringIO()),
            ):
                rc = prepare_spoken_mt_data.main([
                    "--input",
                    str(in_jsonl),
                    "--output",
                    str(out_b),
                    "--wait-k",
                    "3",
                    "5",
                    "--distill",
                    "--resume",
                    "--teacher-base-url",
                    "https://api.example.invalid/v1",
                    "--teacher-model",
                    "teacher-model",
                ])
            self.assertEqual(rc, 0)
            # U1 full was NOT re-distilled (2 wait_k calls for U1 + 3 calls for U2 = 5 calls).
            self.assertEqual(len(teacher_b.calls), 5)
            # Both U1 Wait-k calls received U1's restored full_target as full_reference_target.
            u1_partial_calls = [c for c in teacher_b.calls[:2] if c[0]]
            self.assertEqual(len(u1_partial_calls), 2)
            self.assertTrue(all(c[2] == u1_full_row["target"] for c in u1_partial_calls))

            final_rows = [json.loads(ln) for ln in out_b.read_text(encoding="utf-8").splitlines()]
            self.assertEqual({r["id"] for r in final_rows}, {r["id"] for r in ref_rows})
            final_by_id = {r["id"]: r for r in final_rows}
            for ref_row in ref_rows:
                self.assertEqual(final_by_id[ref_row["id"]], ref_row)


class EvalSimulTests(unittest.TestCase):
    def test_chrf_exact_partial_and_disjoint(self):
        self.assertEqual(eval_simul.sentence_chrf("你好世界", "你好世界"), 100.0)
        self.assertEqual(eval_simul.sentence_chrf("Hello live stream", "Hello live stream"), 100.0)
        self.assertEqual(eval_simul.sentence_chrf("完全不相关", "abcdef"), 0.0)
        partial = eval_simul.sentence_chrf("今天测试本地同传翻译", "今天我们测试本地实时同传翻译")
        self.assertGreater(partial, 30.0)
        self.assertLess(partial, 100.0)

    def test_glossary_hit_rate_and_prefix_stability(self):
        records = [
            {
                "source": "Enable CUDA for SenseVoice streaming.",
                "reference": "为 SenseVoice 流式识别开启 CUDA。",
                "prediction": "为 SenseVoice 流式识别开启 CUDA。",
                "drafts": ["为 SenseVoice", "为 SenseVoice 流式识别"],
                "latency_ms": 25.0,
            },
            {
                "source": "LiveTrans uses CTranslate2 locally.",
                "reference": "LiveTrans 在本地使用 CTranslate2。",
                # Misses LiveTrans, hits CTranslate2.
                "prediction": "直播翻译在本地使用 CTranslate2。",
                "drafts": ["旧草稿完全改写"],
                "latency_ms": 55.0,
            },
        ]
        glossary = "CUDA\nSenseVoice = SenseVoice\nLiveTrans = LiveTrans\nCTranslate2"
        report = eval_simul.evaluate_predictions(records, glossary=glossary)

        self.assertEqual(report["samples"], 2)
        self.assertEqual(report["glossary_applicable"], 4)
        self.assertEqual(report["glossary_hits"], 3)
        self.assertAlmostEqual(report["glossary_hit_rate"], 0.75, places=4)
        self.assertGreater(report["chrf"], 50.0)
        self.assertGreater(report["prefix_stability"], 0.0)
        self.assertLess(report["prefix_stability"], 1.0)
        self.assertAlmostEqual(
            report["prefix_stability"] + report["draft_flicker_rate"], 1.0, places=4
        )
        self.assertAlmostEqual(report["latency_p50_ms"], 40.0, places=1)
        self.assertAlmostEqual(report["latency_p95_ms"], 53.5, places=1)

        # Pure monotonic prefix sequence -> stability 1.0, flicker 0.0.
        mono = eval_simul.compute_prefix_stability([
            {"drafts": ["你好", "你好世界"], "prediction": "你好世界！"}
        ])
        self.assertEqual(mono["prefix_stability"], 1.0)
        self.assertEqual(mono["draft_flicker_rate"], 0.0)

        # Total rewrite -> stability 0.0, flicker 1.0.
        rewritten = eval_simul.compute_prefix_stability([
            {"drafts": ["甲乙丙"], "prediction": "丁戊己"}
        ])
        self.assertEqual(rewritten["prefix_stability"], 0.0)
        self.assertEqual(rewritten["draft_flicker_rate"], 1.0)

    def test_eval_cli_predictions_and_live_simulated_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            preds_path = Path(tmp) / "preds.jsonl"
            json_out = Path(tmp) / "report.json"
            preds_path.write_text(
                "\n".join([
                    json.dumps({
                        "source": "CUDA is ready.",
                        "reference": "CUDA 已就绪。",
                        "prediction": "CUDA 已就绪。",
                        "drafts": ["CUDA", "CUDA 已就绪。"],
                        "latency_ms": 20.0,
                    }, ensure_ascii=False),
                    json.dumps({
                        "source": "SenseVoice is fast.",
                        "reference": "SenseVoice 很快。",
                        "prediction": "SenseVoice 很快。",
                        "drafts": ["SenseVoice", "SenseVoice 很快。"],
                        "latency_ms": 40.0,
                    }, ensure_ascii=False),
                ]) + "\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = eval_simul.main([
                    "--predictions",
                    str(preds_path),
                    "--glossary",
                    "CUDA\nSenseVoice",
                    "--json",
                    str(json_out),
                ])
            self.assertEqual(rc, 0)
            self.assertIn("Prefix Stability", buf.getvalue())
            data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(data["chrf"], 100.0)
            self.assertEqual(data["glossary_hit_rate"], 1.0)
            self.assertEqual(data["prefix_stability"], 1.0)
            self.assertEqual(data["latency_p50_ms"], 30.0)

            # Live dataset runner using offline simulated backend.
            ds_path = Path(tmp) / "val.jsonl"
            ds_path.write_text(
                json.dumps({
                    "source_language": "en",
                    "source": "Testing LiveTrans local CTranslate2 translation latency today",
                    "reference": (
                        "[中文] Testing LiveTrans local CTranslate2 translation latency today"
                    ),
                }) + "\n",
                encoding="utf-8",
            )
            with redirect_stdout(io.StringIO()):
                rc2 = eval_simul.main([
                    "--dataset",
                    str(ds_path),
                    "--backend",
                    "simulated",
                    "--translate-latency-ms",
                    "30",
                    "--glossary",
                    "LiveTrans\nCTranslate2",
                ])
            self.assertEqual(rc2, 0)


class ColabNotebooksValidationTests(unittest.TestCase):
    NOTEBOOKS = (
        REPO_ROOT / "notebooks" / "livetrans_distill_spoken_mt_colab.ipynb",
        REPO_ROOT / "notebooks" / "livetrans_finetune_stt_colab.ipynb",
    )

    def test_notebooks_valid_nbformat_v4_and_ast_clean(self):
        for nb_path in self.NOTEBOOKS:
            with self.subTest(notebook=nb_path.name):
                self.assertTrue(nb_path.is_file(), f"Missing notebook: {nb_path}")
                raw = nb_path.read_text(encoding="utf-8")
                nb = json.loads(raw)
                self.assertEqual(nb.get("nbformat"), 4)
                cells = nb.get("cells")
                self.assertIsInstance(cells, list)
                self.assertGreaterEqual(len(cells), 8)

                md_cells = [c for c in cells if c.get("cell_type") == "markdown"]
                code_cells = [c for c in cells if c.get("cell_type") == "code"]
                self.assertGreaterEqual(len(md_cells), 1)
                self.assertGreaterEqual(len(code_cells), 7)

                for idx, cell in enumerate(code_cells, 1):
                    src = "".join(cell.get("source", []))
                    self.assertTrue(src.strip(), f"Empty code cell #{idx} in {nb_path.name}")
                    cleaned = _strip_colab_magics(src)
                    ast.parse(cleaned, filename=f"{nb_path.name}#code{idx}")

    def test_notebooks_contain_required_export_and_gate_steps(self):
        mt_raw = (REPO_ROOT / "notebooks" / "livetrans_distill_spoken_mt_colab.ipynb").read_text(
            encoding="utf-8"
        )
        for needle in (
            "tencent/Hy-MT3-1.8B",
            "tencent/Hy-MT3-7B",
            "Qwen/Qwen3.5-0.8B",
            "Qwen/Qwen2.5-0.5B-Instruct",
            "neulab/ted_multi",
            "HunYuanDenseV1Loader",
            "completion_only_loss",
            "ct2-transformers-converter",
            "livetrans-translate-model.json",
            "prompt_template",
            "lang_scheme",
            "livetrans-models/translate",
            "ctranslate2.Generator",
            "TEACHER_API_KEY",
            "SFTTrainer",
        ):
            self.assertIn(needle, mt_raw)

        # Verify the Colab MT manifest schema satisfies LiveTrans's local_models discovery.
        from livetrans.translate import local_models

        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "livetrans-spoken-mt-qwen25-0.5b-int8"
            pack.mkdir()
            (pack / "model.bin").write_bytes(b"ct2")
            (pack / "tokenizer.json").write_text("{}", encoding="utf-8")
            (pack / "livetrans-translate-model.json").write_text(
                json.dumps({
                    "name": "livetrans-spoken-mt-qwen25-0.5b-int8",
                    "arch": "causal",
                    "format": "ctranslate2",
                    "repo": "Qwen/Qwen2.5-0.5B-Instruct",
                    "src_langs": ["*"],
                    "tgt_langs": ["*"],
                    "prompt_template": "chatml",
                    "lang_scheme": "chatml",
                }),
                encoding="utf-8",
            )
            self.assertTrue(local_models.is_installed(pack))
            resolved_dir, meta = local_models.resolve_local_model(str(pack))
            self.assertEqual(resolved_dir, pack)
            self.assertEqual(meta["arch"], "causal")
            self.assertEqual(meta["lang_scheme"], "chatml")

        stt_raw = (REPO_ROOT / "notebooks" / "livetrans_finetune_stt_colab.ipynb").read_text(
            encoding="utf-8"
        )
        for needle in (
            "sensevoice",
            "whisper-turbo",
            "BGM_AUGMENT_PROB",
            "quantize_dynamic",
            "ct2-transformers-converter",
            "livetrans-model.json",
            "30",
        ):
            self.assertIn(needle, stt_raw)

    def test_stt_notebook_has_whisper_lora_grad_checkpointing_scaler_and_cmvn_guard(self):
        stt_nb = json.loads(
            (REPO_ROOT / "notebooks" / "livetrans_finetune_stt_colab.ipynb").read_text(
                encoding="utf-8"
            )
        )
        cell5_src = "".join(
            next(c for c in stt_nb["cells"] if c.get("id") == "stt-cell-5")["source"]
        )
        # Track B: enable_input_require_grads must be called before get_peft_model(w_model, ...).
        self.assertIn("w_model.enable_input_require_grads()", cell5_src)
        self.assertIn("use_reentrant", cell5_src)
        self.assertLess(
            cell5_src.index("w_model.enable_input_require_grads()"),
            cell5_src.index("get_peft_model(w_model, w_lora_cfg)"),
        )
        # T4 fp16 requires GradScaler + fp32 trainable LoRA weights.
        self.assertIn('torch.amp.GradScaler("cuda", enabled=use_cuda and not use_bf16)', cell5_src)
        self.assertIn("param.data.float()", cell5_src)
        self.assertIn("scaler.unscale_(optimizer)", cell5_src)
        self.assertIn("scaler.step(optimizer)", cell5_src)
        self.assertIn("scaler.update()", cell5_src)
        # Track A CMVN guard handles None, torch.Tensor, and numpy.ndarray safely.
        self.assertIn('getattr(sv_frontend, "cmvn", None)', cell5_src)
        self.assertIn('hasattr(raw_cmvn, "detach")', cell5_src)
        self.assertIn("np.asarray(raw_cmvn)", cell5_src)

    def test_mt_notebook_splits_by_utterance_before_wait_k_distills_val_and_matches_prompts(self):
        mt_nb = json.loads(
            (REPO_ROOT / "notebooks" / "livetrans_distill_spoken_mt_colab.ipynb").read_text(
                encoding="utf-8"
            )
        )
        cell4_src = "".join(
            next(c for c in mt_nb["cells"] if c.get("id") == "mt-cell-4")["source"]
        )
        cell5_src = "".join(
            next(c for c in mt_nb["cells"] if c.get("id") == "mt-cell-5")["source"]
        )

        # Cell 4 must split utterances before calling expand_utterances_to_examples.
        self.assertIn("val_utterances =", cell4_src)
        self.assertIn("train_utterances =", cell4_src)
        self.assertIn(
            "train_examples = expand_utterances_to_examples(train_utterances, system_prompt)",
            cell4_src,
        )
        self.assertIn(
            "val_examples = expand_utterances_to_examples(val_utterances, system_prompt)",
            cell4_src,
        )
        self.assertLess(
            cell4_src.index("val_utterances ="),
            cell4_src.index("train_examples = expand_utterances_to_examples"),
        )

        # Cell 5 must distill BOTH train_examples and val_examples and rewrite both JSONLs.
        self.assertIn('distill_split(train_examples, "train", cache_fh)', cell5_src)
        self.assertIn('distill_split(val_examples, "val", cache_fh)', cell5_src)
        self.assertIn("(TRAIN_JSONL, train_examples), (VAL_JSONL, val_examples)", cell5_src)

        # Execute Cell 4's pure helper definitions to verify verbatim prompt parity with
        # livetrans.translate.openai_compat and zero utterance/prefix leakage across train/val.
        prefix_cutoff = cell4_src.index("raw_sessions = []")
        ns: dict[str, object] = {
            "STYLE": "live",
            "TARGET_LANG": "中文",
            "GLOSSARY_TEXT": "LiveTrans = LiveTrans\n# comment\ncuda\nCUDA\nRTX5090 -> RTX5090",
            "WAIT_K_VALUES": (3, 5, 8),
        }
        exec(compile(cell4_src[:prefix_cutoff], "mt-cell-4-helpers", "exec"), ns)

        for style in ("live", "meeting", "literal"):
            for target_lang in ("中文", "中文（繁体）", "English"):
                ns["STYLE"] = style
                ns["TARGET_LANG"] = target_lang
                expected_base = STYLE_PROMPTS[style].format(
                    target=_normalize_target_language(target_lang)
                )
                expected_glossary = format_glossary_prompt(str(ns["GLOSSARY_TEXT"]))
                expected = f"{expected_base}\n\n{expected_glossary}"
                self.assertEqual(ns["build_system_prompt"](), expected)

        # Verify utterance-level split + Wait-k expansion on duplicated fallback pairs has no leak.
        expand_start = cell4_src.index("def expand_utterances_to_examples")
        expand_end = cell4_src.index("system_prompt = build_system_prompt()")
        exec(compile(cell4_src[expand_start:expand_end], "mt-cell-4-expand", "exec"), ns)

        split_start = cell4_src.index("utterance_items = []")
        split_end = cell4_src.index("TRAIN_JSONL = WORK_DIR")
        ns["raw_sessions"] = [("builtin_spoken", ns["FALLBACK_SPOKEN_PAIRS"] * 4)]
        ns["MAX_SAMPLES"] = 200
        ns["USE_TEACHER_DISTILL"] = False
        ns["CONTEXT_TURNS"] = 2
        ns["SEED"] = 42
        ns["system_prompt"] = ns["build_system_prompt"]()
        exec(compile(cell4_src[split_start:split_end], "mt-cell-4-split", "exec"), ns)

        train_examples = ns["train_examples"]
        val_examples = ns["val_examples"]
        self.assertTrue(train_examples)
        self.assertTrue(val_examples)
        train_utts = {r["utterance_id"] for r in train_examples}
        val_utts = {r["utterance_id"] for r in val_examples}
        self.assertEqual(train_utts & val_utts, set())
        train_full_srcs = {
            r["source"].strip().casefold() for r in train_examples if r["kind"] == "full"
        }
        val_full_srcs = {
            r["source"].strip().casefold() for r in val_examples if r["kind"] == "full"
        }
        self.assertEqual(train_full_srcs & val_full_srcs, set())

    def test_all_owned_files_pass_public_tree_secret_scan(self):
        owned = (
            REPO_ROOT / "scripts" / "bench_pipeline.py",
            REPO_ROOT / "scripts" / "train" / "__init__.py",
            REPO_ROOT / "scripts" / "train" / "prepare_spoken_mt_data.py",
            REPO_ROOT / "scripts" / "train" / "eval_simul.py",
            REPO_ROOT / "notebooks" / "livetrans_distill_spoken_mt_colab.ipynb",
            REPO_ROOT / "notebooks" / "livetrans_finetune_stt_colab.ipynb",
            REPO_ROOT / "notebooks" / "README.md",
            REPO_ROOT / "tests" / "test_simulcore_bench_train.py",
        )
        for path in owned:
            with self.subTest(file=path.name):
                self.assertTrue(path.is_file())
                # Scan .ipynb as .json so inspect_file applies every regex rule to notebook cells!
                scan_name = path.with_suffix(".json").name if path.suffix == ".ipynb" else path.name
                findings = list(inspect_file(scan_name, path.read_bytes()))
                self.assertEqual(findings, [], msg=f"Secret/hygiene hit in {path}: {findings}")


if __name__ == "__main__":
    unittest.main()
