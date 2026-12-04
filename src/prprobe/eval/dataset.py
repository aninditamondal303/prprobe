"""Benchmark dataset schema and split assignment."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Location(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str
    lines: list[int] = Field(min_length=1)


class Example(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str  # "owner/repo#123"
    repo: str
    pr: int
    url: str
    kind: Literal["bug", "clean"]
    merge_style: Literal["squash", "merge"]
    base: str = Field(min_length=7)
    head: str = Field(min_length=7)
    merge_commit: str = Field(min_length=7)
    title: str
    description: str = ""
    # ground truth (bug examples only)
    locations: list[Location] = Field(default_factory=list)
    category: str | None = None
    explanation: str = ""
    fix_pr: int | None = None
    fix_commit: str | None = None
    label_confidence: Literal["high", "medium", "low"] = "medium"
    needs_human_review: bool = False
    split: Literal["dev", "heldout"]

    @model_validator(mode="after")
    def _check(self) -> Example:
        if self.kind == "bug" and (not self.locations or not self.fix_commit):
            raise ValueError(f"{self.id}: bug examples need locations and fix_commit")
        if self.kind == "clean" and self.locations:
            raise ValueError(f"{self.id}: clean examples must not have ground-truth locations")
        if self.id != f"{self.repo}#{self.pr}":
            raise ValueError(f"{self.id}: id must be repo#pr")
        return self

    @property
    def truth(self) -> list[tuple[str, list[int]]]:
        return [(loc.file, loc.lines) for loc in self.locations]

    @property
    def scored(self) -> bool:
        """Examples excluded from headline metrics until a human confirms them."""
        return not self.needs_human_review and self.label_confidence != "low"


def assign_split(example_id: str, heldout_fraction: float = 0.7, seed: str = "prprobe-v1") -> str:
    h = int(hashlib.sha256(f"{seed}:{example_id}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "heldout" if h < heldout_fraction else "dev"


def load_dataset(path: Path) -> list[Example]:
    data = json.loads(path.read_text(encoding="utf-8"))
    examples = [Example.model_validate(e) for e in data["examples"]]
    ids = [e.id for e in examples]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate examples: {sorted(dupes)}")
    heads = [e.head for e in examples]
    if len(set(heads)) != len(heads):
        raise ValueError("two examples share the same head commit (backport duplicate?)")
    return examples
