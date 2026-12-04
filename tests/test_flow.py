"""The Excel-first flow: inputs, extraction, output workbook, versions, preliminary findings."""

import shutil
from pathlib import Path

import pytest
from openpyxl import load_workbook

from valor import prelim, service, transfer, versions
from valor.excel.workbook import mapping

FOLDERS = Path(__file__).resolve().parents[1] / "data" / "mock" / "deal_folders"


def _ready(cid, actor="a.chen"):
    service.set_input_folder(cid, str(FOLDERS / "D-1001"), actor)
    service.confirm_inputs(cid, actor)
    tr = service.run_extraction(cid, actor)["transfer"]
    for k, f in tr["result"]["fields"].items():
        if f["lane"] == "proposed" and f["status"] == "open":
            transfer.decide(tr["id"], k, "accept", actor)
    return transfer.finalize(tr["id"], actor)


def _version(cid, tr, tmp_path, n, edits, kind, note):
    cells = mapping()["performing"]["inputs"]
    p = tmp_path / f"v{n}.xlsx"
    shutil.copyfile(tr["output_path"], p)
    wb = load_workbook(p)
    for k, v in edits.items():
        s, c = cells[k].split("!")
        wb[s][c] = v
    wb.save(p)
    return service.upload_version(cid, p.name, p.read_bytes(), kind, note, "a.chen")


def test_folder_scan_recognizes_files_and_keeps_corrections():
    cid = service.create_case("D-1003", "performing", "a.chen")
    st = service.set_input_folder(cid, str(FOLDERS / "D-1003"), "a.chen")
    kinds = {f["name"]: f["kind"] for f in st["files"]}
    assert kinds == {"Bluepeak UW model.xlsx": "input_workbook", "call notes.txt": "other_document",
                     "kickoff.pptx": "unsupported"}
    notes = next(f for f in st["files"] if f["name"] == "call notes.txt")
    assert service.set_input_file(cid, notes["id"], "a.chen", kind="credit_memo") is True
    assert service.set_input_file(cid, notes["id"], "a.chen", kind="credit_memo") is False   # no change, no audit
    st = service.scan_inputs(cid, "a.chen")
    assert next(f for f in st["files"] if f["name"] == "call notes.txt")["kind"] == "credit_memo"
    with pytest.raises(service.ReviewError, match="folder was not found"):
        service.set_input_folder(cid, "/no/such/folder", "a.chen")


def test_confirm_needs_an_input_workbook_and_extraction_needs_confirmation(tmp_path):
    cid = service.create_case("D-1003", "performing", "a.chen")
    service.add_input_file(cid, "notes.txt", b"Call notes only.", "a.chen")
    with pytest.raises(service.ReviewError, match="input workbook"):
        service.confirm_inputs(cid, "a.chen")
    with pytest.raises(service.ReviewError, match="Confirm"):
        service.run_extraction(cid, "a.chen")


def test_extraction_fills_the_output_workbook_and_reads_it_back():
    cid = service.create_case("D-1001", "performing", "a.chen")
    tr = _ready(cid)
    rb = transfer.read_back(tr)
    assert rb["checked"] > 20 and not rb["mismatches"]
    assert service.get_case(cid)["data_pulled_at"]                       # bank data filled the gaps
    from valor import profile
    assert profile.current(cid) and len(profile.documents(cid)) == 3


def test_versions_findings_confirmation_and_submit(tmp_path):
    cid = service.create_case("D-1001", "performing", "a.chen")
    tr = _ready(cid)
    _version(cid, tr, tmp_path, 1, {"erp": 0.06}, "methodology", "House equity risk premium")
    v2 = _version(cid, tr, tmp_path, 2, {"erp": 0.06, "g_y1": 0.06}, "challenge", "Year-1 growth challenged")
    assert v2["kind_label"] == "Challenge round" and len(v2["changes"]["inputs"]) == 1
    with pytest.raises(service.ReviewError, match="final"):
        service.draft_findings(cid, "a.chen")
    v3 = _version(cid, tr, tmp_path, 3, {"erp": 0.06, "g_y1": 0.06, "w_comps": 0.3, "w_txn": 0.2}, "final", "Final weights")
    assert v3["final"] and service.latest_run(cid)                      # marking final runs the engine check
    chk = prelim.engine_check(cid, versions.final(cid))
    assert chk["ok"]
    st = service.draft_findings(cid, "a.chen")
    assert "v3" in st["text"] and "Engine check" in st["text"]
    service.set_opinion(cid, "a.chen", "concur", "Supported by the final workbook.", [])
    with pytest.raises(service.ReviewError, match="confirmation"):
        service.submit(cid, "a.chen", "ready")
    link = service.findings_share_link(cid, "rm@example.com", "a.chen")
    assert link.startswith("https://mail.google.com/mail/?view=cm")
    service.record_confirmation(cid, "Relationship manager", "confirmed", "Agreed.", "a.chen")
    service.submit(cid, "a.chen", "ready")
    assert service.get_case(cid)["status"] == "submitted"


def test_editing_findings_clears_confirmations(tmp_path):
    cid = service.create_case("D-1001", "performing", "a.chen")
    tr = _ready(cid)
    _version(cid, tr, tmp_path, 1, {"erp": 0.06}, "final", "Final after review")
    service.draft_findings(cid, "a.chen")
    service.record_confirmation(cid, "RM", "confirmed", "", "a.chen")
    assert prelim.confirmed(service.get_case(cid))
    service.edit_findings(cid, prelim.state(service.get_case(cid))["text"] + "\n- Added a note.", "a.chen")
    assert not prelim.confirmed(service.get_case(cid))
