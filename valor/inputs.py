"""Inputs: the files a case starts from, recognized by type.

Two ways in, used together or alone:
- **A folder** (preferred): the deal's folder in the team's Google Drive, synced to this laptop. Valor scans it.
- **Uploads**: files added one by one; they are kept in the case's `inputs/` folder.

Each file is recognized by rules: the input workbook by its template's layout (`config/underwriter/`), the
valuation workbook by its tabs (`workbook/mapping.yaml`), loan documents by words in their name and first pages.
A person can correct a type or leave a file out, then confirms the set. Nothing is extracted until then.

A file Valor cannot read gets a `warn` line telling the person how to fix it: Google Sheets / Docs shortcuts
(Drive syncs them as small link files, not the content), old or binary Office formats, images, workbooks whose
formulas have no saved results. Macro-enabled workbooks (.xlsm) are read as saved values; macros never run.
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


# files Valor cannot read, with what the person should do (by extension)
CONVERT = {
    ".gsheet": "Google Sheets file: Drive keeps only a link on this laptop. In Sheets, use File > Download > "
               "Microsoft Excel (.xlsx), put the file in the folder, then rescan.",
    ".gdoc": "Google Docs file: Drive keeps only a link on this laptop. In Docs, use File > Download > "
             "Microsoft Word (.docx) or PDF, put the file in the folder, then rescan.",
    ".gslides": "Google Slides file: not read. If it holds something the review needs, download it as PDF.",
    ".xls": "Old Excel format. Open it in Excel and save as .xlsx (or .xlsm to keep macros).",
    ".xlsb": "Binary Excel format. Open it in Excel and save as .xlsm (keeps macros) or .xlsx.",
    ".ods": "OpenDocument spreadsheet. Save it as .xlsx.",
    ".numbers": "Numbers file. Export it to Excel (.xlsx).",
    ".csv": "CSV is not read. If it is the input workbook, save it in the template as .xlsx.",
    ".doc": "Old Word format. Open it in Word and save as .docx or PDF.",
    ".rtf": "Rich text is not read. Save it as .docx or PDF.",
    ".odt": "OpenDocument text. Save it as .docx or PDF.",
    ".pages": "Pages file. Export it to Word (.docx) or PDF.",
    ".ppt": "Slides are not read. If they hold something the review needs, save as PDF.",
    ".pptx": "Slides are not read. If they hold something the review needs, save as PDF.",
    ".msg": "Email files are not read. Save the email or its attachments as PDF.",
    ".eml": "Email files are not read. Save the email or its attachments as PDF.",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".heic", ".gif", ".bmp"}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("_", " ").replace("-", " ")).lower()


def classify(path: Path) -> dict:
    """{kind, detail, how, warn, note}: what the file is, a short detail line, which rule decided, and (when the
    file cannot be read or may be read wrong) what the person should do."""
    ext = path.suffix.lower()
    if ext in SHEET_EXT:
        out = _classify_sheet(path)
    elif ext in DOC_EXT:
        out = _classify_doc(path)
    elif ext in CONVERT:
        out = {"kind": "unsupported", "detail": f"{ext} file, not read", "how": "file type", "warn": CONVERT[ext]}
    elif ext in IMAGE_EXT:
        out = {"kind": "unsupported", "detail": "image, not read", "how": "file type",
               "warn": "Images are not read. Put scanned pages in a PDF; Extract reads them with OCR."}
    else:
        out = {"kind": "unsupported", "detail": f"{ext or 'no extension'} files are not read", "how": "file type",
               "warn": "Valor reads Excel (.xlsx, .xlsm), Word (.docx), PDF and text files."}
    out.setdefault("warn", None)
    if ext == ".xlsm" and not out["warn"]:
        out["note"] = "macro-enabled: read as saved values; macros are not run"
    return out


def _classify_sheet(path: Path) -> dict:
    from valor import transfer
    from valor.excel.workbook import mapping
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as e:  # noqa: BLE001
        return {"kind": "unsupported", "detail": f"could not open ({type(e).__name__})", "how": "file type",
                "warn": "Valor could not open this workbook. If it is password-protected, save a copy without the "
                        "password; otherwise open it in Excel and save it again as .xlsx or .xlsm."}
    try:
        idt = transfer.identify(wb)
        if idt.get("template"):
            return {"kind": "input_workbook", "detail": f"template {idt['template']} {idt.get('version') or ''}".strip(),
                    "how": "template layout", "template": idt.get("template"), "version": idt.get("version"),
                    "warn": _uncalculated(path, wb)}
    except Exception:  # noqa: BLE001
        pass
    tabs = set(wb.sheetnames)
    for wf, spec in mapping().items():
        need = {ref.split("!")[0] for ref in spec["inputs"].values()}
        if need <= tabs:
            return {"kind": "valuation_workbook", "detail": f"tabs match the {wf} valuation workbook", "how": "tab names",
                    "warn": _uncalculated(path, wb)}
    return {"kind": "other_document", "detail": f"spreadsheet, tabs: {', '.join(list(wb.sheetnames)[:4])}",
            "how": "no rule matched"}


def _uncalculated(path: Path, values_wb) -> str | None:
    """Valor reads the results Excel saved with each formula. A file saved by another tool (or by a script) can
    have formulas with no saved result; those cells would read as empty."""
    try:
        formulas_wb = load_workbook(path, data_only=False, read_only=True)
    except Exception:  # noqa: BLE001
        return None
    n_formula = n_empty = 0
    for ws in formulas_wb.worksheets:
        vs = values_wb[ws.title]
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    n_formula += 1
                    if vs[c.coordinate].value is None:
                        n_empty += 1
    formulas_wb.close()
    if n_empty and n_empty >= max(3, n_formula // 4):
        return (f"{n_empty} of {n_formula} formulas have no saved result, so they would read as empty. Open the "
                "file in Excel, let it calculate, save, then rescan.")
    return None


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
    warn = _doc_warn(path, doc)
    for kind, words in DOC_RULES:
        if any(w in head for w in words):
            return {"kind": kind, "detail": _doc_detail(path, doc), "how": "first pages", "warn": warn}
    return {"kind": "other_document", "detail": _doc_detail(path, doc), "how": "no rule matched", "warn": warn}


def _doc_warn(path: Path, doc: dict | None) -> str | None:
    if doc is None:
        return ("Valor could not open this file. If it is password-protected or damaged, save a clean copy as PDF "
                "or .docx, then rescan.")
    if not doc["parts"] and doc.get("unread") and not doc.get("ocr_available"):
        return "Scanned pages with no text, and OCR is not installed on this laptop, so nothing can be read."
    return None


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


# ── folder picker ────────────────────────────────────────────────────
# Valor runs on the officer's own laptop, so the server can open the system's folder dialog. A browser cannot:
# it hands a page the files in a folder, never the folder's path, and Valor needs the path to rescan it later.

def drive_root() -> Path | None:
    """Where Google Drive for desktop keeps the synced drives, if it is installed."""
    cloud = Path.home() / "Library" / "CloudStorage"
    if cloud.is_dir():
        for p in sorted(cloud.iterdir()):
            if p.name.startswith("GoogleDrive"):
                shared = p / "Shared drives"
                return shared if shared.is_dir() else p
    for p in (Path("G:/Shared drives"), Path("G:/My Drive")):
        if p.is_dir():
            return p
    return None


def picker_available() -> bool:
    import shutil
    import sys
    if sys.platform == "darwin":
        return bool(shutil.which("osascript"))
    if sys.platform == "win32":
        return bool(shutil.which("powershell"))
    return bool(shutil.which("zenity"))


def choose_folder(start: str | None = None, timeout: int = 600) -> str | None:
    """Open the system's folder dialog on this laptop. Returns the chosen path, or None if the person cancelled."""
    import subprocess
    import sys
    begin = Path(start).expanduser() if start and Path(start).expanduser().is_dir() else drive_root() or Path.home()
    prompt = "Choose the deal's folder"
    if sys.platform == "darwin":
        script = ['-e', 'activate',
                  '-e', f'POSIX path of (choose folder with prompt "{prompt}" default location (POSIX file "{begin}"))']
        cmd = ["osascript", *script]
    elif sys.platform == "win32":
        ps = ("Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; "
              f"$d.Description = '{prompt}'; $d.SelectedPath = '{begin}'; "
              "if ($d.ShowDialog() -eq 'OK') { $d.SelectedPath }")
        cmd = ["powershell", "-NoProfile", "-STA", "-Command", ps]
    else:
        cmd = ["zenity", "--file-selection", "--directory", f"--title={prompt}", f"--filename={begin}/"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    path = r.stdout.strip()
    return path.rstrip("/") or "/" if r.returncode == 0 and path else None
