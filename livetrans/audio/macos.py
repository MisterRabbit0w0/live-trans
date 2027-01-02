"""macOS audio capture backend: Core Audio Process Tap (14.2+) + ScreenCaptureKit (13+).

Capture strategy (no virtual audio driver required):
1. On macOS 14.2+ when the bundled ``livetrans-audio-tap`` Swift helper is present,
   uses ``AudioHardwareCreateProcessTap`` (Core Audio Process Tap): zero Screen
   Recording permission prompt, zero dummy video stream, ~10 ms low-latency 16 kHz
   mono float32 PCM frames for both full system audio and per-app capture.
2. Otherwise falls back seamlessly to hardened ``ScreenCaptureKit`` (macOS 13+):
   requests native 16 kHz mono audio directly (zero Python FIR resampling), runs on
   a dedicated serial GCD queue, validates Screen Recording access up front, and
   safely handles empty/Int16/Float32/planar ``CMSampleBuffer`` packets.
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .base import TARGET_RATE, AudioApp, AudioBackend, ChunkCallback, Device, to_mono_16k

log = logging.getLogger(__name__)

# ScreenCaptureKit supports 8/16/24/48 kHz natively; requesting 16 kHz directly
# avoids Python FIR resampling latency while _samples() still adapts if macOS
# delivers another sample rate.
SAMPLE_RATE = TARGET_RATE
AUDIO_OUTPUT = 1  # SCStreamOutputTypeAudio
FLAG_IS_FLOAT = 1 << 0  # kAudioFormatFlagIsFloat
FLAG_IS_BIG_ENDIAN = 1 << 1  # kAudioFormatFlagIsBigEndian
FLAG_IS_SIGNED_INT = 1 << 2  # kAudioFormatFlagIsSignedInteger
NON_INTERLEAVED = 1 << 5  # kAudioFormatFlagIsNonInterleaved
TIMEOUT_S = 10.0
TAP_CHUNK_SAMPLES = 320  # 20 ms @ 16 kHz -> 1280 bytes/frame over stdout pipe
TAP_HELPER_NAME = "livetrans-audio-tap"


def macos_version() -> tuple[int, int]:
    """Return ``(major, minor)`` macOS version, or ``(0, 0)`` outside macOS."""
    if sys.platform != "darwin":
        return (0, 0)
    raw = platform.mac_ver()[0] or ""
    parts = raw.split(".")
    try:
        major = int(parts[0]) if len(parts) >= 1 and parts[0] else 0
        minor = int(parts[1]) if len(parts) >= 2 and parts[1] else 0
        return (major, minor)
    except ValueError:
        return (0, 0)


def supports_coreaudio_tap() -> bool:
    """Core Audio Process Taps (``AudioHardwareCreateProcessTap``) require macOS 14.2+."""
    major, minor = macos_version()
    return (major, minor) >= (14, 2)


def find_audio_tap_helper() -> Path | None:
    """Locate the optional native ``livetrans-audio-tap`` Swift helper binary."""
    override = os.environ.get("LIVETRANS_MAC_AUDIO_TAP", "").strip()
    if override:
        p = Path(override).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return p

    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([
            exe_dir / TAP_HELPER_NAME,
            exe_dir.parent / TAP_HELPER_NAME,
            exe_dir / "_internal" / TAP_HELPER_NAME,
        ])
    repo_root = Path(__file__).resolve().parents[2]
    candidates.extend([
        repo_root / "packaging" / "macos" / "bin" / TAP_HELPER_NAME,
        repo_root / "build" / "macos" / TAP_HELPER_NAME,
    ])
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    found = shutil.which(TAP_HELPER_NAME)
    return Path(found) if found else None


def check_screen_recording_permission() -> bool | None:
    """Preflight macOS Screen Recording permission via CoreGraphics; ``None`` if unavailable."""
    if sys.platform != "darwin":
        return None
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        return bool(cg.CGPreflightScreenCaptureAccess())
    except Exception:
        return None


def _create_serial_dispatch_queue(label: bytes):
    """Create a dedicated serial GCD queue for ScreenCaptureKit audio callbacks."""
    try:
        import objc

        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.dispatch_queue_create.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        lib.dispatch_queue_create.restype = ctypes.c_void_p
        raw_ptr = lib.dispatch_queue_create(label, None)
        if raw_ptr:
            return objc.objc_object(c_void_p=raw_ptr)
    except Exception:
        log.debug("无法创建专用 GCD 音频队列，回退默认回调队列", exc_info=True)
    return None


def _frameworks():
    try:
        import CoreMedia
        import objc
        import ScreenCaptureKit
    except ImportError as error:
        raise RuntimeError(
            "缺少 ScreenCaptureKit 绑定，请安装 pyobjc-framework-ScreenCaptureKit"
        ) from error
    return objc, ScreenCaptureKit, CoreMedia


def _await(start, what):
    """Run an async ScreenCaptureKit call and wait for its completion handler."""
    done, box = threading.Event(), {}

    def handler(*args):
        box["args"] = args
        done.set()

    start(handler)
    if not done.wait(TIMEOUT_S):
        raise RuntimeError(f"{what}超时")
    args = box["args"]
    error = args[-1]
    if error is not None:
        raise RuntimeError(
            f"{what}失败：{error.localizedDescription()}"
            "（请在 系统设置 › 隐私与安全性 › 屏幕与系统音频录制 中允许 LiveTrans）"
        )
    return args[0] if len(args) > 1 else None


def _shareable_content():
    _, sck, _ = _frameworks()
    return _await(
        sck.SCShareableContent.getShareableContentWithCompletionHandler_,
        "读取可捕获内容",
    )


def _app_names(app) -> set[str]:
    names = {app.applicationName() or "", app.bundleIdentifier() or ""}
    return {n.lower() for n in names if n}


def _running_workspace_apps() -> list[tuple[str, str, int]]:
    """List foreground/regular macOS apps via NSWorkspace without Screen Recording permission."""
    try:
        from AppKit import NSApplicationActivationPolicyRegular, NSWorkspace
    except Exception:
        return []
    out: list[tuple[str, str, int]] = []
    try:
        for app in NSWorkspace.sharedWorkspace().runningApplications():
            try:
                pid = int(app.processIdentifier())
            except Exception:
                continue
            if pid <= 0 or pid == os.getpid():
                continue
            try:
                policy = int(app.activationPolicy())
            except Exception:
                policy = -1
            if policy != int(NSApplicationActivationPolicyRegular):
                continue
            name = str(app.localizedName() or app.bundleIdentifier() or "").strip()
            bundle = str(app.bundleIdentifier() or "").strip()
            if name:
                out.append((name, bundle, pid))
    except Exception:
        log.debug("读取 NSWorkspace 运行中应用失败", exc_info=True)
    return out


def _resolve_app_pid(app_query: str) -> int | None:
    target = (app_query or "").strip().lower()
    if not target:
        return None
    if target.isdigit():
        return int(target)
    for name, bundle, pid in _running_workspace_apps():
        if target in (name.lower(), bundle.lower()):
            return pid
    for name, bundle, pid in _running_workspace_apps():
        if target in name.lower() or (bundle and target in bundle.lower()):
            return pid
    return None


_output_class = None


def _output_type():
    """Define the Objective-C delegate class once per process."""
    global _output_class
    if _output_class is not None:
        return _output_class
    objc, _, cm = _frameworks()
    from Foundation import NSObject

    protocols = [objc.protocolNamed("SCStreamOutput"), objc.protocolNamed("SCStreamDelegate")]

    class LiveTransAudioOutput(NSObject, protocols=protocols):
        def initWithCallback_onError_(self, callback, on_error):
            self = objc.super(LiveTransAudioOutput, self).init()
            if self is None:
                return None
            self._callback = callback
            self._on_error = on_error
            return self

        def stream_didOutputSampleBuffer_ofType_(self, stream, buffer, kind):
            if kind != AUDIO_OUTPUT or not cm.CMSampleBufferIsValid(buffer):
                return
            try:
                chunk = _samples(cm, buffer)
                if len(chunk):
                    self._callback(chunk)
            except Exception:
                log.exception("处理 ScreenCaptureKit 音频失败")

        def stream_didStopWithError_(self, stream, error):
            msg = error.localizedDescription() if error is not None else "unknown"
            log.warning("ScreenCaptureKit 捕获已停止：%s", msg)
            if self._on_error is not None:
                try:
                    self._on_error(msg)
                except Exception:
                    pass

    _output_class = LiveTransAudioOutput
    return _output_class


def _decode_pcm_bytes(
    raw: bytes,
    *,
    rate: int,
    channels: int,
    bits_per_channel: int,
    format_flags: int,
) -> np.ndarray:
    """Decode raw CoreAudio LPCM bytes (float32/int16/int32, planar/interleaved) to 16 kHz."""
    if not raw:
        return np.empty(0, dtype=np.float32)
    endian = ">" if (format_flags & FLAG_IS_BIG_ENDIAN) else "<"
    is_float = bool(format_flags & FLAG_IS_FLOAT)
    is_sint = bool(format_flags & FLAG_IS_SIGNED_INT)

    if is_float or (not is_sint and bits_per_channel == 32):
        dtype = np.dtype(f"{endian}f4")
        usable = (len(raw) // 4) * 4
        if usable <= 0:
            return np.empty(0, dtype=np.float32)
        buf = np.frombuffer(raw[:usable], dtype=dtype).astype(np.float32, copy=False)
    elif bits_per_channel == 16:
        dtype = np.dtype(f"{endian}i2")
        usable = (len(raw) // 2) * 2
        if usable <= 0:
            return np.empty(0, dtype=np.float32)
        buf = np.frombuffer(raw[:usable], dtype=dtype).astype(np.float32) / 32768.0
    elif bits_per_channel == 32:
        dtype = np.dtype(f"{endian}i4")
        usable = (len(raw) // 4) * 4
        if usable <= 0:
            return np.empty(0, dtype=np.float32)
        buf = np.frombuffer(raw[:usable], dtype=dtype).astype(np.float32) / 2147483648.0
    else:
        return np.empty(0, dtype=np.float32)

    if channels > 1 and (format_flags & NON_INTERLEAVED):
        frames = len(buf) // channels
        if frames <= 0:
            return np.empty(0, dtype=np.float32)
        mono = buf[: frames * channels].reshape(channels, frames).mean(axis=0)
        return to_mono_16k(mono, rate, 1)
    return to_mono_16k(buf, rate, channels)


def _samples(cm, buffer) -> np.ndarray:
    description = cm.CMSampleBufferGetFormatDescription(buffer)
    if description is None:
        return np.empty(0, dtype=np.float32)
    asbd = cm.CMAudioFormatDescriptionGetStreamBasicDescription(description)
    if asbd is None:
        return np.empty(0, dtype=np.float32)
    if hasattr(asbd, "pointee"):
        asbd = asbd.pointee
    elif isinstance(asbd, (list, tuple)):
        asbd = asbd[0]
    rate = int(getattr(asbd, "mSampleRate", 0) or SAMPLE_RATE)
    channels = max(1, int(getattr(asbd, "mChannelsPerFrame", 1) or 1))
    bits = int(getattr(asbd, "mBitsPerChannel", 32) or 32)
    flags = int(getattr(asbd, "mFormatFlags", FLAG_IS_FLOAT))
    block = cm.CMSampleBufferGetDataBuffer(buffer)
    if block is None:
        return np.empty(0, dtype=np.float32)
    length = int(cm.CMBlockBufferGetDataLength(block) or 0)
    if length <= 0:
        return np.empty(0, dtype=np.float32)
    status, data = cm.CMBlockBufferCopyDataBytes(block, 0, length, None)
    if status != 0 or not data:
        return np.empty(0, dtype=np.float32)
    return _decode_pcm_bytes(
        bytes(data),
        rate=rate,
        channels=channels,
        bits_per_channel=bits,
        format_flags=flags,
    )


class CoreAudioTapCapture:
    """macOS 14.2+ zero-Screen-Recording capture via native ``livetrans-audio-tap`` helper.

    Reads raw little-endian float32 16 kHz mono PCM from the helper's stdout pipe in
    20 ms chunks (``TAP_CHUNK_SAMPLES``) so audio enters Silero VAD with minimal latency
    and zero resampling overhead.
    """

    def __init__(
        self,
        on_chunk: ChunkCallback,
        *,
        helper_path: Path,
        app: str = "",
        pid: int | None = None,
        popen=subprocess.Popen,
    ):
        self._on_chunk = on_chunk
        self._helper_path = Path(helper_path)
        self._app = app.strip()
        self._pid = pid
        self._popen = popen
        self.device_name = (
            (f"应用 {self._app}" if self._app else "系统声音") + " [CoreAudio Tap]"
        )
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stopped = threading.Event()
        self._ready = threading.Event()
        self._error_msg = ""

    def _build_args(self) -> list[str]:
        args = [
            str(self._helper_path),
            "--sample-rate",
            str(TARGET_RATE),
            "--channels",
            "1",
        ]
        if self._app:
            resolved_pid = self._pid if self._pid is not None else _resolve_app_pid(self._app)
            if resolved_pid is not None:
                args.extend(["--pid", str(resolved_pid)])
            else:
                args.extend(["--app", self._app])
        return args

    def start(self) -> None:
        if self._proc is not None:
            return
        self._stopped.clear()
        self._ready.clear()
        self._error_msg = ""
        args = self._build_args()
        proc = self._popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._proc = proc
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            args=(proc,),
            name="livetrans-mac-tap-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

        # Wait briefly for READY handshake or early permission failure on stderr.
        deadline = time.monotonic() + 5.0
        while not self._ready.is_set() and time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            self._ready.wait(timeout=0.05)

        if proc.poll() is not None and not self._ready.is_set():
            detail = self._error_msg or f"exit code {proc.returncode}"
            self.stop()
            raise RuntimeError(
                f"Core Audio Tap 启动失败：{detail}"
                "（请在 系统设置 › 隐私与安全性 › 仅系统音频录制 中允许 LiveTrans）"
            )

        self._thread = threading.Thread(
            target=self._read_stdout,
            args=(proc,),
            name="livetrans-mac-tap-audio",
            daemon=True,
        )
        self._thread.start()

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if line.startswith("READY"):
                    self._ready.set()
                elif line.startswith("ERROR:"):
                    self._error_msg = line.removeprefix("ERROR:").strip()
                    log.warning("Core Audio Tap: %s", self._error_msg)
                else:
                    log.debug("Core Audio Tap: %s", line)
        except Exception:
            pass

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        stream = proc.stdout
        if stream is None:
            return
        chunk_bytes = TAP_CHUNK_SAMPLES * 4
        pending = bytearray()
        try:
            while not self._stopped.is_set():
                data = stream.read(chunk_bytes)
                if not data:
                    break
                if not self._ready.is_set():
                    self._ready.set()
                pending.extend(data)
                usable = (len(pending) // 4) * 4
                if usable >= chunk_bytes:
                    arr = np.frombuffer(bytes(pending[:usable]), dtype="<f4").copy()
                    del pending[:usable]
                    if not self._stopped.is_set() and len(arr):
                        self._on_chunk(arr)
        except Exception:
            if not self._stopped.is_set():
                log.exception("读取 Core Audio Tap 音频流失败")

    def stop(self, timeout: float = 3.0) -> bool:
        self._stopped.set()
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=min(1.5, timeout))
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
                except OSError:
                    pass
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        for t in (self._thread, self._stderr_thread):
            if t is not None and t.is_alive():
                t.join(timeout=0.5)
        self._thread = None
        self._stderr_thread = None
        return True


class ScreenCaptureKitCapture:
    def __init__(self, on_chunk: ChunkCallback, *, display: str = "", app: str = ""):
        self._on_chunk = on_chunk
        self._display = display
        self._app = app.strip().lower()
        self.device_name = (f"应用 {app}" if app else "系统声音") + " [ScreenCaptureKit]"
        self._stream = None
        self._output = None
        self._queue = None
        self._stopped = threading.Event()

    def start(self) -> None:
        if self._stream is not None:
            return
        if check_screen_recording_permission() is False:
            raise RuntimeError(
                "尚未获得屏幕录制权限"
                "（请在 系统设置 › 隐私与安全性 › 屏幕与系统音频录制 中允许 LiveTrans 后重试）"
            )
        _, sck, cm = _frameworks()
        content = _shareable_content()
        displays = list(content.displays())
        if not displays:
            raise RuntimeError("没有可捕获的显示器")
        display = next((d for d in displays if str(d.displayID()) == self._display), displays[0])
        if self._app:
            apps = [a for a in content.applications() if self._app in _app_names(a)]
            if not apps:
                apps = [
                    a
                    for a in content.applications()
                    if any(self._app in name for name in _app_names(a))
                ]
            if not apps:
                raise RuntimeError(f"未找到正在运行的应用 {self._app}")
            content_filter = sck.SCContentFilter.alloc() \
                .initWithDisplay_includingApplications_exceptingWindows_(display, apps, [])
        else:
            content_filter = sck.SCContentFilter.alloc() \
                .initWithDisplay_excludingWindows_(display, [])

        config = sck.SCStreamConfiguration.alloc().init()
        config.setCapturesAudio_(True)
        config.setExcludesCurrentProcessAudio_(True)
        config.setSampleRate_(SAMPLE_RATE)
        config.setChannelCount_(1)
        config.setWidth_(2)
        config.setHeight_(2)
        config.setMinimumFrameInterval_(cm.CMTimeMake(1, 1))
        config.setQueueDepth_(1)

        self._stopped.clear()
        self._queue = _create_serial_dispatch_queue(b"com.livetrans.sck.audio")
        output = _output_type().alloc().initWithCallback_onError_(
            self._deliver, self._on_stream_err
        )
        stream = sck.SCStream.alloc().initWithFilter_configuration_delegate_(
            content_filter, config, output
        )
        ok, error = stream.addStreamOutput_type_sampleHandlerQueue_error_(
            output, AUDIO_OUTPUT, self._queue, None
        )
        if not ok:
            raise RuntimeError(f"无法添加音频输出：{error.localizedDescription() if error else ''}")
        _await(stream.startCaptureWithCompletionHandler_, "启动 ScreenCaptureKit 捕获")
        self._stream, self._output = stream, output

    def _deliver(self, chunk: np.ndarray) -> None:
        if len(chunk) and not self._stopped.is_set():
            self._on_chunk(chunk)

    def _on_stream_err(self, message: str) -> None:
        log.warning("ScreenCaptureKit 音频流异常中断：%s", message)

    def stop(self, timeout: float = 3.0) -> bool:
        self._stopped.set()
        stream = self._stream
        if stream is None:
            return True
        try:
            _await(stream.stopCaptureWithCompletionHandler_, "停止 ScreenCaptureKit 捕获")
        except RuntimeError as error:
            # A stream that already stopped on its own reports an error; it is gone either way.
            log.warning("%s", error)
        self._stream = None
        self._output = None
        self._queue = None
        return True


class MacBackend(AudioBackend):
    name = "macos"
    default_device_label = "主显示器的系统声音"

    @property
    def _tap_helper(self) -> Path | None:
        if not supports_coreaudio_tap():
            return None
        return find_audio_tap_helper()

    @property
    def system_hint(self) -> str:
        if self._tap_helper is not None:
            return (
                "通过 Core Audio Process Tap 直接捕获系统声音"
                "（macOS 14.2+，无需屏幕录制权限与虚拟声卡）。"
            )
        return "通过 ScreenCaptureKit 捕获系统声音，需要 macOS 13+ 和「屏幕与系统音频录制」权限。"

    @property
    def app_hint(self) -> str:
        if self._tap_helper is not None:
            return (
                "直接按进程捕获指定应用声音"
                "（macOS 14.2+ Core Audio Tap），也可输入应用名或 PID。"
            )
        return "从列表选择正在运行的应用，也可直接输入应用名或 Bundle ID。"

    def list_devices(self):
        if self._tap_helper is not None:
            # Core Audio Tap captures the system mix directly without per-display selection.
            return []
        try:
            displays = list(_shareable_content().displays())
        except Exception:
            return []
        if len(displays) < 2:
            return []
        return [
            Device(str(d.displayID()), f"显示器 {n + 1}（{d.width()}×{d.height()}）")
            for n, d in enumerate(displays)
        ]

    def list_apps(self):
        apps: list[AudioApp] = []
        seen: set[str] = set()
        # 1. NSWorkspace regular apps work even before Screen Recording is granted.
        for name, _bundle, _pid in _running_workspace_apps():
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                apps.append(AudioApp(name, name))
        # 2. Enrich with SCShareableContent when Screen Recording access is available.
        if check_screen_recording_permission() is not False:
            try:
                for app in _shareable_content().applications():
                    name = app.applicationName() or app.bundleIdentifier()
                    if name and name.casefold() not in seen and app.processID() > 0:
                        seen.add(name.casefold())
                        apps.append(AudioApp(name, name))
            except Exception:
                pass
        return sorted(apps, key=lambda a: a.name.lower())

    def open_system(self, on_chunk, device=""):
        helper = self._tap_helper
        if helper is not None and not (device or "").strip():
            return CoreAudioTapCapture(on_chunk, helper_path=helper)
        return ScreenCaptureKitCapture(on_chunk, display=device)

    def open_app(self, on_chunk, app):
        helper = self._tap_helper
        if helper is not None:
            return CoreAudioTapCapture(on_chunk, helper_path=helper, app=app)
        return ScreenCaptureKitCapture(on_chunk, app=app)
