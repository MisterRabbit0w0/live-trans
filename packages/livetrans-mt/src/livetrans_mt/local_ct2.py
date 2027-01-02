"""Pure-local CTranslate2 translator supporting Seq2Seq int8 and Causal int8 models.

Uses only ``ctranslate2`` and ``tokenizers`` (already installed with faster-whisper),
requiring zero PyTorch and zero external Ollama server.
"""
from __future__ import annotations

import inspect
import logging
import os
import re
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from .base import TranslationHistory, Translator
from .languages import target_lang_code
from .models import resolve_local_model
from .openai_compat import (
    STYLE_PROMPTS,
    _normalize_target_language,
    _ThinkStripper,
    format_glossary_prompt,
    parse_glossary,
    strip_think,
)

log = logging.getLogger(__name__)

# Flores-200 / NLLB-200 language tags for all LiveTrans ASR & target languages.
NLLB_LANG_CODES: dict[str, str] = {
    "en": "eng_Latn",
    "zh": "zho_Hans",
    "zh-hans": "zho_Hans",
    "zh-cn": "zho_Hans",
    "zh-hant": "zho_Hant",
    "zh-tw": "zho_Hant",
    "zh-hk": "zho_Hant",
    "yue": "yue_Hant",
    "ja": "jpn_Jpan",
    "ko": "kor_Hang",
    "fr": "fra_Latn",
    "de": "deu_Latn",
    "es": "spa_Latn",
    "pt": "por_Latn",
    "ru": "rus_Cyrl",
    "it": "ita_Latn",
    "ar": "arb_Arab",
    "hi": "hin_Deva",
    "th": "tha_Thai",
    "vi": "vie_Latn",
    "id": "ind_Latn",
    "tr": "tur_Latn",
    "nl": "nld_Latn",
    "pl": "pol_Latn",
}

_TRADITIONAL_CHINESE_NAMES = frozenset({"繁体中文", "中文（繁体）", "zh-hant", "zh-tw", "zh-hk"})
_NLLB_TAG_RE = re.compile(r"^[a-z]{3}_[A-Z][a-z]{3}$")
_ASCII_TERM_RE = re.compile(r"^[A-Za-z0-9_.\-+/# ]+$")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_CAUSAL_STOP_TOKENS = ("<|im_end|>", "<|endoftext|>", "</s>", "<|eot_id|>")
_HUNYUAN_STOP_TOKENS = (
    "<｜hy_place▁holder▁no▁2｜>",
    "<｜hy_place▁holder▁no▁8｜>",
    "<|endoftext|>",
    "</s>",
)
_CAUSAL_CONTROL_TOKENS = (
    "<|im_start|>",
    "<|im_end|>",
    "<|endoftext|>",
    "<|eot_id|>",
    "<｜hy_begin▁of▁sentence｜>",
    "<｜hy_place▁holder▁no▁2｜>",
    "<｜hy_place▁holder▁no▁3｜>",
    "<｜hy_place▁holder▁no▁8｜>",
    "<｜hy_User｜>",
    "<｜hy_Assistant｜>",
    "<｜hy_▁pad▁｜>",
    "<pad>",
    "<s>",
    "</s>",
)
_SEQ2SEQ_SPECIAL_TOKENS = frozenset({"<s>", "</s>", "<pad>", "<unk>"})


def default_intra_threads() -> int:
    """Keep CTranslate2 CPU threads bounded so ASR threads are never starved."""
    try:
        from .hardware import apple_p_core_count

        p_cores = apple_p_core_count()
        if p_cores > 0:
            return max(1, min(4, p_cores - 1 if p_cores > 2 else p_cores))
    except Exception:
        pass
    return min(4, max(1, (os.cpu_count() or 2) // 2))


def to_nllb_code(lang: str, *, fallback: str = "") -> str:
    raw = (lang or "").strip()
    if not raw:
        return fallback
    if _NLLB_TAG_RE.fullmatch(raw):
        return raw
    lowered = raw.casefold()
    if lowered in _TRADITIONAL_CHINESE_NAMES:
        return "zho_Hant"
    if lowered in NLLB_LANG_CODES:
        return NLLB_LANG_CODES[lowered]
    iso = target_lang_code(raw)
    if iso and iso in NLLB_LANG_CODES:
        return NLLB_LANG_CODES[iso]
    return fallback


def _guess_source_nllb(text: str) -> str:
    if _KANA_RE.search(text):
        return "jpn_Jpan"
    if _HANGUL_RE.search(text):
        return "kor_Hang"
    if _CJK_RE.search(text):
        return "zho_Hans"
    return "eng_Latn"


def apply_glossary_substitutions(
    translated: str,
    entries: Sequence[tuple[str, str]],
    source_text: str = "",
) -> str:
    """Deterministically apply explicit ``src = dst`` glossary mappings post-translation."""
    if not translated or not entries:
        return translated
    result = translated
    ordered = sorted(entries, key=lambda pair: len(pair[0]), reverse=True)
    src_folded = source_text.casefold() if source_text else ""
    for src, dst in ordered:
        if not src:
            continue
        if dst:
            replacement = dst
        else:
            # Bare term: restore canonical casing only if the source actually contained it.
            if src_folded and src.casefold() not in src_folded:
                continue
            replacement = src
        escaped = re.escape(src)
        if _ASCII_TERM_RE.fullmatch(src):
            pattern = re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)
        else:
            pattern = re.compile(escaped, re.IGNORECASE)
        result = pattern.sub(lambda _match, rep=replacement: rep, result)
    return result


def _encode_tokens(tokenizer: object, text: str) -> list[str]:
    encode = getattr(tokenizer, "encode", None)
    if encode is None:
        raise TypeError("tokenizer must provide an encode() method")
    try:
        encoded = encode(text, add_special_tokens=False)
    except TypeError:
        encoded = encode(text)
    if hasattr(encoded, "tokens"):
        return list(encoded.tokens)
    if isinstance(encoded, (list, tuple)):
        return [str(tok) for tok in encoded]
    raise TypeError("tokenizer.encode() returned an unsupported object")


def _token_to_id(tokenizer: object, token: str) -> int | None:
    fn = getattr(tokenizer, "token_to_id", None)
    if fn is None:
        return None
    try:
        return fn(token)
    except Exception:
        return None


def _has_token(tokenizer: object, token: str) -> bool:
    return _token_to_id(tokenizer, token) is not None


def _decode_ids(tokenizer: object, ids: Sequence[int], *, skip_special_tokens: bool = True) -> str:
    decode = getattr(tokenizer, "decode", None)
    if decode is None:
        return ""
    try:
        return str(decode(list(ids), skip_special_tokens=skip_special_tokens))
    except TypeError:
        return str(decode(list(ids)))


def _strip_causal_controls(text: str) -> str:
    out = text
    for tok in _CAUSAL_CONTROL_TOKENS:
        if tok in out:
            out = out.replace(tok, "")
    return out


def _decode_tokens(tokenizer: object, tokens: Sequence[str], *, strip_prefix: str = "") -> str:
    cleaned = list(tokens)
    if strip_prefix and cleaned and cleaned[0] == strip_prefix:
        cleaned = cleaned[1:]
    cleaned = [t for t in cleaned if t not in _SEQ2SEQ_SPECIAL_TOKENS]
    if not cleaned:
        return ""
    decode_tokens_fn = getattr(tokenizer, "decode_tokens", None)
    if callable(decode_tokens_fn):
        return str(decode_tokens_fn(cleaned)).strip()
    convert_fn = getattr(tokenizer, "convert_tokens_to_string", None)
    if callable(convert_fn):
        return str(convert_fn(cleaned)).strip()
    token_to_id = getattr(tokenizer, "token_to_id", None)
    decode = getattr(tokenizer, "decode", None)
    if callable(token_to_id) and callable(decode):
        ids = []
        all_mapped = True
        for tok in cleaned:
            tid = _token_to_id(tokenizer, tok)
            if tid is None:
                all_mapped = False
                break
            ids.append(tid)
        if all_mapped and ids:
            return _decode_ids(tokenizer, ids).strip()
    return "".join(cleaned).replace("▁", " ").strip()


def _load_tokenizer(model_dir: Path) -> object:
    tok_json = model_dir / "tokenizer.json"
    if tok_json.is_file():
        from tokenizers import Tokenizer

        return Tokenizer.from_file(str(tok_json))
    raise RuntimeError(
        f"本地翻译模型目录 {model_dir.name} 缺少 tokenizer.json，无法加载分词器"
    )


def _add_cuda_dll_directories() -> None:
    """Let ctranslate2 find cuBLAS/cuDNN from ``nvidia-*-cu12`` wheels on Windows."""
    if sys.platform != "win32":
        return
    for base in {Path(p) for p in sys.path if p.endswith("site-packages")}:
        for directory in base.glob("nvidia/*/bin"):
            dir_str = str(directory)
            try:
                os.add_dll_directory(dir_str)
            except OSError:
                pass
            current_path = os.environ.get("PATH", "")
            if dir_str not in current_path.split(os.pathsep):
                os.environ["PATH"] = dir_str + os.pathsep + current_path


def _resolve_ct2_device(requested: str) -> tuple[str, str]:
    dev = (requested or "auto").strip().lower() or "auto"
    if dev in ("mps", "coreml"):
        # CTranslate2 uses Apple Accelerate AMX on arm64 CPU rather than MPS.
        return "cpu", "int8"
    if dev == "auto":
        if getattr(sys, "frozen", False) or sys.platform == "darwin":
            dev = "cpu"
        else:
            try:
                _add_cuda_dll_directories()
                import ctranslate2

                dev = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                dev = "cpu"
    if dev == "cuda" and sys.platform != "darwin":
        _add_cuda_dll_directories()
        return "cuda", "default"
    return "cpu", "int8"


class LocalCT2Translator(Translator):
    """Pure-local CTranslate2 translation engine (Seq2Seq int8 & Causal int8)."""

    supports_draft: bool = True

    def __init__(
        self,
        model: str = "auto",
        target_language: str = "中文",
        *,
        device: str = "auto",
        style: str = "live",
        glossary: str = "",
        models_root: Path | None = None,
        arch: str | None = None,
        ct2_engine: object | None = None,
        tokenizer: object | None = None,
        model_meta: dict | None = None,
        inter_threads: int = 1,
        intra_threads: int | None = None,
        max_history_turns: int | None = None,
        max_decoding_length: int = 128,
        max_generation_length: int = 256,
    ) -> None:
        self._target_language = target_language or "中文"
        self._style = (style or "live").strip().lower()
        self._glossary_raw = glossary or ""
        self._glossary_entries = parse_glossary(self._glossary_raw)
        self._max_history_turns_override = (
            None if max_history_turns is None else max(0, int(max_history_turns))
        )
        self._max_decoding_length = max(16, int(max_decoding_length))
        self._max_generation_length = max(16, int(max_generation_length))
        self._inter_threads = max(1, int(inter_threads))
        self._intra_threads = (
            default_intra_threads() if intra_threads is None else max(1, int(intra_threads))
        )
        self._closed = threading.Event()
        self._model_dir: Path | None = None

        meta: dict = dict(model_meta or {})
        if ct2_engine is None or tokenizer is None:
            model_dir, resolved_meta = resolve_local_model(
                model, device=device, root=models_root
            )
            self._model_dir = model_dir
            meta = {**resolved_meta, **meta}

        resolved_arch = (arch or meta.get("arch") or "").strip().lower()
        if not resolved_arch:
            resolved_arch = (
                "causal"
                if ct2_engine is not None and hasattr(ct2_engine, "generate_tokens")
                else "seq2seq"
            )
        if resolved_arch not in ("seq2seq", "causal"):
            raise ValueError(f"不支持的本地翻译架构: {resolved_arch}")
        self._arch = resolved_arch
        self._meta = meta
        self.model_name = str(meta.get("name") or model)

        if tokenizer is not None:
            self._tokenizer = tokenizer
        else:
            assert self._model_dir is not None
            self._tokenizer = _load_tokenizer(self._model_dir)

        if ct2_engine is not None:
            self._engine = ct2_engine
            self._device = device
        else:
            import ctranslate2

            assert self._model_dir is not None
            ct2_device, compute_type = _resolve_ct2_device(device)
            cls = ctranslate2.Generator if self._arch == "causal" else ctranslate2.Translator
            log.info(
                "加载本地翻译模型 %s (%s @ %s/%s, intra=%d)",
                self.model_name,
                self._arch,
                ct2_device,
                compute_type,
                self._intra_threads,
            )
            try:
                self._engine = cls(
                    str(self._model_dir),
                    device=ct2_device,
                    compute_type=compute_type,
                    inter_threads=self._inter_threads,
                    intra_threads=self._intra_threads,
                )
            except (RuntimeError, OSError) as error:
                if ct2_device != "cuda":
                    raise
                log.warning(
                    "本地翻译模型 CUDA 初始化失败 (%s)，回退到 CPU (int8)",
                    type(error).__name__,
                )
                ct2_device, compute_type = "cpu", "int8"
                self._engine = cls(
                    str(self._model_dir),
                    device=ct2_device,
                    compute_type=compute_type,
                    inter_threads=self._inter_threads,
                    intra_threads=self._intra_threads,
                )
            self._device = ct2_device

        self._use_nllb = self._detect_nllb()
        self._prompt_template = self._resolve_prompt_template()
        self._causal_system = self._build_causal_system_prompt()
        self._static_system_tokens = (
            _encode_tokens(
                self._tokenizer,
                self._build_static_system_prompt(self._causal_system),
            )
            if self._arch == "causal"
            else []
        )
        self._supports_static_prompt = self._check_supports_static_prompt()
        self._fallback_lock = threading.Lock()

    def _check_supports_static_prompt(self) -> bool:
        if self._arch != "causal" or self._engine is None:
            return False
        gen_fn = getattr(self._engine, "generate_tokens", None)
        if not callable(gen_fn):
            return False
        try:
            params = inspect.signature(gen_fn).parameters
        except (TypeError, ValueError):
            return False
        return "static_prompt" in params and "cache_static_prompt" in params

    def _fallback_to_cpu(self, error: Exception) -> bool:
        """Recover from lazy CUDA runtime failures (e.g. missing libcublas.so.12)."""
        with self._fallback_lock:
            if self._closed.is_set() or self._device != "cuda" or self._model_dir is None:
                return False
            import ctranslate2

            cls = ctranslate2.Generator if self._arch == "causal" else ctranslate2.Translator
            log.warning(
                "本地翻译模型 CUDA 推理失败 (%s)，自动回退到 CPU (int8)",
                type(error).__name__,
            )
            self._engine = cls(
                str(self._model_dir),
                device="cpu",
                compute_type="int8",
                inter_threads=self._inter_threads,
                intra_threads=self._intra_threads,
            )
            self._device = "cpu"
            self._supports_static_prompt = self._check_supports_static_prompt()
            return True

    @property
    def arch(self) -> str:
        return self._arch

    @property
    def prompt_template(self) -> str:
        return self._prompt_template

    def _resolve_prompt_template(self) -> str:
        if self._arch != "causal":
            return ""
        raw = str(
            self._meta.get("prompt_template") or self._meta.get("lang_scheme") or ""
        ).strip().lower()
        if raw in ("hunyuan", "hy-mt", "hy_mt", "hy-mt3", "hy_mt3"):
            return "hunyuan"
        if raw in ("qwen3_nothink", "qwen3-nothink", "qwen3", "qwen3.5", "qwen3_5"):
            return "qwen3_nothink"
        if raw == "chatml":
            return "chatml"
        if _has_token(self._tokenizer, "<｜hy_User｜>") or _has_token(
            self._tokenizer, "<｜hy_Assistant｜>"
        ):
            return "hunyuan"
        name_repo = " ".join(
            str(x or "")
            for x in (self.model_name, self._meta.get("repo"), self._meta.get("base_model"))
        ).lower()
        if any(k in name_repo for k in ("hunyuan", "hy-mt", "hy_mt", "hymt")):
            return "hunyuan"
        if any(k in name_repo for k in ("qwen3.5", "qwen3_5", "qwen35", "qwen3-", "qwen3_")):
            return "qwen3_nothink"
        return "chatml"

    def _build_static_system_prompt(self, system: str) -> str:
        if self._prompt_template == "hunyuan":
            return f"<｜hy_begin▁of▁sentence｜>{system}<｜hy_place▁holder▁no▁3｜>"
        return f"<|im_start|>system\n{system}<|im_end|>\n"

    def _detect_nllb(self) -> bool:
        if self._arch != "seq2seq":
            return False
        scheme = str(self._meta.get("lang_scheme") or "").strip().lower()
        if scheme == "nllb":
            return True
        if scheme == "opus":
            return False
        name_repo = f"{self.model_name} {self._meta.get('repo', '')}".lower()
        if "nllb" in name_repo:
            return True
        return _has_token(self._tokenizer, "eng_Latn") and _has_token(self._tokenizer, "zho_Hans")

    def _build_causal_system_prompt(self) -> str:
        target = _normalize_target_language(self._target_language)
        template = STYLE_PROMPTS.get(self._style, STYLE_PROMPTS["live"])
        prompt = template.format(target=target)
        glossary_block = format_glossary_prompt(self._glossary_raw)
        if glossary_block:
            prompt = f"{prompt}\n\n{glossary_block}"
        return prompt

    def build_causal_prompt(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        *,
        inflight_prev: tuple[str, str] | None = None,
    ) -> str:
        system = self._causal_system
        if inflight_prev is not None:
            prev_lang, prev_src = inflight_prev
            prev_tag = f"[{prev_lang}] {prev_src}" if prev_lang else prev_src
            system = (
                f"{system}\n\n"
                f"紧邻上一句原文（正在翻译中，仅供上下文衔接，不要翻译它）：{prev_tag}"
            )
        parts = [self._build_static_system_prompt(system)]
        parts.append(
            self._build_causal_turn_prompt(
                text, source_language=source_language, history=history
            )
        )
        return "".join(parts)

    def _translate_seq2seq(self, text: str, source_language: str = "") -> str:
        engine = self._engine
        if self._closed.is_set() or engine is None:
            raise RuntimeError("本地翻译引擎已关闭")
        src_tokens = _encode_tokens(self._tokenizer, text)
        target_prefix = None
        tgt_code = ""
        if self._use_nllb:
            src_code = to_nllb_code(source_language) or _guess_source_nllb(text)
            tgt_code = to_nllb_code(self._target_language, fallback="zho_Hans")
            if not src_tokens or src_tokens[0] != src_code:
                src_tokens = [src_code, *src_tokens]
            if _has_token(self._tokenizer, "</s>") and (not src_tokens or src_tokens[-1] != "</s>"):
                src_tokens.append("</s>")
            target_prefix = [[tgt_code]]
        elif _has_token(self._tokenizer, "</s>") and (not src_tokens or src_tokens[-1] != "</s>"):
            src_tokens.append("</s>")

        kwargs = {
            "beam_size": 1,
            "max_decoding_length": self._max_decoding_length,
        }
        if target_prefix is not None:
            kwargs["target_prefix"] = target_prefix
        try:
            results = engine.translate_batch([src_tokens], **kwargs)
        except (RuntimeError, OSError) as error:
            if not self._fallback_to_cpu(error):
                raise
            engine = self._engine
            if self._closed.is_set() or engine is None:
                raise RuntimeError("本地翻译引擎已关闭") from error
            results = engine.translate_batch([src_tokens], **kwargs)
        if not results or not results[0].hypotheses:
            return ""
        decoded = _decode_tokens(
            self._tokenizer, results[0].hypotheses[0], strip_prefix=tgt_code
        )
        if self._glossary_entries:
            decoded = apply_glossary_substitutions(
                decoded, self._glossary_entries, source_text=text
            )
        return decoded.strip()

    def _causal_stop_tokens(self) -> list[str]:
        candidates = (
            _HUNYUAN_STOP_TOKENS
            if self._prompt_template == "hunyuan"
            else _CAUSAL_STOP_TOKENS
        )
        if hasattr(self._tokenizer, "token_to_id"):
            present = [tok for tok in candidates if _has_token(self._tokenizer, tok)]
            if present:
                return present
        if self._prompt_template == "hunyuan":
            return ["<｜hy_place▁holder▁no▁2｜>", "<｜hy_place▁holder▁no▁8｜>"]
        return ["<|im_end|>", "<|endoftext|>"]

    def _history_window(self) -> int:
        if self._max_history_turns_override is not None:
            return self._max_history_turns_override
        # On CPU, dynamic history turns are not KV-cached across calls; cap to 1 turn
        # to preserve immediate pronoun/term coherence without 2x-3x prefill inflation.
        return 1 if self._device == "cpu" else 3

    def _build_causal_turn_prompt(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
    ) -> str:
        window = self._history_window()
        recent = list(history or [])[-window:] if window > 0 else []
        parts = []
        if self._prompt_template == "hunyuan":
            for hist_lang, hist_src, hist_dst in recent:
                hist_user = f"[{hist_lang}] {hist_src}" if hist_lang else hist_src
                parts.append(
                    f"<｜hy_User｜>{hist_user}<｜hy_Assistant｜>{hist_dst}<｜hy_place▁holder▁no▁2｜>"
                )
            user_msg = f"[{source_language}] {text}" if source_language else text
            parts.append(f"<｜hy_User｜>{user_msg}<｜hy_Assistant｜>")
            return "".join(parts)
        nothink_prefix = "<think>\n\n</think>\n" if self._prompt_template == "qwen3_nothink" else ""
        for hist_lang, hist_src, hist_dst in recent:
            hist_user = f"[{hist_lang}] {hist_src}" if hist_lang else hist_src
            parts.append(f"<|im_start|>user\n{hist_user}<|im_end|>\n")
            parts.append(f"<|im_start|>assistant\n{nothink_prefix}{hist_dst}<|im_end|>\n")
        user_msg = f"[{source_language}] {text}" if source_language else text
        parts.append(f"<|im_start|>user\n{user_msg}<|im_end|>\n<|im_start|>assistant\n{nothink_prefix}")
        return "".join(parts)

    def _translate_causal_stream(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        *,
        on_delta: Callable[[str], None] | None = None,
        inflight_prev: tuple[str, str] | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        try:
            return self._run_causal_stream(
                text,
                source_language=source_language,
                history=history,
                on_delta=on_delta,
                inflight_prev=inflight_prev,
                cancel=cancel,
            )
        except (RuntimeError, OSError) as error:
            if self._closed.is_set() or not self._fallback_to_cpu(error):
                raise
            return self._run_causal_stream(
                text,
                source_language=source_language,
                history=history,
                on_delta=on_delta,
                inflight_prev=inflight_prev,
                cancel=cancel,
            )

    def _effective_max_generation_length(self, text: str) -> int:
        cap = self._max_generation_length
        if cap < 128:
            return cap
        try:
            src_tok_len = len(_encode_tokens(self._tokenizer, text))
        except Exception:
            return cap
        return min(cap, max(64, int(src_tok_len * 3.5) + 32))

    def _run_causal_stream(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        *,
        on_delta: Callable[[str], None] | None = None,
        inflight_prev: tuple[str, str] | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        engine = self._engine
        if self._closed.is_set() or engine is None:
            raise RuntimeError("本地翻译引擎已关闭")
        if cancel is not None and cancel.is_set():
            return ""
        use_static_cache = (
            self._supports_static_prompt
            and inflight_prev is None
            and bool(self._static_system_tokens)
        )
        if use_static_cache:
            prompt = self._build_causal_turn_prompt(
                text, source_language=source_language, history=history
            )
        else:
            prompt = self.build_causal_prompt(
                text,
                source_language=source_language,
                history=history,
                inflight_prev=inflight_prev,
            )
        prompt_tokens = _encode_tokens(self._tokenizer, prompt)
        stop_tokens = self._causal_stop_tokens()
        stop_set = set(stop_tokens)

        stripper = _ThinkStripper()
        generated_ids: list[int] = []
        generated_tokens: list[str] = []
        emitted_raw_len = 0
        last_visible = ""
        can_decode_ids = callable(getattr(self._tokenizer, "decode", None))

        gen_kwargs = {
            "max_length": self._effective_max_generation_length(text),
            "sampling_topk": 1,
            "repetition_penalty": 1.05,
            "end_token": stop_tokens,
            "callback": lambda _step: self._closed.is_set()
            or (cancel is not None and cancel.is_set()),
        }
        if use_static_cache:
            gen_kwargs["static_prompt"] = self._static_system_tokens
            gen_kwargs["cache_static_prompt"] = True
        steps = engine.generate_tokens(prompt_tokens, **gen_kwargs)
        for step in steps:
            if self._closed.is_set() or (cancel is not None and cancel.is_set()):
                break
            token_str = getattr(step, "token", "")
            if token_str in stop_set:
                break
            token_id = getattr(step, "token_id", None)
            if can_decode_ids and isinstance(token_id, int):
                generated_ids.append(token_id)
                # Keep <think> and </think> intact even when registered as special tokens.
                decoded = _strip_causal_controls(
                    _decode_ids(self._tokenizer, generated_ids, skip_special_tokens=False)
                )
                # Hold incomplete multi-byte UTF-8 replacement tails until next byte token arrives.
                stable = decoded.rstrip("\ufffd")
                if len(stable) > emitted_raw_len:
                    chunk = stable[emitted_raw_len:]
                    emitted_raw_len = len(stable)
                    visible = stripper.feed(chunk).lstrip()
                    if on_delta is not None and visible != last_visible:
                        if visible or last_visible:
                            last_visible = visible
                            on_delta(visible)
            elif token_str:
                generated_tokens.append(str(token_str))
                decoded = _strip_causal_controls(
                    _decode_tokens(self._tokenizer, generated_tokens)
                )
                if len(decoded) > emitted_raw_len:
                    chunk = decoded[emitted_raw_len:]
                    emitted_raw_len = len(decoded)
                    visible = stripper.feed(chunk).lstrip()
                    if on_delta is not None and visible != last_visible:
                        if visible or last_visible:
                            last_visible = visible
                            on_delta(visible)

        if self._closed.is_set():
            raise RuntimeError("本地翻译引擎已关闭")
        if cancel is not None and cancel.is_set():
            return ""
        return strip_think(stripper.finish())

    def translate(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
    ) -> str:
        cleaned = (text or "").strip()
        if not cleaned:
            return ""
        if self._arch == "seq2seq":
            return self._translate_seq2seq(cleaned, source_language=source_language)
        return self._translate_causal_stream(
            cleaned, source_language=source_language, history=history, on_delta=None
        )

    def translate_stream(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        *,
        on_delta: Callable[[str], None] | None = None,
        inflight_prev: tuple[str, str] | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        cleaned = (text or "").strip()
        if not cleaned:
            return ""
        if cancel is not None and cancel.is_set():
            return ""
        if self._arch == "seq2seq":
            result = self._translate_seq2seq(cleaned, source_language=source_language)
            if on_delta is not None and result and not (cancel is not None and cancel.is_set()):
                on_delta(result)
            return result
        return self._translate_causal_stream(
            cleaned,
            source_language=source_language,
            history=history,
            on_delta=on_delta,
            inflight_prev=inflight_prev,
            cancel=cancel,
        )

    def close(self) -> None:
        self._closed.set()
        engine = self._engine
        self._engine = None
        close_fn = getattr(engine, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                log.debug("关闭本地翻译引擎失败", exc_info=True)
