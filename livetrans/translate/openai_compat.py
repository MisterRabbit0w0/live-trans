"""OpenAI 兼容 chat 翻译客户端（支持 SSE 流式输出与有序上下文）。

同一套代码覆盖本地 Ollama（http://localhost:11434/v1）与云端
（DeepSeek/GPT/Gemini/通义等），只需改 base_url + api_key + model。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable

import httpx

from .base import TranslationHistory, Translator

SYSTEM_PROMPT = (
    "你是直播同传翻译。把用户给出的直播语音识别文本翻译成{target}。\n"
    "要求：\n"
    "- 口语化、简洁自然，符合直播语境；译文长度与原文相当，不要扩写\n"
    "- 人名、游戏/直播术语、专有名词保留原文或沿用上文译法，前后保持一致\n"
    '- 识别文本可能有错字、重复字词（如"这个这个"）或半截句子：\n'
    "  按上下文理解后输出通顺译文，不要逐字硬翻；不要脑补补全未说完的内容\n"
    "- 只输出译文本身，不要任何解释、注音或括号备注\n"
    "- 不要思考过程，直接给出译文"
)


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


class OpenAICompatTranslator(Translator):
    def __init__(self, base_url: str, api_key: str, model: str, target_language: str = "中文"):
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        # Keep legacy JSON values while making the UI's Chinese script explicit.
        target_language = {
            "中文": "简体中文",
            "中文（简体）": "简体中文",
            "中文（繁体）": "繁体中文",
        }.get(target_language, target_language)
        self._system = SYSTEM_PROMPT.format(target=target_language)
        self._client = httpx.Client(headers={"Authorization": f"Bearer {api_key}"}, timeout=30.0)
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
        msg = resp.json()["choices"][0]["message"]
        content = msg.get("content") or ""
        # 兼容思考型模型可能输出的 <think> 块
        if "</think>" in content:
            content = content.split("</think>", 1)[1]
        return content.strip()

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
                    if isinstance(payload_obj, dict) and payload_obj.get("error"):
                        raise RuntimeError(f"翻译接口返回错误: {payload_obj['error']}")
                    msg = payload_obj["choices"][0]["message"]
                    content = msg.get("content") or ""
                    if "</think>" in content:
                        content = content.split("</think>", 1)[1]
                    final = content.strip()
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
                        raise RuntimeError(f"翻译流式接口错误: {chunk['error']}")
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
                        if isinstance(payload_obj, dict):
                            if payload_obj.get("error"):
                                raise RuntimeError(f"翻译接口返回错误: {payload_obj['error']}")
                            choices = payload_obj.get("choices")
                            if (
                                isinstance(choices, list)
                                and choices
                                and isinstance(choices[0], dict)
                            ):
                                msg = choices[0].get("message") or {}
                                content = msg.get("content") or ""
                                if "</think>" in content:
                                    content = content.split("</think>", 1)[1]
                                final = content.strip()
                                if on_delta is not None and final:
                                    on_delta(final)
                                return final
                return stripper.finish()
        raise RuntimeError("翻译流式请求重试耗尽")

    def close(self) -> None:
        self._client.close()
