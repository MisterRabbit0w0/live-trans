"""Compatibility alias for ``livetrans_stt.engines.parakeet``."""
from __future__ import annotations

import sys

import livetrans_stt.engines.parakeet as _impl

sys.modules[__name__] = _impl
