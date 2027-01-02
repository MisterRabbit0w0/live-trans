"""Compatibility alias for ``livetrans_mt.base``."""
from __future__ import annotations

import sys

import livetrans_mt.base as _impl

sys.modules[__name__] = _impl
