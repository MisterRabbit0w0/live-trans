"""Prepare Simultaneous Spoken-Language MT ChatML datasets from LiveTrans recordings or pairs.

Reads LiveTrans's saved transcript ``.jsonl`` files (from ``records/``), parallel
JSONL files, or parallel TSV files and builds ChatML JSONL training records that
match LiveTrans's exact ``OpenAICompatTranslator`` / ``LocalCT2Translator`` prompt
format:

- System prompt matching ``STYLE_PROMPTS[style]`` + glossary block
- Rolling 2-sentence bilingual context (``user`` / ``assistant`` history turns)
- Wait-k partial prefix examples (``k = 3, 5, 8`` words/chars) simulating live
  streaming STT drafts alongside full-utterance examples
- Optional teacher distillation (``--distill``) against any OpenAI-compatible
  endpoint with rate-limit backoff and checkpoint resume support

Usage:
    python scripts/train/prepare_spoken_mt_data.py --input records/ --output train_spoken_mt.jsonl
    python scripts/train/prepare_spoken_mt_data.py --input pairs.tsv --output train.jsonl \\
        --glossary "LiveTrans = LiveTrans" --wait-k 3 5 8
    TEACHER_BASE_URL=https://api.deepseek.com/v1 TEACHER_API_KEY=... TEACHER_MODEL=deepseek-chat \\
        python scripts/train/prepare_spoken_mt_data.py \\
            --input records/ --output train.jsonl --distill
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from livetrans.record.transcript import parse_transcript  # noqa: E402
from livetrans.translate.openai_compat import (  # noqa: E402
    STYLE_PROMPTS,
    _normalize_target_language,
    format_glossary_prompt,
    parse_glossary,
    strip_think,
)

_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CJK_UNIT_RE = re.compile(
    r"[A-Za-z0-9]+(?:[._'/-][A-Za-z0-9]+)*"
    r"|[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
    r"|[^\s]"
)
_AUTO_TERM_RE = re.compile(
    r"\b(?:[A-Z]{2,}[0-9A-Za-z]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Za-z]+\d+[A-Za-z0-9]*)\b"
)
_TRAILING_PARTIAL_PUNCT = "。！？!?.，,、；;："


@dataclasses.dataclass(frozen=True)
class SpokenPair:
    session_id: str
    source_language: str
    source: str
    target: str


def _is_cjk_heavy(text: str) -> bool:
    non_space = [ch for ch in text if not ch.isspace()]
    if not non_space:
        return False
    cjk_count = sum(1 for ch in non_space if _CJK_CHAR_RE.match(ch))
    return (cjk_count / len(non_space)) >= 0.30


def split_spoken_units(text: str) -> tuple[list[str], bool]:
    """Tokenize spoken text into language-aware units and return ``(units, is_cjk)``."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return [], False
    if _is_cjk_heavy(cleaned):
        return _CJK_UNIT_RE.findall(cleaned), True
    return cleaned.split(), False


def join_spoken_units(units: Sequence[str], *, is_cjk: bool) -> str:
    """Re-join tokenized units into natural surface text."""
    if not units:
        return ""
    if not is_cjk:
        return " ".join(units).strip()
    out: list[str] = []
    for unit in units:
        if (
            out
            and out[-1][-1].isascii()
            and out[-1][-1].isalnum()
            and unit[0].isascii()
            and unit[0].isalnum()
        ):
            out.append(" ")
        out.append(unit)
    return "".join(out).strip()


def make_wait_k_prefix(text: str, k: int) -> str | None:
    """Return a strict ``k``-unit partial prefix if ``text`` has more than ``k`` units."""
    if k <= 0:
        return None
    units, is_cjk = split_spoken_units(text)
    if len(units) <= k:
        return None
    prefix = join_spoken_units(units[:k], is_cjk=is_cjk).rstrip(_TRAILING_PARTIAL_PUNCT).strip()
    return prefix or None


def align_partial_target(full_target: str, ratio: float) -> str:
    """Heuristic monotonic partial target prefix proportional to source progress."""
    tgt_units, is_cjk = split_spoken_units(full_target)
    if not tgt_units:
        return ""
    if len(tgt_units) == 1:
        return tgt_units[0].rstrip(_TRAILING_PARTIAL_PUNCT).strip()
    clamped = max(0.05, min(0.95, float(ratio)))
    tgt_k = max(1, min(len(tgt_units) - 1, int(round(clamped * len(tgt_units)))))
    partial = join_spoken_units(tgt_units[:tgt_k], is_cjk=is_cjk)
    partial = partial.rstrip(_TRAILING_PARTIAL_PUNCT).strip()
    return partial or join_spoken_units(tgt_units[:1], is_cjk=is_cjk)


def extract_auto_glossary(
    pairs: Sequence[SpokenPair], *, max_terms: int = 30
) -> list[tuple[str, str]]:
    """Extract recurring ASCII technical/proper-noun terms preserved verbatim across pairs."""
    counts: dict[str, int] = {}
    canonical: dict[str, str] = {}
    for pair in pairs:
        if not pair.source or not pair.target:
            continue
        src_terms = set(_AUTO_TERM_RE.findall(pair.source))
        if not src_terms:
            continue
        tgt_cf = pair.target.casefold()
        for term in src_terms:
            if len(term) < 2:
                continue
            if term.casefold() in tgt_cf:
                key = term.casefold()
                counts[key] = counts.get(key, 0) + 1
                canonical.setdefault(key, term)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], canonical[item[0]]))
    return [(canonical[key], "") for key, _ in ranked[:max_terms]]


def merge_glossary_entries(
    base_entries: Sequence[tuple[str, str]],
    extra_entries: Sequence[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Merge glossary entries without duplicate source keys (user entries win)."""
    merged: list[tuple[str, str]] = []
    seen: set[str] = set()
    for src, dst in [*base_entries, *extra_entries]:
        key = src.strip().casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append((src.strip(), dst.strip()))
    return merged


def format_glossary_entries(entries: Sequence[tuple[str, str]]) -> str:
    """Format parsed glossary entries back into LiveTrans raw glossary text."""
    lines = [f"{src} = {dst}" if dst else src for src, dst in entries]
    return "\n".join(lines)


def select_relevant_glossary(
    entries: Sequence[tuple[str, str]],
    context_text: str,
    *,
    always_include_limit: int = 12,
) -> list[tuple[str, str]]:
    """Pick relevant glossary entries (or all entries if the glossary is compact)."""
    if not entries:
        return []
    if len(entries) <= always_include_limit:
        return list(entries)
    haystack = context_text.casefold()
    matched = [(src, dst) for src, dst in entries if src.casefold() in haystack]
    return matched


def build_system_prompt(
    target_language: str = "中文",
    *,
    style: str = "live",
    glossary_entries: Sequence[tuple[str, str]] = (),
) -> str:
    """Build LiveTrans's exact translation system prompt with optional glossary block."""
    target = _normalize_target_language(target_language)
    template = STYLE_PROMPTS.get((style or "live").strip().lower(), STYLE_PROMPTS["live"])
    prompt = template.format(target=target)
    if glossary_entries:
        glossary_block = format_glossary_prompt(format_glossary_entries(glossary_entries))
        if glossary_block:
            prompt = f"{prompt}\n\n{glossary_block}"
    return prompt


def build_chatml_messages(
    source_text: str,
    target_text: str,
    *,
    source_language: str = "",
    history: Sequence[tuple[str, str, str]] = (),
    target_language: str = "中文",
    style: str = "live",
    glossary_entries: Sequence[tuple[str, str]] = (),
    context_turns: int = 2,
) -> list[dict[str, str]]:
    """Build ChatML messages matching ``OpenAICompatTranslator._build_messages``."""
    ctx_window = list(history[-context_turns:]) if context_turns > 0 else []
    ctx_blob = "\n".join([source_text, *(h[1] for h in ctx_window)])
    selected_glossary = select_relevant_glossary(glossary_entries, ctx_blob)
    system_content = build_system_prompt(
        target_language=target_language,
        style=style,
        glossary_entries=selected_glossary,
    )
    messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
    for hist_lang, hist_src, hist_dst in ctx_window:
        hist_user = f"[{hist_lang}] {hist_src}" if hist_lang else hist_src
        messages.append({"role": "user", "content": hist_user})
        messages.append({"role": "assistant", "content": hist_dst})
    user_content = f"[{source_language}] {source_text}" if source_language else source_text
    messages.append({"role": "user", "content": user_content})
    messages.append({"role": "assistant", "content": target_text})
    return messages


def _is_livetrans_transcript(lines: list[str]) -> bool:
    for line in lines[:20]:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return False
        if isinstance(obj, dict) and obj.get("type") in ("session", "utterance", "translation"):
            return True
    return False


def load_pairs_from_file(path: Path, *, default_source_language: str = "") -> list[SpokenPair]:
    """Load spoken parallel pairs from a LiveTrans transcript JSONL, parallel JSONL, or TSV."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    lines = [line for line in raw.splitlines() if line.strip()]
    if not lines:
        return []

    session_prefix = path.stem
    pairs: list[SpokenPair] = []

    if path.suffix.lower() in (".tsv", ".txt") and not lines[0].lstrip().startswith("{"):
        for line in lines:
            if line.lstrip().startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) >= 3:
                lang, src, tgt = cols[0].strip(), cols[1].strip(), cols[2].strip()
            elif len(cols) == 2:
                lang, src, tgt = default_source_language, cols[0].strip(), cols[1].strip()
            else:
                continue
            if src:
                pairs.append(SpokenPair(session_prefix, lang, src, tgt))
        return pairs

    if _is_livetrans_transcript(lines):
        parsed = parse_transcript(raw)
        meta_lang = str(parsed.get("meta", {}).get("source_language", "") or "")
        if meta_lang == "auto":
            meta_lang = ""
        for entry in parsed.get("entries", []):
            src = str(entry.get("text", "") or "").strip()
            tgt = str(entry.get("translation", "") or "").strip()
            lang = str(entry.get("language", "") or meta_lang or default_source_language).strip()
            if src:
                pairs.append(SpokenPair(session_prefix, lang, src, tgt))
        return pairs

    for line in lines:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        src = str(
            obj.get("source")
            or obj.get("src")
            or obj.get("original")
            or obj.get("text")
            or ""
        ).strip()
        tgt = str(
            obj.get("target")
            or obj.get("tgt")
            or obj.get("translation")
            or obj.get("dst")
            or ""
        ).strip()
        lang = str(
            obj.get("source_language")
            or obj.get("language")
            or obj.get("lang")
            or default_source_language
        ).strip()
        sess = str(obj.get("session_id") or session_prefix)
        if src:
            pairs.append(SpokenPair(sess, lang, src, tgt))
    return pairs


def collect_input_files(inputs: Sequence[Path]) -> list[Path]:
    """Expand files and directories into a sorted, deduplicated list of input files."""
    files: list[Path] = []
    for item in inputs:
        if item.is_dir():
            for child in sorted(item.rglob("*")):
                if child.is_file() and child.suffix.lower() in (".jsonl", ".tsv", ".txt"):
                    files.append(child)
        elif item.is_file():
            files.append(item)
        else:
            raise FileNotFoundError(f"输入路径不存在：{item}")
    return list(dict.fromkeys(files))


def sample_fingerprint(
    session_id: str,
    kind: str,
    wait_k: int | None,
    source_language: str,
    source: str,
    history: Sequence[tuple[str, str, str]],
) -> str:
    """Deterministic 16-hex sample ID for resume-safe distillation."""
    payload = json.dumps(
        {
            "session_id": session_id,
            "kind": kind,
            "wait_k": wait_k,
            "source_language": source_language,
            "source": source,
            "history": list(history),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class DistillTeacherClient:
    """OpenAI-compatible teacher client with exponential backoff on HTTP 429/5xx."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout: float = 45.0,
        max_retries: int = 5,
        retry_base_delay: float = 1.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._max_retries = max(1, int(max_retries))
        self._retry_base_delay = max(0.0, float(retry_base_delay))
        self._owns_client = client is None
        headers = {"Authorization": f"Bearer {api_key.strip()}"} if api_key.strip() else {}
        self._client = (
            client if client is not None else httpx.Client(headers=headers, timeout=timeout)
        )

    def distill(
        self,
        messages_without_answer: list[dict[str, str]],
        *,
        is_partial: bool = False,
        full_reference_target: str = "",
    ) -> str:
        prompt_messages = [dict(m) for m in messages_without_answer]
        if is_partial:
            extra = (
                "\n\n[同传蒸馏指示] 当前用户句是说话人尚未说完的前缀草稿，"
                "请只翻译已说出的部分，口语自然流畅，切勿脑补未说出的后半句。"
            )
            if full_reference_target:
                extra += f"（完整句参考译文仅供保持术语与语序前缀一致：{full_reference_target}）"
            prompt_messages[0]["content"] = prompt_messages[0]["content"] + extra

        body = {
            "model": self._model,
            "messages": prompt_messages,
            "temperature": 0.2,
            "max_tokens": 256,
            "stream": False,
        }
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = self._client.post(self._url, json=body)
                if resp.status_code in (429, 500, 502, 503, 504):
                    retry_after = resp.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.replace(".", "", 1).isdigit()
                        else self._retry_base_delay * (2**attempt)
                    )
                    if attempt + 1 < self._max_retries:
                        time.sleep(delay)
                        continue
                resp.raise_for_status()
                payload = resp.json()
                choices = payload.get("choices") or []
                if not choices:
                    raise RuntimeError("教师模型返回 choices 为空")
                content = str((choices[0].get("message") or {}).get("content") or "")
                return strip_think(content)
            except (httpx.HTTPError, TimeoutError, ValueError, RuntimeError) as exc:
                last_exc = exc
                if attempt + 1 < self._max_retries:
                    time.sleep(self._retry_base_delay * (2**attempt))
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("教师蒸馏重试耗尽")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def _load_existing_targets(output_path: Path) -> dict[str, str]:
    """Load ``{sample_id: assistant_content}`` from an existing ChatML JSONL file."""
    if not output_path.is_file():
        return {}
    targets: dict[str, str] = {}
    for line in output_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        sid = obj.get("id")
        if not isinstance(sid, str) or not sid:
            continue
        assistant_content = ""
        messages = obj.get("messages")
        if isinstance(messages, list):
            for msg in reversed(messages):
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    assistant_content = str(msg.get("content") or "").strip()
                    break
        if not assistant_content and isinstance(obj.get("target"), str):
            assistant_content = obj["target"].strip()
        targets[sid] = assistant_content
    return targets


def build_spoken_mt_examples(
    pairs: Sequence[SpokenPair],
    *,
    target_language: str = "中文",
    style: str = "live",
    glossary: str = "",
    auto_glossary: bool = True,
    wait_k: Sequence[int] = (3, 5, 8),
    context_turns: int = 2,
    teacher: DistillTeacherClient | None = None,
    existing_ids: set[str] | Mapping[str, str] | None = None,
    existing_targets: Mapping[str, str] | None = None,
    max_examples: int | None = None,
) -> list[dict]:
    """Generate full + Wait-k partial ChatML spoken-MT examples with rolling context & glossary."""
    user_entries = parse_glossary(glossary)
    auto_entries = extract_auto_glossary(pairs) if auto_glossary else []
    glossary_entries = merge_glossary_entries(user_entries, auto_entries)

    examples: list[dict] = []
    restored_targets: dict[str, str] = {}
    skip_ids: set[str] = set()
    if isinstance(existing_ids, Mapping):
        restored_targets.update(existing_ids)
        skip_ids.update(existing_ids.keys())
    elif existing_ids is not None:
        skip_ids.update(existing_ids)
    if existing_targets is not None:
        restored_targets.update(existing_targets)
        skip_ids.update(existing_targets.keys())

    history_by_session: dict[str, list[tuple[str, str, str]]] = {}

    for pair in pairs:
        if max_examples is not None and len(examples) >= max_examples:
            break
        hist = history_by_session.setdefault(pair.session_id, [])
        ctx_snapshot = list(hist[-context_turns:]) if context_turns > 0 else []

        full_id = sample_fingerprint(
            pair.session_id, "full", None, pair.source_language, pair.source, ctx_snapshot
        )
        full_target = pair.target
        if full_id in restored_targets and restored_targets[full_id]:
            full_target = restored_targets[full_id]
        elif not full_target and teacher is None:
            # Skip untranslated utterances when running fully offline.
            continue
        elif teacher is not None and full_id not in skip_ids:
            probe_msgs = build_chatml_messages(
                pair.source,
                "",
                source_language=pair.source_language,
                history=ctx_snapshot,
                target_language=target_language,
                style=style,
                glossary_entries=glossary_entries,
                context_turns=context_turns,
            )[:-1]
            distilled_full = teacher.distill(probe_msgs, is_partial=False)
            if distilled_full:
                full_target = distilled_full

        if not full_target:
            continue

        src_units, _is_cjk = split_spoken_units(pair.source)
        # Emit Wait-k partial prefix examples first (simulating live streaming drafts).
        for k in wait_k:
            if max_examples is not None and len(examples) >= max_examples:
                break
            partial_src = make_wait_k_prefix(pair.source, k)
            if not partial_src:
                continue
            partial_id = sample_fingerprint(
                pair.session_id, "wait_k", k, pair.source_language, partial_src, ctx_snapshot
            )
            if partial_id in skip_ids:
                continue
            if teacher is not None:
                probe_msgs = build_chatml_messages(
                    partial_src,
                    "",
                    source_language=pair.source_language,
                    history=ctx_snapshot,
                    target_language=target_language,
                    style=style,
                    glossary_entries=glossary_entries,
                    context_turns=context_turns,
                )[:-1]
                partial_tgt = teacher.distill(
                    probe_msgs, is_partial=True, full_reference_target=full_target
                )
            else:
                partial_tgt = align_partial_target(full_target, k / max(1, len(src_units)))
            if not partial_tgt:
                continue
            messages = build_chatml_messages(
                partial_src,
                partial_tgt,
                source_language=pair.source_language,
                history=ctx_snapshot,
                target_language=target_language,
                style=style,
                glossary_entries=glossary_entries,
                context_turns=context_turns,
            )
            examples.append({
                "id": partial_id,
                "kind": "wait_k",
                "wait_k": int(k),
                "source_language": pair.source_language,
                "source": partial_src,
                "target": partial_tgt,
                "messages": messages,
            })

        # Emit full utterance example.
        if (max_examples is None or len(examples) < max_examples) and full_id not in skip_ids:
            messages = build_chatml_messages(
                pair.source,
                full_target,
                source_language=pair.source_language,
                history=ctx_snapshot,
                target_language=target_language,
                style=style,
                glossary_entries=glossary_entries,
                context_turns=context_turns,
            )
            examples.append({
                "id": full_id,
                "kind": "full",
                "wait_k": None,
                "source_language": pair.source_language,
                "source": pair.source,
                "target": full_target,
                "messages": messages,
            })

        hist.append((pair.source_language, pair.source, full_target))
        if len(hist) > max(context_turns, 4):
            del hist[:-max(context_turns, 4)]

    return examples


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        nargs="+",
        required=True,
        help="LiveTrans records/ 目录、单个 .jsonl 转写文件、平行 JSONL 或 TSV 文件",
    )
    parser.add_argument("--output", type=Path, required=True, help="输出的 ChatML JSONL 路径")
    parser.add_argument("--target-language", default="中文", help="目标翻译语言（默认 中文）")
    parser.add_argument(
        "--source-language",
        default="",
        help="默认源语言标签（输入文件未指定时使用，如 en / ja）",
    )
    parser.add_argument(
        "--style",
        choices=("live", "meeting", "literal"),
        default="live",
        help="与 LiveTrans 运行时一致的翻译风格提示词",
    )
    parser.add_argument("--glossary", default="", help="内联术语表文本（支持多行 src = dst）")
    parser.add_argument("--glossary-file", type=Path, default=None, help="术语表文件路径")
    parser.add_argument(
        "--no-auto-glossary",
        action="store_true",
        help="关闭自动提取原文/译文共享专有名词作为术语提示",
    )
    parser.add_argument(
        "--wait-k",
        type=int,
        nargs="*",
        default=[3, 5, 8],
        help="生成的 Wait-k 部分前缀长度列表（默认 3 5 8；传空则仅生成整句）",
    )
    parser.add_argument(
        "--context-turns",
        type=int,
        default=2,
        help="附带的滚动双语上下文轮数（默认 2）",
    )
    parser.add_argument("--max-examples", type=int, default=None, help="最多生成的训练样本条数")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="若输出文件已存在，跳过已完成的样本 ID 并追加写入（断点续传）",
    )
    # Optional Teacher Distillation
    parser.add_argument(
        "--distill",
        action="store_true",
        help="调用 OpenAI 兼容教师模型生成高质量口语化 Wait-k 与整句标签",
    )
    parser.add_argument(
        "--teacher-base-url",
        default=os.environ.get("TEACHER_BASE_URL", ""),
        help="教师接口 Base URL（默认读取环境变量 TEACHER_BASE_URL）",
    )
    parser.add_argument(
        "--teacher-api-key",
        default=os.environ.get("TEACHER_API_KEY", ""),
        help="教师接口 API Key（默认读取环境变量 TEACHER_API_KEY）",
    )
    parser.add_argument(
        "--teacher-model",
        default=os.environ.get("TEACHER_MODEL", ""),
        help="教师模型名（默认读取环境变量 TEACHER_MODEL）",
    )
    parser.add_argument("--max-retries", type=int, default=5, help="蒸馏限流重试次数（默认 5）")
    parser.add_argument(
        "--retry-base-delay",
        type=float,
        default=1.0,
        help="蒸馏指数退避基础秒数（默认 1.0）",
    )
    args = parser.parse_args(argv)

    glossary_parts: list[str] = []
    if args.glossary_file is not None:
        glossary_parts.append(args.glossary_file.read_text(encoding="utf-8"))
    if args.glossary:
        glossary_parts.append(args.glossary)
    glossary_raw = "\n".join(p for p in glossary_parts if p.strip())

    files = collect_input_files(args.input)
    pairs: list[SpokenPair] = []
    for path in files:
        pairs.extend(load_pairs_from_file(path, default_source_language=args.source_language))

    teacher: DistillTeacherClient | None = None
    if args.distill:
        if not args.teacher_base_url or not args.teacher_model:
            parser.error(
                "--distill 需要指定 TEACHER_BASE_URL 与 TEACHER_MODEL（通过环境变量或 CLI 参数）"
            )
        teacher = DistillTeacherClient(
            args.teacher_base_url,
            args.teacher_api_key,
            args.teacher_model,
            max_retries=args.max_retries,
            retry_base_delay=args.retry_base_delay,
        )

    existing_targets = _load_existing_targets(args.output) if args.resume else {}
    try:
        examples = build_spoken_mt_examples(
            pairs,
            target_language=args.target_language,
            style=args.style,
            glossary=glossary_raw,
            auto_glossary=not args.no_auto_glossary,
            wait_k=args.wait_k,
            context_turns=args.context_turns,
            teacher=teacher,
            existing_targets=existing_targets,
            max_examples=args.max_examples,
        )
    finally:
        if teacher is not None:
            teacher.close()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if args.resume and args.output.exists() else "w"
    with args.output.open(mode, encoding="utf-8", newline="\n") as fh:
        for row in examples:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    n_full = sum(1 for r in examples if r["kind"] == "full")
    n_wait_k = sum(1 for r in examples if r["kind"] == "wait_k")
    print(
        f"Prepared {len(examples)} ChatML examples "
        f"(full={n_full}, wait_k={n_wait_k}, files={len(files)}) -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
