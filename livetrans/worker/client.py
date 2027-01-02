"""Compatibility alias for ``livetrans_stt.worker.client`` with host log-dir injection."""
from __future__ import annotations

import sys

import livetrans_stt.worker.client as _impl

from ..config import config_dir as _app_config_dir

if _impl.config_dir is _impl._default_log_dir:
    _impl.config_dir = _app_config_dir

sys.modules[__name__] = _impl
