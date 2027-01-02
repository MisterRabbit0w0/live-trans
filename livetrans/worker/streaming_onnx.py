"""Compatibility alias for ``livetrans_stt.engines.streaming_onnx``."""
from __future__ import annotations

import sys

import livetrans_stt.engines.streaming_onnx as _impl

sys.modules[__name__] = _impl
