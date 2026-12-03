"""Valuation request tracker: an Excel workbook in a Google Drive folder synced to this computer.

The Back Office is the only writer of the Requests and Audit log tabs. People open the file in Excel to read it,
and to edit the Mapping, Reviewers and Stages tabs when nobody is writing. Every write takes a lock file, is refused
while Excel has the workbook open, and saves to a temp file that then replaces the workbook.

This module holds file access and pure rules (scope grid, assignment, timing). State changes go through
`valor/service.py`, which also writes the hash-chained audit log.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from valor.config import path_setting, settings

SHEETS = {"requests": "Requests", "mapping": "Mapping", "reviewers": "Reviewers", "stages": "Stages", "audit": "Audit log"}

REQUEST_COLUMNS = [
    "request_id", "received_date", "company", "deal_id", "requester_name", "requester_email",
    "deal_size_musd", "risk_rating", "due_date", "email_link", "notes",
    "proposed_in_scope", "proposed_level", "rule_id", "rule_version",
    "in_scope", "level", "signed_off_by", "signed_off_at", "decision_reason",
    "owner", "status", "status_since", "created_by", "updated_at", "valor_case_id",
    "priority", "risk_flag", "projected_finish",
]
MAPPING_COLUMNS = ["rule_id", "size_band", "size_min_musd", "size_max_musd", "rating_band", "rating_min", "rating_max",
                   "in_scope", "level", "version", "effective_date"]
REVIEWER_COLUMNS = ["name", "user_id", "role", "levels", "active"]
STAGE_COLUMNS = ["stage", "label", "level_1_days", "level_2_days", "level_3_days"]
AUDIT_COLUMNS = ["timestamp", "request_id", "actor", "event", "field", "from_value", "to_value", "reason"]
COLUMNS = {"requests": REQUEST_COLUMNS, "mapping": MAPPING_COLUMNS, "reviewers": REVIEWER_COLUMNS,
           "stages": STAGE_COLUMNS, "audit": AUDIT_COLUMNS}
DATE_COLUMNS = {"received_date", "due_date", "status_since", "projected_finish", "effective_date"}

STATUSES = [
    {"key": "pending_signoff", "label": "Pending sign-off", "stage": "signoff", "open": True, "group": "signoff"},
    {"key": "awaiting_requester", "label": "Awaiting requester", "stage": "clarify", "open": True, "group": "requester"},
    {"key": "reply_received", "label": "Reply received", "stage": "clarify", "open": True, "group": "signoff"},
    {"key": "assigned", "label": "Assigned", "stage": "queue", "open": True, "group": "progress"},
    {"key": "in_valuation", "label": "In valuation", "stage": "valuation", "open": True, "group": "progress"},
    {"key": "delivered", "label": "Delivered", "stage": None, "open": False, "group": "done"},
    {"key": "closed", "label": "Closed", "stage": None, "open": False, "group": "done"},
    {"key": "rejected", "label": "Rejected", "stage": None, "open": False, "group": "done"},
]
STAGE_ORDER = ["clarify", "signoff", "queue", "valuation"]
TRANSITIONS = {
    "pending_signoff": {"approve": "assigned", "ask": "awaiting_requester", "reject": "rejected"},
    "awaiting_requester": {"reply": "reply_received", "reject": "rejected"},
    "reply_received": {"approve": "assigned", "ask": "awaiting_requester", "reject": "rejected"},
    "assigned": {"start": "in_valuation"},
    "in_valuation": {"deliver": "delivered"},
    "delivered": {"close": "closed"},
    "closed": {},
    "rejected": {},
}
RISK_LABELS = {"late": "Late", "at_risk": "At risk", "watch": "Watch", "on_track": "On track", "done": "Done",
               "no_date": "No date"}
RISK_TONE = {"late": "red", "at_risk": "red", "watch": "amber", "on_track": "green", "done": "grey", "no_date": "grey"}


class TrackerError(Exception):
    """A tracker write that cannot happen right now (shown to the user as-is)."""


# ── config ───────────────────────────────────────────────────────────

def cfg() -> dict:
    return settings().get("tracker", {})


def path() -> Path:
    env = os.environ.get("VALOR_TRACKER")
    return Path(env) if env else path_setting("tracker", "path")


def today() -> str:
    return date.today().isoformat()


def stamp() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


# ── placeholders written when the workbook is created ────────────────

def placeholder_mapping() -> list[list]:
    """PLACEHOLDER grid: 4 deal-size bands (USD m) x 4 risk-rating bands (1 strongest, 10 weakest); 0 = out of scope.
    Replace the cutoffs and levels with the real scope criteria; add a new version row instead of editing one."""
    sizes = [("< $10m", 0, 10), ("$10-50m", 10, 50), ("$50-150m", 50, 150), (">= $150m", 150, None)]
    ratings = [("RR 1-4", 1, 5), ("RR 5-6", 5, 7), ("RR 7-8", 7, 9), ("RR 9-10", 9, 11)]
    grid = [[0, 0, 1, 2], [0, 1, 2, 3], [1, 2, 3, 3], [2, 3, 3, 3]]
    rows = []
    for i, s in enumerate(sizes):
        for j, r in enumerate(ratings):
            lvl = grid[i][j]
            rows.append([f"S{i + 1}R{j + 1}", s[0], s[1], s[2], r[0], r[1], r[2], "TRUE" if lvl else "FALSE",
                         lvl or None, 1, "2026-01-01"])
    return rows


def placeholder_reviewers() -> list[list]:
    """PLACEHOLDER team, keyed to config/users.yaml. Blank levels: signs off, never auto-assigned."""
    return [["Morgan Reyes", "m.reyes", "Team lead", "", "TRUE"],
            ["Sam Patel", "s.patel", "Senior reviewer", "2,3", "TRUE"],
            ["Jordan Okafor", "j.okafor", "Senior analyst", "2,3", "TRUE"],
            ["Avery Chen", "a.chen", "Analyst", "1,2", "TRUE"]]


def placeholder_stages() -> list[list]:
    """PLACEHOLDER durations in business days per level; replaced by observed medians as requests finish."""
    return [["clarify", "Clarify with requester", 3, 3, 3],
            ["signoff", "Scope and level sign-off", 1, 1, 2],
            ["queue", "Waiting to start", 1, 2, 2],
            ["valuation", "Valuation work", 5, 8, 12]]


# ── file access ──────────────────────────────────────────────────────

def _excel_owner_files(p: Path) -> list[Path]:
    # Excel keeps "~$name" next to an open workbook (long names lose their first two characters).
    return [p.with_name("~$" + p.name), p.with_name("~$" + p.name[2:])]


def open_in_excel() -> bool:
    return any(f.exists() for f in _excel_owner_files(path()))


def _lock_path(p: Path) -> Path:
    return p.with_name(f".{p.name}.lock")


@contextmanager
def _lock():
    p = path()
    lp = _lock_path(p)
    wait = float(cfg().get("lock_timeout_s", 10))
    stale = float(cfg().get("lock_stale_s", 120))
    deadline = time.time() + wait
    while True:
        try:
            fd = os.open(lp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {stamp()}".encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lp.stat().st_mtime > stale:
                    lp.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.time() > deadline:
                raise TrackerError("Someone else is saving the tracker. Try again in a moment.") from None
            time.sleep(0.2)
    try:
        yield
    finally:
        lp.unlink(missing_ok=True)


def _cell(v, col: str):
    if isinstance(v, datetime):
        return v.date().isoformat() if col in DATE_COLUMNS else v.replace(microsecond=0).isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    return "" if v is None else v


def _read(p: Path) -> dict[str, list[dict]]:
    wb = load_workbook(p, data_only=True)
    out = {}
    for key, name in SHEETS.items():
        if name not in wb.sheetnames:
            out[key] = []
            continue
        ws = wb[name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            out[key] = []
            continue
        head = [str(h) if h is not None else "" for h in rows[0]]
        out[key] = [{h: _cell(v, h) for h, v in zip(head, r) if h} for r in rows[1:] if any(c not in (None, "") for c in r)]
    return out


def _write(p: Path, book: dict[str, list[dict]]) -> None:
    """Rewrite Requests and Audit log; keep the other tabs exactly as people left them."""
    wb = load_workbook(p)
    for key in ("requests", "audit"):
        name, cols = SHEETS[key], COLUMNS[key]
        ws = wb[name] if name in wb.sheetnames else wb.create_sheet(name)
        head = [c.value for c in ws[1]] if ws.max_row >= 1 else []
        head = [h for h in head if h] or cols
        head += [c for c in cols if c not in head]
        ws.delete_rows(1, ws.max_row)
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in book[key]:
            ws.append([r.get(h, "") if r.get(h, "") != "" else None for h in head])
        ws.freeze_panes = "A2"
    tmp = p.with_name(f".{p.name}.tmp")
    wb.save(tmp)
    os.replace(tmp, p)


def ensure() -> Path:
    """Create the workbook with every tab and the placeholder setup if it does not exist yet."""
    p = path()
    if p.exists():
        return p
    p.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    seed = {"mapping": placeholder_mapping(), "reviewers": placeholder_reviewers(), "stages": placeholder_stages()}
    for key, name in SHEETS.items():
        ws = wb.create_sheet(name)
        ws.append(COLUMNS[key])
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in seed.get(key, []):
            ws.append(r)
        ws.freeze_panes = "A2"
        for i, col in enumerate(COLUMNS[key]):
            ws.column_dimensions[ws.cell(1, i + 1).column_letter].width = max(12, min(28, len(col) + 4))
    with _lock():
        tmp = p.with_name(f".{p.name}.tmp")
        wb.save(tmp)
        os.replace(tmp, p)
    return p


def load() -> dict[str, list[dict]]:
    return _read(ensure())


@contextmanager
def edit(allow_conflicts: bool = False):
    """Read, change and save the workbook under the lock. Computed columns are refreshed on save.
    Refused while Excel has the file open, and while Drive has left a conflicting copy that is not merged yet."""
    p = ensure()
    if open_in_excel():
        raise TrackerError(f"The tracker is open in Excel ({p.name}). Close it there, then try again.")
    copies = conflict_copies()
    if copies and not allow_conflicts:
        raise TrackerError(f"Google Drive left a conflicting copy of the tracker ({copies[0].name}). "
                           "Merge it on the Requests page first.")
    with _lock():
        book = _read(p)
        yield book
        refresh(book)
        _write(p, book)


# ── conflicting copies from Drive sync ───────────────────────────────
# If two laptops save within seconds of each other, Google Drive keeps both and renames one, e.g.
# "valuation_requests (1).xlsx". Valor finds such copies next to the tracker, blocks saves until they are merged,
# and merges them using the Audit log tab: every change is a separate row there, so nothing is lost.

MERGED_DIR = "merged_copies"


def conflict_copies() -> list[Path]:
    p = path()
    if not p.parent.exists():
        return []
    return sorted(f for f in p.parent.glob("*.xlsx")
                  if f != p and not f.name.startswith(("~$", ".")) and f.stem.startswith(p.stem))


def _akey(e: dict) -> tuple:
    return tuple(str(e.get(k, "")) for k in ("timestamp", "request_id", "actor", "event", "field", "from_value", "to_value"))


def merge_books(main: dict, other: dict) -> dict:
    """Fold a conflicting copy into the main book (in place). Returns what happened, for the person to check.

    - A request only in the copy is added.
    - The same id used for two different requests (both laptops created one) gets a new id in the merge.
    - A request in both takes the row that was updated last; the other side's changes stay in the Audit log.
    - Audit rows are the union of both, in time order.
    """
    rep = {"added": [], "renumbered": {}, "updated": [], "kept": []}
    main_keys = {_akey(e) for e in main["audit"]}
    other_audit = [dict(e) for e in other["audit"]]
    by_id = {q["request_id"]: q for q in main["requests"]}
    ident = lambda q: (str(q.get("company")), str(q.get("received_date")), str(q.get("created_by")))  # noqa: E731
    for q in other["requests"]:
        rid, m = q["request_id"], by_id.get(q["request_id"])
        if m is None:
            main["requests"].append(dict(q))
            by_id[rid] = main["requests"][-1]
            rep["added"].append(rid)
        elif ident(m) != ident(q):
            new = new_id(main["requests"])
            main["requests"].append({**q, "request_id": new})
            by_id[new] = main["requests"][-1]
            rep["renumbered"][rid] = new
            for e in other_audit:
                if e.get("request_id") == rid and _akey(e) not in main_keys:
                    e["request_id"] = new
        elif {k: str(v) for k, v in q.items() if k in REQUEST_COLUMNS} != {k: str(v) for k, v in m.items() if k in REQUEST_COLUMNS}:
            if str(q.get("updated_at") or "") > str(m.get("updated_at") or ""):
                m.update({k: v for k, v in q.items() if k in REQUEST_COLUMNS})
                rep["updated"].append(rid)
            else:
                rep["kept"].append(rid)
    keys = set(main_keys)
    for e in other_audit:
        if _akey(e) not in keys:
            main["audit"].append(e)
            keys.add(_akey(e))
    main["audit"].sort(key=lambda e: str(e.get("timestamp")))
    return rep


def read_copy(f: Path) -> dict:
    return _read(f)


def set_aside(f: Path) -> Path:
    """Move a merged copy into merged_copies/ next to the tracker, so it is kept but no longer counted."""
    d = f.parent / MERGED_DIR
    d.mkdir(exist_ok=True)
    dest = d / f"{f.stem} merged {datetime.now():%Y-%m-%d %H%M%S}{f.suffix}"
    os.replace(f, dest)
    return dest


# ── rules: scope and level ───────────────────────────────────────────

def truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("true", "yes", "y", "1")


def _num(v):
    try:
        return None if v in ("", None) else float(v)
    except (TypeError, ValueError):
        return None


def current_rules(mapping: list[dict], as_of: str | None = None) -> list[dict]:
    """For each rule_id, the highest version effective on or before as_of."""
    best: dict[str, dict] = {}
    for r in mapping:
        if as_of and r.get("effective_date") and str(r["effective_date"])[:10] > as_of:
            continue
        cur = best.get(r["rule_id"])
        if not cur or float(r.get("version") or 0) > float(cur.get("version") or 0):
            best[r["rule_id"]] = r
    return list(best.values())


def _in_band(x: float, lo, hi) -> bool:
    lo, hi = _num(lo), _num(hi)
    return (lo is None or x >= lo) and (hi is None or x < hi)


def classify(size_musd, rating, mapping: list[dict], as_of: str | None = None) -> dict:
    """Bands are [min, max): min inclusive, max exclusive; a blank max has no ceiling."""
    size, rr = _num(size_musd), _num(rating)
    if size is None:
        return {"ok": False, "reason": "Deal size missing"}
    if rr is None:
        return {"ok": False, "reason": "Risk rating missing"}
    for r in current_rules(mapping, as_of):
        if _in_band(size, r["size_min_musd"], r["size_max_musd"]) and _in_band(rr, r["rating_min"], r["rating_max"]):
            scope = truthy(r["in_scope"])
            return {"ok": True, "in_scope": scope, "level": int(float(r["level"])) if scope and r.get("level") else None,
                    "rule_id": r["rule_id"], "rule_version": r.get("version"), "size_band": r["size_band"],
                    "rating_band": r["rating_band"]}
    return {"ok": False, "reason": "No mapping rule covers this deal size and rating"}


# ── rules: who signs off, who is assigned ────────────────────────────

def _levels(r: dict) -> list[int]:
    return [int(x) for x in str(r.get("levels") or "").replace(";", ",").replace(" ", ",").split(",") if x.strip().isdigit()]


def leads(reviewers: list[dict]) -> list[dict]:
    return [r for r in reviewers if truthy(r.get("active")) and "lead" in str(r.get("role", "")).lower()]


def is_lead(uid: str, reviewers: list[dict]) -> bool:
    return any(r["user_id"] == uid for r in leads(reviewers))


def eligible(level, reviewers: list[dict]) -> list[dict]:
    return [r for r in reviewers if truthy(r.get("active")) and int(level or 0) in _levels(r)]


def pick_owner(level, reviewers: list[dict], requests: list[dict]) -> dict | None:
    """Eligible for the level, then lightest open load, then longest since the last assignment, then name."""
    pool = eligible(level, reviewers)
    if not pool:
        return None
    load: dict[str, int] = {}
    last: dict[str, str] = {}
    for q in requests:
        o = q.get("owner")
        if not o:
            continue
        if is_open(q.get("status")) and q.get("status") != "pending_signoff":
            load[o] = load.get(o, 0) + 1
        t = str(q.get("signed_off_at") or "")
        if t > last.get(o, ""):
            last[o] = t
    pool.sort(key=lambda r: (load.get(r["user_id"], 0), last.get(r["user_id"], ""), r["name"]))
    return pool[0]


# ── rules: status ────────────────────────────────────────────────────

def status_of(key) -> dict | None:
    return next((s for s in STATUSES if s["key"] == key), None)


def is_open(key) -> bool:
    s = status_of(key)
    return bool(s and s["open"])


def next_status(frm: str, action: str) -> str | None:
    return TRANSITIONS.get(frm, {}).get(action)


# ── rules: timing (business days, Mon-Fri; holidays not modelled) ────

def _d(s) -> date:
    return date.fromisoformat(str(s)[:10])


def add_business_days(day: str, n: int) -> str:
    d, step, left = _d(day), (-1 if n < 0 else 1), abs(round(n))
    while d.weekday() >= 5:
        d += timedelta(days=step)
    while left > 0:
        d += timedelta(days=step)
        if d.weekday() < 5:
            left -= 1
    return d.isoformat()


def business_days_between(a: str, b: str) -> int:
    da, db, sign = _d(a), _d(b), 1
    if db < da:
        da, db, sign = db, da, -1
    n, d = 0, da
    while d < db:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return sign * n


def stage_table(stage_rows: list[dict]) -> dict:
    return {r["stage"]: {lv: float(r.get(f"level_{lv}_days") or 0) for lv in (1, 2, 3)} for r in stage_rows}


def _level_of(q: dict) -> int:
    for k in ("level", "proposed_level"):
        v = _num(q.get(k))
        if v:
            return int(v)
    return 2                                    # unknown level: assume the middle one


def remaining_days(q: dict, table: dict, on: str) -> float:
    st = status_of(q.get("status"))
    if not st or not st["open"]:
        return 0
    lvl, cur, total = _level_of(q), st["stage"], 0.0
    spent = max(0, business_days_between(q["status_since"], on)) if q.get("status_since") else 0
    if cur in table:
        total += max(0, table[cur][lvl] - spent)
    for s in STAGE_ORDER[STAGE_ORDER.index(cur) + 1:]:
        if s != "clarify" and s in table:
            total += table[s][lvl]
    return total


def assess(q: dict, table: dict, on: str, watch_days: float) -> dict:
    """late | at_risk | watch | on_track | done | no_date, with the projected finish and slack in business days."""
    if not is_open(q.get("status")):
        return {"flag": "done", "projected": "", "slack": None}
    projected = add_business_days(on, round(remaining_days(q, table, on)))
    if not q.get("due_date"):
        return {"flag": "no_date", "projected": projected, "slack": None}
    due = str(q["due_date"])[:10]
    if due < on:
        return {"flag": "late", "projected": projected, "slack": business_days_between(on, due)}
    slack = business_days_between(projected, due)
    flag = "at_risk" if slack < 0 else ("watch" if slack <= watch_days else "on_track")
    return {"flag": flag, "projected": projected, "slack": slack}


def priority_ranks(requests: list[dict]) -> dict[str, int]:
    """Open requests by due date, nearest first; no due date last. 1 = most urgent."""
    open_ = [q for q in requests if is_open(q.get("status"))]
    open_.sort(key=lambda q: (str(q.get("due_date") or "9999-12-31")[:10], str(q.get("received_date") or "")))
    return {q["request_id"]: i + 1 for i, q in enumerate(open_)}


def observed_durations(audit_rows: list[dict], level_of: dict[str, int]) -> dict:
    """Median business days per stage and level, from status_change events in the Audit log tab."""
    by_req: dict[str, list[dict]] = {}
    for e in audit_rows:
        if e.get("event") == "status_change":
            by_req.setdefault(e["request_id"], []).append(e)
    samples: dict[str, dict[int, list[float]]] = {}
    for rid, ev in by_req.items():
        lvl = level_of.get(rid)
        if not lvl:
            continue
        ev.sort(key=lambda e: str(e["timestamp"]))
        for a, b in zip(ev, ev[1:]):
            st = status_of(a.get("to_value"))
            if not st or not st["stage"]:
                continue
            d = business_days_between(str(a["timestamp"])[:10], str(b["timestamp"])[:10])
            samples.setdefault(st["stage"], {}).setdefault(lvl, []).append(max(0, d))
    table = {s: {lv: _median(xs) for lv, xs in by.items()} for s, by in samples.items()}
    counts = {s: {lv: len(xs) for lv, xs in by.items()} for s, by in samples.items()}
    return {"table": table, "counts": counts}


def _median(xs: list[float]) -> float:
    a, m = sorted(xs), len(xs) // 2
    return a[m] if len(a) % 2 else (a[m - 1] + a[m]) / 2


def durations(book: dict) -> dict:
    """Placeholder stage durations, replaced cell by cell where enough requests have finished the stage."""
    placeholder = stage_table(book["stages"])
    level_of = {q["request_id"]: _level_of(q) for q in book["requests"]}
    obs = observed_durations(book["audit"], level_of)
    min_n = int(cfg().get("observed_min_sample", 8))
    table, source = {}, {}
    for s, by in placeholder.items():
        table[s], source[s] = {}, {}
        for lv in (1, 2, 3):
            n = obs["counts"].get(s, {}).get(lv, 0)
            use = n >= min_n
            table[s][lv] = obs["table"][s][lv] if use else by[lv]
            source[s][lv] = f"observed (n={n})" if use else "placeholder"
    return {"table": table, "source": source}


def refresh(book: dict, on: str | None = None) -> dict:
    """Recompute priority, risk flag and projected finish on every request (in place)."""
    on = on or today()
    table = durations(book)["table"]
    ranks = priority_ranks(book["requests"])
    watch = float(cfg().get("watch_days", 2))
    for q in book["requests"]:
        a = assess(q, table, on, watch)
        q["priority"] = ranks.get(q["request_id"], "")
        q["risk_flag"] = a["flag"]
        q["projected_finish"] = a["projected"]
        q["_slack"] = a["slack"]
    return book


# ── helpers for the service layer ────────────────────────────────────

def new_id(requests: list[dict]) -> str:
    prefix = f"{cfg().get('id_prefix', 'VR')}-{date.today().year}-"
    nums = [int(q["request_id"][len(prefix):]) for q in requests
            if str(q.get("request_id", "")).startswith(prefix) and q["request_id"][len(prefix):].isdigit()]
    return f"{prefix}{(max(nums) + 1) if nums else 1:04d}"


def find(book: dict, request_id: str) -> dict:
    q = next((q for q in book["requests"] if q.get("request_id") == request_id), None)
    if q is None:
        raise TrackerError(f"Request {request_id} not found in the tracker.")
    return q


def log(book: dict, request_id: str, actor: str, event: str, field: str = "", frm="", to="", reason: str = "") -> None:
    book["audit"].append({"timestamp": stamp(), "request_id": request_id, "actor": actor, "event": event,
                          "field": field, "from_value": "" if frm is None else frm, "to_value": "" if to is None else to,
                          "reason": reason or ""})
