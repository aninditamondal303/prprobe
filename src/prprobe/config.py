"""Review configuration.

Precedence (highest first): explicit overrides (CLI / Action inputs) > PRPROBE_* env vars >
repository file ``.prprobe.yml`` from the BASE branch > defaults.

The config file is read from the base branch only: a pull request must not be able to
relax its own review settings (e.g. raise budgets or disable security tools).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from prprobe.models import Severity

ProviderName = Literal["gemini", "groq", "fake"]

ALL_EXEC_TOOLS = ("ruff", "bandit", "pytest", "deps", "openapi")


class Budgets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=12, ge=1, le=60)
    max_input_tokens: int = Field(default=300_000, ge=1_000)
    max_output_tokens: int = Field(default=24_000, ge=256)
    max_cost_usd: float = Field(default=0.25, ge=0.0)
    timeout_s: float = Field(default=300.0, ge=5.0)
    max_files: int = Field(default=25, ge=1, le=300)
    max_diff_lines: int = Field(default=4_000, ge=10)
    max_comments: int = Field(default=8, ge=0, le=50)
    tokens_per_chunk: int = Field(default=24_000, ge=1_000)
    tool_output_chars: int = Field(default=12_000, ge=500)


class ReviewConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderName = "gemini"
    model: str = "gemini-3.5-flash-lite"
    critique_model: str | None = None  # defaults to `model`
    temperature: float = Field(default=0.1, ge=0.0, le=1.0)

    budgets: Budgets = Field(default_factory=Budgets)

    # Ablation switches (see docs/adr/0005-ablation-design.md)
    enable_context_tools: bool = True
    enable_exec_tools: bool = True
    enable_self_critique: bool = True

    enabled_exec_tools: list[str] = Field(default_factory=lambda: list(ALL_EXEC_TOOLS))

    severity_threshold: Severity = Severity.MEDIUM
    min_confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    allow_style: bool = False

    exclude_globs: list[str] = Field(
        default_factory=lambda: [
            "*.lock",
            "**/package-lock.json",
            "**/*.min.js",
            "**/vendor/**",
            "**/node_modules/**",
            "**/*.svg",
            "**/*.png",
            "**/*.snap",
        ]
    )

    @field_validator("enabled_exec_tools")
    @classmethod
    def _known_tools(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(ALL_EXEC_TOOLS))
        if unknown:
            raise ValueError(f"unknown exec tools: {unknown}; allowed: {list(ALL_EXEC_TOOLS)}")
        return v

    @property
    def effective_critique_model(self) -> str:
        return self.critique_model or self.model


_ENV_MAP: dict[str, tuple[str, ...]] = {
    "PRPROBE_PROVIDER": ("provider",),
    "PRPROBE_MODEL": ("model",),
    "PRPROBE_MAX_STEPS": ("budgets", "max_steps"),
    "PRPROBE_MAX_COST_USD": ("budgets", "max_cost_usd"),
    "PRPROBE_MAX_INPUT_TOKENS": ("budgets", "max_input_tokens"),
    "PRPROBE_MAX_FILES": ("budgets", "max_files"),
    "PRPROBE_MAX_COMMENTS": ("budgets", "max_comments"),
    "PRPROBE_TIMEOUT_S": ("budgets", "timeout_s"),
    "PRPROBE_SEVERITY_THRESHOLD": ("severity_threshold",),
    "PRPROBE_MIN_CONFIDENCE": ("min_confidence",),
    "PRPROBE_ENABLED_TOOLS": ("enabled_exec_tools",),
}


def _set_path(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    node = target
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(
    config_file: Path | None = None,
    env: dict[str, str] | None = None,
    overrides: dict[str, Any] | None = None,
) -> ReviewConfig:
    data: dict[str, Any] = {}
    if config_file is not None and config_file.is_file():
        loaded = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{config_file} must contain a mapping")
        data = _deep_merge(data, loaded)

    env = dict(os.environ) if env is None else env
    env_data: dict[str, Any] = {}
    for var, path in _ENV_MAP.items():
        raw = env.get(var, "").strip()
        if not raw:
            continue
        value: Any = raw
        if var == "PRPROBE_ENABLED_TOOLS":
            value = [t.strip() for t in raw.split(",") if t.strip()]
        _set_path(env_data, path, value)
    data = _deep_merge(data, env_data)

    if overrides:
        data = _deep_merge(data, overrides)
    return ReviewConfig.model_validate(data)
