"""Compatibility alias for ``livetrans_stt.engines.zipformer``."""
from __future__ import annotations

import sys

import livetrans_stt.engines.zipformer as _impl

sys.modules[__name__] = _impl
