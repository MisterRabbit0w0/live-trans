"""LiveTrans desktop application package.

In a monorepo source checkout, ensures the sibling standalone ``livetrans-stt``
and ``livetrans-mt`` sub-packages are importable even without editable install.
"""
from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    _repo_root = Path(__file__).resolve().parent.parent
    for _pkg_src in (
        _repo_root / "packages" / "livetrans-stt" / "src",
        _repo_root / "packages" / "livetrans-mt" / "src",
    ):
        if _pkg_src.is_dir():
            _s = str(_pkg_src)
            if _s not in sys.path:
                sys.path.append(_s)
