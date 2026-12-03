"""Option 1: the Model step. The valuation workbook's tabs as live grids inside the case (valor/model.py)."""

from __future__ import annotations

from dash import dcc, html

from valor import model, service
from valor.fmt import fmt, money, pct
from valor.ui.components import badge, empty_state, kpis, notice, rag_chip, section, step_head, tip


def act(name: str) -> dict:
    return {"type": "act", "name": name}


def rail_state(case: dict, ctx: dict) -> tuple[str, str]:
    if not case["data_pulled_at"]:
        return ("", "")
    return ("", "done") if ctx.get("run") else ("open", "todo")


def _num(v, label) -> str:
    if not isinstance(v, (int, float)):
        return "" if v is None else str(v)
    if model.looks_pct(label) and abs(v) < 1.5:
        return f"{v * 100:.1f}%"
    if abs(v) >= 100:
        return f"{v:,.1f}"
    if float(v).is_integer():
        return f"{int(v)}"
    return f"{v:,.2f}"


def _cell(c: dict, inputs: dict, editable: bool):
    k = c["kind"]
    if k == "empty":
        return html.Td("")
    if k == "text":
        return html.Td(c["value"], className="mx-text" + (" mx-long" if len(str(c["value"])) > 40 else ""))
    if k == "constant":
        return html.Td(_num(c["value"], c.get("label")), className="mx-num mx-const")
    if k == "formula":
        cls = "mx-num mx-formula" + (" mx-out" if c.get("output") else "")
        return html.Td(_num(c["value"], c.get("label")), className=cls,
                       title=f"{c['addr']}  {c['formula']}" + (f"  → {c['output']}" if c.get("output") else ""))
    # input
    key = model.case_key(c["key"], inputs)
    row = inputs.get(key)
    if row is None:
        return html.Td(_num(c["value"], c.get("label")), className="mx-num mx-const")
    changed = row["value"] != row["source_value"]
    text = fmt(row["value"], row["unit"])
    title = f"{c['addr']}  {row['label']} · source {fmt(row['source_value'], row['unit'])}"
    if editable:
        body = html.Button(text, id={"type": "adj-open", "key": key}, className="mx-in-btn", title=title)
    else:
        body = html.Span(text, title=title)
    return html.Td(body, className="mx-num mx-input" + (" changed" if changed else ""))


def _grid(g: dict, inputs: dict, editable: bool):
    head = html.Tr([html.Th("", className="mx-rn")] + [html.Th(col) for col in g["columns"]])
    body = [html.Tr([html.Td(str(i + 1), className="mx-rn")] + [_cell(c, inputs, editable) for c in row])
            for i, row in enumerate(g["rows"])]
    return html.Div(html.Table([html.Thead(head), html.Tbody(body)], className="mx"), className="mx-wrap")


def model_step(case, t, uid, ctx):
    from valor.ui.pages.case import _editable
    cid = case["id"]
    if not case["data_pulled_at"]:
        return empty_state("Pull the data first", dcc.Link("Scope →", href=f"/case/{cid}/scope", className="btn"))
    wf = case["workflow"]
    rows = {r["key"]: r for r in service.get_inputs(cid)}
    values = {k: r["value"] for k, r in rows.items()}
    calc = model.evaluate(values, wf)
    run = service.latest_run(cid)
    current = service.run_is_current(cid) if run else False
    cmp_ = model.compare(calc, run, wf) if current else []
    agree = sum(1 for r in cmp_ if r["ok"])
    out = model.outputs(calc, wf)
    editable = _editable(case)
    n_changed = sum(1 for r in rows.values() if r["value"] != r["source_value"] and r["key"] in
                    {model.case_key(k, values) for k in model.input_cells(wf).values()})
    if wf == "performing":
        head_val = ("Workbook value", money(out.get("conclusion.mid")),
                    f"{money(out.get('conclusion.low'))} – {money(out.get('conclusion.high'))}", "accent")
    else:
        lo, hi = out.get("liquidation.low"), out.get("liquidation.high")
        head_val = ("Liquidation recovery", money((lo + hi) / 2) if lo and hi else "—", f"{money(lo)} – {money(hi)}", "accent")
    eng = None
    if run and wf == "performing":
        eng = run["results"]["conclusion"]["mid"]
    elif run:                                              # like for like: the engine's liquidation method
        lm = next((m for m in run["results"]["methods"] if m["method"] == "liquidation"), None)
        eng = (lm["low"] + lm["high"]) / 2 if lm else None
    stat = kpis([head_val,
                 ("Engine, latest run", money(eng) if eng is not None else "—", "current" if current else ("re-run to compare" if run else "not run"),
                  "" if current else "bad"),
                 ("Agreement", f"{agree} of {len(cmp_)}" if cmp_ else "—", "outputs within 1%" if cmp_ else None,
                  "" if agree == len(cmp_) else "bad"),
                 ("Inputs changed", str(n_changed), "brass cells")])
    action = html.Button("Re-run valuation" if run else "Run valuation", id=act("run"), className="btn primary small") \
        if editable and not current else None
    sheets = model.sheets(wf)
    tabs = [dcc.Tab(label=s, value=s, className="dtab", selected_className="dtab-on",
                    children=_grid(model.grid(s, calc, wf), rows, editable)) for s in sheets]
    blocks = [step_head("Model", [badge("in app"), tip("The valuation workbook's tabs, recalculated from its own formulas "
                                                        "as you change inputs. Click an input cell to change it; give a reason. "
                                                        "Hover a cell for its formula. The engine run stays the official valuation.")],
                        action),
              stat]
    if not editable:
        blocks.append(notice("This case can't be changed now; the model is read-only.", ""))
    blocks.append(html.Div(dcc.Tabs(tabs, value=sheets[0], className="dtabs", parent_className="dtabs-wrap"),
                           className="panel", style={"paddingTop": "10px"}))
    if cmp_:
        diff_rows = [html.Tr([html.Td(r["output"]), html.Td(_num(r["workbook"], r["output"]), className="r"),
                              html.Td(_num(r["engine"], r["output"]), className="r"),
                              html.Td(rag_chip("green" if r["ok"] else "red", f"{r['diff']:+.2%}"))]) for r in cmp_]
        blocks.append(section("Workbook against the engine", html.Div(html.Table(
            [html.Thead(html.Tr([html.Th("Output"), html.Th("Workbook", className="r"), html.Th("Engine", className="r"),
                                 html.Th("Difference")])), html.Tbody(diff_rows)], className="tbl"), className="tbl-wrap"),
            tip_text="Each mapped output cell (workbook/mapping.yaml) next to the same figure from the engine's latest run."))
    return html.Div(blocks)
