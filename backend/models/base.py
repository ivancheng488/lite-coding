"""The agent sees messages and usage, never credentials or HTTP clients."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass
class Reply:
    message: dict
    usage: dict
    truncated: bool = False


class ChatModel(Protocol):
    name: str

    async def complete(self, *, messages: list, max_tokens: int, tools=None) -> Reply: ...


class ChatCompletionsModel:
    """Chat Completions transport shared by DeepSeek and compatible endpoints."""

    def __init__(self, client, url, name):
        self.client = client
        self.endpoint = url + "/chat/completions"
        self.name = name

    async def complete(self, *, messages, max_tokens, tools=None):
        payload = {"model": self.name, "messages": messages, "max_tokens": max_tokens}
        if tools is not None:
            payload["tools"] = tools
        response = await self.client.post(self.endpoint, json=payload)
        if response.is_error:
            raise ValueError(f"模型服务返回 HTTP {response.status_code}，请检查配置与工具调用支持")
        body = response.json()
        # Missing choices must not discard billed usage before the loop records it.
        choices = body.get("choices")
        choice = (
            choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        )
        return Reply(
            choice.get("message", {}), body.get("usage") or {}, choice.get("finish_reason") == "length"
        )


@asynccontextmanager
async def open_model(settings, *, transport=None) -> AsyncIterator[ChatModel]:
    headers = {"Authorization": "Bearer " + settings["key"]} if settings["key"] else {}
    async with httpx.AsyncClient(
        timeout=75, transport=transport, trust_env=False, headers=headers
    ) as client:
        yield ChatCompletionsModel(client, settings["url"], settings["model"])
