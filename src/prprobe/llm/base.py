"""Provider-neutral LLM interface.

The agent only ever talks to :class:`LLMProvider`. Adapters translate the neutral message
format to each provider's wire format (Gemini ``generateContent`` and the OpenAI-compatible
Chat Completions API used by Groq), so switching provider is a config change.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

from prprobe.models import Usage

Role = Literal["user", "assistant", "tool"]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    parse_error: str | None = None  # set when the model produced invalid JSON arguments


@dataclass
class Message:
    role: Role
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    # Provider-native payload for assistant turns. Gemini 3 requires replaying the exact parts
    # (including thought signatures) when continuing a function-calling conversation.
    raw: Any = None


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    finish_reason: str = ""
    raw: Any = None


class LLMError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class LLMProvider(Protocol):
    name: str

    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        model: str,
        temperature: float,
        max_output_tokens: int,
    ) -> LLMResponse: ...


# ---------------------------------------------------------------------------------------------
# Pricing (USD per 1M tokens, list price). Used to enforce cost budgets and report cost/PR.
# Free-tier calls are billed $0 by the provider; we still report list-price-equivalent cost so
# that results are comparable and honest about what the same run would cost on a paid tier.
# Sources: ai.google.dev pricing page, read 2026-11-30.
# ---------------------------------------------------------------------------------------------
PRICES: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.8-flash": (0.75, 3.75),  # doubles to (1.50, 7.50) on 2027-01-01
    "gemini-3.6-flash": (0.75, 3.75),
}


def price_for(model: str) -> tuple[float, float] | None:
    return PRICES.get(model)


def cost_of(model: str, input_tokens: int, output_tokens: int) -> float:
    price = price_for(model)
    if price is None:
        return 0.0
    return input_tokens / 1e6 * price[0] + output_tokens / 1e6 * price[1]


# ---------------------------------------------------------------------------------------------
# HTTP with bounded retries
# ---------------------------------------------------------------------------------------------
def post_json(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    max_attempts: int = 4,
    sleep: Any = time.sleep,
) -> dict[str, Any]:
    last: LLMError | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            last = LLMError(f"timeout: {exc.__class__.__name__}", retryable=True)
        except httpx.TransportError as exc:
            last = LLMError(f"transport error: {exc.__class__.__name__}", retryable=True)
        else:
            if resp.status_code == 200:
                data = resp.json()
                if not isinstance(data, dict):
                    raise LLMError("provider returned non-object JSON")
                return data
            retryable = resp.status_code in (408, 429, 500, 502, 503, 504)
            # Never include request headers (API key) in errors; body is truncated.
            last = LLMError(
                f"HTTP {resp.status_code}: {resp.text[:300]}",
                retryable=retryable,
                status=resp.status_code,
            )
            if not retryable:
                raise last
            retry_after = resp.headers.get("retry-after")
            if retry_after and retry_after.replace(".", "", 1).isdigit():
                sleep(min(60.0, float(retry_after)))
                continue
        if attempt < max_attempts:
            sleep(min(30.0, (2**attempt) + random.random()))  # noqa: S311 (jitter only)
    raise last or LLMError("request failed")


def parse_arguments(raw: Any) -> tuple[dict[str, Any], str | None]:
    if isinstance(raw, dict):
        return raw, None
    if raw is None or raw == "":
        return {}, None
    try:
        val = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        return {}, f"arguments are not valid JSON: {exc}"
    if not isinstance(val, dict):
        return {}, "arguments must be a JSON object"
    return val, None


def simplify_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline $refs and drop keywords that function-calling APIs commonly reject."""
    defs = schema.get("$defs", {})

    def walk(node: Any, is_properties: bool = False) -> Any:
        if isinstance(node, dict):
            if is_properties:  # keys are property names, never schema keywords
                return {k: walk(v) for k, v in node.items()}
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[-1]
                return walk(defs[name])
            if "anyOf" in node:
                options = [o for o in node["anyOf"] if o.get("type") != "null"]
                if len(options) == 1:
                    merged = {k: v for k, v in node.items() if k != "anyOf"}
                    merged.update(options[0])
                    return walk(merged)
            out: dict[str, Any] = {}
            for k, v in node.items():
                if k in ("$defs", "title", "default", "additionalProperties", "examples"):
                    continue
                if k == "const":
                    out["enum"] = [v]
                    continue
                out[k] = walk(v, is_properties=(k == "properties"))
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    result = walk(schema)
    if not isinstance(result, dict):  # pragma: no cover
        raise TypeError("schema must be an object")
    return result
