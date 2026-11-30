"""Secret redaction for anything that is logged, sent to an LLM, or posted to GitHub."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping

REDACTED = "[REDACTED]"

# Patterns for well-known credential formats. Deliberately conservative to avoid mangling code.
_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,255}"),  # GitHub tokens
    re.compile(r"github_pat_[A-Za-z0-9_]{22,255}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),  # Google API keys
    re.compile(r"gsk_[A-Za-z0-9]{40,}"),  # Groq keys
    re.compile(r"sk-(?:or-|ant-|proj-)?[A-Za-z0-9_\-]{32,}"),  # OpenAI/OpenRouter/Anthropic
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS access key id
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),  # Slack
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(authorization:\s*(?:bearer|token)\s+)[A-Za-z0-9._\-]{16,}"),
]

# Environment variable names whose values must never leave the process.
_SECRET_ENV_HINTS = ("TOKEN", "KEY", "SECRET", "PASSWORD", "CREDENTIAL", "PRIVATE")

# Argument keys that are always masked in tool-call logs.
SENSITIVE_ARG_KEYS = frozenset({"token", "api_key", "apikey", "password", "secret", "authorization"})


def secret_env_values(env: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    values = []
    for name, value in env.items():
        if any(h in name.upper() for h in _SECRET_ENV_HINTS) and len(value) >= 8:
            values.append(value)
    # Longest first so overlapping secrets are fully removed.
    return sorted(set(values), key=len, reverse=True)


class Redactor:
    def __init__(self, extra_secrets: Iterable[str] = (), include_env: bool = True) -> None:
        secrets = [s for s in extra_secrets if s and len(s) >= 8]
        if include_env:
            secrets.extend(secret_env_values())
        self._literals = sorted(set(secrets), key=len, reverse=True)

    def redact(self, text: str) -> str:
        if not text:
            return text
        for literal in self._literals:
            if literal in text:
                text = text.replace(literal, REDACTED)
        for pattern in _PATTERNS:
            text = pattern.sub(lambda m: m.group(1) + REDACTED, text) if pattern.groups else pattern.sub(REDACTED, text)
        return text

    def sanitise_args(self, args: Mapping[str, object]) -> dict[str, object]:
        clean: dict[str, object] = {}
        for k, v in args.items():
            if k.lower() in SENSITIVE_ARG_KEYS:
                clean[k] = REDACTED
            elif isinstance(v, str):
                clean[k] = self.redact(v)[:500]
            elif isinstance(v, int | float | bool) or v is None:
                clean[k] = v
            else:
                clean[k] = self.redact(str(v))[:500]
        return clean
