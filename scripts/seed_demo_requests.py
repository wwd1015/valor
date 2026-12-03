"""Add demo valuation requests to the tracker workbook, in different states.

    python scripts/seed_demo_requests.py

Writes to the tracker set in config/settings.yaml (tracker.path, or VALOR_TRACKER). Requests for pipeline deals
that already have an unlinked case are linked to it. All names and emails are made up.
"""

import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("VALOR_AGENT_MODE", "mock")

from valor import service, tracker  # noqa: E402
from valor.data import get_source  # noqa: E402


def main():
    today = date.today().isoformat()
    d = lambda n: tracker.add_business_days(today, n)  # noqa: E731
    deals = get_source().deals().set_index("deal_id")

    def pipeline(deal_id, requester, email, due, notes=""):
        r = deals.loc[deal_id]
        return {"company": r["borrower_name"], "deal_id": deal_id, "requester_name": requester, "requester_email": email,
                "deal_size_musd": float(r["commitment_musd"]), "risk_rating": int(r["internal_rating"]), "due_date": due,
                "notes": notes}

    plan = [
        (pipeline("D-2001", "Jamie Fox", "jamie.fox@example.com", d(3), "Impairment assessment for the workout."), "start"),
        (pipeline("D-1001", "Riley Park", "riley.park@example.com", d(16), "Annual review; collateral value support."), "start"),
        (pipeline("D-1003", "Taylor Brooks", "taylor.brooks@example.com", d(9)), "assign"),
        (pipeline("D-1002", "Casey Lin", "casey.lin@example.com", d(9), "New origination."), "pending"),
        (pipeline("D-2002", "Morgan Hale", "morgan.hale@example.com", d(14)), "ask"),
        ({"company": "Tidewater Packaging", "requester_name": "Lee Chen", "requester_email": "lee.chen@example.com",
          "deal_size_musd": 6, "risk_rating": 3, "due_date": d(12)}, "reject"),
        ({"company": "Silverbrook Retail Partners", "requester_name": "Ben Okafor", "requester_email": "ben.okafor@example.com",
          "deal_size_musd": 44, "risk_rating": 8, "due_date": d(2)}, "pending"),
    ]
    unlinked = {c["deal_id"]: c["id"] for c in service.list_cases()
                if not service.get_case(c["id"])["extras"].get("request_id")}
    for data, step in plan:
        rid = service.create_request(data, "a.chen")
        if step == "pending":
            continue
        if step == "ask":
            service.sign_off(rid, "m.reyes", "ask", "Please confirm the current risk rating and the date you need.")
            continue
        if step == "reject":
            service.sign_off(rid, "m.reyes", "reject", "Below the scope grid; the first line's valuation stands.")
            continue
        out = service.sign_off(rid, "m.reyes", "approve")
        if step == "start":
            service.start_case(rid, out["owner"], case_id=unlinked.pop(data.get("deal_id"), None))
    service.sync_requests()
    print(f"{len(plan)} requests in {tracker.path()}")


if __name__ == "__main__":
    main()
