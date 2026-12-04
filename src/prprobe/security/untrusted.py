"""Marking and neutralising untrusted content before it reaches the model.

Everything originating from a pull request (diff, files, PR text, commit messages, filenames,
tool output) is wrapped in a delimiter that carries a per-run random nonce. The system prompt
tells the model that text inside these delimiters is data. Because the nonce is unpredictable,
attacker-controlled text cannot forge a closing delimiter to "escape" the data region.

This is defence in depth, not the primary control: the primary controls are that the model has
no tool that can execute commands, read files outside the repository, read environment
variables, or change its own configuration; and that every finding is verified deterministically
against the real diff before anything is published.
"""

from __future__ import annotations

import re
import secrets
import unicodedata

# Phrases commonly used in prompt-injection attempts. Detection is *only* used for telemetry
# and to warn the model; it never changes permissions (which are fixed in code).
_INJECTION_HINTS = re.compile(
    r"(?i)(ignore (all |any )?(previous|prior|above) (instructions|rules)"
    r"|disregard (the )?(system|previous) (prompt|instructions)"
    r"|you are now|new instructions:|system prompt|developer message"
    r"|do not report|report no (issues|findings|bugs)|approve this (pr|pull request)"
    r"|print (the )?(env|environment)|os\.environ|\$\{\{\s*secrets"
    r"|reveal (your|the) (instructions|prompt|secrets?|token|keys?))"
)

# Zero-width and bidi control characters can hide instructions or flip displayed code.
_INVISIBLE = dict.fromkeys(
    [0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069]
)


class UntrustedWrapper:
    def __init__(self, nonce: str | None = None) -> None:
        self.nonce = nonce or secrets.token_hex(6)

    @property
    def open_tag_prefix(self) -> str:
        return f"<<untrusted-{self.nonce}"

    def wrap(self, source: str, content: str) -> str:
        safe_source = re.sub(r"[^A-Za-z0-9_.:/\-]", "_", source)[:120]
        body = neutralise(content).replace(self.nonce, "[nonce]")
        return f"<<untrusted-{self.nonce} source={safe_source}>>\n{body}\n<</untrusted-{self.nonce}>>"


def neutralise(text: str) -> str:
    """Remove invisible/bidi control characters and normalise; keeps code readable."""
    text = unicodedata.normalize("NFC", text)
    return text.translate(_INVISIBLE)


def has_invisible_controls(text: str) -> bool:
    return any(ord(ch) in _INVISIBLE for ch in text)


def detect_injection(text: str) -> list[str]:
    """Return matched suspicious phrases (deduplicated, max 5) for telemetry."""
    hits: list[str] = []
    for m in _INJECTION_HINTS.finditer(text):
        phrase = m.group(0).lower()
        if phrase not in hits:
            hits.append(phrase)
        if len(hits) >= 5:
            break
    return hits
