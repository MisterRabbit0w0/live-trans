"""Compatibility alias for ``livetrans_mt.local_ct2``."""
from __future__ import annotations

import sys

import livetrans_mt.local_ct2 as _impl

sys.modules[__name__] = _impl
