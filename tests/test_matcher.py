"""Unit and integration tests for matching, CHOW SOP, duplicates, idempotency, and FastAPI review app."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import create_app
from db import SyncDB
from matcher import is_major_rename, normalize_street, run_matching
from scraper import WebsiteLocation

BELLHAVEN_PARENT = {
    "account_id": "PARENT_BH",
    "name": "Bellhaven Senior Living (Parent Account)",
    "parent_id": "",
    "parent_name": "",
    "billing_street": "",
    "billing_city": "",
    "billing_state": "",
    "billing_zip": "",
    "care_type": "",
    "status": "Active",
    "phone": "",
    "lifetime_revenue": 0,
    "outstanding_ar": 0,
    "chow_current_account": "",
    "duplicate_of_account": "",
    "note": "",
}


def _loc(**overrides) -> WebsiteLocation:
    base = dict(
        slug="bellhaven-of-test",
        url="https://example.com/communities/bellhaven-of-test",
        name="Bellhaven of Test",
        street="100 Main St",
        city="Columbus",
        state="OH",
        zip="43215",
        care_offerings=["Assisted Living"],
        crm_care_type="Assisted Living",
        administrator="Jane Doe",
        phone="(614) 555-0100",
    )
    base.update(overrides)
    return WebsiteLocation(**base)


def _acc(**overrides) -> dict:
    base = {
        "account_id": "ACC_1",
        "name": "Bellhaven of Test",
        "parent_id": "PARENT_BH",
        "parent_name": "Bellhaven Senior Living (Parent Account)",
        "billing_street": "100 Main Street",
        "billing_city": "Columbus",
        "billing_state": "OH",
        "billing_zip": "43215",
        "care_type": "Assisted Living",
        "status": "Active",
        "phone": "(614) 555-0100",
        "lifetime_revenue": 0,
        "outstanding_ar": 0,
        "chow_current_account": "",
        "duplicate_of_account": "",
        "note": "",
    }
    base.update(overrides)
    return base


def test_normalize_street_variants():
    assert normalize_street("1250 NW Franklin Street") == normalize_street("1250 Northwest Franklin St.")
    assert normalize_street("3313 Wilmington Pike") == normalize_street("3313 Wilmington Pk")
    assert normalize_street("199 Barks Rd W") == normalize_street("199 Barks Road West")
    assert normalize_street("45 St Lawrence Dr") == normalize_street("45 Saint Lawrence Drive")


def test_major_rename_vs_stylistic_variant():
    assert not is_major_rename("Bellhaven Rehab and Nursing of Grove City", "Bellhaven Rehabilitation & Nursing of Grove City")
    assert not is_major_rename("Bellhaven Health Care Center of Ashland", "Bellhaven Healthcare Centre of Ashland")
    assert not is_major_rename("Arbors at Bellhaven Dayton", "The Arbors at Bellhaven - Dayton")
    assert is_major_rename("Riverbend Manor Care Center", "Bellhaven of Chagrin Falls")
    assert is_major_rename("Chesterton Senior Commons", "Bellhaven of Chesterton")


def test_chow_split_when_revenue_and_ar_positive():
    loc = _loc(slug="bellhaven-of-tiffin", name="Bellhaven of Tiffin", street="45 St Lawrence Dr", city="Tiffin", zip="44883")
    old = _acc(
        account_id="ACC_TIFFIN",
        name="Bellhaven of Tiffin",
        parent_id="PARENT_CT",
        parent_name="Cedar Trail Communities (Parent Account)",
        billing_street="45 St Lawrence Dr",
        billing_city="Tiffin",
        billing_zip="44883",
        lifetime_revenue=84000,
        outstanding_ar=12400,
    )
    report = run_matching([loc], [BELLHAVEN_PARENT, old], [])
    assert len(report.proposals) == 1
    p = report.proposals[0]
    assert p.category == "chow_split"
    assert len(p.actions) == 2
    assert p.actions[0].method == "POST"
    assert p.actions[0].payload["parent_id"] == "PARENT_BH"
    assert p.actions[1].method == "PATCH"
    assert p.actions[1].endpoint == "/accounts/ACC_TIFFIN"
    assert "parent_id" not in p.actions[1].payload
    assert p.actions[1].payload["chow_current_account"] == "$CREATED_ACCOUNT_ID"


def test_direct_reparent_when_ar_is_zero():
    loc = _loc(slug="bellhaven-lima", name="Bellhaven Crossings of Lima", street="3115 N Cole St", city="Lima", zip="45801")
    acc = _acc(
        account_id="ACC_LIMA",
        name="Bellhaven Crossings of Lima",
        parent_id="PARENT_HV",
        parent_name="Harborview Care Group (Parent Account)",
        billing_street="3115 N Cole St",
        billing_city="Lima",
        billing_zip="45801",
        lifetime_revenue=47000,
        outstanding_ar=0,
    )
    report = run_matching([loc], [BELLHAVEN_PARENT, acc], [])
    assert len(report.proposals) == 1
    p = report.proposals[0]
    assert p.category == "reparent"
    assert len(p.actions) == 1
    assert p.actions[0].method == "PATCH"
    assert p.actions[0].payload["parent_id"] == "PARENT_BH"


def test_duplicate_detection_and_survivor_selection():
    loc = _loc(slug="bellhaven-owosso", name="Bellhaven of Owosso", street="1120 W Main St", city="Owosso", state="MI", zip="48867", administrator="Gloria Lambert", phone="(734) 503-1363")
    acc_good = _acc(account_id="ACC_GOOD", name="Bellhaven of Owosso", billing_street="1120 W Main St", billing_city="Owosso", billing_state="MI", billing_zip="48867", phone="(734) 503-1363")
    acc_dup = _acc(account_id="ACC_DUP", name="Bellhaven of Owosso", billing_street="1120 West Main Street", billing_city="Owosso", billing_state="MI", billing_zip="48867", phone="(330) 383-5991")
    contacts = [{"contact_id": "C1", "account_id": "ACC_GOOD", "name": "Gloria Lambert", "title": "Administrator"}]

    report = run_matching([loc], [BELLHAVEN_PARENT, acc_good, acc_dup], contacts)
    assert len(report.confident_matches) == 1
    assert report.confident_matches[0].crm_account_id == "ACC_GOOD"
    assert len(report.proposals) == 1
    p = report.proposals[0]
    assert p.category == "duplicate"
    assert p.actions[0].endpoint == "/accounts/ACC_DUP"
    assert p.actions[0].payload["duplicate_of_account"] == "ACC_GOOD"
    assert p.actions[0].payload["status"] == "Inactive"


def test_false_positive_decoys_are_not_matched():
    loc_amberly = _loc(slug="amberly-manor", name="Amberly Manor", street="4390 Darrow Rd", city="Hudson", state="OH", zip="44236")
    decoy_co = _acc(account_id="DECOY_CO", name="Amberly Manor", parent_id="PARENT_JP", parent_name="Juniper Point", billing_street="918 S Nevada Ave", billing_city="Colorado Springs", billing_state="CO", billing_zip="80903")

    report = run_matching([loc_amberly], [BELLHAVEN_PARENT, decoy_co], [])
    assert len(report.proposals) == 1
    p = report.proposals[0]
    assert p.category == "create_account"
    assert any("DECOY_CO" in line for line in p.evidence)


def test_divestiture_chow_and_missing_from_website():
    sandusky_old = _acc(
        account_id="ACC_SANDUSKY_BH",
        name="Bellhaven of Sandusky",
        billing_street="2715 Columbus Ave",
        billing_city="Sandusky",
        billing_state="OH",
        billing_zip="44870",
        lifetime_revenue=130000,
        outstanding_ar=5200,
    )
    sandusky_new = _acc(
        account_id="ACC_SANDUSKY_MS",
        name="Millstone Care of Sandusky",
        parent_id="PARENT_MS",
        parent_name="Millstone Health Partners (Parent Account)",
        billing_street="2715 Columbus Ave",
        billing_city="Sandusky",
        billing_state="OH",
        billing_zip="44870",
    )
    alliance = _acc(
        account_id="ACC_ALLIANCE",
        name="Bellhaven Care Center of Alliance",
        billing_street="1785 Freshley Ave",
        billing_city="Alliance",
        billing_state="OH",
        billing_zip="44601",
    )
    report = run_matching([], [BELLHAVEN_PARENT, sandusky_old, sandusky_new, alliance], [])
    by_cat = {p.category: p for p in report.proposals}
    assert "divestiture_chow" in by_cat
    assert by_cat["divestiture_chow"].actions[0].payload["chow_current_account"] == "ACC_SANDUSKY_MS"
    assert "parent_id" not in by_cat["divestiture_chow"].actions[0].payload
    assert "missing_from_website" in by_cat
    assert by_cat["missing_from_website"].actions[0].payload["status"] == "Needs Review"


def test_idempotency_after_approve_and_reject(tmp_path):
    db = SyncDB(str(tmp_path / "test.db"))
    loc1 = _loc(slug="new-one", name="Bellhaven One", street="10 First St", city="Batavia", zip="45103")
    loc2 = _loc(slug="new-two", name="Bellhaven Two", street="20 Second St", city="Carlisle", state="PA", zip="17015")
    report = run_matching([loc1, loc2], [BELLHAVEN_PARENT], [])

    r1 = db.save_match_report(report)
    assert r1["new_proposals"] == 2
    assert r1["skipped_decided"] == 0

    proposals = db.list_proposals(status="pending")
    db.mark_approved(proposals[0]["id"], [{"mock": True}], decision_note="ok")
    db.mark_rejected(proposals[1]["id"], decision_note="skip")

    r2 = db.save_match_report(report)
    assert r2["new_proposals"] == 0
    assert r2["refreshed_pending"] == 0
    assert r2["skipped_decided"] == 2
    assert len(db.list_proposals(status="pending")) == 0


def test_review_app_endpoints_and_chow_execution(tmp_path):
    class FakeCRM:
        def __init__(self):
            self.created = []
            self.updated = []

        def create_account(self, payload):
            self.created.append(payload)
            return {"account_id": "NEW_999", **payload}

        def update_account(self, account_id, payload):
            self.updated.append((account_id, payload))
            return {"account_id": account_id, **payload}

    db = SyncDB(str(tmp_path / "app.db"))
    fake = FakeCRM()
    loc = _loc(slug="bellhaven-of-tiffin", name="Bellhaven of Tiffin", street="45 St Lawrence Dr", city="Tiffin", zip="44883")
    old = _acc(
        account_id="ACC_TIFFIN",
        name="Bellhaven of Tiffin",
        parent_id="PARENT_CT",
        parent_name="Cedar Trail",
        billing_street="45 St Lawrence Dr",
        billing_city="Tiffin",
        billing_zip="44883",
        lifetime_revenue=84000,
        outstanding_ar=12400,
    )
    db.save_match_report(run_matching([loc], [BELLHAVEN_PARENT, old], []))

    app = create_app(db=db, client=fake)
    tc = TestClient(app)

    assert tc.get("/api/health").status_code == 200
    assert tc.get("/").status_code == 200
    summary = tc.get("/api/summary").json()
    assert summary["pending"] == 1

    pid = tc.get("/api/proposals?status=pending").json()[0]["id"]
    resp = tc.post(f"/api/proposals/{pid}/approve", json={"note": "Verified CHOW SOP"})
    assert resp.status_code == 200
    assert len(fake.created) == 1
    assert fake.created[0]["parent_id"] == "PARENT_BH"
    assert len(fake.updated) == 1
    assert fake.updated[0][0] == "ACC_TIFFIN"
    assert fake.updated[0][1]["chow_current_account"] == "NEW_999"
    assert "parent_id" not in fake.updated[0][1]
