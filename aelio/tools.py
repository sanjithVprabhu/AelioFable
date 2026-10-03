"""Tool contract: schemas, side-effect declarations, retry and scope metadata.

Unknown tools default to no automatic reordering and no automatic retry after
uncertain execution. A side-effecting tool must declare idempotency support
(the tool enforces a key) or it can never be retried automatically.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

_TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool,
          "object": dict, "array": list, "null": type(None)}


class ToolError(Exception):
    def __init__(self, message: str, category: str = "tool_error", transient: bool = False,
                 business: bool = False):
        super().__init__(message)
        self.category = category
        self.transient = transient
        self.business = business


# -- cooperative deadlines (IV02) ------------------------------------------------
#
# A `cooperative` tool runs in the caller and is handed the attempt's absolute
# deadline through this thread-local. It must call `check_deadline()` before its
# effect and bound its own waits with `remaining_s()`; a deadline reached before
# the effect means the effect never happened (category `deadline`, not
# `uncertain`). Once the effect has committed, success is the truth.

_DEADLINE = threading.local()


def set_deadline(deadline_monotonic: float | None) -> None:
    _DEADLINE.at = deadline_monotonic


def remaining_s() -> float | None:
    at = getattr(_DEADLINE, "at", None)
    return None if at is None else max(0.0, at - time.monotonic())


def check_deadline(before: str = "the effect") -> None:
    rem = remaining_s()
    if rem is not None and rem <= 0:
        raise ToolError(f"deadline reached before {before}; nothing was executed",
                        category="deadline")


ISOLATIONS = ("thread", "process", "cooperative", "inline")


class SchemaError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def validate(value, schema: dict, path: str = "$") -> list[str]:
    """A deliberately small JSON-Schema subset: type, required, properties, items, enum."""
    errs: list[str] = []
    t = schema.get("type")
    if t:
        types = t if isinstance(t, list) else [t]
        ok = any(isinstance(value, _TYPES[x]) and not (x in ("number", "integer")
                                                     and isinstance(value, bool))
                 for x in types)
        if not ok:
            return [f"{path}: expected {'/'.join(types)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errs.append(f"{path}.{k}: required")
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                errs.extend(validate(v, props[k], f"{path}.{k}"))
            elif schema.get("additionalProperties") is False:
                errs.append(f"{path}.{k}: unexpected field")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errs.extend(validate(v, schema["items"], f"{path}[{i}]"))
    return errs


@dataclass
class ToolSpec:
    name: str
    fn: Callable
    input_schema: dict
    output_schema: dict
    side_effect: bool = False
    idempotent: bool = False
    timeout_s: float = 5.0
    retryable: tuple = ("transient",)
    max_retries: int = 1
    resource_arg: str | None = None
    #: business predicates established on success: name -> fn(result) -> bool
    predicates: dict = field(default_factory=dict)
    reads: tuple = ()
    writes: tuple = ()
    schema_version: str = "1"
    description: str = ""
    #: status lookup for an uncertain write: fn(world, args) -> result | None (not applied)
    reconcile: Callable | None = None
    #: how a timeout is enforced:
    #:   "thread"      bounded worker; on timeout the wait stops and the call is
    #:                 abandoned (not killed). A write that times out is `uncertain`
    #:                 and its late outcome is recorded, never retried.
    #:   "process"     killable worker; pure read tools only, fn(None, args).
    #:   "cooperative" runs in the caller with the attempt deadline published via
    #:                 `check_deadline()`/`remaining_s()`; the tool must check it
    #:                 before its effect and bound its own waits (local
    #:                 transactional writes such as the fixture refund).
    #:   "inline"      runs in the caller with no bound; read-only tools only.
    isolation: str = "thread"

    def resource(self, args: dict) -> str | None:
        if self.resource_arg and isinstance(args, dict) and args.get(self.resource_arg):
            return f"{self.resource_arg}:{args[self.resource_arg]}"
        return None

    def public(self) -> dict:
        return {"name": self.name, "description": self.description,
                "input_schema": self.input_schema, "output_schema": self.output_schema,
                "side_effect": self.side_effect, "idempotent": self.idempotent,
                "timeout_s": self.timeout_s, "retryable": list(self.retryable),
                "max_retries": self.max_retries, "resource_arg": self.resource_arg,
                "predicates": sorted(self.predicates), "reads": list(self.reads),
                "writes": list(self.writes), "schema_version": self.schema_version,
                "reconcilable": self.reconcile is not None, "isolation": self.isolation,
                "hard_timeout": self.isolation == "process",
                "bounded_wait": self.isolation in ("thread", "process", "cooperative"),
                "deadline_checked_before_effect": self.isolation == "cooperative"}


class Registry:
    def __init__(self, version: str):
        self.version = version
        self._tools: dict[str, ToolSpec] = {}

    def add(self, spec: ToolSpec) -> None:
        # No silent change of isolation (IV02): a limit the adapter cannot honour
        # is rejected here, before anything runs.
        if spec.isolation not in ISOLATIONS:
            raise ValueError(f"{spec.name}: isolation must be one of {', '.join(ISOLATIONS)}")
        if spec.side_effect and spec.isolation == "inline":
            raise ValueError(f"{spec.name}: a side-effecting tool cannot run inline, where its "
                             "timeout is not enforced. Use isolation='cooperative' (the tool "
                             "calls tools.check_deadline() before its effect) or 'thread' "
                             "(bounded wait; a timeout leaves the write uncertain)")
        if spec.isolation == "process":
            import pickle
            if spec.side_effect:
                raise ValueError(f"{spec.name}: side effects stay in the parent process; "
                                 "process isolation is for pure read tools")
            try:
                pickle.dumps(spec.fn)
            except Exception:  # noqa: BLE001 - any pickling failure means no hard stop
                raise ValueError(f"{spec.name}: process isolation needs a module-level "
                                 "function; this tool cannot advertise a hard timeout"
                                 ) from None
        if spec.timeout_s is None or spec.timeout_s <= 0:
            raise ValueError(f"{spec.name}: timeout_s must be positive")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def public(self) -> list[dict]:
        return [self._tools[n].public() for n in self.names()]
