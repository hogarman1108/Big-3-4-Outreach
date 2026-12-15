"""GoHighLevel writer (Step 5). Dry run only until Javier approves.

Write order is fixed because the tag starts Javier's workflow:
  1 create contact, 2 fill fields, 3 set DND (SMS always; calls if on DNC),
  4 read back and verify, 5 add the tag LAST.
Duplicates (email, then phone, then full name + firm) go to review: never
create, overwrite or tag.
"""
from __future__ import annotations

FORBIDDEN_FIELDS = {"home_address", "address", "address1", "age", "dob", "date_of_birth", "relatives"}
ALLOWED_FIELDS = [
    "first_name", "last_name", "email", "phone", "phone_type", "firm", "title", "practice",
    "city", "state", "time_zone", "tier", "match_strength", "data_source", "date_verified", "dnc_result",
]


class GHLWriteBlocked(RuntimeError):
    pass


PHONE_FIELDS = {"phone", "phone_type", "dnc_result"}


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


def send(*_args, cfg: dict, **_kwargs):
    if not cfg["ghl"]["writes_enabled"]:
        raise GHLWriteBlocked("GHL writes are off. Dry run only until step 5 is approved.")
    raise NotImplementedError("GHL API calls are built at step 5.")
