"""Compatibility alias for ``livetrans_stt.types``."""
from __future__ import annotations

import sys

import livetrans_stt.types as _impl

sys.modules[__name__] = _impl
