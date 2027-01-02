"""Host-application speech-to-text boundary backed by standalone ``livetrans-stt``.

All speech models, hardware acceleration, streaming stabilization, and worker
IPC live in ``packages/livetrans-stt``. This subpackage only connects them to
LiveTrans audio capture, VAD, and configuration.
"""
from __future__ import annotations

from livetrans_stt import (
    CloudWhisper,
    LocalAgreementStabilizer,
    LocalWhisper,
    ModelNotDownloaded,
    SttEngine,
    SttResult,
    SubprocessSttEngine,
    WorkerError,
    WorkerProcess,
    cuda_allowed,
    models,
)
from livetrans_stt.worker import client as _worker_client
from livetrans_stt.worker.client import resolve_interpreter

from ..config import config_dir as _app_config_dir

# Inject the host app's config directory for worker.log without reverse coupling.
if _worker_client.config_dir is _worker_client._default_log_dir:
    _worker_client.config_dir = _app_config_dir

from .transcriber import Transcriber, build_asr, build_capture, build_stt  # noqa: E402

__all__ = [
    "CloudWhisper",
    "LocalAgreementStabilizer",
    "LocalWhisper",
    "ModelNotDownloaded",
    "SttEngine",
    "SttResult",
    "SubprocessSttEngine",
    "Transcriber",
    "WorkerError",
    "WorkerProcess",
    "build_asr",
    "build_capture",
    "build_stt",
    "cuda_allowed",
    "models",
    "resolve_interpreter",
]
