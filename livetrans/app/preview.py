"""Simulated session for ``--preview``; never touches audio, models or network.

``PreviewPipeline`` is a drop-in session factory with the same signature as
``Session``: ``factory(cfg, emit, cancel, **context)``. ``PreviewBackend``
replaces real device/app discovery while previewing.
"""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass

SAMPLES = (
    ("en", "The next session starts in five minutes.", "下一场将在五分钟后开始。"),
    ("ja", "次の議題に移りましょう。", "让我们进入下一个议题。"),
    ("en", "Sales grew twelve percent year over year.", "销售额同比增长了百分之十二。"),
    ("ja", "この機能は来週リリース予定です。", "该功能预计下周发布。"),
)

INTERVAL_S = 2.5
_DRAFT_STEP_S = 0.25
_PARTIAL_STEP_S = 0.15
_IDLE_STEP_S = 0.25


@dataclass(frozen=True)
class _Device:
    id: str
    label: str


@dataclass(frozen=True)
class _App:
    name: str
    label: str
    active: bool = False


class PreviewBackend:
    """Discovery stand-in so ``--preview`` never queries real audio devices."""

    name = "preview"
    default_device_label = "默认输出设备（模拟数据）"
    system_hint = "预览模式不采集声音，以下为模拟数据。"
    app_hint = "预览模式不采集声音，以下为模拟数据。"

    def list_devices(self):
        return [_Device("preview-device", "预览扬声器（模拟数据）")]

    def list_apps(self):
        return [_App("preview.exe", "预览进程", True)]


def _split_chunks(text: str, parts: int = 3) -> list[str]:
    if not text or parts <= 1 or len(text) <= parts:
        return [text] if text else []
    step = max(1, len(text) // parts)
    out = []
    for idx in range(1, parts):
        prefix = text[: idx * step].strip()
        if prefix and prefix != text and (not out or out[-1] != prefix):
            out.append(prefix)
    out.append(text)
    return out


class PreviewPipeline:
    def __init__(self, cfg, emit, cancel, **context):
        self._cfg = cfg
        self._emit, self._cancel = emit, cancel
        self._ids = context.get("ids") or itertools.count(1)
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._translate_enabled = bool(getattr(cfg.translate, "enabled", True))
        self._draft_translate = bool(getattr(cfg.translate, "draft_translate", True))
        self._live_draft = bool(getattr(cfg.asr, "live_draft", True))
        self._index = 0

    def start(self, paused=False):
        if paused:
            self._paused.set()
        self._emit({
            "kind": "started",
            "device": "预览音频（模拟数据）",
            "model": "preview-asr",
            "paused": paused,
        })
        self._emit({
            "kind": "stage",
            "stage": "translate",
            "status": "ready" if self._translate_enabled else "off",
        })
        threading.Thread(target=self._produce, name="livetrans-preview", daemon=True).start()

    def _produce(self):
        speech_levels = ((-20.0, 0.82), (-15.5, 0.94), (-18.0, 0.88))
        while not self._cancel.is_set():
            if self._paused.is_set():
                if self._cancel.wait(_IDLE_STEP_S):
                    return
                continue
            language, original, translation = SAMPLES[self._index % len(SAMPLES)]
            self._index += 1

            # Emit realistic speech levels and progressive live bilingual drafts while speaking.
            draft_chunks = _split_chunks(original, parts=3)
            draft_trans_chunks = _split_chunks(translation, parts=3)
            for idx, chunk in enumerate(draft_chunks):
                if self._cancel.wait(_DRAFT_STEP_S):
                    return
                if self._paused.is_set():
                    break
                rms_db, vad_prob = speech_levels[idx % len(speech_levels)]
                self._emit({
                    "kind": "level",
                    "rms_db": rms_db,
                    "vad_prob": vad_prob,
                    "in_speech": True,
                })
                with self._lock:
                    live_draft = self._live_draft
                    translate_enabled = self._translate_enabled
                    draft_translate = self._draft_translate
                if live_draft and idx < len(draft_chunks) - 1:
                    committed = draft_chunks[idx - 1] if idx > 0 else ""
                    unstable = chunk[len(committed) :].strip() if committed else chunk
                    self._emit({
                        "kind": "draft",
                        "original": chunk,
                        "language": language,
                        "committed": committed,
                        "unstable": unstable,
                    })
                    if (
                        translate_enabled
                        and draft_translate
                        and idx < len(draft_trans_chunks) - 1
                    ):
                        self._emit({
                            "kind": "draft_translation",
                            "translation": draft_trans_chunks[idx],
                        })

            if self._paused.is_set() or self._cancel.is_set():
                continue

            entry = next(self._ids)
            self._emit({"kind": "entry", "id": entry, "original": original, "language": language})
            self._emit({"kind": "level", "rms_db": -48.0, "vad_prob": 0.06, "in_speech": False})

            with self._lock:
                translate_enabled = self._translate_enabled
            if translate_enabled:
                partial_chunks = _split_chunks(translation, parts=3)
                for chunk in partial_chunks[:-1]:
                    if self._cancel.wait(_PARTIAL_STEP_S):
                        return
                    if self._paused.is_set():
                        break
                    self._emit({
                        "kind": "translation_partial",
                        "id": entry,
                        "translation": chunk,
                    })
                if not self._cancel.is_set():
                    self._emit({
                        "kind": "translation",
                        "id": entry,
                        "translation": translation,
                    })

            # Ambient silence gap between utterances.
            for _ in range(4):
                if self._cancel.wait(_IDLE_STEP_S):
                    return
                if not self._paused.is_set():
                    self._emit({
                        "kind": "level",
                        "rms_db": -52.0,
                        "vad_prob": 0.03,
                        "in_speech": False,
                    })

    def stop(self):
        self._cancel.set()

    def set_paused(self, paused):
        if paused:
            self._paused.set()
            self._emit({
                "kind": "draft",
                "original": "",
                "language": "",
                "committed": "",
                "unstable": "",
            })
            self._emit({"kind": "draft_translation", "translation": ""})
        else:
            self._paused.clear()

    def reconfigure(self, cfg):
        with self._lock:
            self._cfg = cfg
            prev_translate = self._translate_enabled
            self._translate_enabled = bool(getattr(cfg.translate, "enabled", True))
            self._draft_translate = bool(getattr(cfg.translate, "draft_translate", True))
            self._live_draft = bool(getattr(cfg.asr, "live_draft", True))
            translate_now = self._translate_enabled
        if translate_now != prev_translate:
            self._emit({
                "kind": "stage",
                "stage": "translate",
                "status": "ready" if translate_now else "off",
            })
