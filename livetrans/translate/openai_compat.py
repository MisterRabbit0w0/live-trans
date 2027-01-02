"""Compatibility alias for ``livetrans_mt.openai_compat``."""
from __future__ import annotations

import sys

import livetrans_mt.openai_compat as _impl

sys.modules[__name__] = _impl
