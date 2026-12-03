"""Option 1: the workbook's tabs rebuilt in the app, recalculated from its own formulas."""

from valor import model, service, store


def _case(deal="D-1001", wf="performing"):
    cid = service.create_case(deal, wf, "a.chen")
    service.pull_data(cid, "a.chen")
    return cid


def test_workbook_recalculated_with_case_inputs_matches_the_engine():
    for deal, wf in (("D-1001", "performing"), ("D-2001", "troubled")):
        cid = _case(deal, wf)
        run = service.run_valuation(cid, "a.chen")
        calc = model.evaluate(service.input_values(cid), wf)
        rows = model.compare(calc, service.latest_run(cid), wf)
        assert rows and all(r["ok"] for r in rows), rows
        assert run


def test_editing_an_input_cell_is_an_audited_adjustment_and_recalculates():
    cid = _case()
    before = model.outputs(model.evaluate(service.input_values(cid), "performing"), "performing")["conclusion.mid"]
    service.adjust_input(cid, "erp", 0.065, "House equity risk premium for this sector.", "a.chen")
    after = model.outputs(model.evaluate(service.input_values(cid), "performing"), "performing")["conclusion.mid"]
    assert after < before
    assert any(e["event"] == "input_adjusted" and e["field"] == "erp" for e in store.audit_trail(cid))


def test_grids_mirror_the_tabs_and_mark_input_and_formula_cells():
    cid = _case()
    calc = model.evaluate(service.input_values(cid), "performing")
    assert model.sheets("performing") == ["Inputs", "DCF", "Comps", "Precedents", "Summary"]
    g = model.grid("DCF", calc, "performing")
    kinds = {c["kind"] for row in g["rows"] for c in row}
    assert {"formula", "text"} <= kinds
    inputs = [c for row in model.grid("Inputs", calc, "performing")["rows"] for c in row if c["kind"] == "input"]
    assert {c["key"] for c in inputs} >= {"erp", "g_y1", "terminal_growth"}
    outs = [c for row in g["rows"] for c in row if c.get("output")]
    assert any(c["output"] == "dcf.mid" for c in outs)
