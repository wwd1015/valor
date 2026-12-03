"""Cases in a shared folder: one folder per case, each with its saved record, so every laptop sees every case.

The shared case folder (`storage.cases_dir`) sits in the team's Google Drive, synced to each laptop. Each case
folder holds `case.json` (the case's rows from every table, including its audit log) and the case's files
(uploads, workbook versions, documents, reports). This laptop's SQLite file is a working copy:

- **save**: after each change, the case is written to `case.json` (temp file, then replace, so Drive never
  uploads half a file).
- **load**: before each page, case folders whose `case.json` changed are read into the working copy. Audit rows
  are only ever added, never removed.
- **conflict**: if a case changed both here and in the shared folder since the last sync, or Drive left a
  renamed copy (`case (1).json`), nothing is saved or loaded for that case, it cannot be edited, and the case page
  offers the two versions. The version not chosen is kept in the case's `history/` folder. Audit rows from both
  versions are kept.

One person works a case at a time, so conflicts should be rare.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
from datetime import datetime
from pathlib import Path

from valor import store

import atexit  # noqa: E402

FORMAT = 1
RECORD = "case.json"
HISTORY = "history"
TOKEN = "@cases"                 # stands for the shared folder in saved paths; each laptop mounts it elsewhere

# table -> column that holds the case id
TABLES = {"cases": "id", "case_inputs": "case_id", "pulled_tables": "case_id", "valuation_runs": "case_id",
          "recommendations": "case_id", "agent_runs": "case_id", "reviews": "case_id", "reports": "case_id",
          "challenges": "case_id", "transfers": "case_id", "workbook_versions": "case_id", "case_documents": "case_id",
          "deal_profiles": "case_id", "audit_log": "case_id"}


class CaseConflict(Exception):
    """The case changed in two places; a person has to choose (shown as-is)."""


# ── snapshot ─────────────────────────────────────────────────────────

def _root() -> str:
    return str(store.cases_root())


def _content_hash(tables: dict) -> str:
    return hashlib.sha256(json.dumps(tables, sort_keys=True, default=str).encode()).hexdigest()


def snapshot(case_id: str) -> dict:
    tables = {}
    for t, col in TABLES.items():
        rows = store.rows(f"SELECT * FROM {t} WHERE {col} = ? ORDER BY rowid", (case_id,))
        tables[t] = rows
    # paths under the shared folder are saved relative to it
    tables = json.loads(json.dumps(tables, default=str).replace(json.dumps(_root())[1:-1], TOKEN))
    return {"format": FORMAT, "case_id": case_id, "saved_at": store.now(), "saved_on": socket.gethostname(),
            "hash": _content_hash(tables), "tables": tables}


def _localize(tables: dict) -> dict:
    return json.loads(json.dumps(tables).replace(TOKEN, json.dumps(_root())[1:-1]))


def read(path: Path) -> dict:
    with open(path) as f:
        return json.load(f)


def _write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, default=str)
    os.replace(tmp, path)


# ── sync state ───────────────────────────────────────────────────────

def _state(case_id: str) -> dict:
    r = store.one("SELECT * FROM case_sync WHERE case_id = ?", (case_id,))
    if r and r.get("conflict"):
        r["conflict"] = json.loads(r["conflict"])
    return r or {"case_id": case_id, "shared_hash": None, "shared_mtime": None, "conflict": None}


def _set_state(case_id: str, shared_hash=None, mtime=None, conflict=None) -> None:
    store.execute("INSERT OR REPLACE INTO case_sync (case_id, shared_hash, shared_mtime, synced_at, conflict) VALUES (?,?,?,?,?)",
                  (case_id, shared_hash, mtime, store.now(), json.dumps(conflict) if conflict else None))


def record_path(case_id: str) -> Path:
    return store.case_dir(case_id) / RECORD


def copies(case_id: str) -> list[Path]:
    """Renamed copies Drive leaves when two laptops save the same file, e.g. 'case (1).json'."""
    d = store.case_dir(case_id)
    stem = Path(RECORD).stem
    return sorted(f for f in d.glob("*.json") if f.name != RECORD and f.stem.startswith(stem) and not f.name.startswith("."))


def conflict(case_id: str) -> dict | None:
    return _state(case_id).get("conflict")


def ensure_no_conflict(case_id: str) -> None:
    c = conflict(case_id)
    if c:
        raise CaseConflict("This case was changed on another laptop as well. Choose which version to keep at the top "
                           "of the case before making changes.")


# ── save ─────────────────────────────────────────────────────────────

def save(case_id: str) -> str:
    """Write the case to its shared folder. Refused (and flagged) if the shared copy changed since we last synced."""
    if not store.one("SELECT 1 FROM cases WHERE id = ?", (case_id,)):
        return "not_a_case"
    st = _state(case_id)
    if st.get("conflict"):
        return "conflict"
    p = record_path(case_id)
    snap = snapshot(case_id)
    if p.exists():
        shared = read(p)
        if shared.get("hash") == snap["hash"]:
            _set_state(case_id, snap["hash"], p.stat().st_mtime)
            return "unchanged"
        if st.get("shared_hash") and shared.get("hash") != st["shared_hash"]:
            _flag(case_id, "changed_both")
            return "conflict"
        if not st.get("shared_hash") and _identity(shared) != _identity(snap):
            _flag(case_id, "same_id")
            return "conflict"
    if copies(case_id):
        _flag(case_id, "drive_copy")
        return "conflict"
    _write_atomic(p, snap)
    _set_state(case_id, snap["hash"], p.stat().st_mtime)
    return "saved"


def _identity(snap: dict) -> tuple:
    c = (snap["tables"].get("cases") or [{}])[0]
    return (c.get("created_at"), c.get("created_by"), c.get("deal_id"))


def flush() -> dict:
    """Save every case changed on this laptop since the last flush."""
    out = {}
    for cid in sorted(store.DIRTY):
        store.DIRTY.discard(cid)
        try:
            out[cid] = save(cid)
        except OSError as e:                      # shared folder unreachable: try again next time
            store.DIRTY.add(cid)
            out[cid] = f"error: {e}"
    return out


# ── load ─────────────────────────────────────────────────────────────

def _local_changed(case_id: str, st: dict) -> bool:
    return bool(st.get("shared_hash")) and snapshot(case_id)["hash"] != st["shared_hash"]


def load(case_id: str, snap: dict) -> None:
    """Replace this laptop's copy of the case with a saved version. Audit rows are only added."""
    tables = _localize(snap["tables"])
    with store.conn() as c:
        for t, col in TABLES.items():
            if t == "audit_log":
                continue
            c.execute(f"DELETE FROM {t} WHERE {col} = ?", (case_id,))
            for r in tables.get(t, []):
                cols = list(r)
                c.execute(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [r[k] for k in cols])
        have = {r["hash"] for r in c.execute("SELECT hash FROM audit_log WHERE case_id = ?", (case_id,)).fetchall()}
        for r in tables.get("audit_log", []):
            if r["hash"] in have:
                continue
            if c.execute("SELECT 1 FROM audit_log WHERE id = ?", (r["id"],)).fetchone():
                r = {**r, "id": store.new_id()}
            cols = list(r)
            c.execute(f"INSERT INTO audit_log ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [r[k] for k in cols])


def pull() -> dict:
    """Read in every case whose shared record changed since this laptop last synced it."""
    out = {}
    root = store.cases_root()
    for d in sorted(root.iterdir()) if root.exists() else []:
        p = d / RECORD
        if not d.is_dir() or not p.exists():
            continue
        cid = d.name
        st = _state(cid)
        if st.get("conflict"):
            continue
        if copies(cid):
            _flag(cid, "drive_copy")
            out[cid] = "conflict"
            continue
        mtime = p.stat().st_mtime
        if st.get("shared_mtime") == mtime:
            continue
        try:
            shared = read(p)
        except (OSError, ValueError):
            continue                                  # mid-sync; try again next time
        if shared.get("hash") == st.get("shared_hash"):
            _set_state(cid, st["shared_hash"], mtime)
            continue
        local = store.one("SELECT 1 FROM cases WHERE id = ?", (cid,))
        if local and (cid in store.DIRTY or _local_changed(cid, st) or
                      (not st.get("shared_hash") and _identity(shared) != _identity(snapshot(cid)))):
            _flag(cid, "changed_both")
            out[cid] = "conflict"
            continue
        load(cid, shared)
        _set_state(cid, shared["hash"], mtime)
        out[cid] = "loaded"
    return out


# ── conflicts ────────────────────────────────────────────────────────

def _flag(case_id: str, reason: str) -> None:
    st = _state(case_id)
    _set_state(case_id, st.get("shared_hash"), st.get("shared_mtime"), {"reason": reason, "at": store.now()})


def versions(case_id: str) -> list[dict]:
    """The versions to choose between: this laptop's, the shared record, and any Drive copies."""
    out = []
    if store.one("SELECT 1 FROM cases WHERE id = ?", (case_id,)):
        out.append(_describe("this_laptop", "This laptop", snapshot(case_id)))
    for f in [record_path(case_id), *copies(case_id)]:
        if f.exists():
            try:
                out.append(_describe(f.name, f"Shared folder ({f.name})", read(f)))
            except (OSError, ValueError):
                pass
    return out


def _describe(key: str, label: str, snap: dict) -> dict:
    t = snap["tables"]
    last = max((r["ts"] for r in t.get("audit_log", [])), default="")
    c = (t.get("cases") or [{}])[0]
    return {"key": key, "label": label, "hash": snap["hash"], "saved_at": snap.get("saved_at"), "last_change": last,
            "status": c.get("status"), "audit_entries": len(t.get("audit_log", [])), "runs": len(t.get("valuation_runs", []))}


def _set_aside(case_id: str, f: Path) -> None:
    h = store.case_dir(case_id, HISTORY)
    os.replace(f, h / f"{f.stem} set aside {datetime.now():%Y-%m-%d %H%M%S}{f.suffix}")


def resolve(case_id: str, keep: str, actor: str) -> None:
    """Keep one version ('this_laptop' or a file name in the case folder). The others go to history/; audit rows
    from every version are kept."""
    vs = {v["key"]: v for v in versions(case_id)}
    if keep not in vs:
        raise CaseConflict("That version is no longer there. Reload the page.")
    d = store.case_dir(case_id)
    alt = [d / k for k in vs if k != "this_laptop" and k != keep]
    if keep == "this_laptop":
        for f in alt:
            _merge_audit(case_id, read(f))
            _set_aside(case_id, f)
    else:
        mine = snapshot(case_id) if "this_laptop" in vs else None
        chosen = read(d / keep)
        for f in alt:
            if f.name != keep:
                _merge_audit(case_id, read(f))
                _set_aside(case_id, f)
        if mine:
            _write_atomic(store.case_dir(case_id, HISTORY) / f"this laptop set aside {datetime.now():%Y-%m-%d %H%M%S}.json", mine)
        load(case_id, chosen)
        if keep != RECORD and (d / keep).exists():
            os.replace(d / keep, d / RECORD)
    _set_state(case_id, None, None, None)
    store.audit(case_id, actor, "case_version_chosen",
                details={"kept": vs[keep]["label"], "set_aside": [v["label"] for k, v in vs.items() if k != keep]})
    store.DIRTY.discard(case_id)
    p = record_path(case_id)
    snap = snapshot(case_id)
    _write_atomic(p, snap)
    _set_state(case_id, snap["hash"], p.stat().st_mtime)


def _merge_audit(case_id: str, snap: dict) -> None:
    tables = _localize(snap["tables"])
    with store.conn() as c:
        have = {r["hash"] for r in c.execute("SELECT hash FROM audit_log WHERE case_id = ?", (case_id,)).fetchall()}
        for r in tables.get("audit_log", []):
            if r["hash"] in have:
                continue
            if c.execute("SELECT 1 FROM audit_log WHERE id = ?", (r["id"],)).fetchone():
                r = {**r, "id": store.new_id()}
            cols = list(r)
            c.execute(f"INSERT INTO audit_log ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [r[k] for k in cols])


def reserve_id(prefix: str, start: int) -> str:
    """Claim the next free case id by creating its folder in the shared folder."""
    root = store.cases_root()
    n = start
    while True:
        cid = f"{prefix}{n:04d}"
        if not store.one("SELECT 1 FROM cases WHERE id = ?", (cid,)):
            try:
                (root / cid).mkdir()
                return cid
            except FileExistsError:
                pass
        n += 1


atexit.register(lambda: flush() if store.DIRTY else None)   # scripts save their cases on exit
