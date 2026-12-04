"""Deterministic scripted provider for tests and offline dry runs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from prprobe.llm.base import LLMResponse, Message, ToolCall, ToolSpec
from prprobe.models import Usage

Script = Callable[[str, list[Message], list[ToolSpec]], LLMResponse]


@dataclass
class FakeProvider:
    """Replays a list of responses (or calls a function) and records every request."""

    responses: list[LLMResponse] | Script = field(default_factory=list)
    name: str = "fake"
    requests: list[dict[str, object]] = field(default_factory=list)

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
        self.requests.append(
            {"system": system, "messages": list(messages), "tools": [t.name for t in tools], "model": model}
        )
        if callable(self.responses):
            return self.responses(system, messages, tools)
        if not self.responses:
            return LLMResponse(text="(no more scripted responses)", tool_calls=[], usage=Usage(llm_calls=1))
        return self.responses.pop(0)


def call(name: str, args: dict[str, object], id_: str = "c1", usage: Usage | None = None) -> LLMResponse:
    return LLMResponse(
        text="",
        tool_calls=[ToolCall(id=id_, name=name, arguments=dict(args))],
        usage=usage or Usage(input_tokens=100, output_tokens=20, llm_calls=1),
    )


def text(t: str, usage: Usage | None = None) -> LLMResponse:
    return LLMResponse(text=t, tool_calls=[], usage=usage or Usage(input_tokens=100, output_tokens=20, llm_calls=1))
