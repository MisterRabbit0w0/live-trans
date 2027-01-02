"""Compatibility alias for ``livetrans.mt.stage``."""
from __future__ import annotations

import sys

import livetrans.mt.stage as _impl

sys.modules[__name__] = _impl
