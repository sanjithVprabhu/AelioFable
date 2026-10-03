"""Minimal OTLP/JSON span recorder with bounded, failure-tolerant export.

Used by the deterministic demo agent, the workflow runner and the external
example. Spans carry the Aelio enrichment attributes (`aelio.session_id`,
`aelio.task_id`, `aelio.run_id`, `aelio.operation_id`, `aelio.model_turn_id`,
`aelio.tool_batch_id`, `aelio.consumes`, ...) alongside OTel GenAI ones.

Export never raises into the observed agent: failures are counted, spans are
buffered up to `max_buffer`, and the oldest are dropped (and counted) beyond it.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from contextlib import contextmanager


def _val(v):
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, (dict, list)):
        return {"stringValue": json.dumps(v, sort_keys=True, default=str)}
    return {"stringValue": str(v)}


def attrs(d: dict) -> list:
    return [{"key": k, "value": _val(v)} for k, v in d.items() if v is not None]


def rand_hex(n: int) -> str:
    return os.urandom(n).hex()


class Span:
    def __init__(self, tracer, name, trace_id, parent_span_id, attributes, start_ns=None):
        self.tracer = tracer
        self.name = name
        self.trace_id = trace_id
        self.span_id = rand_hex(8)
        self.parent_span_id = parent_span_id
        self.attributes = dict(attributes)
        self.start_ns = start_ns or time.time_ns()
        self.end_ns = None
        self.status = 0
        self.events: list = []
        self.links: list = []

    def set(self, **kv) -> "Span":
        for k, v in kv.items():
            self.attributes[k.replace("__", ".")] = v
        return self

    def attr(self, key, value) -> "Span":
        self.attributes[key] = value
        return self

    def error(self, etype: str) -> None:
        self.status = 2
        self.attributes["error.type"] = etype

    def end(self, end_ns=None) -> None:
        if self.end_ns is None:
            self.end_ns = end_ns or time.time_ns()
            self.tracer._finished(self)

    def otlp(self) -> dict:
        d = {"traceId": self.trace_id, "spanId": self.span_id, "name": self.name,
             "startTimeUnixNano": str(self.start_ns),
             "endTimeUnixNano": str(self.end_ns) if self.end_ns else None,
             "attributes": attrs(self.attributes), "status": {"code": self.status or 1}}
        if self.parent_span_id:
            d["parentSpanId"] = self.parent_span_id
        if self.events:
            d["events"] = self.events
        if self.links:
            d["links"] = self.links
        return {k: v for k, v in d.items() if v is not None}


class Tracer:
    def __init__(self, sink, service_name: str, resource: dict | None = None,
                 max_buffer: int = 5000):
        self.sink = sink
        self.resource = {"service.name": service_name, **(resource or {})}
        self.max_buffer = max_buffer
        self._done: list[Span] = []
        self._lock = threading.Lock()
        self.export_failures = 0
        self.dropped_spans = 0
        self.exported_spans = 0

    def start(self, name: str, trace_id: str, parent: "Span | str | None" = None,
              **attributes) -> Span:
        pid = parent.span_id if isinstance(parent, Span) else parent
        return Span(self, name, trace_id, pid, attributes)

    @contextmanager
    def span(self, name: str, trace_id: str, parent=None, **attributes):
        s = self.start(name, trace_id, parent, **attributes)
        try:
            yield s
        except Exception as e:
            s.error(type(e).__name__)
            raise
        finally:
            s.end()

    def _finished(self, span: Span) -> None:
        with self._lock:
            self._done.append(span)
            over = len(self._done) - self.max_buffer
            if over > 0:
                del self._done[:over]
                self.dropped_spans += over

    def document(self, spans: list[Span]) -> dict:
        return {"resourceSpans": [{"resource": {"attributes": attrs(self.resource)},
                                   "scopeSpans": [{"scope": {"name": "aelio.otlp"},
                                                   "spans": [s.otlp() for s in spans]}]}]}

    def flush(self) -> bool:
        with self._lock:
            spans, self._done = self._done, []
        if not spans:
            return True
        body = json.dumps(self.document(spans)).encode()
        try:
            self.sink(body)
            self.exported_spans += len(spans)
            return True
        except Exception:  # noqa: BLE001 - observation must never break the agent
            self.export_failures += 1
            with self._lock:
                self._done = spans + self._done
                over = len(self._done) - self.max_buffer
                if over > 0:
                    del self._done[:over]
                    self.dropped_spans += over
            return False


class DirectSink:
    """Hands the serialized OTLP/JSON body to an in-process Ingestor."""

    def __init__(self, ingestor, source_id: str | None = None, profile: str | None = None):
        self.ingestor = ingestor
        self.source_id = source_id
        self.profile = profile

    def __call__(self, body: bytes) -> None:
        self.ingestor.accept(body, "application/json", "traces", source_id=self.source_id,
                             profile=self.profile)


class HttpSink:
    """POSTs OTLP/JSON to an OTLP/HTTP endpoint (e.g. http://127.0.0.1:8787/v1/traces)."""

    def __init__(self, url: str, token: str | None = None, timeout: float = 5.0):
        self.url = url
        self.token = token
        self.timeout = timeout

    def __call__(self, body: bytes) -> None:
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            if resp.status >= 300:
                raise OSError(f"intake returned {resp.status}")
