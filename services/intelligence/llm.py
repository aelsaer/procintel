"""Small, optional Responses-compatible LLM client.

The product remains useful without a model: callers must provide a
deterministic fallback. Keeping the transport here also makes prompts and
data egress explicit and testable.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class LlmConfig:
    api_key: str
    model: str
    endpoint: str
    max_output_tokens: int = 1200

    @classmethod
    def from_env(cls) -> LlmConfig | None:
        api_key = os.getenv("PROCINTEL_LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
        model = os.getenv("PROCINTEL_LLM_MODEL") or os.getenv("OPENAI_MODEL")
        endpoint = os.getenv("PROCINTEL_LLM_ENDPOINT")
        if not endpoint and os.getenv("OPENAI_API_KEY"):
            endpoint = "https://api.openai.com/v1/responses"
        if not api_key or not model or not endpoint:
            return None
        max_output_tokens = max(
            64,
            min(int(os.getenv("PROCINTEL_LLM_MAX_OUTPUT_TOKENS", "1200")), 4000),
        )
        return cls(
            api_key=api_key,
            model=model,
            endpoint=endpoint,
            max_output_tokens=max_output_tokens,
        )


def response_text(payload: dict[str, Any]) -> str:
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    fragments: list[str] = []
    for item in payload.get("output", []):
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []):
            if not isinstance(content, dict):
                continue
            text = content.get("text")
            if isinstance(text, str) and text.strip():
                fragments.append(text.strip())
    if fragments:
        return "\n".join(fragments)
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str) and content.strip():
            return content.strip()
    raise ValueError("LLM response did not contain text")


async def generate_text(
    http_client: httpx.AsyncClient,
    *,
    instructions: str,
    input_text: str,
    config: LlmConfig | None = None,
) -> str | None:
    config = config or LlmConfig.from_env()
    if config is None:
        return None
    response = await http_client.post(
        config.endpoint,
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": config.model,
            "instructions": instructions,
            "input": input_text,
            "store": False,
            "max_output_tokens": config.max_output_tokens,
        },
    )
    response.raise_for_status()
    return response_text(response.json())


# Overloaded, rate-limited or briefly unavailable: worth asking again.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
RETRY_DELAYS = (2.0, 6.0)
RESPOND_TIMEOUT_SECONDS = 90.0
MAX_RETRY_AFTER = 30.0


def _retry_after(response: httpx.Response, default: float) -> float:
    try:
        return min(max(float(response.headers.get("retry-after", default)), 0.0), MAX_RETRY_AFTER)
    except ValueError:
        return default


@dataclass(frozen=True)
class LlmResult:
    text: str
    input_tokens: int
    output_tokens: int
    model: str


async def generate_structured(
    http_client: httpx.AsyncClient,
    *,
    instructions: str,
    input_text: str,
    schema_name: str,
    schema: dict[str, Any],
    config: LlmConfig | None = None,
    max_output_tokens: int | None = None,
    reasoning_effort: str | None = None,
    retry_delays: tuple[float, ...] = RETRY_DELAYS,
) -> LlmResult | None:
    """JSON that follows `schema`, with the tokens it cost. None without a model.
    A busy or rate-limited model is asked again after each delay."""
    config = config or LlmConfig.from_env()
    if config is None:
        return None
    body: dict[str, Any] = {
        "model": config.model,
        "instructions": instructions,
        "input": input_text,
        "store": False,
        "max_output_tokens": max_output_tokens or config.max_output_tokens,
        "text": {"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": True}},
    }
    if reasoning_effort:
        body["reasoning"] = {"effort": reasoning_effort}
    for delay in (*retry_delays, None):
        response = await http_client.post(
            config.endpoint,
            headers={"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"},
            json=body,
        )
        if response.status_code not in RETRY_STATUSES or delay is None:
            break
        await asyncio.sleep(_retry_after(response, delay))
    response.raise_for_status()
    payload = response.json()
    usage = payload.get("usage") or {}
    return LlmResult(
        text=response_text(payload),
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        model=str(payload.get("model") or config.model),
    )


async def respond(
    http_client: httpx.AsyncClient,
    *,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    config: LlmConfig | None = None,
    max_output_tokens: int | None = None,
    reasoning_effort: str | None = None,
    tool_choice: str = "auto",
    retry_delays: tuple[float, ...] = RETRY_DELAYS,
    timeout: float = RESPOND_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """One Responses API turn that may call `tools`; the raw payload, or None without a model.

    Nothing is stored at the provider (`store: False`), so the caller sends the
    whole conversation each turn; the model's encrypted reasoning comes back in
    the output and is passed in again with the tool results."""
    config = config or LlmConfig.from_env()
    if config is None:
        return None
    body: dict[str, Any] = {
        "model": config.model,
        "instructions": instructions,
        "input": input_items,
        "tools": tools,
        "tool_choice": tool_choice,
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "max_output_tokens": max_output_tokens or config.max_output_tokens,
    }
    if reasoning_effort:
        body["reasoning"] = {"effort": reasoning_effort}
    for delay in (*retry_delays, None):
        response = await http_client.post(
            config.endpoint,
            headers={"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"},
            json=body,
            # The API's shared client waits 10 s; a turn reading tool results can take longer.
            timeout=timeout,
        )
        if response.status_code not in RETRY_STATUSES or delay is None:
            break
        await asyncio.sleep(_retry_after(response, delay))
    response.raise_for_status()
    return response.json()
