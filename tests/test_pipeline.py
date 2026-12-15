"""Tests use made-up names only."""
from datetime import date

import pytest

from pipeline import db, spend
from pipeline.config import load_config
from pipeline.contacts.tracerfy import build_request, parse_result, scrub
from pipeline.ghl.client import GHLWriteBlocked, plan_contact, send
from pipeline.names import parse_nal_owner, parse_person, same_person_name
from pipeline.rules import Step1Facts, evaluate

CFG = load_config()
TODAY = date(2026, 12, 15)


def facts(**kw):
    base = dict(firm="KPMG", title="Partner, Tax", office_state="FL", current_evidence_date=date(2026, 6, 1))
    base.update(kw)
    return Step1Facts(**base)


@pytest.mark.parametrize("kw,decision,code", [
    ({}, "pass", "ok"),
    ({"title": "Managing Director, Tax"}, "reject", "seniority"),
    ({"title": "Senior Manager"}, "reject", "seniority"),
    ({"office_state": "PA"}, "reject", "state"),
    ({"is_former": True}, "reject", "former"),
    ({"firm": None}, "not_enough_evidence", "firm"),
    ({"title": None}, "not_enough_evidence", "title"),
    ({"current_evidence_date": date(2022, 12, 16)}, "review", "currency"),
    ({"identity_confident": False}, "review", "identity"),
    ({"firm": "McKinsey", "title": "Principal"}, "reject", "seniority"),  # Principal counts only at Big 4
    ({"title": "Chief Wizard"}, "review", "title"),
    ({"firm": "McKinsey", "title": "Expert Associate Partner"}, "reject", "seniority"),
    ({"firm": "BCG", "title": "Partner & Associate Director"}, "review", "title"),
    ({"firm": "BCG", "title": "Managing Director & Partner"}, "pass", "ok"),
    ({"firm": "EY", "title": "Principal"}, "pass", "ok"),
])
def test_rules(kw, decision, code):
    r = evaluate(facts(**kw), CFG, TODAY)
    assert (r.decision, r.reason_code) == (decision, code)


def test_names_accents_hyphens_double_surname():
    a = parse_person("José Pérez-Gómez")
    assert a.first == "JOSE" and a.last_parts == ["PEREZ", "GOMEZ"]
    owners = parse_nal_owner("GOMEZ JOSE A & MARIA")
    assert owners[0].first == "JOSE" and owners[1].first == "MARIA" and owners[1].last_parts == ["GOMEZ"]
    assert same_person_name(a, owners[0]) == "name"


def test_middle_initial_conflict():
    assert same_person_name(parse_person("Jane Q Doe"), parse_nal_owner("DOE JANE R")[0]) == "conflict"
    assert same_person_name(parse_person("Jane Q Doe"), parse_nal_owner("DOE JANE Q")[0]) == "name+middle"


def test_entity_owner_is_not_a_person():
    assert parse_nal_owner("DOE FAMILY TRUST") == []
    assert parse_nal_owner("SUNNY HOLDINGS LLC") == []


def test_spend_blocked_by_default(tmp_path):
    p = tmp_path / "t.db"
    db.init(p)
    with db.connect(p) as con:
        with pytest.raises(spend.SpendBlocked):
            spend.reserve(con, CFG, provider="tracerfy", person_key="x", request_id="r1", est_cost=0.1)


def test_spend_cap_and_no_repeat(tmp_path, monkeypatch):
    monkeypatch.setenv("BIG34_ALLOW_SPEND", "yes")
    cfg = {**CFG, "spend": {**CFG["spend"], "paid_calls_enabled": True}}
    p = tmp_path / "t.db"
    db.init(p)
    with db.connect(p) as con:
        spend.reserve(con, cfg, provider="tracerfy", person_key="x", request_id="r1", est_cost=1)
        with pytest.raises(spend.SpendBlocked):  # same request id = crash re-run
            spend.reserve(con, cfg, provider="tracerfy", person_key="x", request_id="r1", est_cost=1)
        spend.settle(con, "r1", charged=True)
        with pytest.raises(spend.SpendBlocked):  # same person within 6 months
            spend.reserve(con, cfg, provider="tracerfy", person_key="x", request_id="r2", est_cost=1)
        with pytest.raises(spend.SpendBlocked):  # weekly cap
            spend.reserve(con, cfg, provider="tracerfy", person_key="y", request_id="r3", est_cost=60)


def test_ghl_blocked_and_tag_last():
    with pytest.raises(GHLWriteBlocked):
        send(cfg=CFG)
    plan = plan_contact({"first_name": "Jane", "email": "x"}, "Big4")
    assert plan[-1][0] == "add_tag"
    with pytest.raises(ValueError):
        plan_contact({"home_address": "x"}, "Big4")
    with pytest.raises(GHLWriteBlocked):
        plan_contact({"never_upload": True}, "Big4")


def test_scrub_drops_dob_and_relatives():
    assert scrub({"phone": "1", "DOB": "x", "relatives": []}) == {"phone": "1"}


# ---- address matching (made-up names) ----
from pipeline.address.run import grade, owner_variants


def _h(owner, homestead=True, county="Dade", parcel="1", verdict="name"):
    return {"owner_raw": owner, "homestead": homestead, "county": county, "parcel": parcel, "verdict": verdict}


def test_owner_variants_double_surname_and_entities():
    firsts = {v.first for v in owner_variants("PEREZ GOMEZ JOSE A")}
    assert {"GOMEZ", "JOSE"} <= firsts
    assert owner_variants("SUNNY BAY HOLDINGS LLC") == []
    assert owner_variants("CONFIDENTIAL") == []


def test_grade_levels():
    metro = ["Dade", "Broward"]
    assert grade([], metro)[0] == "none"
    assert grade([_h("DOE JANE")], metro)[0] == "good"
    assert grade([_h("DOE JANE Q", verdict="name+middle")], metro)[0] == "strong"
    assert grade([_h("DOE JANE", homestead=False)], metro)[0] == "weak"
    assert grade([_h("DOE JANE", county="Leon")], metro)[0] == "weak"
    assert grade([_h("DOE JANE", parcel="1"), _h("DOE JANE R", parcel="2")], metro)[0] == "weak"
    assert grade([_h(f"DOE JANE {c}", parcel=c) for c in "ABCD"], metro)[0] == "weak"


DOMAIN = "@" + "example.com"


def _rec(first, last, litigator=False):
    return {"first_name": first, "last_name": last, "full_dataset": {
        "dob": "1980-01", "age": 46, "litigator": litigator,
        "phones": [{"number": "5550000002", "type": "Landline", "dnc": False, "rank": 1},
                   {"number": "5550000001", "type": "Mobile", "dnc": True, "rank": 2}],
        "emails": [{"email": "b" + DOMAIN, "rank": 2}, {"email": "a" + DOMAIN, "rank": 1}]}}


def test_tracerfy_parse_prefers_mobile_and_keeps_dnc():
    r = parse_result(_rec("Pat", "Quill"), "Pat Quill")
    assert r["decision"] == "ok" and r["phone"] == "5550000001" and r["phone_dnc"] is True
    assert r["emails"] == ["a" + DOMAIN, "b" + DOMAIN]
    assert "dob" not in str(r) and "age" not in r


def test_tracerfy_rejects_other_person_and_flags_litigator():
    assert parse_result(_rec("Sam", "Quill"), "Pat Quill")["decision"] == "reject_name_mismatch"
    assert parse_result(_rec("Pat", "Quill", True), "Pat Quill")["decision"] == "never_upload_litigator"


def test_tracerfy_request_uses_full_dataset():
    req = build_request([{"person_key": "k", "first": "Pat", "last": "Quill", "address": "1 A St",
                          "city": "Tampa", "state": "FL", "zip": "33601"}])
    assert req["trace_type"] == "normal" and req["full_dataset"] == "true"


def test_tracerfy_lookup_flow_and_spend(tmp_path, monkeypatch):
    from pipeline.contacts import tracerfy
    cfg = {**CFG, "spend": {**CFG["spend"], "paid_calls_enabled": True}}
    monkeypatch.setenv("BIG34_ALLOW_SPEND", "yes")
    db.init(tmp_path / "t.db")
    with db.connect(tmp_path / "t.db") as con:
        db.upsert_person(con, person_key="PAT|QUILL|EY", full_name="Pat Quill", batch="t")
        person = {"first_name": "Pat", "last_name": "Quill", "age": "50", "dob": "1976-01", "litigator": False,
                  "mailing_address": {"street": "x"},
                  "phones": [{"number": "5550000003", "type": "Mobile", "dnc": False, "tcpa": True, "rank": 1},
                             {"number": "5550000004", "type": "Mobile", "dnc": False, "tcpa": False, "rank": 2}],
                  "emails": [{"email": "p" + DOMAIN, "rank": 1}]}
        row = {"person_key": "PAT|QUILL|EY", "full_name": "Pat Quill", "first": "Pat", "last": "Quill",
               "address": "1 A St", "city": "Tampa", "zip": "33601"}
        out = tracerfy.lookup(con, cfg, row, post=lambda p, b: {"credits_deducted": 5, "persons": [person]})
        assert out == {"decision": "ok", "credits": 5}
        c = con.execute("select * from contacts").fetchone()
        assert c["phone"] == "5550000004" and "1976" not in c["raw_scrubbed"] and "street" not in c["raw_scrubbed"]
        assert con.execute("select status, cost_usd from spend").fetchone()[:] == ("charged", 0.1)
        with pytest.raises(spend.SpendBlocked):
            tracerfy.lookup(con, cfg, row, post=lambda p, b: {})


def test_spend_failed_request_can_retry(tmp_path, monkeypatch):
    cfg = {**CFG, "spend": {**CFG["spend"], "paid_calls_enabled": True}}
    monkeypatch.setenv("BIG34_ALLOW_SPEND", "yes")
    db.init(tmp_path / "t.db")
    with db.connect(tmp_path / "t.db") as con:
        spend.reserve(con, cfg, provider="tracerfy", person_key="x", request_id="r1", est_cost=0.1)
        spend.settle(con, "r1", charged=False, cost_usd=0)
        spend.reserve(con, cfg, provider="tracerfy", person_key="x", request_id="r1", est_cost=0.1)
        spend.settle(con, "r1", charged=True)
        with pytest.raises(spend.SpendBlocked):
            spend.reserve(con, cfg, provider="tracerfy", person_key="x", request_id="r1", est_cost=0.1)


def test_ghl_email_only_sends_no_phone():
    rec = {"first_name": "Pat", "last_name": "Quill", "email": "p" + DOMAIN, "phone": "5550000001",
           "phone_type": "Mobile", "dnc_result": "clear", "firm": "EY"}
    steps = dict(plan_contact(rec, "Big4", use_phones=False))
    assert "phone" not in str(steps) and steps["set_dnd"] == {"sms": True, "calls": True}
    assert CFG["contact"]["use_phones"] is False
