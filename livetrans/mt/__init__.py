"""Host-application machine translation boundary backed by standalone ``livetrans-mt``.

All local CTranslate2 engines, OpenAI-compatible SSE clients, model catalogs,
and SOV speculative draft stabilization live in ``packages/livetrans-mt``. This
subpackage only adds the LiveTrans session queue and ordered history stage.
"""
from __future__ import annotations

from livetrans_mt import (
    TARGET_LANGUAGES,
    LocalCT2Translator,
    LocalTranslateModelManager,
    MonotonicDraftStabilizer,
    OpenAICompatTranslator,
    SpeculativeDraftTranslator,
    TranslateModelMissing,
    TranslationHistory,
    Translator,
    classify_http_error,
    format_glossary_prompt,
    list_models,
    models,
    parse_glossary,
    probe_translation,
    strip_think,
    target_lang_code,
)

from .stage import TranslationStage, build_local_translator, build_translator

__all__ = [
    "LocalCT2Translator",
    "LocalTranslateModelManager",
    "MonotonicDraftStabilizer",
    "OpenAICompatTranslator",
    "SpeculativeDraftTranslator",
    "TARGET_LANGUAGES",
    "TranslateModelMissing",
    "TranslationHistory",
    "TranslationStage",
    "Translator",
    "build_local_translator",
    "build_translator",
    "classify_http_error",
    "format_glossary_prompt",
    "list_models",
    "models",
    "parse_glossary",
    "probe_translation",
    "strip_think",
    "target_lang_code",
]
