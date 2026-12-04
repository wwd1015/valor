"""Versions of the officer's valuation workbook.

The officer keeps working in Excel and uploads each saved version. Valor reads the key assumptions and
results with the workbook's own cell map (workbook/mapping.yaml), shows what moved since the last version,
and, when one is marked final, carries its assumptions into the case through `service.adjust_input`, so each
change is logged with a reason like any other input change. No model is involved in reading a version.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from openpyxl import load_workbook

from valor import store
from valor.excel import workbook as wbmod
from valor.workflow import template


class VersionError(Exception):
    """A problem the officer has to fix (shown as-is)."""


def _labels(workflow: str) -> dict[str, str]:
    out = {}
    for g in template(workflow)["input_groups"]:
        for i in g.get("inputs", []):
            out[i["key"]] = i["label"]
    return out


OUTPUT_LABELS = {"conclusion.mid": "Concluded value, mid", "conclusion.low": "Concluded value, low",
                 "conclusion.high": "Concluded value, high", "dcf.mid": "DCF, mid", "trading_comps.mid": "Trading comps, mid",
                 "precedents.mid": "Precedent transactions, mid", "dcf.wacc": "WACC",
                 "liquidation.low": "Liquidation, low", "liquidation.high": "Liquidation, high",
                 "distressed_gc.low": "Distressed going concern, low", "distressed_gc.high": "Distressed going concern, high"}


def read(path: Path, workflow: str) -> tuple[dict, dict]:
    """Assumptions and results from a valuation workbook, by its cell map."""
    spec = wbmod.mapping().get(workflow)
    if not spec:
        raise VersionError(f"No cell map for the {workflow} workflow in workbook/mapping.yaml.")
    try:
        cached = load_workbook(path, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise VersionError(f"Could not open the file as an Excel workbook ({type(e).__name__}).") from e
    missing = sorted({ref.split("!")[0] for ref in spec["inputs"].values()} - set(cached.sheetnames))
    if missing:
        raise VersionError(f"This does not look like the valuation workbook: tab(s) {', '.join(missing)} are missing.")

    def value(ref):
        s, c = ref.split("!")
        v = cached[s][c.replace("$", "")].value
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    inputs = {k: value(ref) for k, ref in spec["inputs"].items()}
    outputs = {k: value(ref) for k, ref in spec["outputs"].items()}
    if any(v is None for v in outputs.values()):
        # saved by a tool that does not store calculated values (Python, some exports): calculate them here
        cells = wbmod.calculated(Path(path))
        for k, ref in spec["outputs"].items():
            if outputs[k] is None:
                try:
                    outputs[k] = wbmod.cell(cells, ref)
                except KeyError:
                    pass
        for k, ref in spec["inputs"].items():
            if inputs[k] is None:
                try:
                    inputs[k] = wbmod.cell(cells, ref)
                except KeyError:
                    pass
    return inputs, outputs


def _changes(prev: dict | None, inputs: dict, outputs: dict, workflow: str) -> dict:
    if not prev:
        return {"inputs": [], "outputs": [], "first": True}
    labels = _labels(workflow)
    pin, pout = json.loads(prev["inputs"]), json.loads(prev["outputs"])
    ch_in = [{"key": k, "label": labels.get(k, k), "from": pin.get(k), "to": v}
             for k, v in inputs.items() if v is not None and pin.get(k) is not None and abs(v - pin[k]) > 1e-9]
    ch_out = [{"key": k, "label": OUTPUT_LABELS.get(k, k), "from": pout.get(k), "to": v,
               "delta": (v - pout[k]) if v is not None and pout.get(k) is not None else None}
              for k, v in outputs.items() if v is not None and pout.get(k) is not None and abs(v - pout[k]) > 1e-6]
    return {"inputs": ch_in, "outputs": ch_out, "first": False, "since": prev["n"]}


KINDS = {"update": "Update", "fix": "Fix", "methodology": "New methodology", "challenge": "Challenge round",
         "final": "Final"}


def baseline(case_id: str, workflow: str) -> dict | None:
    """v0: the workbook as the transfer wrote it (the underwriter's figures, the confirmed market data, defaults),
    before the officer changed anything. The first interim valuation is compared with it."""
    from valor import transfer
    tr = transfer.latest(case_id)
    if not tr or not tr.get("output_path") or not Path(tr["output_path"]).exists():
        return None
    inputs, outputs = read(Path(tr["output_path"]), workflow)
    return {"n": 0, "inputs": inputs, "outputs": outputs, "ts": tr["finalized_at"], "actor": tr["finalized_by"],
            "filename": Path(tr["output_path"]).name}


def upload(case_id: str, filename: str, raw: bytes, note: str, actor: str, kind: str = "update") -> dict:
    """Read a saved version of the officer's workbook. kind says what it is (KINDS); 'final' also marks it final."""
    from valor import service
    case = service.get_case(case_id)
    service.ensure_editable(case)
    note = (note or "").strip()
    if len(note) < 5:
        raise VersionError("Add a one-line description of what this version changes.")
    if kind not in KINDS:
        raise VersionError("Choose what kind of version this is.")
    prev = store.one("SELECT * FROM workbook_versions WHERE case_id = ? ORDER BY n DESC LIMIT 1", (case_id,))
    n = (prev["n"] + 1) if prev else 1
    sha = hashlib.sha256(raw).hexdigest()
    if prev and prev["sha256"] == sha:
        raise VersionError(f"This file is identical to version {prev['n']}.")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name)[:120] or "valuation.xlsx"
    path = store.case_dir(case_id, "workbook", "versions") / f"v{n}_{safe}"
    path.write_bytes(raw)
    inputs, outputs = read(path, case["workflow"])
    if prev is None:
        b = baseline(case_id, case["workflow"])
        if b:
            prev = {"n": 0, "inputs": json.dumps(b["inputs"]), "outputs": json.dumps(b["outputs"])}
    changes = _changes(prev, inputs, outputs, case["workflow"])
    vid = store.execute(
        "INSERT INTO workbook_versions (case_id, n, ts, actor, filename, path, sha256, note, inputs, outputs, changes, kind) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, n, store.now(), actor, filename, str(path), sha, note, json.dumps(inputs), json.dumps(outputs),
         json.dumps(changes, default=str), kind))
    store.audit(case_id, actor, "workbook_version", label=f"v{n} {filename}", rationale=note,
                details={"version": n, "kind": kind, "sha256": sha[:16], "assumptions_changed": len(changes["inputs"]),
                         "concluded_mid": outputs.get("conclusion.mid")})
    if kind == "final":
        return mark_final(vid, actor, note)
    return get(vid)


def get(version_id: int) -> dict:
    v = store.one("SELECT * FROM workbook_versions WHERE id = ?", (version_id,))
    if not v:
        raise VersionError(f"version {version_id} not found")
    for k in ("inputs", "outputs", "changes"):
        v[k] = json.loads(v[k]) if v[k] else {}
    v["kind"] = v.get("kind") or ("final" if v["final"] else "update")
    v["kind_label"] = KINDS.get(v["kind"], v["kind"])
    return v


def list_versions(case_id: str) -> list[dict]:
    return [get(r["id"]) for r in store.rows("SELECT id FROM workbook_versions WHERE case_id = ? ORDER BY n", (case_id,))]


def final(case_id: str) -> dict | None:
    r = store.one("SELECT id FROM workbook_versions WHERE case_id = ? AND final = 1", (case_id,))
    return get(r["id"]) if r else None


def mark_final(version_id: int, actor: str, rationale: str) -> dict:
    """Make a version final and carry its assumptions into the case, each change logged with the reason."""
    from valor import service
    v = get(version_id)
    case = service.get_case(v["case_id"])
    service.ensure_editable(case)
    rationale = (rationale or "").strip()
    if len(rationale) < 5:
        raise VersionError("Say why this version is final (a short sentence).")
    if not service.has_inputs(case["id"]):
        raise VersionError("Write the output workbook first, so the case has its inputs.")
    current = service.input_values(case["id"])
    cells = wbmod.mapping()[case["workflow"]]["inputs"]
    missing = [k for k, val in v["inputs"].items() if val is None and k in current and current[k] is None]
    if missing:
        raise VersionError(f"v{v['n']} leaves {len(missing)} input(s) empty ({', '.join(cells[k] for k in missing[:4])}"
                           f"{'…' if len(missing) > 4 else ''}). Set them in Excel, upload, then mark it final.")
    applied = []
    for key, val in v["inputs"].items():
        if val is None or key not in current or (current[key] is not None and abs(current[key] - val) <= 1e-9):
            continue
        service.set_input_from_workbook(case["id"], key, val, f"Workbook v{v['n']} (final): {rationale}", actor,
                                        details={"version": v["n"], "sha256": v["sha256"][:16], "cell": cells.get(key)})
        applied.append(key)
    store.execute("UPDATE workbook_versions SET final = 0 WHERE case_id = ?", (case["id"],))
    store.execute("UPDATE workbook_versions SET final = 1 WHERE id = ?", (version_id,))
    store.audit(case["id"], actor, "workbook_final", label=f"v{v['n']}", rationale=rationale,
                details={"version": v["n"], "sha256": v["sha256"][:16], "inputs_applied": len(applied),
                         "concluded_mid": v["outputs"].get("conclusion.mid")})
    service.run_valuation(case["id"], actor)          # the engine re-computes the final assumptions as a check
    return {**get(version_id), "applied": applied}


def summary(case_id: str) -> dict | None:
    """The header for the case: current figures, change since the first version, assumptions that moved most."""
    vs = list_versions(case_id)
    if not vs:
        return None
    cur = next((v for v in vs if v["final"]), vs[-1])
    first = vs[0]
    moved = []
    for k, val in cur["inputs"].items():
        a = first["inputs"].get(k)
        if val is None or a is None or abs(val - a) <= 1e-9:
            continue
        rel = abs(val - a) / abs(a) if a else float("inf")
        moved.append({"key": k, "from": a, "to": val, "rel": rel})
    moved.sort(key=lambda x: -x["rel"])
    labels = _labels(service_workflow(case_id))
    for m in moved:
        m["label"] = labels.get(m["key"], m["key"])
    mid_first, mid_cur = first["outputs"].get("conclusion.mid"), cur["outputs"].get("conclusion.mid")
    return {"current": cur, "is_final": bool(cur["final"]), "n_versions": len(vs), "first": first,
            "mid_change": (mid_cur - mid_first) if mid_cur is not None and mid_first is not None else None,
            "moved": moved[:5]}


def service_workflow(case_id: str) -> str:
    return store.one("SELECT workflow FROM cases WHERE id = ?", (case_id,))["workflow"]
