"""Compatibility alias for ``livetrans_mt.languages``."""
from __future__ import annotations

import sys

import livetrans_mt.languages as _impl

sys.modules[__name__] = _impl
