"""Valor Dash app: shell, routing and callbacks. Run with `python -m valor` (or `python app.py`)."""

from __future__ import annotations

import base64
import csv
import io
import time
from pathlib import Path

from dash import ALL, Dash, Input, Output, State, ctx, dcc, html, no_update
from flask import Response, abort, send_file

from valor import casefiles
from valor import profile as profile_mod
from valor import service, share, store
from valor import transfer as transfer_mod
from valor import versions as versions_mod
from valor.agent import runner
from valor.config import settings, user, users
from valor.fmt import display_value, fmt, parse_input
from valor.report import findings as findings_mod
from valor.report import render as report_render
from valor.ui.pages import case as case_page
from valor.ui.pages import cases as cases_page
from valor.ui.pages import engine as engine_page
from valor.ui.pages import requests as requests_page

FONTS = ("https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght,SOFT,WONK@0,9..144,300..700,0..100,0..1;"
         "1,9..144,300..700,0..100,0..1&family=Hanken+Grotesk:wght@400..700&display=swap")

app = Dash(__name__, title="Valor", suppress_callback_exceptions=True, update_title=None,
           assets_folder=str(Path(__file__).parent / "assets"), external_stylesheets=[FONTS])
app.index_string = app.index_string.replace("<html>", '<html lang="en" data-theme="light">')
server = app.server
LAST_PARITY: dict = {}
_LAST_PULL = [0.0]


@server.after_request
def _save_cases(resp):
    """After every request, save the cases changed on this laptop to the shared case folder."""
    if store.DIRTY:
        try:
            casefiles.flush()
        except Exception:  # noqa: BLE001 - the next request tries again
            pass
    return resp


def _pull_cases(force: bool = False) -> None:
    """Read in cases changed on other laptops (at most every few seconds)."""
    if force or time.time() - _LAST_PULL[0] > 3:
        _LAST_PULL[0] = time.time()
        try:
            casefiles.pull()
        except Exception:  # noqa: BLE001
            pass


def _masthead():
    cfg = settings()["app"]
    mode = runner.mode()
    return html.Header(html.Div([
        dcc.Link([html.Div("V", className="brand-mark"),
                  html.Div([html.Div(cfg["title"], className="brand-name"), html.Div(cfg["subtitle"], className="eyebrow")])],
                 href="/", className="brand"),
        html.Div([
            dcc.Link("Requests", href="/requests", className="masthead-link"),
            dcc.Link("Cases", href="/", className="masthead-link"),
            dcc.Link("New case", href="/new", className="masthead-link"),
            dcc.Link("Engine", href="/engine", className="masthead-link"),
            html.Span(f"agent: {mode}", className=f"mode-chip {mode}",
                      title="claude = Claude Code headless (claude -p); mock = deterministic rules"),
            html.Div([html.Span("Acting as", className="eyebrow"),
                      dcc.Dropdown(id="user", clearable=False, searchable=False, persistence=True, persistence_type="local",
                                   value=users()[0]["id"], style={"width": "250px"},
                                   options=[{"label": f"{u['name']} · {u['role']}", "value": u["id"]} for u in users()])],
                     className="user-pick"),
        ], className="masthead-tools"),
    ], className="masthead-row"), className="masthead")


def _modal(prefix: str, title_id: str, body: list) -> html.Div:
    return html.Div(html.Div([html.Div(html.H2(id=title_id, className="modal-title"), className="modal-head"),
                              html.Div(body, className="modal-body")], className="modal", role="dialog"),
                    id=f"{prefix}-modal", className="modal-backdrop hidden")


app.layout = html.Div([
    dcc.Location(id="url"),
    dcc.Store(id="tick", data=0),
    dcc.Store(id="adj-key"),
    dcc.Store(id="rec-target"),
    dcc.Store(id="whatif", data={}, storage_type="session"),
    html.Div([html.Span("Demonstration only", className="eyebrow"),
              html.Span("Mock data. Not a credit decision. Templates, thresholds and roles are illustrative.")],
             className="demo-banner", role="note"),
    _masthead(),
    html.Main(html.Div(id="page"), className="page"),
    html.Div(id="toast"),
    dcc.Loading(html.Div(id="busy"), delay_show=250, className="busy-wrap",
                custom_spinner=html.Div(html.Div([html.Span(className="busy-dot"), "Working… agent calls can take up to a minute."],
                                                 className="busy-card"), className="busy-overlay")),
    _modal("adj", "adj-title", [
        html.Div(id="adj-context", className="small muted"),
        html.Div([html.Label("New value", htmlFor="adj-value"), dcc.Input(id="adj-value", className="inp", debounce=False),
                  html.Div(id="adj-unit", className="help")], className="field"),
        html.Div([html.Label("Rationale (required)", htmlFor="adj-rationale"),
                  dcc.Textarea(id="adj-rationale", className="inp", placeholder="Why this value? This goes to the audit trail and the report.")],
                 className="field"),
        html.Div([html.Button("Save change", id="adj-save", className="btn primary"),
                  html.Button("Reset to source", id="adj-reset", className="btn"),
                  html.Button("Cancel", id="adj-cancel", className="btn link")], className="btn-row"),
    ]),
    _modal("rec", "rec-title", [
        html.Div(id="rec-context", className="small muted"),
        html.Div([html.Label("Value to apply"), dcc.Input(id="rec-value", className="inp")], className="field", id="rec-value-wrap"),
        html.Div([html.Label("Note (required)"), dcc.Textarea(id="rec-note", className="inp")], className="field"),
        html.Div([html.Button("Confirm", id="rec-confirm", className="btn primary"),
                  html.Button("Cancel", id="rec-cancel", className="btn link")], className="btn-row"),
    ]),
    html.Footer(html.Div([html.Span(f"{settings()['app']['institution']} · prototype · all data is mock"),
                          html.Span("Numbers come from your workbook or the deterministic engine; Claude advises.")], className="page-foot"),
                className="page"),
])


def toast(msg: str, kind: str = "ok"):
    return html.Div(msg, className=f"toast {kind}", key=str(time.time()))


def _case_id(path: str | None) -> str | None:
    parts = (path or "").strip("/").split("/")
    return parts[1] if len(parts) >= 2 and parts[0] == "case" else None


# ── routing ──────────────────────────────────────────────────────────

@app.callback(Output("page", "children"), Input("url", "pathname"), Input("tick", "data"), Input("user", "value"))
def route(path, _tick, uid):
    parts = (path or "/").strip("/").split("/")
    _pull_cases()
    try:
        if parts[0] == "case" and len(parts) >= 2:
            return case_page.render(parts[1], parts[2] if len(parts) > 2 else "intake", uid)
        if parts[0] == "new":
            return cases_page.render_new(uid)
        if parts[0] == "requests":
            if len(parts) == 1:
                return requests_page.render(uid)
            return requests_page.render_new(uid) if parts[1] == "new" else requests_page.render_detail(parts[1], uid)
        if parts[0] == "engine":
            return engine_page.render(uid, LAST_PARITY.get("rows"))
        return cases_page.render(uid)
    except Exception as e:  # noqa: BLE001 - show, don't crash the page
        return html.Div(f"Error rendering page: {e}", className="notice bad")


# ── new case ─────────────────────────────────────────────────────────

@app.callback(Output("new-deal-facts", "children"), Output("new-workflow", "value"), Input("new-deal", "value"),
              prevent_initial_call=True)
def new_deal(deal_id):
    from valor.data import get_source
    from valor.workflow import suggest_workflow
    if not deal_id:
        return None, no_update
    return cases_page.deal_facts(deal_id), suggest_workflow(get_source().deal(deal_id)["risk_status"])


@app.callback(Output("new-workflow-preview", "children"), Input("new-workflow", "value"))
def new_preview(wid):
    return cases_page.workflow_preview(wid) if wid else None


@app.callback(Output("url", "pathname", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input("new-create", "n_clicks"), State("new-deal", "value"), State("new-workflow", "value"), State("user", "value"),
              prevent_initial_call=True)
def new_create(n, deal_id, wid, uid):
    if not n:
        return no_update, no_update
    if not deal_id:
        return no_update, toast("Choose a deal first.", "error")
    cid = service.create_case(deal_id, wid, uid)
    return f"/case/{cid}/inputs", toast(f"Case {cid} created. Point it at the deal's folder or upload the files.")


# ── new request ──────────────────────────────────────────────────────

@app.callback(Output({"type": "field", "name": "rq-company"}, "value"), Output({"type": "field", "name": "rq-size"}, "value"),
              Output({"type": "field", "name": "rq-rating"}, "value"), Input({"type": "field", "name": "rq-deal"}, "value"),
              prevent_initial_call=True)
def rq_prefill(deal_id):
    if not deal_id:
        return no_update, no_update, no_update
    return requests_page.deal_prefill(deal_id)


@app.callback(Output("rq-preview", "children"), Input({"type": "field", "name": "rq-size"}, "value"),
              Input({"type": "field", "name": "rq-rating"}, "value"), prevent_initial_call=True)
def rq_preview(size, rating):
    return requests_page.scope_preview(size, rating)


@app.callback(Output("url", "pathname", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input("rq-create", "n_clicks"),
              State({"type": "field", "name": ALL}, "value"), State({"type": "field", "name": ALL}, "id"), State("user", "value"),
              prevent_initial_call=True)
def rq_create(n, values, ids, uid):
    if not n:
        return no_update, no_update
    f = {i["name"]: v for i, v in zip(ids, values)}
    data = {"company": f.get("rq-company"), "deal_id": f.get("rq-deal"), "requester_name": f.get("rq-requester"),
            "requester_email": f.get("rq-email"), "deal_size_musd": f.get("rq-size"), "risk_rating": f.get("rq-rating"),
            "due_date": f.get("rq-due"), "email_link": f.get("rq-link"), "notes": f.get("rq-notes")}
    try:
        rid = service.create_request(data, uid)
    except (service.ReviewError, KeyError) as e:
        return no_update, toast(str(e).strip("'"), "error")
    return f"/requests/{rid}", toast(f"Request {rid} created. It waits for sign-off.")


# ── action dispatcher (all simple buttons) ───────────────────────────

@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Output("busy", "children", allow_duplicate=True),
              Input({"type": "act", "name": ALL}, "n_clicks"),
              State({"type": "field", "name": ALL}, "value"), State({"type": "field", "name": ALL}, "id"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def dispatch(_clicks, field_values, field_ids, path, uid, tick):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered[0]["value"]:
        return no_update, no_update, no_update
    name = trig["name"]
    fields = {i["name"]: v for i, v in zip(field_ids, field_values)}
    cid = _case_id(path)
    try:
        if name == "pull":
            r = service.pull_data(cid, uid)
            msg = f"Pulled {r['inputs']} inputs from the data source." + (f" {r['changed']} source value(s) changed." if r["changed"] else "")
        elif name == "run":
            run = service.run_valuation(cid, uid)
            c = run["results"]["conclusion"]
            msg = f"Valuation run #{run['id']}: midpoint {fmt(c['mid'])} (USD m), {len(run['checks'])} check(s)."
        elif name == "explain":
            service.explain(cid, uid)
            msg = "Commentary written."
        elif name == "recs":
            n = service.generate_recommendations(cid, uid)
            msg = f"The agent made {n} recommendation(s)."
        elif name == "submit":
            service.submit(cid, uid, fields.get("review-comment") or "")
            msg = "Submitted for review."
        elif name == "approve":
            service.approve(cid, uid, fields.get("review-comment") or "")
            msg = "Approved. The case is locked."
        elif name == "sendback":
            service.send_back(cid, uid, fields.get("review-comment") or "")
            msg = "Sent back to the analyst."
        elif name == "opinion-draft":
            d = service.draft_opinion(cid, uid)
            msg = f"Agent drafted an opinion ({d['source']}). Edit it, then save."
        elif name == "opinion-save":
            case = service.get_case(cid)
            draft = case["extras"].get("opinion_draft") or {}
            prev = case["opinion"] or {}
            conds = [c for c in (fields.get("op-conditions") or "").splitlines() if c.strip()]
            op = service.set_opinion(cid, uid, fields.get("op-verdict"), fields.get("op-rationale") or "", conds,
                                     risks=prev.get("risks") or draft.get("risks") or [],
                                     questions=prev.get("questions") or draft.get("questions") or [],
                                     source="analyst" + (" (agent draft)" if draft else ""))
            msg = f"Opinion recorded: {op['verdict_label']}."
        elif name == "report":
            r = report_render.generate(cid, fields.get("rpt-template"), uid, use_agent="agent" in (fields.get("rpt-agent") or []))
            msg = f"Report #{r['id']} generated ({r['template']['name']})."
        elif name == "gdoc":
            url = report_render.export_google(cid, uid)
            msg = f"Exported to Google Docs: {url}"
        elif name == "parity":
            from valor.config import engine_registry
            from valor.excel import workbook
            LAST_PARITY["rows"] = [workbook.parity(m) for m in engine_registry()]
            ok = sum(1 for p in LAST_PARITY["rows"] if p["ok"])
            msg = f"Parity: {ok} of {len(LAST_PARITY['rows'])} methods match the workbook."
        elif name == "profile-build":
            p = profile_mod.build(cid, uid)
            nf = [k for k, v in p["sections"].items() if v["status"] == "not_found"]
            msg = f"Deal profile built ({p['source']})." + (f" Not found: {', '.join(nf)}." if nf else "")
        elif name == "profile-edit":
            idx = int(fields.get("pe-index") or 0) - 1
            profile_mod.edit_point(cid, fields.get("pe-section"), idx, fields.get("pe-text") or "", uid, fields.get("pe-why") or "")
            msg = "Profile point updated."
        elif name.startswith("tp-finalize:"):
            t = transfer_mod.finalize(int(name.split(":")[1]), uid)
            w = t["result"]["written"]
            msg = (f"Workbook written: {len(w['underwriter'])} values from the input file, "
                   f"{sum(x['peers'] for x in w.get('peers', []))} peers, {len(w.get('default', []))} defaults. "
                   "Every cell was reopened and checked.")
        elif name.startswith(("tp-accept:", "tp-edit:", "tp-reject:")):
            verb, tid, fld = name.split(":", 2)
            decision = verb[3:]
            val = fields.get(f"tp-val:{fld}")
            transfer_mod.decide(int(tid), fld, decision, uid, value=None if val in (None, "") else float(val),
                                note=fields.get(f"tp-note:{fld}") or "")
            msg = {"accept": "Proposal accepted.", "edit": "Value entered.", "reject": "Proposal rejected."}[decision]
        elif name.startswith("tp-preview:"):
            transfer_mod.preview(int(name.split(":")[1]), uid)
            msg = "Preview ready. Check each cell and the flagged items, then confirm and write."
        elif name == "tp-restart":
            service.restart_transfer(cid, uid, fields.get("tp-restart-why") or "")
            msg = "New transfer started. Preview it before writing."
        elif name.startswith("tp-ack:"):
            _, tid, check = name.split(":", 2)
            transfer_mod.acknowledge(int(tid), check, uid, fields.get(f"ack:{check}") or "")
            msg = "Confirmed. Your note is in the audit trail."
        elif name == "mk-confirm":
            service.confirm_market(cid, uid)
            msg = "Market data confirmed. Next: transfer to the workbook."
        elif name == "mk-pull":
            st = service.pull_market(cid, uid)
            msg = f"Market data pulled for {st['sector']}, as of {st['as_of']}."
        elif name == "in-pick":
            from valor import inputs as inputs_mod
            chosen = inputs_mod.choose_folder(service.input_state(cid).get("folder"))
            if not chosen:
                return no_update, toast("No folder chosen."), ""
            st = service.set_input_folder(cid, chosen, uid)
            msg = f"{len(st['files'])} file(s) found in {Path(chosen).name}. Check the types, then confirm."
            warned = sum(1 for f in st["files"] if f.get("warn"))
            if warned:
                msg += f" {warned} need converting."
        elif name == "in-folder":
            st = service.set_input_folder(cid, fields.get("in-folder") or "", uid)
            msg = f"{len(st['files'])} file(s) found. Check the types, then confirm."
        elif name == "in-scan":
            st = service.scan_inputs(cid, uid)
            msg = f"{len(st['files'])} file(s) found."
        elif name == "in-confirm":
            service.confirm_inputs(cid, uid)
            msg = "Files confirmed. Next: run the extraction."
        elif name == "ex-run":
            r = service.run_extraction(cid, uid)
            tr = r["transfer"]
            n_open = sum(1 for f in tr["result"]["fields"].values() if f["lane"] == "proposed" and f["status"] == "open") if tr else 0
            msg = "Extraction done." + (f" {n_open} proposal(s) to decide." if n_open else "")
        elif name == "fd-draft":
            service.draft_findings(cid, uid)
            msg = "Findings drafted from the final version."
        elif name == "fd-edit":
            service.edit_findings(cid, fields.get("fd-text") or "", uid)
            msg = "Findings text saved."
        elif name == "fd-share":
            service.findings_share_link(cid, fields.get("fd-to") or "", uid)
            msg = "Email prepared. Use Open in Gmail; Valor does not send it."
        elif name == "fd-confirm":
            service.record_confirmation(cid, fields.get("fd-name") or "", fields.get("fd-resp") or "", fields.get("fd-note") or "", uid)
            msg = "Answer recorded."
        elif name.startswith("case-keep:"):
            _, ccid, key = name.split(":", 2)
            service.resolve_case_conflict(ccid, key, uid)
            msg = "Version kept. The other version is in the case's history folder; its audit entries are kept."
        elif name == "rq-merge":
            r = service.merge_tracker_conflicts(uid)
            bits = [f"{len(r['added'])} added", f"{len(r['renumbered'])} renumbered", f"{len(r['updated'])} updated from the copy",
                    f"{len(r['kept'])} kept as they were"]
            ren = "; ".join(f"{a} is now {b}" for a, b in r["renumbered"].items())
            msg = f"Merged {len(r['copies'])} copy: " + ", ".join(bits) + "." + (f" {ren}." if ren else "")
        elif name == "rq-sync":
            done = service.sync_requests(uid)
            msg = f"{len(done)} request(s) marked delivered." if done else "Nothing to sync: no linked case is newly approved."
        elif name.startswith(("rq-approve:", "rq-ask:", "rq-reject:")):
            decision, rid = name[3:].split(":", 1)
            lvl = fields.get("rq-level")
            out = service.sign_off(rid, uid, decision, fields.get("rq-reason") or "", level=lvl, owner=fields.get("rq-owner"))
            msg = {"approve": f"Signed off at level {out.get('level')}; assigned to {user(out.get('owner') or uid)['name']}.",
                   "ask": "Marked as waiting for the requester. Draft the email from the request.",
                   "reject": "Request rejected."}[decision]
        elif name.startswith("rq-reply:"):
            service.record_reply(name.split(":", 1)[1], uid, fields.get("rq-reply") or "")
            msg = "Reply recorded. The request is back for sign-off."
        elif name.startswith("rq-start:"):
            cid = service.start_case(name.split(":", 1)[1], uid, deal_id=fields.get("rq-start-deal"), workflow=fields.get("rq-start-wf"))
            msg = f"Case {cid} created and linked. The request is in valuation."
        elif name.startswith("rq-linkcase:"):
            if not fields.get("rq-link-case"):
                raise service.ReviewError("Choose a case to link.")
            cid = service.start_case(name.split(":", 1)[1], uid, case_id=fields.get("rq-link-case"))
            msg = f"Case {cid} linked. The request is in valuation."
        elif name.startswith("rq-close:"):
            service.close_request(name.split(":", 1)[1], uid, fields.get("rq-close-note") or "")
            msg = "Request closed."
        elif name.startswith("ver-final:"):
            vid = int(name.split(":")[1])
            v = versions_mod.mark_final(vid, uid, fields.get(f"ver-why:{vid}") or "")
            msg = f"Version {v['n']} is final; {len(v['applied'])} assumption(s) carried into the case. Re-run the valuation."
        else:
            return no_update, no_update, no_update
        return (tick or 0) + 1, toast(msg), ""
    except (transfer_mod.TransferError, versions_mod.VersionError, profile_mod.ProfileError) as e:
        return no_update, toast(str(e), "error"), ""
    except service.ReviewError as e:
        return no_update, toast(str(e), "error"), ""
    except Exception as e:  # noqa: BLE001
        return no_update, toast(f"{type(e).__name__}: {e}", "error"), ""


# ── input adjustment modal ───────────────────────────────────────────

@app.callback(Output("adj-key", "data"), Output("adj-modal", "className"), Output("adj-title", "children"),
              Output("adj-context", "children"), Output("adj-value", "value"), Output("adj-unit", "children"),
              Output("adj-rationale", "value"),
              Input({"type": "adj-open", "key": ALL}, "n_clicks"), State("url", "pathname"), prevent_initial_call=True)
def adj_open(_n, path):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered[0]["value"]:
        return (no_update,) * 7
    row = store.one("SELECT * FROM case_inputs WHERE case_id = ? AND key = ?", (_case_id(path), trig["key"]))
    unit_help = {"pct": "Percent, e.g. 7.5 for 7.5%", "x": "Multiple, e.g. 8.5", "musd": "USD millions", "num": "Number"}[row["unit"]]
    context = [html.Div(["Source: ", html.Span(row["source_ref"], className="src")]),
               html.Div(f"Source value {fmt(row['source_value'], row['unit'])} · current {fmt(row['value'], row['unit'])}")]
    return trig["key"], "modal-backdrop", f"Adjust: {row['label']}", context, display_value(row["value"], row["unit"]), unit_help, ""


@app.callback(Output("adj-modal", "className", allow_duplicate=True), Output("tick", "data", allow_duplicate=True),
              Output("toast", "children", allow_duplicate=True),
              Input("adj-save", "n_clicks"), Input("adj-reset", "n_clicks"), Input("adj-cancel", "n_clicks"),
              State("adj-key", "data"), State("adj-value", "value"), State("adj-rationale", "value"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def adj_save(_s, _r, _c, key, value, rationale, path, uid, tick):
    if ctx.triggered_id == "adj-cancel":
        return "modal-backdrop hidden", no_update, no_update
    cid = _case_id(path)
    row = store.one("SELECT * FROM case_inputs WHERE case_id = ? AND key = ?", (cid, key))
    try:
        if ctx.triggered_id == "adj-reset":
            new = row["source_value"]
        else:
            try:
                new = parse_input(value, row["unit"])
            except (TypeError, ValueError):
                return no_update, no_update, toast("Enter a number.", "error")
        service.adjust_input(cid, key, new, rationale, uid)
    except service.ReviewError as e:
        return no_update, no_update, toast(str(e), "error")
    return "modal-backdrop hidden", (tick or 0) + 1, toast(f"{row['label']}: {fmt(row['value'], row['unit'])} → {fmt(new, row['unit'])}. Re-run the valuation to update results.")


# ── recommendation decisions ─────────────────────────────────────────

@app.callback(Output("rec-target", "data"), Output("rec-modal", "className"), Output("rec-title", "children"),
              Output("rec-context", "children"), Output("rec-value", "value"), Output("rec-value-wrap", "className"),
              Output("rec-note", "value"), Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "rec-accept", "id": ALL}, "n_clicks"), Input({"type": "rec-edit", "id": ALL}, "n_clicks"),
              Input({"type": "rec-reject", "id": ALL}, "n_clicks"), State("user", "value"), State("tick", "data"),
              prevent_initial_call=True)
def rec_click(_a, _e, _r, uid, tick):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered[0]["value"]:
        return (no_update,) * 9
    rec = store.one("SELECT * FROM recommendations WHERE id = ?", (trig["id"],))
    if trig["type"] == "rec-accept":
        try:
            service.decide_recommendation(rec["id"], "accept", uid)
        except service.ReviewError as e:
            return (no_update,) * 8 + (toast(str(e), "error"),)
        return (no_update,) * 7 + ((tick or 0) + 1, toast(f"Accepted: {rec['title']}" + (". Re-run the valuation." if rec["field"] else ".")))
    unit = "musd"
    if rec["field"]:
        unit = store.one("SELECT unit FROM case_inputs WHERE case_id = ? AND key = ?", (rec["case_id"], rec["field"]))["unit"]
    mode = "edit" if trig["type"] == "rec-edit" else "reject"
    title = ("Edit and apply: " if mode == "edit" else "Reject: ") + rec["title"]
    value = display_value(rec["proposed_value"], unit) if rec["proposed_value"] is not None else ""
    return ({"id": rec["id"], "mode": mode, "unit": unit}, "modal-backdrop", title, rec["rationale"], value,
            "field" if mode == "edit" else "field hidden", "", no_update, no_update)


@app.callback(Output("rec-modal", "className", allow_duplicate=True), Output("tick", "data", allow_duplicate=True),
              Output("toast", "children", allow_duplicate=True),
              Input("rec-confirm", "n_clicks"), Input("rec-cancel", "n_clicks"), State("rec-target", "data"),
              State("rec-value", "value"), State("rec-note", "value"), State("user", "value"), State("tick", "data"),
              prevent_initial_call=True)
def rec_confirm(_c, _x, target, value, note, uid, tick):
    if ctx.triggered_id == "rec-cancel" or not target:
        return "modal-backdrop hidden", no_update, no_update
    try:
        v = parse_input(value, target["unit"]) if target["mode"] == "edit" else None
        service.decide_recommendation(target["id"], target["mode"], uid, value=v, note=note)
    except (TypeError, ValueError):
        return no_update, no_update, toast("Enter a number.", "error")
    except service.ReviewError as e:
        return no_update, no_update, toast(str(e), "error")
    return "modal-backdrop hidden", (tick or 0) + 1, toast("Recorded." + (" Re-run the valuation." if target["mode"] == "edit" else ""))


@app.callback(Output("tick", "data", allow_duplicate=True), Input("explain-poll", "n_intervals"),
              State("url", "pathname"), State("tick", "data"), prevent_initial_call=True)
def explain_poll(_n, path, tick):
    run = service.latest_run(_case_id(path) or "")
    if run and (run.get("explanation") or not service.explanation_pending(run["id"])):
        return (tick or 0) + 1                      # re-render: the commentary is in (or generation stopped)
    return no_update


# ── what-if sandbox and reviewer challenges ──────────────────────────

@app.callback(Output("whatif-list", "children"), Output("whatif-result", "children"),
              Input("whatif", "data"), Input("whatif-mount", "data"))
def whatif_show(store_data, case_id):
    if not case_id:
        return no_update, no_update
    return case_page.whatif_result(case_id, (store_data or {}).get(case_id, {}))


@app.callback(Output("whatif-value", "value"), Output("whatif-unit", "children"), Input("whatif-key", "value"),
              State("whatif-mount", "data"), prevent_initial_call=True)
def whatif_pick(key, case_id):
    if not key:
        return no_update, ""
    row = store.one("SELECT * FROM case_inputs WHERE case_id = ? AND key = ?", (case_id, key))
    hint = {"pct": "Percent, e.g. 7.5 for 7.5%", "x": "Multiple, e.g. 8.5", "musd": "USD millions", "num": "Number", "yrs": "Years"}
    return display_value(row["value"], row["unit"]), f"{hint.get(row['unit'], '')} · source {fmt(row['source_value'], row['unit'])}"


@app.callback(Output("whatif", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input("whatif-add", "n_clicks"), Input("whatif-clear", "n_clicks"), Input({"type": "whatif-rm", "key": ALL}, "n_clicks"),
              State("whatif-key", "value"), State("whatif-value", "value"), State("whatif", "data"), State("whatif-mount", "data"),
              prevent_initial_call=True)
def whatif_edit(_a, _c, _r, key, value, data, case_id):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered[0]["value"]:
        return no_update, no_update
    data = dict(data or {})
    cur = dict(data.get(case_id, {}))
    if trig == "whatif-clear":
        cur = {}
    elif isinstance(trig, dict):
        cur.pop(trig["key"], None)
    else:
        if not key:
            return no_update, toast("Choose an assumption.", "error")
        row = store.one("SELECT unit FROM case_inputs WHERE case_id = ? AND key = ?", (case_id, key))
        try:
            cur[key] = parse_input(value, row["unit"])
        except (TypeError, ValueError):
            return no_update, toast("Enter a number.", "error")
    data[case_id] = cur
    return data, no_update


@app.callback(Output("whatif", "data", allow_duplicate=True), Output("tick", "data", allow_duplicate=True),
              Output("toast", "children", allow_duplicate=True), Output("url", "pathname", allow_duplicate=True),
              Input("whatif-sendback", "n_clicks"), State("whatif-comment", "value"), State("whatif", "data"),
              State("whatif-mount", "data"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def whatif_sendback(n, comment, data, case_id, uid, tick):
    if not n:
        return no_update, no_update, no_update, no_update
    try:
        k = service.send_back_with_challenges(case_id, uid, (data or {}).get(case_id, {}), comment or "")
    except service.ReviewError as e:
        return no_update, no_update, toast(str(e), "error"), no_update
    data = dict(data or {})
    data.pop(case_id, None)
    return data, (tick or 0) + 1, toast(f"Sent back with {k} challenge(s)."), f"/case/{case_id}/approval"


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "chal-accept", "id": ALL}, "n_clicks"), Input({"type": "chal-decline", "id": ALL}, "n_clicks"),
              State({"type": "chal-note", "id": ALL}, "value"), State({"type": "chal-note", "id": ALL}, "id"),
              State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def challenge_resolve(_a, _d, notes, note_ids, uid, tick):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered[0]["value"]:
        return no_update, no_update
    note = {i["id"]: v for i, v in zip(note_ids, notes)}.get(trig["id"], "")
    try:
        service.resolve_challenge(trig["id"], "accept" if trig["type"] == "chal-accept" else "decline", uid, note or "")
    except service.ReviewError as e:
        return no_update, toast(str(e), "error")
    return (tick or 0) + 1, toast("Challenge answered." + (" Re-run the valuation." if trig["type"] == "chal-accept" else ""))


# ── report template upload ───────────────────────────────────────────

@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "upload", "name": "rpt"}, "contents"), State({"type": "upload", "name": "rpt"}, "filename"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def upload_template(contents, filename, path, uid, tick):
    if not contents or not contents[0]:
        return no_update, no_update
    raw = base64.b64decode(contents[0].split(",", 1)[1])
    try:
        sample = findings_mod.build(_case_id(path), uid)
        sample.update(narrative={"executive_summary": "", "methodology_commentary": "", "key_judgements": "", "conclusion": ""},
                      narrative_source="none", narrative_unverified=[])
        meta = report_render.save_uploaded(filename[0], raw, sample)
    except service.ReviewError as e:
        return no_update, toast(str(e), "error")
    store.audit(_case_id(path), uid, "template_uploaded", details={"template": meta["id"]})
    return (tick or 0) + 1, toast(f"Template “{meta['name']}” added. Choose it from the list.")


# ── option 2 uploads: underwriter file, loan documents, workbook versions ──

def _raw(contents: str) -> bytes:
    return base64.b64decode(contents.split(",", 1)[1])


def _as_list(x) -> list:
    """dcc.Upload gives a string for one file and a list for several; this always returns a list."""
    if x is None:
        return []
    return [x] if isinstance(x, str) else list(x)


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "upload", "name": "uw"}, "contents"), State({"type": "upload", "name": "uw"}, "filename"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def upload_underwriter(contents, filename, path, uid, tick):
    contents, filename = _as_list(contents), _as_list(filename)
    if not contents:
        return no_update, no_update
    try:
        t = transfer_mod.start(_case_id(path), filename[0], _raw(contents[0]), uid)
    except (transfer_mod.TransferError, service.ReviewError) as e:
        return no_update, toast(str(e), "error")
    f = t["result"]["fields"].values()
    n = {lane: sum(1 for x in f if x["lane"] == lane) for lane in ("mapped", "proposed", "blocked")}
    return (tick or 0) + 1, toast(f"{t['template']} {t['version']}: {n['mapped']} mapped, {n['proposed']} to decide, "
                                  f"{n['blocked']} blocked.", "error" if n["blocked"] else "ok")


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "upload", "name": "docs"}, "contents"), State({"type": "upload", "name": "docs"}, "filename"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def upload_documents(contents, filenames, path, uid, tick):
    contents, filenames = _as_list(contents), _as_list(filenames)
    if not contents:
        return no_update, no_update
    added, errors = 0, []
    for c, fn in zip(contents, filenames):
        try:
            profile_mod.add_document(_case_id(path), fn, _raw(c), uid)
            added += 1
        except (profile_mod.ProfileError, service.ReviewError) as e:
            errors.append(str(e))
    msg = f"Added {added} document(s)." + (" " + " ".join(errors) if errors else "")
    return (tick or 0) + 1, toast(msg, "error" if errors and not added else "ok")


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "upload", "name": "wbv"}, "contents"), State({"type": "upload", "name": "wbv"}, "filename"),
              State({"type": "field", "name": ALL}, "value"), State({"type": "field", "name": ALL}, "id"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def upload_version(contents, filename, values, ids, path, uid, tick):
    contents, filename = _as_list(contents), _as_list(filename)
    if not contents:
        return no_update, no_update
    f = {i["name"]: v for i, v in zip(ids, values)}
    try:
        v = service.upload_version(_case_id(path), filename[0], _raw(contents[0]), f.get("ver-kind") or "update",
                                   f.get("ver-note") or "", uid)
    except (versions_mod.VersionError, service.ReviewError) as e:
        return no_update, toast(str(e), "error")
    n = len(v["changes"].get("inputs", []))
    return (tick or 0) + 1, toast(f"Version {v['n']} read." + ("" if v["changes"].get("first") else f" {n} assumption(s) changed.")
                                  + (" Marked final; the engine re-computed it as a check." if v["final"] else ""))


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "upload", "name": "inp"}, "contents"), State({"type": "upload", "name": "inp"}, "filename"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def upload_inputs(contents, filename, path, uid, tick):
    contents, filename = _as_list(contents), _as_list(filename)
    if not contents:
        return no_update, no_update
    try:
        for c, n in zip(contents, filename):
            st = service.add_input_file(_case_id(path), n, _raw(c), uid)
    except service.ReviewError as e:
        return no_update, toast(str(e), "error")
    return (tick or 0) + 1, toast(f"{len(contents)} file(s) added; {len(st['files'])} in the list.")


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "in-kind", "id": ALL}, "value"), Input({"type": "in-inc", "id": ALL}, "value"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def input_file_edit(_kinds, _incs, path, uid, tick):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered or ctx.triggered[0]["value"] is None:
        return no_update, no_update
    val = ctx.triggered[0]["value"]
    try:
        if trig["type"] == "in-kind":
            changed = service.set_input_file(_case_id(path), trig["id"], uid, kind=val)
        else:
            changed = service.set_input_file(_case_id(path), trig["id"], uid, include=bool(val))
    except service.ReviewError as e:
        return no_update, toast(str(e), "error")
    return ((tick or 0) + 1, no_update) if changed else (no_update, no_update)


@app.callback(Output("tick", "data", allow_duplicate=True), Output("toast", "children", allow_duplicate=True),
              Input({"type": "mk-row", "id": ALL}, "value"),
              State("url", "pathname"), State("user", "value"), State("tick", "data"), prevent_initial_call=True)
def market_row_edit(_vals, path, uid, tick):
    trig = ctx.triggered_id
    if not trig or not ctx.triggered or ctx.triggered[0]["value"] is None:
        return no_update, no_update
    table_name, row_id = trig["id"].split("|", 1)
    try:
        changed = service.set_market_row(_case_id(path), table_name, row_id, bool(ctx.triggered[0]["value"]), uid)
    except service.ReviewError as e:
        return no_update, toast(str(e), "error")
    return ((tick or 0) + 1, no_update) if changed else (no_update, no_update)


# ── share ────────────────────────────────────────────────────────────

def _split(s):
    return [x.strip() for x in (s or "").replace(";", ",").split(",") if x.strip()]


@app.callback(Output("mail-open", "href"), Input("mail-to", "value"), Input("mail-cc", "value"),
              Input("mail-subject", "value"), Input("mail-body", "value"))
def mail_href(to, cc, subject, body):
    return share.gmail_compose_url(_split(to), _split(cc), subject or "", body or "")


@app.callback(Output("toast", "children", allow_duplicate=True), Input("mail-open", "n_clicks"),
              State("mail-to", "value"), State("mail-subject", "value"), State("url", "pathname"), State("user", "value"),
              prevent_initial_call=True)
def mail_opened(n, to, subject, path, uid):
    if not n:
        return no_update
    share.log_open(_case_id(path), uid, _split(to), subject)
    return toast("Opened in Gmail. Review and send it yourself; Valor never sends.")


@app.callback(Output("mail-subject", "value"), Output("mail-body", "value"), Output("mail-note", "children"),
              Output("busy", "children", allow_duplicate=True),
              Input({"type": "act", "name": "mail-draft"}, "n_clicks"), State("url", "pathname"), State("user", "value"),
              prevent_initial_call=True)
def mail_draft(n, path, uid):
    if not n:
        return no_update, no_update, no_update, no_update
    try:
        d = share.draft(_case_id(path), uid)
    except service.ReviewError as e:
        return no_update, no_update, str(e), ""
    note = f"Drafted by the agent ({d['source']})."
    if d["unverified"]:
        note += f" Check these figures, not found in the engine output: {', '.join(d['unverified'])}."
    return d["subject"], d["body"], note, ""


@app.callback(Output("toast", "children", allow_duplicate=True), Input({"type": "act", "name": "mail-gs"}, "n_clicks"),
              State("mail-to", "value"), State("mail-cc", "value"), State("mail-subject", "value"), State("mail-body", "value"),
              State("url", "pathname"), State("user", "value"), prevent_initial_call=True)
def mail_gs(n, to, cc, subject, body, path, uid):
    if not n:
        return no_update
    try:
        r = share.apps_script_draft(_case_id(path), uid, _split(to), _split(cc), subject, body)
    except Exception as e:  # noqa: BLE001
        return toast(str(e), "error")
    return toast(f"Gmail draft created: {r.get('url', '')}")


# ── files ────────────────────────────────────────────────────────────

@server.route("/files/report/<int:rid>/<kind>")
def report_file(rid: int, kind: str):
    rep = store.one("SELECT * FROM reports WHERE id = ?", (rid,))
    if not rep or kind not in ("html", "docx", "md"):
        abort(404)
    path = rep[f"{kind}_path"]
    return send_file(path, as_attachment=kind != "html", download_name=Path(path).name)


@server.route("/files/workbook/transfer/<int:tid>")
def transfer_workbook(tid: int):
    t = store.one("SELECT * FROM transfers WHERE id = ?", (tid,))
    if not t or not t["output_path"]:
        abort(404)
    store.audit(t["case_id"], "system", "workbook_downloaded", details={"transfer_id": tid})
    return send_file(t["output_path"], as_attachment=True, download_name=Path(t["output_path"]).name)


@server.route("/files/workbook/transfer/<int:tid>.csv")
def transfer_csv(tid: int):
    try:
        rows = transfer_mod.report_rows(transfer_mod.get(tid))
    except transfer_mod.TransferError:
        abort(404)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=transfer_{tid}.csv"})


@server.route("/files/data/<case_id>.xlsx")
def data_xlsx(case_id: str):
    import pandas as pd
    tables = service.pulled_tables(case_id)
    if not tables:
        abort(404)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        inputs = pd.DataFrame(service.get_inputs(case_id))[["grp", "label", "unit", "source_value", "value", "source_ref"]]
        inputs.columns = ["group", "input", "unit", "source value", "value used", "source"]
        inputs.to_excel(xw, sheet_name="Inputs", index=False)
        for name, df in tables.items():
            df.to_excel(xw, sheet_name=name[:31], index=False)
    store.audit(case_id, "system", "data_exported", details={"format": "xlsx", "tables": list(tables)})
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"{case_id}_data.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@server.route("/files/market/<case_id>.xlsx")
def market_xlsx(case_id: str):
    import pandas as pd

    from valor import market
    tables = service.market_tables(case_id)
    if not tables:
        abort(404)
    case = service.get_case(case_id)
    st = service.market_state(case_id)
    excluded = st.get("excluded") or {}
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        sug = pd.DataFrame(market.suggestions(case, tables, excluded))
        if not sug.empty:
            sug = sug[["group", "label", "cell", "value", "unit", "ref"]]
            sug.columns = ["group", "input", "workbook cell", "figure", "unit", "from"]
        sug.to_excel(xw, sheet_name="For the workbook", index=False)
        kept = market.kept(tables, excluded)
        for name in tables:
            rows = market.paste_rows(case["workflow"], name, kept[name])
            if rows is not None:
                sheet = f"Paste {market.peer_list(case['workflow'], name)['range'].split('!')[0]}"
                rows.to_excel(xw, sheet_name=sheet[:31], index=False)
        for name, df in tables.items():
            df = df.copy()
            if name in market.PEER_TABLES and not df.empty:
                idc = market.TABLES[name][1]
                df.insert(0, "kept", ~df[idc].astype(str).isin([str(x) for x in excluded.get(name, [])]))
            df.to_excel(xw, sheet_name=market.TABLES[name][0][:31], index=False)
    store.audit(case_id, "system", "market_data_exported", details={"format": "xlsx", "as_of": st.get("as_of")})
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"{case_id}_market_data.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@server.route("/files/data/<case_id>/<name>.csv")
def data_csv(case_id: str, name: str):
    df = service.pulled_tables(case_id).get(name)
    if df is None:
        abort(404)
    return Response(df.to_csv(index=False), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={case_id}_{name}.csv"})


@server.route("/files/audit/<case_id>.csv")
def audit_csv(case_id: str):
    rows = store.audit_trail(case_id)
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            r = dict(r)
            r["actor_name"] = user(r["actor"])["name"] if not r["actor"].startswith("agent:") else r["actor"]
            w.writerow({k: r[k] for k in rows[0].keys()})
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={case_id}_audit.csv"})


def main() -> None:
    import os
    port = int(os.environ.get("VALOR_PORT", "8050"))
    app.run(debug=os.environ.get("VALOR_DEBUG") == "1", port=port, host="127.0.0.1")


if __name__ == "__main__":
    main()
