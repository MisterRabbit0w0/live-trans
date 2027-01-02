"""Compatibility alias for ``livetrans.stt.transcriber``."""
from __future__ import annotations

import sys

import livetrans.stt.transcriber as _impl

sys.modules[__name__] = _impl
