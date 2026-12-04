"""Local SQLite storage: cases, inputs, valuation runs, recommendations, reviews, reports and
the audit log.

The SQLite file is this laptop's working copy. Each case is also saved as one file in its folder under the
shared case folder (`valor/casefiles.py`), which is how other laptops see it. Row ids are generated so that two
laptops never hand out the same id, so a case can move between laptops unchanged.

The audit log is append-only (UPDATE and DELETE are refused by triggers) and hash-chained per case:
each entry stores the hash of the case's previous entry, so `verify_chain` detects any edit made
outside the app."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from valor.config import path_setting

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  id TEXT PRIMARY KEY, deal_id TEXT, borrower_id TEXT, borrower_name TEXT, sector TEXT,
  workflow TEXT, status TEXT, created_by TEXT, created_at TEXT, updated_at TEXT,
  data_pulled_at TEXT, data_source TEXT, submitted_by TEXT, approved_by TEXT, locked INTEGER DEFAULT 0,
  deal JSON, claims JSON
);
CREATE TABLE IF NOT EXISTS case_inputs (
  case_id TEXT, key TEXT, label TEXT, unit TEXT, grp TEXT, ord INTEGER,
  value REAL, source_value REAL, source_ref TEXT, used_by TEXT, meta JSON,
  PRIMARY KEY (case_id, key)
);
CREATE TABLE IF NOT EXISTS pulled_tables (case_id TEXT, name TEXT, data JSON, PRIMARY KEY (case_id, name));
CREATE TABLE IF NOT EXISTS valuation_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, inputs_hash TEXT,
  results JSON, checks JSON, engine_versions JSON, explanation TEXT, explanation_source TEXT
);
CREATE TABLE IF NOT EXISTS recommendations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, run_id INTEGER, ts TEXT, source TEXT,
  kind TEXT, field TEXT, title TEXT, rationale TEXT, severity TEXT,
  current_value REAL, proposed_value REAL, status TEXT DEFAULT 'open',
  decided_by TEXT, decided_at TEXT, final_value REAL, decision_note TEXT
);
CREATE TABLE IF NOT EXISTS agent_runs (
  id TEXT PRIMARY KEY, case_id TEXT, ts TEXT, task TEXT, mode TEXT, model TEXT, duration_s REAL,
  status TEXT, prompt_hash TEXT, output_path TEXT, error TEXT, cost_usd REAL
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, action TEXT, comment TEXT
);
CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, template TEXT,
  html_path TEXT, docx_path TEXT, md_path TEXT, findings JSON, findings_hash TEXT, narrative_source TEXT,
  external_url TEXT
);
CREATE TABLE IF NOT EXISTS challenges (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, raised_by TEXT, run_id INTEGER,
  field TEXT, label TEXT, unit TEXT, analyst_value REAL, proposed_value REAL, comment TEXT, impact JSON,
  status TEXT DEFAULT 'open', response TEXT, resolved_by TEXT, resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS transfers (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, filename TEXT, path TEXT, sha256 TEXT,
  template TEXT, version TEXT, status TEXT, result JSON, output_path TEXT, finalized_by TEXT, finalized_at TEXT
);
CREATE TABLE IF NOT EXISTS workbook_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, n INTEGER, ts TEXT, actor TEXT, filename TEXT, path TEXT,
  sha256 TEXT, note TEXT, inputs JSON, outputs JSON, changes JSON, final INTEGER DEFAULT 0, kind TEXT
);
CREATE TABLE IF NOT EXISTS case_documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, filename TEXT, path TEXT, sha256 TEXT,
  kind TEXT, pages JSON, n_pages INTEGER, unread_pages JSON
);
CREATE TABLE IF NOT EXISTS deal_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, source TEXT, documents JSON,
  sections JSON, note TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, actor TEXT, event TEXT,
  field TEXT, label TEXT, old_value TEXT, new_value TEXT, source_value TEXT, rationale TEXT,
  details JSON, prev_hash TEXT, hash TEXT
);
CREATE TABLE IF NOT EXISTS case_sync (
  case_id TEXT PRIMARY KEY, shared_hash TEXT, shared_mtime REAL, synced_at TEXT, conflict JSON
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""

MIGRATIONS = ["extras JSON", "opinion JSON"]
TABLE_MIGRATIONS = [("workbook_versions", "kind TEXT")]

_lock = threading.RLock()
_initialized: set[str] = set()
DIRTY: set[str] = set()          # cases changed on this laptop since they were last saved to the shared folder

# Tables whose integer ids are generated here rather than by AUTOINCREMENT.
ID_TABLES = {"valuation_runs", "recommendations", "reviews", "reports", "challenges", "transfers",
             "workbook_versions", "case_documents", "deal_profiles", "audit_log"}
_EPOCH_MS = 1735689600000        # 2025-01-01
_last_id = 0


def new_id() -> int:
    """A row id no other laptop will hand out: milliseconds since 2025 x 4096 plus 12 random bits, increasing.
    Stays below 2**53, so the browser reads it exactly."""
    global _last_id
    import secrets
    import time
    with _lock:
        n = ((int(time.time() * 1000) - _EPOCH_MS) << 12) | secrets.randbits(12)
        _last_id = n if n > _last_id else _last_id + 1
        return _last_id


_INSERT = re.compile(r"^\s*INSERT INTO (\w+) \(([^)]*)\) VALUES \(", re.I)


def _with_id(sql: str, params):
    m = _INSERT.match(sql)
    if not m or m.group(1) not in ID_TABLES or "id" in [c.strip() for c in m.group(2).split(",")]:
        return sql, params
    if isinstance(params, dict):
        return _INSERT.sub(lambda x: f"INSERT INTO {x.group(1)} (id, {x.group(2)}) VALUES (:id, ", sql, 1), {**params, "id": new_id()}
    return _INSERT.sub(lambda x: f"INSERT INTO {x.group(1)} (id, {x.group(2)}) VALUES (?, ", sql, 1), (new_id(), *params)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cases_root():
    """The shared case folder: one folder per case. PLACEHOLDER: point `storage.cases_dir` (or VALOR_CASES) at a
    folder in the team's shared Google Drive, synced to each laptop. Blank keeps cases next to the SQLite file."""
    from pathlib import Path

    from valor.config import ROOT, settings
    v = os.environ.get("VALOR_CASES") or settings()["storage"].get("cases_dir") or ""
    p = Path(os.path.expanduser(v)) if v else db_path().parent / "cases"
    p = p if p.is_absolute() else ROOT / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def case_dir(case_id: str, *sub: str):
    """Files that belong to one case: its saved record, uploads, workbook versions, loan documents, reports."""
    p = cases_root() / case_id
    for part in sub:
        p = p / part
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path():
    p = path_setting("storage", "sqlite_path")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


@contextmanager
def conn():
    path = str(db_path())
    with _lock:
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        if path not in _initialized:
            c.executescript(SCHEMA)
            for col in MIGRATIONS:                       # add columns introduced after a DB was created
                try:
                    c.execute(f"ALTER TABLE cases ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass
            for table, col in TABLE_MIGRATIONS:
                try:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass
            _initialized.add(path)
        try:
            yield c
            c.commit()
        finally:
            c.close()


def rows(sql: str, params=()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def one(sql: str, params=()) -> dict | None:
    r = rows(sql, params)
    return r[0] if r else None


def execute(sql: str, params=()) -> int:
    sql, params = _with_id(sql, params)
    with conn() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


# ── audit ─────────────────────────────────────────────────────────────

def _entry_hash(prev: str, e: dict) -> str:
    body = json.dumps({k: e.get(k) for k in ("case_id", "ts", "actor", "event", "field", "old_value", "new_value",
                                             "source_value", "rationale", "details")}, sort_keys=True, default=str)
    return hashlib.sha256((prev + body).encode()).hexdigest()


def audit(case_id: str, actor: str, event: str, *, field=None, label=None, old=None, new=None, source=None,
          rationale=None, details: dict | None = None) -> None:
    with conn() as c:
        last = c.execute("SELECT hash FROM audit_log WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
        prev = last["hash"] if last else "genesis"
        e = {"id": new_id(), "case_id": case_id, "ts": now(), "actor": actor, "event": event, "field": field, "label": label,
             "old_value": None if old is None else str(old), "new_value": None if new is None else str(new),
             "source_value": None if source is None else str(source), "rationale": rationale,
             "details": json.dumps(details, default=str) if details else None}
        e["prev_hash"] = prev
        e["hash"] = _entry_hash(prev, e)
        c.execute("INSERT INTO audit_log (id, case_id, ts, actor, event, field, label, old_value, new_value, source_value, "
                  "rationale, details, prev_hash, hash) VALUES (:id, :case_id, :ts, :actor, :event, :field, :label, :old_value, "
                  ":new_value, :source_value, :rationale, :details, :prev_hash, :hash)", e)
    DIRTY.add(case_id)


def audit_trail(case_id: str | None = None) -> list[dict]:
    if case_id:
        return rows("SELECT * FROM audit_log WHERE case_id = ? ORDER BY id", (case_id,))
    return rows("SELECT * FROM audit_log ORDER BY id")


def verify_chain(case_id: str | None = None) -> dict:
    """Every entry's hash must recompute, and every entry must point at an earlier entry (or genesis).
    Entries made on two laptops at once can share a parent (a fork); that is reported, not an error."""
    known, n, parents = {"genesis"}, 0, {}
    for e in audit_trail(case_id):
        if e["prev_hash"] not in known or _entry_hash(e["prev_hash"], e) != e["hash"]:
            return {"ok": False, "entries": n, "broken_at": e["id"]}
        known.add(e["hash"])
        parents[e["prev_hash"]] = parents.get(e["prev_hash"], 0) + 1
        n += 1
    forks = sum(1 for k, v in parents.items() if v > 1 and k != "genesis")
    head = rows("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1")
    return {"ok": True, "entries": n, "forks": forks, "head": head[0]["hash"][:12] if head else ""}
