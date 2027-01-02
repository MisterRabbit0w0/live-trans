"""Compatibility alias for ``livetrans_stt.worker.server``."""
from __future__ import annotations

import sys

import livetrans_stt.worker.server as _impl

sys.modules[__name__] = _impl
