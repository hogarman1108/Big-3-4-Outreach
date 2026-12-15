"""Step 4 dry run: what would go to Tracerfy and GHL. Sends nothing."""
from __future__ import annotations

import json
from datetime import date

from pipeline.contacts import tracerfy
from pipeline.ghl.client import plan_contact

USD_PER_CREDIT = 0.02
CENTRAL_TZ_COUNTIES = {"Escambia", "Santa Rosa", "Okaloosa", "Walton", "Holmes", "Washington",
                       "Bay", "Jackson", "Calhoun", "Gulf"}
PENDING = "<from Tracerfy, copied unchanged>"


def _ready(con, stage_decision="pass"):
    return con.execute("""
        select p.person_key, p.full_name, p.firm_found, p.title_found, p.office_city,
               a.level, a.county, a.addr1, a.city, a.zip, d.decision as currency
        from people p join addresses a using(person_key)
        join decisions d on d.person_key = p.person_key and d.stage = 'currency'
        where a.level in ('strong','good') and p.never_upload = 0
          and d.id = (select max(id) from decisions where person_key = p.person_key and stage = 'currency')
        order by d.decision, p.firm_found, p.full_name""").fetchall()


def run(con, cfg) -> dict:
    rows = _ready(con)
    ready = [r for r in rows if r["currency"] == "pass"]
    review = [r for r in rows if r["currency"] != "pass"]
    tag_of = {f: t for t, fs in cfg["firms"].items() for f in fs}
    tr_rows, plans = [], []
    for r in ready:
        first, *_, last = r["full_name"].split()
        tr_rows.append({"person_key": r["person_key"], "first": first, "last": last, "address": r["addr1"],
                        "city": r["city"], "state": "FL", "zip": r["zip"]})
        title = r["title_found"] or ""
        rec = {"first_name": first, "last_name": last, "email": PENDING, "phone": PENDING, "phone_type": PENDING,
               "firm": r["firm_found"], "title": title,
               "practice": title.split(",", 1)[1].strip() if "," in title else "",
               "city": r["office_city"], "state": "FL",
               "time_zone": "America/Chicago" if r["county"] in CENTRAL_TZ_COUNTIES else "America/New_York",
               "tier": "<A or B after verification>", "match_strength": r["level"],
               "data_source": "FL DOR NAL 2026F + Tracerfy", "date_verified": date.today().isoformat(),
               "dnc_result": PENDING}
        steps = plan_contact(rec, tag_of[r["firm_found"]])
        steps = [(n, {"sms": True, "calls": "<true if the phone is on Do Not Call>"}) if n == "set_dnd" else (n, a)
                 for n, a in steps]
        plans.append({"person_key": r["person_key"], "tag": tag_of[r["firm_found"]], "steps": steps})
    req = tracerfy.build_request(tr_rows) if tr_rows else None
    credits = tracerfy.max_cost_credits(len(tr_rows))
    credits_all = tracerfy.max_cost_credits(len(rows))
    return {"ready": ready, "review": review, "tracerfy_request": req, "plans": plans,
            "max_credits": credits, "max_usd": credits * USD_PER_CREDIT,
            "max_credits_incl_review": credits_all, "max_usd_incl_review": credits_all * USD_PER_CREDIT}


def report_private(res) -> str:
    out = ["# Step 4 dry run (PRIVATE: names and addresses, do not commit)\n",
           "Nothing was sent to Tracerfy or GoHighLevel.\n",
           f"Ready for Tracerfy: {len(res['ready'])}. Address matched but no dated second source: {len(res['review'])}.\n",
           f"Max Tracerfy cost for the ready group: {res['max_credits']} credits = ${res['max_usd']:.2f}. "
           f"Including the review group: {res['max_credits_incl_review']} credits = ${res['max_usd_incl_review']:.2f}.\n",
           "## Ready\n", "| Name | Firm | Title | Match | Home county |", "|---|---|---|---|---|"]
    out += [f"| {r['full_name']} | {r['firm_found']} | {(r['title_found'] or '').replace('|', '/')} | {r['level']} | {r['county']} |"
            for r in res["ready"]]
    out += ["\n## Review (needs a dated source within 12 months)\n", "| Name | Firm | Match | Home county |", "|---|---|---|---|"]
    out += [f"| {r['full_name']} | {r['firm_found']} | {r['level']} | {r['county']} |" for r in res["review"]]
    out += ["\n## Tracerfy request that would be sent (POST /v1/api/trace/)\n", "```json",
            json.dumps(res["tracerfy_request"], indent=1), "```",
            "\n## GoHighLevel write plan per contact (dry run)\n"]
    for p in res["plans"]:
        out.append(f"### {p['person_key']} → tag `{p['tag']}`\n")
        out += [f"{i}. `{step}` {json.dumps(args)}" for i, (step, args) in enumerate(p["steps"], 1)]
        out.append("")
    return "\n".join(out)


def report_counts(res) -> str:
    by = {}
    for r in res["ready"]:
        by.setdefault(r["firm_found"], [0, 0])[0] += 1
    for r in res["review"]:
        by.setdefault(r["firm_found"], [0, 0])[1] += 1
    lines = ["| Firm | Ready for Tracerfy | Review (no dated source) |", "|---|---|---|"]
    lines += [f"| {f} | {a} | {b} |" for f, (a, b) in sorted(by.items())]
    lines.append(f"| **Total** | **{len(res['ready'])}** | **{len(res['review'])}** |")
    return "\n".join(lines)
