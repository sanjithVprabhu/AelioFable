"""Live OTLP/HTTP intake: point your OTel collector or SDK exporter at Aelio.

POST /v1/traces accepts both OTLP encodings — application/json and
application/x-protobuf (decoded via opentelemetry-proto when installed) — and
spools each batch atomically as an OTLP JSON file in the output folder, the
exact format `aelio analyze` reads. Optional bearer-token auth. GET /healthz
for liveness.

This is the Python realisation of the intake layer (the Rust extraction from
opw-model remains an optimisation for later); durability here is
write-tmp-then-atomic-rename, one file per received batch.
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:  # protobuf decoding is optional; JSON always works
    from google.protobuf.json_format import MessageToDict
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )
    _HAVE_PROTO = True
except ImportError:  # pragma: no cover
    _HAVE_PROTO = False

MAX_BODY = 32 * 1024 * 1024  # 32 MiB request cap
_ID_FIELDS = ("traceId", "spanId", "parentSpanId")

# Attributes carrying prompt/completion text, tool results, or repeated tool
# schemas. Nothing downstream reads any of them, and in a measured run they
# were 83% of every byte stored. Dropped before the batch is written, so the
# "no message text is ingested" contract holds for what is on disk — not only
# for what analysis reads.
CONTENT_ATTRS = frozenset({
    # OTel GenAI
    "gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions",
    "gen_ai.tool.call.result", "gen_ai.tool.definitions", "gen_ai.prompt",
    "gen_ai.completion", "gen_ai.retrieval.documents", "gen_ai.memory.records",
    # Pydantic AI / Logfire
    "pydantic_ai.all_messages", "model_request_parameters", "logfire.json_schema",
    # OpenInference
    "input.value", "output.value", "llm.invocation_parameters", "metadata",
    # OpenLLMetry / Traceloop
    "traceloop.entity.input", "traceloop.entity.output",
    # Vercel AI SDK
    "ai.prompt", "ai.prompt.messages", "ai.response.text", "ai.response.object",
    "ai.toolCall.result",
})
# Prefixes for the indexed message families (llm.input_messages.0.…, etc.)
CONTENT_PREFIXES = ("gen_ai.prompt.", "gen_ai.completion.", "llm.input_messages.",
                    "llm.output_messages.", "llm.prompts.", "llm.choices.",
                    "llm.tools.", "retrieval.documents.", "ai.prompt.")
# Kept even though they look like content: tool arguments are the fact ledger
# that value and freshness rules evaluate.
KEEP_ALWAYS = frozenset({"gen_ai.tool.call.arguments", "tool.parameters"})


def is_content(key: str) -> bool:
    if key in KEEP_ALWAYS:
        return False
    return key in CONTENT_ATTRS or key.startswith(CONTENT_PREFIXES)


RESULT_KEYS = ("gen_ai.tool.call.result", "output.value", "traceloop.entity.output")
RESULT_HASHES_ATTR = "aelio.result.hashes"


def _result_hashes(span: dict) -> str | None:
    """Value hashes of a tool result, computed BEFORE the raw result is dropped.

    This is what keeps data-flow reconstruction possible under redaction: a
    hash proves step 5 consumed what step 2 produced, without ever storing an
    order total. No content reaches disk either way.
    """
    from .ir import hashes_of
    for a in span.get("attributes", []):
        if a.get("key") in RESULT_KEYS:
            v = a.get("value", {})
            raw = v.get("stringValue") if isinstance(v, dict) else v
            if isinstance(raw, str) and raw:
                pairs = hashes_of(raw)
                if pairs:
                    return json.dumps(pairs, separators=(",", ":"))
    return None


def redact(doc: dict) -> tuple[dict, int]:
    """Strip content-bearing attributes in place. Returns (doc, n_dropped)."""
    dropped = 0
    for rs in doc.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                attrs = span.get("attributes")
                if not attrs:
                    continue
                digest = _result_hashes(span)
                kept = [a for a in attrs if not is_content(str(a.get("key", "")))]
                dropped += len(attrs) - len(kept)
                if digest:
                    kept.append({"key": RESULT_HASHES_ATTR,
                                 "value": {"stringValue": digest}})
                span["attributes"] = kept
    return doc, dropped


def _hexify_ids(doc: dict) -> dict:
    """Protobuf `bytes` ids decode to base64; OTLP/JSON specifies lowercase hex.

    Normalising here means a trace carries the same id whether it arrived as
    JSON or protobuf — without this, ids from the two encodings never match
    and cross-source correlation silently fails.
    """
    import base64
    import binascii
    for rs in doc.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                for f in _ID_FIELDS:
                    v = span.get(f)
                    if not isinstance(v, str) or not v:
                        continue
                    try:
                        span[f] = base64.b64decode(v, validate=True).hex()
                    except (binascii.Error, ValueError):
                        pass  # already hex (or unrecognisable): leave it alone
    return doc


class IntakeServer:
    def __init__(self, out_dir: str, host: str = "127.0.0.1", port: int = 4318,
                 token: str | None = None, keep_content: bool = False):
        os.makedirs(out_dir, exist_ok=True)
        self.out_dir = out_dir
        self.token = token
        self.keep_content = keep_content
        self.received = 0
        self.rejected = 0
        self.attrs_redacted = 0
        self._seq = 0
        self._lock = threading.Lock()
        intake = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "aelio-intake"

            def log_message(self, *args):  # quiet by default
                pass

            def _reply(self, code: int, payload: dict):
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/healthz":
                    self._reply(200, {"status": "ok", "received": intake.received})
                else:
                    self._reply(404, {"error": "not found"})

            def do_POST(self):
                if self.path != "/v1/traces":
                    return self._reply(404, {"error": "only /v1/traces is served"})
                if intake.token:
                    auth = self.headers.get("Authorization", "")
                    if auth != f"Bearer {intake.token}":
                        intake.rejected += 1
                        return self._reply(401, {"error": "missing or bad bearer token"})
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > MAX_BODY:
                    intake.rejected += 1
                    return self._reply(413 if length > MAX_BODY else 400,
                                       {"error": "empty or oversized body"})
                body = self.rfile.read(length)
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
                try:
                    if ctype == "application/json":
                        doc = json.loads(body)
                        if not isinstance(doc, dict):
                            raise ValueError("not an OTLP document")
                    elif ctype == "application/x-protobuf":
                        if not _HAVE_PROTO:
                            intake.rejected += 1
                            return self._reply(415, {
                                "error": "protobuf support needs opentelemetry-proto; "
                                         "send application/json instead"})
                        msg = ExportTraceServiceRequest()
                        msg.ParseFromString(body)
                        doc = _hexify_ids(MessageToDict(msg))  # camelCase + hex ids
                    else:
                        intake.rejected += 1
                        return self._reply(415, {"error": f"unsupported content type {ctype!r}"})
                except (ValueError, json.JSONDecodeError, Exception) as e:  # noqa: BLE001
                    intake.rejected += 1
                    return self._reply(400, {"error": f"undecodable payload: {e}"})
                if not intake.keep_content:
                    doc, dropped = redact(doc)
                    intake.attrs_redacted += dropped
                intake._spool(doc)
                self._reply(200, {"partialSuccess": {}})

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        self.port = self._httpd.server_address[1]

    def _spool(self, doc: dict) -> None:
        with self._lock:
            self._seq += 1
            seq = self._seq
        name = f"traces-{int(time.time() * 1000)}-{seq:06d}.json"
        tmp = os.path.join(self.out_dir, f".{name}.tmp")
        with open(tmp, "w") as f:
            json.dump(doc, f)
        os.replace(tmp, os.path.join(self.out_dir, name))  # atomic: readers never
        self.received += 1                                  # see a partial file

    def serve_background(self) -> threading.Thread:
        t = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        t.start()
        return t

    def serve_forever(self):  # pragma: no cover - interactive path
        self._httpd.serve_forever()

    def shutdown(self):
        self._httpd.shutdown()
        self._httpd.server_close()
