"""Steps 5 and 6: pick who can be added, respecting the caps, and write them."""
from __future__ import annotations

from datetime import date

from pipeline.dryrun import CENTRAL_TZ_COUNTIES
from pipeline.ghl.client import SCHEMA, write_contact
from pipeline.tiers import tier_for


def eligible(con, cfg) -> list[dict]:
    con.execute(SCHEMA)
    rows = con.execute("""
        select p.person_key, p.full_name, p.firm_found, p.title_found, p.office_city, p.never_upload,
               a.level, a.county, c.decision, c.emails,
               (select status from ghl_writes g where g.person_key = p.person_key) as ghl_status
        from people p join addresses a using(person_key) join contacts c using(person_key)
        order by a.level = 'strong' desc, p.firm_found, p.full_name""").fetchall()
    out = []
    for r in rows:
        tier, email, reason = tier_for(dict(r), bool(r["never_upload"]), cfg)
        work = con.execute("select value from evidence where person_key=? and claim='work_email' "
                           "order by id desc limit 1", (r["person_key"],)).fetchone()
        out.append({**dict(r), "tier": tier, "email": email, "tier_reason": reason,
                    "work_email": work[0] if work else None})
    return out


def select(con, cfg, limit: int) -> list[dict]:
    rows = eligible(con, cfg)
    done = [r for r in rows if r["ghl_status"] == "done"]
    room = cfg["pilot"]["target_added"] - len(done)
    per_firm: dict[str, int] = {}
    for r in done:
        per_firm[r["firm_found"]] = per_firm.get(r["firm_found"], 0) + 1
    picked = []
    for r in rows:
        if len(picked) >= min(limit, room):
            break
        if r["tier"] != "B" or r["ghl_status"] is not None:
            continue
        if per_firm.get(r["firm_found"], 0) >= cfg["pilot"]["max_per_firm"]:
            continue
        per_firm[r["firm_found"]] = per_firm.get(r["firm_found"], 0) + 1
        picked.append(r)
    return picked


def to_record(r: dict, today: date) -> dict:
    title = r["title_found"] or ""
    first, *_, last = r["full_name"].split()
    # Javier, 2026-12-16: a work email published on the firm bio goes first; the
    # top Tracerfy email is kept as a second address. Both copied verbatim.
    work = r.get("work_email")
    primary, extra = (work, r["email"]) if work else (r["email"], None)
    if extra and extra.lower() == primary.lower():
        extra = None
    rec = {"additional_email": extra} if extra else {}
    return rec | {"first_name": first, "last_name": last, "email": primary, "firm": r["firm_found"], "title": title,
            "practice": title.split(",", 1)[1].strip() if "," in title else "",
            "city": r["office_city"], "state": "FL", "time_zone": "America/Chicago" if r["county"] in CENTRAL_TZ_COUNTIES else "America/New_York",
            "tier": r["tier"], "match_strength": r["level"], "data_source": "FL DOR NAL + Tracerfy" + (" (email unverified)" if r["tier_reason"] == "email_unverified_allowed" else ""),
            "date_verified": today.isoformat()}


def run(con, cfg, ghl, limit: int, today: date | None = None) -> dict:
    tag_of = {f: cfg["ghl"]["tags"][t] for t, fs in cfg["firms"].items() for f in fs}
    results = {}
    for r in select(con, cfg, limit):
        results[r["person_key"]] = write_contact(con, cfg, ghl, r["person_key"], to_record(r, today or date.today()),
                                                 tag_of[r["firm_found"]])
    return results
