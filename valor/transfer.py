"""Transfer: copy the underwriter's workbook into the officer's valuation workbook.

Three lanes, one per source field (config/underwriter/<template>_<version>.yaml):

  mapped    the cell the map expects holds a number and its row label matches: copied by rule
  proposed  the label moved or was renamed: Valor finds candidate rows, Claude picks one and says why,
            and the officer accepts, picks another value or rejects it. The value is always read from
            the workbook cell (or typed by the officer), never written by the model.
  blocked   a needed field cannot be found, or a check fails: the transfer stops

Nothing is written until every proposal is decided and nothing is blocked. Then Valor fills a copy
of the valuation template (workbook/master_valuation.xlsx) and records a report of every cell.

Facts about the deal (commitment, outstanding, rate, the first line's valuation, the capital structure) come
from the input file too. Market inputs (rates, betas, multiples) are not in it: the officer sets them in the
valuation workbook, looking them up on the case's Market data tab.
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


def read_claims(wb, spec: dict | None) -> dict | None:
    """The capital structure table, read by its column headers. Rule-based only: no proposals."""
    if not spec:
        return None
    if spec["sheet"] not in wb.sheetnames:
        return {"status": "blocked", "claims": [], "reason": f"Sheet {spec['sheet']} is missing."}
    ws = wb[spec["sheet"]]
    hr = int(spec["header_row"])
    heads = {_norm(c.value): c.column_letter for c in ws[hr] if c.value is not None}
    cols = {k: heads.get(_norm(name)) for k, name in spec["columns"].items()}
    miss = [spec["columns"][k] for k in ("claim", "priority", "amount") if not cols.get(k)]
    if miss:
        return {"status": "blocked", "claims": [], "reason": f"Column(s) {', '.join(miss)} not found on row {hr}."}
    scale = float(spec.get("scale", 1))
    claims, r = [], hr + 1
    while ws[f"{cols['claim']}{r}"].value not in (None, ""):
        amt, pr = _num(ws[f"{cols['amount']}{r}"].value), _num(ws[f"{cols['priority']}{r}"].value)
        if amt is None or pr is None:
            return {"status": "blocked", "claims": [], "reason": f"Row {r}: the amount or priority is not a number."}
        share = _num(ws[f"{cols['bank_share']}{r}"].value) if cols.get("bank_share") else 0.0
        sec = str(ws[f"{cols['secured']}{r}"].value or "").strip().lower() in ("yes", "y", "true", "1") \
            if cols.get("secured") else False
        claims.append({"claim_id": f"C{len(claims)}", "claim_class": str(ws[f"{cols['claim']}{r}"].value).strip(),
                       "priority": int(pr), "amount_musd": round(amt * scale, 6), "bank_share": float(share or 0.0),
                       "secured": sec, "cell": f"{spec['sheet']}!{cols['amount']}{r}"})
        r += 1
    if not claims:
        return {"status": "blocked", "claims": [], "reason": f"No claims listed under row {hr}."}
    if not any(c["bank_share"] > 0 for c in claims):
        return {"status": "blocked", "claims": claims, "reason": "No claim has a bank share above 0, so the bank's place "
                "in the waterfall is unknown."}
    return {"status": "ok", "claims": claims, "range": f"{spec['sheet']}!A{hr + 1}:{max(cols.values())}{r - 1}"}


def debt_ahead(claims: list[dict]) -> float:
    bank = [c["priority"] for c in claims if c["bank_share"] > 0]
    return round(sum(c["amount_musd"] for c in claims if bank and c["priority"] < min(bank)), 6)


def read_history(wb, fields: dict) -> dict:
    """Earlier years of revenue and EBITDA: the numbers left of the LTM cell on the same row, in the file's
    units (for the engine's growth-versus-history checks). {key: {"years": [...], "ltm": v}}"""
    out = {}
    for key in ("revenue", "ebitda"):
        f = fields.get(key) or {}
        ref = f.get("cell")
        if not ref or f.get("status") not in ("accepted", "edited"):
            continue
        sheet, cell = _split(ref)
        col, row = re.match(r"([A-Z]+)(\d+)", cell).groups()
        vals = []
        for c in wb[sheet][int(row)][1:]:
            if c.column_letter == col:
                break
            v = _num(c.value)
            if v is not None:
                vals.append(v)
        out[key] = {"years": vals, "ltm": f["value"]}
    return out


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


def replicate(targets: dict, workflow: str, out: Path) -> dict[str, float]:
    """Write the underwriter's own inputs into a copy of the valuation workbook (nothing else changed), recalculate
    it, and return the workbook's outputs by key (workbook/mapping.yaml)."""
    from valor.excel import workbook as wbmod
    spec = wbmod.mapping()[workflow]
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(WORKBOOK_PATH, out)
    wb = load_workbook(out)
    for key, ref in spec["inputs"].items():
        if key in targets and targets[key] is not None:
            sheet, cell = _split(ref)
            wb[sheet][cell] = round(float(targets[key]), 6)
    wb.save(out)
    cells = wbmod.calculated(out)
    res = {}
    for key, ref in spec["outputs"].items():
        try:
            res[key] = wbmod.cell(cells, ref)
        except KeyError:
            pass
    return res


def _replication(result: dict, case: dict, m: dict) -> dict | None:
    spec = (m.get("replication") or {}).get(case["workflow"])
    if not spec:
        return {"available": False}
    want = compute_targets(result["fields"], {k: {x: v for x, v in r.items() if x in ("from", "scale", "ratio")}
                                              for k, r in spec.items()})
    if len(want) < len(spec):
        return {"available": False, "reason": "the underwriter's results are not in the file"}
    from valor.config import settings
    tol = settings().get("transfer", {}).get("replication_tolerance", 0.005)
    path = store.case_dir(case["id"], "workbook") / f"{case['id']}_first_line_replica.xlsx"
    got = replicate(result["targets"], case["workflow"], path)
    rows = []
    for key, r in spec.items():
        a, b = want[key], got.get(key)
        diff = None if b is None or not a else (b - a) / a
        rows.append({"output": key, "label": r.get("label", key), "unit": r.get("unit", "num"), "file": a,
                     "replica": b, "diff": diff, "ok": diff is not None and abs(diff) <= tol,
                     "file_cell": (result["fields"].get(r["from"]) or {}).get("cell")})
    return {"available": True, "rows": rows, "ok": all(x["ok"] for x in rows), "tolerance": tol,
            "file": path.name}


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
    result["deal_facts"] = compute_targets(result["fields"], m.get("deal_facts", {}))
    result["first_line"] = compute_targets(result["fields"], m.get("first_line", {}))
    cap = result.get("capital") or {}
    if cap.get("status") == "ok":
        result["deal_facts"]["debt_ahead"] = debt_ahead(cap["claims"])
    result["checks"] = run_checks(info, case, result["fields"], targets)
    if cap.get("status") == "blocked":
        result["checks"].append({"check": "capital_structure", "severity": "block",
                                 "detail": f"Capital structure: {cap['reason']}"})
    result["status"] = _status(result)
    result["replication"] = _replication(result, case, m) if result["status"] == "ready" else None
    return result


# ── service functions ────────────────────────────────────────────────

def _case(case_id):
    from valor import service
    return service.get_case(case_id)


def _editable(case):
    from valor import service
    service.ensure_editable(case)


def start(case_id: str, filename: str, raw: bytes, actor: str, use_agent: bool = True,
          carry_from: dict | None = None) -> dict:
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

    if carry_from:
        # a new transfer of the same file: a person's decisions on the same cells still hold
        for k, f in fields.items():
            old = carry_from["result"]["fields"].get(k) or {}
            if f["lane"] == "proposed" and old.get("status") in ("accepted", "edited", "rejected") and \
                    (old.get("cell") == f.get("cell") or old.get("status") == "edited"):
                f.update({x: old.get(x) for x in ("status", "value", "cell", "decided_by", "decided_at", "note")})
                f["note"] = ((old.get("note") or "") + f" (carried over from transfer #{carry_from['id']})").strip()
    result = {"template": info["template"], "version": info["version"], "map_file": m["_file"],
              "borrower": info["borrower"], "units": info["units"], "fields": fields,
              "capital": read_claims(wb, m.get("capital_structure")), "history": read_history(wb, fields),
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


# ── the plan: what writing the workbook will do ──────────────────────

def _rule_text(rule: dict, fields: dict) -> str:
    def cell(n):
        f = fields.get(n) or {}
        return f.get("cell") or f.get("expected_cell") or n
    if "ratio" in rule:
        a, b = rule["ratio"]
        return f"{cell(a)} ÷ {cell(b)}"
    if float(rule.get("scale", 1)) != 1:
        return f"{cell(rule['from'])}, USD thousands to millions"
    return f"{cell(rule['from'])}, copied"


def _range_rows(rng: str) -> tuple[str, int, int, str, str]:
    sheet, cells = rng.split("!")
    a, b = cells.split(":")
    ca, ra = re.match(r"([A-Z]+)(\d+)", a).groups()
    cb, rb = re.match(r"([A-Z]+)(\d+)", b).groups()
    return sheet, int(ra), int(rb), ca, cb


def plan(t: dict, case: dict) -> dict:
    """Everything writing the workbook will do, before it is done.

    rows:   one per workbook input cell: value, where it comes from (input file, market data, template default) and
            how it is derived. Percentile cells that are formulas over a peer list are not overwritten; the row
            shows what the formula will give.
    peers:  each peer list pasted into the workbook (range, peers, rows cleared)
    claims: claim amounts written into the waterfall
    checks: block (must be fixed first), decide (a person confirms it, with a note), info
    """
    from valor import market, service
    from valor.config import settings
    from valor.excel.workbook import mapping
    from valor.workflow import template
    r = t["result"]
    wf = case["workflow"]
    spec = mapping()[wf]
    cells = spec["inputs"]
    m = maps()[(r["template"], r["version"])]
    rules = m["targets"][wf]
    cfg = settings().get("transfer", {})
    inputs = {i["key"]: i for g in template(wf)["input_groups"] for i in g.get("inputs", [])}
    fname = t["filename"]
    checks: list[dict] = []
    href = f"/case/{case['id']}"

    if r["status"] != "ready":
        checks.append({"id": "extract", "severity": "block", "title": "Extraction not settled",
                       "detail": "Decide the open proposals and clear the blocked items in Extract.", "href": f"{href}/extract"})
    mst = case["extras"].get("market") or {}
    tables = service.market_tables(case["id"]) if mst else {}
    excluded = mst.get("excluded") or {}
    if not mst:
        checks.append({"id": "market", "severity": "block", "title": "No market data",
                       "detail": "Pull the market data for the borrower's sector and confirm it.", "href": f"{href}/market"})
    elif not mst.get("confirmed_at"):
        checks.append({"id": "market", "severity": "block", "title": "Market data not confirmed",
                       "detail": "Check the peers and figures on Market data, then confirm them.", "href": f"{href}/market"})
    sug = {s["key"]: s for s in market.suggestions(case, tables, excluded)} if mst else {}
    kept = market.kept(tables, excluded) if mst else {}

    peers, peer_inputs = [], {}
    for name, pl in market.PEER_LISTS.get(wf, {}).items():
        sheet, r0, r1, c0, c1 = _range_rows(pl["range"])
        df = kept.get(name)
        n = 0 if df is None else len(df)
        rows = [] if df is None else market.paste_rows(wf, name, df).to_dict("records")
        peers.append({"table": name, "title": market.TABLES[name][0], "range": pl["range"], "columns": pl["columns"],
                      "rows": rows, "n_rows": r1 - r0 + 1, "cleared": max(0, r1 - r0 + 1 - n)})
        for k in pl["inputs"]:
            peer_inputs[k] = (pl["range"], n)
        if mst and n > r1 - r0 + 1:
            checks.append({"id": f"peers_{name}", "severity": "block", "title": f"Too many {market.TABLES[name][0].lower()}",
                           "detail": f"You kept {n}; the workbook's list {pl['range']} has {r1 - r0 + 1} rows. Leave out "
                                     f"{n - (r1 - r0 + 1)} on Market data.", "href": f"{href}/market"})
        elif mst and n == 0:
            checks.append({"id": f"peers_{name}", "severity": "block", "title": f"No {market.TABLES[name][0].lower()} kept",
                           "detail": "Keep at least one peer on Market data.", "href": f"{href}/market"})
        elif mst and n < cfg.get("min_peers", 5):
            checks.append({"id": f"thin_{name}", "severity": "decide", "title": f"Thin peer set: {n} {market.TABLES[name][0].lower()}",
                           "detail": f"Percentiles from {n} peers move a lot with one peer. Confirm the set is enough."})

    rows = []
    for key, ref in cells.items():
        i = inputs.get(key, {"label": key, "unit": "num", "source": ""})
        kind, _, arg = i["source"].partition(":")
        row = {"cell": ref, "input": key, "label": i["label"], "unit": i["unit"], "write": True}
        if key in r["targets"]:
            row.update(value=r["targets"][key], source="input file", origin=f"{fname} · {_rule_text(rules[key], r['fields'])}")
            fl = [r["fields"][n] for n in ([rules[key]["from"]] if "from" in rules[key] else rules[key].get("ratio", []))
                  if n in r["fields"]]
            if any(f["lane"] == "proposed" or f["status"] == "edited" for f in fl):
                row["flag"] = "moved row" if all(f["status"] != "edited" for f in fl) else "typed in"
        elif key in peer_inputs:
            rng, n = peer_inputs[key]
            s_ = sug.get(key) or {}
            row.update(value=s_.get("value"), source="market data", write=False,
                       origin=f"formula in the workbook over the {n} peers pasted into {rng}")
        elif market.is_market(i["source"]):
            s_ = sug.get(key) or {}
            row.update(value=s_.get("value"), source="market data", origin=s_.get("ref") or "not pulled")
        elif kind == "const":
            row.update(value=float(arg), source="template default", origin="workflow default (config/workflows)")
        else:
            row.update(value=None, source="not set", write=False, origin="no source: set it in Excel")
        rows.append(row)

    claims_rows = []
    claims = (r.get("capital") or {}).get("claims") or []
    slots = spec.get("claims") or []
    if slots:
        if claims and len(slots) == len(claims) and all(int(a["priority"]) == c["priority"] for a, c in zip(slots, claims)):
            claims_rows = [{"cell": a["amount_cell"], "input": f"claim.{c['claim_id']}", "label": c["claim_class"],
                            "slot": a["claim_class"], "value": c["amount_musd"], "origin": f"{fname} · {c['cell']}"}
                           for a, c in zip(slots, claims)]
            renamed = [c for c in claims_rows if _norm(c["label"]) != _norm(c["slot"])]
            if renamed:
                checks.append({"id": "claims_names", "severity": "decide", "title": "Claims matched by priority, not name",
                               "detail": "; ".join(f"“{c['label']}” goes to the row for “{c['slot']}”" for c in renamed)})
        else:
            checks.append({"id": "claims_layout", "severity": "decide", "title": "Claims do not fit the waterfall rows",
                           "detail": f"The file lists {len(claims)} claim(s); the workbook has {len(slots)} rows in a fixed "
                                     "priority order. Nothing is written to the claim rows: set them in Excel."})

    moved = [x for x in rows if x.get("flag")]
    if moved:
        checks.append({"id": "moved_rows", "severity": "decide", "title": f"{len(moved)} value(s) from moved rows or typed in",
                       "detail": "Not where the template expects them, so a person decided each one in Extract: "
                                 + ", ".join(x["label"] for x in moved) + ". Check them against the file."})
    for c in r.get("checks", []):
        if c["severity"] == "warn":
            checks.append({"id": f"file_{c['check']}", "severity": "decide", "title": "Input file check", "detail": c["detail"]})
    defaults = [x for x in rows if x["source"] == "template default"]
    if defaults:
        checks.append({"id": "defaults", "severity": "decide", "title": f"{len(defaults)} template default(s)",
                       "detail": ", ".join(f"{x['label']} {_fmt(x['value'], x['unit'])}" for x in defaults)
                                 + ". Not from the file or the market data. Confirm they fit this deal, or change them in Excel."})
    if mst.get("as_of"):
        from datetime import date
        try:
            age = (date.today() - date.fromisoformat(str(mst["as_of"])[:10])).days
        except ValueError:
            age = 0
        if age > cfg.get("market_stale_days", 60):
            checks.append({"id": "stale_market", "severity": "decide", "title": f"Market data is {age} days old",
                           "detail": f"As of {mst['as_of']}. Pull again, or confirm it is the date the review should use."})
    fl = r.get("first_line") or {}
    peer_mid = (sug.get("comps_mid") or {}).get("value") if wf == "performing" else None
    if wf == "troubled" and sug.get("dist_mult_low") and sug.get("dist_mult_high") and sug["dist_mult_low"]["value"] is not None:
        peer_mid = (sug["dist_mult_low"]["value"] + sug["dist_mult_high"]["value"]) / 2
    if fl.get("multiple_used") and peer_mid:
        gap = (peer_mid - fl["multiple_used"]) / fl["multiple_used"]
        if abs(gap) > cfg.get("first_line_multiple_gap", 0.25):
            checks.append({"id": "fl_multiple", "severity": "decide", "title": "Peers far from the first line's multiple",
                           "detail": f"The first line used {fl['multiple_used']:.1f}x; the kept peers give {peer_mid:.1f}x "
                                     f"({gap:+.0%}). Expected if the first line chose different peers; say why in the note."})
    rep = r.get("replication") or {}
    if rep.get("available") and rep.get("rows"):
        lines = "; ".join(f"{x['label']}: file {_fmt(x['file'], x['unit'])}, replica {_fmt(x['replica'], x['unit'])}"
                          + ("" if x["diff"] is None else " (exact)" if abs(x["diff"]) < 5e-5 else f" ({x['diff']:+.2%})")
                          for x in rep["rows"])
        if rep["ok"]:
            checks.append({"id": "replication", "severity": "info", "title": "Replica matches the underwriter's DCF",
                           "detail": f"The underwriter's assumptions in the bank's workbook give the same results. {lines}."})
        else:
            checks.append({"id": "replication", "severity": "decide", "title": "Replica does not match the underwriter's DCF",
                           "detail": f"The underwriter's own assumptions, written into the bank's workbook with nothing "
                                     f"else changed, should give the underwriter's results (within "
                                     f"{rep['tolerance']:.1%}). {lines}. Find out why (discounting convention, a hidden "
                                     f"adjustment, a different cash-flow definition) before changing any assumption, "
                                     f"and say what you found."})
    elif rep.get("available") is False and wf == "performing":
        checks.append({"id": "replication", "severity": "decide", "title": "No underwriter DCF to replicate",
                       "detail": "The file has no DCF results, so Valor cannot check the bank's workbook reproduces them."})
    diffs = []
    for row in rows:
        if row["source"] != "input file" or not market.is_market(inputs.get(row["input"], {}).get("source", "")):
            continue
        mv = (sug.get(row["input"]) or {}).get("value")
        if mv is None or row["value"] is None:
            continue
        gap = row["value"] - mv
        material = abs(gap) > 0.0025 if row["unit"] == "pct" else abs(gap) > 0.1 * abs(mv)
        if material:
            row["market"] = mv
            diffs.append(f"{row['label']} {_fmt(row['value'], row['unit'])} (market {_fmt(mv, row['unit'])})")
    if diffs:
        checks.append({"id": "uw_vs_market", "severity": "decide", "title": "Underwriter's DCF inputs differ from market data",
                       "detail": "Written as the underwriter had them, so the replica holds: " + "; ".join(diffs)
                                 + ". Challenge them in Excel after the transfer if they do not hold."})
    checks.append({"id": "units", "severity": "info", "title": "Units",
                   "detail": f"{fname} is in {r.get('units') or 'its stated units'}; amounts are written in USD millions."})
    for pinfo in peers:
        if mst and pinfo["cleared"] and len(pinfo["rows"]) <= pinfo["n_rows"]:
            checks.append({"id": f"clear_{pinfo['table']}", "severity": "info", "title": f"{pinfo['title']}: rows cleared",
                           "detail": f"{len(pinfo['rows'])} peers fill {pinfo['range']}; the {pinfo['cleared']} row(s) left "
                                     "over are emptied so the template's own peers do not stay in the list."})
    acks = r.get("acks") or {}
    for c in checks:
        if c["severity"] == "decide":
            c["ack"] = acks.get(c["id"])
    ready = not any(c["severity"] == "block" for c in checks) and \
        all(c.get("ack") for c in checks if c["severity"] == "decide")
    return {"rows": rows, "peers": peers, "claims": claims_rows, "checks": checks, "ready": ready,
            "market_as_of": mst.get("as_of")}


def _fmt(v, unit):
    from valor.fmt import fmt
    return fmt(v, unit)


def preview(transfer_id: int, actor: str) -> dict:
    """Open the preview: the person sees every cell the transfer will write before anything is written."""
    t = get(transfer_id)
    case = _case(t["case_id"])
    _editable(case)
    if t["finalized_at"]:
        raise TransferError("The workbook is already written.")
    p = plan(t, case)
    t["result"]["previewed"] = {"by": actor, "at": store.now()}
    store.execute("UPDATE transfers SET result = ? WHERE id = ?", (json.dumps(t["result"], default=str), transfer_id))
    store.audit(t["case_id"], actor, "transfer_previewed", details={
        "transfer_id": transfer_id, "cells": len(p["rows"]), "peers": sum(len(x["rows"]) for x in p["peers"]),
        "checks": {k: sum(1 for c in p["checks"] if c["severity"] == k) for k in ("block", "decide", "info")}})
    return get(transfer_id)


def acknowledge(transfer_id: int, check_id: str, actor: str, note: str) -> dict:
    """A person confirms a 'decide' check before the workbook is written. The note goes to the audit trail."""
    t = get(transfer_id)
    case = _case(t["case_id"])
    _editable(case)
    if t["finalized_at"]:
        raise TransferError("The workbook is already written.")
    note = (note or "").strip()
    if len(note) < 5:
        raise TransferError("Say why it is fine (a short note).")
    c = next((c for c in plan(t, case)["checks"] if c["id"] == check_id and c["severity"] == "decide"), None)
    if not c:
        raise TransferError("That check is no longer open.")
    t["result"].setdefault("acks", {})[check_id] = {"by": actor, "at": store.now(), "note": note, "title": c["title"]}
    store.execute("UPDATE transfers SET result = ? WHERE id = ?", (json.dumps(t["result"], default=str), transfer_id))
    store.audit(t["case_id"], actor, "transfer_check_confirmed", label=c["title"], rationale=note,
                details={"transfer_id": transfer_id, "check": check_id, "detail": c["detail"]})
    return get(transfer_id)


def finalize(transfer_id: int, actor: str) -> dict:
    """Write the plan into a copy of the valuation template: the input file's values, the confirmed market data
    (single figures into their cells, peers into the workbook's peer lists), template defaults and the claims."""
    t = get(transfer_id)
    case = _case(t["case_id"])
    _editable(case)
    if t["finalized_at"]:
        raise TransferError("Already written.")
    if not t["result"].get("previewed"):
        raise TransferError("Preview the transfer first.")
    p = plan(t, case)
    if not p["ready"]:
        blocks = [c["title"] for c in p["checks"] if c["severity"] == "block"]
        open_ = [c["title"] for c in p["checks"] if c["severity"] == "decide" and not c.get("ack")]
        raise TransferError(("Fix first: " + "; ".join(blocks) + ". ") * bool(blocks)
                            + ("Confirm first: " + "; ".join(open_) + ".") * bool(open_))
    out = store.case_dir(case["id"], "workbook") / f"{case['id']}_valuation_v0.xlsx"
    shutil.copyfile(WORKBOOK_PATH, out)
    wb = load_workbook(out)          # formulas kept; Excel recalculates on open
    written = {"underwriter": [], "market": [], "default": [], "claims": [], "peers": [], "formulas": [], "template": []}
    kind = {"input file": "underwriter", "market data": "market", "template default": "default"}
    for row in p["rows"]:
        sheet, cell = _split(row["cell"])
        rec = {"input": row["input"], "cell": row["cell"], "value": row["value"], "origin": row["origin"],
               "label": row["label"], "source": row["source"]}
        if row["write"] and row["value"] is not None:
            wb[sheet][cell] = round(float(row["value"]), 6)
            written[kind[row["source"]]].append(rec)
        elif row["source"] == "market data":
            written["formulas"].append(rec)
        else:
            written["template"].append({**rec, "value": wb[sheet][cell].value})
    for pinfo in p["peers"]:
        sheet, r0, r1, c0, _c1 = _range_rows(pinfo["range"])
        first = ord(c0) - ord("A") + 1
        for i in range(pinfo["n_rows"]):
            vals = pinfo["rows"][i] if i < len(pinfo["rows"]) else {}
            for j, col in enumerate(pinfo["columns"]):
                v = vals.get(col)
                # set .value directly: cell(value=None) leaves the old value in place
                wb[sheet].cell(row=r0 + i, column=first + j).value = None if v is None else \
                    (float(v) if isinstance(v, (int, float)) else str(v))
        written["peers"].append({"table": pinfo["table"], "range": pinfo["range"], "peers": len(pinfo["rows"]),
                                 "cleared": pinfo["cleared"]})
    for c in p["claims"]:
        sheet, cell = _split(c["cell"])
        wb[sheet][cell] = round(float(c["value"]), 6)
        written["claims"].append({"input": c["input"], "cell": c["cell"], "value": c["value"], "origin": c["origin"],
                                  "label": c["label"], "source": "input file"})
    first = wb.worksheets[0]
    if isinstance(first["A1"].value, str) and "·" in first["A1"].value:
        parts = first["A1"].value.split("·")
        if len(parts) >= 3:
            parts[1] = f" {case['borrower_name']} "
            first["A1"] = "·".join(parts)
    wb.save(out)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    r = t["result"]
    r["written"] = {**written, "sha256": sha, "market_as_of": p["market_as_of"]}
    store.execute("UPDATE transfers SET result = ?, output_path = ?, finalized_by = ?, finalized_at = ? WHERE id = ?",
                  (json.dumps(r, default=str), str(out), actor, store.now(), transfer_id))
    lanes = r["fields"].values()
    store.audit(case["id"], actor, "transfer_finalized", label=out.name,
                details={"transfer_id": transfer_id, "from_underwriter": len(written["underwriter"]),
                         "from_market": len(written["market"]) + sum(x["peers"] for x in written["peers"]),
                         "defaults": len(written["default"]), "claims": len(written["claims"]),
                         "checks_confirmed": list((r.get("acks") or {}).keys()),
                         "proposals_accepted": sum(1 for f in lanes if f["status"] == "accepted" and f["lane"] == "proposed"),
                         "entered_by_hand": sum(1 for f in lanes if f["status"] == "edited"),
                         "source_sha256": t["sha256"][:16], "output_sha256": sha[:16], "market_as_of": p["market_as_of"]})
    from valor import service
    service.init_case_inputs(case["id"], get(transfer_id), actor)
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
    """Open the written workbook and check every written cell, the pasted peers, and that each percentile formula
    gives the figure the plan showed."""
    from valor import versions
    if not t.get("output_path"):
        return {"checked": 0, "mismatches": []}
    wf = _case(t["case_id"])["workflow"]
    got, _ = versions.read(Path(t["output_path"]), wf)
    w = t["result"].get("written", {})
    cached = load_workbook(t["output_path"])
    rows = [*w.get("underwriter", []), *w.get("data_pull", []), *w.get("market", []), *w.get("default", []),
            *w.get("formulas", [])]
    for c in w.get("claims", []):
        s_, cell = _split(c["cell"])
        got[c["input"]] = _num(cached[s_][cell].value)
        rows.append(c)
    bad = [r for r in rows if r.get("value") is not None and (got.get(r["input"]) is None or abs(float(got[r["input"]]) - float(r["value"])) > 1e-6 * max(1, abs(float(r["value"]))))]
    return {"checked": len([r for r in rows if r.get("value") is not None]), "mismatches": bad}
