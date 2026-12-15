"""Step 7 and the progress sheet: counts only, never names or contact data."""
from __future__ import annotations

import csv
from collections import Counter

from pipeline import spend
from pipeline.batch import eligible
from pipeline.ghl.client import SCHEMA

OUTCOMES = ["no_reply", "replied", "meeting_booked", "not_interested", "bounced", "wrong_person", "asked_to_stop"]
OUT_SCHEMA = """CREATE TABLE IF NOT EXISTS outcomes (
    ref TEXT PRIMARY KEY, person_key TEXT REFERENCES people(person_key), outcome TEXT NOT NULL, noted_at TEXT)"""


def _ref(person_key: str) -> str:
    import hashlib
    return hashlib.sha256(person_key.encode()).hexdigest()[:8]


def outcomes_template(con, path) -> int:
    """A sheet for Javier: one row per added contact, by firm and an opaque ref (no names)."""
    con.execute(SCHEMA)
    rows = con.execute("select g.person_key, p.firm_found from ghl_writes g join people p using(person_key) "
                       "where g.status='done' order by p.firm_found").fetchall()
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ref", "firm", "outcome (" + " / ".join(OUTCOMES) + ")", "date"])
        w.writerows([(_ref(k), firm, "", "") for k, firm in rows])
    return len(rows)


def import_outcomes(con, path) -> int:
    con.execute(SCHEMA)
    con.execute(OUT_SCHEMA)
    keys = {_ref(k): k for (k,) in con.execute("select person_key from ghl_writes where status='done'")}
    n = 0
    with open(path, newline="") as f:
        for row in csv.reader(f):
            if not row or row[0] == "ref" or len(row) < 3 or not row[2].strip():
                continue
            ref, outcome = row[0].strip(), row[2].strip().lower()
            if ref not in keys or outcome not in OUTCOMES:
                raise ValueError(f"bad row: ref {ref!r} outcome {outcome!r}")
            con.execute("insert or replace into outcomes values (?,?,?,?)", (ref, keys[ref], outcome, row[3] if len(row) > 3 else ""))
            n += 1
    con.commit()
    return n


def counts(con, cfg) -> dict:
    con.execute(SCHEMA)
    con.execute(OUT_SCHEMA)
    q = lambda sql: Counter({k: v for k, v in con.execute(sql)})
    rows = eligible(con, cfg)
    return {
        "researched": con.execute("select count(*) from people where batch='pilot-fl'").fetchone()[0],
        "step3": q("""select decision, count(*) from decisions d where stage='step3'
                      and id=(select max(id) from decisions where person_key=d.person_key and stage='step3') group by 1"""),
        "address": q("select level, count(*) from addresses group by 1"),
        "tracerfy": q("select decision, count(*) from contacts group by 1"),
        "tier": Counter(r["tier"] for r in rows),
        "tier_reason": Counter(r["tier_reason"] for r in rows),
        "ghl": q("select status, count(*) from ghl_writes group by 1"),
        "ghl_by_firm": q("select p.firm_found, count(*) from ghl_writes g join people p using(person_key) "
                         "where g.status='done' group by 1"),
        "outcomes": q("select outcome, count(*) from outcomes group by 1"),
        "spend_week_usd": round(spend.week_spend(con), 2),
        "spend_total_usd": round(con.execute("select ifnull(sum(cost_usd),0) from spend where status='charged'").fetchone()[0], 2),
    }


def to_markdown(c: dict) -> str:
    lines = ["| Measure | Value |", "|---|---|", f"| People researched | {c['researched']} |"]
    for key, label in (("step3", "Candidate list"), ("address", "Home address match"), ("tracerfy", "Tracerfy result"),
                       ("tier", "Tier"), ("tier_reason", "Tier reason"), ("ghl", "GoHighLevel status"),
                       ("ghl_by_firm", "Added, by firm"), ("outcomes", "Outcome")):
        for k, v in sorted(c[key].items()):
            lines.append(f"| {label}: {k} | {v} |")
    lines += [f"| Spend, last 7 days | ${c['spend_week_usd']:.2f} |", f"| Spend, total | ${c['spend_total_usd']:.2f} |"]
    return "\n".join(lines)
