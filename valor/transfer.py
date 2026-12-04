"""Transfer: copy the underwriter's workbook into the officer's valuation workbook.

Three lanes, one per source field (config/underwriter/<template>_<version>.yaml):

  mapped    the cell the map expects holds a number and its row label matches: copied by rule
  proposed  the label moved or was renamed: Valor finds candidate rows, Claude picks one and says why,
            and the officer accepts, picks another value or rejects it. The value is always read from
            the workbook cell (or typed by the officer), never written by the model.
  blocked   a needed field cannot be found, or a check fails: the transfer stops

Nothing is written until every proposal is decided and nothing is blocked. Then Valor fills a copy
of the valuation template (workbook/master_valuation.xlsx) and records a report of every cell.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
from pathlib import Path

import yaml
from openpyxl import load_workbook

from valor import store
from valor.config import CONFIG_DIR, WORKBOOK_PATH

MAPS_DIR = CONFIG_DIR / "underwriter"
MIN_SCORE = 0.6           # label similarity needed to call a row a candidate


class TransferError(Exception):
    """A problem the officer has to fix (shown as-is)."""


# ── maps ─────────────────────────────────────────────────────────────

def maps() -> dict[tuple[str, str], dict]:
    out = {}
    for p in sorted(MAPS_DIR.glob("*.yaml")):
        m = yaml.safe_load(p.read_text())
        m["_file"] = p.name
        out[(str(m["template"]), str(m["version"]))] = m
    return out


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9&]+", " ", str(s or "").lower()).strip()


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _split(ref: str) -> tuple[str, str]:
    sheet, cell = ref.split("!")
    return sheet, cell


def identify(wb, known: dict | None = None) -> dict:
    """Which template and version a workbook is, read from the cells every map names."""
    known = known or maps()
    seen = []
    for (tpl, ver), m in known.items():
        idn = m["identify"]
        try:
            s, c = _split(idn["template_cell"])
            got_t = wb[s][c].value
            s, c = _split(idn["version_cell"])
            got_v = wb[s][c].value
        except KeyError:
            continue
        seen.append(f"{got_t} {got_v}")
        if str(got_t).strip() == tpl and str(got_v).strip() == ver:
            def read(key):
                s2, c2 = _split(idn[key])
                return wb[s2][c2].value
            return {"template": tpl, "version": ver, "map": m, "borrower": read("borrower_cell"), "units": read("units_cell")}
    found = ", ".join(sorted(set(x for x in seen if x.strip() != "None None"))) or "no template or version cells"
    raise TransferError(f"Unrecognized underwriter template ({found}). Add a cell map for it in config/underwriter/ "
                        "before transferring; Valor does not guess a layout it has not seen.")


# ── reading fields ───────────────────────────────────────────────────

def _row_label(ws, row: int, label_col: str) -> str:
    return str(ws[f"{label_col}{row}"].value or "")


def _label_score(label: str, spec: dict) -> float:
    n = _norm(label)
    if not n:
        return 0.0
    names = [_norm(spec["label"])] + [_norm(a) for a in spec.get("aliases", [])]
    if n == names[0]:
        return 1.0
    if n in names[1:]:
        return 0.95
    return max(difflib.SequenceMatcher(None, n, x).ratio() for x in names)


def candidates(ws, spec: dict, label_col: str, limit: int = 3) -> list[dict]:
    """Rows on the sheet whose label looks like the field's, with a number in the expected column."""
    col = re.match(r"[A-Z]+", spec["cell"]).group(0)
    out = []
    for r in range(1, ws.max_row + 1):
        label = _row_label(ws, r, label_col)
        score = _label_score(label, spec)
        val = _num(ws[f"{col}{r}"].value)
        if score >= MIN_SCORE and val is not None:
            out.append({"cell": f"{spec['sheet']}!{col}{r}", "row_label": label, "value": val, "score": round(score, 2)})
    out.sort(key=lambda c: -c["score"])
    return out[:limit]


def read_field(wb, key: str, spec: dict, label_col: str) -> dict:
    """Mapped if the expected cell holds a number under the expected label; otherwise find candidates."""
    base = {"field": key, "label": spec["label"], "expected_cell": f"{spec['sheet']}!{spec['cell']}",
            "required": bool(spec.get("required", True))}
    if spec["sheet"] not in wb.sheetnames:
        return {**base, "lane": "blocked", "status": "blocked", "reason": f"Sheet {spec['sheet']} is missing."}
    ws = wb[spec["sheet"]]
    row = int(re.search(r"\d+", spec["cell"]).group(0))
    label = _row_label(ws, row, label_col)
    val = _num(ws[spec["cell"]].value)
    if val is not None and _label_score(label, spec) >= 0.95:
        return {**base, "lane": "mapped", "status": "accepted", "cell": base["expected_cell"], "row_label": label,
                "value": val, "confidence": 1.0, "reason": "At the mapped cell, label matches."}
    cands = candidates(ws, spec, label_col)
    why = (f"Expected cell holds “{label or 'nothing'}”" + ("" if val is not None else " with no number")
           if not (val is not None and _label_score(label, spec) >= 0.95) else "")
    if cands:
        return {**base, "lane": "proposed", "status": "open", "candidates": cands, "reason": why + "."}
    return {**base, "lane": "blocked", "status": "blocked", "candidates": [],
            "reason": why + f"; no row labelled like “{spec['label']}” has a number in that column."}


# ── checks ───────────────────────────────────────────────────────────

def compute_targets(fields: dict[str, dict], targets: dict) -> dict[str, float]:
    """Valuation workbook inputs from the accepted field values (thousands -> millions, ratios)."""
    vals = {k: f["value"] for k, f in fields.items() if f["status"] in ("accepted", "edited") and f.get("value") is not None}
    out = {}
    for key, rule in targets.items():
        if "ratio" in rule:
            a, b = rule["ratio"]
            if a in vals and b in vals and vals[b]:
                out[key] = vals[a] / vals[b]
        elif rule["from"] in vals:
            out[key] = vals[rule["from"]] * float(rule.get("scale", 1))
    return out


def run_checks(info: dict, case: dict, fields: dict, targets: dict) -> list[dict]:
    out = []
    m = info["map"]
    exp_units = m["identify"].get("units_expected")
    if exp_units and str(info.get("units") or "").strip() != exp_units:
        out.append({"check": "units", "severity": "block",
                    "detail": f"Units cell says “{info.get('units')}”; this map expects {exp_units}. Fix the file or add a map."})
    if info.get("borrower") and _norm(info["borrower"]) != _norm(case["borrower_name"]):
        out.append({"check": "borrower", "severity": "warn",
                    "detail": f"The file names “{info['borrower']}”; the case is for {case['borrower_name']}."})
    v = {k: f.get("value") for k, f in fields.items() if f["status"] in ("accepted", "edited")}
    if v.get("revenue") is not None and v["revenue"] <= 0:
        out.append({"check": "revenue", "severity": "block", "detail": "Revenue is zero or negative."})
    if v.get("revenue") and v.get("ebitda") is not None:
        mgn = v["ebitda"] / v["revenue"]
        if v["ebitda"] > v["revenue"] or not -0.5 <= mgn <= 0.6:
            out.append({"check": "ebitda_margin", "severity": "block",
                        "detail": f"EBITDA is {mgn:.0%} of revenue: likely a wrong row or a unit mix-up."})
    for i in range(1, 6):
        g, mg = targets.get(f"g_y{i}"), targets.get(f"m_y{i}")
        if g is not None and not -0.5 <= g <= 1.0:
            out.append({"check": f"g_y{i}", "severity": "block", "detail": f"Year {i} revenue growth {g:.1%} is outside -50% to 100%; check the units."})
        if mg is not None and not 0 <= mg <= 0.8:
            out.append({"check": f"m_y{i}", "severity": "block", "detail": f"Year {i} EBITDA margin {mg:.1%} is outside 0% to 80%."})
    t = targets.get("tax_rate")
    if t is not None and not 0 <= t <= 0.5:
        out.append({"check": "tax_rate", "severity": "block", "detail": f"Tax rate {t:.1%} is outside 0% to 50%."})
    for k in ("da_pct_rev", "capex_pct_rev"):
        x = targets.get(k)
        if x is not None and not 0 <= x <= 0.5:
            out.append({"check": k, "severity": "block", "detail": f"{k} is {x:.1%} of revenue: likely the wrong row."})
    return out


def _status(result: dict) -> str:
    fields = result["fields"].values()
    if any(f["status"] in ("blocked", "rejected") and f["required"] for f in fields) or \
            any(c["severity"] == "block" for c in result["checks"]):
        return "blocked"
    if any(f["status"] == "open" for f in fields):
        return "review"
    return "ready"


def _refresh(result: dict, case: dict) -> dict:
    m = maps()[(result["template"], result["version"])]
    info = {"map": m, "units": result.get("units"), "borrower": result.get("borrower")}
    targets = compute_targets(result["fields"], m["targets"][case["workflow"]])
    result["targets"] = targets
    result["checks"] = run_checks(info, case, result["fields"], targets)
    result["status"] = _status(result)
    return result


# ── service functions ────────────────────────────────────────────────

def _case(case_id):
    from valor import service
    return service.get_case(case_id)


def _editable(case):
    from valor import service
    service.ensure_editable(case)


def start(case_id: str, filename: str, raw: bytes, actor: str, use_agent: bool = True) -> dict:
    """Read an underwriter file, sort every field into a lane, and ask Claude about the uncertain ones."""
    case = _case(case_id)
    _editable(case)
    sha = hashlib.sha256(raw).hexdigest()
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name)[:120] or "underwriter.xlsx"
    path = store.case_dir(case_id, "underwriter") / f"{sha[:10]}_{safe}"
    path.write_bytes(raw)
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as e:  # noqa: BLE001 - any unreadable file is the officer's to fix
        raise TransferError(f"Could not open {filename} as an Excel workbook ({type(e).__name__}).") from e
    info = identify(wb)
    m = info["map"]
    wf = case["workflow"]
    need = m["needs"][wf]
    fields = {k: read_field(wb, k, m["fields"][k], m.get("label_column", "A")) for k in need}

    open_ = {k: f for k, f in fields.items() if f["lane"] == "proposed"}
    agent_meta = None
    if open_:
        from valor.agent import tasks
        picks, agent_meta = tasks.transfer_proposals(case, m, open_, use_agent=use_agent)
        for k, f in open_.items():
            p = picks.get(k)
            cand = {c["cell"]: c for c in f["candidates"]}
            if p and p.get("cell") in cand:
                c = cand[p["cell"]]
                f.update(cell=c["cell"], row_label=c["row_label"], value=c["value"],
                         confidence=round(float(p.get("confidence") or c["score"]), 2),
                         reason=(f["reason"] + " " + (p.get("reason") or "")).strip(), proposed_by=agent_meta["mode"])
            else:
                c = f["candidates"][0]
                f.update(cell=c["cell"], row_label=c["row_label"], value=c["value"], confidence=c["score"],
                         reason=f["reason"] + " Closest label on the sheet.", proposed_by="rules")

    result = {"template": info["template"], "version": info["version"], "map_file": m["_file"],
              "borrower": info["borrower"], "units": info["units"], "fields": fields,
              "agent": {k: agent_meta.get(k) for k in ("mode", "run_id")} if agent_meta else None}
    _refresh(result, case)
    tid = store.execute(
        "INSERT INTO transfers (case_id, ts, actor, filename, path, sha256, template, version, status, result) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (case_id, store.now(), actor, filename, str(path), sha, info["template"], info["version"], result["status"],
         json.dumps(result, default=str)))
    counts = {lane: sum(1 for f in fields.values() if f["lane"] == lane) for lane in ("mapped", "proposed", "blocked")}
    store.audit(case_id, actor, "transfer_started", label=filename,
                details={"transfer_id": tid, "template": f"{info['template']} {info['version']}", "sha256": sha[:16],
                         **counts, "status": result["status"], "agent": result["agent"]})
    return get(tid)


def get(transfer_id: int) -> dict:
    t = store.one("SELECT * FROM transfers WHERE id = ?", (transfer_id,))
    if not t:
        raise TransferError(f"transfer {transfer_id} not found")
    t["result"] = json.loads(t["result"])
    return t


def latest(case_id: str) -> dict | None:
    t = store.one("SELECT id FROM transfers WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case_id,))
    return get(t["id"]) if t else None


def decide(transfer_id: int, field: str, decision: str, actor: str, value: float | None = None, note: str = "") -> dict:
    """accept a proposal, enter a value by hand (edit), or reject it. Edit and reject need a note."""
    t = get(transfer_id)
    case = _case(t["case_id"])
    _editable(case)
    if t["finalized_at"]:
        raise TransferError("This transfer is already written to the valuation workbook. Start a new one to change it.")
    f = t["result"]["fields"].get(field)
    if not f:
        raise TransferError(f"unknown field {field}")
    if f["lane"] == "mapped":
        raise TransferError("Mapped fields are copied by rule. Fix the underwriter file if the value is wrong.")
    note = (note or "").strip()
    old = f.get("value")
    if decision == "accept":
        if f.get("value") is None:
            raise TransferError("There is no proposed value to accept. Enter one by hand or reject.")
        f["status"] = "accepted"
    elif decision == "edit":
        if value is None:
            raise TransferError("Enter the value to use.")
        if len(note) < 5:
            raise TransferError("Say where the value comes from (a short note).")
        f.update(status="edited", value=float(value), cell="entered by hand", confidence=None)
    elif decision == "reject":
        if len(note) < 5:
            raise TransferError("Give a reason for rejecting.")
        f["status"] = "rejected"
    else:
        raise TransferError(f"unknown decision {decision}")
    f.update(decided_by=actor, decided_at=store.now(), note=note)
    _refresh(t["result"], case)
    store.execute("UPDATE transfers SET result = ?, status = ? WHERE id = ?",
                  (json.dumps(t["result"], default=str), t["result"]["status"], transfer_id))
    store.audit(t["case_id"], actor, f"transfer_{decision}", field=field, label=f["label"], old=old, new=f.get("value"),
                rationale=note or None, details={"transfer_id": transfer_id, "cell": f.get("cell"),
                                                 "confidence": f.get("confidence")})
    return get(transfer_id)


def finalize(transfer_id: int, actor: str) -> dict:
    """Write the accepted values into a copy of the valuation template. Other inputs come from Valor's data
    pull when the case has one; otherwise they keep the template's values and are listed for the officer."""
    t = get(transfer_id)
    case = _case(t["case_id"])
    _editable(case)
    r = t["result"]
    if t["finalized_at"]:
        raise TransferError("Already written.")
    if r["status"] != "ready":
        raise TransferError("Decide every proposal and clear every blocked item first." if r["status"] == "review"
                            else "The transfer is blocked. Fix the items marked blocked first.")
    from valor.excel.workbook import mapping
    cells = mapping()[case["workflow"]]["inputs"]
    from valor import service
    pulled = service.input_values(case["id"]) if case["data_pulled_at"] else {}

    out = store.case_dir(case["id"], "workbook") / f"{case['id']}_valuation_v0.xlsx"
    shutil.copyfile(WORKBOOK_PATH, out)
    wb = load_workbook(out)          # formulas kept; Excel recalculates on open
    written, from_pull, left = [], [], []
    for key, ref in cells.items():
        sheet, cell = _split(ref)
        if key in r["targets"]:
            wb[sheet][cell] = round(float(r["targets"][key]), 6)
            written.append({"input": key, "cell": ref, "value": r["targets"][key], "source": "underwriter"})
        elif key in pulled and pulled[key] is not None:
            wb[sheet][cell] = float(pulled[key])
            from_pull.append({"input": key, "cell": ref, "value": pulled[key], "source": "Valor data pull"})
        else:
            left.append({"input": key, "cell": ref, "value": wb[sheet][cell].value, "source": "template value, officer to set"})
    first = wb.worksheets[0]
    if isinstance(first["A1"].value, str) and "·" in first["A1"].value:
        parts = first["A1"].value.split("·")
        if len(parts) >= 3:
            parts[1] = f" {case['borrower_name']} "
            first["A1"] = "·".join(parts)
    wb.save(out)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    r["written"] = {"underwriter": written, "data_pull": from_pull, "template": left, "sha256": sha}
    ts = store.now()
    store.execute("UPDATE transfers SET result = ?, output_path = ?, finalized_by = ?, finalized_at = ? WHERE id = ?",
                  (json.dumps(r, default=str), str(out), actor, ts, transfer_id))
    lanes = r["fields"].values()
    store.audit(case["id"], actor, "transfer_finalized", label=out.name,
                details={"transfer_id": transfer_id, "from_underwriter": len(written), "from_data_pull": len(from_pull),
                         "left_for_officer": len(left), "proposals_accepted": sum(1 for f in lanes if f["status"] == "accepted" and f["lane"] == "proposed"),
                         "entered_by_hand": sum(1 for f in lanes if f["status"] == "edited"),
                         "source_sha256": t["sha256"][:16], "output_sha256": sha[:16]})
    return get(transfer_id)


def report_rows(t: dict) -> list[dict]:
    """One row per field, for the screen and the CSV."""
    rows = []
    for f in t["result"]["fields"].values():
        rows.append({"field": f["field"], "label": f["label"], "lane": f["lane"], "status": f["status"],
                     "cell": f.get("cell") or f.get("expected_cell"), "row_label": f.get("row_label"),
                     "value": f.get("value"), "confidence": f.get("confidence"), "reason": f.get("reason"),
                     "decided_by": f.get("decided_by"), "note": f.get("note")})
    return rows



def read_back(t: dict) -> dict:
    """Open the written output workbook and check each pasted value is in its cell."""
    from valor import versions
    if not t.get("output_path"):
        return {"checked": 0, "mismatches": []}
    wf = _case(t["case_id"])["workflow"]
    got, _ = versions.read(Path(t["output_path"]), wf)
    w = t["result"].get("written", {})
    rows = [*w.get("underwriter", []), *w.get("data_pull", [])]
    bad = [r for r in rows if got.get(r["input"]) is None or abs(float(got[r["input"]]) - float(r["value"])) > 1e-6 * max(1, abs(float(r["value"])))]
    return {"checked": len(rows), "mismatches": bad}
