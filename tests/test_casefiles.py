"""Cases in a shared folder: two laptops (two SQLite working copies) share one case folder."""

import json

import pytest

from valor import casefiles, config, service, store


@pytest.fixture
def laptops(tmp_path, monkeypatch):
    """Switch between laptop A and laptop B; both point at the same shared case folder (set in conftest)."""
    def use(name):
        casefiles.flush()
        monkeypatch.setenv("VALOR_DB", str(tmp_path / f"{name}.db"))
        config.settings.cache_clear()
        s = config.settings()                       # keep the test overrides from conftest
        s["agent"]["auto_explain"] = False          # no background thread writing to the other laptop's DB
        s["storage"]["agent_runs_dir"] = str(tmp_path / "agent_runs")
    use("a")
    return use


def _ready(cid):
    service.pull_data(cid, "a.chen")
    service.run_valuation(cid, "a.chen")


def test_a_case_made_on_one_laptop_shows_on_another(laptops):
    cid = service.create_case("D-1001", "performing", "a.chen")
    _ready(cid)
    assert casefiles.flush()[cid] == "saved"
    rec = json.loads(casefiles.record_path(cid).read_text())
    assert rec["case_id"] == cid and rec["tables"]["valuation_runs"]
    laptops("b")
    assert not service.list_cases()
    assert casefiles.pull()[cid] == "loaded"
    assert service.get_case(cid)["deal_id"] == "D-1001" and service.latest_run(cid)
    # B continues the case; A sees it
    service.set_opinion(cid, "a.chen", "concur", "Supported by every method.", [])
    laptops("a")
    assert casefiles.pull()[cid] == "loaded"
    assert service.get_case(cid)["opinion"]
    assert store.verify_chain(cid)["ok"]
    nid = service.create_case("D-1002", "performing", "j.okafor")       # ids never repeat across laptops
    assert nid != cid


def test_changed_on_both_laptops_pauses_the_case_until_a_version_is_kept(laptops):
    cid = service.create_case("D-1001", "performing", "a.chen")
    _ready(cid)
    casefiles.flush()
    laptops("b")
    casefiles.pull()
    service.adjust_input(cid, "erp", 0.065, "House equity risk premium.", "a.chen")
    laptops("a")                                                        # B saved; A has not pulled yet
    service.adjust_input(cid, "comps_mid", 7.0, "Peer set skews large.", "a.chen")
    assert casefiles.flush()[cid] == "conflict"
    with pytest.raises(service.ReviewError, match="another laptop"):
        service.adjust_input(cid, "erp", 0.06, "Try again.", "a.chen")
    keys = [v["key"] for v in service.case_versions(cid)]
    assert keys == ["this_laptop", "case.json"]
    service.resolve_case_conflict(cid, "case.json", "a.chen")           # keep B's version
    vals = service.input_values(cid)
    assert vals["erp"] == 0.065
    events = [e["event"] for e in store.audit_trail(cid)]
    assert events.count("input_adjusted") >= 2 and "case_version_chosen" in events   # A's change stays on record
    assert list((store.case_dir(cid, casefiles.HISTORY)).glob("*.json"))
    assert store.verify_chain(cid)["ok"] and store.verify_chain(cid)["forks"] >= 1
    service.adjust_input(cid, "erp", 0.06, "Editing works again.", "a.chen")


def test_drive_copy_of_a_case_is_flagged(laptops):
    cid = service.create_case("D-1001", "performing", "a.chen")
    casefiles.flush()
    p = casefiles.record_path(cid)
    p.with_name("case (1).json").write_text(p.read_text())
    laptops("b")
    assert casefiles.pull()[cid] == "conflict"
    assert casefiles.conflict(cid)["reason"] == "drive_copy"
    service.resolve_case_conflict(cid, "case.json", "a.chen")
    assert not casefiles.copies(cid) and service.get_case(cid)["id"] == cid


def test_saved_paths_are_relative_to_the_shared_folder(laptops):
    from valor.report import render
    cid = service.create_case("D-1001", "performing", "a.chen")
    _ready(cid)
    service.set_opinion(cid, "a.chen", "concur", "Supported by every method.", [])
    rep = render.generate(cid, "one_pager.md.j2", "a.chen", use_agent=False)
    casefiles.flush()
    text = casefiles.record_path(cid).read_text()
    assert casefiles.TOKEN in text and str(store.cases_root()) not in text
    laptops("b")
    casefiles.pull()
    row = store.one("SELECT * FROM reports WHERE case_id = ?", (cid,))
    assert row["md_path"].startswith(str(store.cases_root())) and rep
