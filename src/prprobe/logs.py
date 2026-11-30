"""Structured JSON-lines logging with mandatory redaction."""

from __future__ import annotations

import json
import sys
import time
from typing import Any, TextIO

from prprobe.security.redact import Redactor


class EventLogger:
    def __init__(self, redactor: Redactor, stream: TextIO | None = None, run_id: str = "") -> None:
        self._redactor = redactor
        self._stream = stream if stream is not None else sys.stderr
        self.run_id = run_id
        self.events: list[dict[str, Any]] = []

    def log(self, event: str, **fields: Any) -> None:
        record: dict[str, Any] = {"ts": round(time.time(), 3), "event": event}
        if self.run_id:
            record["run_id"] = self.run_id
        record.update(fields)
        line = self._redactor.redact(json.dumps(record, default=str, sort_keys=False))
        self.events.append(json.loads(line))
        self._stream.write(line + "\n")
        self._stream.flush()
