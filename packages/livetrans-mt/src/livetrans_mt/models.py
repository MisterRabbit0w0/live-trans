"""Local CTranslate2 translation model catalog, discovery, and download manager.

Models are stored under ``translate_models_dir()`` (``models_dir() / "translate"``),
mirroring ``livetrans/worker/models.py`` so both source checkouts and frozen
builds keep translation weights alongside ASR models. Loading never touches the
network; downloads are explicit and written atomically with a metadata marker.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import hardware as system
from .hardware import detect_free_vram_mb, models_dir

log = logging.getLogger(__name__)

MARKER = "livetrans-translate-model.json"
PROGRESS_INTERVAL = 0.5

CT2_ALLOW_PATTERNS = [
    "config.json",
    "model.bin",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocabulary.*",
    "shared_vocabulary.*",
    "source_vocabulary.*",
    "target_vocabulary.*",
    "*.spm",
    "sentencepiece.bpe.model",
    "vocab.json",
    "merges.txt",
    MARKER,
]


class TranslateModelMissing(RuntimeError):
    """The requested local translation model is not installed; ``str()`` is its name."""


class _DownloadCancelled(RuntimeError):
    """Internal cooperative cancellation signal during model download."""


@dataclass(frozen=True)
class LocalTranslateModelSpec:
    name: str
    label: str
    tier: str  # "fast" | "quality"
    arch: str  # "seq2seq" | "causal"
    size_hint: str
    languages: str
    repo: str
    src_langs: tuple[str, ...]
    tgt_langs: tuple[str, ...]
    prompt_template: str = ""
    lang_scheme: str = ""
    downloadable: bool = True


CATALOG: tuple[LocalTranslateModelSpec, ...] = (
    LocalTranslateModelSpec(
        name="ct2-nllb-200-distilled-600m",
        label="NLLB-200 多语极速",
        tier="fast",
        arch="seq2seq",
        size_hint="~620 MB",
        languages="多语互译 (200+ 语种)",
        repo="JustFrederik/nllb-200-distilled-600M-ct2-int8",
        src_langs=("*",),
        tgt_langs=("*",),
        lang_scheme="nllb",
        downloadable=True,
    ),
    LocalTranslateModelSpec(
        name="ct2-opus-en-zh",
        label="OPUS 英中极速（需手动导入）",
        tier="fast",
        arch="seq2seq",
        size_hint="~90 MB",
        languages="英 → 中 · 需转换为 CTranslate2 后导入",
        repo="",
        src_langs=("en",),
        tgt_langs=("zh",),
        lang_scheme="opus",
        downloadable=False,
    ),
    LocalTranslateModelSpec(
        name="ct2-hy-mt3-1.8b-mt",
        label="Hy-MT3-1.8B 专用同传（Colab 导入）",
        tier="quality",
        arch="causal",
        size_hint="~1.7 GB",
        languages="100+ 语种专用翻译底座 · 术语表 · 需 Colab 导出导入",
        repo="tencent/Hy-MT3-1.8B",
        src_langs=("*",),
        tgt_langs=("*",),
        prompt_template="hunyuan",
        lang_scheme="hunyuan",
        downloadable=False,
    ),
    LocalTranslateModelSpec(
        name="ct2-qwen3.5-0.8b-mt",
        label="Qwen3.5-0.8B 极速同传（Colab 导入）",
        tier="quality",
        arch="causal",
        size_hint="~720 MB",
        languages="2026 超轻口语同传 · 术语表 · 需 Colab 导出导入",
        repo="Qwen/Qwen3.5-0.8B",
        src_langs=("*",),
        tgt_langs=("*",),
        prompt_template="qwen3_nothink",
        lang_scheme="qwen3_nothink",
        downloadable=False,
    ),
    LocalTranslateModelSpec(
        name="ct2-qwen2.5-0.5b-mt",
        label="Qwen2.5-0.5B 口语同传（Colab 导入）",
        tier="quality",
        arch="causal",
        size_hint="~520 MB",
        languages="多语口语同传 · 支持术语表 · 需 Colab 导出导入",
        repo="ct2-qwen2.5-0.5b-mt",
        src_langs=("*",),
        tgt_langs=("*",),
        prompt_template="chatml",
        lang_scheme="chatml",
        downloadable=False,
    ),
)

CATALOG_BY_NAME: dict[str, LocalTranslateModelSpec] = {spec.name: spec for spec in CATALOG}

_GPU_VRAM_THRESHOLD_MB = 2_000
_GPU_ORDER = (
    "ct2-hy-mt3-1.8b-mt",
    "ct2-qwen3.5-0.8b-mt",
    "ct2-qwen2.5-0.5b-mt",
    "ct2-nllb-200-distilled-600m",
    "ct2-opus-en-zh",
)
_CPU_ORDER = (
    "ct2-nllb-200-distilled-600m",
    "ct2-opus-en-zh",
    "ct2-qwen3.5-0.8b-mt",
    "ct2-qwen2.5-0.5b-mt",
    "ct2-hy-mt3-1.8b-mt",
)


def translate_models_dir() -> Path:
    return models_dir() / "translate"


def _size_label(size: float) -> str:
    if size >= 1 << 30:
        return f"{size / (1 << 30):.1f} GB"
    return f"{max(size, 0) / (1 << 20):.0f} MB"


def _folder_size(path: Path, partial: bool = False) -> int:
    total = 0
    for file in path.rglob("*"):
        if file.is_file() and (partial or ".cache" not in file.relative_to(path).parts):
            try:
                total += file.stat().st_size
            except OSError:
                pass
    return total


def _writable(root: Path) -> bool:
    check = root
    while not check.exists() and check.parent != check:
        check = check.parent
    return os.access(check, os.W_OK)


def validate_model_name(name: str) -> str:
    cleaned = (name or "").strip()
    if (
        not cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or cleaned.startswith("/")
        or ":" in cleaned
        or "\x00" in cleaned
    ):
        raise ValueError(f"无效的翻译模型名 {name!r}")
    return cleaned


def folder(name: str, root: Path | None = None) -> Path:
    cleaned = validate_model_name(name)
    base = root or translate_models_dir()
    base_resolved = base.resolve()
    leaf = cleaned.replace("/", "--")
    candidate = (base_resolved / leaf).resolve()
    if candidate.parent != base_resolved:
        raise ValueError(f"无效的翻译模型名 {name!r}")
    return base / leaf


def _has_required_files(path: Path) -> bool:
    return (
        path.is_dir()
        and (path / "model.bin").is_file()
        and (path / "tokenizer.json").is_file()
    )


def write_marker_atomic(target: Path, payload: dict) -> None:
    marker = target / MARKER
    fd, temporary = tempfile.mkstemp(prefix=MARKER + ".", suffix=".tmp", dir=target)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, marker)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_marker(path: Path) -> dict | None:
    marker = path / MARKER
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    return data


def _infer_custom_metadata(path: Path) -> dict:
    """Infer arch and defaults for a Colab-exported CTranslate2 model without a marker."""
    arch = "seq2seq"
    lang_scheme = ""
    prompt_template = ""
    config_file = path / "config.json"
    if config_file.is_file():
        try:
            cfg = json.loads(config_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            cfg = {}
        if isinstance(cfg, dict):
            model_type = str(cfg.get("model_type") or "").lower()
            archs = " ".join(str(a) for a in (cfg.get("architectures") or [])).lower()
            combined = f"{model_type} {archs} {path.name.lower()}"
            if "nllb" in combined:
                arch = "seq2seq"
                lang_scheme = "nllb"
            elif any(k in combined for k in ("marian", "opus", "mbart", "m2m", "seq2seq")):
                arch = "seq2seq"
            elif (
                "forcausallm" in combined
                or any(
                    k in combined
                    for k in (
                        "hunyuan",
                        "hy-mt",
                        "hy_mt",
                        "hymt",
                        "qwen",
                        "llama",
                        "mistral",
                        "gemma",
                        "gpt",
                        "phi",
                    )
                )
                or cfg.get("is_encoder_decoder") is False
            ):
                arch = "causal"
                if any(k in combined for k in ("hunyuan", "hy-mt", "hy_mt", "hymt")):
                    prompt_template = "hunyuan"
                    lang_scheme = "hunyuan"
                elif any(
                    k in combined for k in ("qwen3.5", "qwen3_5", "qwen35", "qwen3-", "qwen3_")
                ):
                    prompt_template = "qwen3_nothink"
                    lang_scheme = "qwen3_nothink"
                else:
                    prompt_template = "chatml"
                    lang_scheme = "chatml"
    elif not (
        (path / "source_vocabulary.json").is_file() or (path / "shared_vocabulary.json").is_file()
    ):
        # CTranslate2 causal exports write vocabulary.json rather than source/shared vocab.
        if (path / "vocabulary.json").is_file():
            arch = "causal"
            prompt_template = "chatml"
            lang_scheme = "chatml"
    return {
        "name": path.name,
        "arch": arch,
        "format": "ctranslate2",
        "repo": "",
        "src_langs": ["*"],
        "tgt_langs": ["*"],
        "prompt_template": prompt_template,
        "lang_scheme": lang_scheme,
    }


def _build_marker_payload(name: str, repo: str, arch: str | None = None) -> dict:
    spec = CATALOG_BY_NAME.get(name)
    if spec is not None:
        return {
            "name": spec.name,
            "arch": spec.arch,
            "format": "ctranslate2",
            "repo": repo,
            "src_langs": list(spec.src_langs),
            "tgt_langs": list(spec.tgt_langs),
            "prompt_template": spec.prompt_template,
            "lang_scheme": spec.lang_scheme,
        }
    return {
        "name": name,
        "arch": arch or "seq2seq",
        "format": "ctranslate2",
        "repo": repo,
        "src_langs": ["*"],
        "tgt_langs": ["*"],
        "prompt_template": "chatml" if arch == "causal" else "",
        "lang_scheme": "chatml" if arch == "causal" else "",
    }


def is_installed(path: Path) -> bool:
    return read_marker(path) is not None and _has_required_files(path)


def installed_models(root: Path | None = None) -> list[dict]:
    base = root or translate_models_dir()
    items: list[dict] = []
    if not base.is_dir():
        return items
    for entry in sorted(base.iterdir()):
        if not entry.is_dir():
            continue
        meta = read_marker(entry)
        if meta is None:
            continue
        if _has_required_files(entry):
            items.append({
                "name": str(meta["name"]).strip(),
                "size": _folder_size(entry),
                "path": entry,
                "meta": meta,
            })
    return items


def _cuda_auto_allowed() -> bool:
    """Frozen builds omit CUDA runtime DLLs; never auto-select GPU there."""
    return not getattr(sys, "frozen", False)


def _detect_vram() -> int:
    if not _cuda_auto_allowed():
        return 0
    return detect_free_vram_mb()


def candidate_order(device: str = "auto", free_vram_mb: int | None = None) -> tuple[str, ...]:
    requested = (device or "auto").strip().lower() or "auto"
    if requested == "cuda":
        return _GPU_ORDER
    if requested == "cpu":
        return _CPU_ORDER
    if not _cuda_auto_allowed():
        return _CPU_ORDER
    vram = _detect_vram() if free_vram_mb is None else free_vram_mb
    return _GPU_ORDER if vram >= _GPU_VRAM_THRESHOLD_MB else _CPU_ORDER


def recommended_model(device: str = "auto", free_vram_mb: int | None = None) -> str:
    order = candidate_order(device=device, free_vram_mb=free_vram_mb)
    for name in order:
        spec = CATALOG_BY_NAME.get(name)
        if spec is not None and spec.downloadable:
            return name
    return order[0]


def repo_for(name: str) -> str:
    cleaned = validate_model_name(name)
    spec = CATALOG_BY_NAME.get(cleaned)
    if spec is not None:
        return spec.repo
    if "/" in cleaned:
        return cleaned
    known = ", ".join(CATALOG_BY_NAME)
    raise ValueError(f"未知翻译模型 {name}，可选择 {known} 或 组织/仓库名")


def resolve_local_model(
    model: str = "auto",
    *,
    device: str = "auto",
    root: Path | None = None,
    free_vram_mb: int | None = None,
) -> tuple[Path, dict]:
    """Resolve ``model`` to ``(directory, metadata)`` without touching the network.

    Supports:
    - ``"auto"``: selects the best installed model for ``device`` (quality on GPU,
      fast on CPU, or any other installed local translation model).
    - Custom local directory paths, absolute or relative (e.g. Colab-exported
      CTranslate2 directories).
    - Catalog IDs or Hugging Face ``org/repo`` names installed under ``root``.
    """
    raw = (model or "auto").strip() or "auto"
    if "\x00" in raw:
        raise ValueError(f"无效的翻译模型名 {model!r}")
    base = root or translate_models_dir()

    # Support pointing directly to a user-exported absolute directory.
    direct = Path(raw).expanduser()
    if direct.is_absolute():
        if not _has_required_files(direct):
            raise TranslateModelMissing(raw)
        meta = read_marker(direct) or _infer_custom_metadata(direct)
        return direct, meta

    if raw == "auto":
        order = candidate_order(device=device, free_vram_mb=free_vram_mb)
        for name in order:
            path = folder(name, base)
            if is_installed(path):
                meta = read_marker(path) or _build_marker_payload(name, repo_for(name))
                return path, meta
        # Fall back to any other installed local translation model (preferring newer v2 templates).
        others = installed_models(base)
        if others:
            priority = {"hunyuan": 0, "qwen3_nothink": 1, "chatml": 2}
            others.sort(
                key=lambda item: (
                    priority.get(str(item["meta"].get("prompt_template") or "").lower(), 3),
                    item["name"],
                )
            )
            first = others[0]
            return first["path"], first["meta"]
        raise TranslateModelMissing(recommended_model(device=device, free_vram_mb=free_vram_mb))

    if direct.is_dir() and _has_required_files(direct):
        resolved_dir = direct.resolve()
        meta = read_marker(resolved_dir) or _infer_custom_metadata(resolved_dir)
        return resolved_dir, meta

    path = folder(raw, base)
    if not is_installed(path):
        raise TranslateModelMissing(raw)
    meta = read_marker(path) or _infer_custom_metadata(path)
    return path, meta


def _remote_files(hub, repo: str, patterns: list[str]) -> tuple[list[str], int]:
    info = hub.HfApi().model_info(repo, files_metadata=True)
    files: list[str] = []
    total = 0
    for sibling in info.siblings or ():
        rfilename = getattr(sibling, "rfilename", "") or ""
        if not rfilename or rfilename.startswith("/") or ".." in Path(rfilename).parts:
            continue
        if any(fnmatch.fnmatch(rfilename, p) for p in patterns):
            files.append(rfilename)
            total += int(getattr(sibling, "size", 0) or 0)
    return files, total


def download_local_model(
    name: str,
    progress: Callable[[int, int], None] = lambda _done, _total: None,
    *,
    cancel: threading.Event | None = None,
    root: Path | None = None,
) -> Path:
    """Download ``name`` into ``translate_models_dir()`` and write an atomic marker."""
    cleaned = validate_model_name(name)
    spec = CATALOG_BY_NAME.get(cleaned)
    if spec is not None and not spec.downloadable:
        raise RuntimeError(
            f"模型 {cleaned} 暂不支持一键直连下载，请使用 Colab 导出后在设置中填写本地模型目录路径"
        )
    repo = repo_for(cleaned)
    if "/" not in repo:
        raise RuntimeError(
            f"模型 {cleaned} 暂无公开直连仓库，请使用 Colab 导出后在设置中填写本地模型目录路径"
        )
    if cancel is not None and cancel.is_set():
        raise _DownloadCancelled()

    base_dir = root or translate_models_dir()
    target = folder(cleaned, base_dir)
    target.mkdir(parents=True, exist_ok=True)
    (target / MARKER).unlink(missing_ok=True)

    xet_cache_dir = base_dir / ".cache" / "xet"
    xet_cache_dir.mkdir(parents=True, exist_ok=True)
    prev_xet_cache = os.environ.get("HF_XET_CACHE")
    os.environ["HF_XET_CACHE"] = str(xet_cache_dir)

    stop_progress = threading.Event()
    reporter: threading.Thread | None = None
    total = 0
    try:
        import huggingface_hub as hub

        if cancel is not None and cancel.is_set():
            raise _DownloadCancelled()
        files, total = _remote_files(hub, repo, CT2_ALLOW_PATTERNS)
        if not files:
            raise RuntimeError(f"{repo} 未包含可用的 CTranslate2 翻译模型文件")

        def report() -> None:
            while not stop_progress.wait(PROGRESS_INTERVAL):
                if cancel is not None and cancel.is_set():
                    return
                progress(_folder_size(target, partial=True), total)

        reporter = threading.Thread(
            target=report, name="livetrans-translate-model-progress", daemon=True
        )
        reporter.start()

        log.info("下载本地翻译模型 %s (%d files) → %s", repo, len(files), target)
        for filename in files:
            if cancel is not None and cancel.is_set():
                raise _DownloadCancelled()
            hub.hf_hub_download(repo, filename=filename, local_dir=target)
            if cancel is not None and cancel.is_set():
                raise _DownloadCancelled()
            progress(_folder_size(target, partial=True), total)
    finally:
        stop_progress.set()
        if reporter is not None:
            reporter.join()
        if prev_xet_cache is None:
            os.environ.pop("HF_XET_CACHE", None)
        else:
            os.environ["HF_XET_CACHE"] = prev_xet_cache

    if cancel is not None and cancel.is_set():
        raise _DownloadCancelled()

    if not _has_required_files(target):
        raise RuntimeError(
            f"{repo} 缺少 model.bin 或 tokenizer.json，不是支持的 CTranslate2 翻译模型"
        )

    shutil.rmtree(target / ".cache", ignore_errors=True)
    inferred = _infer_custom_metadata(target)
    payload = _build_marker_payload(cleaned, repo, arch=inferred.get("arch"))
    write_marker_atomic(target, payload)
    size = _folder_size(target)
    progress(size, max(total, size))
    return target


def delete_local_model(name: str, root: Path | None = None) -> None:
    target = folder(name, root)
    if target.is_dir():
        shutil.rmtree(target)


class LocalTranslateModelManager:
    """Loop-owned manager for built-in local CTranslate2 translation models."""

    def __init__(
        self,
        loop,
        on_change: Callable[[], None] = lambda: None,
        *,
        root: Path | None = None,
        download_fn: Callable[..., Path] = download_local_model,
        delete_fn: Callable[..., None] = delete_local_model,
        vram_fn: Callable[[], int] | None = None,
    ) -> None:
        self._loop = loop
        self.on_change = on_change
        self._root = root or translate_models_dir()
        self._download_fn = download_fn
        self._delete_fn = delete_fn
        self._vram_fn = vram_fn or _detect_vram
        self._state = "idle"  # idle | downloading | deleting
        self._error = ""
        self._target = ""
        self._done = 0.0
        self._total = 0.0
        self._device = "auto"
        self._last_vram = 0
        self._refresh_gen = 0
        self._recommended = recommended_model(device="cpu", free_vram_mb=0)
        self._installed: dict[str, int] = {}
        self._writable = True
        self._cancel_event: threading.Event | None = None
        self._closed = False
        self._scan(detect_vram=False)

    @property
    def state(self) -> str:
        return self._state

    @property
    def busy(self) -> bool:
        return self._state != "idle"

    @property
    def error(self) -> str:
        return self._error

    @property
    def directory(self) -> str:
        return str(self._root)

    @property
    def writable(self) -> bool:
        return self._writable

    @property
    def recommended(self) -> str:
        return self._recommended

    @property
    def target(self) -> str:
        return self._target

    @property
    def progress(self) -> float:
        return min(1.0, self._done / self._total) if self._total else -1.0

    @property
    def progressText(self) -> str:
        if self._state != "downloading":
            return ""
        if self._total:
            return f"{_size_label(self._done)} / {_size_label(self._total)}"
        return _size_label(self._done)

    def _scan_state(
        self, *, detect_vram: bool, device: str, cached_vram: int = 0
    ) -> tuple[bool, dict[str, int], str, int]:
        vram = cached_vram
        if detect_vram:
            if device == "auto" and _cuda_auto_allowed():
                try:
                    vram = int(self._vram_fn())
                except Exception:
                    vram = 0
            else:
                vram = 0
        writable = _writable(self._root)
        items = installed_models(self._root)
        installed = {item["name"]: int(item["size"]) for item in items}
        rec = recommended_model(device=device, free_vram_mb=vram)
        return writable, installed, rec, vram

    def _apply_scan(
        self, writable: bool, installed: dict[str, int], rec: str, vram: int
    ) -> None:
        self._writable = writable
        self._installed = installed
        self._recommended = rec
        self._last_vram = vram

    def _scan(self, *, detect_vram: bool, device: str | None = None) -> None:
        target_device = self._device if device is None else (str(device).strip().lower() or "auto")
        writable, installed, rec, vram = self._scan_state(
            detect_vram=detect_vram, device=target_device, cached_vram=self._last_vram
        )
        self._apply_scan(writable, installed, rec, vram)

    def snapshot(self) -> dict:
        catalog_rows = []
        for spec in CATALOG:
            size = self._installed.get(spec.name)
            catalog_rows.append({
                "name": spec.name,
                "label": spec.label,
                "tier": spec.tier,
                "arch": spec.arch,
                "sizeHint": spec.size_hint,
                "languages": spec.languages,
                "downloadable": spec.downloadable,
                "installed": size is not None,
                "installedSize": _size_label(size) if size is not None else "",
            })
        return {
            "state": self._state,
            "busy": self.busy,
            "error": self._error,
            "directory": self.directory,
            "writable": self._writable,
            "recommended": self._recommended,
            "installedNames": sorted(self._installed.keys()),
            "catalog": catalog_rows,
            "target": self._target,
            "progress": self.progress,
            "progressText": self.progressText,
        }

    def refresh(self, device: str | None = None) -> dict:
        if device is not None:
            self._device = str(device).strip().lower() or "auto"
        if not self.busy:
            self._error = ""
        if self._closed:
            return self.snapshot()
        self._refresh_gen += 1
        gen = self._refresh_gen
        target_device = self._device
        cached_vram = self._last_vram

        def work() -> None:
            writable, installed, rec, vram = self._scan_state(
                detect_vram=True, device=target_device, cached_vram=cached_vram
            )
            if not self._closed:
                self._loop.post(self._on_refreshed, gen, writable, installed, rec, vram)

        threading.Thread(
            target=work, name="livetrans-translate-model-refresh", daemon=True
        ).start()
        return self.snapshot()

    def _on_refreshed(
        self, gen: int, writable: bool, installed: dict[str, int], rec: str, vram: int
    ) -> None:
        if self._closed or gen != self._refresh_gen:
            return
        self._apply_scan(writable, installed, rec, vram)
        self.on_change()

    def download(self, name: str) -> None:
        cleaned = validate_model_name(name)
        if self.busy or self._closed:
            return
        self._state = "downloading"
        self._target = cleaned
        self._error = ""
        self._done = 0.0
        self._total = 0.0
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self.on_change()

        def work() -> None:
            error_msg = ""
            cancelled = False
            try:
                self._download_fn(
                    cleaned,
                    progress=lambda done, total: (
                        None
                        if self._closed or cancel_event.is_set()
                        else self._loop.post(self._on_progress, float(done), float(total))
                    ),
                    cancel=cancel_event,
                    root=self._root,
                )
            except _DownloadCancelled:
                cancelled = True
            except Exception as error:
                if cancel_event.is_set():
                    cancelled = True
                else:
                    log.warning("本地翻译模型下载失败 (%s)", type(error).__name__)
                    error_msg = str(error) or type(error).__name__
            if not self._closed:
                self._loop.post(self._on_finished, "download", cancelled, error_msg)

        threading.Thread(
            target=work, name="livetrans-translate-model-download", daemon=True
        ).start()

    def remove(self, name: str) -> None:
        cleaned = validate_model_name(name)
        if self.busy or self._closed:
            return
        self._state = "deleting"
        self._target = cleaned
        self._error = ""
        self._done = 0.0
        self._total = 0.0
        self._cancel_event = None
        self.on_change()

        def work() -> None:
            error_msg = ""
            try:
                self._delete_fn(cleaned, root=self._root)
            except Exception as error:
                log.warning("本地翻译模型删除失败 (%s)", type(error).__name__)
                error_msg = str(error) or type(error).__name__
            if not self._closed:
                self._loop.post(self._on_finished, "delete", False, error_msg)

        threading.Thread(
            target=work, name="livetrans-translate-model-delete", daemon=True
        ).start()

    def cancel(self) -> None:
        if self._state == "downloading" and self._cancel_event is not None:
            self._cancel_event.set()

    def openDirectory(self) -> None:
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if self._root.exists():
            system.open_directory(self._root)
        elif self._root.parent.exists():
            system.open_directory(self._root.parent)

    def close(self) -> None:
        self._closed = True
        self._refresh_gen += 1
        if self._cancel_event is not None:
            self._cancel_event.set()

    def _on_progress(self, done: float, total: float) -> None:
        if self._state != "downloading":
            return
        self._done, self._total = done, total
        self.on_change()

    def _on_finished(self, operation: str, cancelled: bool, error_msg: str) -> None:
        self._cancel_event = None
        self._refresh_gen += 1
        self._scan(detect_vram=False)
        if cancelled:
            self._error = "下载已取消，下次会从中断处继续。"
        elif error_msg:
            prefix = "下载失败：" if operation == "download" else "删除失败："
            self._error = prefix + error_msg
        else:
            self._error = ""
        self._state = "idle"
        self.on_change()
