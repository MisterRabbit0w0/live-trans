"""Model worker: owns the speech model and answers frames on stdin/stdout.

Requests, one at a time:

    {"op": "load", "model": ..., "device": ..., "cuda": bool}
        -> {"type": "loaded", "model": ..., "device": ...}
    {"op": "transcribe", "id": n, "language": str|null} + float32 mono 16 kHz
        -> {"type": "result", "id": n, "language": ..., "text": ...}
    {"op": "stream_start", "id": n, "language": str|null}
        -> {"type": "stream_started", "id": n, "stream_id": ...}
    {"op": "stream_chunk", "id": n, "stream_id": ..., "is_final": bool} + float32 mono 16 kHz
        -> {"type": "stream_result", "id": n, "stream_id": ..., "language": ...,
            "committed": ..., "unstable": ..., "text": ..., "is_final": bool}
    {"op": "stream_reset", "id": n, "stream_id": str|null}
        -> {"type": "stream_reset", "id": n, "stream_id": ...}
    {"op": "models", "cuda": bool}
        -> {"type": "models", "dir": ..., "installed": [...], "recommended": ..., ...}
    {"op": "download", "model": ...}
        -> {"type": "progress", "done": bytes, "total": bytes} ... {"type": "downloaded"}
    {"op": "delete", "model": ...} -> {"type": "deleted"}
    {"op": "shutdown"}

Loading only uses models already in the environment; a missing one answers
``{"type": "error", "error": "ModelMissing", "message": <model>}``. Any failed
request answers an error and the worker keeps serving. EOF on stdin (the app
went away) ends it.
"""
from __future__ import annotations

import inspect
import logging
import os
import sys
import threading

from .protocol import PROTOCOL_VERSION, ProtocolError, read_frame, write_frame

log = logging.getLogger("livetrans_stt.worker")


def _default_engine(model, device, cuda, *, language=None, hotwords=""):
    from ..engines import load_engine

    return load_engine(model, device, cuda=cuda, language=language, hotwords=hotwords)


def _call_factory(engine_factory, model, device, cuda, language, hotwords):
    params = inspect.signature(engine_factory).parameters
    kwargs = {}
    has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_varkw or "language" in params:
        kwargs["language"] = language
    if has_varkw or "hotwords" in params:
        kwargs["hotwords"] = hotwords
    return engine_factory(model, device, cuda, **kwargs)


def _supports_draft_kwarg(engine) -> bool:
    fn = getattr(engine, "transcribe", None)
    if fn is None:
        return False
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "draft" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _is_cjk_no_space(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3000 <= code <= 0x30FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0xFF01 <= code <= 0xFF60
        or 0xFF66 <= code <= 0xFF9F
    )


def _join_stream_text(committed: str, unstable: str) -> str:
    c = committed.strip()
    u = unstable.strip()
    if not c:
        return u
    if not u:
        return c
    if _is_cjk_no_space(c[-1]) or _is_cjk_no_space(u[0]):
        return c + u
    return f"{c} {u}"


def _claim_stdio():
    """Keep the protocol pipe private; stray native prints go to stderr instead."""
    # Raw descriptors: a windowed frozen build may leave sys.stdin/stdout as None.
    stdin = os.fdopen(os.dup(0), "rb", buffering=0)
    stdout = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    if sys.stderr is None:
        sys.stderr = os.fdopen(os.dup(2), "w", encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr
    return stdin, stdout


def serve(stdin, stdout, engine_factory=_default_engine, models=None) -> int:
    if models is None:
        from .. import models
    engine = None
    engine_supports_draft = False
    last_device = None
    lock = threading.Lock()  # progress frames come from the download's reporter thread

    def send(header):
        with lock:
            write_frame(stdout, header)

    send({"type": "hello", "version": PROTOCOL_VERSION, "pid": os.getpid(),
          "python": sys.version.split()[0], "models": str(models.models_dir())})
    while True:
        try:
            request, payload = read_frame(stdin)
        except ProtocolError:
            return 0
        op = request.get("op")
        reply = {"id": request.get("id")}
        try:
            if op == "shutdown":
                return 0
            if op == "load":
                engine = None  # release the previous model before loading another
                engine = _call_factory(
                    engine_factory,
                    request.get("model", "auto"),
                    request.get("device", "auto"),
                    bool(request.get("cuda", True)),
                    request.get("language"),
                    str(request.get("hotwords") or ""),
                )
                engine_supports_draft = _supports_draft_kwarg(engine)
                last_device = engine.device
                reply.update(type="loaded", model=engine.model_name, device=engine.device)
                if getattr(engine, "supports_live_draft", False) is True:
                    reply["fast_streaming"] = True
                if getattr(engine, "supports_chunk_streaming", False) is True:
                    reply["chunk_streaming"] = True
                if getattr(engine, "reusable_draft", False) is True:
                    reply["reusable_draft"] = True
            elif op == "transcribe":
                import numpy as np

                if engine is None:
                    raise RuntimeError("model not loaded")
                audio = np.frombuffer(payload, dtype=np.float32)
                if engine_supports_draft:
                    language, text = engine.transcribe(
                        audio, request.get("language"), draft=bool(request.get("draft", False))
                    )
                else:
                    language, text = engine.transcribe(audio, request.get("language"))
                reply.update(type="result", language=language, text=text)
                if engine.device != last_device:
                    last_device = engine.device
                    reply["device"] = engine.device
                    reply["fast_streaming"] = (
                        getattr(engine, "supports_live_draft", False) is True
                    )
                    reply["chunk_streaming"] = (
                        getattr(engine, "supports_chunk_streaming", False) is True
                    )
                    reply["reusable_draft"] = (
                        getattr(engine, "reusable_draft", False) is True
                    )
            elif op == "stream_start":
                if engine is None:
                    raise RuntimeError("model not loaded")
                if getattr(engine, "supports_chunk_streaming", False) is not True or not hasattr(
                    engine, "stream_start"
                ):
                    raise RuntimeError("engine does not support chunk streaming")
                stream_id = engine.stream_start(language=request.get("language"))
                reply.update(type="stream_started", stream_id=stream_id)
            elif op == "stream_chunk":
                import numpy as np

                if engine is None:
                    raise RuntimeError("model not loaded")
                if not hasattr(engine, "stream_chunk"):
                    raise RuntimeError("engine does not support chunk streaming")
                stream_id = str(request.get("stream_id") or "")
                is_final = bool(request.get("is_final", False))
                audio = np.frombuffer(payload, dtype=np.float32)
                raw = engine.stream_chunk(stream_id, audio, is_final=is_final)
                if isinstance(raw, tuple) and len(raw) == 3:
                    language, committed, unstable = raw
                    text = _join_stream_text(committed, unstable)
                elif isinstance(raw, tuple) and len(raw) == 2:
                    language, text = raw
                    committed, unstable = (text, "") if is_final else ("", text)
                else:
                    language = str(getattr(raw, "language", "") or "")
                    committed = str(getattr(raw, "committed", "") or "")
                    unstable = str(getattr(raw, "unstable", "") or "")
                    text = str(getattr(raw, "text", "") or _join_stream_text(committed, unstable))
                reply.update(
                    type="stream_result",
                    stream_id=stream_id,
                    language=language,
                    committed=committed,
                    unstable=unstable,
                    text=text,
                    is_final=is_final,
                )
            elif op == "stream_reset":
                stream_id = request.get("stream_id")
                if engine is not None and hasattr(engine, "stream_reset"):
                    engine.stream_reset(stream_id)
                reply.update(type="stream_reset", stream_id=stream_id)
            elif op == "models":
                reply.update(
                    type="models",
                    **models.listing(
                        bool(request.get("cuda", True)),
                        language=request.get("language"),
                        device=request.get("device", "auto"),
                    ),
                )
            elif op == "download":
                name, request_id = str(request.get("model", "")), reply["id"]

                def progress(done, total, request_id=request_id):
                    send({"id": request_id, "type": "progress", "done": done, "total": total})

                path = models.download(name, progress)
                reply.update(type="downloaded", model=name, path=str(path))
            elif op == "delete":
                models.delete(str(request.get("model", "")))
                reply.update(type="deleted")
            else:
                raise ValueError(f"unknown op {op!r}")
        except models.ModelMissing as missing:
            reply.update(type="error", error="ModelMissing", message=str(missing))
        except Exception as error:
            log.exception("worker request %s failed", op)
            reply.update(type="error", error=type(error).__name__, message=str(error)[:500])
        send(reply)


def main(engine_factory=_default_engine) -> int:
    stdin, stdout = _claim_stdio()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(name)s %(levelname)s %(message)s")
    try:
        return serve(stdin, stdout, engine_factory)
    except BrokenPipeError:
        return 0
