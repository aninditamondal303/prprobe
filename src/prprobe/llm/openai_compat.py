"""OpenAI-compatible Chat Completions adapter (used for Groq)."""

from __future__ import annotations

import json
from typing import Any

import httpx

from prprobe.llm.base import (
    LLMError,
    LLMResponse,
    Message,
    ToolCall,
    ToolSpec,
    cost_of,
    parse_arguments,
    post_json,
    price_for,
    simplify_schema,
)
from prprobe.models import Usage

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class OpenAICompatProvider:
    def __init__(
        self,
        api_key: str,
        *,
        name: str = "groq",
        base_url: str = GROQ_BASE_URL,
        client: httpx.Client | None = None,
        sleep: Any = None,
    ) -> None:
        if not api_key:
            raise LLMError(f"API key for provider '{name}' is not set")
        self.name = name
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0))
        self._sleep = sleep

    @staticmethod
    def _messages(system: str, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m.role == "tool":
                out.append({"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.text})
            elif m.role == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.text or None}
                if m.tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                        }
                        for tc in m.tool_calls
                    ]
                out.append(msg)
            else:
                out.append({"role": "user", "content": m.text})
        return out

    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        model: str,
        temperature: float,
        max_output_tokens: int,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._messages(system, messages),
            "temperature": temperature,
            "max_completion_tokens": max_output_tokens,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": simplify_schema(t.parameters),
                    },
                }
                for t in tools
            ]
            payload["tool_choice"] = "auto"
        kwargs: dict[str, Any] = {}
        if self._sleep is not None:
            kwargs["sleep"] = self._sleep
        data = post_json(
            self._client,
            f"{self._base}/chat/completions",
            headers={"authorization": f"Bearer {self._key}", "content-type": "application/json"},
            payload=payload,
            **kwargs,
        )
        return self._parse(data, model)

    @staticmethod
    def _parse(data: dict[str, Any], model: str) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            raise LLMError("no choices returned")
        msg = choices[0].get("message") or {}
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args, err = parse_arguments(fn.get("arguments"))
            calls.append(
                ToolCall(id=str(tc.get("id", "")), name=str(fn.get("name", "")), arguments=args, parse_error=err)
            )
        u = data.get("usage") or {}
        inp, out = int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
        usage = Usage(
            input_tokens=inp,
            output_tokens=out,
            llm_calls=1,
            cost_usd=cost_of(model, inp, out),
            unpriced_calls=0 if price_for(model) else 1,
        )
        return LLMResponse(
            text=msg.get("content") or "",
            tool_calls=calls,
            usage=usage,
            finish_reason=str(choices[0].get("finish_reason", "")),
            raw=msg,
        )
