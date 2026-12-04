"""Inputs: the files a case starts from, recognized by type.

Two ways in, used together or alone:
- **A folder** (preferred): the deal's folder in the team's Google Drive, synced to this laptop. Valor scans it.
- **Uploads**: files added one by one; they are kept in the case's `inputs/` folder.

Each file is recognized by rules: the input workbook by its template's layout (`config/underwriter/`), the
valuation workbook by its tabs (`workbook/mapping.yaml`), loan documents by words in their name and first pages.
A person can correct a type or leave a file out, then confirms the set. Nothing is extracted until then.
"""

from __future__ import annotations

import re
from pathlib import Path

from openpyxl import load_workbook

from valor import store

KINDS = {
    "input_workbook": "Input workbook",
    "valuation_workbook": "Valuation workbook",
    "credit_memo": "Credit memo",
    "term_sheet": "Term sheet",
    "financials": "Financial statements",
    "site_visit": "Site visit report",
    "appraisal": "Appraisal",
    "other_document": "Other document",
    "unsupported": "Not used",
}
DOC_KINDS = ("credit_memo", "term_sheet", "financials", "site_visit", "appraisal", "other_document")
SHEET_EXT = {".xlsx", ".xlsm"}
DOC_EXT = {".pdf", ".docx", ".txt", ".md"}
# words in the file name or the first pages that point to a document type (first match wins)
DOC_RULES = [
    ("credit_memo", ("credit memo", "credit memorandum", "credit approval", "credit_memo")),
    ("term_sheet", ("term sheet", "summary of terms", "term_sheet", "termsheet")),
    ("site_visit", ("site visit", "site_visit", "inspection report", "field exam")),
    ("appraisal", ("appraisal", "valuation report")),
    ("financials", ("balance sheet", "income statement", "financial statements", "cash flow statement", "10-k", "audited")),
]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("_", " ").replace("-", " ")).lower()


def classify(path: Path) -> dict:
    """{kind, detail, how}: what the file is, a short detail line, and which rule decided."""
    ext = path.suffix.lower()
    if ext in SHEET_EXT:
        return _classify_sheet(path)
    if ext in DOC_EXT:
        return _classify_doc(path)
    return {"kind": "unsupported", "detail": f"{ext or 'no extension'} files are not read", "how": "file type"}


def _classify_sheet(path: Path) -> dict:
    from valor import transfer
    from valor.excel.workbook import mapping
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as e:  # noqa: BLE001
        return {"kind": "unsupported", "detail": f"could not open ({type(e).__name__})", "how": "file type"}
    try:
        idt = transfer.identify(wb)
        if idt.get("template"):
            return {"kind": "input_workbook", "detail": f"template {idt['template']} {idt.get('version') or ''}".strip(),
                    "how": "template layout", "template": idt.get("template"), "version": idt.get("version")}
    except Exception:  # noqa: BLE001
        pass
    tabs = set(wb.sheetnames)
    for wf, spec in mapping().items():
        need = {ref.split("!")[0] for ref in spec["inputs"].values()}
        if need <= tabs:
            return {"kind": "valuation_workbook", "detail": f"tabs match the {wf} valuation workbook", "how": "tab names"}
    return {"kind": "other_document", "detail": f"spreadsheet, tabs: {', '.join(list(wb.sheetnames)[:4])}",
            "how": "no rule matched"}


def _classify_doc(path: Path) -> dict:
    from valor import profile
    name = _norm(path.stem)
    for kind, words in DOC_RULES:
        if any(w in name for w in words):
            return {"kind": kind, "detail": _doc_detail(path), "how": "file name"}
    try:
        doc = profile.read_document(path)
        head = _norm(" ".join(p["text"] for p in doc["parts"][:2]))[:4000]
    except Exception:  # noqa: BLE001
        doc, head = None, ""
    for kind, words in DOC_RULES:
        if any(w in head for w in words):
            return {"kind": kind, "detail": _doc_detail(path, doc), "how": "first pages"}
    return {"kind": "other_document", "detail": _doc_detail(path, doc), "how": "no rule matched"}


def _doc_detail(path: Path, doc: dict | None = None) -> str:
    from valor import profile
    if doc is None:
        try:
            doc = profile.read_document(path)
        except Exception:  # noqa: BLE001
            return path.suffix.lower().lstrip(".").upper()
    unit = {"pdf": "page", "docx": "section"}.get(doc["kind"], "part")
    txt = f"{doc['kind'].upper()} · {len(doc['parts'])} {unit}(s) with text"
    if doc.get("unread"):
        txt += f" · {len(doc['unread'])} without text (scanned, OCR needed)"
    return txt


def files_in(folder: Path, depth: int = 2) -> list[Path]:
    """Files under a folder, skipping hidden, temporary and Office lock files."""
    out = []
    if not folder.exists():
        return out
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if len(rel.parts) > depth or not p.is_file():
            continue
        if any(part.startswith((".", "~$")) for part in rel.parts) or p.suffix.lower() in (".tmp", ".lock"):
            continue
        out.append(p)
    return out


def uploads_dir(case_id: str) -> Path:
    return store.case_dir(case_id, "inputs")
