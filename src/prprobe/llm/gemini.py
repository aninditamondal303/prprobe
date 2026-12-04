"""Google Gemini adapter (Generative Language API, ``generateContent``)."""

from __future__ import annotations

import uuid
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

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider:
    name = "gemini"

    def __init__(
        self, api_key: str, client: httpx.Client | None = None, base_url: str = BASE_URL, sleep: Any = None
    ) -> None:
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        self._key = api_key
        self._client = client or httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0))
        self._base = base_url.rstrip("/")
        self._sleep = sleep

    # ---- message translation ----------------------------------------------------------
    @staticmethod
    def _contents(messages: list[Message]) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        pending_responses: list[dict[str, Any]] = []

        def flush() -> None:
            if pending_responses:
                contents.append({"role": "user", "parts": list(pending_responses)})
                pending_responses.clear()

        for m in messages:
            if m.role == "tool":
                fr: dict[str, Any] = {"name": m.tool_name or "tool", "response": {"result": m.text}}
                if m.tool_call_id and not m.tool_call_id.startswith("local-"):
                    fr["id"] = m.tool_call_id
                pending_responses.append({"functionResponse": fr})
                continue
            flush()
            if m.role == "assistant":
                if isinstance(m.raw, list):
                    parts = m.raw  # replay verbatim (keeps thoughtSignature)
                else:
                    parts = []
                    if m.text:
                        parts.append({"text": m.text})
                    for tc in m.tool_calls:
                        parts.append({"functionCall": {"name": tc.name, "args": tc.arguments}})
                contents.append({"role": "model", "parts": parts or [{"text": ""}]})
            else:
                contents.append({"role": "user", "parts": [{"text": m.text}]})
        flush()
        return contents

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
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_output_tokens},
        }
        if tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {"name": t.name, "description": t.description, "parameters": simplify_schema(t.parameters)}
                        for t in tools
                    ]
                }
            ]
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        kwargs: dict[str, Any] = {}
        if self._sleep is not None:
            kwargs["sleep"] = self._sleep
        data = post_json(
            self._client,
            f"{self._base}/models/{model}:generateContent",
            headers={"x-goog-api-key": self._key, "content-type": "application/json"},
            payload=payload,
            **kwargs,
        )
        return self._parse(data, model)

    @staticmethod
    def _parse(data: dict[str, Any], model: str) -> LLMResponse:
        candidates = data.get("candidates") or []
        if not candidates:
            block = (data.get("promptFeedback") or {}).get("blockReason")
            raise LLMError(f"no candidates returned (blockReason={block})")
        cand = candidates[0]
        parts = (cand.get("content") or {}).get("parts") or []
        texts: list[str] = []
        calls: list[ToolCall] = []
        for p in parts:
            if "functionCall" in p:
                fc = p["functionCall"]
                args, err = parse_arguments(fc.get("args"))
                calls.append(
                    ToolCall(
                        id=fc.get("id") or f"local-{uuid.uuid4().hex[:8]}",
                        name=str(fc.get("name", "")),
                        arguments=args,
                        parse_error=err,
                    )
                )
            elif "text" in p and not p.get("thought"):
                texts.append(p["text"])
        meta = data.get("usageMetadata") or {}
        inp = int(meta.get("promptTokenCount", 0))
        out = int(meta.get("candidatesTokenCount", 0)) + int(meta.get("thoughtsTokenCount", 0))
        usage = Usage(
            input_tokens=inp,
            output_tokens=out,
            llm_calls=1,
            cost_usd=cost_of(model, inp, out),
            unpriced_calls=0 if price_for(model) else 1,
        )
        return LLMResponse(
            text="".join(texts),
            tool_calls=calls,
            usage=usage,
            finish_reason=str(cand.get("finishReason", "")),
            raw=parts,
        )
