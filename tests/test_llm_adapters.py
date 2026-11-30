from __future__ import annotations

import json

import httpx
import pytest
import respx

from prprobe.llm.base import LLMError, Message, ToolCall, ToolSpec, cost_of, parse_arguments, simplify_schema
from prprobe.llm.factory import make_provider
from prprobe.llm.gemini import BASE_URL, GeminiProvider
from prprobe.llm.openai_compat import GROQ_BASE_URL, OpenAICompatProvider
from prprobe.tools.agent_tools import SubmitReviewArgs

KEY = "AIza" + "K" * 35
SPEC = ToolSpec(
    "read_file", "Read a file", {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}
)
NO_SLEEP = lambda _s: None  # noqa: E731
GEMINI_URL = f"{BASE_URL}/models/gemini-3.5-flash-lite:generateContent"


def _gemini_ok(parts: list[dict[str, object]], prompt: int = 1000, out: int = 50) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out, "thoughtsTokenCount": 10},
        },
    )


@respx.mock
def test_gemini_tool_call_parsing_and_usage() -> None:
    route = respx.post(GEMINI_URL).mock(
        return_value=_gemini_ok(
            [
                {
                    "functionCall": {"name": "read_file", "args": {"path": "a.py"}, "id": "fc-1"},
                    "thoughtSignature": "sig==",
                }
            ]
        )
    )
    p = GeminiProvider(KEY, sleep=NO_SLEEP)
    resp = p.complete(
        system="sys",
        messages=[Message(role="user", text="hi")],
        tools=[SPEC],
        model="gemini-3.5-flash-lite",
        temperature=0.1,
        max_output_tokens=100,
    )
    assert resp.tool_calls[0].name == "read_file" and resp.tool_calls[0].id == "fc-1"
    assert resp.tool_calls[0].arguments == {"path": "a.py"}
    assert resp.usage.input_tokens == 1000 and resp.usage.output_tokens == 60
    assert resp.usage.cost_usd == pytest.approx(cost_of("gemini-3.5-flash-lite", 1000, 60))
    body = json.loads(route.calls[0].request.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert body["tools"][0]["functionDeclarations"][0]["name"] == "read_file"
    assert route.calls[0].request.headers["x-goog-api-key"] == KEY
    assert "key=" not in str(route.calls[0].request.url)  # key never in URL (logs/proxies)


@respx.mock
def test_gemini_replays_raw_parts_and_groups_function_responses() -> None:
    route = respx.post(GEMINI_URL).mock(return_value=_gemini_ok([{"text": "done"}]))
    raw = [
        {"functionCall": {"name": "a", "args": {}, "id": "x1"}, "thoughtSignature": "SIG"},
        {"functionCall": {"name": "b", "args": {}, "id": "x2"}},
    ]
    msgs = [
        Message(role="user", text="go"),
        Message(role="assistant", tool_calls=[ToolCall("x1", "a", {}), ToolCall("x2", "b", {})], raw=raw),
        Message(role="tool", text="ra", tool_call_id="x1", tool_name="a"),
        Message(role="tool", text="rb", tool_call_id="local-9", tool_name="b"),
    ]
    GeminiProvider(KEY, sleep=NO_SLEEP).complete(
        system="s", messages=msgs, tools=[], model="gemini-3.5-flash-lite", temperature=0, max_output_tokens=10
    )
    contents = json.loads(route.calls[0].request.content)["contents"]
    assert contents[1] == {"role": "model", "parts": raw}  # thought signature preserved
    responses = contents[2]["parts"]
    assert contents[2]["role"] == "user" and len(responses) == 2
    assert responses[0]["functionResponse"]["id"] == "x1"
    assert "id" not in responses[1]["functionResponse"]  # locally generated ids are not sent


@respx.mock
def test_gemini_retries_on_429_then_succeeds() -> None:
    route = respx.post(GEMINI_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"retry-after": "1"}, text="quota"),
            httpx.Response(503, text="busy"),
            _gemini_ok([{"text": "ok"}]),
        ]
    )
    sleeps: list[float] = []
    resp = GeminiProvider(KEY, sleep=sleeps.append).complete(
        system="s",
        messages=[Message(role="user", text="x")],
        tools=[],
        model="gemini-3.5-flash-lite",
        temperature=0,
        max_output_tokens=10,
    )
    assert resp.text == "ok" and route.call_count == 3 and len(sleeps) == 2


@respx.mock
def test_gemini_non_retryable_error_does_not_leak_key() -> None:
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(400, text="bad request"))
    with pytest.raises(LLMError) as exc:
        GeminiProvider(KEY, sleep=NO_SLEEP).complete(
            system="s",
            messages=[Message(role="user", text="x")],
            tools=[],
            model="gemini-3.5-flash-lite",
            temperature=0,
            max_output_tokens=10,
        )
    assert KEY not in str(exc.value) and exc.value.status == 400 and not exc.value.retryable


@respx.mock
def test_gemini_blocked_prompt() -> None:
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}))
    with pytest.raises(LLMError, match="SAFETY"):
        GeminiProvider(KEY, sleep=NO_SLEEP).complete(
            system="s",
            messages=[Message(role="user", text="x")],
            tools=[],
            model="gemini-3.5-flash-lite",
            temperature=0,
            max_output_tokens=10,
        )


@respx.mock
def test_gemini_ignores_thought_text() -> None:
    respx.post(GEMINI_URL).mock(return_value=_gemini_ok([{"text": "thinking...", "thought": True}, {"text": "answer"}]))
    resp = GeminiProvider(KEY, sleep=NO_SLEEP).complete(
        system="s",
        messages=[Message(role="user", text="x")],
        tools=[],
        model="gemini-3.5-flash-lite",
        temperature=0,
        max_output_tokens=10,
    )
    assert resp.text == "answer"


@respx.mock
def test_groq_tool_calls_and_message_format() -> None:
    route = respx.post(f"{GROQ_BASE_URL}/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": '{"path": "b.py"}'},
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": "{oops"},
                                },
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 500, "completion_tokens": 40},
            },
        )
    )
    p = OpenAICompatProvider("gsk_" + "x" * 48, sleep=NO_SLEEP)
    msgs = [
        Message(role="user", text="go"),
        Message(role="assistant", tool_calls=[ToolCall("c0", "read_file", {"path": "a"})]),
        Message(role="tool", text="content", tool_call_id="c0", tool_name="read_file"),
    ]
    resp = p.complete(
        system="sys", messages=msgs, tools=[SPEC], model="openai/gpt-oss-120b", temperature=0.1, max_output_tokens=100
    )
    assert resp.tool_calls[0].arguments == {"path": "b.py"}
    assert resp.tool_calls[1].parse_error is not None
    assert resp.usage.unpriced_calls == 1 and resp.usage.cost_usd == 0.0
    body = json.loads(route.calls[0].request.content)
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "tool"]
    assert body["messages"][2]["tool_calls"][0]["function"]["arguments"] == '{"path": "a"}'
    assert body["tools"][0]["function"]["name"] == "read_file"


def test_parse_arguments() -> None:
    assert parse_arguments('{"a": 1}') == ({"a": 1}, None)
    assert parse_arguments({"a": 1}) == ({"a": 1}, None)
    assert parse_arguments("")[0] == {}
    assert parse_arguments("[1]")[1] == "arguments must be a JSON object"


def test_simplify_schema_inlines_refs_and_drops_titles() -> None:
    schema = simplify_schema(SubmitReviewArgs.model_json_schema())
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text
    finding = schema["properties"]["findings"]["items"]
    assert "severity" in finding["properties"] and "enum" in finding["properties"]["severity"]
    # a *property* called "title" must survive even though the "title" keyword is dropped
    assert "title" in finding["properties"] and "title" not in finding["properties"]["title"]
    assert "title" not in schema


def test_factory_requires_keys() -> None:
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        make_provider("gemini", env={})
    with pytest.raises(LLMError, match="unknown provider"):
        make_provider("nope", env={})
    assert make_provider("groq", env={"GROQ_API_KEY": "gsk_x"}).name == "groq"
    assert make_provider("gemini", env={"GEMINI_API_KEY": KEY}).name == "gemini"
    assert make_provider("fake", env={}).name == "fake"


def test_transport_errors_are_retryable() -> None:
    with respx.mock:
        respx.post(GEMINI_URL).mock(side_effect=httpx.ConnectError("boom"))
        with pytest.raises(LLMError) as exc:
            GeminiProvider(KEY, sleep=NO_SLEEP).complete(
                system="s",
                messages=[Message(role="user", text="x")],
                tools=[],
                model="gemini-3.5-flash-lite",
                temperature=0,
                max_output_tokens=10,
            )
    assert exc.value.retryable
