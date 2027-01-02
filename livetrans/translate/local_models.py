"""Compatibility alias for ``livetrans_mt.models``."""
from __future__ import annotations

import sys

import livetrans_mt.models as _impl

sys.modules[__name__] = _impl
