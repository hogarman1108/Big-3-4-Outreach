"""Step 2 (memo section 4): match candidates to Florida NAL owner records.

Reads each downloaded county file once and checks every owner name against
all candidates. Writes the result to the private DB (table `addresses` and a
decision per person). Home addresses never leave the private DB.

Match levels (memo):
  strong - exactly one homestead owner record in the office's metro counties,
           and the middle name/initial agrees
  good   - exactly one homestead owner record in the metro counties, no conflict
  weak   - several possible owners, a common name, a homestead far from the
           office, or an owner record without a homestead exemption -> review
  none   - no individual owner record (renter, or held by an LLC/trust)
Never choose the "closest" record. Rows with a blank or redacted owner are skipped.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from pathlib import Path

from .. import db
from ..names import JOINT_SPLIT, NON_PERSON, SUFFIXES, Name, fold, parse_person, same_person_name

# Office city -> counties treated as "near the office".
METRO = {
    "miami": ["Dade", "Broward", "Palm Beach"], "coral gables": ["Dade", "Broward", "Palm Beach"],
    "brickell": ["Dade", "Broward", "Palm Beach"], "doral": ["Dade", "Broward", "Palm Beach"],
    "miami beach": ["Dade", "Broward", "Palm Beach"],
    "fort lauderdale": ["Broward", "Dade", "Palm Beach"], "ft. lauderdale": ["Broward", "Dade", "Palm Beach"],
    "boca raton": ["Palm Beach", "Broward"], "west palm beach": ["Palm Beach", "Broward"],
    "palm beach gardens": ["Palm Beach", "Broward"], "palm beach": ["Palm Beach", "Broward"],
    "tampa": ["Hillsborough", "Pinellas", "Pasco", "Manatee"], "st. petersburg": ["Pinellas", "Hillsborough", "Pasco"],
    "clearwater": ["Pinellas", "Hillsborough", "Pasco"],
    "orlando": ["Orange", "Seminole", "Osceola", "Lake"],
    "jacksonville": ["Duval", "Saint Johns", "Clay", "Nassau"],
    "tallahassee": ["Leon"], "naples": ["Collier", "Lee"], "fort myers": ["Lee", "Collier"],
    "sarasota": ["Sarasota", "Manatee"],
}

NICKNAMES = {
    "TOM": "THOMAS", "TOMMY": "THOMAS", "MIKE": "MICHAEL", "JEFF": "JEFFREY", "BILL": "WILLIAM", "WILL": "WILLIAM",
    "BOB": "ROBERT", "ROB": "ROBERT", "BOBBY": "ROBERT", "JIM": "JAMES", "JIMMY": "JAMES", "DAN": "DANIEL",
    "DAVE": "DAVID", "CHRIS": "CHRISTOPHER", "MATT": "MATTHEW", "JOE": "JOSEPH", "TONY": "ANTHONY",
    "STEVE": "STEVEN", "RICK": "RICHARD", "RICH": "RICHARD", "DICK": "RICHARD", "ED": "EDWARD", "TED": "EDWARD",
    "ANDY": "ANDREW", "DREW": "ANDREW", "NICK": "NICHOLAS", "SAM": "SAMUEL", "BEN": "BENJAMIN", "ALEX": "ALEXANDER",
    "KATE": "KATHERINE", "KATIE": "KATHERINE", "LIZ": "ELIZABETH", "BETH": "ELIZABETH", "JENNY": "JENNIFER",
    "JEN": "JENNIFER", "SUE": "SUSAN", "PATTY": "PATRICIA", "PAT": "PATRICK", "GREG": "GREGORY", "TIM": "TIMOTHY",
    "JON": "JONATHAN", "NATE": "NATHAN", "PETE": "PETER", "RON": "RONALD", "DON": "DONALD", "KEN": "KENNETH",
    "LARRY": "LAWRENCE", "JERRY": "GERALD", "FRANK": "FRANCIS", "NACHO": "IGNACIO", "PACO": "FRANCISCO",
    "PEPE": "JOSE", "LUCHO": "LUIS",
}


def canon_first(first: str) -> str:
    return NICKNAMES.get(first, first)


def owner_variants(owner_raw: str) -> list[Name]:
    """All plausible readings of a NAL owner field ('LAST [LAST2] FIRST M & ...')."""
    if not owner_raw or NON_PERSON.search(fold(owner_raw)) or re.search(r"(?i)confidential|redacted", owner_raw):
        return []
    out: list[Name] = []
    for chunk in JOINT_SPLIT.split(owner_raw.upper()):
        toks = [t for t in fold(chunk).replace("-", " ").split() if t not in SUFFIXES]
        if len(toks) < 2:
            continue
        for k in (1, 2):  # one or two surname words before the first name
            if len(toks) <= k:
                continue
            last, first, rest = toks[:k], toks[k], toks[k + 1:]
            out.append(Name(first=first, last_parts=last + [t for t in rest if len(t) > 1],
                            middles=[t for t in rest if len(t) == 1]))
    return out


def county_of(path: Path) -> str:
    return re.sub(r" \d+ Final NAL.*", "", path.name)


def scan(nal_dir: Path, candidates: dict[str, Name]) -> dict[str, list[dict]]:
    by_surname: dict[str, list[str]] = defaultdict(list)
    for key, n in candidates.items():
        for part in n.last_parts:
            by_surname[part].append(key)
    hits: dict[str, list[dict]] = defaultdict(list)
    for z in sorted(nal_dir.glob("*Final NAL 2026.zip")):
        county = county_of(z)
        zf = zipfile.ZipFile(z)
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        for row in csv.DictReader(io.TextIOWrapper(zf.open(name), encoding="latin-1")):
            owner = row.get("OWN_NAME") or ""
            words = set(fold(owner).replace("-", " ").split())
            keys = {k for w in words for k in by_surname.get(w, [])}
            if not keys:
                continue
            for key in keys:
                cand = candidates[key]
                c = Name(first=canon_first(cand.first), last_parts=cand.last_parts, middles=cand.middles)
                for v in owner_variants(owner):
                    v = Name(first=canon_first(v.first), last_parts=v.last_parts, middles=v.middles)
                    verdict = same_person_name(c, v)
                    if verdict == "no":
                        continue
                    hits[key].append({
                        "county": county, "parcel": row["PARCEL_ID"], "owner_raw": owner, "verdict": verdict,
                        "homestead": float(row.get("JV_HMSTD") or 0) > 0,
                        "addr1": row.get("PHY_ADDR1"), "city": row.get("PHY_CITY"), "zip": row.get("PHY_ZIPCD"),
                    })
                    break
    return hits


def grade(hits: list[dict], metro: list[str]) -> tuple[str, dict | None, str]:
    hits = [h for h in hits if h["verdict"] != "conflict"]
    if not hits:
        return "none", None, "No individual owner record matches (may rent, or hold through an LLC or trust)."
    owners = {h["owner_raw"] for h in hits}
    home = [h for h in hits if h["homestead"]]
    near = [h for h in home if h["county"] in metro]
    if len(owners) >= 4:
        return "weak", None, f"Common name: {len(owners)} different owner records match."
    if len({h["parcel"] for h in home}) > 1:
        return "weak", None, f"{len(home)} homestead records match; cannot tell which is the person."
    if not home:
        return "weak", None, "Owner record(s) found but none has a homestead exemption (may not be the primary home)."
    if not near:
        return "weak", home[0], f"Homestead found in {home[0]['county']} County, far from the office."
    h = near[0]
    if h["verdict"] == "name+middle":
        return "strong", h, "One homestead owner record near the office; middle initial agrees."
    return "good", h, "One homestead owner record near the office; no conflicting information."


ADDR_SCHEMA = """
CREATE TABLE IF NOT EXISTS addresses (
    person_key TEXT PRIMARY KEY REFERENCES people(person_key),
    level TEXT NOT NULL, county TEXT, parcel TEXT, owner_raw TEXT,
    addr1 TEXT, city TEXT, zip TEXT, reason TEXT, n_hits INTEGER, decided_at TEXT NOT NULL
);
"""


def run(data: Path) -> list[dict]:
    path = data / "pipeline.db"
    with db.connect(path) as con:
        con.executescript(ADDR_SCHEMA)
        rows = con.execute(
            """SELECT p.person_key, p.full_name, p.firm_found, p.office_city FROM people p
               WHERE p.batch='pilot-fl' AND (SELECT decision FROM decisions d WHERE d.person_key=p.person_key
                     AND d.stage='step3' ORDER BY id DESC LIMIT 1)='candidate'"""
        ).fetchall()
    cands = {r["person_key"]: parse_person(r["full_name"]) for r in rows}
    hits = scan(data / "nal", cands)
    results = []
    with db.connect(path) as con:
        for r in rows:
            city = (r["office_city"] or "").split(",")[0].strip().lower()
            metro = METRO.get(city, [])
            level, h, reason = grade(hits.get(r["person_key"], []), metro)
            if not metro:
                level, reason = "weak", f"Office city '{r['office_city']}' has no county mapping; review."
            con.execute(
                """INSERT INTO addresses (person_key, level, county, parcel, owner_raw, addr1, city, zip, reason, n_hits, decided_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(person_key) DO UPDATE SET level=excluded.level, county=excluded.county,
                   parcel=excluded.parcel, owner_raw=excluded.owner_raw, addr1=excluded.addr1, city=excluded.city,
                   zip=excluded.zip, reason=excluded.reason, n_hits=excluded.n_hits, decided_at=excluded.decided_at""",
                (r["person_key"], level, h and h["county"], h and h["parcel"], h and h["owner_raw"], h and h["addr1"],
                 h and h["city"], h and h["zip"], reason, len(hits.get(r["person_key"], [])), db.now()),
            )
            decision = {"strong": "pass", "good": "pass", "weak": "review", "none": "no_match"}[level]
            prev = db.latest_decision(con, r["person_key"], "address")
            if not prev or prev["reason"] != reason:
                db.add_decision(con, r["person_key"], stage="address", decision=decision, reason_code=level, reason=reason)
            results.append({"person_key": r["person_key"], "name": r["full_name"], "firm": r["firm_found"],
                            "office": r["office_city"], "level": level, "reason": reason,
                            "county": h and h["county"], "n_hits": len(hits.get(r["person_key"], []))})
    return results
