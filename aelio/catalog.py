"""Workspace and transactional catalog (SQLite, WAL, versioned migrations).

A workspace is a directory holding one SQLite catalog (`catalog.sqlite`), the
durable redacted spool (`spool/`), published Parquet event parts (`parts/`)
and a marker file (`workspace.json`). SQLite is the authoritative store for
configuration, ingestion batches, the published-part catalog, identity
mappings, task/run summaries, families, evaluations, jobs, workflows,
activations, checkpoints and audit entries. Parquet parts are the canonical
analytical event store; everything derived can be rebuilt from both.

One writer process per workspace is supported. Connections are per-thread.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

CATALOG_SCHEMA_VERSION = 12
MARKER = "workspace.json"


class CatalogError(RuntimeError):
    pass


class IncompatibleCatalog(CatalogError):
    pass


def now_ns() -> int:
    return time.time_ns()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def dumps(obj) -> str:
    """Canonical JSON encoding used for every JSON column."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def loads(s, default=None):
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


# Each migration is applied exactly once, in order, inside one transaction.
MIGRATIONS: list[tuple[int, str]] = [
    (1, """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE revisions (
  revision INTEGER PRIMARY KEY AUTOINCREMENT,
  reason TEXT NOT NULL, created_ns INTEGER NOT NULL, affected TEXT NOT NULL DEFAULT '[]');
CREATE TABLE sources (
  source_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
  namespace TEXT NOT NULL UNIQUE, created_ns INTEGER NOT NULL,
  last_accepted_ns INTEGER, last_committed_ns INTEGER,
  capabilities TEXT NOT NULL DEFAULT '{}');
CREATE TABLE batches (
  batch_key TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id),
  signal TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN
    ('accepted','processing','committed','failed','empty')),
  spool_path TEXT, received_ns INTEGER NOT NULL, committed_ns INTEGER,
  bytes INTEGER NOT NULL DEFAULT 0, spans INTEGER NOT NULL DEFAULT 0,
  events_new INTEGER NOT NULL DEFAULT 0, events_duplicate INTEGER NOT NULL DEFAULT 0,
  events_revised INTEGER NOT NULL DEFAULT 0, redacted_fields INTEGER NOT NULL DEFAULT 0,
  error TEXT, diagnostics TEXT NOT NULL DEFAULT '{}');
CREATE INDEX batches_status ON batches(status);
CREATE TABLE parts (
  part_id TEXT PRIMARY KEY, batch_key TEXT NOT NULL UNIQUE REFERENCES batches(batch_key),
  path TEXT NOT NULL, rows INTEGER NOT NULL, revision INTEGER NOT NULL,
  published_ns INTEGER NOT NULL);
CREATE TABLE event_index (
  event_id TEXT PRIMARY KEY, part_id TEXT NOT NULL REFERENCES parts(part_id),
  run_id TEXT NOT NULL, payload_hash TEXT NOT NULL, revision INTEGER NOT NULL);
CREATE INDEX event_index_run ON event_index(run_id);
CREATE TABLE event_conflicts (
  event_id TEXT NOT NULL, part_id TEXT NOT NULL, payload_hash TEXT NOT NULL,
  detected_ns INTEGER NOT NULL, PRIMARY KEY (event_id, payload_hash));
CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY, agent_id TEXT, source_id TEXT,
  first_ns INTEGER, last_ns INTEGER, identity_source TEXT NOT NULL);
CREATE TABLE tasks (
  task_id TEXT PRIMARY KEY, session_id TEXT, agent_id TEXT, source_id TEXT,
  status TEXT NOT NULL CHECK (status IN
    ('open','waiting_input','completed','failed','cancelled','unknown')),
  objective TEXT, entry_facts TEXT NOT NULL DEFAULT '{}', first_ns INTEGER,
  last_ns INTEGER, identity_source TEXT NOT NULL, app_label TEXT,
  run_count INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '{}');
CREATE INDEX tasks_session ON tasks(session_id);
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, task_id TEXT, session_id TEXT, agent_id TEXT,
  deployment_id TEXT, source_id TEXT, status TEXT NOT NULL CHECK (status IN
    ('running','completed','waiting_input','failed','cancelled','limit_reached',
     'interrupted','unknown')),
  completion_reason TEXT, start_ns INTEGER, end_ns INTEGER, elapsed_ms REAL,
  model_calls INTEGER NOT NULL DEFAULT 0, tool_attempts INTEGER NOT NULL DEFAULT 0,
  blocked_calls INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER, output_tokens INTEGER,
  cached_tokens INTEGER, usage_source TEXT, cost_usd REAL, cost_status TEXT,
  mode TEXT, workflow_id TEXT, workflow_version INTEGER, activation_id TEXT,
  fallback_reason TEXT, completeness TEXT NOT NULL, completeness_reasons TEXT NOT NULL DEFAULT '[]',
  exec_variant TEXT, tool_variant TEXT, legacy_fingerprint TEXT, revision INTEGER NOT NULL,
  run_seq INTEGER, identity_source TEXT NOT NULL, entry_facts TEXT NOT NULL DEFAULT '{}',
  result TEXT, content_availability TEXT NOT NULL DEFAULT 'never_captured',
  fixture INTEGER NOT NULL DEFAULT 0, search_text TEXT NOT NULL DEFAULT '',
  experiment_id TEXT);
CREATE INDEX runs_task ON runs(task_id);
CREATE INDEX runs_session ON runs(session_id);
CREATE INDEX runs_exec ON runs(exec_variant);
CREATE INDEX runs_start ON runs(start_ns);
CREATE TABLE run_revisions (
  run_id TEXT NOT NULL, revision INTEGER NOT NULL, exec_variant TEXT, tool_variant TEXT,
  completeness TEXT NOT NULL, event_count INTEGER NOT NULL, created_ns INTEGER NOT NULL,
  graph TEXT NOT NULL, PRIMARY KEY (run_id, revision));
CREATE TABLE variants (
  variant_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('execution','tool')),
  fingerprint_version TEXT NOT NULL, tool_variant TEXT, structure TEXT NOT NULL,
  preview TEXT NOT NULL, evidence_class TEXT NOT NULL, first_seen_ns INTEGER NOT NULL);
CREATE TABLE families (
  family_id TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL,
  objective TEXT NOT NULL, inclusion TEXT NOT NULL, exclusion TEXT NOT NULL,
  completion_criteria TEXT NOT NULL, starting_conditions TEXT NOT NULL,
  examples TEXT NOT NULL, rules TEXT NOT NULL, evaluator TEXT, created_ns INTEGER NOT NULL,
  created_by TEXT NOT NULL, PRIMARY KEY (family_id, version));
CREATE TABLE family_heads (
  family_id TEXT PRIMARY KEY, version INTEGER NOT NULL, revision INTEGER NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE family_assignments (
  assignment_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, family_id TEXT,
  family_version INTEGER, method TEXT NOT NULL CHECK (method IN
    ('app_label','operator','rule','semantic','unclassified')),
  primary_member INTEGER NOT NULL DEFAULT 1, evidence TEXT NOT NULL DEFAULT '{}',
  review_state TEXT NOT NULL DEFAULT 'accepted', created_ns INTEGER NOT NULL,
  superseded_by TEXT);
CREATE INDEX fa_task ON family_assignments(task_id);
CREATE TABLE evaluations (
  evaluation_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT,
  evaluator_id TEXT NOT NULL, evaluator_version INTEGER NOT NULL,
  source_type TEXT NOT NULL CHECK (source_type IN
    ('deterministic','human','model_assisted','application_reported')),
  result TEXT NOT NULL CHECK (result IN ('pass','fail','partial','unknown','waiting')),
  criteria TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '[]', reason TEXT,
  critical INTEGER NOT NULL DEFAULT 0, created_ns INTEGER NOT NULL, superseded_by TEXT,
  actor TEXT NOT NULL DEFAULT 'system');
CREATE INDEX eval_task ON evaluations(task_id);
CREATE TABLE jobs (
  job_id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN
    ('pending','running','cancelling','cancelled','succeeded','failed','interrupted')),
  params TEXT NOT NULL, progress_done INTEGER NOT NULL DEFAULT 0,
  progress_total INTEGER NOT NULL DEFAULT 0, budget TEXT NOT NULL DEFAULT '{}',
  spent TEXT NOT NULL DEFAULT '{}', result TEXT, error TEXT, resumable INTEGER NOT NULL DEFAULT 0,
  created_ns INTEGER NOT NULL, started_ns INTEGER, finished_ns INTEGER,
  idempotency_key TEXT UNIQUE);
CREATE TABLE experiments (
  experiment_id TEXT PRIMARY KEY, name TEXT NOT NULL, dataset_id TEXT NOT NULL,
  split TEXT NOT NULL, baseline TEXT NOT NULL, candidate TEXT NOT NULL,
  evaluator TEXT NOT NULL, provider_mode TEXT NOT NULL, budget TEXT NOT NULL,
  thresholds TEXT NOT NULL, job_id TEXT, status TEXT NOT NULL, report TEXT,
  created_ns INTEGER NOT NULL, snapshot_revision INTEGER NOT NULL);
CREATE TABLE experiment_cases (
  experiment_id TEXT NOT NULL, scenario_id TEXT NOT NULL, arm TEXT NOT NULL,
  status TEXT NOT NULL, task_id TEXT, run_ids TEXT NOT NULL DEFAULT '[]',
  result TEXT, evaluation TEXT, metrics TEXT, error TEXT, created_ns INTEGER NOT NULL,
  PRIMARY KEY (experiment_id, scenario_id, arm));
CREATE TABLE workflows (
  workflow_id TEXT NOT NULL, version INTEGER NOT NULL, status TEXT NOT NULL CHECK (status IN
    ('draft','validated','archived')),
  definition TEXT NOT NULL, source TEXT NOT NULL DEFAULT '{}', validation TEXT,
  content_hash TEXT NOT NULL, created_ns INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (workflow_id, version));
CREATE TABLE activations (
  activation_id TEXT PRIMARY KEY, workflow_id TEXT, workflow_version INTEGER,
  scope TEXT NOT NULL, percentage INTEGER NOT NULL CHECK (percentage BETWEEN 0 AND 100),
  salt TEXT NOT NULL, experiment_id TEXT, status TEXT NOT NULL CHECK (status IN
    ('active','paused','rolled_back','superseded')),
  previous_activation_id TEXT, created_ns INTEGER NOT NULL, ended_ns INTEGER,
  actor TEXT NOT NULL);
CREATE TABLE task_routes (
  task_id TEXT PRIMARY KEY, activation_id TEXT, workflow_id TEXT, workflow_version INTEGER,
  route TEXT NOT NULL, reason TEXT NOT NULL, facts TEXT NOT NULL, created_ns INTEGER NOT NULL);
CREATE TABLE checkpoints (
  wf_run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT NOT NULL,
  workflow_id TEXT NOT NULL, workflow_version INTEGER NOT NULL, status TEXT NOT NULL,
  node_outputs TEXT NOT NULL DEFAULT '{}', current_node TEXT, updated_ns INTEGER NOT NULL);
CREATE TABLE receipts (
  receipt_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT, tool TEXT NOT NULL,
  idempotency_key TEXT, status TEXT NOT NULL CHECK (status IN
    ('requested','allowed','blocked','started','succeeded','failed','uncertain')),
  resource TEXT, predicate TEXT, result TEXT, created_ns INTEGER NOT NULL,
  updated_ns INTEGER NOT NULL);
CREATE INDEX receipts_task ON receipts(task_id);
CREATE TABLE policies (
  policy_id TEXT NOT NULL, version INTEGER NOT NULL, rule TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('observe','enforce','disabled')),
  scope TEXT NOT NULL, created_ns INTEGER NOT NULL, PRIMARY KEY (policy_id, version));
CREATE TABLE policy_heads (
  policy_id TEXT PRIMARY KEY, version INTEGER NOT NULL, revision INTEGER NOT NULL);
CREATE TABLE gate_decisions (
  decision_id TEXT PRIMARY KEY, task_id TEXT, run_id TEXT, session_id TEXT,
  tool TEXT NOT NULL, policy_id TEXT, policy_version INTEGER, mode TEXT NOT NULL,
  verdict TEXT NOT NULL, executed INTEGER NOT NULL, reason TEXT NOT NULL,
  resource TEXT, created_ns INTEGER NOT NULL);
CREATE INDEX gd_run ON gate_decisions(run_id);
CREATE TABLE settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, revision INTEGER NOT NULL, updated_ns INTEGER NOT NULL);
CREATE TABLE audit (
  audit_id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
  entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, before_ref TEXT, after_ref TEXT,
  request_id TEXT, created_ns INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
CREATE INDEX audit_entity ON audit(entity_type, entity_id);
CREATE TABLE idempotency (
  key TEXT PRIMARY KEY, scope TEXT NOT NULL, response TEXT NOT NULL, status INTEGER NOT NULL,
  created_ns INTEGER NOT NULL);
CREATE TABLE imports (
  import_id TEXT PRIMARY KEY, kind TEXT NOT NULL, source_path TEXT NOT NULL,
  source_hash TEXT NOT NULL, status TEXT NOT NULL, report TEXT NOT NULL DEFAULT '{}',
  created_ns INTEGER NOT NULL, UNIQUE (kind, source_hash));
CREATE TABLE playground_messages (
  idempotency_key TEXT PRIMARY KEY, session_id TEXT NOT NULL, task_id TEXT,
  run_id TEXT, status TEXT NOT NULL, response TEXT, created_ns INTEGER NOT NULL);
"""),
    (2, """
CREATE TABLE demo_seed (
  name TEXT PRIMARY KEY, created_ns INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
CREATE TABLE run_legacy_alias (
  alias TEXT NOT NULL, import_id TEXT NOT NULL, run_id TEXT NOT NULL,
  PRIMARY KEY (alias, import_id));
"""),
    (3, """
CREATE TABLE datasets (
  dataset_id TEXT NOT NULL, version INTEGER NOT NULL, manifest TEXT NOT NULL,
  content_hash TEXT NOT NULL, created_ns INTEGER NOT NULL, PRIMARY KEY (dataset_id, version));
CREATE TABLE run_tags (
  run_id TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (run_id, tag));
CREATE INDEX eval_run ON evaluations(run_id);
CREATE INDEX runs_tool ON runs(tool_variant);
CREATE INDEX fa_family ON family_assignments(family_id);
CREATE TABLE live_tasks (
  task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, family TEXT, status TEXT NOT NULL,
  request TEXT NOT NULL, pending TEXT NOT NULL DEFAULT '[]', run_seq INTEGER NOT NULL DEFAULT 0,
  updated_ns INTEGER NOT NULL);
CREATE TABLE live_runs (
  run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, session_id TEXT NOT NULL,
  status TEXT NOT NULL, started_ns INTEGER NOT NULL, updated_ns INTEGER NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}');
"""),
    (4, """
ALTER TABLE runs ADD COLUMN identity_status TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE runs ADD COLUMN identity_reason TEXT;
ALTER TABLE runs ADD COLUMN source_revision INTEGER;
UPDATE runs SET source_revision = (SELECT MAX(e.revision) FROM event_index e
  WHERE e.run_id = runs.run_id);
ALTER TABLE variants ADD COLUMN identity_status TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE variants ADD COLUMN canonical TEXT;
CREATE INDEX runs_identity ON runs(identity_status);
CREATE TABLE identity_generations (
  generation INTEGER PRIMARY KEY AUTOINCREMENT, exec_version TEXT NOT NULL,
  tool_version TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN
    ('building','active','superseded','abandoned')),
  source_revision INTEGER NOT NULL, started_ns INTEGER NOT NULL, finished_ns INTEGER,
  runs_total INTEGER NOT NULL DEFAULT 0, runs_done INTEGER NOT NULL DEFAULT 0,
  detail TEXT NOT NULL DEFAULT '{}');
CREATE TABLE identity_stage (
  generation INTEGER NOT NULL REFERENCES identity_generations(generation),
  run_id TEXT NOT NULL, run_revision INTEGER NOT NULL, exec_variant TEXT, tool_variant TEXT,
  identity_status TEXT NOT NULL, identity_reason TEXT, graph TEXT NOT NULL,
  PRIMARY KEY (generation, run_id));
CREATE TABLE variant_aliases (
  old_variant TEXT NOT NULL, kind TEXT NOT NULL, new_variant TEXT NOT NULL,
  run_id TEXT NOT NULL, generation INTEGER NOT NULL, created_ns INTEGER NOT NULL,
  PRIMARY KEY (old_variant, run_id, generation));
CREATE INDEX variant_aliases_new ON variant_aliases(new_variant);
"""),
    (5, """
ALTER TABLE evaluations ADD COLUMN structured_result TEXT;
ALTER TABLE evaluations ADD COLUMN coverage TEXT;
ALTER TABLE evaluations ADD COLUMN renderer_version TEXT;
ALTER TABLE evaluations ADD COLUMN answer_hash TEXT;
ALTER TABLE evaluations ADD COLUMN result_hash TEXT;
ALTER TABLE evaluations ADD COLUMN source_version TEXT;
"""),
    (6, """
CREATE TABLE operations (
  operation_id TEXT PRIMARY KEY, scope TEXT NOT NULL, idempotency_key TEXT NOT NULL,
  request_hash TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN
    ('pending','running','succeeded','failed','interrupted','uncertain')),
  claim_token TEXT, claim_count INTEGER NOT NULL DEFAULT 0,
  reserved TEXT NOT NULL DEFAULT '{}', ref TEXT, replay_safe INTEGER NOT NULL DEFAULT 0,
  response TEXT, http_status INTEGER, error TEXT, recovery TEXT,
  created_ns INTEGER NOT NULL, updated_ns INTEGER NOT NULL, finished_ns INTEGER,
  UNIQUE (scope, idempotency_key));
CREATE INDEX operations_state ON operations(state, updated_ns);
CREATE INDEX operations_ref ON operations(ref);
ALTER TABLE receipts ADD COLUMN operation_id TEXT;
ALTER TABLE receipts ADD COLUMN execution_id TEXT;
ALTER TABLE receipts ADD COLUMN node_id TEXT;
ALTER TABLE receipts ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE receipts ADD COLUMN schema_version TEXT;
ALTER TABLE receipts ADD COLUMN argument_hash TEXT;
ALTER TABLE receipts ADD COLUMN effect TEXT NOT NULL DEFAULT 'read';
ALTER TABLE receipts ADD COLUMN downstream_key TEXT;
ALTER TABLE receipts ADD COLUMN transport_outcome TEXT;
ALTER TABLE receipts ADD COLUMN business_outcome TEXT;
ALTER TABLE receipts ADD COLUMN result_hash TEXT;
ALTER TABLE receipts ADD COLUMN error TEXT;
ALTER TABLE receipts ADD COLUMN reconciled TEXT;
CREATE INDEX receipts_resource ON receipts(tool, resource, status);
"""),
    (7, """
CREATE TABLE workflow_executions (
  execution_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
  workflow_version INTEGER NOT NULL, content_hash TEXT NOT NULL, activation_id TEXT,
  state TEXT NOT NULL CHECK (state IN ('running','waiting_input','completed','failed',
    'cancelled','interrupted','uncertain')),
  revision INTEGER NOT NULL DEFAULT 1, resume_node TEXT, node_states TEXT NOT NULL DEFAULT '{}',
  outputs TEXT NOT NULL DEFAULT '{}', ops TEXT NOT NULL DEFAULT '{}',
  input TEXT NOT NULL DEFAULT '{}', facts TEXT NOT NULL DEFAULT '{}',
  pending TEXT, budget TEXT NOT NULL DEFAULT '{}', retention TEXT NOT NULL DEFAULT 'values',
  versions TEXT NOT NULL DEFAULT '{}', reason TEXT, last_run_id TEXT, run_count INTEGER
    NOT NULL DEFAULT 0, expires_ns INTEGER, created_ns INTEGER NOT NULL,
  updated_ns INTEGER NOT NULL);
CREATE INDEX workflow_executions_task ON workflow_executions(task_id, updated_ns);
CREATE INDEX workflow_executions_state ON workflow_executions(state);
ALTER TABLE checkpoints ADD COLUMN reason TEXT;
UPDATE checkpoints SET status='interrupted', reason='legacy checkpoint format stored only '
  || 'output names; it cannot be resumed' WHERE status IN ('running','waiting');
"""),
    (8, """
ALTER TABLE receipts ADD COLUMN revoked_ns INTEGER;
ALTER TABLE receipts ADD COLUMN revoked_reason TEXT;
"""),
    (9, """
CREATE TABLE snapshots (
  snapshot_id TEXT PRIMARY KEY, view TEXT NOT NULL, filters TEXT NOT NULL,
  filter_hash TEXT NOT NULL, contracts TEXT NOT NULL, catalog_revision INTEGER NOT NULL,
  member_count INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('published', 'expired', 'deleted')),
  pinned INTEGER NOT NULL DEFAULT 0, pinned_by TEXT, created_ns INTEGER NOT NULL,
  expires_ns INTEGER, removed_ns INTEGER, removed_reason TEXT);
CREATE INDEX snapshots_gc ON snapshots(status, pinned, expires_ns);
CREATE TABLE snapshot_rows (
  snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id), seq INTEGER NOT NULL,
  run_id TEXT NOT NULL, run_revision INTEGER, row TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, seq));
CREATE INDEX snapshot_rows_run ON snapshot_rows(snapshot_id, run_id);
CREATE TABLE snapshot_tasks (
  snapshot_id TEXT NOT NULL, task_id TEXT NOT NULL, outcome TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, task_id));
CREATE TABLE snapshot_variants (
  snapshot_id TEXT NOT NULL, variant_id TEXT NOT NULL, info TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, variant_id));
ALTER TABLE experiments ADD COLUMN source TEXT;
ALTER TABLE runs ADD COLUMN adapters TEXT;
ALTER TABLE runs ADD COLUMN content_hash TEXT;
CREATE TABLE search_indexes (
  index_id TEXT PRIMARY KEY, backend TEXT NOT NULL CHECK (backend IN ('lexical', 'semantic')),
  provider TEXT NOT NULL, model TEXT NOT NULL, dim INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('building', 'published', 'superseded', 'failed',
    'cancelled', 'interrupted')),
  job_id TEXT, created_ns INTEGER NOT NULL, published_ns INTEGER, docs INTEGER,
  retention_profile TEXT NOT NULL, budget TEXT, stats TEXT, error TEXT);
CREATE TABLE search_documents (
  index_id TEXT NOT NULL REFERENCES search_indexes(index_id), run_id TEXT NOT NULL,
  task_id TEXT, source_id TEXT, run_revision INTEGER, content_hash TEXT,
  retention_profile TEXT NOT NULL, redaction_version TEXT, truncated INTEGER NOT NULL,
  snippet TEXT, vector BLOB NOT NULL, created_ns INTEGER NOT NULL,
  PRIMARY KEY (index_id, run_id));
CREATE INDEX search_documents_run ON search_documents(run_id);
"""),
    (10, """
CREATE TABLE tool_attempt_slots (
  slot_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, tool TEXT NOT NULL,
  receipt_id TEXT NOT NULL, attempt INTEGER NOT NULL, policies TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('consumed', 'released')), reason TEXT,
  created_ns INTEGER NOT NULL, updated_ns INTEGER NOT NULL);
CREATE INDEX tool_attempt_slots_scope ON tool_attempt_slots(task_id, tool, state);
CREATE INDEX tool_attempt_slots_receipt ON tool_attempt_slots(receipt_id);
CREATE TABLE node_authority (
  authority_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, node_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('valid', 'revoked')), reason TEXT,
  created_ns INTEGER NOT NULL, revoked_ns INTEGER);
CREATE INDEX node_authority_exec ON node_authority(execution_id, state);
ALTER TABLE receipts ADD COLUMN authority_id TEXT;
"""),
    (11, """
CREATE TABLE flow_shadow_events (
  event_id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
  stage TEXT NOT NULL CHECK (stage IN ('request', 'review')),
  payload TEXT NOT NULL, signature TEXT NOT NULL,
  created_ns INTEGER NOT NULL, UNIQUE(request_id, stage));
CREATE INDEX flow_shadow_events_request ON flow_shadow_events(request_id);
CREATE TRIGGER flow_shadow_events_no_update BEFORE UPDATE ON flow_shadow_events
BEGIN SELECT RAISE(ABORT, 'shadow events are append-only'); END;
CREATE TRIGGER flow_shadow_events_no_delete BEFORE DELETE ON flow_shadow_events
BEGIN SELECT RAISE(ABORT, 'shadow events are append-only'); END;
"""),
    (12, """
CREATE TABLE flow_review_artifacts (
  review_id TEXT PRIMARY KEY, report TEXT NOT NULL, created_ns INTEGER NOT NULL);
CREATE TRIGGER flow_review_artifacts_no_update BEFORE UPDATE ON flow_review_artifacts
BEGIN SELECT RAISE(ABORT, 'flow reviews are append-only'); END;
CREATE TRIGGER flow_review_artifacts_no_delete BEFORE DELETE ON flow_review_artifacts
BEGIN SELECT RAISE(ABORT, 'flow reviews are append-only'); END;
"""),
]


def stored_schema_version(path: str) -> int:
    """Schema version recorded in a catalog file, read without migrating it (0 if none)."""
    if not os.path.exists(path):
        return 0
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.DatabaseError:
        return 0
    finally:
        con.close()


class Catalog:
    """Per-thread SQLite connections to one workspace catalog."""

    def __init__(self, path: str, create: bool = True):
        self.path = path
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._all: list[sqlite3.Connection] = []
        exists = os.path.exists(path)
        if not exists and not create:
            raise CatalogError(f"no catalog at {path}")
        self.migrate()

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA synchronous=FULL")
            c.execute("PRAGMA busy_timeout=30000")
            self._local.conn = c
            with self._write_lock:
                self._all.append(c)
        return c

    def close(self) -> None:
        """Close every thread's connection (call only once all workers have stopped)."""
        with self._write_lock:
            conns, self._all = self._all, []
        for c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    @contextmanager
    def tx(self):
        """One write transaction; serialises writers in-process.

        Re-entrant: a nested `tx()` on the same thread becomes a savepoint of
        the outer transaction, so a service mutation and the operation record
        that wraps it commit (or roll back) together."""
        after: list = []
        with self._write_lock:
            c = self.conn()
            depth = getattr(self._local, "depth", 0)
            if depth:
                sp = f"sp{depth}"
                c.execute(f"SAVEPOINT {sp}")
                self._local.depth = depth + 1
                try:
                    yield c
                except BaseException:
                    c.execute(f"ROLLBACK TO {sp}")
                    c.execute(f"RELEASE {sp}")
                    raise
                else:
                    c.execute(f"RELEASE {sp}")
                finally:
                    self._local.depth = depth
                return
            c.execute("BEGIN IMMEDIATE")
            self._local.depth = 1
            self._local.after = []
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            else:
                c.execute("COMMIT")
                after = self._local.after
            finally:
                self._local.depth = 0
                self._local.after = []
        for fn in after:
            fn()

    def after_commit(self, fn) -> None:
        """Run `fn` once the current thread's outermost transaction commits (now if none)."""
        if getattr(self._local, "depth", 0):
            self._local.after.append(fn)
        else:
            fn()

    def q(self, sql: str, params=()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def q1(self, sql: str, params=()):
        return self.conn().execute(sql, params).fetchone()

    def version(self) -> int:
        c = self.conn()
        has = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
                        ).fetchone()
        if not has:
            return 0
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row else 0

    def migrate(self) -> list[int]:
        current = self.version()
        if current > CATALOG_SCHEMA_VERSION:
            raise IncompatibleCatalog(
                f"catalog {self.path} has schema version {current}, but this aelio "
                f"supports up to {CATALOG_SCHEMA_VERSION}. Upgrade aelio, or restore the "
                f"backup made before the newer version touched this workspace.")
        applied = []
        for version, sql in MIGRATIONS:
            if version <= current:
                continue
            with self.tx() as c:
                for stmt in [s for s in sql.split(";\n") if s.strip()]:
                    c.execute(stmt)
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                          (str(version),))
                if version == 1:
                    c.execute("INSERT INTO revisions(reason, created_ns) VALUES ('init', ?)",
                              (now_ns(),))
            applied.append(version)
        return applied

    # -- revisions -------------------------------------------------------
    def revision(self) -> int:
        row = self.q1("SELECT MAX(revision) FROM revisions")
        return int(row[0] or 0)

    def bump(self, c: sqlite3.Connection, reason: str, affected=()) -> int:
        cur = c.execute("INSERT INTO revisions(reason, created_ns, affected) VALUES (?,?,?)",
                        (reason, now_ns(), dumps(sorted(set(affected)))))
        return int(cur.lastrowid)

    # -- audit -----------------------------------------------------------
    def audit(self, c: sqlite3.Connection, action: str, entity_type: str, entity_id: str,
              before=None, after=None, request_id: str | None = None,
              actor: str = "workspace-operator", detail=None) -> str:
        aid = new_id("aud")
        c.execute("INSERT INTO audit VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (aid, actor, action, entity_type, entity_id,
                   None if before is None else dumps(before),
                   None if after is None else dumps(after),
                   request_id, now_ns(), dumps(detail or {})))
        return aid

    # -- settings --------------------------------------------------------
    def setting(self, key: str, default=None):
        row = self.q1("SELECT value FROM settings WHERE key=?", (key,))
        return loads(row["value"], default) if row else default


class Workspace:
    """A data root. Construct with `Workspace.open(path)`."""

    def __init__(self, root: str, catalog: Catalog):
        self.root = root
        self.catalog = catalog
        self.upgrade_backup: str | None = None

    @property
    def spool_dir(self) -> str:
        return os.path.join(self.root, "spool")

    @property
    def parts_dir(self) -> str:
        return os.path.join(self.root, "parts")

    def part_path(self, stored: str) -> str:
        """Locate a published part in this workspace.

        Catalog rows store the file name; rows written before that stored an
        absolute path, which would point into the original directory after a
        copy or move, so only the file name is ever used."""
        return os.path.join(self.parts_dir, os.path.basename(stored))

    @property
    def staging_dir(self) -> str:
        return os.path.join(self.root, "staging")

    @property
    def demo_dir(self) -> str:
        return os.path.join(self.root, "demo")

    @property
    def marker_path(self) -> str:
        return os.path.join(self.root, MARKER)

    def marker(self) -> dict:
        try:
            with open(self.marker_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @classmethod
    def open(cls, root: str, create: bool = True, kind: str = "standard") -> "Workspace":
        root = os.path.abspath(root)
        marker = os.path.join(root, MARKER)
        if not os.path.exists(marker):
            if not create:
                raise CatalogError(f"{root} is not an aelio workspace (no {MARKER})")
            if os.path.isdir(root) and os.listdir(root):
                raise CatalogError(
                    f"{root} exists, is not empty and is not an aelio workspace. "
                    f"Choose an empty or new directory; aelio will not adopt it.")
            os.makedirs(root, exist_ok=True)
            with open(marker + ".tmp", "w") as f:
                json.dump({"aelio_workspace": 1, "kind": kind, "created": now_iso()}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(marker + ".tmp", marker)
        for d in ("spool", "parts", "staging", "demo", "backups", "exports"):
            os.makedirs(os.path.join(root, d), exist_ok=True)
        db = os.path.join(root, "catalog.sqlite")
        upgrade_backup = None
        if 0 < stored_schema_version(db) < CATALOG_SCHEMA_VERSION:
            from .migrate import backup
            upgrade_backup = backup(root)
        ws = cls(root, Catalog(db, create=create))
        ws.upgrade_backup = upgrade_backup
        return ws

    def close(self) -> None:
        self.catalog.close()
