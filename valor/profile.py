"""Deal profile: the loan documents read into a fixed set of sections, every point tied to where it came from.

Documents: PDF (text layer, or OCR when a page has none and an OCR tool is installed), Word (.docx) and plain
text. Google Docs are exported to PDF or Word first; Valor cannot reach Drive.

Claude fills the sections and must quote the text each point rests on. Valor keeps a point only if its quote
is found in the cited document at the cited place; a section with no kept point says "Not found". The officer
can edit or remove any point, and each edit is logged.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from valor import store

SECTIONS = [
    ("borrower", "Borrower", "Business, ownership, history, management"),
    ("deal", "Deal and origination", "Facility, amount, pricing, tenor, purpose, origination date, status"),
    ("collateral", "Collateral and structure", "Security, guarantees, covenants and their levels, appraisals"),
    ("risks", "Industry and company risks", "Risks specific to this industry and this company"),
    ("assumptions", "Points that bear on assumptions", "Anything that supports or undercuts growth, margins, multiples or recovery rates"),
]
SECTION_KEYS = [s[0] for s in SECTIONS]
MAX_CHARS = 60000   # text sent to Claude per profile

# deterministic stand-in for Claude (mock mode): sentences with these words go to the section
KEYWORDS = {
    "borrower": ["founded", "owned", "owner", "sponsor", "family", "management", "operates", "runs", "makes", "provider"],
    "deal": ["facility", "term loan", "originated", "origination", "tenor", "pricing", "sofr", "maturity", "non-accrual",
             "forbearance", "amount", "request is"],
    "collateral": ["secured", "lien", "collateral", "covenant", "guarant", "appraisal", "security"],
    "risks": ["risk", "cyclical", "customers make up", "largest customer", "concentration", "renews", "expire", "remediation",
              "slow-moving", "wages", "down after"],
    "assumptions": ["projects", "projection", "growth", "margin", "turnaround", "late", "achievable", "recovery basis",
                    "liquidation value", "assumes"],
}


class ProfileError(Exception):
    """A problem the officer has to fix (shown as-is)."""


# ── reading documents ────────────────────────────────────────────────

def _ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
        from pdf2image import convert_from_path  # noqa: F401
        import shutil
        return bool(shutil.which("tesseract"))
    except ImportError:
        return False


def _ocr_page(path: Path, page_no: int) -> str:
    import pytesseract
    from pdf2image import convert_from_path
    img = convert_from_path(str(path), first_page=page_no, last_page=page_no, dpi=300)[0]
    return pytesseract.image_to_string(img)


def read_document(path: Path) -> dict:
    """-> {kind, parts: [{loc, text, method}], unread: [loc]}. A part is a page (PDF), a section (Word) or a
    paragraph block (text)."""
    suffix = path.suffix.lower()
    parts, unread = [], []
    if suffix == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        ocr = _ocr_available()
        for i, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            method = "text"
            if not text and ocr:
                text, method = _ocr_page(path, i).strip(), "ocr"
            if text:
                parts.append({"loc": f"p. {i}", "text": text, "method": method})
            else:
                unread.append(f"p. {i}")
        return {"kind": "pdf", "parts": parts, "unread": unread, "ocr_available": ocr}
    if suffix == ".docx":
        from docx import Document
        doc = Document(str(path))
        heading, buf = "Start", []

        def flush():
            if buf:
                parts.append({"loc": f"§ {heading}", "text": "\n".join(buf), "method": "text"})
        for p in doc.paragraphs:
            if not p.text.strip():
                continue
            if p.style.name.lower().startswith("heading"):
                flush()
                heading, buf = p.text.strip(), []
            else:
                buf.append(p.text.strip())
        flush()
        return {"kind": "docx", "parts": parts, "unread": unread}
    if suffix in (".txt", ".md"):
        blocks = [b.strip() for b in re.split(r"\n\s*\n", path.read_text(errors="replace")) if b.strip()]
        parts = [{"loc": f"para {i}", "text": b, "method": "text"} for i, b in enumerate(blocks, start=1)]
        return {"kind": "text", "parts": parts, "unread": unread}
    raise ProfileError(f"{path.name}: use PDF, Word (.docx) or text. Export Google Docs to PDF or Word first.")


def add_document(case_id: str, filename: str, raw: bytes, actor: str) -> dict:
    from valor import service
    case = service.get_case(case_id)
    service.ensure_editable(case)
    sha = hashlib.sha256(raw).hexdigest()
    if store.one("SELECT id FROM case_documents WHERE case_id = ? AND sha256 = ?", (case_id, sha)):
        raise ProfileError(f"{filename} is already on this case.")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name)[:120] or "document"
    path = store.case_dir(case_id, "documents") / f"{sha[:10]}_{safe}"
    path.write_bytes(raw)
    doc = read_document(path)
    did = store.execute(
        "INSERT INTO case_documents (case_id, ts, actor, filename, path, sha256, kind, pages, n_pages, unread_pages) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (case_id, store.now(), actor, filename, str(path), sha, doc["kind"], json.dumps(doc["parts"]),
         len(doc["parts"]) + len(doc["unread"]), json.dumps(doc["unread"])))
    store.audit(case_id, actor, "document_added", label=filename,
                details={"document_id": did, "kind": doc["kind"], "parts_read": len(doc["parts"]),
                         "unread": doc["unread"], "ocr_parts": sum(1 for p in doc["parts"] if p["method"] == "ocr"),
                         "sha256": sha[:16]})
    return document(did)


def document(doc_id: int) -> dict:
    d = store.one("SELECT * FROM case_documents WHERE id = ?", (doc_id,))
    d["pages"] = json.loads(d["pages"] or "[]")
    d["unread_pages"] = json.loads(d["unread_pages"] or "[]")
    return d


def documents(case_id: str) -> list[dict]:
    return [document(r["id"]) for r in store.rows("SELECT id FROM case_documents WHERE case_id = ? ORDER BY id", (case_id,))]


# ── the profile ──────────────────────────────────────────────────────

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[“”\"'’‘]", "", str(s or ""))).strip().lower()


def chunks(docs: list[dict]) -> list[dict]:
    out, total = [], 0
    for d in docs:
        for p in d["pages"]:
            text = p["text"][: max(0, MAX_CHARS - total)]
            if not text:
                break
            out.append({"doc": d["filename"], "loc": p["loc"], "text": text})
            total += len(text)
    return out


def verify(sections: dict, chs: list[dict]) -> tuple[dict, int]:
    """Keep a point only if its quote appears in the cited document at the cited place."""
    index = {(c["doc"], c["loc"]): _norm(c["text"]) for c in chs}
    kept, dropped = {}, 0
    for key in SECTION_KEYS:
        pts = []
        for p in (sections.get(key) or {}).get("points", []):
            src = index.get((p.get("doc"), p.get("loc")))
            q = _norm(p.get("quote"))
            if src and q and q in src and p.get("text", "").strip():
                pts.append({"text": p["text"].strip(), "doc": p["doc"], "loc": p["loc"], "quote": p["quote"].strip()})
            else:
                dropped += 1
        kept[key] = {"status": "found" if pts else "not_found", "points": pts}
    return kept, dropped


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.;])\s+|\n", text) if len(s.strip()) > 20]


def mock_profile(chs: list[dict]) -> dict:
    out = {k: {"points": []} for k in SECTION_KEYS}
    for c in chs:
        for s in _sentences(c["text"]):
            low = s.lower()
            for key in SECTION_KEYS:
                if len(out[key]["points"]) < 4 and any(w in low for w in KEYWORDS[key]):
                    out[key]["points"].append({"text": s, "doc": c["doc"], "loc": c["loc"], "quote": s[:160]})
                    break
    return out


def build(case_id: str, actor: str, use_agent: bool = True) -> dict:
    from valor import service
    case = service.get_case(case_id)
    service.ensure_editable(case)
    docs = documents(case_id)
    if not docs:
        raise ProfileError("Add the loan documents first.")
    chs = chunks(docs)
    from valor.agent import tasks
    data, meta = tasks.deal_profile(case, chs, use_agent=use_agent)
    sections, dropped = verify(data.get("sections", {}), chs)
    unread = [f"{d['filename']} {u}" for d in docs for u in d["unread_pages"]]
    pid = store.execute(
        "INSERT INTO deal_profiles (case_id, ts, actor, source, documents, sections, note) VALUES (?,?,?,?,?,?,?)",
        (case_id, store.now(), actor, meta["mode"],
         json.dumps([{"id": d["id"], "filename": d["filename"], "sha256": d["sha256"][:16]} for d in docs]),
         json.dumps(sections), json.dumps({"dropped_points": dropped, "unread": unread})))
    store.audit(case_id, actor, "profile_built",
                details={"profile_id": pid, "source": meta["mode"], "documents": len(docs),
                         "points": {k: len(v["points"]) for k, v in sections.items()},
                         "not_found": [k for k, v in sections.items() if v["status"] == "not_found"],
                         "points_dropped_unverified": dropped, "unread": unread})
    return current(case_id)


def current(case_id: str) -> dict | None:
    r = store.one("SELECT * FROM deal_profiles WHERE case_id = ? ORDER BY id DESC LIMIT 1", (case_id,))
    if not r:
        return None
    r["documents"] = json.loads(r["documents"])
    r["sections"] = json.loads(r["sections"])
    r["note"] = json.loads(r["note"] or "{}")
    return r


def edit_point(case_id: str, section: str, index: int, text: str, actor: str, rationale: str) -> dict:
    """Change a point's wording, or remove it with empty text. The citation stays with the point."""
    from valor import service
    case = service.get_case(case_id)
    service.ensure_editable(case)
    p = current(case_id)
    if not p:
        raise ProfileError("Build the profile first.")
    rationale = (rationale or "").strip()
    if len(rationale) < 5:
        raise ProfileError("Give a reason for the edit.")
    pts = p["sections"][section]["points"]
    if not 0 <= index < len(pts):
        raise ProfileError("That point no longer exists.")
    old = pts[index]["text"]
    if (text or "").strip():
        pts[index] = {**pts[index], "text": text.strip(), "edited_by": actor}
    else:
        pts.pop(index)
    p["sections"][section]["status"] = "found" if pts else "not_found"
    store.execute(
        "INSERT INTO deal_profiles (case_id, ts, actor, source, documents, sections, note) VALUES (?,?,?,?,?,?,?)",
        (case_id, store.now(), actor, p["source"] + " + edits", json.dumps(p["documents"]), json.dumps(p["sections"]),
         json.dumps(p["note"])))
    store.audit(case_id, actor, "profile_edited", field=section, old=old, new=(text or "").strip() or "(removed)",
                rationale=rationale)
    return current(case_id)


def compact(case_id: str) -> dict | None:
    """What the challenge and the memo read: section -> list of 'point (document, place)'."""
    p = current(case_id)
    if not p:
        return None
    return {label: [f"{x['text']} ({x['doc']}, {x['loc']})" for x in p["sections"][key]["points"]] or ["Not found"]
            for key, label, _ in SECTIONS}
