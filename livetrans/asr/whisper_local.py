"""Compatibility alias for ``livetrans_stt.worker.proxy``."""
from __future__ import annotations

import sys

import livetrans_stt.worker.proxy as _impl

sys.modules[__name__] = _impl
