"""DeepSeek / OpenAI 兼容大模型客户端底座。

支持：
- 默认 DeepSeek API (`https://api.deepseek.com`, `deepseek-chat`)；
- 兼容切换至 Gemini OpenAI 代理或其他 OpenAI 兼容接口；
- 支持 `openai` SDK 与 `httpx` JSON mode 双路径调用；
- 未配置 API Key 时安全降级跳过，不影响 L1+L2 离线流水线运行。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from openai import OpenAI

from app.config_loader import LLMConfig

logger = logging.getLogger(__name__)

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
DOMESTIC_LLM_HOSTS = (
    "deepseek.com",
    "bigmodel.cn",
    "dashscope.aliyuncs.com",
    "moonshot.cn",
    "volces.com",
    "siliconflow.cn",
    "baichuan-ai.com",
    "localhost",
    "127.0.0.1",
)


def _is_domestic_llm_url(base_url: str) -> bool:
    host = (urlsplit(base_url or "").hostname or "").lower()
    return any(host == d or host.endswith(f".{d}") for d in DOMESTIC_LLM_HOSTS)


def _build_llm_httpx_client(base_url: str, timeout: float) -> httpx.Client:
    """国内大模型接口默认 trust_env=False 直连，避免系统梯子代理波动导致请求超时。"""
    explicit_proxy = os.getenv("HTTP_PROXY_LLM", "").strip() or None
    if explicit_proxy:
        return httpx.Client(timeout=timeout, trust_env=False, proxy=explicit_proxy)
    trust_env = not _is_domestic_llm_url(base_url)
    return httpx.Client(timeout=timeout, trust_env=trust_env)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """从大模型返回文本中稳健提取 JSON 对象（兼容 Markdown 代码围栏）。"""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty LLM response text")

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fence_match = JSON_FENCE_RE.search(text)
    if fence_match:
        candidate = fence_match.group(1).strip()
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError(f"Failed to parse JSON object from LLM output: {text[:200]}")


@dataclass
class LLMResponse:
    """大模型调用统一返回结构。"""

    data: dict[str, Any] | None
    raw_text: str = ""
    model: str = ""
    skipped: bool = False
    skip_reason: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return not self.skipped and self.error is None and self.data is not None


class LLMClient:
    """DeepSeek / OpenAI 兼容客户端底座。"""

    def __init__(
        self,
        config: LLMConfig,
        *,
        openai_client: Any | None = None,
        http_client: httpx.Client | None = None,
        use_httpx: bool = False,
    ) -> None:
        self.config = config
        self._openai_client = openai_client
        self._http_client = http_client
        self.use_httpx = use_httpx

    @property
    def is_configured(self) -> bool:
        return self.config.is_configured

    def _get_openai_client(self) -> Any:
        if self._openai_client is None:
            self._openai_client = OpenAI(
                api_key=self.config.api_key,
                base_url=self.config.base_url,
                timeout=self.config.timeout,
                http_client=_build_llm_httpx_client(
                    self.config.base_url, float(self.config.timeout)
                ),
            )
        return self._openai_client

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 1500,
    ) -> LLMResponse:
        """执行 JSON Mode 对话调用；未配置 Key 时安全跳过返回 skipped=True。"""
        if not self.is_configured:
            reason = (
                f"未配置 {self.config.provider} API Key，安全跳过 L3 语义精筛（仅运行 L1+L2）"
            )
            logger.info(reason)
            return LLMResponse(
                data=None,
                model=self.config.model,
                skipped=True,
                skip_reason=reason,
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        try:
            if self.use_httpx or self._http_client is not None:
                return self._call_via_httpx(messages, temperature, max_tokens)
            return self._call_via_openai_sdk(messages, temperature, max_tokens)
        except Exception as exc:
            logger.warning("LLM 调用失败 (%s/%s): %s", self.config.provider, self.config.model, exc)
            return LLMResponse(
                data=None,
                model=self.config.model,
                skipped=False,
                error=str(exc),
            )

    def _call_via_openai_sdk(
        self,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        client = self._get_openai_client()
        completion = client.chat.completions.create(
            model=self.config.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        raw_text = (completion.choices[0].message.content or "").strip()
        usage = getattr(completion, "usage", None)
        parsed = extract_json_object(raw_text)
        return LLMResponse(
            data=parsed,
            raw_text=raw_text,
            model=self.config.model,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )

    def _call_via_httpx(
        self,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        endpoint = f"{self.config.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        owns_client = self._http_client is None
        client = self._http_client or _build_llm_httpx_client(
            self.config.base_url, float(self.config.timeout)
        )
        try:
            response = client.post(endpoint, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
        finally:
            if owns_client:
                client.close()

        raw_text = str(
            body.get("choices", [{}])[0].get("message", {}).get("content", "")
        ).strip()
        usage = body.get("usage", {}) or {}
        parsed = extract_json_object(raw_text)
        return LLMResponse(
            data=parsed,
            raw_text=raw_text,
            model=self.config.model,
            prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage.get("completion_tokens", 0) or 0),
        )
