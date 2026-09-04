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

Reading a `.parquet` back yields exactly the events that were written, so the
whole pipeline downstream of normalization is identical whether it ran from
raw spans or from the store.
"""
from __future__ import annotations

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
    ("ts_end", "int64"),          # span end; 0 = the source gave no duration
    ("version", "string"),        # service.version
    ("env", "string"),            # deployment.environment
    ("prompt_version", "string"),  # aelio.prompt_version
    ("tenant", "string"),         # tenant.id
    ("user", "string"),           # enduser.id / user.id
    ("channel", "string"),
    ("latency_us", "double"),   # gate decision cost
)
SCHEMA_VERSION = 4
_EVENT_FIELDS = {f.name for f in dataclass_fields(Event)}


def _arrow_schema():
    import pyarrow as pa
    types = {"string": pa.string(), "int32": pa.int32(), "int64": pa.int64(),
             "double": pa.float64()}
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
    name = f"part-{int(time.time() * 1000):013d}.parquet"
    return write_parquet(events, os.path.join(store_dir, name), compression)


def parts(path: str) -> list[str]:
    """The Parquet files backing a store — one file, or a directory of parts."""
    if os.path.isdir(path):
        return sorted(os.path.join(path, f) for f in os.listdir(path)
                      if f.endswith(".parquet"))
    return [path]


def read_parquet(path: str) -> list[Event]:
    import pyarrow as pa
    import pyarrow.parquet as pq
    files = parts(path)
    if not files:
        return []
    table = (pa.concat_tables([pq.read_table(f) for f in files])
             if len(files) > 1 else pq.read_table(files[0]))
    cols = {name: table.column(name).to_pylist() for name, _ in COLUMNS
            if name in table.column_names}
    n = table.num_rows
    events: list[Event] = []
    for i in range(n):
        kwargs = {k: cols[k][i] for k in cols if k in _EVENT_FIELDS}
        events.append(Event(**kwargs))
    events.sort(key=lambda e: (e.case_id, e.ts,
                               0 if e.kind == "agent_start" else 1))
    return events


def describe(path: str) -> dict:
    """Cheap summary read straight from Parquet metadata + one scan."""
    import pyarrow.parquet as pq
    files = parts(path)
    cases: set[str] = set()
    kinds: dict[str, int] = {}
    sources: dict[str, int] = {}
    rows = groups = size = 0
    for fp in files:
        f = pq.ParquetFile(fp)
        rows += f.metadata.num_rows
        groups += f.metadata.num_row_groups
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
            "schema_version": SCHEMA_VERSION}


def duckdb_connect(path: str):
    """A DuckDB connection with the store registered as table `events`.

    The analysis store is a file: no server, no ingest job, no schema
    migration. `SELECT * FROM events` works from any tool that reads Parquet.
    """
    import duckdb
    con = duckdb.connect()
    glob = os.path.join(path, "*.parquet") if os.path.isdir(path) else path
    con.execute(f"CREATE VIEW events AS SELECT * FROM read_parquet('{glob}')")
    return con
