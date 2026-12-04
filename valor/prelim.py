"""Preliminary findings: drafted from the final workbook version, shared with stakeholders for confirmation.

Every figure comes from the final workbook (read by its cell map), the version history or the engine check; the
wording is a fixed template. The analyst can edit the text before sharing. Stakeholders' answers are recorded
on the case, and the memo is written from the confirmed findings.
"""

from __future__ import annotations

from valor import profile, store, versions
from valor.config import user
from valor.fmt import fmt, money


def _who(uid) -> str:
    try:
        return user(uid)["name"]
    except Exception:  # noqa: BLE001
        return str(uid)


def _pct_or_num(v) -> str:
    if v is None:
        return "—"
    return fmt(v, "pct") if abs(v) < 1.5 else f"{v:,.1f}"


def engine_check(case_id: str, final: dict) -> dict | None:
    """The engine's figure for the final assumptions next to the workbook's."""
    from valor import service
    run = service.latest_run(case_id)
    if not run or not final:
        return None
    o = final["outputs"]
    res = run["results"]
    if o.get("conclusion.mid") is not None:
        wb, eng = o["conclusion.mid"], res["conclusion"]["mid"]
        label = "Concluded enterprise value, mid"
    else:
        lm = next((m for m in res["methods"] if m["method"] == "liquidation"), None)
        if not lm or o.get("liquidation.low") is None:
            return None
        wb, eng = (o["liquidation.low"] + o["liquidation.high"]) / 2, (lm["low"] + lm["high"]) / 2
        label = "Liquidation recovery, mid"
    diff = (wb - eng) / eng if eng else 0.0
    return {"label": label, "workbook": wb, "engine": eng, "diff": diff, "ok": abs(diff) <= 0.01,
            "current": service.run_is_current(case_id)}


def draft(case: dict) -> dict:
    """-> {version, sections: [(title, [lines])], text}."""
    cid = case["id"]
    vs = versions.list_versions(cid)
    fin = versions.final(cid)
    if not fin:
        raise ValueError("No final version")
    d = case["deal"]
    o = fin["outputs"]
    fl = d.get("first_line_value_musd")
    sec = []

    head = []
    if o.get("conclusion.mid") is not None:
        mid = o["conclusion.mid"]
        head.append(f"Concluded enterprise value USD {money(mid)}m (range {money(o.get('conclusion.low'))} to "
                    f"{money(o.get('conclusion.high'))}), from workbook v{fin['n']}, marked final by {_who(fin['actor'])} "
                    f"on {str(fin['ts'])[:10]}.")
    else:
        mid = None
        head.append(f"Liquidation recovery USD {money(o.get('liquidation.low'))}m to {money(o.get('liquidation.high'))}m; "
                    f"distressed going concern USD {money(o.get('distressed_gc.low'))}m to {money(o.get('distressed_gc.high'))}m, "
                    f"from workbook v{fin['n']}, marked final by {_who(fin['actor'])} on {str(fin['ts'])[:10]}.")
        if o.get("liquidation.low") is not None:
            mid = (o["liquidation.low"] + o["liquidation.high"]) / 2
    if fl and mid is not None:
        head.append(f"The first line's value is USD {money(fl)}m; the second line's midpoint is "
                    f"{(mid - fl) / fl:+.1%} against it.")
    if d.get("commitment_musd") and mid is not None:
        head.append(f"Exposure USD {money(d['commitment_musd'])}m; coverage at the midpoint {mid / d['commitment_musd']:.2f}x.")
    sec.append(("Summary", head))

    story = []
    prev_mid = None
    for v in vs:
        vm = v["outputs"].get("conclusion.mid")
        if vm is None and v["outputs"].get("liquidation.low") is not None:
            vm = (v["outputs"]["liquidation.low"] + v["outputs"]["liquidation.high"]) / 2
        delta = f" ({vm - prev_mid:+,.1f})" if vm is not None and prev_mid is not None else ""
        story.append(f"v{v['n']}, {v['kind_label']}, {_who(v['actor'])}, {str(v['ts'])[:10]}: {v['note']}. "
                     f"Value {money(vm)}{delta}." + (" Final." if v["final"] else ""))
        prev_mid = vm if vm is not None else prev_mid
    sec.append(("How the valuation developed", story))

    s = versions.summary(cid)
    moved = [f"{m['label']}: {_pct_or_num(m['from'])} to {_pct_or_num(m['to'])}" for m in (s or {}).get("moved", [])]
    if moved:
        sec.append((f"Assumptions that moved most since v{vs[0]['n']}", moved))

    chk = engine_check(cid, fin)
    if chk:
        sec.append(("Engine check", [f"{chk['label']}: workbook {money(chk['workbook'])}, engine {money(chk['engine'])} "
                                     f"({(chk['diff'] if abs(chk['diff']) >= 5e-5 else 0.0):+.2%}). " + ("They agree." if chk["ok"] else "They differ; explain before sharing.")]))

    prof = profile.current(cid)
    if prof:
        ctx, gaps = [], []
        for key, name, _ in profile.SECTIONS:
            p = prof["sections"][key]
            if p["status"] == "not_found":
                gaps.append(name)
            elif p["points"]:
                ctx.append(f"{name}: {p['points'][0]['text']} ({p['points'][0]['doc']}, {p['points'][0]['loc']})")
        if ctx:
            sec.append(("Deal context", ctx))
        if gaps:
            sec.append(("Open points", [f"Not found in the loan documents: {', '.join(gaps)}."]))

    title = f"Preliminary valuation findings: {case['borrower_name']} ({cid})"
    text = "\n\n".join([f"# {title}"] + [f"## {t}\n" + "\n".join(f"- {x}" for x in lines) for t, lines in sec])
    return {"version": fin["n"], "title": title, "sections": sec, "text": text}


def state(case: dict) -> dict:
    return case["extras"].get("findings") or {}


def confirmed(case: dict) -> bool:
    f = state(case)
    return bool(f.get("text")) and any(c["response"] == "confirmed" for c in f.get("confirmations", []))


def is_stale(case: dict) -> bool:
    """The findings were drafted from a version that is no longer the final one."""
    f = state(case)
    fin = versions.final(case["id"])
    return bool(f.get("text")) and (not fin or f.get("version") != fin["n"])


def now() -> str:
    return store.now()
