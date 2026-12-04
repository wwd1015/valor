"""Create demo cases at different points of the Excel-first flow (mock agent, so no Claude calls).

    python scripts/seed_demo_cases.py

Each case reads its files from a mock deal folder (data/mock/deal_folders/<deal>), as it would read the deal's
folder in the team's Google Drive. Workbook versions are made by editing the output workbook, as an officer would
in Excel.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("VALOR_AGENT_MODE", "mock")

from openpyxl import load_workbook  # noqa: E402

from valor import service, transfer  # noqa: E402
from valor.excel.workbook import mapping  # noqa: E402
from valor.report import render  # noqa: E402

FOLDERS = ROOT / "data" / "mock" / "deal_folders"
TMP = Path(tempfile.mkdtemp(prefix="valor-demo-"))


def start(deal: str, workflow: str, analyst: str) -> str:
    """Inputs and extraction: point at the deal folder, confirm, extract, decide proposals."""
    cid = service.create_case(deal, workflow, analyst)
    service.set_input_folder(cid, str(FOLDERS / deal), analyst)
    service.confirm_inputs(cid, analyst)
    tr = service.run_extraction(cid, analyst)["transfer"]
    for k, f in tr["result"]["fields"].items():
        if f["lane"] == "proposed" and f["status"] == "open":
            transfer.decide(tr["id"], k, "accept", analyst, note="Checked against the underwriter's renamed row.")
    return cid


NOTES = {
    "replication": "Underwriter's model discounts mid-year; the bank's template discounts at year end. The gap is the "
                   "convention, nothing else.",
    "defaults": "House weights and private-company discount apply to this deal.",
    "moved_rows": "Checked each value against the underwriter's file.",
    "uw_vs_market": "Taken as the underwriter had them; challenged in the interim valuations.",
    "fl_multiple": "The first line used a narrower peer set; ours is the bank's sector list.",
}


def write_output(cid: str, analyst: str) -> str:
    """Market data pulled and confirmed (alongside the extraction), flagged items confirmed, workbook written."""
    service.pull_market(cid, analyst)
    service.confirm_market(cid, analyst)
    tr = transfer.preview(transfer.latest(cid)["id"], analyst)
    for c in transfer.plan(tr, service.get_case(cid))["checks"]:
        if c["severity"] == "decide" and not c.get("ack"):
            transfer.acknowledge(tr["id"], c["id"], analyst, NOTES.get(c["id"], "Checked against the source."))
    return transfer.finalize(tr["id"], analyst)["output_path"]


def version(cid: str, base: str, n: int, edits: dict, kind: str, note: str, who: str) -> None:
    """Save a copy of the output workbook with the officer's edits (by input key) and upload it."""
    wf = service.get_case(cid)["workflow"]
    cells = mapping()[wf]["inputs"]
    p = TMP / f"{cid}_v{n}.xlsx"
    shutil.copyfile(base, p)
    wb = load_workbook(p)
    for key, val in edits.items():
        sheet, cell = cells[key].split("!")
        wb[sheet][cell] = val
    wb.save(p)
    service.upload_version(cid, f"{service.get_case(cid)['borrower_name']} valuation v{n}.xlsx", p.read_bytes(), kind, note, who)


def main():
    # 1. Troubled deal: approved, memo written
    c1 = start("D-2001", "troubled", "a.chen")
    out = write_output(c1, "a.chen")
    e1 = {"rr_inventory_high": 0.55}
    version(c1, out, 1, e1, "methodology", "Inventory recovery from the Q3 appraisal instead of the generic table", "a.chen")
    version(c1, out, 2, {**e1, "wind_down_pct": 0.10}, "final", "Wind-down costs raised after the internal challenge", "a.chen")
    service.draft_findings(c1, "a.chen")
    service.findings_share_link(c1, "rm.ironvale@example.com, workout.lead@example.com", "a.chen")
    service.record_confirmation(c1, "Workout lead", "confirmed", "Agreed; reserve to be booked this quarter.", "a.chen")
    service.set_opinion(c1, "a.chen", "concur_with_exceptions",
                        "Recovery supports a reserve, but the first line's estimate leans on a higher EBITDA than the LTM figure.",
                        ["Obtain a fresh inventory appraisal before the next review"])
    service.submit(c1, "a.chen", "Recovery below the first line; inventory haircut applied.")
    service.approve(c1, "m.reyes", "Agree with the recovery estimate.")
    render.generate(c1, "credit_memo.md.j2", "m.reyes", use_agent=False)

    # 2. Performing deal: three versions, findings confirmed, submitted and awaiting review
    c2 = start("D-1001", "performing", "j.okafor")
    out = write_output(c2, "j.okafor")
    e1 = {"erp": 0.06, "size_premium": 0.02}
    e2 = {**e1, "g_y1": 0.06}
    version(c2, out, 1, e1, "methodology", "House equity risk premium and size premium", "j.okafor")
    version(c2, out, 2, e2, "challenge", "Internal challenge: year-1 growth cut toward the two-year history", "j.okafor")
    version(c2, out, 3, {**e2, "w_comps": 0.30, "w_txn": 0.20}, "final",
            "More weight on trading comps after the peer review; final", "j.okafor")
    service.draft_findings(c2, "j.okafor")
    service.findings_share_link(c2, "rm.harborpoint@example.com", "j.okafor")
    service.record_confirmation(c2, "Relationship manager", "changes", "Asked us to state the synergy treatment.", "j.okafor")
    service.record_confirmation(c2, "Relationship manager", "confirmed", "Fine after the call.", "j.okafor")
    service.set_opinion(c2, "j.okafor", "concur_with_exceptions",
                        "Collateral coverage holds, but the first line's value relies on unrealized synergies.",
                        ["Exclude synergies from collateral EBITDA"])
    service.submit(c2, "j.okafor", "Second line well below the first line; growth and discount rate explain most of it.")

    # 3. Performing deal: folder scanned, files not confirmed yet
    c3 = service.create_case("D-1003", "performing", "a.chen")
    service.set_input_folder(c3, str(FOLDERS / "D-1003"), "a.chen")
    print("created", c1, c2, c3)


if __name__ == "__main__":
    main()
