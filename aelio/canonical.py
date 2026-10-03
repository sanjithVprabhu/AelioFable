"""Canonical event schema v9: OTLP spans/log records -> identity-bearing rows.

One OTLP span may yield several canonical events; each row's `event_id`
includes the semantic slot (`op`, `exception:<n>`), the source namespace, the
trace id and the span id, so the same source span delivered twice — in the
same or a differently named batch — always produces the same identity.

Identity provenance is recorded on every row (`identity_source`):
  explicit        the application supplied `aelio.run_id` / `aelio.task_id`
  legacy_trace    no run id: the trace is the run (documented legacy derivation)
  derived_single  no task id: the task is the run itself (no cross-run links invented)
  unknown         the value was absent; never guessed from proximity or prompt text
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re

from .events import attr_value, convention, span_failure
from .intake import CONTENT_ATTRS, CONTENT_PREFIXES, EVENT_CONTENT_ATTRS, KEEP_ALWAYS

EVENT_SCHEMA_VERSION = 9
ADAPTER_VERSION = "otlp-genai-aelio/1"

COLUMNS: list[tuple[str, str]] = [
    ("event_id", "string"), ("schema_version", "int32"), ("adapter", "string"),
    ("source_id", "string"), ("batch_key", "string"),
    ("agent_id", "string"), ("deployment_id", "string"),
    ("session_id", "string"), ("task_id", "string"), ("run_id", "string"),
    ("operation_id", "string"), ("identity_source", "string"),
    ("trace_id", "string"), ("span_id", "string"), ("parent_span_id", "string"),
    ("links", "string"), ("slot", "string"),
    ("kind", "string"), ("name", "string"), ("model_turn_id", "string"),
    ("model_turn_source", "string"), ("tool_call_id", "string"), ("tool_batch_id", "string"),
    ("batch_source", "string"), ("attempt", "int32"), ("retry_of", "string"),
    ("parent_operation_id", "string"), ("ts_start_ns", "int64"), ("ts_end_ns", "int64"),
    ("status", "string"), ("error_category", "string"), ("business_error", "string"),
    ("input_tokens", "int64"), ("output_tokens", "int64"), ("cached_tokens", "int64"),
    ("usage_source", "string"), ("provider", "string"), ("model", "string"),
    ("consumes", "string"), ("facts", "string"), ("mode", "string"),
    ("workflow_id", "string"), ("workflow_version", "int32"), ("workflow_node", "string"),
    ("activation_id", "string"), ("policy_id", "string"), ("gate_verdict", "string"),
    ("fallback_reason", "string"), ("run_status", "string"), ("task_status", "string"),
    ("completion_reason", "string"), ("result", "string"), ("app_label", "string"),
    ("objective", "string"), ("run_seq", "int32"), ("resource", "string"),
    ("arguments", "string"), ("content", "string"), ("content_availability", "string"),
    ("retention_profile", "string"), ("redaction_version", "string"),
    ("fixture", "bool"), ("experiment_id", "string"), ("payload_hash", "string"),
]
COLUMN_NAMES = [c for c, _ in COLUMNS]

REDACTION_VERSION = "redact/3"
#: Vendor fields that carry user or tool content but are not in the shared
#: legacy list: Pydantic AI's agent output and Logfire's formatted message
#: (which interpolates arguments), and older Pydantic AI tool attributes.
FRAMEWORK_CONTENT_ATTRS = frozenset({"final_result", "logfire.msg", "tool_response",
                                     "all_messages_events", "events"})
#: Vendor spellings of tool arguments: masked with the argument allow-list, the
#: same as `gen_ai.tool.call.arguments`.
ARGUMENT_ATTRS = ("gen_ai.tool.call.arguments", "aelio.tool.arguments", "tool.parameters",
                  "tool_arguments")
#: Dialects recognised on the platform path, with the fixture versions tested.
DIALECTS = {"openinference": "openinference.instrumentation.langchain (LangChain)",
            "openllmetry": "opentelemetry.instrumentation.langchain / traceloop",
            "pydantic_ai": "pydantic-ai 2.37 (instrument version 5)",
            "otel_genai": "OpenTelemetry GenAI semantic conventions",
            "aelio": "aelio.* explicit identity attributes"}
_OI_KINDS = {"LLM": "model", "EMBEDDING": "model", "TOOL": "tool"}
_TRACELOOP_KINDS = {"tool": "tool", "llm": "model"}
RETENTION_PROFILES = ("redacted", "messages", "full")
#: Argument keys retained under the `redacted` profile. Everything else in a
#: tool-argument object is replaced by a marker before the spool is written.
DEFAULT_ARGUMENT_ALLOWLIST = ("category", "max_price", "budget", "features", "product_id",
                              "product_ids", "limit", "locale", "sort", "status")
REDACTED = "[redacted]"
_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
]
_ID_FIELDS = ("traceId", "spanId", "parentSpanId")


class PayloadError(ValueError):
    pass


def scrub(text: str) -> str:
    for p in _SECRET_PATTERNS:
        text = p.sub(REDACTED, text)
    return text


def _hex(v):
    if not isinstance(v, str) or not v:
        return v
    if re.fullmatch(r"[0-9a-fA-F]+", v) and len(v) in (16, 32):
        return v.lower()
    try:
        return base64.b64decode(v, validate=True).hex()
    except (binascii.Error, ValueError):
        return v


def decode(body: bytes, content_type: str, signal: str) -> dict:
    """Decode an OTLP/HTTP body (JSON or protobuf) into the JSON mapping."""
    ctype = (content_type or "application/json").split(";")[0].strip().lower()
    if ctype in ("application/json", ""):
        try:
            doc = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise PayloadError(f"body is not valid JSON: {e}") from None
    elif ctype == "application/x-protobuf":
        try:
            from google.protobuf.json_format import MessageToDict
            if signal == "logs":
                from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
                    ExportLogsServiceRequest as Msg)
            elif signal == "metrics":
                from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
                    ExportMetricsServiceRequest as Msg)
            else:
                from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
                    ExportTraceServiceRequest as Msg)
        except ImportError:
            raise PayloadError("protobuf OTLP needs the opentelemetry-proto package; "
                               "send application/json or install aelio[web]") from None
        msg = Msg()
        try:
            msg.ParseFromString(body)
        except Exception as e:  # noqa: BLE001 - protobuf raises DecodeError subclasses
            raise PayloadError(f"body is not a valid OTLP protobuf message: {e}") from None
        doc = MessageToDict(msg)
    else:
        raise PayloadError(f"unsupported content type {ctype!r}; "
                           f"use application/json or application/x-protobuf")
    if not isinstance(doc, dict):
        raise PayloadError("OTLP body must be a JSON object")
    key = {"traces": "resourceSpans", "logs": "resourceLogs",
           "metrics": "resourceMetrics"}[signal]
    if key not in doc:
        alt = {"resourceSpans": "resource_spans", "resourceLogs": "resource_logs",
               "resourceMetrics": "resource_metrics"}[key]
        if alt in doc:
            doc[key] = doc.pop(alt)
        else:
            raise PayloadError(f"OTLP {signal} body has no {key!r} field")
    if not isinstance(doc[key], list):
        raise PayloadError(f"{key!r} must be a list")
    for rec in _iter_records(doc):
        for f in _ID_FIELDS:
            if f in rec:
                rec[f] = _hex(rec[f])
    return doc


def _iter_records(doc: dict):
    for rs in doc.get("resourceSpans") or []:
        for ss in rs.get("scopeSpans") or rs.get("scope_spans") or []:
            yield from ss.get("spans") or []
    for rl in doc.get("resourceLogs") or []:
        for sl in rl.get("scopeLogs") or rl.get("scope_logs") or []:
            yield from sl.get("logRecords") or sl.get("log_records") or []


def _str_attr(attrs: list, key: str):
    for a in attrs:
        if a.get("key") == key:
            v = a.get("value", {})
            return v.get("stringValue") if isinstance(v, dict) else v
    return None


def redact_doc(doc: dict, profile: str = "redacted",
               allowlist=DEFAULT_ARGUMENT_ALLOWLIST) -> int:
    """Apply a retention profile in place, before anything is written durably.

    Records which content keys were present but withheld in
    `aelio.redacted.keys`, so a reader can tell "redacted by policy" from
    "never captured". Returns the number of fields dropped or masked.
    """
    if profile not in RETENTION_PROFILES:
        raise ValueError(f"unknown retention profile {profile!r}")
    dropped = 0
    for span in (s for rs in doc.get("resourceSpans") or []
                 for ss in rs.get("scopeSpans") or [] for s in ss.get("spans") or []):
        attrs = span.get("attributes") or []
        kept, withheld = [], []
        for a in attrs:
            k = str(a.get("key", ""))
            v = a.get("value", {})
            if k in ARGUMENT_ATTRS and profile != "full":
                raw = v.get("stringValue") if isinstance(v, dict) else v
                masked, n = _mask_arguments(raw, allowlist)
                dropped += n
                if n:
                    withheld.append(k)
                kept.append({"key": k, "value": {"stringValue": masked}})
                continue
            if k == "aelio.result" and profile == "redacted":
                raw = v.get("stringValue") if isinstance(v, dict) else v
                res = _loads(raw)
                if isinstance(res, dict) and res.get("answer_text"):
                    res["answer_text"] = None
                    res["answer_text_availability"] = "redacted"
                    withheld.append("aelio.result.answer_text")
                    dropped += 1
                kept.append({"key": k, "value": {"stringValue": json.dumps(res)}})
                continue
            content = (k in CONTENT_ATTRS or k in FRAMEWORK_CONTENT_ATTRS
                       or k.startswith(CONTENT_PREFIXES)) and k not in KEEP_ALWAYS
            if content:
                if profile == "full" or (profile == "messages" and k in (
                        "aelio.prompt.text", "gen_ai.input.messages", "gen_ai.output.messages")):
                    raw = v.get("stringValue") if isinstance(v, dict) else v
                    if isinstance(raw, str):
                        kept.append({"key": k, "value": {"stringValue": scrub(raw)}})
                        continue
                    kept.append(a)
                    continue
                withheld.append(k)
                dropped += 1
                continue
            # anything else is structure, but an unrecognised vendor field may
            # still carry a credential or address: scrub every string value
            kept.append(_scrub_attr(a))
        if withheld:
            kept.append({"key": "aelio.redacted.keys",
                         "value": {"stringValue": ",".join(sorted(set(withheld)))}})
        span["attributes"] = kept
        for ev in span.get("events") or []:
            ea = ev.get("attributes") or []
            keep = [_scrub_attr(a) for a in ea if str(a.get("key", "")) not in EVENT_CONTENT_ATTRS
                    or profile == "full"]
            dropped += len(ea) - len(keep)
            ev["attributes"] = keep
    for rec in (r for rl in doc.get("resourceLogs") or []
                for sl in rl.get("scopeLogs") or [] for r in sl.get("logRecords") or []):
        if profile != "full" and rec.pop("body", None) is not None:
            dropped += 1
        elif isinstance(rec.get("body"), dict):
            rec["body"] = _scrub_attr({"value": rec["body"]})["value"]
        ea = rec.get("attributes") or []
        keep = [_scrub_attr(a) for a in ea if str(a.get("key", "")) not in EVENT_CONTENT_ATTRS
                or profile == "full"]
        dropped += len(ea) - len(keep)
        rec["attributes"] = keep
    return dropped


def _scrub_attr(a: dict) -> dict:
    v = a.get("value")
    if isinstance(v, dict) and isinstance(v.get("stringValue"), str):
        return {**a, "value": {**v, "stringValue": scrub(v["stringValue"])}}
    return a


def _loads(raw):
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _mask_arguments(raw, allowlist) -> tuple[str, int]:
    obj = _loads(raw)
    if not isinstance(obj, dict):
        return (REDACTED if raw else raw), (1 if raw else 0)
    n = 0
    out = {}
    for k, v in obj.items():
        if k in allowlist and not isinstance(v, (dict, list)) or (
                k in allowlist and isinstance(v, list) and all(
                    isinstance(x, (str, int, float)) for x in v)):
            out[k] = scrub(v) if isinstance(v, str) else v
        else:
            out[k] = REDACTED
            n += 1
    return json.dumps(out, sort_keys=True), n


def _res_attrs(resource: dict) -> dict:
    out = {}
    for a in (resource or {}).get("attributes", []):
        v = a.get("value", {})
        if isinstance(v, dict):
            for k in ("stringValue", "intValue", "boolValue", "doubleValue"):
                if k in v:
                    out[a.get("key")] = v[k]
                    break
        else:
            out[a.get("key")] = v
    return out


def _int(v):
    try:
        return int(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _digest(*parts) -> str:
    h = hashlib.sha256("\x1f".join("" if p is None else str(p) for p in parts).encode())
    return h.hexdigest()[:24]


def _ns(ns: str, raw):
    if raw is None or raw == "":
        return None
    raw = str(raw)
    return raw if raw.startswith(ns + ":") else f"{ns}:{raw}"


_KIND_BY_OP = {"invoke_agent": "run", "chat": "model", "text_completion": "model",
               "generate_content": "model", "execute_tool": "tool",
               "embeddings": "model"}


def _kind(span: dict) -> str:
    name = str(span.get("name") or "")
    op = attr_value(span, "gen_ai.operation.name")
    explicit = attr_value(span, "aelio.kind")
    if explicit:
        return str(explicit)
    if name.startswith("aelio.gate"):
        return "gate"
    if op in _KIND_BY_OP:
        return _KIND_BY_OP[op]
    oi = attr_value(span, "openinference.span.kind")
    if oi and str(oi).upper() in _OI_KINDS:
        return _OI_KINDS[str(oi).upper()]
    tl = attr_value(span, "traceloop.span.kind")
    if tl and str(tl).lower() in _TRACELOOP_KINDS:
        return _TRACELOOP_KINDS[str(tl).lower()]
    if attr_value(span, "gen_ai.tool.name", "tool.name"):
        return "tool"
    if attr_value(span, "gen_ai.request.model", "gen_ai.response.model", "llm.model_name"):
        return "model"
    return "operation"


def dialect(span: dict, scope: str = "") -> str:
    """The instrumentation dialect, from the span's own markers, else its scope."""
    c = convention(span)
    if c in ("openinference", "openllmetry", "pydantic_ai"):
        return c
    sc = (scope or "").lower()
    if "openinference" in sc:
        return "openinference"
    if "pydantic" in sc or "logfire" in sc:
        return "pydantic_ai"
    if "traceloop" in sc or sc.startswith("opentelemetry.instrumentation.langchain"):
        return "openllmetry"
    if attr_value(span, "aelio.run_id", "aelio.task_id"):
        return "aelio"
    return "otel_genai" if c == "otel_genai" else "unknown"


def normalize(doc: dict, namespace: str, source_id: str, batch_key: str,
              profile: str, signal: str = "traces") -> tuple[list[dict], dict]:
    """Canonical rows from one redacted OTLP document, plus diagnostics."""
    rows: list[dict] = []
    diag = {"spans": 0, "log_records": 0, "unknown_kind": 0, "invalid_timestamps": 0,
            "missing_run_identity": 0, "exceptions": 0}
    for rs in doc.get("resourceSpans") or []:
        res = _res_attrs(rs.get("resource") or {})
        for ss in rs.get("scopeSpans") or []:
            scope = str((ss.get("scope") or {}).get("name") or "")
            for span in ss.get("spans") or []:
                diag["spans"] += 1
                row = _span_row(span, res, namespace, source_id, batch_key, profile, diag)
                d = dialect(span, scope)
                row["adapter"] = f"{ADAPTER_VERSION}+{d}"
                diag.setdefault("dialects", {})
                diag["dialects"][d] = diag["dialects"].get(d, 0) + 1
                rows.append(row)
    for rl in doc.get("resourceLogs") or []:
        res = _res_attrs(rl.get("resource") or {})
        for sl in rl.get("scopeLogs") or []:
            for i, rec in enumerate(sl.get("logRecords") or []):
                diag["log_records"] += 1
                row = _log_row(rec, res, namespace, source_id, batch_key, profile, diag)
                if row:
                    rows.append(row)
    for r in rows:
        r["payload_hash"] = _payload_hash(r)
    return rows, diag


def _payload_hash(r: dict) -> str:
    body = {k: v for k, v in r.items() if k not in ("batch_key", "payload_hash")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _base(namespace, source_id, batch_key, profile) -> dict:
    r = {c: None for c in COLUMN_NAMES}
    r.update(schema_version=EVENT_SCHEMA_VERSION, adapter=ADAPTER_VERSION,
             source_id=source_id, batch_key=batch_key, retention_profile=profile,
             redaction_version=REDACTION_VERSION, fixture=False)
    return r


def _span_row(span, res, ns, source_id, batch_key, profile, diag) -> dict:
    def a(*keys):
        return attr_value(span, *keys)

    r = _base(ns, source_id, batch_key, profile)
    trace = _hex(span.get("traceId") or "")
    sid = _hex(span.get("spanId") or "")
    r["trace_id"], r["span_id"] = trace, sid
    r["parent_span_id"] = _hex(span.get("parentSpanId")) or None
    links = [{"trace_id": _hex(lk.get("traceId")), "span_id": _hex(lk.get("spanId"))}
             for lk in span.get("links") or []]
    r["links"] = json.dumps(links) if links else None
    kind = _kind(span)
    if kind not in ("run", "model", "tool", "gate", "routing", "validate", "fallback",
                    "workflow", "operation", "message"):
        diag["unknown_kind"] += 1
        kind = "operation"
    r["kind"] = kind
    r["slot"] = "op"
    r["name"] = str(a("gen_ai.tool.name", "tool.name") or a("aelio.name")
                    or (a("traceloop.entity.name") if kind == "tool" else None)
                    or span.get("name") or "")
    if kind == "model":
        r["name"] = "model"
    raw_run = a("aelio.run_id")
    if raw_run:
        r["run_id"] = _ns(ns, raw_run)
        ident = "explicit"
    else:
        r["run_id"] = f"{ns}:trace:{trace}" if trace else None
        ident = "legacy_trace"
        if not trace:
            diag["missing_run_identity"] += 1
    raw_task = a("aelio.task_id")
    r["task_id"] = _ns(ns, raw_task)
    raw_session = a("aelio.session_id", "gen_ai.conversation.id", "session.id")
    r["session_id"] = _ns(ns, raw_session)
    r["identity_source"] = ident if raw_task or ident == "legacy_trace" else "explicit_run_only"
    r["agent_id"] = str(a("aelio.agent.id", "gen_ai.agent.name") or res.get("aelio.agent.id")
                        or res.get("service.name") or "unknown-agent")
    r["deployment_id"] = str(a("aelio.deployment.id") or res.get("aelio.deployment.id")
                             or res.get("service.version") or "unknown")
    r["operation_id"] = _ns(ns, a("aelio.operation_id")) or f"{ns}:{trace}:{sid}"
    r["event_id"] = _digest(ns, trace, sid, "op")
    start, end = _int(span.get("startTimeUnixNano")), _int(span.get("endTimeUnixNano"))
    if start is not None and end is not None and end < start:
        diag["invalid_timestamps"] += 1
        end = None
        r["error_category"] = "clock_anomaly"
    r["ts_start_ns"], r["ts_end_ns"] = start, end
    failed, etype = span_failure(span)
    r["status"] = "error" if failed else ("ok" if (span.get("status") or {}).get("code") in (
        1, "1", "STATUS_CODE_OK") or end else "unset")
    if etype:
        r["error_category"] = etype
    biz = a("aelio.tool.business_status", "aelio.business_error")
    if biz and str(biz) not in ("ok", "false"):
        r["business_error"] = str(a("aelio.error.category") or biz)
    r["model_turn_id"] = _ns(ns, a("aelio.model_turn_id"))
    r["model_turn_source"] = "explicit" if r["model_turn_id"] else (
        "span" if kind == "model" else None)
    if kind == "model" and not r["model_turn_id"]:
        r["model_turn_id"] = r["operation_id"]
    r["tool_call_id"] = a("gen_ai.tool.call.id", "tool_call.id")
    r["tool_batch_id"] = _ns(ns, a("aelio.tool_batch_id"))
    r["batch_source"] = "explicit" if r["tool_batch_id"] else None
    r["attempt"] = _int(a("aelio.attempt")) or 1
    r["retry_of"] = _ns(ns, a("aelio.retry_of"))
    r["parent_operation_id"] = _ns(ns, a("aelio.parent_operation_id"))
    # aggregated usage on an agent span repeats its children and is never read
    it = _int(a("gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens",
                "llm.token_count.prompt"))
    ot = _int(a("gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens",
                "llm.token_count.completion"))
    ct = _int(a("gen_ai.usage.cache_read_input_tokens", "gen_ai.usage.cached_tokens",
                "gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cached_input_tokens",
                "llm.token_count.prompt_details.cache_read"))
    r["input_tokens"], r["output_tokens"], r["cached_tokens"] = it, ot, ct
    src = a("aelio.usage.source")
    r["usage_source"] = str(src) if src else ("provider" if it is not None or ot is not None
                                              else ("unknown" if kind == "model" else None))
    r["provider"] = a("gen_ai.provider.name", "gen_ai.system", "llm.provider", "llm.system")
    r["model"] = a("gen_ai.request.model", "gen_ai.response.model", "llm.model_name")
    cons = _loads(a("aelio.consumes"))
    if isinstance(cons, list):
        r["consumes"] = json.dumps([_ns(ns, c) for c in cons])
    facts = _loads(a("aelio.facts"))
    if isinstance(facts, dict):
        r["facts"] = json.dumps(facts, sort_keys=True)
    for col, key in (("mode", "aelio.mode"), ("workflow_id", "aelio.workflow.id"),
                     ("workflow_node", "aelio.workflow.node"),
                     ("activation_id", "aelio.activation.id"),
                     ("policy_id", "aelio.policy.id"), ("gate_verdict", "aelio.gate.verdict"),
                     ("fallback_reason", "aelio.fallback.reason"),
                     ("run_status", "aelio.run.status"), ("task_status", "aelio.task.status"),
                     ("completion_reason", "aelio.run.completion_reason"),
                     ("app_label", "aelio.family"), ("objective", "aelio.objective"),
                     ("resource", "aelio.resource"), ("experiment_id", "aelio.experiment.id")):
        v = a(key)
        r[col] = None if v is None else str(v)
    if kind == "gate" and not r["gate_verdict"]:
        r["gate_verdict"] = str(a("aelio.decision", "aelio.gate.decision") or "") or None
    r["workflow_version"] = _int(a("aelio.workflow.version"))
    r["run_seq"] = _int(a("aelio.run.seq"))
    r["fixture"] = bool(a("aelio.fixture"))
    result = a("aelio.result")
    if result:
        r["result"] = result if isinstance(result, str) else json.dumps(result)
    args = a(*ARGUMENT_ATTRS)
    if args is not None:
        r["arguments"] = args if isinstance(args, str) else json.dumps(args)
    content = {}
    for key, label in (("aelio.prompt.text", "prompt"), ("gen_ai.input.messages", "input"),
                       ("gen_ai.output.messages", "output"),
                       ("gen_ai.tool.call.result", "tool_result")):
        v = a(key)
        if v is not None:
            content[label] = v
    withheld = a("aelio.redacted.keys")
    if content:
        r["content"] = json.dumps(content)
        r["content_availability"] = "retained"
    elif withheld:
        r["content_availability"] = "redacted"
    else:
        r["content_availability"] = "never_captured"
    if kind == "run" and not r["run_status"]:
        r["run_status"] = "failed" if failed else ("completed" if end else None)
    return r


def _log_row(rec, res, ns, source_id, batch_key, profile, diag) -> dict | None:
    etype = attr_value(rec, "exception.type")
    name = rec.get("eventName") or attr_value(rec, "event.name")
    if not etype and not (name and str(name).endswith("exception")):
        return None
    diag["exceptions"] += 1
    r = _base(ns, source_id, batch_key, profile)
    trace = _hex(rec.get("traceId") or "")
    sid = _hex(rec.get("spanId") or "") or None
    ts = _int(rec.get("timeUnixNano") or rec.get("observedTimeUnixNano"))
    r.update(trace_id=trace, span_id=sid, kind="exception", slot=f"exception:{ts}",
             name=str(etype or "exception"), status="error",
             error_category=str(etype) if etype else "exception", ts_start_ns=ts,
             ts_end_ns=ts, content_availability="redacted" if profile != "full"
             else "retained")
    raw_run = attr_value(rec, "aelio.run_id")
    r["run_id"] = _ns(ns, raw_run) if raw_run else (f"{ns}:trace:{trace}" if trace else None)
    r["identity_source"] = "explicit" if raw_run else "legacy_trace"
    r["parent_operation_id"] = f"{ns}:{trace}:{sid}" if sid else None
    r["operation_id"] = None
    r["agent_id"] = str(res.get("service.name") or "unknown-agent")
    r["event_id"] = _digest(ns, trace, sid, r["slot"])
    return r
