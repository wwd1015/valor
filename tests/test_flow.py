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
    return write_workbook(cid, tr["id"], actor)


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
    assert rb["checked"] > 30 and not rb["mismatches"]                 # every written cell and formula reopened
    from valor import profile
    assert profile.current(cid) and len(profile.documents(cid)) == 3


def test_extraction_reads_only_the_files_and_market_data_is_confirmed_before_the_transfer():
    cid = service.create_case("D-1001", "performing", "a.chen")
    service.set_input_folder(cid, str(FOLDERS / "D-1001"), "a.chen")
    service.confirm_inputs(cid, "a.chen")
    tr = service.run_extraction(cid, "a.chen")["transfer"]
    assert not service.pulled_tables(cid)                                # extraction pulls nothing from the bank
    for k, f in tr["result"]["fields"].items():
        if f["lane"] == "proposed" and f["status"] == "open":
            tr = transfer.decide(tr["id"], k, "accept", "a.chen")
    case = service.get_case(cid)
    p = transfer.plan(tr, case)
    assert any(c["id"] == "market" and c["severity"] == "block" for c in p["checks"])
    transfer.preview(tr["id"], "a.chen")
    with pytest.raises(transfer.TransferError, match="market data"):
        transfer.finalize(tr["id"], "a.chen")
    rep = tr["result"]["replication"]                                    # Harbor Point's model discounts mid-year
    assert rep["available"] and not rep["ok"] and any(c["id"] == "replication" for c in p["checks"])

    service.pull_market(cid, "a.chen")
    comps = service.market_tables(cid)["trading_comps"]
    mid_all = transfer.plan(tr, service.get_case(cid))
    service.set_market_row(cid, "trading_comps", str(comps.ticker.iloc[0]), False, "a.chen")
    service.confirm_market(cid, "a.chen")
    service.set_market_row(cid, "trading_comps", str(comps.ticker.iloc[1]), False, "a.chen")   # a change: confirm again
    assert not service.market_state(cid)["confirmed_at"]
    service.confirm_market(cid, "a.chen")
    t = write_workbook(cid, tr["id"])
    rows = {r["key"]: r for r in service.get_inputs(cid)}
    assert rows["bank_exposure"]["value"] == 180.0 and "Facility!B4" in rows["bank_exposure"]["source_ref"]
    assert rows["first_line_value"]["value"] == 610.0 and rows["debt_ahead"]["value"] == 0.0
    assert "DCF!B5" in rows["erp"]["source_ref"]                         # the underwriter's DCF input, as it was
    assert "7 peers" in {r["input"]: r for r in mid_all["rows"]}["comps_mid"]["origin"]
    assert "5 peers pasted into Comps!A3:C9" in rows["comps_mid"]["source_ref"]   # a formula over the kept peers
    ws = load_workbook(t["output_path"])["Comps"]
    pasted = [ws[f"A{r}"].value for r in range(3, 10)]
    assert pasted[:5] == [str(x) for x in comps.ticker.iloc[2:7]] and pasted[5:] == [None, None]
    assert all(r["value"] is not None for r in rows.values())
    assert {"replication", "defaults", "moved_rows"} <= set(t["result"]["acks"])


def test_final_version_carries_the_officers_changes(tmp_path):
    cid = service.create_case("D-1001", "performing", "a.chen")
    tr = _ready(cid)
    _version(cid, tr, tmp_path, 1, {"erp": 0.06}, "final", "Final after review")
    adj = {a["key"]: a for a in service.adjustments(cid)}
    assert set(adj) == {"erp"} and "Workbook v1 (final)" in adj["erp"]["rationale"] and service.latest_run(cid)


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


def _as_xlsm(src: Path, dst: Path) -> Path:
    """A real macro-enabled workbook: macro content type and a VBA project part, as Excel saves it."""
    import zipfile
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for i in zin.infolist():
            d = zin.read(i.filename)
            if i.filename == "[Content_Types].xml":
                d = d.replace(b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
                              b"application/vnd.ms-excel.sheet.macroEnabled.main+xml").replace(
                    b"</Types>", b'<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/></Types>')
            if i.filename == "xl/_rels/workbook.xml.rels":
                d = d.replace(b"</Relationships>", b'<Relationship Id="rIdVBA" Type="http://schemas.microsoft.com/'
                              b'office/2006/relationships/vbaProject" Target="vbaProject.bin"/></Relationships>')
            zout.writestr(i, d)
        zout.writestr("xl/vbaProject.bin", b"\xd0\xcf\x11\xe0" + b"\0" * 508)
    return dst


def test_files_valor_cannot_read_say_how_to_fix_them(tmp_path):
    from valor import inputs
    (tmp_path / "Model.gsheet").write_text('{"url": "https://docs.google.com/spreadsheets/d/x"}')
    (tmp_path / "Memo.gdoc").write_text('{"url": "https://docs.google.com/document/d/x"}')
    (tmp_path / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0")
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8")
    for name, word in (("Model.gsheet", ".xlsx"), ("Memo.gdoc", ".docx"), ("old.xls", ".xlsx"), ("photo.jpg", "PDF")):
        c = inputs.classify(tmp_path / name)
        assert c["kind"] == "unsupported" and word in c["warn"], name
    src = FOLDERS / "D-1001" / "Harbor Point - UW model v1.xlsx"
    from openpyxl import load_workbook as lw
    wb = lw(src)
    ws = wb.worksheets[0]
    for r in range(60, 70):
        ws[f"Z{r}"] = f"=1+{r}"                                     # saved by a script: no results stored
    wb.save(tmp_path / "uncalculated.xlsx")
    assert "no saved result" in inputs.classify(tmp_path / "uncalculated.xlsx")["warn"]


def test_macro_enabled_input_workbook_reads_like_xlsx(tmp_path):
    from valor import inputs
    folder = tmp_path / "deal"
    folder.mkdir()
    for f in (FOLDERS / "D-1001").iterdir():
        if f.suffix != ".xlsx":
            shutil.copyfile(f, folder / f.name)
    _as_xlsm(FOLDERS / "D-1001" / "Harbor Point - UW model v1.xlsx", folder / "Harbor Point UW model.xlsm")
    c = inputs.classify(folder / "Harbor Point UW model.xlsm")
    assert c["kind"] == "input_workbook" and not c["warn"] and "macros are not run" in c["note"]
    (folder / "Model copy.gsheet").write_text("{}")
    cid = service.create_case("D-1001", "performing", "a.chen")
    st = service.set_input_folder(cid, str(folder), "a.chen")
    gs = next(f for f in st["files"] if f["name"] == "Model copy.gsheet")
    assert not gs["include"]                                         # left out by default
    service.set_input_file(cid, gs["id"], "a.chen", include=True)
    with pytest.raises(service.ReviewError, match="Fix or leave out"):
        service.confirm_inputs(cid, "a.chen")
    service.set_input_file(cid, gs["id"], "a.chen", include=False)
    service.confirm_inputs(cid, "a.chen")
    tr = service.run_extraction(cid, "a.chen")["transfer"]
    assert tr and tr["result"]["fields"]["revenue"]["value"] == 402000.0


def test_the_transfer_is_previewed_before_it_is_written_and_can_be_done_again(tmp_path):
    cid = service.create_case("D-1001", "performing", "a.chen")
    service.set_input_folder(cid, str(FOLDERS / "D-1001"), "a.chen")
    service.confirm_inputs(cid, "a.chen")
    tr = service.run_extraction(cid, "a.chen")["transfer"]
    for k, f in tr["result"]["fields"].items():
        if f["lane"] == "proposed" and f["status"] == "open":
            tr = transfer.decide(tr["id"], k, "accept", "a.chen")
    service.pull_market(cid, "a.chen")
    service.confirm_market(cid, "a.chen")
    with pytest.raises(transfer.TransferError, match="Preview"):
        transfer.finalize(tr["id"], "a.chen")
    t1 = write_workbook(cid, tr["id"])
    assert any(e["event"] == "transfer_previewed" for e in store_trail(cid))
    with pytest.raises(service.ReviewError, match="note"):
        service.restart_transfer(cid, "a.chen", "")
    t2 = service.restart_transfer(cid, "a.chen", "Market data confirmed after the first transfer")
    assert t2["id"] != t1["id"] and not t2["finalized_at"] and t2["status"] == "ready"   # decisions carried over
    assert all("carried over" in f["note"] for f in t2["result"]["fields"].values() if f["lane"] == "proposed")
    t2 = write_workbook(cid, t2["id"])
    _version(cid, t2, tmp_path, 1, {"erp": 0.06}, "update", "House ERP")
    with pytest.raises(service.ReviewError, match="Interim valuations"):
        service.restart_transfer(cid, "a.chen", "Once more")


def store_trail(cid):
    from valor import store
    return store.audit_trail(cid)
