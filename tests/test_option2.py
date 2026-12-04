"""Excel-first flow (option 2): transfer, workbook versions, deal profile."""

from pathlib import Path

import pytest
from openpyxl import load_workbook

from valor import profile, service, store, transfer, versions
from valor.report import findings

ROOT = Path(__file__).resolve().parents[1]
UW = ROOT / "data" / "mock" / "underwriter"
DOCS = ROOT / "data" / "mock" / "loan_docs" / "D-1001"


@pytest.fixture
def case():
    return service.create_case("D-1001", "performing", "a.chen")


def write_workbook(cid, tid, actor="a.chen"):
    """Market data pulled and confirmed, every flagged item confirmed, then the transfer is written."""
    if not service.market_state(cid):
        service.pull_market(cid, actor)
    if not service.market_state(cid).get("confirmed_at"):
        service.confirm_market(cid, actor)
    t = transfer.preview(tid, actor)
    for c in transfer.plan(t, service.get_case(cid))["checks"]:
        if c["severity"] == "decide" and not c.get("ack"):
            transfer.acknowledge(tid, c["id"], actor, "Checked for the test.")
    return transfer.finalize(tid, actor)


def _start(cid, name):
    return transfer.start(cid, name, (UW / name).read_bytes(), "a.chen")


def test_clean_file_maps_every_field(case):
    t = _start(case, "D-1001_UW-FIN_v1.xlsx")
    lanes = {f["lane"] for f in t["result"]["fields"].values()}
    assert lanes == {"mapped"} and t["status"] == "ready"
    tg = t["result"]["targets"]
    assert tg["revenue_ltm"] == pytest.approx(402.0)          # thousands -> millions
    assert tg["da_pct_rev"] == pytest.approx(18090 / 402000)  # ratio computed by rule
    assert tg["g_y1"] == pytest.approx(0.075)


def test_moved_rows_are_proposed_with_values_read_from_cells(case):
    t = _start(case, "D-1001_UW-FIN_v1_edited.xlsx")
    f = t["result"]["fields"]
    assert f["revenue"]["lane"] == "mapped"                      # renamed to an alias: still a rule
    assert {k for k, v in f.items() if v["lane"] == "proposed"} == {"ebitda", "d_and_a", "capex", "tax_rate"}
    assert f["ebitda"]["cell"] == "Financials!E11" and f["ebitda"]["value"] == 56680
    assert t["status"] == "review"
    with pytest.raises(transfer.TransferError):
        transfer.finalize(t["id"], "a.chen")                     # open proposals block writing


def test_decisions_need_notes_and_finalize_writes_the_template(case):
    t = _start(case, "D-1001_UW-FIN_v1_edited.xlsx")
    for k in ("ebitda", "d_and_a", "capex"):
        t = transfer.decide(t["id"], k, "accept", "a.chen")
    with pytest.raises(transfer.TransferError):
        transfer.decide(t["id"], "tax_rate", "edit", "a.chen", value=0.25, note="")
    t = transfer.decide(t["id"], "tax_rate", "edit", "a.chen", value=0.25, note="Audited FY2025 statements")
    assert t["status"] == "ready"
    t = write_workbook(case, t["id"])
    ws = load_workbook(t["output_path"])["Inputs"]
    assert ws["C4"].value == pytest.approx(402.0) and ws["C5"].value == pytest.approx(56.68)
    assert "Harbor Point Logistics" in ws["A1"].value
    w = t["result"]["written"]
    assert len(w["underwriter"]) == 23 and not w["template"]            # the file's figures and its DCF inputs
    assert {x["input"] for x in w["default"]} == {"private_discount", "w_dcf", "w_comps", "w_txn"}
    assert [x["range"] for x in w["peers"]] == ["Comps!A3:C9", "Precedents!A3:C8"]
    events = [e["event"] for e in store.audit_trail(case)]
    assert events.count("transfer_accept") == 3 and "transfer_edit" in events and "transfer_finalized" in events


def test_a_wrong_row_is_caught_by_the_checks(case):
    t = _start(case, "D-1001_UW-FIN_v1_edited.xlsx")
    t = transfer.decide(t["id"], "ebitda", "edit", "a.chen", value=500000, note="typed the wrong figure")
    assert t["status"] == "blocked"
    assert any(c["check"] == "ebitda_margin" for c in t["result"]["checks"])


def test_unknown_template_version_is_refused(case, tmp_path):
    wb = load_workbook(UW / "D-1001_UW-FIN_v1.xlsx")
    wb["Cover"]["C3"] = "v9"
    p = tmp_path / "v9.xlsx"
    wb.save(p)
    with pytest.raises(transfer.TransferError, match="Unrecognized"):
        transfer.start(case, "v9.xlsx", p.read_bytes(), "a.chen")


def test_versions_show_changes_and_final_carries_inputs_into_the_case(case, tmp_path):
    t = _start(case, "D-1001_UW-FIN_v1.xlsx")
    t = write_workbook(case, t["id"])
    v0 = Path(t["output_path"])
    v1 = versions.upload(case, "v1.xlsx", v0.read_bytes(), "As transferred", "a.chen")
    assert v1["changes"]["since"] == 0 and not v1["changes"]["inputs"]   # compared with the workbook as transferred
    assert v1["outputs"]["conclusion.mid"] > 0
    wb = load_workbook(v0)
    wb["Inputs"]["C6"] = 0.05
    wb["Comps"]["C12"] = 9.0
    p = tmp_path / "v2.xlsx"
    wb.save(p)
    with pytest.raises(versions.VersionError):
        versions.upload(case, "v2.xlsx", p.read_bytes(), "", "a.chen")          # a note is required
    v2 = versions.upload(case, "v2.xlsx", p.read_bytes(), "Lower growth and multiple", "a.chen")
    assert {c["key"] for c in v2["changes"]["inputs"]} == {"g_y1", "comps_mid"}
    mid = next(o for o in v2["changes"]["outputs"] if o["key"] == "conclusion.mid")
    assert mid["delta"] < 0
    f = versions.mark_final(v2["id"], "a.chen", "Reflects the slower automation timeline")
    assert {"g_y1", "comps_mid"} <= set(f["applied"])        # comps_mid is set for the first time, from Excel
    vals = service.input_values(case)
    assert vals["g_y1"] == pytest.approx(0.05) and vals["comps_mid"] == pytest.approx(9.0)
    adj = {a["key"]: a for a in service.adjustments(case)}
    assert set(adj) == {"g_y1", "comps_mid"} and "Workbook v2 (final)" in adj["g_y1"]["rationale"]
    service.run_valuation(case, "a.chen")                   # the engine still runs on the carried inputs
    wbk = findings.build(case, "a.chen")["workbook"]
    assert wbk["version"] == 2 and wbk["mid"] == pytest.approx(v2["outputs"]["conclusion.mid"])  # official figures
    s = versions.summary(case)
    assert s["is_final"] and s["mid_change"] < 0


def test_profile_keeps_only_verified_points_and_flags_unread_pages(case):
    for name in ("credit_memo.docx", "term_sheet.pdf", "site_visit_scan.pdf"):
        profile.add_document(case, name, (DOCS / name).read_bytes(), "a.chen")
    with pytest.raises(profile.ProfileError):
        profile.add_document(case, "again.pdf", (DOCS / "term_sheet.pdf").read_bytes(), "a.chen")
    p = profile.build(case, "a.chen")
    assert all(s["status"] == "found" for s in p["sections"].values())
    assert "site_visit_scan.pdf p. 1" in p["note"]["unread"]
    pt = p["sections"]["risks"]["points"][0]
    assert pt["doc"] == "credit_memo.docx" and pt["loc"].startswith("§")

    chs = profile.chunks(profile.documents(case))
    made_up = {"risks": {"points": [{"text": "A made-up risk", "doc": "credit_memo.docx", "loc": "§ Transaction",
                                     "quote": "this sentence is not in the memo"}]}}
    kept, dropped = profile.verify(made_up, chs)
    assert dropped == 1 and kept["risks"]["status"] == "not_found"


def test_profile_edits_are_logged_and_reach_the_memo(case):
    profile.add_document(case, "credit_memo.docx", (DOCS / "credit_memo.docx").read_bytes(), "a.chen")
    profile.build(case, "a.chen")
    with pytest.raises(profile.ProfileError):
        profile.edit_point(case, "risks", 0, "New wording", "a.chen", "")
    profile.edit_point(case, "risks", 0, "Freight volumes follow industrial production.", "a.chen", "Plainer wording")
    assert profile.current(case)["sections"]["risks"]["points"][0]["text"].startswith("Freight volumes follow")
    assert any(e["event"] == "profile_edited" for e in store.audit_trail(case))
    t = write_workbook(case, _start(case, "D-1001_UW-FIN_v1.xlsx")["id"])
    v = versions.upload(case, "v1.xlsx", Path(t["output_path"]).read_bytes(), "As transferred", "a.chen")
    versions.mark_final(v["id"], "a.chen", "Nothing to change")          # runs the engine check
    f = findings.build(case, "a.chen")
    names = [s["name"] for s in f["deal_profile"]]
    assert "Industry and company risks" in names
    assert store.verify_chain()["ok"]
