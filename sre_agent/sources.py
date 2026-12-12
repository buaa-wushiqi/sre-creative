"""Metric input adapters.

New sources only need to implement ``read`` and return the same payload shape
as the JSON sample. The analysis code is independent of where metrics came from.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TextIO


class MetricSource(Protocol):
    def read(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class JsonFileSource:
    path: Path

    def read(self) -> dict[str, Any]:
        with self.path.open(encoding="utf-8") as stream:
            payload = json.load(stream)
        if not isinstance(payload, dict):
            raise ValueError("Metric input must be a JSON object")
        return payload


@dataclass(frozen=True)
class JsonStreamSource:
    stream: TextIO

    def read(self) -> dict[str, Any]:
        payload = json.load(self.stream)
        if not isinstance(payload, dict):
            raise ValueError("Metric input must be a JSON object")
        return payload
