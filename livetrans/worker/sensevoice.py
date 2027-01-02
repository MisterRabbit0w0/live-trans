"""Compatibility alias for ``livetrans_stt.engines.sensevoice``."""
from __future__ import annotations

import sys

import livetrans_stt.engines.sensevoice as _impl

sys.modules[__name__] = _impl
