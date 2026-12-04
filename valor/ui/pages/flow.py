"""The Excel-first case flow: Inputs, Extract, Market data, Transfer to workbook, Interim valuations, Findings.

The valuation and the challenge happen in Excel. Valor gathers the files, extracts a standard deal profile,
fills the officer's workbook, reads every version saved after that, and drafts the preliminary findings from the
final version for stakeholders to confirm.
"""

from __future__ import annotations

from pathlib import Path

from dash import dcc, html

from valor import inputs, prelim, profile, service, transfer, versions
from valor.fmt import fmt, money
from valor.ui.components import badge, empty_state, kpis, notice, rag_chip, section, step_head, table, tip, who
from valor.ui.pages import option2


def act(name: str) -> dict:
    return {"type": "act", "name": name}


def field(name: str) -> dict:
    return {"type": "field", "name": name}


def _editable(case) -> bool:
    return case["status"] in service.EDITABLE and not case["locked"]


def _ts(s) -> str:
    return (str(s) if s else "")[:16].replace("T", " ")


def _next(label: str, href: str):
    return html.Div(dcc.Link(f"Next: {label} →", href=href, className="btn"), style={"marginTop": "16px"})


# ── rail ─────────────────────────────────────────────────────────────

def rail_state(case: dict, step: str) -> tuple[str, str]:
    cid = case["id"]
    st = case["extras"].get("inputs") or {}
    if step == "inputs":
        if st.get("confirmed_at"):
            return (f"{sum(1 for f in st['files'] if f['include'])} files", "done")
        return (f"{len(st.get('files', []))} found" if st.get("files") else "start", "todo")
    if step == "extract":
        if not st.get("confirmed_at"):
            return ("", "")
        tr = transfer.latest(cid)
        if not tr:
            return ("run", "todo")
        if tr["status"] != "ready" and not tr["finalized_at"]:
            return ({"review": "decide", "blocked": "blocked"}.get(tr["status"], ""), "todo")
        return ("", "done")
    if step == "market":
        if not st.get("confirmed_at"):
            return ("", "")
        mk = case["extras"].get("market") or {}
        if mk.get("confirmed_at"):
            return (f"as of {mk.get('as_of')}", "done")
        return ("confirm" if mk else "pull", "todo")
    if step == "transfer":
        tr = transfer.latest(cid)
        if not tr:
            return ("", "")
        if tr["finalized_at"]:
            return ("", "done")
        p = transfer.plan(tr, case)
        if any(c["severity"] == "block" for c in p["checks"]):
            return ("waiting", "")
        n = sum(1 for c in p["checks"] if c["severity"] == "decide" and not c.get("ack"))
        return (f"{n} to confirm" if n else "write", "todo")
    if step == "versions":
        vs = versions.list_versions(cid)
        if versions.final(cid):
            return (f"v{versions.final(cid)['n']} final", "done")
        if vs:
            return (f"v{vs[-1]['n']}", "todo")
        tr = transfer.latest(cid)
        return ("upload", "todo") if tr and tr["finalized_at"] else ("", "")
    if step == "findings":
        if not versions.final(cid):
            return ("", "")
        f = prelim.state(case)
        if not f.get("text") or prelim.is_stale(case):
            return ("draft", "todo")
        if prelim.confirmed(case) and case["opinion"]:
            return ("confirmed", "done")
        return ("to confirm", "todo")
    return "", ""


# ── 1 Inputs ─────────────────────────────────────────────────────────

def inputs_step(case, t, uid, ctx):
    cid = case["id"]
    ed = _editable(case)
    st = service.input_state(cid)
    files = st.get("files", [])
    head = step_head("Inputs", [tip("Everything the case starts from. Point Valor at the deal's folder in your synced "
                                    "Google Drive (preferred), or upload files one by one. Valor recognizes each file; "
                                    "correct a type or leave a file out, then confirm.")])
    chosen = st.get("folder")
    if chosen:
        where = html.Div([html.Span("Deal folder", className="mini-label"),
                          html.Div([html.Span(Path(chosen).name or chosen, className="strong"), tip(chosen)],
                                   className="chips")], className="folder-chosen")
    else:
        where = html.Span("No folder chosen yet.", className="muted small")
    if ed and not inputs.picker_available():      # no system dialog on this computer: type the path instead
        where = html.Div([html.Label("Deal folder path"),
                          dcc.Input(id=field("in-folder"), value=chosen or "", className="inp",
                                    placeholder="the deal's folder in your synced Google Drive",
                                    style={"minWidth": "380px"})], className="field")
    pick = act("in-pick") if inputs.picker_available() else act("in-folder")
    folder = html.Div([
        html.Div(where, style={"flex": "1", "minWidth": "200px"}),
        html.Div([
            html.Button("Change folder…" if chosen else "Choose folder…", id=pick,
                        className="btn" if files else "btn primary"),
            html.Button("Rescan", id=act("in-scan"), className="btn") if files else None,
            html.Span("or", className="muted small"),
            option2._upload("inp", "Upload files", multiple=True),
        ], className="btn-row") if ed else None,
    ], className="btn-row", style={"justifyContent": "space-between"})
    ways = section("Where the files are", folder,
                   tip_text="Choose the deal's folder in your synced Google Drive; it opens your computer's folder "
                            "window. The folder is read where it is; nothing in it is changed. Uploaded files are kept "
                            "in the case's inputs folder in the shared case folder.")
    if not files:
        return html.Div([head, ways, empty_state("No files yet. Point at the deal's folder or upload the files.")])

    used = [f for f in files if f["include"]]
    n_wb = sum(1 for f in used if f["kind"] == "input_workbook")
    n_doc = sum(1 for f in used if f["kind"] in inputs.DOC_KINDS)
    stat = kpis([("Files found", str(len(files)), f"scanned {_ts(st.get('scanned_at'))}"),
                 ("Input workbook", str(n_wb), "recognized by template" if n_wb else "none found", "" if n_wb == 1 else "bad"),
                 ("Documents", str(n_doc), "read in Extract"),
                 ("Left out", str(len(files) - len(used)), "not read")])
    kind_opts = [{"label": v, "value": k} for k, v in inputs.KINDS.items()]
    rows = []
    for f in files:
        rows.append(html.Tr([
            html.Td(dcc.Checklist(id={"type": "in-inc", "id": f["id"]}, options=[{"label": "", "value": "y"}],
                                  value=["y"] if f["include"] else [], className="chk") if ed else ("✓" if f["include"] else "—")),
            html.Td([html.Div(f["name"], className="strong"),
                     html.Div([badge(f["source"]), badge("new", "warn") if f.get("new") else None], className="chips")]),
            html.Td(dcc.Dropdown(id={"type": "in-kind", "id": f["id"]}, options=kind_opts, value=f["kind"], clearable=False,
                                 style={"minWidth": "190px"}) if ed else inputs.KINDS.get(f["kind"], f["kind"])),
            html.Td([html.Div(f["detail"], className="small"),
                     html.Div(f"set by {who(f['kind_by'])}" if f.get("kind_by") else f"recognized by {f['how']}",
                              className="muted small"),
                     html.Div([badge("needs converting" if f["kind"] == "unsupported" else "check", "warn"),
                               html.Span(f" {f['warn']}", className="small")], className="file-warn") if f.get("warn") else None,
                     html.Div(f["note"], className="muted small") if f.get("note") else None]),
        ], className="" if f["include"] else "row-muted"))
    tbl = html.Div(html.Table([html.Thead(html.Tr([html.Th("Use"), html.Th("File"), html.Th("Type"), html.Th("What Valor found")])),
                               html.Tbody(rows)], className="tbl"), className="tbl-wrap")
    warned = [f for f in files if f.get("warn")]
    fix = notice([html.B(f"{len(warned)} file(s) Valor cannot read as they are. "),
                  "Fix them (the line under each says how) and rescan, or leave them out."], "accent") if warned else None
    blocks = [head, ways, stat, fix, section("Files", tbl, tip_text="Spreadsheets are recognized by their layout (the input "
                                        "workbook's template and version, or the valuation workbook's tabs); documents by "
                                        "words in their name or first pages. Scanned pages are read with OCR in Extract.")]
    new = [f for f in files if f.get("new")]
    if st.get("confirmed_at"):
        blocks.append(html.Div([
            html.Div([badge("confirmed", "good"), html.Span(f" by {who(st.get('confirmed_by'))} · {_ts(st['confirmed_at'])}",
                                                             className="muted small")], className="chips"),
            notice(f"{len(new)} file(s) appeared since. Confirm again to include them.", "accent") if new else None,
            html.Button("Confirm again", id=act("in-confirm"), className="btn small") if ed and new else None,
        ], className="panel", style={"paddingTop": "14px"}))
        blocks.append(_next("Extract", f"/case/{cid}/extract"))
    elif ed:
        blocks.append(html.Div([
            html.H3("Is this every file for the case?", className="panel-title"),
            html.P(f"{len(used)} file(s) will be read: " + ", ".join(f"{f['name']} ({inputs.KINDS[f['kind']]})" for f in used),
                   className="small"),
            html.Button("Confirm files", id=act("in-confirm"), className="btn primary"),
        ], className="gate"))
    return html.Div(blocks)


# ── 2 Extract ────────────────────────────────────────────────────────

def _review_facts(case, tr) -> html.Div:
    """Facts about the deal, from the input file (the request's values until it has been read)."""
    d = case["deal"]
    r = (tr or {}).get("result") or {}
    facts, fl = r.get("deal_facts") or {}, r.get("first_line") or {}
    cap = r.get("capital") or {}
    fv = lambda k: facts.get(k, d.get(k))  # noqa: E731
    cards = [
        html.Div([html.Div("Review", className="mini-label"), html.Div(d.get("request_type"), className="card-title"),
                  html.Div(f"Due {d.get('review_due')} · {d.get('risk_status')}", className="card-metric")], className="card"),
        html.Div([html.Div("Exposure", className="mini-label"), html.Div(money(fv("commitment_musd")), className="big"),
                  html.Div(f"{money(fv('outstanding_musd'))} drawn · rate {fmt(fv('effective_rate'), 'pct')}",
                           className="card-metric")], className="card"),
        html.Div([html.Div("First-line value", className="mini-label"), html.Div(money(fv("first_line_value_musd")), className="big"),
                  html.Div(d.get("first_line_method"), className="card-metric")], className="card accent"),
    ]
    if fl:
        rows = [("EBITDA used", fmt(fl.get("ebitda_used"), "musd")), ("Multiple", fmt(fl.get("multiple_used"), "x"))]
        if fl.get("wacc") is not None:
            rows += [("WACC", fmt(fl["wacc"], "pct")), ("Terminal g", fmt(fl.get("terminal_growth"), "pct"))]
        if fl.get("recovery_pct") is not None:
            rows.append(("Recovery", fmt(fl["recovery_pct"], "pct")))
        cards.append(html.Div([html.Div("First-line assumptions", className="mini-label"),
                               html.Dl([x for k, v in rows for x in (html.Dt(k), html.Dd(v))], className="card-dl")], className="card"))
    if cap.get("claims"):
        bank = [c for c in cap["claims"] if c["bank_share"] > 0]
        cards.append(html.Div([html.Div("Capital structure", className="mini-label"),
                               html.Dl([x for c in cap["claims"] for x in (
                                   html.Dt(f"P{c['priority']} {c['claim_class']}" + (" (bank)" if c in bank else "")),
                                   html.Dd(money(c["amount_musd"])))], className="card-dl"),
                               html.Div(f"debt ahead of the bank {money(facts.get('debt_ahead'))}", className="card-metric")],
                              className="card"))
    src = (f"From {tr['filename']}: the Facility and Capital structure sheets, read by the template's cell map."
           if facts else "From the request, until the input workbook is read.")
    return section("Review facts", html.Div(cards, className="cards"), tip_text=src)


def extract_step(case, t, uid, ctx):
    cid = case["id"]
    ed = _editable(case)
    st = service.input_state(cid)
    if not st.get("confirmed_at"):
        return html.Div([step_head("Extract"), empty_state("Confirm the input files first.",
                                                           dcc.Link("Inputs →", href=f"/case/{cid}/inputs", className="btn"))])
    tr = transfer.latest(cid)
    prof = profile.current(cid)
    run_btn = html.Button("Run extraction" if not tr else "Run again", id=act("ex-run"),
                          className="btn primary" if not tr else "btn small") if ed else None
    head = step_head("Extract", [tip("Reads only this case's files. Rules read the input workbook by its template's cell "
                                     "map: financials, projections, the facility, the first line's valuation and the "
                                     "capital structure. Claude suggests a cell only where a row moved, and you decide. "
                                     "Documents are read (OCR for scanned pages) into a fixed deal profile whose every "
                                     "point is checked against its quote. Market data is on its own tab.")], run_btn)
    if not tr and not prof:
        used = [f for f in st["files"] if f["include"]]
        return html.Div([head, empty_state(f"Ready to read {len(used)} file(s): "
                                           + ", ".join(f["name"] for f in used) + ". Press Run extraction.")])
    fields = list(tr["result"]["fields"].values()) if tr else []
    n_open = sum(1 for f in fields if f["lane"] == "proposed" and f["status"] == "open")
    n_block = sum(1 for f in fields if f["lane"] == "blocked")
    found = sum(1 for s in prof["sections"].values() if s["status"] != "not_found") if prof else 0
    stat = kpis([("From the input workbook", str(sum(1 for f in fields if f["status"] in ("accepted", "edited") or f["lane"] == "mapped")),
                  f"of {len(fields)} fields"),
                 ("To decide", str(n_open), "proposals", "warn" if n_open else ""),
                 ("Blocked", str(n_block), "transfer stops", "bad" if n_block else ""),
                 ("Deal profile", f"{found} of {len(profile.SECTIONS)}", "sections found in the documents")])
    blocks = [head, stat, _review_facts(case, tr)]
    if tr:
        blocks.append(option2._transfer_panel(case, tr, ed, mode="extract"))
    blocks += option2.documents_step(case, t, uid, ctx, profile_only=True)
    if tr and tr["status"] == "ready":
        blocks.append(_next("Market data", f"/case/{cid}/market"))
    return html.Div(blocks)


# ── 4 Transfer to workbook ───────────────────────────────────────────

SEV = {"block": ("Fix first", "bad"), "decide": ("Confirm", "warn"), "info": ("Note", "")}
SOURCE_ORDER = ["input file", "market data", "template default", "not set"]


def _checks_panel(tr, p, ed) -> html.Div:
    items = []
    for c in sorted(p["checks"], key=lambda c: ["block", "decide", "info"].index(c["severity"])):
        label, tone = SEV[c["severity"]]
        body = [html.Div([badge(label, tone), html.Span(c["title"], className="strong")], className="chips"),
                html.Div(c["detail"], className="small", style={"marginTop": "4px"})]
        if c["severity"] == "block" and c.get("href"):
            body.append(dcc.Link("Go there →", href=c["href"], className="small"))
        if c["severity"] == "decide":
            if c.get("ack"):
                a = c["ack"]
                body.append(html.Div([badge("confirmed", "good"),
                                      html.Span(f" {who(a['by'])} · {_ts(a['at'])}: {a['note']}", className="muted small")],
                                     className="chips", style={"marginTop": "6px"}))
            elif ed and not tr["finalized_at"]:
                body.append(html.Div([
                    dcc.Input(id=field(f"ack:{c['id']}"), className="inp", placeholder="Why it is fine (goes to the audit trail)",
                              style={"minWidth": "360px", "flex": "1"}),
                    html.Button("Confirm", id=act(f"tp-ack:{tr['id']}:{c['id']}"), className="btn")],
                    className="btn-row", style={"marginTop": "8px"}))
        items.append(html.Div(body, className=f"check-item {c['severity']}" + (" done" if c.get("ack") else "")))
    n_block = sum(1 for c in p["checks"] if c["severity"] == "block")
    n_open = sum(1 for c in p["checks"] if c["severity"] == "decide" and not c.get("ack"))
    right = badge("ready to write", "good") if p["ready"] else badge(
        ", ".join(x for x in (f"{n_block} to fix" if n_block else "", f"{n_open} to confirm" if n_open else "") if x), "warn")
    return section("Check before writing", html.Div(items, className="check-list"), right=right,
                   tip_text="Valor stops on anything it cannot do safely (Fix first), and asks you to confirm anything a "
                            "person should look at (Confirm). Each confirmation and its note goes to the audit trail.")


def _cell_table(p, done=None) -> html.Div:
    rows = sorted(p["rows"], key=lambda r: (SOURCE_ORDER.index(r["source"]) if r["source"] in SOURCE_ORDER else 9))
    bad = {m["input"] for m in (done or {}).get("mismatches", [])}
    out = []
    for r in rows:
        how = r["origin"]
        status = None
        if done is not None:
            status = badge("differs", "bad") if r["input"] in bad else badge("checked", "good") if r["value"] is not None else None
        elif r.get("flag"):
            status = badge(r["flag"], "warn")
        elif not r["write"] and r["source"] == "market data":
            status = badge("formula", "")
        out.append({"cell": r["cell"], "input": r["label"], "value": fmt(r["value"], r["unit"]) if r["value"] is not None else "—",
                    "source": r["source"].capitalize(), "how": how, "status": status})
    return table([("cell", "Workbook cell", ""), ("input", "Input", ""), ("value", "Value", "num"), ("source", "From", ""),
                  ("how", "How", ""), ("status", "", "")], out,
                 row_class=lambda r: "row-muted" if r["value"] == "—" else "")


def _peer_block(p) -> html.Div | None:
    if not p["peers"]:
        return None
    rows = []
    for x in p["peers"]:
        names = ", ".join(str(r.get("company_name") or r.get("target") or r.get("ticker")) for r in x["rows"])
        rows.append({"range": x["range"], "what": x["title"], "n": f"{len(x['rows'])} of {x['n_rows']} rows",
                     "names": names or "—", "cleared": f"{x['cleared']} emptied" if x["cleared"] else "—"})
    return section("Peer lists pasted into the workbook", table(
        [("range", "Range", ""), ("what", "List", ""), ("n", "Peers", ""), ("names", "Which", ""), ("cleared", "Rows left over", "")],
        rows), tip_text="The workbook works out the percentiles with formulas over these lists, so Valor pastes the peers "
                        "you kept (in the workbook's column order) and leaves the formulas alone.")


def _claims_block(p) -> html.Div | None:
    if not p["claims"]:
        return None
    return section("Claims written into the waterfall", table(
        [("cell", "Workbook cell", ""), ("slot", "Workbook row", ""), ("label", "Claim in the file", ""),
         ("value", "Amount", "num"), ("origin", "From", "")],
        [{**c, "value": money(c["value"])} for c in p["claims"]]),
        tip_text="Matched to the workbook's waterfall rows by priority order.")


def _restart_panel(case, tr, ed) -> html.Div | None:
    """Transfer again: only before the first interim valuation, which is compared with this workbook."""
    if not ed or versions.list_versions(case["id"]):
        return None
    mk = case["extras"].get("market") or {}
    changed = mk.get("confirmed_at") and tr["finalized_at"] and mk["confirmed_at"] > tr["finalized_at"]
    old = not tr["result"].get("previewed")
    why = ("The market data was confirmed after this workbook was written, so it is not in the workbook." if changed else
           "This workbook was written by an earlier version of Valor, without the preview and checks." if old else
           "If something changed since the workbook was written, transfer again.")
    return html.Div([
        html.H3("Transfer again", className="panel-title"),
        html.P(why + " A new transfer re-reads the input file, carries over your decisions on the same cells, and is "
               "previewed before it is written. Possible until the first interim valuation is uploaded.", className="small"),
        html.Div([dcc.Input(id=field("tp-restart-why"), className="inp", placeholder="Why transfer again (audit trail)",
                            style={"minWidth": "360px", "flex": "1"}),
                  html.Button("Start a new transfer", id=act("tp-restart"), className="btn primary" if (changed or old) else "btn")],
                 className="btn-row"),
    ], className="panel" + (" notice-panel" if (changed or old) else ""), style={"paddingTop": "16px"})


def transfer_step(case, t, uid, ctx):
    cid = case["id"]
    ed = _editable(case)
    tr = transfer.latest(cid)
    head = step_head("Transfer to workbook", [tip(
        "Valor copies three kinds of figures into a copy of the bank's valuation workbook: the input file's figures (by "
        "the template's cell map, including the underwriter's DCF inputs), the market data you confirmed (for the "
        "bank's own methods), and the workflow's defaults. Preview it first: every cell, where its value comes from, "
        "and the checks. Nothing is written until you confirm.")])
    if not tr:
        return html.Div([head, empty_state("Run the extraction first.",
                                           dcc.Link("Extract →", href=f"/case/{cid}/extract", className="btn"))])
    p = transfer.plan(tr, case)
    n = {k: sum(1 for r in p["rows"] if r["source"] == k) for k in SOURCE_ORDER}
    n_peers = sum(len(x["rows"]) for x in p["peers"])
    stat = kpis([("From the input file", str(n["input file"] + len(p["claims"])), tr["filename"]),
                 ("From market data", str(n["market data"]),
                  (f"{n_peers} peers pasted · as of {p['market_as_of']}" if n_peers else f"as of {p['market_as_of']}")
                  if p["market_as_of"] else "not pulled", "" if p["market_as_of"] else "warn"),
                 ("Template defaults", str(n["template default"]), "to confirm"),
                 ("Not set", str(n["not set"]), "set in Excel", "warn" if n["not set"] else "")])
    blocks = [head]
    if not tr["finalized_at"]:
        blocks.append(stat)
        pv = tr["result"].get("previewed")
        if not pv:
            # stage 1: what will happen, then preview
            blocks_ = [c for c in p["checks"] if c["severity"] == "block"]
            n_dec = sum(1 for c in p["checks"] if c["severity"] == "decide")
            steps = html.Ol([
                html.Li(f"Copy {n['input file']} values from {tr['filename']} by the template's cell map, converting USD "
                        "thousands to millions and working out ratios."),
                html.Li(f"Paste the {n_peers} peers you kept into the workbook's peer lists; its formulas work out the "
                        "percentiles. Write the market benchmarks the bank's own methods use." if n_peers or n["market data"]
                        else "Write the market data the bank's own methods use."),
                html.Li(f"Write {n['template default']} workflow defaults (weights, discounts)."),
                html.Li("Replicate the underwriter's DCF in the bank's workbook to prove the copy is faithful."),
                html.Li("Reopen the written file and check every cell and formula."),
            ], className="small", style={"margin": "0 0 10px 18px"})
            gate = [html.H3("Preview the transfer", className="panel-title"),
                    html.P("Nothing is written yet. The preview shows every cell and what to check first.", className="small"),
                    steps]
            if blocks_:
                gate.append(html.Div([html.Div([badge("Fix first", "bad"), html.Span(c["title"], className="strong"),
                                                html.Span(" " + c["detail"] + " ", className="small"),
                                                dcc.Link("Go there →", href=c["href"], className="small") if c.get("href") else None],
                                               className="chips", style={"marginBottom": "6px"}) for c in blocks_]))
            else:
                gate.append(html.P(f"{n_dec} item(s) will need your confirmation in the preview.", className="muted small"))
            gate.append(html.Button("Preview the transfer", id=act(f"tp-preview:{tr['id']}"), className="btn primary",
                                    disabled=bool(blocks_)) if ed else None)
            blocks.append(html.Div(gate, className="gate"))
            return html.Div(blocks)
        # stage 2: the preview, the checks, then confirm and write
        todo = [c["title"] for c in p["checks"] if c["severity"] == "block"] + \
               [c["title"] for c in p["checks"] if c["severity"] == "decide" and not c.get("ack")]
        blocks += [
            html.Div([badge("preview", "accent"), html.Span(f" opened by {who(pv['by'])} · {_ts(pv['at'])}. Nothing is "
                                                            "written yet.", className="muted small")],
                     className="chips", style={"margin": "4px 0 12px"}),
            _checks_panel(tr, p, ed),
            section("Cell by cell", _cell_table(p), tip_text="Every input cell of the valuation workbook: the value Valor "
                    "will write, where it comes from and how it was worked out."),
            _peer_block(p), _claims_block(p),
            html.Div([
                html.H3("Confirm and write the workbook", className="panel-title"),
                html.P("Every check is cleared. Valor will write the cells above into a copy of the valuation workbook, "
                       "then reopen it and check each one." if p["ready"] else "Before writing: " + "; ".join(todo) + ".",
                       className="small"),
                html.Button("Confirm and write the workbook", id=act(f"tp-finalize:{tr['id']}"), className="btn primary",
                            disabled=not p["ready"]) if ed else None,
            ], className="gate")]
        return html.Div(blocks)

    # stage 3: written
    rb = transfer.read_back(tr)
    w = tr["result"].get("written", {})
    done = kpis([("Written", str(sum(len(w.get(k, [])) for k in ("underwriter", "market", "default", "claims"))),
                  f"cells · {sum(x['peers'] for x in w.get('peers', []))} peers pasted"),
                 ("Read-back check", "all match" if not rb["mismatches"] else f"{len(rb['mismatches'])} differ",
                  f"{rb['checked']} values reopened and compared", "" if not rb["mismatches"] else "bad"),
                 ("Checks confirmed", str(len(tr["result"].get("acks") or {})), "see below"),
                 ("Market data", w.get("market_as_of") or "—", "as of")])
    actions = html.Div([html.A("Download the workbook", href=f"/files/workbook/transfer/{tr['id']}", className="btn primary"),
                        html.A("Transfer report (CSV)", href=f"/files/workbook/transfer/{tr['id']}.csv", className="btn"),
                        html.Span(f"written by {who(tr['finalized_by'])} · {_ts(tr['finalized_at'])}", className="muted small")],
                       className="btn-row", style={"alignItems": "center"})
    if not tr["result"].get("previewed"):
        return html.Div([head, done, actions, _restart_panel(case, tr, ed), _next("Interim valuations", f"/case/{cid}/versions")])
    return html.Div([head, done, actions, _restart_panel(case, tr, ed), _checks_panel(tr, p, False),
                     section("Cell by cell", _cell_table(p, done=rb), tip_text="What was written, and the read-back "
                             "result for each cell."), _peer_block(p), _claims_block(p),
                     _next("Interim valuations", f"/case/{cid}/versions")])


# ── 5 Interim valuations ───────────────────────────────────────────────────────

def _mid(v: dict):
    o = v["outputs"]
    if o.get("conclusion.mid") is not None:
        return o["conclusion.mid"]
    if o.get("liquidation.low") is not None and o.get("liquidation.high") is not None:
        return (o["liquidation.low"] + o["liquidation.high"]) / 2
    return None


KIND_TONE = {"final": "good", "fix": "", "methodology": "accent", "challenge": "warn", "update": ""}


def versions_step(case, t, uid, ctx):
    cid = case["id"]
    ed = _editable(case)
    tr = transfer.latest(cid)
    vs = versions.list_versions(cid)
    head = step_head("Interim valuations", [tip(
        "Work in Excel. Each time you save an interim valuation, upload it with what kind of change it is and a short "
        "description. Valor compares it with the one before (the first with the workbook as transferred, v0): every "
        "assumption that changed and how the value moved. Mark the one you conclude on final.")])
    upload = html.Div([
        html.Div([html.Label("Kind"), dcc.Dropdown(id=field("ver-kind"), value="update", clearable=False,
                                                   options=[{"label": v, "value": k} for k, v in versions.KINDS.items()],
                                                   style={"minWidth": "180px"})], className="field"),
        html.Div([html.Label("Description"), dcc.Input(id=field("ver-note"), className="inp", style={"minWidth": "360px"},
                                                       placeholder="What this version changes, and why")], className="field"),
        option2._upload("wbv", "Upload interim valuation", primary=not vs),
    ], className="btn-row", style={"alignItems": "flex-end", "flexWrap": "wrap"}) if ed else None
    if not tr or not tr["finalized_at"]:
        return html.Div([head, empty_state("Write and download the workbook first.",
                                           dcc.Link("Transfer to workbook →", href=f"/case/{cid}/transfer", className="btn"))])
    base = versions.baseline(cid, case["workflow"])
    if not vs:
        return html.Div([head, kpis([("As transferred (v0)", money(_mid(base)) if base else "—",
                                      "the underwriter's figures in the bank's workbook", "accent")]),
                         section("Upload an interim valuation", upload)])
    fin = versions.final(cid)
    cur = fin or vs[-1]
    first_mid, cur_mid = (_mid(base) if base else _mid(vs[0])), _mid(cur)
    fl = case["deal"].get("first_line_value_musd")
    stat = kpis([("Current value" if not fin else "Final value", money(cur_mid), f"v{cur['n']} · {cur['kind_label']}", "accent"),
                 ("Since the transfer", money((cur_mid - first_mid) if cur_mid is not None and first_mid is not None else None),
                  f"v0 {money(first_mid)} · {len(vs)} interim valuation(s)"),
                 ("First line", money(fl), f"{(cur_mid - fl) / fl:+.1%} vs current" if fl and cur_mid else None),
                 ("Status", "final" if fin else "in progress", f"v{fin['n']} marked final" if fin else "no final yet",
                  "" if fin else "warn")])
    # value path
    path = []
    prev = _mid(base) if base else None
    if base:
        path.append({"v": "v0", "kind": "As transferred", "who": who(base["actor"]), "when": _ts(base["ts"]),
                     "value": money(prev), "delta": "—", "changed": "—"})
    for v in vs:
        m = _mid(v)
        path.append({"v": f"v{v['n']}", "kind": v["kind_label"], "who": who(v["actor"]), "when": _ts(v["ts"]),
                     "value": money(m), "delta": money(m - prev) if m is not None and prev is not None else "—",
                     "changed": str(len(v["changes"].get("inputs", []))) if not v["changes"].get("first") else "—"})
        prev = m if m is not None else prev
    timeline = table([("v", "Version", ""), ("kind", "Kind", ""), ("who", "By", ""), ("when", "When", ""),
                      ("changed", "Assumptions changed", "num"), ("value", "Value", "num"), ("delta", "Change", "num")], path)
    cards = []
    for v in reversed(vs):
        ch = v["changes"]
        outs = [o for o in ch.get("outputs", []) if o["key"] in ("conclusion.mid", "liquidation.low", "liquidation.high")]
        cards.append(html.Div([
            html.Div([html.Span(f"v{v['n']}", className="card-title"), badge(v["kind_label"], KIND_TONE.get(v["kind"], "")),
                      badge("final", "good") if v["final"] and v["kind"] != "final" else None,
                      html.Span(v["note"]), html.Span(f"{who(v['actor'])} · {_ts(v['ts'])} · {v['filename']}", className="muted small")],
                     className="chips"),
            html.Div("First version." if ch.get("first") else
                     f"{len(ch['inputs'])} assumption(s) changed since " +
                     ("the transfer (v0)" if ch["since"] == 0 else f"v{ch['since']}") +
                     "".join(f"; {versions.OUTPUT_LABELS.get(o['key'], o['key'])} {money(o['from'])} → {money(o['to'])}" for o in outs),
                     className="muted small"),
            table([("label", "Assumption", ""), ("from", "Was", "num"), ("to", "Now", "num")],
                  [{"label": c["label"], "from": fmt(c["from"], "pct" if abs(c["from"]) < 1.5 else ""),
                    "to": fmt(c["to"], "pct" if abs(c["to"]) < 1.5 else "")} for c in ch.get("inputs", [])]) if ch.get("inputs") else None,
            html.Div([dcc.Input(id=field(f"ver-why:{v['id']}"), placeholder="Why this version is final", className="inp small",
                                style={"minWidth": "260px"}),
                      html.Button("Mark final", id=act(f"ver-final:{v['id']}"), className="btn small")],
                     className="btn-row", style={"marginTop": "6px"}) if ed and not v["final"] else None,
        ], className="card" + (" accent" if v["final"] else ""), style={"marginBottom": "10px"}))
    blocks = [head, stat, section("Upload an interim valuation", upload) if ed and not fin else None,
              section("How the value moved", timeline), section("Interim valuations", cards,
                      tip_text="Marking a version final carries its assumptions into the case, each logged with your "
                               "reason, and the engine re-computes them as a check.")]
    if fin:
        blocks.append(_next("Findings", f"/case/{cid}/findings"))
    return html.Div([b for b in blocks if b is not None])


# ── 5 Findings ───────────────────────────────────────────────────────

def findings_step(case, t, uid, ctx):
    from valor.ui.pages.case import _opinion
    cid = case["id"]
    ed = _editable(case)
    fin = versions.final(cid)
    head = step_head("Findings", [tip("Drafted from the final version: the value, how it developed, the assumptions that "
                                      "moved, an engine check and the deal context. Edit it, share it with the "
                                      "stakeholders, record their answers. The memo is written from the confirmed findings.")])
    if not fin:
        return html.Div([head, empty_state("Mark a workbook version final first.",
                                           dcc.Link("Interim valuations →", href=f"/case/{cid}/versions", className="btn"))])
    st = prelim.state(case)
    chk = prelim.engine_check(cid, fin)
    m = _mid(fin)
    fl = case["deal"].get("first_line_value_musd")
    confs = st.get("confirmations", [])
    stat = kpis([("Final value", money(m), f"workbook v{fin['n']}", "accent"),
                 ("Against first line", f"{(m - fl) / fl:+.1%}" if fl and m else "—", f"first line {money(fl)}"),
                 ("Engine check", (f"{chk['diff']:+.2%}" if abs(chk["diff"]) >= 5e-5 else "0.00%") if chk else "—", ("agrees" if chk and chk["ok"] else "differs") if chk else "not run",
                  "" if chk and chk["ok"] else "bad"),
                 ("Confirmations", str(sum(1 for c in confs if c["response"] == "confirmed")),
                  f"{sum(1 for c in confs if c['response'] == 'changes')} asked for changes")])
    blocks = [head, stat]
    if not st.get("text"):
        blocks.append(html.Div([html.H3("Draft the preliminary findings", className="panel-title"),
                                html.Button("Draft findings", id=act("fd-draft"), className="btn primary") if ed else None],
                               className="panel", style={"paddingTop": "14px"}))
        return html.Div(blocks)
    if prelim.is_stale(case):
        blocks.append(notice(f"These findings were drafted from v{st['version']}; the final version is now v{fin['n']}. "
                             "Redraft them.", "bad"))
    meta = html.Span(f"drafted by {who(st['drafted_by'])} · {_ts(st['drafted_at'])}" +
                     (f" · edited by {who(st['edited_by'])}" if st.get("edited_by") else ""), className="muted small")
    editor = html.Details([html.Summary("Edit the text"),
                           dcc.Textarea(id=field("fd-text"), value=st["text"], className="inp",
                                        style={"width": "100%", "minHeight": "280px", "fontFamily": "var(--font-mono, monospace)"}),
                           html.Div([html.Button("Save text", id=act("fd-edit"), className="btn small"),
                                     html.Span("Saving clears recorded confirmations.", className="muted small")],
                                    className="btn-row")], className="fold") if ed else None
    body_md = st["text"].split("\n", 1)[1].strip() if st["text"].startswith("# ") else st["text"]
    blocks.append(section("Preliminary findings", [dcc.Markdown(body_md, className="prose findings-md"), editor],
                          right=html.Div([meta, html.Button("Redraft", id=act("fd-draft"), className="btn small") if ed else None],
                                         className="chips")))
    # share and confirm
    last = (st.get("shared") or [None])[-1]
    share_row = html.Div([
        html.Div([html.Label("Share with (emails)"), dcc.Input(id=field("fd-to"), className="inp", style={"minWidth": "360px"},
                                                               value=", ".join(last["to"]) if last else "")], className="field"),
        html.Button("Prepare email", id=act("fd-share"), className="btn"),
        html.A("Open in Gmail ↗", href=_gmail(case, st, last), target="_blank", className="btn small primary") if last else None,
    ], className="btn-row", style={"alignItems": "flex-end", "flexWrap": "wrap"}) if ed else None
    conf_rows = [html.Div([badge("confirmed" if c["response"] == "confirmed" else "asked for changes",
                                 "good" if c["response"] == "confirmed" else "warn"),
                           html.Span(c["name"], className="strong"), html.Span(c.get("note") or "", className="small"),
                           html.Span(f"recorded by {who(c['by'])} · {_ts(c['at'])}", className="muted small")],
                          className="chips", style={"marginBottom": "6px"}) for c in confs]
    record = html.Div([
        html.Div([html.Label("Who answered"), dcc.Input(id=field("fd-name"), className="inp")], className="field"),
        html.Div([html.Label("Answer"), dcc.RadioItems(id=field("fd-resp"), value="confirmed", inline=True, className="choice-inline",
                                                       options=[{"label": "Confirmed", "value": "confirmed"},
                                                                {"label": "Asked for changes", "value": "changes"}])], className="field"),
        html.Div([html.Label("Note"), dcc.Input(id=field("fd-note"), className="inp", style={"minWidth": "280px"})], className="field"),
        html.Button("Record answer", id=act("fd-confirm"), className="btn"),
    ], className="btn-row", style={"alignItems": "flex-end", "flexWrap": "wrap"}) if ed else None
    blocks.append(section("Stakeholder confirmation", [share_row, html.Div(conf_rows, style={"margin": "12px 0"}) if conf_rows else
                                                       html.Div("No answers recorded yet.", className="muted small", style={"margin": "12px 0"}),
                                                       record],
                          tip_text="Valor opens a Gmail draft with the findings; it never sends email. Record each answer here."))
    blocks.append(html.Div(_opinion(case, t, uid, ctx), style={"marginTop": "18px"}))
    if prelim.confirmed(case):
        blocks.append(_next("Approval", f"/case/{cid}/approval"))
    return html.Div(blocks)


def _gmail(case, st, last) -> str:
    from valor import share
    body = st["text"] + "\n\nPlease reply to confirm these findings, or tell us what to change, so we can finalize the memo."
    return share.gmail_compose_url(last["to"], [], f"For confirmation: {st['title']}", body)
