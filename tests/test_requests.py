"""Request tracker: the Excel workbook, the scope grid, sign-off, the link to cases, and timing rules."""

import pytest
from openpyxl import load_workbook

from valor import service, store, tracker


def _req(**kw):
    data = {"company": "Harbor Point Logistics", "deal_id": "D-1001", "requester_name": "Riley Park",
            "requester_email": "riley.park@example.com", "deal_size_musd": 180, "risk_rating": 5, "due_date": "2027-01-29"}
    return service.create_request({**data, **kw}, "a.chen")


def test_grid_proposes_scope_and_level_and_newer_versions_win():
    m = tracker.placeholder_mapping()
    rows = [dict(zip(tracker.MAPPING_COLUMNS, r)) for r in m]
    assert tracker.classify(180, 5, rows)["level"] == 3                      # >= $150m, RR 5-6
    assert tracker.classify(6, 3, rows)["in_scope"] is False                 # small and strong: out of scope
    assert not tracker.classify(None, 5, rows)["ok"]
    v2 = {**rows[0], "in_scope": "TRUE", "level": 1, "version": 2, "effective_date": "2026-06-01"}
    assert tracker.classify(5, 2, rows + [v2], "2026-07-01")["level"] == 1
    assert tracker.classify(5, 2, rows + [v2], "2026-05-01")["in_scope"] is False   # not yet effective


def test_business_days_and_risk_flags():
    assert tracker.add_business_days("2026-12-04", 1) == "2026-12-07"           # Friday + 1 = Monday
    assert tracker.business_days_between("2026-12-04", "2026-12-07") == 1
    table = tracker.stage_table([dict(zip(tracker.STAGE_COLUMNS, r)) for r in tracker.placeholder_stages()])
    q = {"status": "in_valuation", "level": 2, "status_since": "2026-12-01", "due_date": "2026-12-31"}
    assert tracker.assess(q, table, "2026-12-01", 2)["flag"] == "on_track"
    assert tracker.assess({**q, "due_date": "2026-12-08"}, table, "2026-12-01", 2)["flag"] == "at_risk"
    assert tracker.assess({**q, "due_date": "2026-11-30"}, table, "2026-12-01", 2)["flag"] == "late"
    assert tracker.assess({**q, "status": "delivered"}, table, "2026-12-01", 2)["flag"] == "done"


def test_owner_is_picked_by_level_then_load():
    rev = [dict(zip(tracker.REVIEWER_COLUMNS, r)) for r in tracker.placeholder_reviewers()]
    busy = [{"owner": "a.chen", "status": "in_valuation"}]
    assert tracker.pick_owner(1, rev, []) ["user_id"] == "a.chen"            # only analyst takes level 1
    assert tracker.pick_owner(2, rev, busy)["user_id"] != "a.chen"           # lightest load wins
    assert tracker.pick_owner(3, rev, [])["user_id"] in ("s.patel", "j.okafor")
    assert tracker.is_lead("m.reyes", rev) and not tracker.is_lead("a.chen", rev)


def test_request_to_case_to_delivered():
    rid = _req()
    q = service.get_request(rid)["request"]
    assert q["status"] == "pending_signoff" and q["proposed_level"] == 3
    with pytest.raises(service.ReviewError, match="team lead"):
        service.sign_off(rid, "a.chen", "approve")
    with pytest.raises(service.ReviewError, match="reason"):
        service.sign_off(rid, "m.reyes", "approve", level=2)                  # differs from the grid
    out = service.sign_off(rid, "m.reyes", "approve", "Collateral is liquid; level 2 is enough.", level=2, owner="a.chen")
    assert out == {"status": "assigned", "level": 2, "owner": "a.chen"}
    with pytest.raises(service.ReviewError, match="owner"):
        service.start_case(rid, "j.okafor")
    cid = service.start_case(rid, "m.reyes")                                  # a lead may start it ...
    case = service.get_case(cid)
    assert case["created_by"] == "a.chen" and case["extras"]["request_id"] == rid   # ... but the owner is the analyst
    assert service.get_request(rid)["request"]["status"] == "in_valuation"
    service.pull_data(cid, "a.chen")
    service.run_valuation(cid, "a.chen")
    service.set_opinion(cid, "a.chen", "concur", "Supported by every method.", [])
    service.submit(cid, "a.chen", "ready")
    service.approve(cid, "s.patel", "ok")
    assert service.get_request(rid)["request"]["status"] == "delivered"
    service.close_request(rid, "a.chen", "Memo sent.")
    events = [e["event"] for e in store.audit_trail(rid)]
    assert {"request_created", "request_signed_off", "request_case_created", "request_status"} <= set(events)
    assert store.verify_chain()["ok"]


def test_clarification_round_trip_and_reject_needs_reason():
    rid = _req(company="Cedar Ridge Foods", deal_id="", deal_size_musd=95, risk_rating=4)
    with pytest.raises(service.ReviewError):
        service.sign_off(rid, "m.reyes", "ask", "")
    service.sign_off(rid, "m.reyes", "ask", "Please confirm the current risk rating.")
    link = service.clarification_link(rid, "Please confirm the current risk rating.")
    assert link.startswith("https://mail.google.com/mail/?view=cm") and "send" not in link
    service.record_reply(rid, "a.chen", "Rating is now 5 after the Q3 review.")
    assert service.get_request(rid)["request"]["status"] == "reply_received"
    with pytest.raises(service.ReviewError, match="reason"):
        service.sign_off(rid, "m.reyes", "reject", "")
    service.sign_off(rid, "m.reyes", "reject", "Below the scope grid after all.")
    assert service.get_request(rid)["request"]["status"] == "rejected"


def test_workbook_keeps_human_tabs_and_refuses_while_open_in_excel():
    rid = _req()
    p = tracker.path()
    wb = load_workbook(p)
    wb["Stages"]["E5"] = 20                                                   # a person edits a setup tab in Excel
    wb.save(p)
    owner_file = p.with_name("~$" + p.name)
    owner_file.write_text("")
    with pytest.raises(service.ReviewError, match="open in Excel"):
        service.sign_off(rid, "m.reyes", "approve")
    owner_file.unlink()
    service.sign_off(rid, "m.reyes", "approve")
    wb = load_workbook(p)
    assert wb["Stages"]["E5"].value == 20 and set(tracker.SHEETS.values()) <= set(wb.sheetnames)
    assert [c.value for c in wb["Requests"][1]][:3] == ["request_id", "received_date", "company"]
    assert not tracker._lock_path(p).exists()
