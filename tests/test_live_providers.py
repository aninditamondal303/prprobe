"""Real provider round trips. Skipped unless the API key is present (run via live-providers.yml)."""

from __future__ import annotations

import io
import os

import pytest

from prprobe.agent.loop import PRInfo, ReviewAgent
from prprobe.config import ReviewConfig
from prprobe.llm.base import Message, ToolSpec
from prprobe.llm.factory import make_provider
from prprobe.logs import EventLogger
from prprobe.security.redact import Redactor
from prprobe.tools.agent_tools import AgentContext

PROVIDERS = [("gemini", "gemini-3.5-flash-lite", "GEMINI_API_KEY"), ("groq", "openai/gpt-oss-120b", "GROQ_API_KEY")]
ECHO = ToolSpec(
    "echo", "Echo a word back.", {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}
)


@pytest.mark.live
@pytest.mark.parametrize(("provider", "model", "env"), PROVIDERS)
def test_tool_call_round_trip(provider: str, model: str, env: str) -> None:
    if not os.environ.get(env):
        pytest.skip(f"{env} not set")
    p = make_provider(provider)
    first = p.complete(
        system="Always use the echo tool.",
        tools=[ECHO],
        model=model,
        temperature=0,
        max_output_tokens=512,
        messages=[Message(role="user", text="Echo the word 'probe'.")],
    )
    assert first.tool_calls and first.tool_calls[0].name == "echo"
    assert first.usage.input_tokens > 0
    tc = first.tool_calls[0]
    second = p.complete(
        system="Always use the echo tool.",
        tools=[ECHO],
        model=model,
        temperature=0,
        max_output_tokens=512,
        messages=[
            Message(role="user", text="Echo the word 'probe'."),
            Message(role="assistant", text=first.text, tool_calls=first.tool_calls, raw=first.raw),
            Message(role="tool", text="probe", tool_call_id=tc.id, tool_name="echo"),
        ],
    )
    assert second.usage.llm_calls == 1  # the provider accepted our replayed history


@pytest.mark.live
@pytest.mark.parametrize(("provider", "model", "env"), PROVIDERS)
def test_agent_finds_obvious_bug(provider: str, model: str, env: str, utils_repo) -> None:  # type: ignore[no-untyped-def]
    if not os.environ.get(env):
        pytest.skip(f"{env} not set")
    cfg = ReviewConfig(provider=provider, model=model)  # type: ignore[arg-type]
    agent = ReviewAgent(
        make_provider(provider),
        cfg,
        AgentContext(repo=utils_repo.repo, diff=utils_repo.diff),
        PRInfo(title="Tweak average", body="Small refactor."),
        logger=EventLogger(Redactor(), stream=io.StringIO()),
    )
    result = agent.run()
    assert result.usage.llm_calls >= 1
    lines = {(f.path, f.line) for f in result.accepted}
    # The fixture introduces two real bugs: n-1 divisor (line 4) and SQL injection (line 12).
    assert lines & {("app/utils.py", 4), ("app/utils.py", 12)}, result.model_dump_json(indent=1)[:2000]
