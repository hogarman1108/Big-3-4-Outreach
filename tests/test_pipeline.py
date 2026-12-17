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


class FakeGHL:
    """In-memory stand-in for the GHL API. Records the order of calls."""

    def __init__(self, existing_email=None, crash_on=None, drop_field=None, auto_tags=()):
        self.calls, self.contacts, self.existing_email = [], {}, existing_email
        self.auto_tags = list(auto_tags)
        self.crash_on, self.drop_field = crash_on, drop_field

    def __call__(self, method, path, params=None, body=None):
        self.calls.append((method, path))
        if self.crash_on and path.endswith(self.crash_on) and method == "POST":
            raise ConnectionError("network died")
        if path == "/contacts/search/duplicate":
            return {"contact": {"id": "x"}} if params.get("email") == self.existing_email else {"contact": None}
        if path == "/contacts/search":
            return {"contacts": []}
        if path == "/contacts/" and method == "POST":
            cid = f"c{len(self.contacts) + 1}"
            self.contacts[cid] = {"firstName": body["firstName"], "lastName": body["lastName"], "customFields": [], "tags": []}
            return {"contact": {"id": cid}}
        cid = path.split("/")[2]
        c = self.contacts[cid]
        if method == "PUT":
            for k, v in body.items():
                if k == "customFields":
                    c["customFields"] = [{"id": f["id"], "value": f["field_value"]} for f in v if f["id"] != self.drop_field]
                else:
                    c[k] = v
            return {"contact": c}
        if method == "GET":
            return {"contact": c}
        if path.endswith("/tags") and method == "DELETE":
            drop = {t.lower() for t in body["tags"]}
            c["tags"] = [t for t in c["tags"] if t.lower() not in drop]
            return {"tags": c["tags"]}
        if path.endswith("/tags"):
            c["tags"] += [t.lower() for t in body["tags"]] + self.auto_tags  # GHL lowercases; automations add more
            return {"tags": c["tags"]}


GHL_IDS = {k: f"cf_{k}" for k in ("title", "match_strength")}


def _ghl_setup(tmp_path, monkeypatch, n=1, firm="EY"):
    from pipeline.ghl.client import GHL
    cfg = {**CFG, "ghl": {**CFG["ghl"], "writes_enabled": True}, "verify": {"provider": "test"}}
    monkeypatch.setenv("BIG34_ALLOW_GHL", "yes")
    monkeypatch.setattr("pipeline.tiers.verify", lambda emails, cfg: {e: "valid" for e in emails})
    db.init(tmp_path / "t.db")
    import sqlite3
    con = sqlite3.connect(tmp_path / "t.db")
    con.row_factory = sqlite3.Row
    from pipeline.contacts.tracerfy import SCHEMA as CSCHEMA
    con.execute(CSCHEMA)
    con.execute("create table if not exists addresses (person_key text primary key, level text not null, county text, "
                "parcel text, owner_raw text, addr1 text, city text, zip text, reason text, n_hits integer, decided_at text not null)")
    for i in range(n):
        k = f"PAT{i}|QUILL|{firm}"
        db.upsert_person(con, person_key=k, full_name=f"Pat{i} Quill", batch="pilot-fl", firm_found=firm,
                         title_found="Partner, Tax", office_city="Tampa")
        con.execute("insert into addresses values (?,?,?,?,?,?,?,?,?,?,?)", (k, "good", "Hillsborough", "", "", "", "", "", "", 1, "t"))
        con.execute("insert into contacts (person_key, decision, emails, created_at) values (?,?,?,?)",
                    (k, "ok", json.dumps([f"p{i}" + DOMAIN]), "t"))
    con.commit()
    return cfg, con, GHL


import json  # noqa: E402


def test_ghl_writes_in_order_tag_last_no_phone(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    fake = FakeGHL()
    assert batch.run(con, cfg, GHL(fake, "loc", GHL_IDS), 5) == {"PAT0|QUILL|EY": "done"}
    order = [p for m, p in fake.calls if m != "GET" and not p.startswith("/contacts/search")]
    assert order[0] == "/contacts/" and order[-1].endswith("/tags")
    c = fake.contacts["c1"]
    assert c["tags"] == ["big4"] and c["dndSettings"]["SMS"]["status"] == "active"
    assert c["dndSettings"]["Call"]["status"] == "active" and "phone" not in c
    assert batch.run(con, cfg, GHL(fake, "loc", GHL_IDS), 5) == {}  # rerun adds nobody twice


def test_ghl_duplicate_goes_to_review(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    fake = FakeGHL(existing_email="p0" + DOMAIN)
    assert batch.run(con, cfg, GHL(fake, "loc", GHL_IDS), 5) == {"PAT0|QUILL|EY": "review_duplicate"}
    assert fake.contacts == {}


def test_ghl_readback_mismatch_blocks_tag(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    fake = FakeGHL(drop_field="cf_match_strength")
    assert batch.run(con, cfg, GHL(fake, "loc", GHL_IDS), 5) == {"PAT0|QUILL|EY": "review_verify"}
    assert fake.contacts["c1"]["tags"] == []


def test_ghl_crash_before_tag_resumes_without_duplicate(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    fake = FakeGHL(crash_on="/tags")
    with pytest.raises(ConnectionError):
        batch.run(con, cfg, GHL(fake, "loc", GHL_IDS), 5)
    fake.crash_on = None
    from pipeline.ghl.client import write_contact
    rec = batch.to_record({**batch.eligible(con, cfg)[0]}, TODAY)
    assert write_contact(con, cfg, GHL(fake, "loc", GHL_IDS), "PAT0|QUILL|EY", rec, "Big4") == "done"
    assert len(fake.contacts) == 1 and fake.contacts["c1"]["tags"] == ["big4"]


def test_batch_caps_per_firm_and_holds_unverified(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch, n=9)
    assert len(batch.select(con, cfg, 50)) == 7
    monkeypatch.setattr("pipeline.tiers.verify", lambda emails, cfg: {e: "unverified" for e in emails})
    assert batch.select(con, cfg, 50) == []


def test_ghl_blocked_by_default(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    monkeypatch.delenv("BIG34_ALLOW_GHL")
    with pytest.raises(GHLWriteBlocked):
        batch.run(con, cfg, GHL(FakeGHL(), "loc", GHL_IDS), 5)


def test_resolve_custom_ids_names_missing_fields():
    from pipeline.ghl.client import resolve_custom_ids
    http = lambda m, p, params=None, body=None: {"customFields": [{"fieldKey": "contact.title", "id": "a1"}]}
    assert resolve_custom_ids(http, "loc", {"title": "contact.title"}) == {"title": "a1"}
    with pytest.raises(GHLWriteBlocked, match="contact.practice"):
        resolve_custom_ids(http, "loc", {"title": "contact.title", "practice": "contact.practice"})


def test_unverified_allowed_uses_top_email_and_marks_source(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    cfg = {**cfg, "verify": {"provider": "none", "allow_unverified": True}}
    monkeypatch.setattr("pipeline.tiers.verify", lambda emails, cfg: {e: "unverified" for e in emails})
    con.execute("update contacts set emails=?", (json.dumps(["top" + DOMAIN, "second" + DOMAIN]),))
    (r,) = batch.select(con, cfg, 5)
    assert r["email"] == "top" + DOMAIN
    assert batch.to_record(r, TODAY)["data_source"].endswith("(email unverified)")
    cfg = {**cfg, "verify": {"provider": "none", "allow_unverified": False}}
    assert batch.select(con, cfg, 5) == []


def test_bio_work_email_first_tracerfy_second(tmp_path, monkeypatch):
    from pipeline import batch
    cfg, con, GHL = _ghl_setup(tmp_path, monkeypatch)
    db.add_evidence(con, "PAT0|QUILL|EY", claim="work_email", value="pat.work" + DOMAIN, source_url="u",
                    source_kind="firm_bio", strength="primary")
    con.commit()
    fake = FakeGHL()
    assert batch.run(con, cfg, GHL(fake, "loc", GHL_IDS), 5) == {"PAT0|QUILL|EY": "done"}
    c = fake.contacts["c1"]
    assert c["email"] == "pat.work" + DOMAIN and c["additionalEmails"] == [{"email": "p0" + DOMAIN}]


def _bio(name, title, email=None, country="United States", region="Texas", city="Dallas"):
    ld = json.dumps({"@type": "Person", "name": name, "jobTitle": title,
                     "address": {"addressLocality": city, "addressRegion": region, "addressCountry": country}})
    mail = f'<a href="mailto:{email}">Email</a>' if email else ""
    return f'<script type="application/ld+json">{ld}</script>{mail}'


def test_daily_adds_partners_with_bio_email_and_skips_seen(tmp_path, monkeypatch):
    from pipeline import daily
    from pipeline.ghl.client import GHL
    cfg = {**CFG, "ghl": {**CFG["ghl"], "writes_enabled": True}}
    monkeypatch.setenv("BIG34_ALLOW_GHL", "yes")
    dom = "@" + "deloitte.com"
    pages = {"u1": _bio("Pat Quill", "Partner | Audit", "pquill" + dom),
             "u2": _bio("Sam Reed", "Senior Manager", "sreed" + dom),
             "u3": _bio("Lee Moss", "Principal | Consulting"),
             "u4": _bio("Ana Ruiz", "Partner", "aruiz" + dom, country="Canada"),
             "u5": _bio("Kim Park", "Managing Director and Partner", "kpark" + dom, region="California")}
    fake = FakeGHL()
    ledger = tmp_path / "seen.txt"
    run = lambda **kw: daily.run(cfg, GHL(fake, "loc", GHL_IDS), ledger, urls=list(pages), fetch=pages.get,
                                 delay=0, today=TODAY, **kw)
    c = run(max_add=50, max_fetch=100, live=True)
    assert c["added"] == 2 and c["below_bar"] == 1 and c["no_email"] == 1 and c["non_us"] == 1
    emails = sorted(x["email"] for x in fake.contacts.values())
    assert emails == ["kpark" + dom, "pquill" + dom]
    assert {x["timezone"] for x in fake.contacts.values()} == {"America/Chicago", "America/Los_Angeles"}
    text = ledger.read_text()
    assert "Quill" not in text and "deloitte" not in text and "u1" not in text
    assert run(max_add=50, max_fetch=100, live=True)["fetched"] == 0  # nothing re-read next day
    assert len(fake.contacts) == 2


def test_daily_dry_run_writes_nothing_and_respects_cap(tmp_path):
    from pipeline import daily
    dom = "@" + "deloitte.com"
    pages = {f"u{i}": _bio(f"Pat{i} Quill", "Partner", f"p{i}" + dom) for i in range(5)}
    ledger = tmp_path / "seen.txt"
    c = daily.run(CFG, None, ledger, urls=list(pages), fetch=pages.get, delay=0, today=TODAY,
                  max_add=50, max_fetch=3, live=False)
    assert c["would_add"] == 3 and not ledger.exists()


class ReplacingAutomationGHL(FakeGHL):
    """Like the real account: an automation REPLACES the tag list after create, on the next read."""

    def __call__(self, method, path, params=None, body=None):
        out = super().__call__(method, path, params, body)
        if method == "POST" and path == "/contacts/":
            self.pending = out["contact"]["id"]
        if method == "GET" and getattr(self, "pending", None) and path.endswith(self.pending):
            self.contacts[self.pending]["tags"] = ["new lead", "dnd"]
            self.pending = None
        return out


def test_tag_survives_replacing_automation_and_failures_count_toward_cap(tmp_path, monkeypatch):
    from pipeline import daily
    from pipeline.ghl.client import GHL
    cfg = {**CFG, "ghl": {**CFG["ghl"], "writes_enabled": True}}
    monkeypatch.setenv("BIG34_ALLOW_GHL", "yes")
    dom = "@" + "deloitte.com"
    pages = {f"u{i}": _bio(f"Pat{i} Quill", "Partner", f"p{i}" + dom) for i in range(5)}
    fake = ReplacingAutomationGHL()
    c = daily.run(cfg, GHL(fake, "loc", GHL_IDS, strip_tags=["new lead", "dnd"]), tmp_path / "s.txt",
                  urls=list(pages), fetch=pages.get, delay=0, today=TODAY, max_add=2, max_fetch=50, live=True)
    assert c["added"] == 2 and len(fake.contacts) == 2
    assert all(x["tags"] == ["big4"] for x in fake.contacts.values())
    broken = FakeGHL(drop_field="cf_title")  # every contact fails read-back
    c = daily.run(cfg, GHL(broken, "loc", GHL_IDS), tmp_path / "s2.txt", urls=list(pages), fetch=pages.get,
                  delay=0, today=TODAY, max_add=2, max_fetch=50, live=True)
    assert len(broken.contacts) == 2  # stops at the cap even when writes fail


def test_daily_window_rotates_through_all_bios(tmp_path):
    from datetime import date, timedelta
    from pipeline import daily
    cfg = load_config()
    cfg = {**cfg, "daily": {**cfg["daily"], "window": 4}}
    urls = [f"https://example.test/p{i}" for i in range(10)]
    seen = []
    for d in range(3):
        got = []
        daily.run(cfg, None, tmp_path / f"l{d}.txt", max_add=50, max_fetch=50, live=False,
                  today=daily.WINDOW_EPOCH + timedelta(days=d), urls=urls, delay=0,
                  fetch=lambda u, got=got: got.append(u))
        assert len(got) <= 4
        seen += got
    assert sorted(seen) == sorted(urls)
