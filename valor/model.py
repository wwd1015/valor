"""Option 1: the valuation workbook's tabs, rebuilt in the app.

The officer works the model in Valor instead of in Excel. Every tab of the master workbook is shown as a grid,
laid out as in Excel. Input cells mapped to case inputs (workbook/mapping.yaml) are editable; an edit is an input
adjustment with a rationale (`service.adjust_input`), like any other. Every other cell is recalculated from the
workbook's own formulas (the `formulas` package, deterministic; no Excel and no model output). The engine run stays
the official valuation; the Model step shows whether the workbook and the engine agree.

PLACEHOLDER: the tabs come from the mock master workbook. With the team's real template, map its input and
output cells in workbook/mapping.yaml and the same grids follow.
"""

from __future__ import annotations

import re
import threading
from functools import lru_cache

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from valor.config import WORKBOOK_PATH
from valor.excel.workbook import mapping

_lock = threading.Lock()
REF = re.compile(r"^(?P<sheet>[^!]+)!(?P<cell>[A-Z]+\d+)$")
PCT_WORDS = ("rate", "wacc", "cost of", "growth", "margin", "%", "share", "discount", "recovery", "premium", "tax")


@lru_cache(maxsize=2)
def _workbook(mtime: float):
    return load_workbook(WORKBOOK_PATH)


def _wb():
    return _workbook(WORKBOOK_PATH.stat().st_mtime)


@lru_cache(maxsize=2)
def _model(mtime: float):
    import formulas  # slow to import; loaded on first use
    m = formulas.ExcelModel().loads(str(WORKBOOK_PATH)).finish()
    keys = {}
    for k in m.calculate():
        mm = re.match(r"^'?\[[^\]]+\](?P<sheet>[^']+)'?!(?P<cell>[A-Z]+\d+)$", k)
        if mm:
            keys[f"{mm['sheet'].upper()}!{mm['cell']}"] = k
    return m, keys


def _ref(ref: str) -> tuple[str, str]:
    m = REF.match(ref)
    return m["sheet"], m["cell"]


def input_cells(workflow: str) -> dict[str, str]:
    """'Sheet!C4' -> input key, for the inputs this workflow maps into the workbook."""
    return {v: k for k, v in mapping()[workflow]["inputs"].items()}


def output_cells(workflow: str) -> dict[str, str]:
    return {v: k for k, v in mapping()[workflow]["outputs"].items()}


def sheets(workflow: str) -> list[str]:
    """The tabs this workflow uses, in workbook order: those holding its mapped cells and what they feed."""
    m = mapping()[workflow]
    used = {_ref(r)[0] for r in [*m["inputs"].values(), *m["outputs"].values()]}
    if workflow == "performing":
        used.add("Summary")
    return [ws.title for ws in _wb() if ws.title in used]


@lru_cache(maxsize=64)
def _evaluate(mtime: float, items: tuple) -> dict[str, float | str]:
    model, keys = _model(mtime)
    inputs = {keys[r.upper()]: v for r, v in items if r.upper() in keys}
    with _lock:
        sol = model.calculate(inputs=inputs)
    out = {}
    for ref, k in keys.items():
        try:
            v = sol[k].value[0][0]
        except (KeyError, IndexError, TypeError, AttributeError):
            continue
        out[ref] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
    return out


# Workbook cells whose case input goes by another name (the engine derives the first from the second).
KEY_ALIASES = {"ebitda_normalized": "ebitda_ltm"}


def case_key(key: str, values: dict) -> str:
    return key if key in values else KEY_ALIASES.get(key, key)


def evaluate(values: dict[str, float], workflow: str) -> dict[str, float | str]:
    """Recalculate the workbook with the case's inputs in their mapped cells. Keys are 'SHEET!A1' (upper case)."""
    from valor.engine.review import effective_values
    values = effective_values(dict(values))
    cells = input_cells(workflow)
    items = tuple(sorted((ref, float(values[key])) for ref, key in cells.items() if values.get(key) is not None))
    return _evaluate(WORKBOOK_PATH.stat().st_mtime, items)


def outputs(calc: dict, workflow: str) -> dict[str, float]:
    return {key: calc.get(ref.upper()) for ref, key in output_cells(workflow).items()}


def grid(sheet: str, calc: dict, workflow: str) -> dict:
    """The tab as rows of cells: label, input (key, value), formula (value, formula text) or constant."""
    ws = _wb()[sheet]
    ins = {r.split("!")[1]: k for r, k in input_cells(workflow).items() if r.split("!")[0] == sheet}
    outs = {r.split("!")[1]: k for r, k in output_cells(workflow).items() if r.split("!")[0] == sheet}
    ncol = ws.max_column
    rows = []
    for r in range(1, ws.max_row + 1):
        label = ws.cell(r, 1).value
        row = []
        for c in range(1, ncol + 1):
            cell = ws.cell(r, c)
            addr = f"{get_column_letter(c)}{r}"
            v = cell.value
            ref = f"{sheet.upper()}!{addr}"
            if addr in ins:
                row.append({"kind": "input", "addr": addr, "key": ins[addr], "value": calc.get(ref, v), "label": label})
            elif isinstance(v, str) and v.startswith("="):
                row.append({"kind": "formula", "addr": addr, "value": calc.get(ref), "formula": v, "label": label,
                            "output": outs.get(addr)})
            elif v is None:
                row.append({"kind": "empty", "addr": addr})
            elif isinstance(v, str):
                row.append({"kind": "text", "addr": addr, "value": v})
            else:
                row.append({"kind": "constant", "addr": addr, "value": v, "label": label})
        rows.append(row)
    while rows and all(c["kind"] == "empty" for c in rows[-1]):
        rows.pop()
    return {"sheet": sheet, "columns": [get_column_letter(c) for c in range(1, ncol + 1)], "rows": rows}


def looks_pct(label) -> bool:
    s = str(label or "").lower()
    return any(w in s for w in PCT_WORDS) and "multiple" not in s and "x" != s.strip()[-1:]


def compare(calc: dict, run: dict | None, workflow: str, tol: float = 0.01) -> list[dict]:
    """Workbook outputs next to the engine's latest run, method by method (relative difference)."""
    if not run:
        return []
    res = run["results"]
    eng = {m["method"]: m for m in res["methods"]}
    out = []
    for key, wb_val in outputs(calc, workflow).items():
        meth, _, field = key.partition(".")
        if meth == "conclusion":
            e = res["conclusion"].get(field)
        elif meth in eng and field in ("low", "mid", "high"):
            e = eng[meth].get(field)
        else:
            e = (eng.get(meth, {}).get("details") or {}).get(field)
            e = e.get("wacc") if isinstance(e, dict) else e
        if not isinstance(wb_val, float) or not isinstance(e, (int, float)):
            continue
        diff = (wb_val - e) / e if e else 0.0
        out.append({"output": key, "workbook": wb_val, "engine": float(e), "diff": diff, "ok": abs(diff) <= tol})
    return out
