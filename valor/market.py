"""Market data: information that is not about this deal (rates, sector parameters, peer multiples, recovery
benchmarks), pulled from the bank's market tables (Snowflake; mock CSVs here).

It is reference for the officer. They look at it on the case's Market data tab, leave out peers that do not fit,
and set what they pick in the valuation workbook. Valor never writes market data into the workbook or into the
case's inputs: those take the final workbook's values. Facts about the deal come from the input file instead.
"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

from valor.data import get_source
from valor.data.resolvers import resolve
from valor.workflow import template

# table name -> (title, id column, label column)
TABLES = {
    "rates": ("Market rates", "metric", "metric"),
    "sector_params": ("Sector parameters", "sector", "sector"),
    "trading_comps": ("Trading comparables", "ticker", "company_name"),
    "precedent_transactions": ("Precedent transactions", "target", "target"),
    "distressed_transactions": ("Distressed transactions", "target", "target"),
    "recovery_rates": ("Recovery-rate benchmarks", "asset_class", "asset_class"),
}
PEER_TABLES = ("trading_comps", "precedent_transactions", "distressed_transactions")
# Where the valuation workbook keeps its own peer lists; its percentile cells are formulas over these ranges.
# PLACEHOLDER: the layout of workbook/master_valuation.xlsx. Columns are in the workbook's order.
PEER_LISTS = {
    "performing": {
        "trading_comps": {"range": "Comps!A3:C9", "columns": ["ticker", "company_name", "ev_ebitda"],
                          "inputs": ("comps_low", "comps_mid", "comps_high")},
        "precedent_transactions": {"range": "Precedents!A3:C8", "columns": ["close_date", "target", "ev_ebitda"],
                                   "inputs": ("txn_low", "txn_mid", "txn_high")},
    },
}


def peer_list(workflow: str, table: str) -> dict | None:
    return PEER_LISTS.get(workflow, {}).get(table)


def paste_rows(workflow: str, table: str, df: pd.DataFrame) -> pd.DataFrame | None:
    """The kept peers in the workbook's column order, ready to paste into its peer list."""
    pl = peer_list(workflow, table)
    if not pl or df is None:
        return None
    return df[pl["columns"]].reset_index(drop=True)
MARKET_KINDS = ("rate", "credit_rate", "sector", "comps", "txn", "txn_distressed", "recovery")


# what each pull reads: Valor table -> (logical table in config/data_sources.yaml, filter)
QUERIES = {
    "rates": ("mkt_rates", "all rates, latest as-of date"),
    "sector_params": ("mkt_sector_params", "sector = {sector}"),
    "trading_comps": ("mkt_trading_comps", "sector = {sector}"),
    "precedent_transactions": ("mkt_precedent_txns", "sector = {sector}, not distressed"),
    "distressed_transactions": ("mkt_precedent_txns", "sector = {sector}, distressed"),
    "recovery_rates": ("mkt_recovery_rates", "all asset classes"),
}


def provenance(sector: str, tables: dict[str, pd.DataFrame]) -> list[dict]:
    from valor.config import table_map
    tm = table_map()
    out = []
    for name, df in tables.items():
        logical, flt = QUERIES[name]
        as_of = str(df["as_of"].max()) if "as_of" in df.columns and not df.empty else None
        out.append({"name": name, "title": TABLES[name][0], "table": tm.get(logical, logical),
                    "filter": flt.format(sector=f"'{sector}'"), "rows": len(df), "as_of": as_of})
    return out


def pull(sector: str) -> tuple[dict[str, pd.DataFrame], str]:
    src = get_source()
    sp = src.sector_params(sector)
    return {
        "rates": src.rates(),
        "sector_params": pd.DataFrame([sp]) if sp else pd.DataFrame(),
        "trading_comps": src.trading_comps(sector),
        "precedent_transactions": src.precedents(sector, distressed=False),
        "distressed_transactions": src.precedents(sector, distressed=True),
        "recovery_rates": src.recovery_rates(),
    }, src.label


def kept(tables: dict[str, pd.DataFrame], excluded: dict[str, list]) -> dict[str, pd.DataFrame]:
    """The tables without the rows the officer left out."""
    out = dict(tables)
    for name in PEER_TABLES:
        df = tables.get(name)
        if df is not None and not df.empty:
            idc = TABLES[name][1]
            out[name] = df[~df[idc].astype(str).isin([str(x) for x in excluded.get(name, [])])].reset_index(drop=True)
    return out


def is_market(source: str) -> bool:
    return source.partition(":")[0] in MARKET_KINDS


def suggestions(case: dict, tables: dict[str, pd.DataFrame], excluded: dict[str, list]) -> list[dict]:
    """For each market input of the workflow: the figure from the kept rows, where it goes in the workbook, and
    where it came from. A suggestion for the officer, never written anywhere."""
    from valor.excel.workbook import mapping
    cells = mapping().get(case["workflow"], {}).get("inputs", {})
    t = kept(tables, excluded)
    sp = t.get("sector_params")
    empty = pd.DataFrame()
    ctx = SimpleNamespace(
        fin=empty, rates=t.get("rates", empty),
        sector_params=sp.iloc[0].to_dict() if sp is not None and not sp.empty else {},
        comps=t.get("trading_comps", empty), txns=t.get("precedent_transactions", empty),
        txns_distressed=t.get("distressed_transactions", empty), recovery=t.get("recovery_rates", empty),
        sector=case["sector"], deal={"deal_id": case["deal_id"], "rating_bucket": case["deal"].get("rating_bucket")})
    out = []
    for g in template(case["workflow"])["input_groups"]:
        for i in g.get("inputs", []):
            if not is_market(i["source"]):
                continue
            try:
                r = resolve(i["source"], ctx)
                value, ref = r.value, r.ref
            except Exception:  # noqa: BLE001 - a missing table or row: nothing to suggest
                value, ref = None, "no data"
            cell = cells.get(i["key"])
            for table, pl in PEER_LISTS.get(case["workflow"], {}).items():
                if i["key"] in pl["inputs"]:
                    cell = f"{cell}: a formula over the peer list {pl['range']}"
            out.append({"key": i["key"], "label": i["label"], "unit": i["unit"], "group": g["label"],
                        "cell": cell, "value": value, "ref": ref})
    return out


def history(tables: dict[str, pd.DataFrame], excluded: dict[str, list]) -> dict:
    """What the engine's rule checks need from the market data (peer counts, recovery benchmarks)."""
    t = kept(tables, excluded)
    h: dict = {}
    if "trading_comps" in t:
        h["n_comps"] = len(t["trading_comps"])
    if "precedent_transactions" in t:
        h["n_txns"] = len(t["precedent_transactions"])
    rr = t.get("recovery_rates")
    if rr is not None and not rr.empty:
        h["recovery_table"] = {r.asset_class: (float(r.recovery_low), float(r.recovery_high)) for r in rr.itertuples()}
    return h
