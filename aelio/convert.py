"""M2 production converter: a folder of OTLP JSON trace files -> event log.

Tolerates both OTLP JSON encodings (camelCase and snake_case), both GenAI
semconv attribute generations, and hostile input: unreadable files are counted
and skipped, never fatal; missing usage becomes `unknown`, never 0.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .events import Event, Quality, flatten


@dataclass
class ConvertResult:
    events: list[Event]
    quality: Quality
    files_read: int = 0
    files_skipped: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.files_read > 0 and bool(self.events)


def read_folder(path: str) -> ConvertResult:
    docs: list[dict] = []
    skipped: list[str] = []
    read = 0
    names = sorted(os.listdir(path)) if os.path.isdir(path) else []
    for name in names:
        if not name.endswith((".json", ".otlp.json")):
            continue
        full = os.path.join(path, name)
        try:
            with open(full) as f:
                doc = json.load(f)
            if not isinstance(doc, dict):
                raise ValueError("not an OTLP document")
            docs.append(doc)
            read += 1
        except (json.JSONDecodeError, ValueError, OSError):
            skipped.append(name)
    events, quality = flatten(docs)
    return ConvertResult(events=events, quality=quality,
                         files_read=read, files_skipped=skipped)
