"""Local Sage fact ledger: committed claims, provenance and withdrawal.

This is a transaction-safe local building block. It does not authorize a tool
by itself: callers must recheck decision_valid at dispatch and use the normal
runtime gate. Thresholds are policy inputs, not universal research constants.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class Sage:
    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, trust REAL NOT NULL,
                    strikes INTEGER NOT NULL DEFAULT 0, flagged INTEGER NOT NULL DEFAULT 0,
                    authoritative_for TEXT NOT NULL DEFAULT '[]',
                    created_at_ns INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS claims (
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
                    subject TEXT NOT NULL, attribute TEXT NOT NULL, value TEXT NOT NULL,
                    run_id TEXT NOT NULL, committed INTEGER NOT NULL DEFAULT 0,
                    created_seq INTEGER NOT NULL, created_at_ns INTEGER NOT NULL);
            """)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS facts (
                    id TEXT PRIMARY KEY, subject TEXT NOT NULL, attribute TEXT NOT NULL,
                    value TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
                    origin_run_id TEXT NOT NULL, created_at_ns INTEGER NOT NULL,
                    UNIQUE(subject, attribute, value));
                CREATE TABLE IF NOT EXISTS support (
                    fact_id TEXT NOT NULL REFERENCES facts(id),
                    source_id TEXT NOT NULL REFERENCES sources(id),
                    claim_id TEXT NOT NULL REFERENCES claims(id), weight REAL NOT NULL,
                    PRIMARY KEY(fact_id, source_id));
                CREATE TABLE IF NOT EXISTS fact_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fact_id TEXT NOT NULL REFERENCES facts(id),
                    from_status TEXT, to_status TEXT NOT NULL,
                    policy_version INTEGER NOT NULL, created_at_ns INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS decisions (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, flow_version TEXT NOT NULL,
                    tool TEXT NOT NULL, rule_version TEXT NOT NULL, fact_ids TEXT NOT NULL,
                    outcome TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
                    created_at_ns INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS policy (
                    id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL,
                    new_bar REAL NOT NULL, replace_bar REAL NOT NULL);
                INSERT OR IGNORE INTO policy VALUES (1, 1, 0.6, 1.4);
                CREATE INDEX IF NOT EXISTS claims_key ON claims(subject, attribute);
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=10000")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _begin(db):
        db.execute("BEGIN IMMEDIATE")

    def add_source(self, source_id: str, *, kind: str, trust: float,
                   authoritative_for: list[str] | None = None) -> None:
        if not source_id or not kind or not 0 <= trust <= 1:
            raise ValueError("source id, kind and trust in [0,1] required")
        with self._connect() as db:
            self._begin(db)
            db.execute("INSERT INTO sources(id,kind,trust,authoritative_for,created_at_ns) "
                       "VALUES (?,?,?,?,?)",
                       (source_id, kind, trust, _json(authoritative_for or []), time.time_ns()))

    def add_claim(self, source_id: str, subject: str, attribute: str, value,
                  run_id: str, *, claim_id: str | None = None) -> str:
        if not all((source_id, subject, attribute, run_id)):
            raise ValueError("source, subject, attribute and run required")
        claim_id = claim_id or f"claim_{uuid.uuid4().hex}"
        with self._connect() as db:
            self._begin(db)
            seq = db.execute("SELECT COALESCE(MAX(created_seq),0)+1 FROM claims").fetchone()[0]
            db.execute("INSERT INTO claims(id,source_id,subject,attribute,value,run_id,"
                       "committed,created_seq,created_at_ns) VALUES (?,?,?,?,?,?,0,?,?)",
                       (claim_id, source_id, subject, attribute, _json(value), run_id, seq,
                        time.time_ns()))
            self._fact(db, subject, attribute, _json(value), run_id)
        return claim_id

    @staticmethod
    def _fact(db, subject: str, attribute: str, value: str, run_id: str) -> str:
        row = db.execute("SELECT id FROM facts WHERE subject=? AND attribute=? AND value=?",
                         (subject, attribute, value)).fetchone()
        if row:
            return row["id"]
        fid = f"fact_{uuid.uuid4().hex}"
        db.execute("INSERT INTO facts VALUES (?,?,?,?,?,?,?,?)",
                   (fid, subject, attribute, value, "pending", 1, run_id, time.time_ns()))
        policy = db.execute("SELECT version FROM policy WHERE id=1").fetchone()[0]
        db.execute("INSERT INTO fact_events(fact_id,from_status,to_status,policy_version,"
                   "created_at_ns) VALUES (?,NULL,'pending',?,?)",
                   (fid, policy, time.time_ns()))
        return fid

    def confirm(self, run_id: str) -> int:
        """Commit all claims from a completed run and recompute affected beliefs."""
        with self._connect() as db:
            self._begin(db)
            keys = db.execute("SELECT DISTINCT subject,attribute FROM claims WHERE run_id=?",
                              (run_id,)).fetchall()
            changed = db.execute("UPDATE claims SET committed=1 WHERE run_id=? AND committed=0",
                                 (run_id,)).rowcount
            for key in keys:
                self._refresh(db, key["subject"], key["attribute"])
            return changed

    def flag_source(self, source_id: str) -> None:
        """Remove this source's support and revoke dependent decisions atomically."""
        with self._connect() as db:
            self._begin(db)
            row = db.execute("SELECT trust,flagged FROM sources WHERE id=?",
                             (source_id,)).fetchone()
            if row is None:
                raise KeyError(source_id)
            if row["flagged"]:
                return
            db.execute("UPDATE sources SET flagged=1,strikes=strikes+1,trust=? WHERE id=?",
                       (max(0.0, row["trust"] - 0.4), source_id))
            keys = db.execute("SELECT DISTINCT subject,attribute FROM claims WHERE source_id=?",
                              (source_id,)).fetchall()
            for key in keys:
                self._refresh(db, key["subject"], key["attribute"])

    def set_policy(self, new_bar: float, replace_bar: float) -> int:
        if not (0 < new_bar <= replace_bar):
            raise ValueError("require 0 < new_bar <= replace_bar")
        with self._connect() as db:
            self._begin(db)
            db.execute("UPDATE policy SET version=version+1,new_bar=?,replace_bar=? WHERE id=1",
                       (new_bar, replace_bar))
            for row in db.execute("SELECT DISTINCT subject,attribute FROM facts").fetchall():
                self._refresh(db, row["subject"], row["attribute"])
            return db.execute("SELECT version FROM policy WHERE id=1").fetchone()[0]

    def _refresh(self, db, subject: str, attribute: str) -> None:
        """Use each source's latest committed claim at most once per key."""
        policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
        rows = db.execute("SELECT c.*,s.trust,s.flagged,s.authoritative_for FROM claims c "
                          "JOIN sources s ON s.id=c.source_id WHERE c.subject=? AND "
                          "c.attribute=? AND c.committed=1 ORDER BY c.created_seq DESC",
                          (subject, attribute)).fetchall()
        latest = {}
        for row in rows:
            latest.setdefault(row["source_id"], row)
        facts = db.execute("SELECT * FROM facts WHERE subject=? AND attribute=?",
                           (subject, attribute)).fetchall()
        by_value = {f["value"]: f for f in facts}
        db.execute("DELETE FROM support WHERE fact_id IN (SELECT id FROM facts WHERE subject=? "
                   "AND attribute=?)", (subject, attribute))
        scores = {value: 0.0 for value in by_value}
        authoritative = set()
        for claim in latest.values():
            if claim["flagged"]:
                continue
            value = claim["value"]
            fact = by_value[value]
            scores[value] += claim["trust"]
            if attribute in json.loads(claim["authoritative_for"]):
                authoritative.add(value)
            db.execute("INSERT INTO support VALUES (?,?,?,?)",
                       (fact["id"], claim["source_id"], claim["id"], claim["trust"]))

        old = next((f for f in facts if f["status"] == "accepted"), None)
        eligible = [(value, score) for value, score in scores.items()
                    if score >= policy["new_bar"] or value in authoritative]
        eligible.sort(key=lambda item: (-item[1], item[0]))
        chosen = None
        if len(authoritative) == 1:
            chosen = next(iter(authoritative))
        elif len(authoritative) > 1:
            chosen = None  # conflicting systems of record need human resolution
        elif old and scores[old["value"]] >= policy["new_bar"]:
            chosen = old["value"]
            challengers = [(value, score) for value, score in eligible
                           if value != chosen and score >= policy["replace_bar"]]
            if challengers and challengers[0][1] > scores[chosen]:
                chosen = (challengers[0][0] if len(challengers) == 1 or
                          challengers[0][1] > challengers[1][1] else None)
        elif eligible and (len(eligible) == 1 or eligible[0][1] > eligible[1][1]):
            chosen = eligible[0][0]
        for fact in facts:
            status = "accepted" if fact["value"] == chosen else (
                "withdrawn" if fact["status"] == "accepted" else fact["status"])
            if status != fact["status"]:
                db.execute("UPDATE facts SET status=?,revision=revision+1 WHERE id=?",
                           (status, fact["id"]))
                db.execute("INSERT INTO fact_events(fact_id,from_status,to_status,"
                           "policy_version,created_at_ns) VALUES (?,?,?,?,?)",
                           (fact["id"], fact["status"], status, policy["version"],
                            time.time_ns()))
                if status == "withdrawn":
                    self._revoke(db, fact["id"])

    @staticmethod
    def _revoke(db, fact_id: str) -> None:
        for row in db.execute("SELECT id,fact_ids FROM decisions WHERE status='valid'"):
            if fact_id in json.loads(row["fact_ids"]):
                db.execute("UPDATE decisions SET status='invalidated',"
                           "reason='supporting fact withdrawn' WHERE id=?", (row["id"],))

    def believe(self, subject: str, attribute: str) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT * FROM facts WHERE subject=? AND attribute=? AND "
                             "status='accepted'", (subject, attribute)).fetchone()
            if not row:
                return {"status": "unknown", "fact_id": None}
            sources = [r[0] for r in db.execute("SELECT source_id FROM support WHERE fact_id=? "
                                               "ORDER BY source_id", (row["id"],))]
            policy = db.execute("SELECT version FROM policy WHERE id=1").fetchone()
            return {"status": "accepted", "fact_id": row["id"],
                    "value": json.loads(row["value"]), "revision": row["revision"],
                    "source_ids": sources, "policy_version": policy["version"]}

    def audit(self, subject: str, attribute: str) -> dict:
        """Return current fact states and their committed supporting claims."""
        with self._connect() as db:
            policy = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
            facts = []
            for fact in db.execute("SELECT * FROM facts WHERE subject=? AND attribute=? "
                                   "ORDER BY created_at_ns,id", (subject, attribute)):
                supporting = [dict(row) for row in db.execute(
                    "SELECT source_id,claim_id,weight FROM support WHERE fact_id=? "
                    "ORDER BY source_id", (fact["id"],))]
                transitions = [dict(row) for row in db.execute(
                    "SELECT from_status,to_status,policy_version,created_at_ns FROM "
                    "fact_events WHERE fact_id=? ORDER BY id", (fact["id"],))]
                facts.append({"fact_id": fact["id"], "value": json.loads(fact["value"]),
                              "status": fact["status"], "revision": fact["revision"],
                              "origin_run_id": fact["origin_run_id"],
                              "created_at_ns": fact["created_at_ns"],
                              "support": supporting, "transitions": transitions})
            return {"subject": subject, "attribute": attribute,
                    "policy_version": policy["version"], "facts": facts}

    def record_decision(self, run_id: str, flow_version: str, tool: str,
                        rule_version: str, fact_ids: list[str], outcome: str,
                        *, decision_id: str | None = None) -> str:
        decision_id = decision_id or f"decision_{uuid.uuid4().hex}"
        with self._connect() as db:
            self._begin(db)
            for fid in fact_ids:
                row = db.execute("SELECT status FROM facts WHERE id=?", (fid,)).fetchone()
                if not row or row["status"] != "accepted":
                    raise ValueError(f"fact {fid} is not currently accepted")
            db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (decision_id, run_id, flow_version, tool, rule_version,
                        _json(fact_ids), outcome, "valid", "", time.time_ns()))
        return decision_id

    def decision_valid(self, decision_id: str) -> bool:
        with self._connect() as db:
            row = db.execute("SELECT status,fact_ids FROM decisions WHERE id=?",
                             (decision_id,)).fetchone()
            if not row or row["status"] != "valid":
                return False
            return all((fact := db.execute("SELECT status FROM facts WHERE id=?",
                                           (fid,)).fetchone()) and fact["status"] == "accepted"
                       for fid in json.loads(row["fact_ids"]))
