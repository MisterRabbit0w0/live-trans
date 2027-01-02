"""Compatibility alias for ``livetrans_stt.worker.protocol``."""
from __future__ import annotations

import sys

import livetrans_stt.worker.protocol as _impl

sys.modules[__name__] = _impl
