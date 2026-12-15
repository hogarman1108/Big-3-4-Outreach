"""Tests use made-up names only."""
from datetime import date

import pytest

from pipeline import db, spend
from pipeline.config import load_config
from pipeline.contacts.tracerfy import scrub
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
