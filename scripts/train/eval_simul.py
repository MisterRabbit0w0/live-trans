"""Evaluate LiveTrans translators or pre-generated predictions on simultaneous MT quality & latency.

Computes four core SimulCore metrics with zero external ML/eval dependencies:
- ``chrf``: dependency-free character n-gram F-score (Popović 2015, beta=2, 0..100)
- ``glossary_hit_rate``: exact hit rate of glossary terms on applicable utterances
- ``prefix_stability`` & ``draft_flicker_rate``: monotonic stability across Wait-k drafts -> final
- ``latency_p50_ms`` & ``latency_p95_ms``: per-utterance translation latency percentiles

Usage:
    python scripts/train/eval_simul.py --predictions preds.jsonl --glossary "CUDA = CUDA"
    python scripts/train/eval_simul.py --dataset val.jsonl --backend local-ct2 \\
        --local-mt-model /path/to/ct2-model --json eval_report.json
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from livetrans.translate.openai_compat import parse_glossary  # noqa: E402
from scripts.bench_pipeline import (  # noqa: E402
    build_benchmark_translator,
    compute_flicker_counts,
)
from scripts.train.prepare_spoken_mt_data import make_wait_k_prefix  # noqa: E402

_WHITESPACE_RE = re.compile(r"\s+")


def _percentile(values: Sequence[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    pos = (len(ordered) - 1) * p / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return ordered[int(pos)]
    return ordered[lo] * (hi - pos) + ordered[hi] * (pos - lo)


def _char_ngrams(text: str, n: int) -> collections.Counter[str]:
    compact = _WHITESPACE_RE.sub("", text or "")
    if len(compact) < n:
        return collections.Counter()
    return collections.Counter(compact[i : i + n] for i in range(len(compact) - n + 1))


def sentence_chrf(
    hypothesis: str,
    reference: str,
    *,
    char_order: int = 6,
    beta: float = 2.0,
) -> float:
    """Compute dependency-free sentence-level chrF (0.0 .. 100.0)."""
    return chrf_score([hypothesis], [reference], char_order=char_order, beta=beta)


def chrf_score(
    hypotheses: Sequence[str],
    references: Sequence[str],
    *,
    char_order: int = 6,
    beta: float = 2.0,
) -> float:
    """Compute dependency-free corpus-level chrF score (0.0 .. 100.0)."""
    if len(hypotheses) != len(references):
        raise ValueError("hypotheses 与 references 长度必须一致")
    if not hypotheses:
        return 0.0

    precisions: list[float] = []
    recalls: list[float] = []
    for n in range(1, max(1, int(char_order)) + 1):
        matched = 0
        hyp_total = 0
        ref_total = 0
        for hyp, ref in zip(hypotheses, references, strict=True):
            h_ng = _char_ngrams(hyp, n)
            r_ng = _char_ngrams(ref, n)
            hyp_total += sum(h_ng.values())
            ref_total += sum(r_ng.values())
            if h_ng and r_ng:
                matched += sum((h_ng & r_ng).values())
        if hyp_total == 0 and ref_total == 0:
            continue
        precisions.append(matched / hyp_total if hyp_total > 0 else 0.0)
        recalls.append(matched / ref_total if ref_total > 0 else 0.0)

    if not precisions:
        return 0.0
    avg_p = sum(precisions) / len(precisions)
    avg_r = sum(recalls) / len(recalls)
    if avg_p <= 0.0 or avg_r <= 0.0:
        return 0.0
    beta_sq = beta * beta
    f_score = (1.0 + beta_sq) * avg_p * avg_r / (beta_sq * avg_p + avg_r)
    return round(f_score * 100.0, 2)


def _contains_term(text: str, term: str) -> bool:
    if not text or not term:
        return False
    if term.isascii() and re.fullmatch(r"[A-Za-z0-9_.-]+", term):
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", re.IGNORECASE)
        return bool(pattern.search(text))
    return term.casefold() in text.casefold()


def compute_glossary_hit_rate(
    records: Sequence[dict],
    glossary: str | Sequence[tuple[str, str]],
) -> dict:
    """Measure exact glossary compliance on utterances where source terms appear."""
    entries = parse_glossary(glossary) if isinstance(glossary, str) else list(glossary)
    if not entries:
        return {
            "glossary_hits": 0,
            "glossary_applicable": 0,
            "glossary_hit_rate": None,
        }
    hits = 0
    applicable = 0
    for rec in records:
        source = str(rec.get("source") or rec.get("src") or "")
        prediction = str(rec.get("prediction") or rec.get("hypothesis") or rec.get("hyp") or "")
        if not source:
            continue
        for src_term, dst_term in entries:
            if not _contains_term(source, src_term):
                continue
            applicable += 1
            expected = dst_term or src_term
            if _contains_term(prediction, expected):
                hits += 1
    rate = round(hits / applicable, 4) if applicable > 0 else None
    return {
        "glossary_hits": hits,
        "glossary_applicable": applicable,
        "glossary_hit_rate": rate,
    }


def compute_prefix_stability(records: Sequence[dict]) -> dict:
    """Compute corpus-level ``prefix_stability`` (1 - flicker) over draft->final sequences."""
    total_erased = 0
    total_displayed = 0
    transitions = 0
    for rec in records:
        raw_drafts = (
            rec.get("drafts")
            or rec.get("prefix_outputs")
            or rec.get("draft_translations")
            or []
        )
        seq = [str(x).strip() for x in raw_drafts if isinstance(x, str) and x.strip()]
        final = str(
            rec.get("prediction") or rec.get("hypothesis") or rec.get("hyp") or ""
        ).strip()
        if final and (not seq or seq[-1] != final):
            seq.append(final)
        if len(seq) >= 2:
            transitions += len(seq) - 1
            erased, displayed = compute_flicker_counts(seq)
            total_erased += erased
            total_displayed += displayed

    if total_displayed <= 0:
        return {
            "prefix_stability": 1.0,
            "draft_flicker_rate": 0.0,
            "prefix_transitions": transitions,
        }
    flicker = max(0.0, min(1.0, total_erased / total_displayed))
    return {
        "prefix_stability": round(1.0 - flicker, 4),
        "draft_flicker_rate": round(flicker, 4),
        "prefix_transitions": transitions,
    }


def evaluate_predictions(
    records: Sequence[dict],
    *,
    glossary: str | Sequence[tuple[str, str]] = "",
    char_order: int = 6,
    beta: float = 2.0,
) -> dict:
    """Evaluate pre-generated prediction records across chrF, glossary, stability, and latency."""
    hyps: list[str] = []
    refs: list[str] = []
    latencies: list[float] = []

    for rec in records:
        hyp = str(rec.get("prediction") or rec.get("hypothesis") or rec.get("hyp") or "").strip()
        ref = str(rec.get("reference") or rec.get("target") or rec.get("ref") or "").strip()
        if ref:
            hyps.append(hyp)
            refs.append(ref)
        lat = rec.get("latency_ms")
        if isinstance(lat, (int, float)) and math.isfinite(float(lat)) and float(lat) >= 0.0:
            latencies.append(float(lat))

    chrf = chrf_score(hyps, refs, char_order=char_order, beta=beta) if refs else None
    glossary_stats = compute_glossary_hit_rate(records, glossary)
    stability_stats = compute_prefix_stability(records)

    return {
        "samples": len(records),
        "scored_references": len(refs),
        "chrf": chrf,
        **glossary_stats,
        **stability_stats,
        "latency_samples": len(latencies),
        "latency_p50_ms": round(_percentile(latencies, 50), 1) if latencies else None,
        "latency_p95_ms": round(_percentile(latencies, 95), 1) if latencies else None,
    }


def run_translator_eval(
    dataset_records: Sequence[dict],
    translator,
    *,
    wait_k: Sequence[int] = (3, 5, 8),
    glossary: str | Sequence[tuple[str, str]] = "",
    context_turns: int = 2,
) -> tuple[dict, list[dict]]:
    """Run a live translator (with ``translate_timed`` or ``translate``) on a dataset."""
    history: list[tuple[str, str, str]] = []
    predictions: list[dict] = []

    def _call_translator(
        text: str, lang: str, hist: list[tuple[str, str, str]], *, is_draft: bool
    ) -> tuple[str, float]:
        if hasattr(translator, "translate_timed"):
            return translator.translate_timed(
                text, source_language=lang, history=hist, is_draft=is_draft
            )
        import time

        ts = time.perf_counter()
        out = translator.translate(text, source_language=lang, history=hist)
        return (out or "").strip(), (time.perf_counter() - ts) * 1000.0

    for rec in dataset_records:
        source = str(rec.get("source") or rec.get("src") or "").strip()
        reference = str(rec.get("reference") or rec.get("target") or rec.get("ref") or "").strip()
        lang = str(rec.get("source_language") or rec.get("language") or rec.get("lang") or "")
        if not source:
            continue
        ctx = history[-context_turns:] if context_turns > 0 else []
        drafts: list[str] = []
        for k in wait_k:
            prefix = make_wait_k_prefix(source, k)
            if not prefix:
                continue
            draft_out, _draft_ms = _call_translator(prefix, lang, ctx, is_draft=True)
            if draft_out:
                drafts.append(draft_out)
        final_out, final_ms = _call_translator(source, lang, ctx, is_draft=False)
        if final_out:
            history.append((lang, source, final_out))
        predictions.append({
            "source_language": lang,
            "source": source,
            "reference": reference,
            "prediction": final_out,
            "drafts": drafts,
            "latency_ms": round(final_ms, 2),
        })

    return evaluate_predictions(predictions, glossary=glossary), predictions


def load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def format_markdown_summary(report: dict) -> str:
    chrf_s = f"{report['chrf']:.2f}" if report["chrf"] is not None else "-"
    glos_s = (
        f"{report['glossary_hit_rate']:.1%} "
        f"({report['glossary_hits']}/{report['glossary_applicable']})"
        if report["glossary_hit_rate"] is not None
        else "-"
    )
    stab_s = f"{report['prefix_stability']:.2%}"
    flicker_s = f"{report['draft_flicker_rate']:.2%}"
    lat_s = (
        f"{report['latency_p50_ms']:.1f}ms / {report['latency_p95_ms']:.1f}ms"
        if report["latency_p50_ms"] is not None
        else "-"
    )
    return (
        "\n| Samples | chrF | Glossary Hit | Prefix Stability | Draft Flicker "
        "| Latency p50 / p95 |\n"
        "|---:|---:|---:|---:|---:|---:|\n"
        f"| {report['samples']} | {chrf_s} | {glos_s} | {stab_s} | {flicker_s} | {lat_s} |"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--predictions", type=Path, help="预先生成的预测结果 JSONL 文件")
    group.add_argument("--dataset", type=Path, help="用于现场推理评测的平行测试集 JSONL 文件")
    parser.add_argument(
        "--backend",
        choices=("simulated", "local-ct2", "openai"),
        default="simulated",
        help="配合 --dataset 使用的翻译后端",
    )
    parser.add_argument("--local-mt-model", default=None, help="本地 CTranslate2 翻译模型路径")
    parser.add_argument("--target-language", default="中文", help="目标翻译语言")
    parser.add_argument(
        "--style",
        choices=("live", "meeting", "literal"),
        default="live",
        help="翻译风格",
    )
    parser.add_argument("--device", default="auto", help="推理设备：auto | cpu | cuda")
    parser.add_argument("--translate-latency-ms", type=float, default=30.0, help="模拟后端延迟")
    parser.add_argument("--openai-base-url", default="http://localhost:11434/v1")
    parser.add_argument("--openai-api-key", default=os.environ.get("OPENAI_API_KEY", ""))
    parser.add_argument("--openai-model", default="qwen2.5:7b-instruct")
    parser.add_argument("--wait-k", type=int, nargs="*", default=[3, 5, 8])
    parser.add_argument("--glossary", default="", help="内联术语表文本")
    parser.add_argument("--glossary-file", type=Path, default=None, help="术语表文件路径")
    parser.add_argument(
        "--save-predictions",
        type=Path,
        default=None,
        help="保存现场生成的预测 JSONL",
    )
    parser.add_argument("--json", type=Path, default=None, help="将评测指标 JSON 写入指定路径")
    args = parser.parse_args(argv)

    glossary_parts: list[str] = []
    if args.glossary_file is not None:
        glossary_parts.append(args.glossary_file.read_text(encoding="utf-8"))
    if args.glossary:
        glossary_parts.append(args.glossary)
    glossary_raw = "\n".join(p for p in glossary_parts if p.strip())

    if args.predictions is not None:
        records = load_jsonl(args.predictions)
        report = evaluate_predictions(records, glossary=glossary_raw)
    else:
        dataset = load_jsonl(args.dataset)
        translator = build_benchmark_translator(
            args.backend,
            translate_latency_ms=args.translate_latency_ms,
            local_mt_model=args.local_mt_model,
            target_language=args.target_language,
            style=args.style,
            glossary=glossary_raw,
            device=args.device,
            openai_base_url=args.openai_base_url,
            openai_api_key=args.openai_api_key,
            openai_model=args.openai_model,
        )
        try:
            report, preds = run_translator_eval(
                dataset,
                translator,
                wait_k=args.wait_k,
                glossary=glossary_raw,
            )
        finally:
            translator.close()
        if args.save_predictions is not None:
            args.save_predictions.parent.mkdir(parents=True, exist_ok=True)
            with args.save_predictions.open("w", encoding="utf-8", newline="\n") as fh:
                for row in preds:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(format_markdown_summary(report))
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
