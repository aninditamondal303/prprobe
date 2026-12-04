"""Construct a provider from configuration. API keys come only from environment variables."""

from __future__ import annotations

import os

from prprobe.llm.base import LLMError, LLMProvider
from prprobe.llm.fake import FakeProvider
from prprobe.llm.gemini import GeminiProvider
from prprobe.llm.openai_compat import OpenAICompatProvider

ENV_KEYS = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}


def make_provider(name: str, env: dict[str, str] | None = None) -> LLMProvider:
    env = dict(os.environ) if env is None else env
    if name == "fake":
        return FakeProvider()
    if name not in ENV_KEYS:
        raise LLMError(f"unknown provider: {name}")
    key = env.get(ENV_KEYS[name], "")
    if not key:
        raise LLMError(f"{ENV_KEYS[name]} is not set")
    if name == "gemini":
        return GeminiProvider(api_key=key)
    return OpenAICompatProvider(api_key=key, name="groq")
