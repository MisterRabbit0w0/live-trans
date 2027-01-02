"""Compatibility alias for ``livetrans_stt.accel``."""
from __future__ import annotations

import sys

import livetrans_stt.accel as _impl

sys.modules[__name__] = _impl
