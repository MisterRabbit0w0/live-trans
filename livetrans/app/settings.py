"""A single settings draft shared by every settings page."""
from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import asdict
from math import isfinite
from urllib.parse import urlsplit

from ..config import AppConfig
from ..languages import TARGET_LANGUAGES

_ACCENT = re.compile(r"#[0-9a-fA-F]{6}")
_TRANSLATE_STYLES = ("live", "meeting", "literal")
_TRANSLATE_BACKENDS = ("openai", "local", "hybrid")
_TRANSLATE_LOCAL_DEVICES = ("auto", "cpu", "cuda")


def validate_config(cfg: AppConfig) -> dict[str, str]:
    errors = {}

    def required(key, value, message="请填写此项"):
        if not value.strip():
            errors[key] = message

    def endpoint(key, value):
        try:
            url = urlsplit(value)
            port = url.port
            valid = (
                url.scheme in ("http", "https")
                and bool(url.hostname)
                and (port is None or port > 0)
                and not url.username
                and not url.password
            )
        except ValueError:
            valid = False
        if not valid:
            errors[key] = "请输入有效的 HTTP 或 HTTPS 服务地址（凭据请填入密钥栏）"

    if cfg.audio_source_mode not in ("system", "process"):
        errors["audio_source_mode"] = "请选择声音来源"
    if cfg.audio_source_mode == "process":
        required("audio_process_name", cfg.audio_process_name, "请选择或输入目标进程名")
    if cfg.asr.backend == "cloud":
        endpoint("asr.cloud_base_url", cfg.asr.cloud_base_url)
        required("asr.cloud_model", cfg.asr.cloud_model)
    elif cfg.asr.backend == "local":
        required("asr.model", cfg.asr.model)
        if cfg.asr.device not in ("auto", "cuda", "mps", "cpu"):
            errors["asr.device"] = "请选择计算设备"
        if cfg.asr.runtime.strip():
            from ..stt import resolve_interpreter

            try:
                resolve_interpreter(cfg.asr.runtime.strip())
            except OSError:
                errors["asr.runtime"] = "找不到该 Python 环境，请填写环境目录或解释器路径"
    else:
        errors["asr.backend"] = "请选择识别方式"
    translate_backend = getattr(cfg.translate, "backend", "openai")
    if translate_backend not in _TRANSLATE_BACKENDS:
        errors["translate.backend"] = "请选择有效的翻译方式"
    if getattr(cfg.translate, "local_device", "auto") not in _TRANSLATE_LOCAL_DEVICES:
        errors["translate.local_device"] = "请选择计算设备"
    if getattr(cfg.translate, "enabled", True):
        if translate_backend in ("openai", "hybrid"):
            endpoint("translate.base_url", cfg.translate.base_url)
            required("translate.model", cfg.translate.model)
        if translate_backend in ("local", "hybrid"):
            required("translate.local_model", getattr(cfg.translate, "local_model", "auto"))
        required("translate.target_language", cfg.translate.target_language)
    if getattr(cfg.translate, "style", "live") not in _TRANSLATE_STYLES:
        errors["translate.style"] = "请选择有效的翻译风格"
    for key, value, low, high in (
        ("vad_silence_ms", cfg.vad_silence_ms, 250, 1000),
        ("vad_max_segment_s", cfg.vad_max_segment_s, 1, 30),
        ("vad_min_speech_ms", cfg.vad_min_speech_ms, 50, 1000),
        ("vad_threshold", cfg.vad_threshold, 0.05, 0.95),
        ("subtitle.font_size", cfg.subtitle.font_size, 10, 48),
        ("subtitle.max_lines", cfg.subtitle.max_lines, 1, 10),
        ("subtitle.opacity", cfg.subtitle.opacity, 0, 1),
        ("subtitle.width", cfg.subtitle.width, 300, 2400),
        ("record.summary_max_chars", cfg.record.summary_max_chars, 1000, 2_000_000),
    ):
        if not low <= value <= high:
            errors[key] = f"请输入 {low}–{high} 之间的数值"
    if cfg.vad_min_speech_ms > cfg.vad_max_segment_s * 1000:
        errors["vad_min_speech_ms"] = "最短语音不能长于最长句子"
    if cfg.ui.theme not in ("system", "light", "dark"):
        errors["ui.theme"] = "请选择外观主题"
    if cfg.ui.accent != "system" and not _ACCENT.fullmatch(cfg.ui.accent):
        errors["ui.accent"] = "请选择强调色"
    return errors


def engine_config(cfg: AppConfig) -> dict:
    """Active engine inputs, grouped by the part of a running session they rebuild.

    Only ``transcribe`` changes restart the session; ``vad``, ``translate``, and
    ``record`` apply in place via ``reconfigure()``.
    """
    data = asdict(cfg)
    data.pop("subtitle")
    data.pop("ui")
    translate = data.pop("translate")
    record = data.pop("record")
    vad = {
        key: data.pop(key)
        for key in (
            "vad_silence_ms",
            "vad_max_segment_s",
            "vad_min_speech_ms",
            "vad_threshold",
            "audio_gain_enabled",
        )
    }
    if cfg.audio_source_mode == "system":
        data.pop("audio_process_name")
    else:
        data.pop("audio_device")
    if cfg.asr.backend == "local":
        for key in ("cloud_base_url", "cloud_api_key", "cloud_model"):
            data["asr"].pop(key, None)
        vad["live_draft"] = data["asr"].pop("live_draft")
    else:
        for key in ("model", "device", "runtime", "live_draft"):
            data["asr"].pop(key, None)
    translate_backend = getattr(cfg.translate, "backend", "openai")
    if translate_backend == "openai":
        for key in ("local_model", "local_device", "draft_translate"):
            translate.pop(key, None)
    elif translate_backend == "local":
        for key in ("base_url", "api_key", "model"):
            translate.pop(key, None)
    return {"transcribe": data, "vad": vad, "translate": translate, "record": record}


class SettingsStore:
    def __init__(self, cfg: AppConfig, on_change=lambda: None):
        self.on_change = on_change
        self._saved = asdict(cfg)
        self._draft = deepcopy(self._saved)
        self._errors: dict[str, str] = {}
        self._input_errors: dict[str, str] = {}

    @property
    def draft(self):
        return deepcopy(self._draft)

    @property
    def errors(self):
        return self._errors

    @property
    def dirty(self):
        return self._draft != self._saved or bool(self._input_errors)

    @property
    def targetLanguages(self):
        choices = [{"label": label, "value": value} for label, value, _ in TARGET_LANGUAGES]
        # Existing JSON can contain any natural-language name. Keep it selectable
        # without silently normalizing it or dropping it when another page edits.
        for data in (self._saved, self._draft):
            value = data["translate"]["target_language"]
            if value and not any(item["value"] == value for item in choices):
                choices.append({"label": value, "value": value})
        return choices

    def snapshot(self) -> dict:
        return {"draft": self.draft, "errors": dict(self._errors),
                "dirty": self.dirty, "targetLanguages": self.targetLanguages}

    def setValue(self, path, value):
        parts = path.split(".")
        obj = self._draft
        for part in parts[:-1]:
            if part not in obj or not isinstance(obj[part], dict):
                return
            obj = obj[part]
        key = parts[-1]
        if key not in obj or isinstance(obj[key], dict):
            return
        target_type = type(obj[key])
        try:
            if target_type is bool:
                if isinstance(value, bool):
                    parsed = value
                elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
                    parsed = value.strip().lower() == "true"
                else:
                    raise ValueError
            elif target_type is int:
                if isinstance(value, bool):
                    raise ValueError
                number = float(value)
                if not isfinite(number) or not number.is_integer():
                    raise ValueError
                parsed = int(number)
            elif target_type is float:
                if isinstance(value, bool):
                    raise ValueError
                number = float(value)
                if not isfinite(number):
                    raise ValueError
                parsed = number
            elif target_type is str:
                parsed = "" if value is None else str(value)
            else:
                parsed = target_type(value)
        except (TypeError, ValueError, OverflowError):
            if target_type is int:
                message = "请输入整数"
            elif target_type is bool:
                message = "请输入有效的开关值"
            else:
                message = "请输入有效数值"
            self._input_errors[path] = self._errors[path] = message
            self.on_change()
            return
        had_error = path in self._errors
        self._input_errors.pop(path, None)
        self._errors.pop(path, None)
        if obj[key] != parsed or had_error:
            obj[key] = parsed
            self.on_change()

    def discard(self):
        self._draft = deepcopy(self._saved)
        self._errors = {}
        self._input_errors = {}
        self.on_change()

    def candidate(self) -> AppConfig | None:
        data = deepcopy(self._draft)
        for section in (data, data["asr"], data["translate"]):
            for key, value in section.items():
                if isinstance(value, str):
                    section[key] = value.strip()
        cfg = AppConfig.from_dict(data)
        self._errors = validate_config(cfg) | self._input_errors
        self.on_change()
        return None if self._errors else cfg

    def commit(self, cfg: AppConfig):
        self._saved = asdict(cfg)
        self.discard()

    def sync_font(self, size: int):
        # A direct subtitle shortcut must not later be overwritten by a stale draft.
        previous_saved = self._saved["subtitle"]["font_size"]
        self._saved["subtitle"]["font_size"] = size
        self._draft["subtitle"]["font_size"] = size
        self._input_errors.pop("subtitle.font_size", None)
        self._errors.pop("subtitle.font_size", None)
        self.on_change()
        return previous_saved

    def sync_click_through(self, enabled: bool) -> bool:
        previous_saved = bool(self._saved["subtitle"].get("click_through", False))
        self._saved["subtitle"]["click_through"] = enabled
        self._draft["subtitle"]["click_through"] = enabled
        self._input_errors.pop("subtitle.click_through", None)
        self._errors.pop("subtitle.click_through", None)
        self.on_change()
        return previous_saved

    def sync_translation(self, enabled: bool) -> bool:
        previous_saved = bool(self._saved["translate"].get("enabled", True))
        self._saved["translate"]["enabled"] = enabled
        self._draft["translate"]["enabled"] = enabled
        self._input_errors.pop("translate.enabled", None)
        self._errors.pop("translate.enabled", None)
        self.on_change()
        return previous_saved

    def sync_record(self, enabled: bool) -> bool:
        previous_saved = bool(self._saved["record"].get("enabled", False))
        self._saved["record"]["enabled"] = enabled
        self._draft["record"]["enabled"] = enabled
        self._input_errors.pop("record.enabled", None)
        self._errors.pop("record.enabled", None)
        self.on_change()
        return previous_saved

    def restore_font_snapshot(self, size: int):
        """Restore the persisted font snapshot after a failed direct save."""
        self._saved["subtitle"]["font_size"] = size
        self.on_change()

    def restore_click_through_snapshot(self, enabled: bool):
        """Restore the persisted click-through snapshot after a failed direct save."""
        self._saved["subtitle"]["click_through"] = enabled
        self.on_change()

    def restore_translation_snapshot(self, enabled: bool):
        """Restore the persisted translation toggle after a failed direct save."""
        self._saved["translate"]["enabled"] = enabled
        self.on_change()

    def restore_record_snapshot(self, enabled: bool):
        """Restore the persisted record toggle after a failed direct save."""
        self._saved["record"]["enabled"] = enabled
        self.on_change()
