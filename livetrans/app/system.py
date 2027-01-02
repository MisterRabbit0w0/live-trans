"""Desktop integration helpers for the headless core."""
from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def open_directory(path: Path) -> bool:
    """Reveal ``path`` in the platform file manager; False when that fails."""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError:
        log.warning("无法打开文件夹 %s", path, exc_info=True)
        return False
    return True


def _copy_clipboard_win32(text: str) -> bool:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    data = text.encode("utf-16-le") + b"\x00\x00"
    opened = False
    for _ in range(3):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.01)
    if not opened:
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        owned_by_os = False
        try:
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(hmem)
            if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
                return False
            owned_by_os = True
            return True
        finally:
            if not owned_by_os:
                kernel32.GlobalFree(hmem)
    finally:
        user32.CloseClipboard()


def copy_to_clipboard(text: str) -> bool:
    """Write ``text`` to the OS clipboard without requiring window focus."""
    content = str(text)
    try:
        if sys.platform == "win32":
            return _copy_clipboard_win32(content)
        if sys.platform == "darwin":
            subprocess.run(
                ["pbcopy"],
                input=content.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=3,
            )
            return True
        payload = content.encode("utf-8")
        for cmd in (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ):
            exe = shutil.which(cmd[0])
            if not exe:
                continue
            try:
                subprocess.run(
                    [exe, *cmd[1:]],
                    input=payload,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=3,
                )
                return True
            except (OSError, subprocess.SubprocessError):
                continue
        return False
    except Exception:
        log.warning("写入系统剪贴板失败", exc_info=True)
        return False
