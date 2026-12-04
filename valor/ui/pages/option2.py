"""Case steps for the Excel-first flow (option 2): Documents (deal profile) and Workbook (transfer and versions).

Actions go through `dispatch` in app.py with names like "tp-accept:<transfer>:<field>"; uploads use
{"type": "upload", "name": "uw" | "docs" | "wbv"}.
"""

from __future__ import annotations

from dash import dcc, html

from valor import profile, service, transfer, versions
from valor.fmt import fmt, money
from valor.ui.components import badge, empty_state, kpis, rag_chip, section, step_head, table, tip, who


def act(name: str) -> dict:
    return {"type": "act", "name": name}


def field(name: str) -> dict:
    return {"type": "field", "name": name}


def _editable(case) -> bool:
    return case["status"] in service.EDITABLE and not case["locked"]


def _ts(s: str | None) -> str:
    return (s or "")[:16].replace("T", " ")


def _upload(name: str, label: str, multiple: bool = False, primary: bool = False):
    return dcc.Upload(id={"type": "upload", "name": name}, children=html.Span(label), multiple=multiple,
                      className="btn primary" if primary else "btn small", style={"display": "inline-flex"})


# ── rail ─────────────────────────────────────────────────────────────

def rail_state(case: dict, step: str) -> tuple[str, str]:
    cid = case["id"]
    if step == "documents":
        p = profile.current(cid)
        if p:
            nf = sum(1 for s in p["sections"].values() if s["status"] == "not_found")
            return (f"{nf} not found" if nf else "", "done")
        return ("build", "todo") if profile.documents(cid) else ("", "")
    if step == "workbook":
        if versions.final(cid):
            return ("final", "done")
        vs = versions.list_versions(cid)
        if vs:
            return (f"v{vs[-1]['n']}", "todo")
        t = transfer.latest(cid)
        if t and not t["finalized_at"]:
            return ({"review": "review", "blocked": "blocked", "ready": "ready"}[t["status"]], "todo")
        return ("", "")
    return "", ""


# ── Documents ────────────────────────────────────────────────────────

def documents_step(case, t, uid, ctx, profile_only: bool = False):
    cid = case["id"]
    ed = _editable(case)
    docs = profile.documents(cid)
    prof = profile.current(cid)
    head = step_head("Documents", [badge(f"{len(docs)} document(s)"),
                                   tip("The loan documents become a fixed deal profile. Every point cites its document and "
                                       "place; Valor drops any point whose quote it cannot find there. The challenge and the "
                                       "memo read the profile.")],
                     _upload("docs", "Add documents", multiple=True, primary=not docs) if ed else None)
    if not docs and profile_only:
        return [section("Deal profile from the documents", html.Div("No loan documents among the input files.", className="muted"))]
    if not docs:
        return html.Div([head, empty_state("Add the credit memo, term sheet and other loan documents (PDF, Word or text). "
                                           "Export Google Docs to PDF or Word first.")])
    unread = [f"{d['filename']} {u}" for d in docs for u in d["unread_pages"]]
    doc_rows = [{"name": d["filename"], "kind": d["kind"].upper(), "read": len(d["pages"]),
                 "unread": ", ".join(d["unread_pages"]) or "—",
                 "ocr": sum(1 for p in d["pages"] if p["method"] == "ocr") or "—",
                 "added": f"{who(d['actor'])} · {_ts(d['ts'])}"} for d in docs]
    doc_panel = section("Loan documents", [
        table([("name", "Document", ""), ("kind", "Type", ""), ("read", "Parts read", "num"), ("ocr", "By OCR", "num"),
               ("unread", "Not readable", ""), ("added", "Added", "")], doc_rows),
        html.Div(["Some pages have no text layer and no OCR tool is installed on this machine: ", ", ".join(unread),
                  ". Read them yourself, or install Tesseract and add the file again."],
                 className="notice accent", style={"marginTop": "10px"}) if unread else None,
    ], tip_text="Parts are pages for PDF, sections for Word and paragraphs for text.")

    build_btn = html.Button("Build profile" if not prof else "Rebuild profile", id=act("profile-build"),
                            className="btn primary" if not prof else "btn small") if ed else None
    if not prof and profile_only:
        return [doc_panel]
    if not prof:
        return html.Div([head, doc_panel, section("Deal profile", [empty_state("Not built yet", build_btn)])])

    blocks = []
    for key, name, covers in profile.SECTIONS:
        s = prof["sections"][key]
        if s["status"] == "not_found":
            body = html.Div("Not found in the documents.", className="muted")
        else:
            body = html.Ol([html.Li([html.Span(p["text"]), " ",
                                     html.Span(f"{p['doc']}, {p['loc']}", className="muted small"),
                                     badge("edited", "warn") if p.get("edited_by") else None])
                            for p in s["points"]], className="profile-points")
        blocks.append(html.Div([html.Div([html.H4(name, className="card-title"), tip(covers)], className="chips"), body],
                               className="card" + (" warn" if s["status"] == "not_found" else ""),
                               style={"marginBottom": "12px"}))
    editor = None
    if ed:
        opts = [{"label": name, "value": key} for key, name, _ in profile.SECTIONS]
        editor = html.Details([html.Summary("Edit or remove a point"),
                               html.Div([
                                   html.Div([html.Label("Section"), dcc.Dropdown(opts, value=opts[0]["value"], id=field("pe-section"), clearable=False)], className="field"),
                                   html.Div([html.Label("Point number"), dcc.Input(id=field("pe-index"), type="number", min=1, value=1, className="inp")], className="field"),
                                   html.Div([html.Label("New wording (leave empty to remove)"), dcc.Textarea(id=field("pe-text"), className="inp")], className="field"),
                                   html.Div([html.Label("Reason"), dcc.Input(id=field("pe-why"), className="inp")], className="field"),
                                   html.Button("Save edit", id=act("profile-edit"), className="btn small"),
                               ], style={"marginTop": "10px"})], className="fold")
    meta = [badge(f"source: {prof['source']}"), html.Span(f"{who(prof['actor'])} · {_ts(prof['ts'])}", className="muted small")]
    dropped = (prof["note"] or {}).get("dropped_points")
    note = html.Div(f"{dropped} point(s) were dropped because their quote was not found in the cited place.",
                    className="notice", style={"marginBottom": "10px"}) if dropped else None
    if profile_only:
        return [section("Deal profile from the documents", [note, *blocks, editor], right=html.Div(meta, className="chips"),
                        tip_text="Every point cites its document and place; Valor drops any point whose quote it cannot "
                                 "find there. A section with nothing found says so."), doc_panel]
    return html.Div([head, section("Deal profile", [note, *blocks, editor], right=html.Div([*meta, build_btn], className="chips")),
                     doc_panel])


# ── Workbook ─────────────────────────────────────────────────────────

LANE = {"mapped": ("Mapped", ""), "proposed": ("Proposed", "warn"), "blocked": ("Blocked", "bad")}
STATUS = {"accepted": ("Accepted", "good"), "edited": ("Entered by hand", "accent"), "rejected": ("Rejected", "bad"),
          "open": ("To decide", "warn"), "blocked": ("Blocked", "bad")}


def _val(f: dict) -> str:
    v = f.get("value")
    if v is None:
        return "—"
    return f"{v:.2%}" if abs(v) < 1.5 and f["field"] not in ("revenue", "ebitda") else f"{v:,.0f}"


def _transfer_panel(case, tr, ed, mode: str = "both"):
    r = tr["result"]
    fields = list(r["fields"].values())
    n = {lane: sum(1 for f in fields if f["lane"] == lane) for lane in LANE}
    tone = {"ready": "good", "review": "warn", "blocked": "bad"}[r["status"]]
    status_txt = {"ready": "Ready to write", "review": "Proposals to decide", "blocked": "Blocked"}[r["status"]]
    if tr["finalized_at"]:
        status_txt, tone = "Written to the valuation workbook", "good"
    head_kpis = kpis([("Mapped by rule", str(n["mapped"]), "copied cell to cell"),
                      ("Proposed", str(n["proposed"]), "Claude picked the cell, you decide", "warn" if n["proposed"] else ""),
                      ("Blocked", str(n["blocked"]), "transfer stops", "bad" if n["blocked"] else ""),
                      ("Template", f"{r['template']} {r['version']}", r.get("units") or "")])
    checks = [html.Div([badge("blocks" if c["severity"] == "block" else "check", "bad" if c["severity"] == "block" else "warn"),
                        " ", c["detail"]], className="ck-row") for c in r["checks"]]

    review = []
    for f in fields:
        if f["lane"] == "mapped":
            continue
        lab, ltone = LANE[f["lane"]]
        st, stone = STATUS[f["status"]]
        cid = f"{tr['id']}:{f['field']}"
        controls = None
        if ed and not tr["finalized_at"] and f["lane"] == "proposed" and f["status"] == "open":
            controls = html.Div([
                html.Button("Accept", id=act(f"tp-accept:{cid}"), className="btn small primary") if f.get("value") is not None else None,
                dcc.Input(id=field(f"tp-val:{f['field']}"), placeholder="value", type="number", className="inp small", style={"width": "110px"}),
                dcc.Input(id=field(f"tp-note:{f['field']}"), placeholder="where it comes from / why", className="inp small", style={"width": "220px"}),
                html.Button("Use this value", id=act(f"tp-edit:{cid}"), className="btn small"),
                html.Button("Reject", id=act(f"tp-reject:{cid}"), className="btn small"),
            ], className="btn-row", style={"marginTop": "8px", "flexWrap": "wrap"})
        review.append(html.Div([
            html.Div([html.Span(f["label"], className="card-title"), badge(lab, ltone), badge(st, stone),
                      html.Span(f"conf. {f['confidence']:.0%}", className="muted small") if f.get("confidence") is not None and f["lane"] == "proposed" else None],
                     className="chips"),
            html.Div([html.Span("Cell ", className="muted"), html.Code(f.get("cell") or f["expected_cell"]),
                      html.Span(f" · row “{f.get('row_label') or '—'}” · value ", className="muted"), html.B(_val(f)),
                      html.Span(f" · expected at {f['expected_cell']}", className="muted")], className="small"),
            html.Div(f["reason"], className="muted small"),
            html.Div(f"{who(f['decided_by'])}: {f.get('note') or 'accepted'}", className="small") if f.get("decided_by") else None,
            controls,
        ], className="card", style={"marginBottom": "10px"}))

    mapped_rows = [{"label": f["label"], "cell": f["cell"], "value": _val(f)} for f in fields if f["lane"] == "mapped"]
    mapped = html.Details([html.Summary(f"{len(mapped_rows)} field(s) mapped by rule"),
                           table([("label", "Field", ""), ("cell", "Cell", ""), ("value", "Value", "num")], mapped_rows)],
                          className="fold") if mapped_rows else None

    actions = []
    if mode == "extract":
        actions = []
    elif tr["finalized_at"]:
        w = r.get("written", {})
        actions.append(html.A("Download valuation workbook", href=f"/files/workbook/transfer/{tr['id']}", className="btn primary"))
        actions.append(html.Span(f"{len(w.get('underwriter', []))} from the underwriter file, {len(w.get('data_pull', []))} from "
                                 f"Valor's data pull, {len(w.get('template', []))} left for you", className="muted small"))
    elif ed:
        actions.append(html.Button("Write the valuation workbook", id=act(f"tp-finalize:{tr['id']}"),
                                   className="btn primary", disabled=r["status"] != "ready"))
    actions.append(html.A("Extraction report (CSV)", href=f"/files/workbook/transfer/{tr['id']}.csv", className="btn small"))
    title = f"From the input workbook: {tr['filename']}" if mode == "extract" else f"Transfer from {tr['filename']}"
    if mode == "extract" and tr["finalized_at"]:
        status_txt, tone = "Decided; written to the output workbook", "good"
    elif mode == "extract":
        status_txt = {"ready": "All fields settled", "review": "Proposals to decide", "blocked": "Blocked"}[r["status"]]
    return section(title, [
        head_kpis,
        html.Div(checks, className="ck-list", style={"margin": "8px 0"}) if checks else None,
        html.Div(review) if review else html.Div("Every field was found where the map expects it.", className="muted"),
        mapped,
        html.Div(actions, className="btn-row", style={"marginTop": "12px", "alignItems": "center"}),
    ], right=html.Div([rag_chip({"good": "green", "warn": "amber", "bad": "red"}[tone], status_txt),
                       html.Span(f"{who(tr['actor'])} · {_ts(tr['ts'])}", className="muted small")], className="chips"),
        tip_text="Mapped: found at the expected cell under the expected label. Proposed: the row moved or was renamed; "
                 "Claude chose a cell and the value is read from it. Blocked: a needed field or a check failed.")


def _versions_panel(case, ed):
    vs = versions.list_versions(case["id"])
    upload_row = html.Div([dcc.Input(id=field("ver-note"), placeholder="What this version changes (required)",
                                     className="inp", style={"minWidth": "320px"}),
                           _upload("wbv", "Upload a version", primary=not vs)], className="btn-row",
                          style={"alignItems": "center"}) if ed else None
    if not vs:
        return section("Versions of your workbook", [html.Div("Work in Excel as usual. Upload each version you save; "
                                                              "Valor shows what moved and why.", className="muted"), upload_row])
    s = versions.summary(case["id"])
    cur = s["current"]
    o = cur["outputs"]
    kp = []
    if o.get("conclusion.mid") is not None:
        kp.append(("Concluded value, mid", money(o["conclusion.mid"]),
                   f"range {money(o.get('conclusion.low'))} to {money(o.get('conclusion.high'))}", "accent"))
        for k in ("dcf.mid", "trading_comps.mid", "precedents.mid"):
            if o.get(k) is not None:
                kp.append((versions.OUTPUT_LABELS[k], money(o[k])))
    else:
        for k in ("liquidation.low", "liquidation.high", "distressed_gc.low", "distressed_gc.high"):
            if o.get(k) is not None:
                kp.append((versions.OUTPUT_LABELS[k], money(o[k])))
    if s["mid_change"] is not None and s["n_versions"] > 1:
        kp.append(("Change since v1", money(s["mid_change"]), "concluded mid"))
    moved = [html.Li(f"{m['label']}: {fmt(m['from'], 'pct' if abs(m['from']) < 1.5 else '')} → "
                     f"{fmt(m['to'], 'pct' if abs(m['to']) < 1.5 else '')}") for m in s["moved"]]
    rows = []
    for v in reversed(vs):
        ch = v["changes"]
        mid = next((x for x in ch.get("outputs", []) if x["key"] == "conclusion.mid"), None)
        rows.append(html.Div([
            html.Div([html.Span(f"v{v['n']}", className="card-title"), badge("final", "good") if v["final"] else None,
                      html.Span(v["note"]), html.Span(f"{who(v['actor'])} · {_ts(v['ts'])}", className="muted small")], className="chips"),
            html.Div("First version." if ch.get("first") else
                     (f"{len(ch['inputs'])} assumption(s) changed since v{ch['since']}" +
                      (f"; concluded mid {money(mid['from'])} → {money(mid['to'])}" if mid else "")), className="muted small"),
            table([("label", "Assumption", ""), ("from", "Was", "num"), ("to", "Now", "num")],
                  [{"label": c["label"], "from": fmt(c["from"], "pct" if abs(c["from"]) < 1.5 else ""),
                    "to": fmt(c["to"], "pct" if abs(c["to"]) < 1.5 else "")} for c in ch.get("inputs", [])]) if ch.get("inputs") else None,
            html.Div([dcc.Input(id=field(f"ver-why:{v['id']}"), placeholder="Why this version is final", className="inp small",
                                style={"minWidth": "260px"}),
                      html.Button("Mark final", id=act(f"ver-final:{v['id']}"), className="btn small primary")],
                     className="btn-row", style={"marginTop": "6px"}) if ed and not v["final"] else None,
        ], className="card", style={"marginBottom": "10px"}))
    return section("Versions of your workbook", [
        kpis(kp),
        html.Div([html.Div("Moved most since v1", className="mini-label"), html.Ul(moved)], style={"margin": "8px 0"}) if moved else None,
        upload_row, html.Div(rows, style={"marginTop": "12px"}),
    ], right=html.Div([badge("final" if s["is_final"] else "no final yet", "good" if s["is_final"] else "warn"),
                       badge(f"{s['n_versions']} version(s)")], className="chips"),
        tip_text="Marking a version final carries its assumptions into the case, each logged as an input change with "
                 "your reason. The challenge, opinion and memo then work from them.")


def workbook_step(case, t, uid, ctx):
    ed = _editable(case)
    tr = transfer.latest(case["id"])
    head = step_head("Workbook", [tip("Excel stays your tool. Valor fills the valuation workbook from the underwriter's "
                                      "file, then reads each version you save.")],
                     _upload("uw", "Upload underwriter file" if not tr else "New underwriter file", primary=not tr) if ed else None)
    parts = [head]
    if not tr:
        parts.append(section("Transfer from the underwriter file", [
            html.Div("Upload the underwriter's workbook. Valor recognizes the template version, copies every field it finds "
                     "where expected, asks you about the rest, and writes a filled copy of the valuation template.",
                     className="muted")]))
    else:
        parts.append(_transfer_panel(case, tr, ed))
    parts.append(_versions_panel(case, ed))
    return html.Div(parts)
