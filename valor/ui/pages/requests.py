"""Requests: the valuation request queue, kept in the tracker workbook (valor/tracker.py), and its link to cases."""

from __future__ import annotations

from dash import dcc, html

from valor import service, tracker
from valor.data import get_source
from valor.fmt import money
from valor.ui.components import (badge, empty_state, kpis, kv_table, notice, rag_chip, section, status_badge, step_head,
                                 tip, who)
from valor.workflow import suggest_workflow, templates

GROUPS = [("signoff", "Needs sign-off"), ("requester", "With requester"), ("progress", "In progress"), ("done", "Done")]
STATUS_TONE = {"pending_signoff": "accent", "awaiting_requester": "", "reply_received": "accent", "assigned": "",
               "in_valuation": "", "delivered": "good", "closed": "", "rejected": "bad"}


def act(name: str) -> dict:
    return {"type": "act", "name": name}


def field(name: str) -> dict:
    return {"type": "field", "name": name}


def status_chip(key: str) -> html.Span:
    s = tracker.status_of(key)
    return badge(s["label"] if s else (key or "—"), STATUS_TONE.get(key, ""))


def risk_chip(q: dict) -> html.Span:
    flag = q.get("risk_flag") or "no_date"
    slack = q.get("_slack")
    text = tracker.RISK_LABELS[flag] + (f" · {slack:+d}d" if isinstance(slack, int) and flag != "done" else "")
    return rag_chip(tracker.RISK_TONE[flag], text)


def _size(v) -> str:
    try:
        return money(float(v))
    except (TypeError, ValueError):
        return "—"


def _level(q: dict) -> str:
    if q.get("level"):
        return f"L{int(float(q['level']))}"
    if tracker.truthy(q.get("proposed_in_scope")) and q.get("proposed_level"):
        return f"L{int(float(q['proposed_level']))} proposed"
    if q.get("proposed_in_scope") == "FALSE":
        return "Out of scope proposed"
    return "—"


def _file_note() -> html.Div:
    p = tracker.path()
    busy = tracker.open_in_excel()
    return html.Div([html.Span("Tracker", className="eyebrow"), html.Span(p.name, className="muted small"),
                     tip(f"{p}. Valor writes the Requests and Audit log tabs; edit Mapping, Reviewers and Stages in Excel "
                         "when nobody is saving. Saves are refused while the file is open in Excel."),
                     badge("Open in Excel: saves paused", "bad") if busy else None], className="chips")


def _conflict_banner():
    copies = tracker.conflict_copies()
    if not copies:
        return None
    names = ", ".join(f.name for f in copies)
    return html.Div([
        html.Div([html.B("Google Drive left a conflicting copy of the tracker. "),
                  html.Span(f"{names}. Two laptops saved at about the same time. Saving is paused until it is merged.")]),
        html.Div([html.Button("Merge it", id=act("rq-merge"), className="btn primary small"),
                  tip("Requests only in the copy are added; an id used twice gets a new id; where both changed a request, "
                      "the later change wins and both stay in the Audit log. The copy moves to merged_copies/.")],
                 className="chips", style={"marginTop": "8px"}),
    ], className="notice accent", style={"marginBottom": "18px"})


# ── queue ────────────────────────────────────────────────────────────

def render(uid: str) -> html.Div:
    book = service.requests_view()
    reqs = book["requests"]
    head = html.Div([
        html.Div([html.Div("Front of the review", className="eyebrow"), html.H1("Requests", className="page-title")]),
        html.Div([html.Button("Sync with cases", id=act("rq-sync"), className="btn small"),
                  dcc.Link("New request", href="/requests/new", className="btn primary")], className="btn-row"),
    ], className="page-head")
    banner = _conflict_banner()
    if not reqs:
        return html.Div([head, banner, _file_note(),
                         empty_state("No requests yet", dcc.Link("New request", href="/requests/new", className="btn primary"))])
    open_ = [q for q in reqs if tracker.is_open(q["status"])]
    flag = lambda f: sum(1 for q in open_ if q.get("risk_flag") in f)  # noqa: E731
    stat = kpis([("Open", str(len(open_)), f"{len(reqs)} in the tracker"),
                 ("Needs sign-off", str(sum(1 for q in open_ if q["status"] in ("pending_signoff", "reply_received")))),
                 ("Late or at risk", str(flag(("late", "at_risk"))), f"{flag(('watch',))} on watch",
                  "bad" if flag(("late", "at_risk")) else ""),
                 ("In valuation", str(sum(1 for q in open_ if q["status"] == "in_valuation")),
                  f"{sum(1 for q in open_ if q['status'] == 'assigned')} assigned, not started")])
    by = {g: [q for q in reqs if tracker.status_of(q["status"])["group"] == g] for g, _ in GROUPS}
    chips = html.Div([html.Button(["Open", html.Span(len(open_), className="n")], className="chip on", **{"data-filter": "open"}),
                      *[html.Button([label, html.Span(len(by[g]), className="n")], className="chip", **{"data-filter": g})
                        for g, label in GROUPS],
                      html.Button(["All", html.Span(len(reqs), className="n")], className="chip", **{"data-filter": "all"})],
                     className="chips", **{"data-filter-group": "requests"})
    order = sorted(reqs, key=lambda q: (0 if tracker.is_open(q["status"]) else 1, q.get("priority") or 9999,
                                        str(q.get("due_date") or "")))
    rows = []
    for q in order:
        grp = tracker.status_of(q["status"])["group"]
        case = q.get("valor_case_id")
        rows.append(html.Tr([
            html.Td(q.get("priority") or ""),
            html.Td([dcc.Link(q["company"], href=f"/requests/{q['request_id']}", className="strong"),
                     html.Div(q["request_id"], className="muted small")]),
            html.Td(_size(q.get("deal_size_musd")), className="num r"),
            html.Td(str(q.get("risk_rating") or "—").replace(".0", ""), className="r"),
            html.Td(_level(q)),
            html.Td(who(q.get("owner")) or "—"),
            html.Td(q.get("due_date") or "—"),
            html.Td(risk_chip(q)),
            html.Td(status_chip(q["status"])),
            html.Td(dcc.Link(case, href=f"/case/{case}") if case else "—"),
        ], **{"data-group": grp, "data-open": "1" if tracker.is_open(q["status"]) else "0"},
            className="" if tracker.is_open(q["status"]) else "hidden-by-filter"))
    cols = [("#", ""), ("Company", ""), ("Size", "r"), ("Rating", "r"), ("Level", ""), ("Owner", ""), ("Due", ""),
            ("Timing", ""), ("Status", ""), ("Case", "")]
    tbl = html.Div(html.Table([html.Thead(html.Tr([html.Th(c, className=k) for c, k in cols])),
                               html.Tbody(rows, **{"data-filter-target": "requests"})], className="tbl rq-table"),
                   className="tbl-wrap")
    return html.Div([head, banner, stat, html.Div([chips, _file_note()], className="home-bar"),
                     html.Div(tbl, className="panel", style={"paddingTop": "6px"})])


# ── new request ──────────────────────────────────────────────────────

def render_new(uid: str) -> html.Div:
    deals = get_source().deals()
    opts = [{"label": f"{d.deal_id} · {d.borrower_name} · {d.request_type}", "value": d.deal_id} for d in deals.itertuples()]

    def fld(label, comp, help_=None):
        return html.Div([html.Label(label), comp, html.Div(help_, className="help") if help_ else None], className="field")

    return html.Div([
        html.Div([html.Div([html.Div("Intake", className="eyebrow"), html.H1("New request", className="page-title")])],
                 className="page-head"),
        section("Request", [
            html.Div([
                html.Div([
                    fld("Deal in the pipeline (optional)", dcc.Dropdown(id=field("rq-deal"), options=opts, placeholder="Choose a deal…"),
                        "Fills the company, size and rating. Needed later to create the case."),
                    fld("Company", dcc.Input(id=field("rq-company"), className="inp")),
                    html.Div([fld("Deal size, USD m", dcc.Input(id=field("rq-size"), type="number", className="inp")),
                              fld("Risk rating (1-10)", dcc.Input(id=field("rq-rating"), type="number", min=1, max=10, className="inp"))],
                             className="grid-2"),
                    fld("Requested date", dcc.Input(id=field("rq-due"), type="date", className="inp"),
                        "The date the requester needs the valuation by. Priority follows it."),
                ]),
                html.Div([
                    html.Div([fld("Requester", dcc.Input(id=field("rq-requester"), className="inp")),
                              fld("Requester email", dcc.Input(id=field("rq-email"), type="email", className="inp"))],
                             className="grid-2"),
                    fld("Link to the email (optional)", dcc.Input(id=field("rq-link"), className="inp",
                                                                   placeholder="Paste the mailbox thread link")),
                    fld("Notes", dcc.Textarea(id=field("rq-notes"), className="inp")),
                ]),
            ], className="grid-2"),
        ], tip_text="Read the request email and enter it here. Valor proposes scope and level from the Mapping tab; "
                    "a team lead signs off."),
        section("Proposed scope", html.Div(id="rq-preview", children=scope_preview(None, None)),
                tip_text="From the Mapping tab of the tracker: deal size band x risk rating band."),
        html.Div([html.Button("Create request", id="rq-create", className="btn primary"),
                  dcc.Link("Cancel", href="/requests", className="btn link")], className="btn-row"),
    ])


def scope_preview(size, rating):
    if size in (None, "") or rating in (None, ""):
        return html.P("Enter the deal size and risk rating.", className="muted small")
    c = service.preview_scope(size, rating)
    if not c["ok"]:
        return notice(c["reason"], "accent")
    lvl = f"Level {c['level']}" if c["in_scope"] else "Out of scope"
    return html.Div([
        html.Div([html.Div("Proposal", className="mini-label"), html.Div(lvl, className="card-title")], className="card accent"),
        html.Div([html.Div("Size band", className="mini-label"), html.Div(c["size_band"], className="card-title")], className="card"),
        html.Div([html.Div("Rating band", className="mini-label"), html.Div(c["rating_band"], className="card-title")], className="card"),
        html.Div([html.Div("Rule", className="mini-label"), html.Div(f"{c['rule_id']} v{c['rule_version']}", className="card-title")],
                 className="card"),
    ], className="cards")


def deal_prefill(deal_id: str | None) -> tuple:
    if not deal_id:
        return None, None, None
    d = get_source().deal(deal_id)
    return d["borrower_name"], float(d["commitment_musd"]), int(d["internal_rating"])


# ── one request ──────────────────────────────────────────────────────

def render_detail(rid: str, uid: str) -> html.Div:
    try:
        r = service.get_request(rid)
    except service.ReviewError as e:
        return empty_state(str(e), dcc.Link("Back to requests", href="/requests", className="btn"))
    q, book = r["request"], r["book"]
    lead = tracker.is_lead(uid, book["reviewers"])
    is_owner = uid == q.get("owner")
    st = q["status"]
    head = html.Div([
        html.Div([html.Div([dcc.Link("Requests", href="/requests"), f" · {rid}"], className="eyebrow"),
                  html.H1(q["company"], className="page-title")]),
        html.Div([status_chip(st), risk_chip(q)], className="chips"),
    ], className="page-head")

    stat = kpis([("Deal size", _size(q.get("deal_size_musd")), "USD m"),
                 ("Risk rating", str(q.get("risk_rating") or "—").replace(".0", "")),
                 ("Level", _level(q), f"rule {q.get('rule_id')} v{q.get('rule_version')}" if q.get("rule_id") else None),
                 ("Requested by", q.get("due_date") or "—",
                  f"projected {q.get('projected_finish')}" if q.get("projected_finish") else None),
                 ("Priority", str(q.get("priority") or "—"), "of open requests")])

    facts = kv_table([("Requester", f"{q.get('requester_name') or '—'}" + (f" · {q['requester_email']}" if q.get("requester_email") else "")),
                      ("Received", q.get("received_date") or "—"), ("Deal", q.get("deal_id") or "Not chosen"),
                      ("Owner", who(q.get("owner")) or "Assigned at sign-off"),
                      ("Signed off", f"{who(q.get('signed_off_by'))} · {str(q.get('signed_off_at'))[:16]}" if q.get("signed_off_by") else "—"),
                      ("Entered by", who(q.get("created_by")) or "—")])
    side = [html.Div("Notes", className="eyebrow", style={"marginBottom": "4px"}),
            html.Div(q.get("notes") or "None.", className="small", style={"whiteSpace": "pre-wrap"})]
    if q.get("email_link"):
        side.append(html.A("Open the email thread ↗", href=q["email_link"], target="_blank", className="btn small",
                           style={"marginTop": "10px"}))
    if q.get("decision_reason"):
        side += [html.Div("Sign-off reason", className="eyebrow", style={"margin": "12px 0 4px"}),
                 html.Div(q["decision_reason"], className="small")]

    blocks = [head, stat]
    gate = _gate(q, uid, lead, is_owner, book)
    if gate is not None:
        blocks.append(gate)
    blocks.append(_case_block(q))
    blocks.append(section("Request", html.Div([facts, html.Div(side)], className="grid-2")))
    blocks.append(_history(r["history"]))
    return html.Div(blocks)


def _gate(q: dict, uid: str, lead: bool, is_owner: bool, book: dict):
    rid, st = q["request_id"], q["status"]
    if st in ("pending_signoff", "reply_received"):
        if not lead:
            leads = ", ".join(r["name"] for r in tracker.leads(book["reviewers"])) or "a team lead"
            return html.Div([html.H3("Sign-off", className="panel-title"),
                             html.P(f"Waiting for {leads}. Switch the acting user to sign off.", className="muted small")],
                            className="gate")
        proposed = q.get("proposed_level") if tracker.truthy(q.get("proposed_in_scope")) else None
        lvl_opts = [{"label": f"Level {n}", "value": n} for n in (1, 2, 3)]
        owners = [{"label": f"{r['name']} · levels {r['levels']}", "value": r["user_id"]}
                  for r in book["reviewers"] if tracker.truthy(r.get("active")) and tracker._levels(r)]
        prop = (f"Grid proposes level {int(float(proposed))}." if proposed else
                "Grid proposes out of scope." if q.get("proposed_in_scope") == "FALSE" else "No grid proposal.")
        return html.Div([
            step_head("Sign-off", [badge(prop)]),
            html.Div([
                html.Div([html.Label("Level"), dcc.RadioItems(id=field("rq-level"), options=lvl_opts, className="choice-inline",
                                                             value=int(float(proposed)) if proposed else None, inline=True)],
                         className="field"),
                html.Div([html.Label("Owner (blank = assign by level and load)"),
                          dcc.Dropdown(id=field("rq-owner"), options=owners, placeholder="Assign automatically")], className="field"),
            ], className="grid-2"),
            html.Div([html.Label("Reason (needed to reject, to ask, or to differ from the grid)"),
                      dcc.Textarea(id=field("rq-reason"), className="inp")], className="field"),
            html.Div([html.Button("Approve and assign", id=act(f"rq-approve:{rid}"), className="btn primary"),
                      html.Button("Ask the requester", id=act(f"rq-ask:{rid}"), className="btn"),
                      html.Button("Reject", id=act(f"rq-reject:{rid}"), className="btn")], className="btn-row"),
        ], className="gate")
    if st == "awaiting_requester":
        return html.Div([
            step_head("Waiting for the requester"),
            html.Div([html.A("Draft the email in Gmail ↗", href=service.clarification_link(rid, q.get("decision_reason") or ""),
                             target="_blank", className="btn small"),
                      tip("Opens a Gmail compose window with the request details. Valor never sends email.")], className="chips"),
            html.Div([html.Label("When they reply, note what they said"),
                      dcc.Textarea(id=field("rq-reply"), className="inp")], className="field", style={"marginTop": "12px"}),
            html.Div([html.Button("Record reply", id=act(f"rq-reply:{rid}"), className="btn primary"),
                      html.Button("Reject", id=act(f"rq-reject:{rid}"), className="btn") if lead else None], className="btn-row"),
            html.Div([html.Label("Reason (to reject)"), dcc.Textarea(id=field("rq-reason"), className="inp")],
                     className="field", style={"marginTop": "10px"}) if lead else None,
        ], className="panel", style={"paddingTop": "16px"})
    if st == "delivered" and (lead or is_owner):
        return html.Div([step_head("Delivered"),
                         html.Div([html.Label("Closing note (optional)"), dcc.Input(id=field("rq-close-note"), className="inp")],
                                  className="field"),
                         html.Button("Close request", id=act(f"rq-close:{rid}"), className="btn")],
                        className="panel", style={"paddingTop": "16px"})
    return None


def _case_block(q: dict) -> html.Div:
    rid, st, cid = q["request_id"], q["status"], q.get("valor_case_id")
    if cid:
        try:
            c = service.get_case(cid)
        except Exception:  # noqa: BLE001
            return section("Case", notice(f"Linked case {cid} is not in this database.", "accent"))
        run = service.latest_run(cid)
        mid = money(run["results"]["conclusion"]["mid"]) if run else "—"
        return section("Case", html.Div([
            html.Div([html.Div("Case", className="mini-label"), html.Div(dcc.Link(cid, href=f"/case/{cid}"), className="card-title"),
                      html.Div(templates()[c["workflow"]]["name"], className="card-metric")], className="card"),
            html.Div([html.Div("Status", className="mini-label"), html.Div(status_badge(c["status"])),
                      html.Div(f"analyst {who(c['created_by'])}", className="card-metric")], className="card"),
            html.Div([html.Div("Midpoint", className="mini-label"), html.Div(mid, className="big"),
                      html.Div("USD m, latest run", className="card-metric")], className="card"),
        ], className="cards"), right=dcc.Link("Open case →", href=f"/case/{cid}", className="btn primary small"),
            tip_text="The request moves to Delivered when this case is approved.")
    if st != "assigned":
        return section("Case", html.P("A case is started once the request is signed off and assigned.", className="muted small"))
    deals = get_source().deals()
    deal_opts = [{"label": f"{d.deal_id} · {d.borrower_name}", "value": d.deal_id} for d in deals.itertuples()]
    wf = suggest_workflow(get_source().deal(q["deal_id"])["risk_status"]) if q.get("deal_id") else "performing"
    unlinked = [c for c in service.list_cases() if not (service.get_case(c["id"])["extras"].get("request_id"))]
    case_opts = [{"label": f"{c['id']} · {c['borrower_name']}", "value": c["id"]} for c in unlinked]
    return section("Case", [
        html.Div([
            html.Div([html.Label("Deal"), dcc.Dropdown(id=field("rq-start-deal"), options=deal_opts, value=q.get("deal_id") or None,
                                                       placeholder="Choose the deal…")], className="field"),
            html.Div([html.Label("Workflow"), dcc.Dropdown(id=field("rq-start-wf"), value=wf, clearable=False,
                                                           options=[{"label": t["name"], "value": t["id"]} for t in templates().values()])],
                     className="field"),
        ], className="grid-2"),
        html.Div([html.Button("Create case", id=act(f"rq-start:{rid}"), className="btn primary"),
                  html.Span("or link an existing case", className="muted small"),
                  dcc.Dropdown(id=field("rq-link-case"), options=case_opts, placeholder="Case…", style={"minWidth": "240px"}),
                  html.Button("Link", id=act(f"rq-linkcase:{rid}"), className="btn")], className="btn-row"),
    ], tip_text=f"The owner ({who(q.get('owner'))}) or a team lead starts the case. The request moves to In valuation.")


def _history(events: list[dict]) -> html.Div:
    if not events:
        return section("History", html.P("No events.", className="muted small"))
    items = []
    for e in reversed(events):
        if e["event"] == "status_change":
            fr, to = tracker.status_of(e.get("from_value")), tracker.status_of(e.get("to_value"))
            what = f"{fr['label'] if fr else 'New'} → {to['label'] if to else e.get('to_value')}"
        elif e["event"] == "field_change":
            fmt_ = (lambda v: who(v) or "—") if e["field"] == "owner" else (lambda v: v or "—")
            what = f"{e['field'].replace('_', ' ').capitalize()}: {fmt_(e.get('from_value'))} → {fmt_(e.get('to_value'))}"
        elif e["event"] == "case_linked":
            what = f"Case {e.get('to_value')} linked"
        else:
            what = e["event"].replace("_", " ").capitalize()
        items.append(html.Div([html.Div([html.Div(what, className="strong"),
                                         html.Div(e["reason"], className="small muted") if e.get("reason") else None]),
                               html.Div(f"{who(e['actor']) if not str(e['actor']).startswith('system') else 'Valor'} · "
                                        f"{str(e['timestamp'])[:16]}", className="who")],
                              className="audit-item rq-event", **{"data-group": "workflow" if e["event"] == "status_change" else "input"}))
    return section("History", items, tip_text="From the tracker's Audit log tab; also in Valor's hash-chained audit log.")
