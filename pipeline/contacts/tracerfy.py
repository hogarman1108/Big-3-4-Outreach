"""Tracerfy batch trace. Request building and result parsing only.

The paid call (submit) is not wired up until Javier approves spend.

Checked against Tracerfy's OpenAPI spec (api_version 2026-03-21):
- POST /v1/api/trace/ (multipart form, Bearer auth), async: returns queue_id.
- GET /v1/api/queue/{id} returns one record per matched input row.
- trace_type "normal" = 1 credit per hit; misses are free.
- full_dataset=true = 5 credits per hit in total (0 on a miss). It is the only
  mode that returns the litigator flag and per-phone DNC, which the memo
  requires, so the pilot uses normal + full_dataset.
- Limit: 10 batch submissions per 5 minutes.

Rules kept here:
- Go through spend.reserve() before every call.
- Accept a result only if the returned name matches the candidate.
- Prefer the highest-ranked mobile.
- Keep Do Not Call and litigator flags; litigators are never uploaded.
- Drop date of birth, age and relatives before storing.
- Values are copied from the provider response unchanged. No model may
  guess, complete, correct or retype an email or phone number.
"""
from __future__ import annotations

import json

from pipeline.names import parse_person, same_person_name

API_BASE = "https://tracerfy.com"
TRACE_PATH = "/v1/api/trace/"
QUEUE_PATH = "/v1/api/queue/{id}"
CREDITS_PER_HIT = 5  # normal + full_dataset
LOOKUP_PATH = "/v1/api/trace/lookup/"
USD_PER_CREDIT = 0.02
USER_AGENT = "big34-pipeline/1.0"  # Tracerfy's firewall blocks the default Python agent
DROP_FIELDS = {"dob", "date_of_birth", "age", "relatives", "associates", "deceased", "mailing_address"}


def scrub(record: dict) -> dict:
    """Remove fields we must never keep (top level and inside full_dataset)."""
    out = {k: v for k, v in record.items() if k.lower() not in DROP_FIELDS}
    if isinstance(out.get("full_dataset"), dict):
        out["full_dataset"] = scrub(out["full_dataset"])
    return out


def build_request(rows: list[dict]) -> dict:
    """Form fields for one batch. rows: person_key, first, last, address, city, state, zip."""
    data = [{"ref": r["person_key"], "first_name": r["first"], "last_name": r["last"],
             "address": r["address"], "city": r["city"], "state": r["state"], "zip": r["zip"]} for r in rows]
    return {
        "json_data": json.dumps(data),
        "address_column": "address", "city_column": "city", "state_column": "state",
        "zip_column": "zip", "first_name_column": "first_name", "last_name_column": "last_name",
        "trace_type": "normal", "full_dataset": "true",
    }


def max_cost_credits(n_rows: int) -> int:
    return n_rows * CREDITS_PER_HIT


def parse_result(rec: dict, candidate_name: str) -> dict:
    """Turn one queue record into a contact decision. Copies values verbatim."""
    rec = scrub(rec)
    fd = rec.get("full_dataset") or {}
    returned = f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip()
    match = same_person_name(parse_person(candidate_name), parse_person(returned)) if returned else "no"
    out = {"returned_name": returned, "name_match": match, "litigator": bool(fd.get("litigator")),
           "phone": None, "phone_type": None, "phone_dnc": None, "emails": []}
    if match in ("no", "conflict"):
        out["decision"] = "reject_name_mismatch"
        return out
    all_phones = fd.get("phones") or []
    if any(p.get("tcpa") for p in all_phones):
        out["tcpa_phone_flag"] = True
    phones = sorted([p for p in all_phones if not p.get("tcpa")], key=lambda p: p.get("rank") or 99)
    mobiles = [p for p in phones if (p.get("type") or "").lower() in ("mobile", "wireless")]
    best = (mobiles or phones or [None])[0]
    if best:
        out.update(phone=best.get("number"), phone_type=best.get("type"), phone_dnc=bool(best.get("dnc")))
    emails = sorted(fd.get("emails") or [], key=lambda e: e.get("rank") or 99)
    out["emails"] = [e["email"] for e in emails if e.get("email")]
    out["decision"] = "never_upload_litigator" if out["litigator"] else "ok"
    return out


def parse_lookup_person(rec: dict, candidate_name: str) -> dict:
    """One person from the instant lookup (phones/emails at top level)."""
    rec = scrub(rec)
    return parse_result({"first_name": rec.get("first_name", ""), "last_name": rec.get("last_name", ""),
                         "full_dataset": rec}, candidate_name)


def choose(persons: list[dict], candidate_name: str) -> dict:
    """Pick the matching person. Zero or several matches never guess."""
    parsed = [parse_lookup_person(p, candidate_name) for p in persons]
    hits = [p for p in parsed if p["decision"] != "reject_name_mismatch"]
    if not hits:
        return {"decision": "no_name_match", "returned": [p["returned_name"] for p in parsed]}
    if len(hits) > 1:
        return {"decision": "review_several_matches", "returned": [p["returned_name"] for p in hits]}
    return hits[0]


SCHEMA = """CREATE TABLE IF NOT EXISTS contacts (
    person_key TEXT PRIMARY KEY REFERENCES people(person_key),
    decision TEXT NOT NULL, returned_name TEXT, name_match TEXT, litigator INTEGER,
    phone TEXT, phone_type TEXT, phone_dnc INTEGER, emails TEXT,
    credits INTEGER, provider_request_id TEXT, raw_scrubbed TEXT, created_at TEXT NOT NULL)"""


def lookup(con, cfg, row: dict, *, post) -> dict:
    """Paid call for one person. `post(path, body) -> dict` does the HTTP.

    row: person_key, full_name, first, last, address, city, zip.
    """
    from pipeline import db, spend
    con.execute(SCHEMA)
    rid = f"tracerfy-lookup-{row['person_key']}"
    spend.reserve(con, cfg, provider="tracerfy", person_key=row["person_key"], request_id=rid,
                  est_cost=CREDITS_PER_HIT * USD_PER_CREDIT)
    body = {"address": row["address"], "city": row["city"], "state": "FL", "zip": row["zip"],
            "find_owner": False, "first_name": row["first"], "last_name": row["last"]}
    try:
        resp = post(LOOKUP_PATH, body)
    except Exception:
        spend.settle(con, rid, charged=False, cost_usd=0)
        raise
    credits = int(resp.get("credits_deducted") or 0)
    spend.settle(con, rid, charged=credits > 0, cost_usd=credits * USD_PER_CREDIT)
    persons = resp.get("persons") or []
    res = choose(persons, row["full_name"]) if persons else {"decision": "miss"}
    con.execute("INSERT OR REPLACE INTO contacts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        row["person_key"], res["decision"], res.get("returned_name"), res.get("name_match"),
        int(bool(res.get("litigator"))), res.get("phone"), res.get("phone_type"),
        None if res.get("phone_dnc") is None else int(res["phone_dnc"]), json.dumps(res.get("emails", [])),
        credits, (resp.get("meta") or {}).get("request_id"), json.dumps([scrub(p) for p in persons]), db.now()))
    if res["decision"] == "never_upload_litigator":
        con.execute("UPDATE people SET never_upload=1 WHERE person_key=?", (row["person_key"],))
    con.commit()
    return {"decision": res["decision"], "credits": credits}
