"""Market data: a reference tab beside the case steps, not a step.

Rates, sector parameters, peers and recovery benchmarks for the borrower's sector, from the bank's market tables.
The officer leaves out peers that do not fit, reads the figures, and sets what they pick in the valuation workbook
in Excel. Nothing here is written into the workbook or the case's inputs.
"""

from __future__ import annotations

from dash import dcc, html

from valor import market, service
from valor.fmt import fmt
from valor.ui.components import badge, empty_state, kpis, section, step_head, table, tip, who

UNITS = {"ev_ebitda": "x", "ev_revenue": "x", "ev_musd": "musd"}


def act(name: str) -> dict:
    return {"type": "act", "name": name}


def _editable(case) -> bool:
    return case["status"] in service.EDITABLE and not case["locked"]


def _stats(df, col: str) -> str:
    if df is None or df.empty:
        return "no peers kept"
    s = df[col].astype(float)
    return f"25th {fmt(s.quantile(0.25), 'x')} · median {fmt(s.median(), 'x')} · 75th {fmt(s.quantile(0.75), 'x')}"


def _peers(case, name: str, df, excluded: list, ed: bool, cols: list[tuple]) -> html.Div:
    title, idc, labc = market.TABLES[name]
    if df is None or df.empty:
        return section(title, html.P("No rows for this sector.", className="muted small"))
    ex = {str(x) for x in excluded}
    rows = []
    for r in df.to_dict("records"):
        rid = str(r[idc])
        keep = rid not in ex
        cells = [html.Td(dcc.Checklist(id={"type": "mk-row", "id": f"{name}|{rid}"}, options=[{"label": "", "value": "y"}],
                                       value=["y"] if keep else [], className="chk") if ed else ("✓" if keep else "—"))]
        for key, _lab, unit in cols:
            v = r.get(key)
            cells.append(html.Td(fmt(v, unit) if unit else (v if v is not None else "—"), className="num r" if unit else ""))
        rows.append(html.Tr(cells, className="" if keep else "row-muted"))
    head = html.Tr([html.Th("Use")] + [html.Th(lab, className="r" if unit else "") for _k, lab, unit in cols])
    kept = market.kept({name: df}, {name: list(ex)})[name]
    right = html.Span([badge(f"{len(kept)} of {len(df)} kept"), html.Span(" " + _stats(kept, "ev_ebitda"), className="muted small")])
    pl = market.peer_list(case["workflow"], name)
    how = "Untick a peer that does not fit the borrower. The figures update; the choice is saved to the case and logged."
    paste = None
    if pl:
        a, b = pl["range"].split("!")[1].split(":")
        n_rows = int(b[1:]) - int(a[1:]) + 1
        how += (f" At the transfer, Valor pastes the kept peers into the workbook's list {pl['range']}; the workbook "
                f"works out the percentiles with formulas over that list.")
        paste = html.Div([badge(f"goes to {pl['range']}", "" if len(kept) <= n_rows else "bad"),
                          html.Span(f" {len(kept)} kept for {n_rows} rows: " + (
                              "the rows left over are emptied." if len(kept) < n_rows else
                              f"too many. Leave out {len(kept) - n_rows} before the transfer." if len(kept) > n_rows else
                              "fills the list exactly."), className="muted small")],
                         className="chips", style={"marginTop": "10px"})
    return section(title, html.Div([html.Div(html.Table([html.Thead(head), html.Tbody(rows)], className="tbl"),
                                             className="tbl-wrap"), paste]),
                   right=right, tip_text=how)


def _pulled(st) -> html.Div:
    rows = [{"t": x["title"], "src": x.get("table", "—"), "f": x.get("filter", "—"), "n": str(x["rows"]),
             "d": x.get("as_of") or "—"} for x in st.get("tables") or [] if isinstance(x, dict) and "title" in x]
    if not rows:
        return None
    return section("What was pulled", table(
        [("t", "Data", ""), ("src", "Table", ""), ("f", "Filter", ""), ("n", "Rows", "num"), ("d", "As of", "")], rows),
        tip_text="Each market table Valor read, with the filter it used. PLACEHOLDER: mock CSVs stand in for the "
                 "Snowflake tables named here.")


def market_step(case, t, uid, ctx):
    from valor import transfer
    cid = case["id"]
    ed = _editable(case)
    st = service.market_state(cid)
    pull = html.Button("Pull again" if st else "Pull market data", id=act("mk-pull"),
                       className="btn" if st else "btn primary") if ed else None
    head = step_head("Market data", [tip(
        "What is not about this deal: rates, sector parameters, peers and recovery benchmarks, from the bank's market "
        "tables. It runs alongside Extract. Check the peers and figures and confirm them: at the transfer, Valor writes "
        "the peers and benchmarks into the workbook for the bank's own methods. The underwriter's DCF inputs are "
        "written as the underwriter had them; the market figures beside them are for comparison.")], pull)
    if not st:
        return html.Div([head, empty_state(f"Nothing pulled yet. Press Pull market data to read the market tables for "
                                           f"the {case['sector']} sector.")])
    tables = service.market_tables(cid)
    excluded = st.get("excluded") or {}
    kept = market.kept(tables, excluded)
    troubled = case["workflow"] == "troubled"
    peer_name = "distressed_transactions" if troubled else "trading_comps"
    stat = kpis([("Source", st.get("source") or "—", f"pulled by {who(st.get('pulled_by'))} · {(st.get('pulled_at') or '')[:16].replace('T', ' ')}"),
                 ("As of", st.get("as_of") or "—", "market date of the rates"),
                 ("Sector", case["sector"], "borrower's sector"),
                 ("Peers kept", f"{len(kept.get(peer_name, []))} of {len(tables.get(peer_name, []))}",
                  market.TABLES[peer_name][0].lower())])

    tr = transfer.latest(cid)
    uw = (tr or {}).get("result", {}).get("targets", {}) if tr else {}
    sug = market.suggestions(case, tables, excluded)
    sug_rows = []
    for x in sug:
        in_file = x["key"] in uw
        sug_rows.append({"input": x["label"], "value": fmt(x["value"], x["unit"]),
                         "uw": fmt(uw[x["key"]], x["unit"]) if in_file else "—",
                         "goes": "No: the underwriter's figure is written" if in_file else (x["cell"] or "—"),
                         "ref": x["ref"]})
    suggested = section("Figures and where they go", table(
        [("input", "Input", ""), ("value", "Market", "num"), ("uw", "Underwriter used", "num"),
         ("goes", "Written to the workbook", ""), ("ref", "From", "")], sug_rows),
        right=html.A("Download (.xlsx)", href=f"/files/market/{cid}.xlsx", className="btn small"),
        tip_text="Each market input of the valuation workbook: the market figure (with the peers you kept), what the "
                 "underwriter used where the input file has it, and what the transfer writes. Inputs of the "
                 "underwriter's DCF keep the underwriter's figure, so the replica can be checked; challenge them in "
                 "Excel afterwards.")

    blocks = [head, stat, _pulled(st), suggested]
    if troubled:
        blocks.append(_peers(case, "distressed_transactions", tables.get("distressed_transactions"),
                             excluded.get("distressed_transactions", []), ed,
                             [("target", "Target", ""), ("acquirer", "Acquirer", ""), ("close_date", "Closed", ""),
                              ("ev_musd", "EV", "musd"), ("ev_ebitda", "EV / EBITDA", "x")]))
        rr = tables.get("recovery_rates")
        if rr is not None and not rr.empty:
            blocks.append(section("Recovery-rate benchmarks", table(
                [("a", "Asset class", ""), ("lo", "Low", "num"), ("hi", "High", "num"), ("d", "As of", "")],
                [{"a": r["asset_class"].replace("_", " ").capitalize(), "lo": fmt(r["recovery_low"], "pct"),
                  "hi": fmt(r["recovery_high"], "pct"), "d": r["as_of"]} for r in rr.to_dict("records")])))
    else:
        blocks.append(_peers(case, "trading_comps", tables.get("trading_comps"), excluded.get("trading_comps", []), ed,
                             [("company_name", "Company", ""), ("ticker", "Ticker", ""), ("ev_ebitda", "EV / EBITDA", "x"),
                              ("ev_revenue", "EV / revenue", "x"), ("as_of", "As of", "")]))
        blocks.append(_peers(case, "precedent_transactions", tables.get("precedent_transactions"),
                             excluded.get("precedent_transactions", []), ed,
                             [("target", "Target", ""), ("acquirer", "Acquirer", ""), ("close_date", "Closed", ""),
                              ("ev_musd", "EV", "musd"), ("ev_ebitda", "EV / EBITDA", "x")]))
    rates = tables.get("rates")
    if rates is not None and not rates.empty:
        bucket = str(case["deal"].get("rating_bucket") or "").lower()
        rows = [{"m": r["metric"].replace("_", " "), "v": fmt(r["value"], "pct"), "d": r["as_of"],
                 "_mine": bool(bucket) and r["metric"].endswith(f"_{bucket}")} for r in rates.to_dict("records")]
        blocks.append(section("Rates", table([("m", "Rate", ""), ("v", "Value", "num"), ("d", "As of", "")], rows,
                                             row_class=lambda r: "row-hl" if r["_mine"] else ""),
                              tip_text=f"The highlighted cost of debt is for the deal's rating bucket ({bucket.upper() or 'not set'})."))
    sp = tables.get("sector_params")
    if sp is not None and not sp.empty:
        p = sp.iloc[0].to_dict()
        blocks.append(section("Sector parameters", table(
            [("k", "Parameter", ""), ("v", "Value", "num")],
            [{"k": "Unlevered beta", "v": fmt(p.get("unlevered_beta"), "num")},
             {"k": "Size premium", "v": fmt(p.get("size_premium"), "pct")},
             {"k": "Target debt / capital", "v": fmt(p.get("target_debt_to_cap"), "pct")},
             {"k": "As of", "v": p.get("as_of")}]), tip_text=f"For {case['sector']}."))
    if st.get("confirmed_at"):
        blocks.append(html.Div([badge("confirmed", "good"), html.Span(
            f" by {who(st.get('confirmed_by'))} · {st['confirmed_at'][:16].replace('T', ' ')}. Pulling again or changing a "
            "peer needs a new confirmation.", className="muted small")], className="chips panel", style={"padding": "14px 20px"}))
        blocks.append(html.Div(dcc.Link("Next: Transfer to workbook →", href=f"/case/{cid}/transfer", className="btn"),
                               style={"marginTop": "16px"}))
    elif ed:
        blocks.append(html.Div([
            html.H3("Are these the market data to use?", className="panel-title"),
            html.P(f"As of {st.get('as_of')}, {len(kept.get(peer_name, []))} {market.TABLES[peer_name][0].lower()} kept. "
                   "At the transfer, Valor writes the kept peers and benchmarks into the workbook.", className="small"),
            html.Button("Confirm market data", id=act("mk-confirm"), className="btn primary"),
        ], className="gate"))
    return html.Div(blocks)
