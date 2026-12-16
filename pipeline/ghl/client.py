"""GoHighLevel writer (steps 5 and 6). Off until Javier approves.

Write order is fixed because the tag starts Javier's workflow:
  1 duplicate check, 2 create contact, 3 fill fields, 4 set DND,
  5 read back and verify, 6 add the tag LAST (separate add-tags call, since
  tags inside a create/update body replace all existing tags).
Duplicates (email, then phone, then full name + firm) go to review: never
create, overwrite or tag. Upsert is never used.

Every step is logged in the private database, so a crash resumes at the
next step for the same contact instead of creating a second one.
API: services.leadconnectorhq.com, Bearer private-integration token,
Version header from config. Check both at step 5 before the first write.
"""
from __future__ import annotations

import json
import os

FORBIDDEN_FIELDS = {"home_address", "address", "address1", "age", "dob", "date_of_birth", "relatives"}
# Javier, 2026-12-16: practice, tier and date_verified are not sent (kept in the private DB only).
ALLOWED_FIELDS = [
    "first_name", "last_name", "email", "additional_email", "phone", "phone_type", "firm", "title",
    "city", "state", "time_zone", "match_strength", "data_source", "dnc_result",
]
PHONE_FIELDS = {"phone", "phone_type", "dnc_result"}
NATIVE = {"first_name": "firstName", "last_name": "lastName", "email": "email", "phone": "phone",
          "city": "city", "state": "state", "time_zone": "timezone", "firm": "companyName", "data_source": "source"}
STEPS = ["dedupe_check", "create", "update_fields", "set_dnd", "read_back_verify", "add_tag"]

SCHEMA = """CREATE TABLE IF NOT EXISTS ghl_writes (
    person_key TEXT PRIMARY KEY REFERENCES people(person_key),
    contact_id TEXT, last_step TEXT, status TEXT NOT NULL, detail TEXT, updated_at TEXT NOT NULL)"""


class GHLWriteBlocked(RuntimeError):
    pass


class GHLVerifyFailed(RuntimeError):
    pass


def plan_contact(record: dict, tag: str, *, use_phones: bool = True) -> list[tuple[str, dict]]:
    """Return the ordered write plan without sending anything.

    With use_phones False no phone data is sent, and SMS and calls are both set to DND.
    """
    if not use_phones:
        record = {k: v for k, v in record.items() if k not in PHONE_FIELDS}
    bad = FORBIDDEN_FIELDS & {k.lower() for k in record}
    if bad:
        raise ValueError(f"forbidden fields for GHL: {sorted(bad)}")
    if record.get("never_upload"):
        raise GHLWriteBlocked("Record is marked never_upload (test list or litigator).")
    fields = {k: record[k] for k in ALLOWED_FIELDS if k in record}
    dnd = {"sms": True, "calls": (not use_phones) or record.get("dnc_result") == "on_list"}
    return [
        ("dedupe_check", {k: fields.get(k) for k in (("email", "phone") if use_phones else ("email",))}
                         | {"full_name_firm": f"{fields.get('first_name')} {fields.get('last_name')} / {fields.get('firm')}"}),
        ("create", {"first_name": fields.get("first_name"), "last_name": fields.get("last_name")}),
        ("update_fields", fields),
        ("set_dnd", dnd),
        ("read_back_verify", fields),
        ("add_tag", {"tag": tag}),
    ]


def resolve_custom_ids(http, location_id: str, field_keys: dict) -> dict:
    """Read-only: map our field names to this location's custom field IDs by fieldKey."""
    r = http("GET", f"/locations/{location_id}/customFields", params={"model": "contact"})
    by_key = {f.get("fieldKey"): f.get("id") for f in r.get("customFields", [])}
    missing = {k: v for k, v in field_keys.items() if v not in by_key}
    if missing:
        raise GHLWriteBlocked(f"Create these GHL custom fields first: {missing}")
    return {k: by_key[v] for k, v in field_keys.items()}


def writes_allowed(cfg: dict) -> None:
    if not cfg["ghl"]["writes_enabled"] or os.environ.get("BIG34_ALLOW_GHL") != "yes":
        raise GHLWriteBlocked("GHL writes are off. Javier must approve this step first.")


def _body(fields: dict, custom_ids: dict) -> dict:
    body = {NATIVE[k]: v for k, v in fields.items() if k in NATIVE}
    if fields.get("additional_email"):  # docs: send the primary email in the same request
        body["additionalEmails"] = [{"email": fields["additional_email"]}]
    custom = [{"id": custom_ids[k], "field_value": v} for k, v in fields.items()
              if k not in NATIVE and k in custom_ids]
    missing = [k for k in fields if k not in NATIVE and k not in custom_ids and k != "additional_email"]
    if missing:
        raise GHLWriteBlocked(f"No GHL custom field mapped for: {missing}")
    if custom:
        body["customFields"] = custom
    return body


class GHL:
    """Thin client. `http(method, path, params=None, body=None) -> dict` does the I/O."""

    def __init__(self, http, location_id: str, custom_ids: dict, strip_tags=(), strip_wait: float = 0):
        self.http, self.loc, self.custom_ids = http, location_id, custom_ids
        self.strip_tags, self.strip_wait = {t.lower() for t in strip_tags}, strip_wait

    def duplicates(self, fields: dict) -> list[str]:
        found = []
        for key, param in (("email", "email"), ("phone", "number")):
            if fields.get(key):
                r = self.http("GET", "/contacts/search/duplicate", params={"locationId": self.loc, param: fields[key]})
                if (r or {}).get("contact"):
                    found.append(key)
        name = f"{fields.get('first_name', '')} {fields.get('last_name', '')}".strip()
        r = self.http("POST", "/contacts/search", body={"locationId": self.loc, "pageLimit": 20, "query": name})
        for c in (r or {}).get("contacts", []):
            same_name = f"{c.get('firstName', '')} {c.get('lastName', '')}".strip().lower() == name.lower()
            if same_name and (c.get("companyName") or "").lower() == str(fields.get("firm", "")).lower():
                found.append("name+firm")
        return found

    def create(self, fields: dict) -> str:
        r = self.http("POST", "/contacts/", body={"locationId": self.loc, "firstName": fields["first_name"],
                                                  "lastName": fields["last_name"]})
        return r["contact"]["id"]

    def update(self, cid: str, fields: dict) -> None:
        self.http("PUT", f"/contacts/{cid}", body=_body(fields, self.custom_ids))

    def set_dnd(self, cid: str, dnd: dict) -> None:
        st = lambda on: {"status": "active" if on else "inactive", "message": "Big3/Big4 pilot rule"}
        self.http("PUT", f"/contacts/{cid}", body={"dndSettings": {"SMS": st(dnd["sms"]), "Call": st(dnd["calls"])}})

    def read_back(self, cid: str, fields: dict, dnd: dict) -> None:
        c = self.http("GET", f"/contacts/{cid}")["contact"]
        bad = [k for k, api in NATIVE.items() if k in fields and str(c.get(api) or "").lower() != str(fields[k]).lower()]
        if fields.get("additional_email"):
            extra = [(a.get("email") if isinstance(a, dict) else a) or "" for a in c.get("additionalEmails") or []]
            if fields["additional_email"].lower() not in [e.lower() for e in extra]:
                bad.append("additional_email")
        got = {cf.get("id"): cf.get("value") for cf in c.get("customFields", [])}
        bad += [k for k, v in fields.items() if k in self.custom_ids and str(got.get(self.custom_ids[k])) != str(v)]
        ds = c.get("dndSettings") or {}
        if dnd["sms"] and (ds.get("SMS") or {}).get("status") != "active":
            bad.append("dnd_sms")
        if dnd["calls"] and (ds.get("Call") or {}).get("status") != "active":
            bad.append("dnd_calls")
        if {t.lower() for t in c.get("tags") or []} - self.strip_tags:
            bad.append("has_tags_before_tagging")
        if bad:
            raise GHLVerifyFailed(f"read-back mismatch: {bad}")

    def add_tag(self, cid: str, tag: str) -> None:
        self.http("POST", f"/contacts/{cid}/tags", body={"tags": [tag]})

    def finish_tags(self, cid: str, tag: str, wait: bool = True) -> None:
        """Let the account's automations run first, strip their tags, THEN add ours.

        Their automation replaces the whole tag list shortly after a contact is
        created, so a tag added before it runs is lost (seen 2026-12-16).
        """
        import time
        if self.strip_wait and wait:
            time.sleep(self.strip_wait)
        if self.strip_tags:
            self.http("DELETE", f"/contacts/{cid}/tags", body={"tags": sorted(self.strip_tags)})
        self.add_tag(cid, tag)
        if self.strip_wait and wait:
            time.sleep(min(self.strip_wait, 15))
        tags = {t.lower() for t in self.http("GET", f"/contacts/{cid}")["contact"].get("tags") or []}
        if tag.lower() not in tags or tags & self.strip_tags:
            raise GHLVerifyFailed(f"tags after write: {sorted(tags)}")

def write_contact(con, cfg: dict, ghl: GHL, person_key: str, record: dict, tag: str, defer_tag: bool = False) -> str:
    """Run the plan for one person, resuming after the last finished step. Returns final status."""
    from pipeline import db
    writes_allowed(cfg)
    con.execute(SCHEMA)
    use_phones = cfg["contact"]["use_phones"]
    plan = dict(plan_contact(record, tag, use_phones=use_phones))
    fields = plan["update_fields"]
    row = con.execute("SELECT contact_id, last_step, status FROM ghl_writes WHERE person_key=?", (person_key,)).fetchone()
    cid, done = (row[0], row[1]) if row else (None, None)
    if row and row[2] in ("done", "review_duplicate", "review_verify", "review_interrupted", "review_tags"):
        return row[2]
    if done == "creating":
        # Crashed during create: a contact may exist without our record of it. A person checks.
        con.execute("UPDATE ghl_writes SET status='review_interrupted', updated_at=? WHERE person_key=?",
                    (db.now(), person_key))
        con.commit()
        return "review_interrupted"

    def mark(step, status="in_progress", detail=None):
        con.execute("INSERT OR REPLACE INTO ghl_writes VALUES (?,?,?,?,?,?)",
                    (person_key, cid, step, status, detail, db.now()))
        con.commit()

    start = STEPS.index(done) + 1 if done else 0
    for step in STEPS[start:]:
        if step == "dedupe_check":
            dup = ghl.duplicates(fields)
            if dup:
                mark(step, "review_duplicate", json.dumps(dup))
                return "review_duplicate"
        elif step == "create":
            mark("creating")  # if we crash mid-create, the next run re-checks duplicates first
            cid = ghl.create(fields)
        elif step == "update_fields":
            ghl.update(cid, fields)
        elif step == "set_dnd":
            ghl.set_dnd(cid, plan["set_dnd"])
        elif step == "read_back_verify":
            try:
                ghl.read_back(cid, fields, plan["set_dnd"])
            except GHLVerifyFailed as e:
                mark(step, "review_verify", str(e))
                return "review_verify"
        elif step == "add_tag":
            if defer_tag:  # caller tags in bulk after one wait for the account's automations
                return "pending_tag"
            try:
                ghl.finish_tags(cid, plan["add_tag"]["tag"])
            except GHLVerifyFailed as e:
                mark(step, "review_tags", str(e))
                return "review_tags"
        mark(step, "done" if step == "add_tag" else "in_progress")
    return "done"


def send(*_args, cfg: dict, **_kwargs):  # kept for older callers
    writes_allowed(cfg)
    raise NotImplementedError("Use write_contact().")
