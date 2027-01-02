"""Compatibility alias for ``livetrans_stt.engines.cloud``."""
from __future__ import annotations

import sys

import livetrans_stt.engines.cloud as _impl

sys.modules[__name__] = _impl
