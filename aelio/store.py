"""The unified event store: one schema, every convention, columnar on disk.

Whatever the source — OTel GenAI, OpenInference, OpenLLMetry, Pydantic AI, an
ABM CSV, or Aelio's own gate — `flatten()` produces the same `Event`. This
module persists that canonical form as Parquet, which is:

  * **convention-agnostic** — the vendor's attribute names are gone; nothing
    downstream needs to know which library produced a trace, though `source`
    keeps the provenance for auditing;
  * **small** — the fields nobody reads (message content, tool schemas,
    duplicated payloads) are dropped at normalization, not stored and ignored;
  * **queryable** — DuckDB, ClickHouse, pandas, Spark and every other engine
    read Parquet natively, so the analysis store is a file, not a service.

Reading a `.parquet` back yields exactly the events that were written — every
field, including the sampling `weight` and the tool-result hashes — so the
whole pipeline downstream of normalization is identical whether it ran from
raw spans or from the store. That equivalence is a property the tests hold to
directly (`tests/test_store.py`): a store that quietly drops a field turns
every frequency and data-flow claim made from it into a different answer than
the same analysis run against the spool.
"""
from __future__ import annotations

import json
import os
from dataclasses import fields as dataclass_fields

from .events import Event

# The canonical schema. Order is stable; new columns are appended, never
# reordered, so older files stay readable.
COLUMNS: tuple[tuple[str, str], ...] = (
    ("case_id", "string"),        # one case = one session
    ("seq", "int32"),             # ordinal within the case
    ("kind", "string"),           # agent_start|call_llm|execute_tool|…|gate_decision
    ("activity", "string"),       # tool name for execute_tool, else kind
    ("ts", "int64"),              # unix nanoseconds
    ("in_tokens", "int64"),       # null = unknown, never 0
    ("out_tokens", "int64"),
    ("cached_tokens", "int64"),
    ("provider", "string"),
    ("model", "string"),
    ("args", "string"),           # tool arguments as JSON — no message text
    ("outcome", "string"),
    ("verdict", "string"),        # gate: allow|warn|block
    ("rule", "string"),
    ("message", "string"),
    ("source", "string"),         # provenance: which convention it came from
    ("trace_id", "string"),
    ("span_id", "string"),
    ("failed", "bool"),           # step did not complete normally
    ("error_type", "string"),     # error.type, or a recorded exception.type
    # Dropping these two made the store lossy in the two places it hurts most:
    # `weight` carries the sampling correction, so analysis from a store that
    # lacked it counted retained rows and overstated whatever the tail policy
    # kept; `result_hashes` is the data-flow substrate, so the IR's dependency
    # edges silently went to zero. Both are now persisted.
    ("weight", "double"),         # population members this row represents
    ("result_hashes", "string"),  # JSON [[key, value_hash], …] of the result
    ("run_index", "int32"),       # which prompt of the conversation this is
    ("turn_index", "int32"),      # which harness-loop iteration inside that run
    ("duration_ns", "int64"),     # wall-clock nanoseconds the step took
    ("content_hash", "string"),   # identity of a stored conversation message
    ("context_hashes", "string"), # JSON hash list of what a model call was sent
    ("tool_hashes", "string"),    # JSON hash list of the tools it was offered
    ("ts_end", "int64"),          # span end; 0 = the source gave no duration
    ("version", "string"),        # service.version
    ("env", "string"),            # deployment.environment
    ("prompt_version", "string"),  # aelio.prompt_version
    ("tenant", "string"),         # tenant.id
    ("user", "string"),           # enduser.id / user.id
    ("channel", "string"),
    ("latency_us", "double"),     # gate decision cost
)
SCHEMA_VERSION = 8
_EVENT_FIELDS = {f.name for f in dataclass_fields(Event)}


def _arrow_schema():
    import pyarrow as pa
    types = {"string": pa.string(), "int32": pa.int32(), "int64": pa.int64(),
             "bool": pa.bool_(), "double": pa.float64()}
    return pa.schema([pa.field(n, types[t]) for n, t in COLUMNS],
                     metadata={b"aelio.schema_version": str(SCHEMA_VERSION).encode()})


def to_columns(events: list[Event]) -> dict[str, list]:
    """Canonical events -> column-oriented dict (the unified schema)."""
    seq_by_case: dict[str, int] = {}
    cols: dict[str, list] = {name: [] for name, _ in COLUMNS}
    for e in events:
        n = seq_by_case.get(e.case_id, 0)
        seq_by_case[e.case_id] = n + 1
        for name, _ in COLUMNS:
            if name == "seq":
                cols["seq"].append(n)
            elif name == "result_hashes":
                rh = e.result_hashes
                cols[name].append(
                    json.dumps([list(x) for x in rh], separators=(",", ":"))
                    if rh else None)
            else:
                cols[name].append(getattr(e, name, None))
    return cols


def write_parquet(events: list[Event], path: str, compression: str = "zstd") -> str:
    import pyarrow as pa
    import pyarrow.parquet as pq
    table = pa.Table.from_pydict(to_columns(events), schema=_arrow_schema())
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    pq.write_table(table, path, compression=compression)
    return path


def append_parquet(events: list[Event], store_dir: str,
                   compression: str = "zstd") -> str:
    """Append a new part file to a store directory.

    A store is a directory of Parquet parts, not one rewritten file, so an
    `aelio ingest` loop can keep landing batches without touching what is
    already written. Every reader treats the directory as one table.
    """
    import time
    os.makedirs(store_dir, exist_ok=True)
    # Nanosecond names avoid collisions when a threaded OTLP receiver lands
    # more than one export batch in the same millisecond.
    name = f"part-{time.time_ns():020d}.parquet"
    return write_parquet(events, os.path.join(store_dir, name), compression)


def parts(path: str) -> list[str]:
    """The Parquet files backing a store — one file, or a directory of parts."""
    if not os.path.exists(path):
        return []
    if os.path.isdir(path):
        return sorted(os.path.join(path, f) for f in os.listdir(path)
                      if f.endswith(".parquet"))
    return [path]


def _read_part(path: str):
    """Load one part, promoted to the current canonical schema.

    Older parts may lack columns added in later SCHEMA_VERSION bumps. Arrow
    refuses to concat those as-is; fill missing fields with nulls so a growing
    store stays readable without a rewrite.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    schema = _arrow_schema()
    columns = []
    for field in schema:
        if field.name in table.column_names:
            col = table.column(field.name)
            if col.type != field.type:
                col = col.cast(field.type, safe=False)
            columns.append(col)
        else:
            columns.append(pa.nulls(table.num_rows, type=field.type))
    return pa.Table.from_arrays(columns, schema=schema)


def read_parquet(path: str) -> list[Event]:
    import pyarrow as pa
    files = parts(path)
    if not files:
        return []
    tables = [_read_part(f) for f in files]
    table = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
    cols = {name: table.column(name).to_pylist() for name, _ in COLUMNS
            if name in table.column_names}
    n = table.num_rows
    events: list[Event] = []
    for i in range(n):
        kwargs = {k: cols[k][i] for k in cols if k in _EVENT_FIELDS}
        # a file written before the column existed carries no weight at all,
        # which is 1.0 — not 0, which would erase the row from every aggregate
        if kwargs.get("weight") is None:
            kwargs["weight"] = 1.0
        # Files written before segmentation have no column at all, which is
        # run 0 / turn 0 — the same answer segmentation gives a trace with no
        # captured user message.
        for k in ("run_index", "turn_index"):
            if kwargs.get(k) is None:
                kwargs[k] = 0
        if kwargs.get("ts_end") is None:
            dur = kwargs.get("duration_ns")
            ts = kwargs.get("ts") or 0
            kwargs["ts_end"] = (ts + int(dur)) if dur else 0
        if kwargs.get("failed") is None:
            kwargs["failed"] = False
        rh = kwargs.get("result_hashes")
        if isinstance(rh, str):
            try:
                kwargs["result_hashes"] = [tuple(x) for x in json.loads(rh)]
            except (json.JSONDecodeError, TypeError, ValueError):
                kwargs["result_hashes"] = None
        events.append(Event(**kwargs))
    events.sort(key=lambda e: (e.case_id, e.ts,
                               0 if e.kind == "agent_start" else 1))
    # Re-segment after concat: each OTLP batch is often one user turn, so every
    # part was stamped run_index=0 at write time. Across a whole conversation
    # we need the user-prompt boundaries again.
    from .events import _assign_turns
    _assign_turns(events)
    return events


def _version_of(pf) -> int:
    """The schema version stamped into a Parquet part when it was written.

    Files written before the stamp existed carry no key; they are version 1 by
    definition, since that is the only schema that predates it.
    """
    meta = (pf.metadata.metadata or {}) if pf.metadata else {}
    raw = meta.get(b"aelio.schema_version")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def describe(path: str) -> dict:
    """Cheap summary read straight from Parquet metadata + one scan."""
    import pyarrow.parquet as pq
    files = parts(path)
    cases: set[str] = set()
    kinds: dict[str, int] = {}
    sources: dict[str, int] = {}
    versions: set[int] = set()
    rows = groups = size = 0
    for fp in files:
        f = pq.ParquetFile(fp)
        rows += f.metadata.num_rows
        groups += f.metadata.num_row_groups
        versions.add(_version_of(f))
        size += os.path.getsize(fp)
        table = f.read(columns=["case_id", "kind", "source"])
        cases.update(table.column("case_id").to_pylist())
        for k in table.column("kind").to_pylist():
            kinds[k] = kinds.get(k, 0) + 1
        for s in table.column("source").to_pylist():
            sources[s or "unknown"] = sources.get(s or "unknown", 0) + 1
    return {"path": path, "bytes": size, "parts": len(files),
            "events": rows, "cases": len(cases), "row_groups": groups,
            "kinds": kinds, "sources": sources,
            # what the files actually say, not what this build writes: a store
            # appended to across an upgrade holds parts of both versions, and
            # reporting the constant would hide exactly that
            "schema_version": max(versions) if versions else SCHEMA_VERSION,
            "schema_versions": sorted(versions)}


def duckdb_connect(path: str):
    """A DuckDB connection with the store registered as table `events`.

    The analysis store is a file: no server, no ingest job, no schema
    migration. `SELECT * FROM events` works from any tool that reads Parquet.
    """
    import duckdb
    con = duckdb.connect()
    glob = os.path.join(path, "*.parquet") if os.path.isdir(path) else path
    # union_by_name keeps mixed SCHEMA_VERSION parts queryable without rewrite.
    con.execute(
        f"CREATE VIEW events AS SELECT * FROM read_parquet('{glob}', "
        f"union_by_name = true)")
    return con
