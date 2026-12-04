"""Application services. The UI calls only these; each state change writes the audit log."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime

import pandas as pd

from valor import store
from valor.config import settings, user
from valor.data import get_source
from valor.data.resolvers import PullContext, resolve
from valor.engine import checks as checks_mod
from valor.engine import run_valuation as engine_run
from valor.workflow import template

EDITABLE = {"draft", "returned"}


class ReviewError(Exception):
    """A request the workflow does not allow (shown to the user as-is)."""


# ── cases ────────────────────────────────────────────────────────────

def list_cases() -> list[dict]:
    return store.rows("SELECT * FROM cases ORDER BY created_at DESC")


def get_case(case_id: str) -> dict:
    c = store.one("SELECT * FROM cases WHERE id = ?", (case_id,))
    if not c:
        raise ReviewError(f"case {case_id} not found")
    c["deal"] = json.loads(c["deal"]) if c.get("deal") else {}
    c["claims"] = json.loads(c["claims"]) if c.get("claims") else []
    c["extras"] = json.loads(c["extras"]) if c.get("extras") else {}
    c["opinion"] = json.loads(c["opinion"]) if c.get("opinion") else None
    return c


def _new_case_id() -> str:
    """The next free id, claimed by creating the case's folder in the shared case folder."""
    from valor import casefiles
    year = datetime.now().year
    return casefiles.reserve_id(f"VAL-{year}-", 1)


def create_case(deal_id: str, workflow: str, actor: str) -> str:
    deal = get_source().deal(deal_id)
    t = template(workflow)
    cid = _new_case_id()
    ts = store.now()
    store.execute(
        "INSERT INTO cases (id, deal_id, borrower_id, borrower_name, sector, workflow, status, created_by, created_at, "
        "updated_at, deal) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (cid, deal_id, deal["borrower_id"], deal["borrower_name"], deal["sector"], workflow, "draft", actor, ts, ts,
         json.dumps(deal, default=str)))
    store.audit(cid, actor, "case_created", details={"deal_id": deal_id, "workflow": t["name"],
                                                    "borrower": deal["borrower_name"]})
    return cid


def _touch(case_id: str) -> None:
    store.execute("UPDATE cases SET updated_at = ? WHERE id = ?", (store.now(), case_id))


def ensure_editable(case: dict) -> None:
    from valor import casefiles
    try:
        casefiles.ensure_no_conflict(case["id"])
    except casefiles.CaseConflict as e:
        raise ReviewError(str(e)) from None
    if case["locked"]:
        raise ReviewError("This case is approved and locked. No further changes are allowed.")
    if case["status"] not in EDITABLE:
        raise ReviewError(f"The case is {case['status']}; it can only be changed after it is sent back.")


# ── case inputs from the input file ─────────────────────────────────

def init_case_inputs(case_id: str, tr: dict, actor: str) -> dict:
    """Create the case's inputs once the workbook is written, with the values written into it: facts about the
    deal (financials, projections, facility, first-line valuation, capital structure) from the input file, market
    inputs from the confirmed market data, and template defaults. Values a person already changed are kept."""
    from valor import market, transfer
    case = get_case(case_id)
    ensure_editable(case)
    wf = case["workflow"]
    t = template(wf)
    r = tr["result"]
    fname = tr["filename"]
    m = transfer.maps()[(r["template"], r["version"])]
    fields = r["fields"]
    facts = r.get("deal_facts") or {}
    claims = (r.get("capital") or {}).get("claims") or []
    from valor.excel.workbook import mapping
    cells = mapping()[wf]["inputs"]
    w = r.get("written") or {}
    written = {x["input"]: x for kind in ("underwriter", "market", "default", "formulas") for x in w.get(kind, [])
               if x.get("value") is not None}

    def cells_of(rule: dict) -> str:
        names = [rule["from"]] if "from" in rule else list(rule.get("ratio", []))
        return ", ".join(fields[n].get("cell") or fields[n]["expected_cell"] for n in names if n in fields)

    specs = []
    for g in t["input_groups"]:
        if g.get("dynamic") == "capital_structure":
            for c in claims:
                specs.append({"key": f"claim.{c['claim_id']}", "label": f"P{c['priority']} · {c['claim_class']}",
                              "unit": "musd", "group": g["id"], "used_by": ["waterfall"], "value": c["amount_musd"],
                              "ref": f"{fname} · {c['cell']}"})
            continue
        for i in g.get("inputs", []):
            k, src = i["key"], i["source"]
            kind, _, arg = src.partition(":")
            if k in written:
                val, ref = written[k]["value"], f"{written[k]['origin']} · written to {written[k]['cell']}"
                if written[k]["source"] == "input file":
                    ref = f"{fname} · {cells_of(m['targets'][wf][k])}"
                elif written[k]["source"] == "template default":
                    ref = "Template default"
            elif k in r["targets"]:
                val, ref = r["targets"][k], f"{fname} · {cells_of(m['targets'][wf][k])}"
            elif kind == "deal" and arg in facts:
                val, ref = facts[arg], f"{fname} · {cells_of(m['deal_facts'][arg])}"
            elif kind == "debt_ahead" and "debt_ahead" in facts:
                val, ref = facts["debt_ahead"], f"{fname} · capital structure, claims ranking ahead of the bank"
            elif kind == "const":
                val, ref = float(arg), "Template default"
            elif market.is_market(src):
                val, ref = None, f"Set in the valuation workbook ({cells.get(k, 'not mapped')}); see Market data"
            else:
                val, ref = None, f"Not in {fname}; set in the valuation workbook ({cells.get(k, 'not mapped')})"
            specs.append({**i, "group": g["id"], "value": val, "ref": ref})

    existing = {x["key"]: x for x in store.rows("SELECT * FROM case_inputs WHERE case_id = ?", (case_id,))}
    with store.conn() as c:
        for ord_, sp in enumerate(specs, start=1):
            prev = existing.get(sp["key"])
            changed_by_person = prev and prev["value"] is not None and prev["value"] != prev["source_value"]
            value = prev["value"] if changed_by_person else sp["value"]
            c.execute("INSERT OR REPLACE INTO case_inputs (case_id, key, label, unit, grp, ord, value, source_value, "
                      "source_ref, used_by, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (case_id, sp["key"], sp["label"], sp["unit"], sp["group"], ord_, value, sp["value"], sp["ref"],
                       ",".join(sp.get("used_by", [])), json.dumps({"note": sp.get("note")})))
        deal = {**case["deal"], **{k: v for k, v in facts.items() if k != "debt_ahead"}}
        extras = {**case["extras"], "first_line": r.get("first_line") or {}, "history": r.get("history") or {}}
        c.execute("UPDATE cases SET data_pulled_at = ?, data_source = ?, claims = ?, deal = ?, extras = ?, updated_at = ? "
                  "WHERE id = ?",
                  (store.now(), f"Input file: {fname}", json.dumps(claims, default=str), json.dumps(deal, default=str),
                   json.dumps(extras, default=str), store.now(), case_id))
    n_left = sum(1 for sp in specs if sp["value"] is None)
    store.audit(case_id, actor, "case_inputs_set", label=fname, details={
        "inputs": len(specs), "from_input_file": sum(1 for sp in specs if sp["ref"].startswith(fname)),
        "template_defaults": sum(1 for sp in specs if sp["ref"] == "Template default"), "set_in_workbook": n_left,
        "claims": len(claims), "deal_facts": {k: v for k, v in facts.items()}})
    return {"inputs": len(specs), "set_in_workbook": n_left}


def restart_transfer(case_id: str, actor: str, reason: str) -> dict:
    """Start a new transfer of the input workbook, for when the workbook was written before something changed
    (market data, a decision, a new version of Valor). Only before the first interim valuation, which is
    compared with the transferred workbook. Decisions on the same cells are carried over."""
    from pathlib import Path

    from valor import transfer, versions
    case = get_case(case_id)
    ensure_editable(case)
    if versions.list_versions(case_id):
        raise ReviewError("Interim valuations are already uploaded and compared with this workbook. Keep it, and make "
                          "further changes in Excel.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ReviewError("Say why the workbook is transferred again (a short note).")
    old = transfer.latest(case_id)
    st = input_state(case_id)
    wb = next((f for f in st.get("files", []) if f["include"] and f["kind"] == "input_workbook"), None)
    if not wb:
        raise ReviewError("No input workbook among the confirmed files.")
    raw = Path(wb["path"]).read_bytes()
    try:
        tr = transfer.start(case_id, wb["name"], raw, actor, carry_from=old)
    except transfer.TransferError as e:
        raise ReviewError(str(e)) from None
    store.audit(case_id, actor, "transfer_restarted", rationale=reason,
                details={"old_transfer": old["id"] if old else None, "new_transfer": tr["id"]})
    return tr


def has_inputs(case_id: str) -> bool:
    return bool(store.one("SELECT 1 FROM case_inputs WHERE case_id = ? LIMIT 1", (case_id,)))


def set_input_from_workbook(case_id: str, key: str, value: float, rationale: str, actor: str, details: dict) -> None:
    """Carry a final workbook value into the case. An input set only in the workbook (a market input) is filled
    for the first time; any other input is changed through adjust_input. Both are logged with the reason."""
    row = store.one("SELECT * FROM case_inputs WHERE case_id = ? AND key = ?", (case_id, key))
    if row and row["value"] is None:
        ensure_editable(get_case(case_id))
        ref = f"Workbook v{details.get('version')} (final), {details.get('cell')}"
        store.execute("UPDATE case_inputs SET value = ?, source_value = ?, source_ref = ? WHERE case_id = ? AND key = ?",
                      (float(value), float(value), ref, case_id, key))
        store.audit(case_id, actor, "workbook_applied", field=key, label=row["label"], old=None, new=float(value),
                    rationale=rationale, details={"unit": row["unit"], "first_set": True, **details})
        _touch(case_id)
        return
    adjust_input(case_id, key, value, rationale, actor, event="workbook_applied", details=details)


# ── market data (not about the deal; reference for the officer) ─────

def market_state(case_id: str) -> dict:
    return get_case(case_id)["extras"].get("market") or {}


def market_tables(case_id: str) -> dict[str, pd.DataFrame]:
    from valor import market
    return {k: v for k, v in pulled_tables(case_id).items() if k in market.TABLES}


def pull_market(case_id: str, actor: str) -> dict:
    """Pull market data for the borrower's sector. Rows the officer left out stay left out."""
    from valor import market
    case = get_case(case_id)
    ensure_editable(case)
    tables, label = market.pull(case["sector"])
    with store.conn() as c:
        for name, df in tables.items():
            c.execute("INSERT OR REPLACE INTO pulled_tables (case_id, name, data) VALUES (?,?,?)",
                      (case_id, name, df.to_json(orient="records")))
    rates = tables["rates"]
    as_of = str(rates["as_of"].max()) if not rates.empty else None
    old = market_state(case_id)
    st = {"pulled_at": store.now(), "pulled_by": actor, "source": label, "as_of": as_of, "sector": case["sector"],
          "excluded": old.get("excluded") or {}, "confirmed_at": None, "confirmed_by": None,
          "tables": market.provenance(case["sector"], tables)}
    _set_extras(case_id, "market", st)
    store.audit(case_id, actor, "market_data_pulled", label=label, details={
        "sector": case["sector"], "as_of": as_of, "rows": {k: len(v) for k, v in tables.items()}, "repull": bool(old)})
    return st


def set_market_row(case_id: str, table: str, row_id: str, include: bool, actor: str) -> bool:
    """Keep or leave out one peer (a company or a transaction). Returns False when nothing changed."""
    from valor import market
    if table not in market.PEER_TABLES:
        raise ReviewError("Only peers can be left out.")
    ensure_editable(get_case(case_id))
    st = market_state(case_id)
    if not st:
        raise ReviewError("Pull the market data first.")
    ex = {k: list(v) for k, v in (st.get("excluded") or {}).items()}
    cur = set(ex.get(table, []))
    if (row_id not in cur) == bool(include):
        return False
    (cur.discard if include else cur.add)(row_id)
    ex[table] = sorted(cur)
    _set_extras(case_id, "market", {**st, "excluded": ex, "confirmed_at": None, "confirmed_by": None})
    store.audit(case_id, actor, "market_peer_included" if include else "market_peer_left_out", label=row_id,
                details={"table": table, "left_out": len(cur)})
    return True


def confirm_market(case_id: str, actor: str) -> dict:
    """The officer checked the peers and figures; the transfer may now write them into the workbook. Pulling
    again or changing a peer clears the confirmation."""
    from valor import market
    case = get_case(case_id)
    ensure_editable(case)
    st = market_state(case_id)
    if not st:
        raise ReviewError("Pull the market data first.")
    sug = market.suggestions(case, market_tables(case_id), st.get("excluded") or {})
    st = {**st, "confirmed_at": store.now(), "confirmed_by": actor}
    _set_extras(case_id, "market", st)
    store.audit(case_id, actor, "market_data_confirmed", label=st.get("as_of"), details={
        "left_out": st.get("excluded"), "figures": {x["key"]: x["value"] for x in sug}})
    return st


# ── data pull (legacy) ───────────────────────────────────────────────
# The first version of Valor pulled the deal's own figures from the bank's tables as well. The Excel-first flow
# does not: facts about the deal come from the input file (init_case_inputs) and market data is reference only
# (pull_market). Kept for the engine tests and the earlier in-app pages.

def pull_data(case_id: str, actor: str) -> dict:
    case = get_case(case_id)
    ensure_editable(case)
    src = get_source()
    ctx = PullContext(src, case["deal_id"])
    t = template(case["workflow"])
    existing = {r["key"]: r for r in store.rows("SELECT * FROM case_inputs WHERE case_id = ?", (case_id,))}
    specs, ord_ = [], 0
    claims = []
    for g in t["input_groups"]:
        if g.get("dynamic") == "capital_structure":
            for row in ctx.capital.itertuples():
                claims.append({"claim_id": row.claim_id, "claim_class": row.claim_class, "priority": int(row.priority),
                               "bank_share": float(row.bank_share), "secured": bool(row.secured)})
                specs.append({"key": f"claim.{row.claim_id}", "label": f"P{int(row.priority)} · {row.claim_class}",
                              "unit": "musd", "group": g["id"], "used_by": ["waterfall"],
                              "resolved": (float(row.amount_musd), f"CAPITAL_STRUCTURE.amount_musd ({row.claim_id})")})
            continue
        for i in g.get("inputs", []):
            r = resolve(i["source"], ctx)
            specs.append({**i, "group": g["id"], "resolved": (r.value, r.ref)})

    changed = 0
    with store.conn() as c:
        for s in specs:
            ord_ += 1
            val, ref = s["resolved"]
            prev = existing.get(s["key"])
            if prev and prev["value"] != prev["source_value"]:
                value = prev["value"]           # keep the analyst's adjustment; only the source moves
            else:
                value = val
            if prev and prev["source_value"] != val:
                changed += 1
            c.execute("INSERT OR REPLACE INTO case_inputs (case_id, key, label, unit, grp, ord, value, source_value, "
                      "source_ref, used_by, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (case_id, s["key"], s["label"], s["unit"], s["group"], ord_, value, val, ref,
                       ",".join(s.get("used_by", [])), json.dumps({"note": s.get("note")})))
        for name, df in ctx.tables().items():
            c.execute("INSERT OR REPLACE INTO pulled_tables (case_id, name, data) VALUES (?,?,?)",
                      (case_id, name, df.to_json(orient="records")))
        extras = {**case["extras"], "first_line": {k: v for k, v in ctx.first_line.items()}}
        c.execute("UPDATE cases SET data_pulled_at = ?, data_source = ?, claims = ?, extras = ?, updated_at = ? WHERE id = ?",
                  (store.now(), src.label, json.dumps(claims), json.dumps(extras, default=str), store.now(), case_id))
    store.audit(case_id, actor, "data_pulled", details={
        "source": src.label, "inputs": len(specs), "repull": bool(existing), "source_values_changed": changed,
        "tables": list(ctx.tables().keys())})
    return {"inputs": len(specs), "changed": changed}


def pulled_tables(case_id: str) -> dict[str, pd.DataFrame]:
    out = {}
    for r in store.rows("SELECT name, data FROM pulled_tables WHERE case_id = ?", (case_id,)):
        out[r["name"]] = pd.DataFrame(json.loads(r["data"]))
    return out


# ── inputs ───────────────────────────────────────────────────────────

def get_inputs(case_id: str) -> list[dict]:
    return store.rows("SELECT * FROM case_inputs WHERE case_id = ? ORDER BY ord", (case_id,))


def input_values(case_id: str) -> dict[str, float]:
    return {r["key"]: r["value"] for r in get_inputs(case_id)}


def inputs_hash(values: dict) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]


def adjust_input(case_id: str, key: str, new_value: float, rationale: str, actor: str,
                 event: str = "input_adjusted", details: dict | None = None) -> None:
    case = get_case(case_id)
    ensure_editable(case)
    rationale = (rationale or "").strip()
    if len(rationale) < settings()["review"]["min_rationale_chars"]:
        raise ReviewError("A rationale is required for every input change (at least a short sentence).")
    row = store.one("SELECT * FROM case_inputs WHERE case_id = ? AND key = ?", (case_id, key))
    if not row:
        raise ReviewError(f"unknown input {key}")
    new_value = float(new_value)
    if row["value"] == new_value:
        raise ReviewError("The new value is the same as the current value.")
    store.execute("UPDATE case_inputs SET value = ? WHERE case_id = ? AND key = ?", (new_value, case_id, key))
    store.audit(case_id, actor, event, field=key, label=row["label"], old=row["value"], new=new_value,
                source=row["source_value"], rationale=rationale,
                details={"unit": row["unit"], "source_ref": row["source_ref"], **(details or {})})
    _touch(case_id)


def adjustments(case_id: str) -> list[dict]:
    """Net adjustments: every input whose value differs from source, with its latest rationale."""
    trail = [e for e in store.audit_trail(case_id) if e["event"] in ("input_adjusted", "recommendation_applied", "workbook_applied")]
    last = {}
    for e in trail:
        last[e["field"]] = e
    out = []
    for r in get_inputs(case_id):
        if r["value"] != r["source_value"]:
            e = last.get(r["key"], {})
            out.append({"key": r["key"], "label": r["label"], "unit": r["unit"], "source_value": r["source_value"],
                        "value": r["value"], "source_ref": r["source_ref"], "rationale": e.get("rationale"),
                        "actor": e.get("actor"), "ts": e.get("ts"), "via_agent": e.get("event") == "recommendation_applied"})
    return out


# ── valuation ────────────────────────────────────────────────────────

def run_valuation(case_id: str, actor: str) -> dict:
    case = get_case(case_id)
    if case["locked"]:
        raise ReviewError("This case is approved and locked.")
    ensure_editable(case)
    if not has_inputs(case_id):
        raise ReviewError("Write the output workbook first, so the case has its inputs.")
    t = template(case["workflow"])
    values = input_values(case_id)
    unset = [r["label"] for r in get_inputs(case_id) if r["value"] is None]
    if unset:
        raise ReviewError(f"{len(unset)} input(s) are set only in the valuation workbook ({', '.join(unset[:3])}"
                          f"{'…' if len(unset) > 3 else ''}). Mark a workbook version final first.")
    res = engine_run(t, values, case["claims"], settings()["review"]["first_line_variance_flag"],
                     extras=case["extras"], policy=settings()["policy"])
    hist = _history(case)
    chk = checks_mod.run(t, values, res, hist, settings()["policy"])
    versions = {m["method"]: m["version"] for m in res["methods"]}
    h = inputs_hash(values)
    rid = store.execute("INSERT INTO valuation_runs (case_id, ts, actor, inputs_hash, results, checks, engine_versions) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (case_id, store.now(), actor, h, json.dumps(res), json.dumps(chk), json.dumps(versions)))
    c = res["conclusion"]
    store.audit(case_id, actor, "valuation_run", details={
        "run_id": rid, "inputs_hash": h, "measure": c["measure"], "low": c["low"], "mid": c["mid"], "high": c["high"],
        "vs_first_line": c["vs_first_line"], "rag": c.get("rag"), "checks": len(chk), "engine": versions})
    _touch(case_id)
    explain_async(case_id)
    return latest_run(case_id)


def _history(case: dict) -> dict:
    """What the rule checks compare against: earlier years from the input file, peers and recovery benchmarks
    from the market data (as the officer kept them). The legacy data pull, if a case has one, is used as is."""
    from valor import market
    tables = pulled_tables(case["id"])
    if "financials" in tables:
        return checks_mod.history_from_tables(tables)
    h = market.history(tables, (case["extras"].get("market") or {}).get("excluded") or {})
    fh = case["extras"].get("history") or {}
    scale = 0.001                                     # the input file's units (USD thousands) to USD millions
    rev, ebitda = (fh.get("revenue") or {}).get("years") or [], (fh.get("ebitda") or {}).get("years") or []
    if len(rev) >= 3 and rev[-3]:
        h["revenue_cagr"] = (rev[-1] / rev[-3]) ** 0.5 - 1
    ltm_r, ltm_e = (fh.get("revenue") or {}).get("ltm"), (fh.get("ebitda") or {}).get("ltm")
    if ltm_r and ltm_e is not None:
        h["ltm_margin"] = ltm_e / ltm_r
        h["ltm_ebitda"] = ltm_e * scale
    if ebitda:
        h["avg3_ebitda"] = sum(ebitda[-3:]) / len(ebitda[-3:]) * scale
    return h


def latest_run(case_id: str) -> dict | None:
    r = store.one("SELECT * FROM valuation_runs WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case_id,))
    if r:
        for k in ("results", "checks", "engine_versions"):
            r[k] = json.loads(r[k]) if r[k] else None
    return r


def run_is_current(case_id: str) -> bool:
    r = latest_run(case_id)
    return bool(r) and r["inputs_hash"] == inputs_hash(input_values(case_id))


_explaining: set[int] = set()


def explanation_pending(run_id: int) -> bool:
    return run_id in _explaining


def explain_async(case_id: str, actor: str = "agent:auto") -> None:
    """Write the agent commentary for the latest run in the background (Claude takes 15-20 s)."""
    if not settings()["agent"].get("auto_explain", True):
        return
    run = latest_run(case_id)
    if not run or run.get("explanation") or run["id"] in _explaining:
        return
    _explaining.add(run["id"])

    def work():
        try:
            explain(case_id, actor, run_id=run["id"])
        except Exception:  # noqa: BLE001 - commentary is optional; failure leaves the regenerate link
            pass
        finally:
            _explaining.discard(run["id"])
    threading.Thread(target=work, daemon=False).start()


def explain(case_id: str, actor: str, run_id: int | None = None) -> str:
    from valor.agent import tasks
    case = get_case(case_id)
    run = latest_run(case_id)
    if run_id is not None:
        r = store.one("SELECT * FROM valuation_runs WHERE id = ?", (run_id,))
        if r:
            for k in ("results", "checks", "engine_versions"):
                r[k] = json.loads(r[k]) if r[k] else None
            run = r
    if not run:
        raise ReviewError("Run the valuation first.")
    text, meta = tasks.explain_results(case, run, get_inputs(case_id))
    store.execute("UPDATE valuation_runs SET explanation = ?, explanation_source = ? WHERE id = ?",
                  (text, meta["mode"], run["id"]))
    store.audit(case_id, actor, "agent_explained", details={"run_id": run["id"], **meta})
    return text


# ── recommendations ──────────────────────────────────────────────────

def recommendations(case_id: str) -> list[dict]:
    return store.rows("SELECT * FROM recommendations WHERE case_id = ? ORDER BY id DESC", (case_id,))


def generate_recommendations(case_id: str, actor: str) -> int:
    from valor.agent import tasks
    case = get_case(case_id)
    ensure_editable(case)
    run = latest_run(case_id)
    if not run:
        raise ReviewError("Run the valuation first: recommendations are made against a valuation run.")
    inputs = get_inputs(case_id)
    recs, meta = tasks.recommend(case, run, inputs)
    known = {i["key"]: i for i in inputs}
    n = 0
    for r in recs:
        field = r.get("field") if r.get("field") in known else None
        proposed = r.get("proposed_value") if field else None
        rid = store.execute(
            "INSERT INTO recommendations (case_id, run_id, ts, source, kind, field, title, rationale, severity, "
            "current_value, proposed_value) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, run["id"], store.now(), meta["mode"], "adjustment" if proposed is not None else "flag",
             field, r["title"], r["rationale"], r.get("severity", "medium"),
             known[field]["value"] if field else None, proposed))
        store.audit(case_id, f"agent:{meta['mode']}", "recommendation_made", field=field,
                    label=known[field]["label"] if field else None,
                    old=known[field]["value"] if field else None, new=proposed, rationale=r["rationale"],
                    details={"recommendation_id": rid, "title": r["title"], "severity": r.get("severity"),
                             "run_id": run["id"], "agent_run": meta.get("run_id")})
        n += 1
    store.audit(case_id, actor, "agent_recommendations_requested", details={"count": n, **meta})
    return n


def decide_recommendation(rec_id: int, decision: str, actor: str, value: float | None = None, note: str = "") -> None:
    rec = store.one("SELECT * FROM recommendations WHERE id = ?", (rec_id,))
    if not rec or rec["status"] != "open":
        raise ReviewError("This recommendation has already been decided.")
    case = get_case(rec["case_id"])
    ensure_editable(case)
    note = (note or "").strip()
    final = None
    if decision == "reject":
        if len(note) < settings()["review"]["min_rationale_chars"]:
            raise ReviewError("Say why you are rejecting the recommendation.")
    elif decision in ("accept", "edit") and rec["field"]:
        final = rec["proposed_value"] if decision == "accept" else value
        if final is None:
            raise ReviewError("Enter the value to apply.")
        if decision == "edit" and len(note) < settings()["review"]["min_rationale_chars"]:
            raise ReviewError("Say why you changed the agent's proposed value.")
        rationale = f"Agent recommendation #{rec_id} {'accepted' if decision == 'accept' else 'edited'}: {rec['title']}."
        if note:
            rationale += f" {note}"
        cur = store.one("SELECT value FROM case_inputs WHERE case_id = ? AND key = ?", (rec["case_id"], rec["field"]))
        if cur and cur["value"] != float(final):
            adjust_input(rec["case_id"], rec["field"], float(final), rationale, actor, event="recommendation_applied",
                         details={"recommendation_id": rec_id, "agent_proposed": rec["proposed_value"]})
    status = {"accept": "accepted", "edit": "edited", "reject": "rejected"}[decision]
    store.execute("UPDATE recommendations SET status = ?, decided_by = ?, decided_at = ?, final_value = ?, "
                  "decision_note = ? WHERE id = ?", (status, actor, store.now(), final, note, rec_id))
    store.audit(rec["case_id"], actor, f"recommendation_{status}", field=rec["field"], old=rec["current_value"],
                new=final, rationale=note or None,
                details={"recommendation_id": rec_id, "title": rec["title"], "agent_proposed": rec["proposed_value"]})


# ── opinion ──────────────────────────────────────────────────────────

def suggested_verdict(case_id: str) -> str | None:
    from valor.engine.review import suggested_verdict as sv
    run = latest_run(case_id)
    if not run:
        return None
    r = run["results"]
    highs = sum(1 for c in run["checks"] or [] if c["severity"] == "high")
    return sv(r["conclusion"].get("rag", "grey"), r.get("policy_tests") or [], highs)


def set_opinion(case_id: str, actor: str, verdict: str, rationale: str, conditions: list[str] | None = None,
                risks: list[dict] | None = None, questions: list[str] | None = None, source: str = "analyst") -> dict:
    from valor.engine.review import VERDICTS
    case = get_case(case_id)
    ensure_editable(case)
    run = latest_run(case_id)
    if not run:
        raise ReviewError("Run the valuation before forming an opinion.")
    if verdict not in VERDICTS:
        raise ReviewError("Choose a verdict.")
    if len((rationale or "").strip()) < settings()["review"]["min_rationale_chars"]:
        raise ReviewError("Give the reason for your opinion.")
    if verdict != "concur" and not [c for c in (conditions or []) if c.strip()] and verdict == "concur_with_exceptions":
        raise ReviewError("List the exceptions or conditions behind 'Concur with exceptions'.")
    prev = case["opinion"]
    op = {"verdict": verdict, "verdict_label": VERDICTS[verdict], "rationale": rationale.strip(),
          "conditions": [c.strip() for c in (conditions or []) if c.strip()],
          "risks": risks if risks is not None else (prev or {}).get("risks", []),
          "questions": questions if questions is not None else (prev or {}).get("questions", []),
          "suggested": suggested_verdict(case_id), "run_id": run["id"], "by": actor, "ts": store.now(), "source": source}
    store.execute("UPDATE cases SET opinion = ?, updated_at = ? WHERE id = ?", (json.dumps(op), store.now(), case_id))
    store.audit(case_id, actor, "opinion_set", old=(prev or {}).get("verdict_label"), new=op["verdict_label"],
                rationale=op["rationale"], details={"run_id": run["id"], "conditions": op["conditions"],
                                                    "suggested": op["suggested"]})
    return op


def draft_opinion(case_id: str, actor: str) -> dict:
    """Agent drafts risks, mitigants and questions for the first line; the analyst decides the verdict."""
    from valor.agent import tasks
    case = get_case(case_id)
    ensure_editable(case)
    run = latest_run(case_id)
    if not run:
        raise ReviewError("Run the valuation first.")
    data, meta = tasks.draft_opinion(case, run, get_inputs(case_id), suggested_verdict(case_id))
    draft = {**data, "source": meta["mode"], "run_id": run["id"], "unverified": meta.get("unverified_numbers", [])}
    extras = {**case["extras"], "opinion_draft": draft}
    store.execute("UPDATE cases SET extras = ? WHERE id = ?", (json.dumps(extras, default=str), case_id))
    store.audit(case_id, actor, "agent_opinion_drafted", details={"run_id": run["id"], "verdict": data["verdict"], **meta})
    return draft


# ── what-if and reviewer challenges ──────────────────────────────────

def _summary(t: dict, res: dict, values: dict, checks_high: int = 0) -> dict:
    from valor.engine.review import suggested_verdict as sv
    c = res["conclusion"]
    out = {"measure": c["measure"], "low": c["low"], "mid": c["mid"], "high": c["high"], "vs_first_line": c.get("vs_first_line"),
           "rag": c.get("rag"), "ebitda": values.get("ebitda_ltm")}
    if c["measure"] == "enterprise_value":
        out.update(ltv=c.get("ltv_mid"), coverage=c.get("coverage_mid"),
                   downside=(res.get("downside") or {}).get("mid"), downside_ltv=(res.get("downside") or {}).get("ltv_mid"))
    else:
        rv = res.get("reserve") or {}
        out.update(recovery_pct=c.get("recovery_pct_mid"), reserve=rv.get("reserve_mid"))
    out["policy_fail"] = [x["label"] for x in res.get("policy_tests") or [] if not x["pass"]]
    out["suggested_verdict"] = sv(c.get("rag", "grey"), res.get("policy_tests") or [], checks_high)
    return out


def what_if(case_id: str, overrides: dict[str, float]) -> dict:
    """Re-run the engine with some inputs overridden. Nothing is saved: the case of record is untouched."""
    case = get_case(case_id)
    if not case["data_pulled_at"]:
        raise ReviewError("No data pulled yet.")
    t = template(case["workflow"])
    values = input_values(case_id)
    unknown = [k for k in overrides if k not in values]
    if unknown:
        raise ReviewError(f"Unknown input(s): {', '.join(unknown)}")
    cfg = settings()
    base = engine_run(t, values, case["claims"], cfg["review"]["first_line_variance_flag"], extras=case["extras"], policy=cfg["policy"])
    alt = engine_run(t, {**values, **overrides}, case["claims"], cfg["review"]["first_line_variance_flag"],
                     extras=case["extras"], policy=cfg["policy"])
    return {"base": _summary(t, base, values), "what_if": _summary(t, alt, {**values, **overrides}), "overrides": overrides}


def challenges(case_id: str) -> list[dict]:
    rows = store.rows("SELECT * FROM challenges WHERE case_id = ? ORDER BY id", (case_id,))
    for r in rows:
        r["impact"] = json.loads(r["impact"]) if r["impact"] else {}
    return rows


def send_back_with_challenges(case_id: str, actor: str, overrides: dict[str, float], comment: str) -> int:
    """The checker challenges specific assumptions: each becomes an item the maker must accept or answer."""
    case = get_case(case_id)
    _check_reviewer(case, actor)
    if not overrides:
        raise ReviewError("Add at least one assumption to challenge.")
    if len((comment or "").strip()) < settings()["review"]["min_rationale_chars"]:
        raise ReviewError("Explain the challenge for the analyst.")
    rows = {r["key"]: r for r in get_inputs(case_id)}
    run = latest_run(case_id)
    combined = what_if(case_id, overrides)
    for key, val in overrides.items():
        single = what_if(case_id, {key: val})
        cid = store.execute(
            "INSERT INTO challenges (case_id, ts, raised_by, run_id, field, label, unit, analyst_value, proposed_value, comment, impact) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, store.now(), actor, run["id"] if run else None, key, rows[key]["label"], rows[key]["unit"], rows[key]["value"],
             float(val), comment.strip(), json.dumps({"base": single["base"], "what_if": single["what_if"]})))
        store.audit(case_id, actor, "challenge_raised", field=key, label=rows[key]["label"], old=rows[key]["value"], new=val,
                    source=rows[key]["source_value"], rationale=comment.strip(),
                    details={"challenge_id": cid, "unit": rows[key]["unit"], "mid_before": single["base"]["mid"],
                             "mid_after": single["what_if"]["mid"]})
    b, w = combined["base"], combined["what_if"]
    summary = (f"{len(overrides)} assumption challenge(s). Combined effect: {b['mid']:,.1f} → {w['mid']:,.1f}. {comment.strip()}")
    send_back(case_id, actor, summary)
    return len(overrides)


def resolve_challenge(challenge_id: int, decision: str, actor: str, response: str = "") -> None:
    ch = store.one("SELECT * FROM challenges WHERE id = ?", (challenge_id,))
    if not ch or ch["status"] != "open":
        raise ReviewError("This challenge has already been resolved.")
    case = get_case(ch["case_id"])
    ensure_editable(case)
    response = (response or "").strip()
    if decision == "decline" and len(response) < settings()["review"]["min_rationale_chars"]:
        raise ReviewError("Explain why you are keeping your value; the reviewer will read it.")
    if decision == "accept":
        cur = store.one("SELECT value FROM case_inputs WHERE case_id = ? AND key = ?", (ch["case_id"], ch["field"]))
        if cur and cur["value"] != ch["proposed_value"]:
            adjust_input(ch["case_id"], ch["field"], ch["proposed_value"],
                         f"Reviewer challenge #{challenge_id} accepted: {ch['comment']}" + (f" {response}" if response else ""),
                         actor, event="challenge_applied", details={"challenge_id": challenge_id, "raised_by": ch["raised_by"]})
    status = "accepted" if decision == "accept" else "declined"
    store.execute("UPDATE challenges SET status = ?, response = ?, resolved_by = ?, resolved_at = ? WHERE id = ?",
                  (status, response, actor, store.now(), challenge_id))
    store.audit(ch["case_id"], actor, f"challenge_{status}", field=ch["field"], label=ch["label"], old=ch["analyst_value"],
                new=ch["proposed_value"], rationale=response or None, details={"challenge_id": challenge_id, "unit": ch["unit"]})


# ── maker-checker ────────────────────────────────────────────────────

def reviews(case_id: str) -> list[dict]:
    return store.rows("SELECT * FROM reviews WHERE case_id = ? ORDER BY id", (case_id,))


def submit(case_id: str, actor: str, comment: str) -> None:
    case = get_case(case_id)
    ensure_editable(case)
    if not latest_run(case_id):
        raise ReviewError("Run the valuation before submitting.")
    if not run_is_current(case_id):
        raise ReviewError("Inputs changed since the last valuation run. Re-run the valuation before submitting.")
    open_recs = [r for r in recommendations(case_id) if r["status"] == "open"]
    if open_recs:
        raise ReviewError(f"Decide the {len(open_recs)} open agent recommendation(s) before submitting.")
    open_ch = [c for c in challenges(case_id) if c["status"] == "open"]
    if open_ch:
        raise ReviewError(f"Answer the {len(open_ch)} open reviewer challenge(s) before resubmitting.")
    from valor import prelim, versions
    if versions.list_versions(case_id):            # Excel-first flow: a final version and confirmed findings
        if not versions.final(case_id):
            raise ReviewError("Mark a workbook version final before submitting.")
        if prelim.is_stale(case):
            raise ReviewError("The final version changed after the findings were drafted. Redraft them.")
        if not prelim.confirmed(case):
            raise ReviewError("Record at least one stakeholder confirmation of the preliminary findings before submitting.")
    op = case["opinion"]
    if not op:
        raise ReviewError("Record your opinion (Concur / Concur with exceptions / Do not concur) before submitting.")
    if op["run_id"] != latest_run(case_id)["id"]:
        raise ReviewError("The valuation was re-run after your opinion. Confirm the opinion against the latest run.")
    store.execute("UPDATE cases SET status = 'submitted', submitted_by = ?, updated_at = ? WHERE id = ?",
                  (actor, store.now(), case_id))
    store.execute("INSERT INTO reviews (case_id, ts, actor, action, comment) VALUES (?,?,?,?,?)",
                  (case_id, store.now(), actor, "submit", comment))
    run = latest_run(case_id)
    store.audit(case_id, actor, "submitted", rationale=comment or None,
                details={"run_id": run["id"], "inputs_hash": run["inputs_hash"]})


def _check_reviewer(case: dict, actor: str) -> None:
    if user(actor)["role"] not in ("reviewer", "admin"):
        raise ReviewError("Only a reviewer can approve or send back a case.")
    if case["status"] != "submitted":
        raise ReviewError("The case has not been submitted for review.")
    if actor == case["submitted_by"] and not settings()["review"]["allow_self_approval"]:
        raise ReviewError("Maker-checker: you submitted this case, so someone else must review it.")


def send_back(case_id: str, actor: str, comment: str) -> None:
    case = get_case(case_id)
    _check_reviewer(case, actor)
    if len((comment or "").strip()) < settings()["review"]["min_rationale_chars"]:
        raise ReviewError("Add a comment telling the analyst what to change.")
    store.execute("UPDATE cases SET status = 'returned', updated_at = ? WHERE id = ?", (store.now(), case_id))
    store.execute("INSERT INTO reviews (case_id, ts, actor, action, comment) VALUES (?,?,?,?,?)",
                  (case_id, store.now(), actor, "send_back", comment))
    store.audit(case_id, actor, "sent_back", rationale=comment)


def approve(case_id: str, actor: str, comment: str) -> None:
    case = get_case(case_id)
    _check_reviewer(case, actor)
    run = latest_run(case_id)
    store.execute("UPDATE cases SET status = 'approved', approved_by = ?, locked = 1, updated_at = ? WHERE id = ?",
                  (actor, store.now(), case_id))
    store.execute("INSERT INTO reviews (case_id, ts, actor, action, comment) VALUES (?,?,?,?,?)",
                  (case_id, store.now(), actor, "approve", comment))
    store.audit(case_id, actor, "approved", rationale=comment or None,
                details={"run_id": run["id"] if run else None, "inputs_hash": run["inputs_hash"] if run else None})
    store.audit(case_id, actor, "locked", details={"reason": "approved"})
    if case["extras"].get("request_id"):
        try:
            sync_requests(actor)
        except ReviewError as e:                  # the tracker may be open in Excel; the queue offers a sync later
            store.audit(case_id, actor, "request_sync_pending", rationale=str(e),
                        details={"request_id": case["extras"]["request_id"]})


# ── valuation requests (tracker workbook) ───────────────────────────
# The request tracker is an Excel workbook in a synced Drive folder (valor/tracker.py). Each change is written to
# its Audit log tab and to the hash-chained audit log here, keyed by the request id.

REQUEST_REQUIRED = {"company": "Company", "requester_name": "Requester", "deal_size_musd": "Deal size",
                    "risk_rating": "Risk rating", "due_date": "Requested date"}


def _rerr(e: Exception) -> ReviewError:
    return ReviewError(str(e))


def requests_view() -> dict:
    """Every request with priority, risk and projected finish computed for today, plus the setup tabs."""
    from valor import tracker
    book = tracker.refresh(tracker.load())
    return book


def get_request(request_id: str) -> dict:
    from valor import tracker
    book = requests_view()
    try:
        q = tracker.find(book, request_id)
    except tracker.TrackerError as e:
        raise _rerr(e) from None
    return {"request": q, "history": [e for e in book["audit"] if e.get("request_id") == request_id], "book": book}


def preview_scope(size_musd, rating) -> dict:
    from valor import tracker
    return tracker.classify(size_musd, rating, tracker.load()["mapping"], tracker.today())


def create_request(data: dict, actor: str) -> str:
    from valor import tracker
    missing = [label for k, label in REQUEST_REQUIRED.items() if data.get(k) in (None, "")]
    if missing:
        raise ReviewError("Missing: " + ", ".join(missing) + ".")
    try:
        size, rating = float(data["deal_size_musd"]), float(data["risk_rating"])
    except (TypeError, ValueError):
        raise ReviewError("Deal size and risk rating must be numbers.") from None
    if data.get("deal_id"):
        get_source().deal(data["deal_id"])                      # must exist in the pipeline
    try:
        with tracker.edit() as book:
            rid = tracker.new_id(book["requests"])
            c = tracker.classify(size, rating, book["mapping"], tracker.today())
            ts = tracker.stamp()
            q = {"request_id": rid, "received_date": data.get("received_date") or tracker.today(),
                 "company": data["company"].strip(), "deal_id": data.get("deal_id") or "",
                 "requester_name": data["requester_name"].strip(), "requester_email": (data.get("requester_email") or "").strip(),
                 "deal_size_musd": size, "risk_rating": rating, "due_date": str(data["due_date"])[:10],
                 "email_link": (data.get("email_link") or "").strip(), "notes": (data.get("notes") or "").strip(),
                 "proposed_in_scope": ("TRUE" if c["in_scope"] else "FALSE") if c["ok"] else "",
                 "proposed_level": c.get("level") or "", "rule_id": c.get("rule_id", ""), "rule_version": c.get("rule_version", ""),
                 "status": "pending_signoff", "status_since": tracker.today(), "created_by": actor, "updated_at": ts}
            book["requests"].append(q)
            tracker.log(book, rid, actor, "created", reason=c.get("reason", ""))
            tracker.log(book, rid, actor, "status_change", "status", "", "pending_signoff")
    except tracker.TrackerError as e:
        raise _rerr(e) from None
    store.audit(rid, actor, "request_created", details={"company": q["company"], "deal_id": q["deal_id"] or None,
                                                       "proposed_in_scope": q["proposed_in_scope"],
                                                       "proposed_level": q["proposed_level"], "rule_id": q["rule_id"]})
    return rid


def _set_status(book: dict, q: dict, to: str, actor: str, reason: str = "") -> None:
    from valor import tracker
    frm = q["status"]
    q.update(status=to, status_since=tracker.today(), updated_at=tracker.stamp())
    tracker.log(book, q["request_id"], actor, "status_change", "status", frm, to, reason)
    store.audit(q["request_id"], actor, "request_status", field="status", old=frm, new=to, rationale=reason or None)


def sign_off(request_id: str, actor: str, decision: str, reason: str = "", level=None, owner: str | None = None) -> dict:
    """Team lead decision on a request awaiting sign-off: approve (in scope, at a level, with an owner), ask the
    requester to clarify, or reject. Overriding the proposed level, or rejecting, needs a reason."""
    from valor import tracker
    min_chars = settings()["review"]["min_rationale_chars"]
    try:
        with tracker.edit() as book:
            if not tracker.is_lead(actor, book["reviewers"]):
                raise ReviewError("Only a team lead (Reviewers tab) can sign off a request.")
            q = tracker.find(book, request_id)
            to = tracker.next_status(q["status"], decision)
            if not to:
                raise ReviewError(f"A request that is {tracker.status_of(q['status'])['label'].lower()} cannot be {decision}d.")
            reason = (reason or "").strip()
            if decision in ("reject", "ask") and len(reason) < min_chars:
                raise ReviewError("Add a reason." if decision == "reject" else "Say what the requester needs to confirm.")
            out = {"status": to}
            if decision == "approve":
                lvl = int(level or q.get("proposed_level") or 0)
                if lvl not in (1, 2, 3):
                    raise ReviewError("Choose a level (1, 2 or 3).")
                proposed = tracker._num(q.get("proposed_level"))
                if (not tracker.truthy(q.get("proposed_in_scope")) or proposed != lvl) and len(reason) < min_chars:
                    raise ReviewError("This differs from the grid's proposal. Add a reason.")
                pick = next((r for r in book["reviewers"] if r["user_id"] == owner), None) if owner else \
                    tracker.pick_owner(lvl, book["reviewers"], book["requests"])
                if not pick:
                    raise ReviewError(f"No active reviewer takes level {lvl} work. Update the Reviewers tab.")
                for f, v in (("in_scope", "TRUE"), ("level", lvl), ("owner", pick["user_id"])):
                    if str(q.get(f, "")) != str(v):
                        tracker.log(book, request_id, actor, "field_change", f, q.get(f, ""), v, reason)
                    q[f] = v
                q.update(signed_off_by=actor, signed_off_at=tracker.stamp(), decision_reason=reason)
                out.update(level=lvl, owner=pick["user_id"])
            elif decision == "reject":
                q.update(in_scope="FALSE", signed_off_by=actor, signed_off_at=tracker.stamp(), decision_reason=reason)
            _set_status(book, q, to, actor, reason)
            if decision == "approve":
                store.audit(request_id, actor, "request_signed_off", rationale=reason or None,
                            details={"level": out["level"], "owner": out["owner"],
                                     "proposed_level": q.get("proposed_level"), "rule_id": q.get("rule_id")})
    except tracker.TrackerError as e:
        raise _rerr(e) from None
    return out


def clarification_link(request_id: str, reason: str = "") -> str:
    """A Gmail compose link to ask the requester to confirm details. Valor never sends email."""
    from valor import share, tracker
    q = get_request(request_id)["request"]
    t = tracker.cfg()
    vars_ = {"request_id": request_id, "requester_name": q.get("requester_name") or "there", "company": q.get("company"),
             "deal_size": f"USD {q.get('deal_size_musd')}m", "risk_rating": q.get("risk_rating"),
             "due_date": q.get("due_date"), "reason": reason or ""}
    fill = lambda s: s.format(**{k: ("" if v in (None, "") else v) for k, v in vars_.items()})  # noqa: E731
    to = [q["requester_email"]] if q.get("requester_email") else []
    return share.gmail_compose_url(to, [], fill(t.get("clarification_subject", "")), fill(t.get("clarification_body", "")))


def record_reply(request_id: str, actor: str, note: str) -> None:
    """The requester answered (by email); note what they said. Sign-off then confirms or overrides."""
    from valor import tracker
    if len((note or "").strip()) < settings()["review"]["min_rationale_chars"]:
        raise ReviewError("Note what the requester said.")
    try:
        with tracker.edit() as book:
            q = tracker.find(book, request_id)
            if not tracker.next_status(q["status"], "reply"):
                raise ReviewError("This request is not waiting for the requester.")
            q["notes"] = (str(q.get("notes") or "") + f"\n[{tracker.today()} reply] {note.strip()}").strip()
            _set_status(book, q, "reply_received", actor, note.strip())
    except tracker.TrackerError as e:
        raise _rerr(e) from None


def _set_case_request(case_id: str, request_id: str | None) -> None:
    case = get_case(case_id)
    extras = {**case["extras"], "request_id": request_id}
    store.execute("UPDATE cases SET extras = ? WHERE id = ?", (json.dumps(extras, default=str), case_id))


def start_case(request_id: str, actor: str, deal_id: str | None = None, workflow: str | None = None,
               case_id: str | None = None) -> str:
    """Start the valuation for an assigned request: create a case for its deal, or link an existing case.
    The request moves to In valuation and the case records the request id."""
    from valor import tracker
    from valor.workflow import suggest_workflow
    try:
        with tracker.edit() as book:
            q = tracker.find(book, request_id)
            if q["status"] != "assigned":
                raise ReviewError("Only an assigned request can start a case.")
            if actor != q.get("owner") and not tracker.is_lead(actor, book["reviewers"]):
                raise ReviewError("Only the request owner or a team lead can start the case.")
            if case_id:
                case = get_case(case_id)
                if case["extras"].get("request_id") not in (None, request_id):
                    raise ReviewError(f"Case {case_id} is already linked to {case['extras']['request_id']}.")
                cid, event = case_id, "request_linked"
            else:
                deal_id = deal_id or q.get("deal_id")
                if not deal_id:
                    raise ReviewError("Choose the deal from the pipeline to create the case.")
                deal = get_source().deal(deal_id)
                # the owner is the case's analyst (maker), even when a team lead starts it
                cid = create_case(deal_id, workflow or suggest_workflow(deal["risk_status"]), q.get("owner") or actor)
                event = "request_case_created"
            if deal_id and not q.get("deal_id"):
                q["deal_id"] = deal_id
            q["valor_case_id"] = cid
            tracker.log(book, request_id, actor, "case_linked", "valor_case_id", "", cid)
            _set_status(book, q, "in_valuation", actor)
            _set_case_request(cid, request_id)
            store.audit(cid, actor, "request_linked", details={"request_id": request_id})
            store.audit(request_id, actor, event, details={"case_id": cid})
    except tracker.TrackerError as e:
        raise _rerr(e) from None
    return cid


def sync_requests(actor: str = "system:sync") -> list[str]:
    """Mark a request Delivered once its linked case is approved. Runs after each approval and from the queue."""
    from valor import tracker
    book = tracker.load()
    due = [q for q in book["requests"] if q.get("status") == "in_valuation" and q.get("valor_case_id")
           and store.one("SELECT 1 FROM cases WHERE id = ? AND status = 'approved'", (q["valor_case_id"],))]
    if not due:
        return []
    done = []
    try:
        with tracker.edit() as book:
            for q in book["requests"]:
                if q["request_id"] in {d["request_id"] for d in due} and q["status"] == "in_valuation":
                    _set_status(book, q, "delivered", actor, f"Case {q['valor_case_id']} approved.")
                    done.append(q["request_id"])
    except tracker.TrackerError as e:
        raise _rerr(e) from None
    return done


def close_request(request_id: str, actor: str, note: str = "") -> None:
    from valor import tracker
    try:
        with tracker.edit() as book:
            q = tracker.find(book, request_id)
            if not tracker.next_status(q["status"], "close"):
                raise ReviewError("Only a delivered request can be closed.")
            if actor != q.get("owner") and not tracker.is_lead(actor, book["reviewers"]):
                raise ReviewError("Only the request owner or a team lead can close it.")
            _set_status(book, q, "closed", actor, note)
    except tracker.TrackerError as e:
        raise _rerr(e) from None


def merge_tracker_conflicts(actor: str) -> dict:
    """Merge every conflicting copy Google Drive left next to the tracker, then move the copies aside."""
    from valor import tracker
    copies = tracker.conflict_copies()
    if not copies:
        return {"copies": [], "added": [], "renumbered": {}, "updated": [], "kept": []}
    total = {"copies": [f.name for f in copies], "added": [], "renumbered": {}, "updated": [], "kept": []}
    try:
        with tracker.edit(allow_conflicts=True) as book:
            for f in copies:
                rep = tracker.merge_books(book, tracker.read_copy(f))
                for k in ("added", "updated", "kept"):
                    total[k] += rep[k]
                total["renumbered"].update(rep["renumbered"])
                tracker.log(book, "", actor, "merged_copy", "file", f.name, "",
                            f"added {len(rep['added'])}, renumbered {len(rep['renumbered'])}, "
                            f"updated {len(rep['updated'])}, kept {len(rep['kept'])}")
    except tracker.TrackerError as e:
        raise _rerr(e) from None
    for f in copies:
        tracker.set_aside(f)
    reqs = {q["request_id"]: q for q in tracker.load()["requests"]}
    for old, new in total["renumbered"].items():          # a case on this laptop linked to a renumbered request
        cid = reqs.get(new, {}).get("valor_case_id")
        if (cid and cid != reqs.get(old, {}).get("valor_case_id") and store.one("SELECT 1 FROM cases WHERE id = ?", (cid,))
                and get_case(cid)["extras"].get("request_id") == old):
            _set_case_request(cid, new)
    store.audit("tracker", actor, "tracker_conflict_merged", details=total)
    return total


# ── shared case folder ──────────────────────────────────────────────

def case_versions(case_id: str) -> list[dict]:
    from valor import casefiles
    return casefiles.versions(case_id)


def resolve_case_conflict(case_id: str, keep: str, actor: str) -> None:
    """Keep one version of a case that changed on two laptops. The other versions go to the case's history folder;
    audit entries from all of them are kept."""
    from valor import casefiles
    if not casefiles.conflict(case_id):
        raise ReviewError("This case has no conflicting versions.")
    try:
        casefiles.resolve(case_id, keep, actor)
    except casefiles.CaseConflict as e:
        raise ReviewError(str(e)) from None


# ── Excel-first flow: inputs, extraction, versions, preliminary findings ──

def _set_extras(case_id: str, key: str, value) -> None:
    case = get_case(case_id)
    extras = {**case["extras"], key: value}
    store.execute("UPDATE cases SET extras = ?, updated_at = ? WHERE id = ?",
                  (json.dumps(extras, default=str), store.now(), case_id))


def input_state(case_id: str) -> dict:
    return get_case(case_id)["extras"].get("inputs") or {"folder": None, "files": [], "confirmed_at": None}


def set_input_folder(case_id: str, folder: str, actor: str) -> dict:
    """Point the case at the deal's folder (in the team's synced Google Drive) and scan it."""
    from pathlib import Path
    case = get_case(case_id)
    ensure_editable(case)
    p = Path(os.path.expanduser((folder or "").strip()))
    if not str(folder or "").strip() or not p.is_dir():
        raise ReviewError("That folder was not found on this computer. Check the path, and that Drive has synced it.")
    st = input_state(case_id)
    _set_extras(case_id, "inputs", {**st, "folder": str(p.resolve())})
    store.audit(case_id, actor, "inputs_folder_set", label=str(p.resolve()))
    return scan_inputs(case_id, actor)


def add_input_file(case_id: str, filename: str, raw: bytes, actor: str) -> dict:
    """Add one file by upload; it is kept in the case's inputs/ folder."""
    import re as _re
    from pathlib import Path

    from valor import inputs
    ensure_editable(get_case(case_id))
    safe = _re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(filename).name)[:120] or "file"
    (inputs.uploads_dir(case_id) / safe).write_bytes(raw)
    store.audit(case_id, actor, "input_uploaded", label=safe)
    return scan_inputs(case_id, actor)


def scan_inputs(case_id: str, actor: str) -> dict:
    """Recognize every file in the folder and the uploads. Corrections a person made are kept."""
    import hashlib as _h
    from pathlib import Path

    from valor import inputs
    case = get_case(case_id)
    st = input_state(case_id)
    before = {f["id"]: f for f in st.get("files", [])}
    found = []
    if st.get("folder"):
        found += [("folder", p) for p in inputs.files_in(Path(st["folder"]))]
    found += [("upload", p) for p in inputs.files_in(inputs.uploads_dir(case_id), depth=1)]
    files = []
    for source, p in found:
        fid = _h.sha1(f"{source}:{p}".encode()).hexdigest()[:10]
        stat = p.stat()
        old = before.get(fid)
        if old and old.get("mtime") == stat.st_mtime and old.get("size") == stat.st_size and "warn" in old:
            files.append(old)
            continue
        c = inputs.classify(p)
        f = {"id": fid, "name": p.name, "path": str(p), "source": source, "size": stat.st_size, "mtime": stat.st_mtime,
             "kind": c["kind"], "detail": c["detail"], "how": c["how"], "warn": c.get("warn"), "note": c.get("note"),
             "include": c["kind"] != "unsupported" and not c.get("warn"), "kind_by": None, "new": bool(st.get("confirmed_at"))}
        if old and old.get("kind_by"):                      # keep a person's correction
            f.update(kind=old["kind"], kind_by=old["kind_by"], include=old["include"])
        files.append(f)
    order = list(inputs.KINDS)
    files.sort(key=lambda f: (order.index(f["kind"]) if f["kind"] in order else 99, f["name"]))
    st = {**st, "files": files, "scanned_at": store.now()}
    _set_extras(case_id, "inputs", st)
    store.audit(case_id, actor, "inputs_scanned", details={"files": len(files),
                "kinds": {k: sum(1 for f in files if f["kind"] == k) for k in {f["kind"] for f in files}}})
    return st


def set_input_file(case_id: str, file_id: str, actor: str, kind: str | None = None, include: bool | None = None) -> bool:
    """Correct a file's type or leave it out. Returns False when nothing changed."""
    from valor import inputs
    ensure_editable(get_case(case_id))
    st = input_state(case_id)
    f = next((f for f in st["files"] if f["id"] == file_id), None)
    if not f:
        raise ReviewError("That file is no longer in the list. Rescan.")
    if (kind is None or kind == f["kind"]) and (include is None or bool(include) == f["include"]):
        return False
    if kind is not None:
        if kind not in inputs.KINDS:
            raise ReviewError("Unknown file type.")
        store.audit(case_id, actor, "input_type_set", label=f["name"], old=f["kind"], new=kind)
        f.update(kind=kind, kind_by=actor, include=kind != "unsupported")
    if include is not None:
        f["include"] = bool(include)
        store.audit(case_id, actor, "input_included" if include else "input_excluded", label=f["name"])
    _set_extras(case_id, "inputs", st)
    return True


def confirm_inputs(case_id: str, actor: str) -> dict:
    """The person confirms these are all the files for the case. A file Valor cannot read must be fixed or left out."""
    from pathlib import Path
    ensure_editable(get_case(case_id))
    st = input_state(case_id)
    used = [f for f in st["files"] if f["include"]]
    if not used:
        raise ReviewError("Add files first: point at the deal's folder or upload them.")
    blocked = [f for f in used if f.get("warn")]
    if blocked:
        raise ReviewError("Fix or leave out: " + "; ".join(f"{f['name']}: {f['warn']}" for f in blocked))
    if not any(f["kind"] == "input_workbook" for f in used):
        sheets = [f["name"] for f in st["files"] if Path(f["name"]).suffix.lower() in (".gsheet", ".xls", ".xlsb")]
        raise ReviewError("No input workbook among the files. Add the underwriter's workbook, or set a file's type."
                          + (f" {', '.join(sheets)} must be saved as .xlsx or .xlsm first." if sheets else ""))
    for f in st["files"]:
        f["new"] = False
    st = {**st, "confirmed_at": store.now(), "confirmed_by": actor}
    _set_extras(case_id, "inputs", st)
    store.audit(case_id, actor, "inputs_confirmed", details={"files": [f"{f['name']} ({f['kind']})" for f in used]})
    return st


def run_extraction(case_id: str, actor: str, use_agent: bool = True) -> dict:
    """Read the case's own files: the input workbook by its cell map (figures, facility, first-line valuation,
    capital structure) and the documents into the deal profile, every point checked against its quote. Nothing is
    pulled from the bank's tables here; market data is on its own tab."""
    from pathlib import Path

    from valor import inputs, profile, transfer
    case = get_case(case_id)
    ensure_editable(case)
    st = input_state(case_id)
    if not st.get("confirmed_at"):
        raise ReviewError("Confirm the input files first.")
    used = [f for f in st["files"] if f["include"]]
    have = {d["sha256"] for d in profile.documents(case_id)}
    added = 0
    import hashlib as _h
    for f in used:
        if f["kind"] not in inputs.DOC_KINDS or Path(f["path"]).suffix.lower() not in inputs.DOC_EXT:
            continue
        raw = Path(f["path"]).read_bytes()
        if _h.sha256(raw).hexdigest() in have:
            continue
        profile.add_document(case_id, f["name"], raw, actor)
        added += 1
    prof = profile.build(case_id, actor, use_agent=use_agent) if (added or not profile.current(case_id)) and \
        profile.documents(case_id) else profile.current(case_id)
    tr = None
    wb = next((f for f in used if f["kind"] == "input_workbook"), None)
    if wb:
        raw = Path(wb["path"]).read_bytes()
        last = transfer.latest(case_id)
        if not last or last["sha256"] != _h.sha256(raw).hexdigest():
            try:
                tr = transfer.start(case_id, wb["name"], raw, actor, use_agent=use_agent)
            except transfer.TransferError as e:
                raise ReviewError(str(e)) from None
        else:
            tr = last
    store.audit(case_id, actor, "extraction_run", details={"documents_added": added,
                "profile": bool(prof), "input_workbook": wb["name"] if wb else None,
                "transfer_status": tr["status"] if tr else None})
    return {"profile": prof, "transfer": tr}


def upload_version(case_id: str, filename: str, raw: bytes, kind: str, note: str, actor: str) -> dict:
    from valor import versions
    try:
        return versions.upload(case_id, filename, raw, note, actor, kind=kind)
    except versions.VersionError as e:
        raise ReviewError(str(e)) from None


def draft_findings(case_id: str, actor: str) -> dict:
    from valor import prelim, versions
    case = get_case(case_id)
    ensure_editable(case)
    if not versions.final(case_id):
        raise ReviewError("Mark a workbook version final first.")
    d = prelim.draft(case)
    old = prelim.state(case)
    st = {"version": d["version"], "title": d["title"], "text": d["text"], "drafted_by": actor,
          "drafted_at": store.now(), "edited_by": None, "shared": old.get("shared", []), "confirmations": []}
    _set_extras(case_id, "findings", st)
    store.audit(case_id, actor, "findings_drafted", label=f"from v{d['version']}",
                details={"version": d["version"], "previous_confirmations_cleared": len(old.get("confirmations", []))})
    return st


def edit_findings(case_id: str, text: str, actor: str) -> None:
    from valor import prelim
    case = get_case(case_id)
    ensure_editable(case)
    st = prelim.state(case)
    if not st.get("text"):
        raise ReviewError("Draft the findings first.")
    if len((text or "").strip()) < 20:
        raise ReviewError("The findings text is empty.")
    if st.get("confirmations"):
        store.audit(case_id, actor, "findings_confirmations_cleared", rationale="Findings edited after confirmation.")
    st = {**st, "text": text.strip(), "edited_by": actor, "edited_at": store.now(), "confirmations": []}
    _set_extras(case_id, "findings", st)
    store.audit(case_id, actor, "findings_edited")


def findings_share_link(case_id: str, to: str, actor: str) -> str:
    """A Gmail compose link with the findings, asking for confirmation. Valor never sends email."""
    from valor import prelim, share
    case = get_case(case_id)
    st = prelim.state(case)
    if not st.get("text"):
        raise ReviewError("Draft the findings first.")
    rec = [x.strip() for x in (to or "").replace(";", ",").split(",") if x.strip()]
    body = (st["text"] + "\n\nPlease reply to confirm these findings, or tell us what to change, so we can finalize "
            "the memo.")
    st = {**st, "shared": [*st.get("shared", []), {"to": rec, "by": actor, "at": store.now()}]}
    _set_extras(case_id, "findings", st)
    store.audit(case_id, actor, "findings_shared", details={"to": rec})
    return share.gmail_compose_url(rec, [], f"For confirmation: {st['title']}", body)


def record_confirmation(case_id: str, name: str, response: str, note: str, actor: str) -> None:
    """A stakeholder answered: confirmed, or asked for changes."""
    from valor import prelim
    case = get_case(case_id)
    ensure_editable(case)
    st = prelim.state(case)
    if not st.get("text"):
        raise ReviewError("Draft the findings first.")
    if not (name or "").strip():
        raise ReviewError("Who answered?")
    if response not in ("confirmed", "changes"):
        raise ReviewError("Choose Confirmed or Asked for changes.")
    if response == "changes" and len((note or "").strip()) < 5:
        raise ReviewError("Note what they asked to change.")
    st = {**st, "confirmations": [*st.get("confirmations", []),
                                  {"name": name.strip(), "response": response, "note": (note or "").strip(),
                                   "by": actor, "at": store.now(), "version": st["version"]}]}
    _set_extras(case_id, "findings", st)
    store.audit(case_id, actor, "findings_confirmed" if response == "confirmed" else "findings_changes_requested",
                label=name.strip(), rationale=note or None)
