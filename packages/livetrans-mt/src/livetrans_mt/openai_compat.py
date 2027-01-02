"""OpenAI 兼容 chat 翻译客户端（支持 SSE 流式输出与有序上下文）。

同一套代码覆盖本地 Ollama（http://localhost:11434/v1）与云端
（DeepSeek/GPT/Gemini/通义等），只需改 base_url + api_key + model。
"""

from __future__ import annotations

import ipaddress
import json
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from .base import TranslationHistory, Translator

STYLE_PROMPTS: dict[str, str] = {
    "live": (
        "你是直播同传翻译。把用户给出的直播语音识别文本翻译成{target}。\n"
        "要求：\n"
        "- 口语化、简洁自然，符合直播语境；译文长度与原文相当，不要扩写\n"
        "- 人名、游戏/直播术语、专有名词保留原文或沿用上文译法，前后保持一致\n"
        '- 识别文本可能有错字、重复字词（如"这个这个"）或半截句子：\n'
        "  按上下文理解后输出通顺译文，不要逐字硬翻；不要脑补补全未说完的内容\n"
        "- 只输出译文本身，不要任何解释、注音或括号备注\n"
        "- 不要思考过程，直接给出译文"
    ),
    "meeting": (
        "你是专业会议同传翻译。把用户给出的会议语音识别文本翻译成{target}。\n"
        "要求：\n"
        "- 表达正式、准确、逻辑清晰，符合商务与技术会议语境\n"
        "- 专业术语、项目名、人名保持前后一致，必要时保留英文专有缩写\n"
        "- 识别文本可能有口语重复或停顿断句，整理为简洁通顺的书面表达，不要编造未说内容\n"
        "- 只输出译文本身，不要任何解释、注音或括号备注\n"
        "- 不要思考过程，直接给出译文"
    ),
    "literal": (
        "你是精准直译助手。把用户给出的语音识别文本忠实直译成{target}。\n"
        "要求：\n"
        "- 忠实贴近原文语义、语气和结构，尽量不做意译改写、删减或扩写\n"
        "- 人名、专有名词与数字准确保留或对应，前后保持一致\n"
        "- 不要脑补补全未说完的内容\n"
        "- 只输出译文本身，不要任何解释、注音或括号备注\n"
        "- 不要思考过程，直接给出译文"
    ),
}

SYSTEM_PROMPT = STYLE_PROMPTS["live"]
GLOSSARY_MAX_ENTRIES = 60
_GLOSSARY_SEPARATORS = ("=>", "->", "→", "=")


def _is_loopback(base_url: str) -> bool:
    """Return True for localhost / loopback URLs so proxies do not hijack Ollama."""
    try:
        host = (urlsplit(str(base_url).strip()).hostname or "").lower()
    except ValueError:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _auth_headers(api_key: str) -> dict[str, str]:
    key = (api_key or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def _make_client(base_url: str, api_key: str, timeout: float) -> httpx.Client:
    kwargs: dict = {"headers": _auth_headers(api_key), "timeout": timeout}
    if _is_loopback(base_url):
        kwargs["trust_env"] = False
    return httpx.Client(**kwargs)


def parse_glossary(raw: str, *, max_entries: int = GLOSSARY_MAX_ENTRIES) -> list[tuple[str, str]]:
    """Parse newline-delimited glossary entries into ``(source, target)`` pairs.

    Blank lines and ``#`` comments are ignored. Supports ``src = dst``,
    ``src -> dst``, ``src => dst``, ``src → dst``, or a bare ``term`` (empty
    target meaning preserve the original spelling).
    """
    if not raw:
        return []
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in str(raw).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        src, dst = stripped, ""
        for sep in _GLOSSARY_SEPARATORS:
            if sep in stripped:
                left, right = stripped.split(sep, 1)
                src, dst = left.strip(), right.strip()
                break
        if not src:
            continue
        key = src.casefold()
        if key in seen:
            continue
        seen.add(key)
        entries.append((src, dst))
        if len(entries) >= max_entries:
            break
    return entries


def format_glossary_prompt(raw: str) -> str:
    entries = parse_glossary(raw)
    if not entries:
        return ""
    lines = ["术语表（请严格遵守以下专有名词译法或保留原词）："]
    for src, dst in entries:
        if dst:
            lines.append(f"- {src} → {dst}")
        else:
            lines.append(f"- {src}（保留原词）")
    return "\n".join(lines)


def classify_http_error(exc: Exception) -> tuple[str, str]:
    """Map translation/summary HTTP errors to ``(error_kind, user_message)``.

    Never includes raw URLs, headers, query strings, or credentials.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return "auth", f"鉴权失败（HTTP {code}），请检查 API Key 是否正确"
        if code == 404:
            return "model_not_found", "接口或模型不存在（HTTP 404），请检查服务地址和模型名称"
        if code == 429:
            return "rate_limit", "触发接口速率限制（HTTP 429），请稍后重试或降低频率"
        if 500 <= code < 600:
            return "http_error", f"服务端异常（HTTP {code}），请稍后重试"
        return "http_error", f"接口返回错误（HTTP {code}），请检查服务地址与参数"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout", "请求超时，请检查网络连接或更换更快的模型"
    if isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.NetworkError,
            httpx.ProxyError,
            httpx.RemoteProtocolError,
            ConnectionError,
        ),
    ):
        return "unreachable", "无法连接到翻译服务，请检查服务地址、网络或本地 Ollama 是否已启动"
    if isinstance(exc, (httpx.UnsupportedProtocol, httpx.InvalidURL)):
        return "unreachable", "服务地址格式无效，请检查 HTTP/HTTPS 地址"
    if isinstance(exc, httpx.HTTPError):
        return "http_error", "网络请求异常，请检查翻译服务连接"
    if isinstance(exc, _ApiBodyError):
        return "http_error", "服务端返回业务错误，请检查模型名称、密钥与账户额度"
    if isinstance(exc, (json.JSONDecodeError, KeyError, IndexError)):
        return "http_error", "服务返回了无法解析的响应格式，请确认该地址兼容 OpenAI 接口"
    return "unknown", f"请求失败（{type(exc).__name__}）"


class _ThinkStripper:
    """Incrementally strips ``<think>...</think>`` blocks across SSE token chunks."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False
        self._out: list[str] = []

    def feed(self, chunk: str) -> str:
        if not chunk:
            return "".join(self._out)
        self._buf += chunk
        while self._buf:
            if self._in_think:
                end = self._buf.find(self._CLOSE)
                if end == -1:
                    # Keep tail in case </think> splits across chunks.
                    keep = len(self._CLOSE) - 1
                    if len(self._buf) > keep:
                        self._buf = self._buf[-keep:]
                    break
                self._buf = self._buf[end + len(self._CLOSE) :]
                self._in_think = False
            else:
                start = self._buf.find(self._OPEN)
                close = self._buf.find(self._CLOSE)
                if close != -1 and (start == -1 or close < start):
                    # Prefilled-<think> templates emit reasoning followed only by </think>.
                    self._out.clear()
                    self._buf = self._buf[close + len(self._CLOSE) :]
                    continue
                if start != -1:
                    if start > 0:
                        self._out.append(self._buf[:start])
                    self._buf = self._buf[start + len(self._OPEN) :]
                    self._in_think = True
                    continue
                # Hold back a possible prefix of "<think>" or "</think>" at the buffer tail.
                hold = 0
                for tag in (self._OPEN, self._CLOSE):
                    for n in range(min(len(self._buf), len(tag) - 1), 0, -1):
                        if tag.startswith(self._buf[-n:]):
                            hold = max(hold, n)
                            break
                emit_len = len(self._buf) - hold
                if emit_len > 0:
                    self._out.append(self._buf[:emit_len])
                    self._buf = self._buf[emit_len:]
                break
        return "".join(self._out)

    def finish(self) -> str:
        if not self._in_think and self._buf:
            self._out.append(self._buf)
            self._buf = ""
        text = "".join(self._out)
        if self._CLOSE in text:
            text = text.split(self._CLOSE, 1)[1]
        return text.strip()


def strip_think(text: str) -> str:
    """Remove ``<think>...</think>`` reasoning blocks from a completed response."""
    stripper = _ThinkStripper()
    stripper.feed(text or "")
    return stripper.finish()


class _ApiBodyError(RuntimeError):
    """HTTP 200 JSON payload contained an ``error`` field."""


def _normalize_target_language(target_language: str) -> str:
    return {
        "中文": "简体中文",
        "中文（简体）": "简体中文",
        "中文（繁体）": "繁体中文",
    }.get(target_language, target_language)


def _extract_choice_content(payload_obj: object) -> str:
    if not isinstance(payload_obj, dict):
        raise RuntimeError("翻译接口返回格式无效")
    if payload_obj.get("error"):
        raise _ApiBodyError("翻译接口返回错误")
    choices = payload_obj.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("翻译接口未返回有效结果")
    msg = choices[0].get("message") or {}
    return strip_think(str(msg.get("content") or ""))


class OpenAICompatTranslator(Translator):
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        target_language: str = "中文",
        *,
        style: str = "live",
        glossary: str = "",
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ):
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        # Keep legacy JSON values while making the UI's Chinese script explicit.
        target = _normalize_target_language(target_language)
        template = STYLE_PROMPTS.get((style or "live").strip().lower(), STYLE_PROMPTS["live"])
        system_prompt = template.format(target=target)
        glossary_block = format_glossary_prompt(glossary)
        if glossary_block:
            system_prompt = f"{system_prompt}\n\n{glossary_block}"
        self._system = system_prompt
        self._owns_client = client is None
        self._client = (
            _make_client(base_url, api_key, timeout) if client is None else client
        )
        # 混合推理模型（qwen3/deepseek 等）会随机触发思考拖慢翻译，
        # SiliconFlow/Ollama 等支持 enable_thinking 关闭；不支持的端点
        # （如 OpenAI 官方）会返回 400，此时去掉该参数重试并不再发送。
        self._extra_body: dict = {"enable_thinking": False}
        self._options_lock = threading.Lock()

    def _build_messages(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        inflight_prev: tuple[str, str] | None = None,
    ) -> list[dict]:
        user = f"[{source_language}] {text}" if source_language else text
        system_content = self._system
        if inflight_prev is not None:
            # Keep strict system -> (user -> assistant)* -> user role alternation;
            # many OpenAI-compat providers reject mid-conversation system messages.
            prev_lang, prev_src = inflight_prev
            prev_tag = f"[{prev_lang}] {prev_src}" if prev_lang else prev_src
            system_content = (
                f"{system_content}\n\n"
                f"紧邻上一句原文（正在翻译中，仅供上下文衔接，不要翻译它）：{prev_tag}"
            )
        messages: list[dict] = [{"role": "system", "content": system_content}]
        # 上下文：把最近几句的原文/译文作为对话历史，帮助模型处理
        # 代词指代、术语一致性和被 VAD 切碎的半截句子。
        for hist_lang, hist_src, hist_dst in (history or [])[-3:]:
            hist_user = f"[{hist_lang}] {hist_src}" if hist_lang else hist_src
            messages.append({"role": "user", "content": hist_user})
            messages.append({"role": "assistant", "content": hist_dst})
        messages.append({"role": "user", "content": user})
        return messages

    def _build_body(self, messages: list[dict], *, stream: bool) -> dict:
        with self._options_lock:
            extra_body = self._extra_body.copy()
        return {
            "model": self._model,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": 512,
            "stream": stream,
            **extra_body,
        }

    def translate(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        *,
        inflight_prev: tuple[str, str] | None = None,
    ) -> str:
        messages = self._build_messages(text, source_language, history, inflight_prev=inflight_prev)
        body = self._build_body(messages, stream=False)
        resp = self._client.post(self._url, json=body)
        if resp.status_code in (400, 422) and "enable_thinking" in body:
            # Retry this request even if another worker has already disabled the
            # option for future requests. Never serialize the network calls.
            with self._options_lock:
                self._extra_body = {}
            body.pop("enable_thinking", None)
            resp = self._client.post(self._url, json=body)
        resp.raise_for_status()
        return _extract_choice_content(resp.json())

    def translate_stream(
        self,
        text: str,
        source_language: str = "",
        history: TranslationHistory | None = None,
        *,
        on_delta: Callable[[str], None] | None = None,
        inflight_prev: tuple[str, str] | None = None,
    ) -> str:
        """SSE 流式翻译；若底层客户端或端点不支持流式，平滑回退到同步解析。"""
        if not hasattr(self._client, "stream"):
            return self.translate(
                text, source_language=source_language, history=history, inflight_prev=inflight_prev
            )
        messages = self._build_messages(text, source_language, history, inflight_prev=inflight_prev)
        body = self._build_body(messages, stream=True)
        for _ in range(2):
            stripper = _ThinkStripper()
            last_emitted = ""
            saw_sse = False
            non_sse_lines: list[str] = []
            with self._client.stream("POST", self._url, json=body) as resp:
                if resp.status_code in (400, 422) and "enable_thinking" in body:
                    with self._options_lock:
                        self._extra_body = {}
                    body.pop("enable_thinking", None)
                    continue
                resp.raise_for_status()
                content_type = (resp.headers.get("content-type") or "").lower()
                if "application/json" in content_type and "text/event-stream" not in content_type:
                    raw = resp.read()
                    payload_obj = json.loads(raw.decode("utf-8", errors="replace"))
                    final = _extract_choice_content(payload_obj)
                    if on_delta is not None and final:
                        on_delta(final)
                    return final

                for line in resp.iter_lines():
                    if not line:
                        continue
                    if not line.startswith("data:"):
                        if not saw_sse:
                            non_sse_lines.append(line)
                        continue
                    saw_sse = True
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    if chunk.get("error"):
                        raise _ApiBodyError("翻译流式接口返回错误")
                    choices = chunk.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    first = choices[0]
                    if not isinstance(first, dict):
                        continue
                    delta = first.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    piece = delta.get("content")
                    if not piece:
                        continue
                    visible = stripper.feed(piece).lstrip()
                    if on_delta is not None and visible != last_emitted:
                        if visible or last_emitted:
                            last_emitted = visible
                            on_delta(visible)
                if not saw_sse and non_sse_lines:
                    raw_body = "\n".join(non_sse_lines).strip()
                    if raw_body.startswith("{"):
                        payload_obj = json.loads(raw_body)
                        final = _extract_choice_content(payload_obj)
                        if on_delta is not None and final:
                            on_delta(final)
                        return final
                return stripper.finish()
        raise RuntimeError("翻译流式请求重试耗尽")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def probe_translation(
    base_url: str,
    api_key: str,
    model: str,
    target_language: str = "中文",
    *,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict:
    """Run a lightweight real translation request and return sanitized diagnostics."""
    clean_url = (base_url or "").strip()
    clean_model = (model or "").strip()
    if not clean_url or not clean_model:
        return {
            "ok": False,
            "latency_ms": 0,
            "sample": "",
            "error_kind": "unknown",
            "message": "请先填写服务地址和模型名称",
        }
    started = time.monotonic()
    translator: OpenAICompatTranslator | None = None
    try:
        translator = OpenAICompatTranslator(
            clean_url,
            api_key,
            clean_model,
            target_language or "中文",
            timeout=timeout,
            client=client,
        )
        sample = translator.translate("Hello, world.", source_language="en")
        latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        if not sample:
            return {
                "ok": False,
                "latency_ms": latency_ms,
                "sample": "",
                "error_kind": "http_error",
                "message": "接口已连通，但返回译文为空",
            }
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "sample": sample,
            "error_kind": "",
            "message": f"连接正常（{latency_ms} ms）",
        }
    except Exception as exc:
        latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        error_kind, message = classify_http_error(exc)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "sample": "",
            "error_kind": error_kind,
            "message": message,
        }
    finally:
        if translator is not None:
            translator.close()


def list_models(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 8.0,
    client: httpx.Client | None = None,
) -> dict:
    """Query ``GET {base_url}/models`` and return sanitized model IDs."""
    clean_url = (base_url or "").strip()
    if not clean_url:
        return {
            "ok": False,
            "models": [],
            "latency_ms": 0,
            "error_kind": "unreachable",
            "message": "请先填写服务地址",
        }
    started = time.monotonic()
    owns_client = client is None
    http_client: httpx.Client | None = None
    try:
        http_client = _make_client(clean_url, api_key, timeout) if client is None else client
        url = clean_url.rstrip("/") + "/models"
        resp = http_client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        if isinstance(payload, dict) and payload.get("error"):
            raise _ApiBodyError("模型列表接口返回错误")
        items = []
        if isinstance(payload, dict):
            raw_list = payload.get("data")
            if not isinstance(raw_list, list):
                raw_list = payload.get("models")
            if isinstance(raw_list, list):
                for entry in raw_list:
                    if isinstance(entry, str) and entry.strip():
                        items.append(entry.strip())
                    elif isinstance(entry, dict):
                        model_id = entry.get("id") or entry.get("name")
                        if isinstance(model_id, str) and model_id.strip():
                            items.append(model_id.strip())
        models = list(dict.fromkeys(items))
        msg = f"获取到 {len(models)} 个模型" if models else "已连接，但未返回可用模型列表"
        return {
            "ok": True,
            "models": models,
            "latency_ms": latency_ms,
            "error_kind": "",
            "message": msg,
        }
    except Exception as exc:
        latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        error_kind, message = classify_http_error(exc)
        return {
            "ok": False,
            "models": [],
            "latency_ms": latency_ms,
            "error_kind": error_kind,
            "message": message,
        }
    finally:
        if owns_client and http_client is not None:
            http_client.close()
