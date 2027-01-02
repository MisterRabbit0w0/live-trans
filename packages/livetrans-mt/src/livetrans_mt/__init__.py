"""Standalone real-time spoken machine translation SDK."""
from __future__ import annotations

from . import hardware, models
from .base import TranslationHistory, Translator
from .draft import MonotonicDraftStabilizer, SpeculativeDraftTranslator
from .languages import TARGET_LANGUAGES, target_lang_code
from .local_ct2 import NLLB_LANG_CODES, LocalCT2Translator, to_nllb_code
from .models import (
    CATALOG,
    LocalTranslateModelManager,
    LocalTranslateModelSpec,
    TranslateModelMissing,
    delete_local_model,
    download_local_model,
    installed_models,
    recommended_model,
    resolve_local_model,
    translate_models_dir,
)
from .openai_compat import (
    STYLE_PROMPTS,
    OpenAICompatTranslator,
    classify_http_error,
    format_glossary_prompt,
    list_models,
    parse_glossary,
    probe_translation,
    strip_think,
)

__all__ = [
    "CATALOG",
    "LocalCT2Translator",
    "LocalTranslateModelManager",
    "LocalTranslateModelSpec",
    "MonotonicDraftStabilizer",
    "NLLB_LANG_CODES",
    "OpenAICompatTranslator",
    "STYLE_PROMPTS",
    "SpeculativeDraftTranslator",
    "TARGET_LANGUAGES",
    "TranslateModelMissing",
    "TranslationHistory",
    "Translator",
    "classify_http_error",
    "delete_local_model",
    "download_local_model",
    "format_glossary_prompt",
    "hardware",
    "installed_models",
    "list_models",
    "models",
    "parse_glossary",
    "probe_translation",
    "recommended_model",
    "resolve_local_model",
    "strip_think",
    "target_lang_code",
    "to_nllb_code",
    "translate_models_dir",
]
