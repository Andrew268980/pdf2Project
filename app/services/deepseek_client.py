from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from ..config import settings


class DeepSeekError(RuntimeError):
    pass


class DeepSeekTruncatedError(DeepSeekError):
    """DeepSeek 因输出长度限制截断 JSON。上层应缩小输入后重试。"""


class DeepSeekClient:
    def __init__(self) -> None:
        self._semaphore = asyncio.Semaphore(max(1, settings.deepseek_max_concurrency))
        self._client = httpx.AsyncClient(
            base_url=settings.deepseek_base_url.rstrip("/"),
            timeout=httpx.Timeout(settings.deepseek_timeout_seconds),
            headers={"Authorization": f"Bearer {settings.deepseek_api_key}"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def json_call(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback: bool = True,
        max_tokens: int | None = None,
        stage: str = "unknown",
    ) -> dict[str, Any]:
        if settings.mock_llm:
            return self._mock_response(user_prompt)
        if not settings.deepseek_api_key:
            raise DeepSeekError("未配置 DEEPSEEK_API_KEY。请复制 .env.example 为 .env 并填写 API Key。")
        try:
            return await self._request(
                model=settings.deepseek_fast_model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                thinking=False,
                max_tokens=max_tokens,
                stage=stage,
            )
        except DeepSeekTruncatedError:
            raise
        except Exception as first_error:
            if not fallback:
                raise
            try:
                return await self._request(
                    model=settings.deepseek_fallback_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    thinking=False,
                    max_tokens=max_tokens,
                    stage=stage,
                )
            except DeepSeekTruncatedError:
                raise
            except Exception as fallback_error:
                raise DeepSeekError(
                    f"DeepSeek 快速模型和回退模型均调用失败：{first_error}; {fallback_error}"
                ) from fallback_error

    async def _request(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        thinking: bool,
        max_tokens: int | None,
        stage: str = "unknown",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
            "max_tokens": max_tokens or settings.deepseek_max_tokens,
        }
        if model.startswith("deepseek-v4"):
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
            if thinking:
                payload["reasoning_effort"] = "high"

        async with self._semaphore:
            response = await self._client.post("/chat/completions", json=payload)
        response.raise_for_status()
        body = response.json()
        choice = body.get("choices", [{}])[0]
        if choice.get("finish_reason") == "length":
            raise DeepSeekTruncatedError(f"DeepSeek 输出被截断（阶段：{stage}）。")
        content = choice.get("message", {}).get("content")
        if not content:
            raise DeepSeekError("DeepSeek 返回空内容。")
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            raise DeepSeekError(f"DeepSeek 返回的内容不是合法 JSON：{content[:200]}") from exc

    @staticmethod
    def _mock_response(user_prompt: str) -> dict[str, Any]:
        if "页面清单" in user_prompt:
            return {"relevant_pages": []}
        return {"tasks": []}
