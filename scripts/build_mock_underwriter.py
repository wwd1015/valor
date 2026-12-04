"""Build the mock underwriter workbooks and loan documents used by the option 2 flow.

All content is invented. Outputs:

  data/mock/underwriter/D-1001_UW-FIN_v1.xlsx        clean: every field where the v1 map expects it
  data/mock/underwriter/D-1001_UW-FIN_v1_edited.xlsx  an underwriter renamed rows and inserted one, so
                                                     some fields need a proposal
  data/mock/underwriter/D-2001_UW-FIN_v1.xlsx        troubled deal, balance sheet tab filled in
  data/mock/loan_docs/D-1001/credit_memo.docx, term_sheet.pdf, site_visit_scan.pdf (an image-only page)
  data/mock/loan_docs/D-2001/credit_memo.docx, term_sheet.pdf
  data/mock/deal_folders/<deal>/  one folder per deal as it would sit in the team's Google Drive: the
                                  underwriter workbook, the loan documents and some files Valor does not use

Figures come from the same mock tables the app uses (data/mock/*.csv), in USD thousands, as an
underwriter's file would hold them.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MOCK = ROOT / "data" / "mock"
OUT_UW = MOCK / "underwriter"
OUT_DOCS = MOCK / "loan_docs"
OUT_FOLDERS = MOCK / "deal_folders"
BOLD = Font(bold=True)


def tables():
    return {n: pd.read_csv(MOCK / f"{n}.csv") for n in
            ("deal_facility", "borrower", "fin_statement_annual", "fin_projection", "balance_sheet_assets")}


def deal_info(t, deal_id):
    d = t["deal_facility"].set_index("deal_id").loc[deal_id]
    b = t["borrower"].set_index("borrower_id").loc[d["borrower_id"]]
    return d, b


def underwriter_workbook(deal_id: str, path: Path, edited: bool = False) -> None:
    t = tables()
    d, b = deal_info(t, deal_id)
    fin = t["fin_statement_annual"][t["fin_statement_annual"].borrower_id == d["borrower_id"]].sort_values("fiscal_year")
    proj = t["fin_projection"][(t["fin_projection"].borrower_id == d["borrower_id"]) &
                               (t["fin_projection"].case == "Management")].sort_values("year")
    assets = t["balance_sheet_assets"][t["balance_sheet_assets"].borrower_id == d["borrower_id"]]
    k = 1000.0  # the underwriter works in USD thousands

    wb = Workbook()
    cov = wb.active
    cov.title = "Cover"
    cov["B2"], cov["C2"] = "Template", "UW-FIN"
    cov["B3"], cov["C3"] = "Template version", "v1"
    cov["B4"], cov["C4"] = "Borrower", b["borrower_name"]
    cov["B5"], cov["C5"] = "Units", "USD thousands"
    cov["B6"], cov["C6"] = "Deal", deal_id
    cov["B7"], cov["C7"] = "Prepared by", "Underwriting (mock)"
    for r in range(2, 8):
        cov[f"B{r}"].font = BOLD

    fs = wb.create_sheet("Financials")
    years = list(fin.fiscal_year)
    fs["A1"] = f"{b['borrower_name']} · historical financials · USD thousands"
    fs["A1"].font = BOLD
    fs["A3"] = "Line item"
    for j, y in enumerate(years):
        fs.cell(row=3, column=2 + j, value=f"FY{y}")
    fs.cell(row=3, column=2 + len(years), value="LTM")
    ltm_col = 2 + len(years)  # E for three historical years
    last = fin.iloc[-1]
    rows = [
        ("Total revenue", "revenue"), ("Cost of goods sold", None), ("Gross profit", None), ("Operating expenses", None),
        ("EBITDA", "ebitda"), ("Depreciation and amortization", "d_and_a"), ("EBIT", None), ("Interest expense", None),
        ("Capital expenditures", "capex"), ("Change in net working capital", "change_nwc"), ("Effective tax rate", "tax_rate"),
    ]
    if edited:
        # an underwriter renamed two lines and inserted an extra row above EBITDA, moving everything below it
        rows[0] = ("Net sales", "revenue")
        rows.insert(4, ("Other operating income", None))
        rows[6] = ("D&A", "d_and_a")
    r0 = 6 if not edited else 6
    # pad rows 4-5 so the first line item sits on row 6, as the v1 map expects
    fs["A4"], fs["A5"] = "(reported, audited for FY years)", ""
    for i, (label, col) in enumerate(rows):
        r = r0 + i
        fs.cell(row=r, column=1, value=label)
        for j, (_, yr) in enumerate(fin.iterrows()):
            v = yr[col] if col else None
            if col == "tax_rate":
                fs.cell(row=r, column=2 + j, value=round(float(v), 4))
            elif col:
                fs.cell(row=r, column=2 + j, value=round(float(v) * k, 0))
        if col == "tax_rate":
            fs.cell(row=r, column=ltm_col, value=round(float(last[col]), 4))
        elif col:
            fs.cell(row=r, column=ltm_col, value=round(float(last[col]) * k, 0))

    pr = wb.create_sheet("Projections")
    pr["A1"] = f"{b['borrower_name']} · management case"
    pr["A1"].font = BOLD
    pr["A3"] = "Line item"
    for j in range(5):
        pr.cell(row=3, column=2 + j, value=f"Year {j + 1}")
    pr["A4"], pr["A5"] = "Revenue growth", "EBITDA margin"
    for j, (_, p) in enumerate(proj.iterrows()):
        pr.cell(row=4, column=2 + j, value=float(p.revenue_growth))
        pr.cell(row=5, column=2 + j, value=float(p.ebitda_margin))

    bs = wb.create_sheet("Balance sheet")
    bs["A1"] = f"{b['borrower_name']} · assets at book value · USD thousands"
    bs["A1"].font = BOLD
    bs["A3"], bs["B3"] = "Asset", "Book value"
    labels = {"cash": "Cash", "accounts_receivable": "Accounts receivable", "inventory": "Inventory",
              "ppe": "Property, plant and equipment", "intangibles": "Intangible assets", "other": "Other assets"}
    for i, (key, label) in enumerate(labels.items()):
        bs.cell(row=4 + i, column=1, value=label)
        row = assets[assets.asset_class == key]
        if len(row):
            bs.cell(row=4 + i, column=2, value=round(float(row.book_value.iloc[0]) * k, 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


# ── loan documents ────────────────────────────────────────────────────

MEMO = {
    "D-1001": [
        ("Borrower overview", "Harbor Point Logistics is a regional third-party logistics provider in the Northeast, founded in 1998 "
         "and owned by a mid-market private equity sponsor since 2021. It runs 14 warehouses and a dedicated fleet of 620 "
         "tractors. The management team has been in place since 2019; the CFO joined from a public peer in 2023."),
        ("Transaction", "The request is the annual review of a USD 180 million senior secured term loan B, first lien, "
         "originated in March 2021 with a seven-year tenor. Proceeds funded the sponsor acquisition and two bolt-on "
         "warehouse purchases. Pricing is SOFR plus 375 basis points."),
        ("Collateral and covenants", "The loan is secured by a first lien on substantially all assets, including owned "
         "warehouses in New Jersey and Pennsylvania. Financial covenants: total net leverage of no more than 4.75x, "
         "stepping down to 4.25x in 2027, and fixed charge coverage of at least 1.20x. The borrower has been in "
         "compliance at every test date."),
        ("Industry and company risks", "Freight volumes are cyclical and track industrial production. The top three "
         "customers make up 41 percent of revenue, and the largest contract, with a national grocery chain, renews in "
         "June 2027. Driver wages rose 9 percent in 2025, and the company has passed through only part of the increase. "
         "Warehouse leases on five sites expire within three years."),
        ("Projections", "Management projects revenue growth of 7.5 percent next year, slowing to 4 percent, with EBITDA "
         "margin rising from 14.1 percent to 15.5 percent on automation savings in two warehouses. The automation "
         "programme is half complete and running about four months late. Underwriting views the margin expansion as "
         "achievable but back-ended."),
    ],
    "D-2001": [
        ("Borrower overview", "Ironvale Manufacturing makes cast and machined components for agricultural and "
         "construction equipment from two plants in Ohio. It is family owned. Revenue fell 22 percent over two years as "
         "its largest customer moved production to Mexico."),
        ("Transaction", "The facility is a USD 150 million first-lien ABL and term loan, originated in 2019. It was moved "
         "to non-accrual in August 2026 after a missed amortization payment. A forbearance agreement runs to March 2027."),
        ("Collateral and covenants", "Collateral is a first lien on receivables, inventory and both plants. A third-party "
         "appraisal in September 2026 put the orderly liquidation value of machinery and equipment at 38 percent of book. "
         "The leverage covenant has been waived for two quarters."),
        ("Industry and company risks", "Demand for agricultural equipment is down after two strong years. About 30 "
         "percent of inventory is slow-moving work in progress for a discontinued product line. Environmental remediation "
         "at the older plant is estimated at USD 4 to 6 million and has not been reserved."),
        ("Projections", "Management's turnaround plan assumes two new customers in 2027; neither has signed. Underwriting "
         "does not rely on the plan and values the business on a recovery basis."),
    ],
}

TERMS = {
    "D-1001": ["Summary of terms", "Borrower: Harbor Point Logistics", "Facility: Senior secured term loan B, first lien",
               "Amount: USD 180,000,000", "Origination: March 2021", "Maturity: March 2028",
               "Pricing: SOFR + 3.75%, 0.50% floor", "Amortization: 1% per year, balance at maturity",
               "Security: first lien on substantially all assets", "Financial covenants: net leverage 4.75x stepping to 4.25x; "
               "fixed charge coverage 1.20x", "Guarantors: all material domestic subsidiaries"],
    "D-2001": ["Summary of terms", "Borrower: Ironvale Manufacturing", "Facility: first-lien ABL and term loan",
               "Amount: USD 150,000,000", "Origination: June 2019", "Maturity: June 2026, extended under forbearance to March 2027",
               "Pricing: SOFR + 4.50%, default rate in effect", "Security: first lien on receivables, inventory and both plants",
               "Status: non-accrual since August 2026"],
}


def write_docx(path: Path, title: str, sections: list[tuple[str, str]]) -> None:
    from docx import Document
    doc = Document()
    doc.add_heading(title, level=1)
    doc.add_paragraph("Credit memorandum (MOCK). All names and figures are invented.")
    for head, body in sections:
        doc.add_heading(head, level=2)
        doc.add_paragraph(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)


def write_pdf(path: Path, pages: list[list[str]]) -> None:
    """A minimal text PDF (Helvetica, one line per entry). A page given as [] has no text layer, like a scan."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        if lines:
            ops = ["BT /F1 11 Tf 72 740 Td 14 TL"] + [f"({esc(x)}) Tj T*" for x in lines] + ["ET"]
        else:
            ops = ["0.85 g 72 300 468 400 re f"]   # a grey block: an image-only page
        stream = "\n".join(ops)
        objs.append(f"<< /Length {len(stream.encode())} >>\nstream\n{stream}\nendstream")
        content_ref = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {content_ref} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out)


def main() -> None:
    underwriter_workbook("D-1001", OUT_UW / "D-1001_UW-FIN_v1.xlsx")
    underwriter_workbook("D-1001", OUT_UW / "D-1001_UW-FIN_v1_edited.xlsx", edited=True)
    underwriter_workbook("D-2001", OUT_UW / "D-2001_UW-FIN_v1.xlsx")
    names = {"D-1001": "Harbor Point Logistics", "D-2001": "Ironvale Manufacturing"}
    for deal, secs in MEMO.items():
        write_docx(OUT_DOCS / deal / "credit_memo.docx", f"{names[deal]}: credit memorandum", secs)
        write_pdf(OUT_DOCS / deal / "term_sheet.pdf", [TERMS[deal][:6], TERMS[deal][6:]])
    write_pdf(OUT_DOCS / "D-1001" / "site_visit_scan.pdf", [[]])
    deal_folders()
    print("Wrote", OUT_UW, OUT_DOCS, "and", OUT_FOLDERS)


def deal_folders() -> None:
    """Mock deal folders, as they would sit in the team's shared Google Drive."""
    import shutil
    folders = {
        "D-1001": [(OUT_UW / "D-1001_UW-FIN_v1_edited.xlsx", "Harbor Point - UW model v1.xlsx"),
                   (OUT_DOCS / "D-1001" / "credit_memo.docx", "Harbor Point credit memo.docx"),
                   (OUT_DOCS / "D-1001" / "term_sheet.pdf", "Term sheet - TLB.pdf"),
                   (OUT_DOCS / "D-1001" / "site_visit_scan.pdf", "Site visit 2026-09 (scan).pdf")],
        "D-2001": [(OUT_UW / "D-2001_UW-FIN_v1.xlsx", "Ironvale UW model.xlsx"),
                   (OUT_DOCS / "D-2001" / "credit_memo.docx", "Ironvale credit memo.docx"),
                   (OUT_DOCS / "D-2001" / "term_sheet.pdf", "Ironvale term sheet.pdf")],
    }
    for deal, files in folders.items():
        d = OUT_FOLDERS / deal
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        for src, name in files:
            shutil.copyfile(src, d / name)
    d = OUT_FOLDERS / "D-1003"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    underwriter_workbook("D-1003", d / "Bluepeak UW model.xlsx")
    (d / "call notes.txt").write_text("Call with the relationship manager (MOCK).\n\nSponsor expects ARR growth near 20% "
                                      "next year. Renewal rates are stable. No covenant concerns raised.\n")
    (d / "kickoff.pptx").write_bytes(b"PK MOCK presentation placeholder")


if __name__ == "__main__":
    main()
