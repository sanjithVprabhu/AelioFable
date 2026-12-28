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
from typing import Callable

try:  # protobuf decoding is optional; JSON always works
    from google.protobuf.json_format import MessageToDict
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
        ExportLogsServiceRequest,
    )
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
    # Aelio's explicit, opt-in prompt span
    "aelio.prompt.text",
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
#: A tool's JSON schema is application structure, not user data — it describes
#: what the agent *could* be asked to do, and contains nothing a customer said.
#: It was previously dropped with the content because it repeats identically on
#: every span; content-addressed it costs one copy, so the size reason is gone
#: and the privacy reason never applied.
KEEP_ALWAYS = frozenset({"gen_ai.tool.call.arguments", "tool.parameters",
                         "aelio.tool.schema"})


#: Named retention profiles, in increasing order of what reaches disk.
#:
#: Retention stops being a pair of booleans buried in a constructor and becomes
#: a named posture an operator chooses and an auditor can be shown. That matters
#: more, not less, once message text is retained on purpose: "we never store it"
#: is a simpler claim than "we store exactly this, by policy, and here is which
#: policy produced this row" — but only the second one survives a product that
#: has to search what people said.
#:
#:   redacted  today's default. Prompts, completions, tool results, exception
#:             bodies and stacktraces are dropped before anything is written.
#:   messages  the text of user and assistant messages recorded through
#:             `record_prompt` / `record_answer` is kept. Everything else —
#:             tool results, framework message dumps, stacktraces — still goes.
#:             This is the tier semantic search needs.
#:   full      no redaction at all. Debugging and replay; not a posture to run
#:             a regulated workload on.
RETENTION_PROFILES = ("redacted", "messages", "full")


#: Bodies of context messages whose role is tool output. Retaining the context
#: and retaining tool payloads are separate decisions: an operator may want
#: intent search without keeping every order total the agent ever read. When
#: withheld, the hash and the role survive — so the *shape* of the context is
#: intact and only the payload is gone.
MESSAGE_HASH_ATTR = "aelio.message.hash"
MESSAGE_ROLE_ATTR = "aelio.prompt.role"


def profile_flags(profile: str) -> tuple[bool, bool]:
    """A profile name -> (keep_content, keep_prompts)."""
    if profile not in RETENTION_PROFILES:
        raise ValueError(f"unknown retention profile {profile!r}; "
                         f"expected one of {', '.join(RETENTION_PROFILES)}")
    return {"redacted": (False, False),
            "messages": (False, True),
            "full": (True, False)}[profile]


def profile_name(keep_content: bool, keep_prompts: bool,
                 tool_payloads: bool = False) -> str:
    """The inverse, so a server configured the old way still reports a name."""
    if keep_content:
        return "full"
    if not keep_prompts:
        return "redacted"
    return "messages+tools" if tool_payloads else "messages"


def is_content(key: str, keep_prompts: bool = False) -> bool:
    if key in KEEP_ALWAYS:
        return False
    if keep_prompts and key == "aelio.prompt.text":
        return False
    return key in CONTENT_ATTRS or key.startswith(CONTENT_PREFIXES)


RESULT_KEYS = ("gen_ai.tool.call.result", "output.value", "traceloop.entity.output")
RESULT_HASHES_ATTR = "aelio.result.hashes"

#: Content carried on span *events* rather than span attributes.
#:
#: `exception.type` is a class name and is the failure signal itself, so it
#: stays. `exception.message` and `exception.stacktrace` are free text: a
#: stacktrace embeds local file paths and source lines, and an exception
#: message routinely quotes the argument that caused it ("no such customer:
#: ada@example.com"). Both are exactly the content this intake exists to drop,
#: and they were previously written to disk in full because redaction only
#: ever walked `span["attributes"]`.
EVENT_CONTENT_ATTRS = frozenset({"exception.message", "exception.stacktrace"})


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


def redact(doc: dict, keep_prompts: bool = False) -> tuple[dict, int]:
    """Strip content-bearing attributes in place. Returns (doc, n_dropped)."""
    dropped = 0
    for rs in doc.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                attrs = span.get("attributes")
                if not attrs:
                    continue
                digest = _result_hashes(span)
                kept = [a for a in attrs
                        if not is_content(str(a.get("key", "")), keep_prompts)]
                dropped += len(attrs) - len(kept)
                if digest:
                    kept.append({"key": RESULT_HASHES_ATTR,
                                 "value": {"stringValue": digest}})
                span["attributes"] = kept
                dropped += _redact_events(span)
    return doc, dropped


def redact_logs(doc: dict) -> tuple[dict, int]:
    """Strip content from an OTLP logs document, keeping the failure signal.

    A log record's `body` is free text by definition, and an exception record's
    body is usually the message or the whole stacktrace — so the body goes
    entirely, along with the same attributes stripped from span events.
    `exception.type` and the trace/span ids stay: those are what make the
    record joinable and actionable, and neither is content.

    The `code.file.path` / `code.function.name` / `code.line.number` attributes
    a logging SDK attaches are kept, which is a deliberate line rather than an
    oversight: a stacktrace goes because it is unbounded free text that
    routinely quotes the argument that caused the error, not merely because it
    names files. The `code.*` attributes are bounded, structured, and describe
    your application rather than your user. If your source paths are themselves
    sensitive, run the intake with a collector processor that drops them.
    """
    dropped = 0
    for rl in doc.get("resourceLogs") or doc.get("resource_logs") or []:
        for sl in rl.get("scopeLogs") or rl.get("scope_logs") or []:
            for rec in (sl.get("logRecords") or sl.get("log_records") or []):
                if rec.pop("body", None) is not None:
                    dropped += 1
                attrs = rec.get("attributes")
                if not attrs:
                    continue
                kept = [a for a in attrs
                        if str(a.get("key", "")) not in EVENT_CONTENT_ATTRS]
                dropped += len(attrs) - len(kept)
                rec["attributes"] = kept
    return doc, dropped


def _redact_events(span: dict) -> int:
    """Strip content from span events. Returns the number of attributes dropped."""
    dropped = 0
    for ev in span.get("events") or []:
        eattrs = ev.get("attributes")
        if not eattrs:
            continue
        kept = [a for a in eattrs
                if str(a.get("key", "")) not in EVENT_CONTENT_ATTRS]
        dropped += len(eattrs) - len(kept)
        ev["attributes"] = kept
    return dropped


def _hexify_ids(doc: dict) -> dict:
    """Protobuf `bytes` ids decode to base64; OTLP/JSON specifies lowercase hex.

    Normalising here means a trace carries the same id whether it arrived as
    JSON or protobuf — without this, ids from the two encodings never match
    and cross-source correlation silently fails.
    """
    import base64
    import binascii

    def hexify(rec: dict) -> None:
        for f in _ID_FIELDS:
            v = rec.get(f)
            if not isinstance(v, str) or not v:
                continue
            try:
                rec[f] = base64.b64decode(v, validate=True).hex()
            except (binascii.Error, ValueError):
                pass  # already hex (or unrecognisable): leave it alone

    for rs in doc.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                hexify(span)
    # Log records carry the same ids, and they are the whole join key: a
    # base64 trace id never matches the hex one on the span it describes, so
    # the exception would silently attach to nothing.
    for rl in doc.get("resourceLogs", []):
        for sl in rl.get("scopeLogs", []):
            for rec in (sl.get("logRecords") or []):
                hexify(rec)
    return doc


class _IntakeHTTPServer(ThreadingHTTPServer):
    # Collector bursts can arrive before the serving thread accepts sockets.
    # The stdlib backlog of 5 can reset otherwise valid concurrent exports.
    request_queue_size = 64


class IntakeServer:
    def __init__(self, out_dir: str, host: str = "127.0.0.1", port: int = 4318,
                 token: str | None = None, keep_content: bool = False,
                 keep_prompts: bool = False, retention: str | None = None,
                 tool_payloads: bool = False,
                 on_batch: Callable[[dict, str], None] | None = None):
        os.makedirs(out_dir, exist_ok=True)
        # `retention` is the way to say this now; the two booleans stay so that
        # every existing caller keeps working and means exactly what it meant.
        if retention is not None:
            keep_content, keep_prompts = profile_flags(retention)
        self.out_dir = out_dir
        self.token = token
        self.keep_content = keep_content
        self.keep_prompts = keep_prompts
        self.tool_payloads = tool_payloads
        self.retention = profile_name(keep_content, keep_prompts, tool_payloads)
        #: Hashes whose bodies are already spooled. The saving is here: a
        #: message resent on every turn is written once. Grows with distinct
        #: messages, not with traffic — but it does grow, and a very
        #: long-lived intake will want this bounded.
        self._seen_hashes: set = set()
        self.bodies_deduped = 0
        self.on_batch = on_batch
        self.received = 0
        self.rejected = 0
        self.logs_received = 0
        self.metrics_discarded = 0
        self.attrs_redacted = 0
        self.callback_errors = 0
        self.last_callback_error: str | None = None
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
                    self._reply(200, {"status": "ok", "received": intake.received,
                                      "retention": intake.retention,
                                      "bodies_deduped": intake.bodies_deduped,
                                      "rejected": intake.rejected,
                                      "logs_received": intake.logs_received,
                                      "metrics_discarded": intake.metrics_discarded,
                                      "callback_errors": intake.callback_errors})
                else:
                    self._reply(404, {"error": "not found"})

            def do_POST(self):
                # A collector configured with all three pipelines POSTs to all
                # three paths. Metrics carry no case identity and Aelio has
                # nothing to do with them — but 404ing makes the collector
                # retry and back off, which looks like an outage rather than a
                # design decision. Accept and drop, and say so on /healthz.
                if self.path == "/v1/metrics":
                    intake.metrics_discarded += 1
                    return self._reply(200, {"partialSuccess": {},
                                             "aelio": "metrics discarded"})
                if self.path not in ("/v1/traces", "/v1/logs"):
                    return self._reply(404, {
                        "error": "served: /v1/traces, /v1/logs, /v1/metrics"})
                is_logs = self.path == "/v1/logs"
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
                        msg = (ExportLogsServiceRequest() if is_logs
                               else ExportTraceServiceRequest())
                        msg.ParseFromString(body)
                        doc = _hexify_ids(MessageToDict(msg))  # camelCase + hex ids
                    else:
                        intake.rejected += 1
                        return self._reply(415, {"error": f"unsupported content type {ctype!r}"})
                except (ValueError, json.JSONDecodeError, Exception) as e:  # noqa: BLE001
                    intake.rejected += 1
                    return self._reply(400, {"error": f"undecodable payload: {e}"})
                if not is_logs:
                    intake.attrs_redacted += intake._dedup_messages(doc)
                if not intake.keep_content:
                    doc, dropped = (redact_logs(doc) if is_logs else
                                    redact(doc, keep_prompts=intake.keep_prompts))
                    intake.attrs_redacted += dropped
                if is_logs:
                    intake.logs_received += 1
                path = intake._spool(doc, prefix="logs" if is_logs else "traces")
                if intake.on_batch:
                    try:
                        intake.on_batch(doc, path)
                    except Exception as exc:  # noqa: BLE001 - raw spool is durable
                        intake.callback_errors += 1
                        intake.last_callback_error = f"{type(exc).__name__}: {exc}"
                self._reply(200, {"partialSuccess": {}})

        self._httpd = _IntakeHTTPServer((host, port), Handler)
        self.port = self._httpd.server_address[1]

    def _dedup_messages(self, doc: dict) -> int:
        """Drop message bodies already stored, and tool payloads if withheld.

        Deduping here rather than at analysis time is the whole point: the
        bytes never reach the spool, so the saving is on disk and not merely in
        memory. Returns the number of body attributes dropped.
        """
        dropped = 0
        for rs in doc.get("resourceSpans", []):
            for ss in rs.get("scopeSpans", []):
                for span in ss.get("spans", []):
                    attrs = span.get("attributes") or []
                    h = role = None
                    for a in attrs:
                        if a.get("key") == MESSAGE_HASH_ATTR:
                            h = (a.get("value") or {}).get("stringValue")
                        elif a.get("key") == MESSAGE_ROLE_ATTR:
                            role = (a.get("value") or {}).get("stringValue")
                    if not h:
                        continue
                    from .messages import TOOL_ROLES
                    withheld = (role or "").lower() in TOOL_ROLES and \
                        not self.tool_payloads and not self.keep_content
                    with self._lock:
                        seen = h in self._seen_hashes
                        self._seen_hashes.add(h)
                    if not (seen or withheld):
                        continue
                    # Keep the hash and the role; drop only the body. The slot
                    # stays visible in the context either way.
                    kept = [a for a in attrs
                            if a.get("key") not in ("aelio.prompt.text",
                                                    "aelio.tool.schema")]
                    if len(kept) != len(attrs):
                        dropped += len(attrs) - len(kept)
                        if seen:
                            self.bodies_deduped += 1
                    span["attributes"] = kept
        return dropped

    def _spool(self, doc: dict, prefix: str = "traces") -> str:
        with self._lock:
            self._seq += 1
            seq = self._seq
        name = f"{prefix}-{int(time.time() * 1000)}-{seq:06d}.json"
        tmp = os.path.join(self.out_dir, f".{name}.tmp")
        with open(tmp, "w") as f:
            json.dump(doc, f)
        final = os.path.join(self.out_dir, name)
        os.replace(tmp, final)  # atomic: readers never see a partial file
        with self._lock:
            self.received += 1
        return final

    def serve_background(self) -> threading.Thread:
        t = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        t.start()
        return t

    def serve_forever(self):  # pragma: no cover - interactive path
        self._httpd.serve_forever()

    def shutdown(self):
        self._httpd.shutdown()
        self._httpd.server_close()
