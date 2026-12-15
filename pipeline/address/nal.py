"""Florida DOR statewide assessment roll (NAL) matcher (Step 2).

Downloads one county file at a time into BIG34_DATA_DIR (free, public).
Field names must be checked against the current NAL user guide before the
matcher is trusted; FIELD_MAP below is the expected mapping and the loader
stops if a field is missing.

Match levels (memo section 4, step 2):
  strong - one owner match near the office, homestead, middle name/initial agrees
  good   - one owner match near the office, homestead, no conflicting info
  weak   - several possible people, a common name, or far from the office -> review
  none   - no individual owner match (renter, LLC or trust)       -> log no match
Never pick the 'closest' match. Redacted / exempt records are skipped.
"""
from __future__ import annotations

import csv
import io
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..names import Name, parse_nal_owner, same_person_name

# Expected NAL fields. Confirm against the current user guide before use.
FIELD_MAP = {
    "parcel": "PARCEL_ID",
    "owner": "OWN_NAME",
    "own_city": "OWN_CITY",
    "own_state": "OWN_STATE",
    "phy_city": "PHY_CITY",
    "homestead_value": "JV_HMSTD",
}

COUNTY_FILES = {
    "Miami-Dade": "Dade 23", "Broward": "Broward 16", "Palm Beach": "Palm Beach 60",
    "Hillsborough": "Hillsborough 39", "Pinellas": "Pinellas 62", "Orange": "Orange 58",
    "Duval": "Duval 26", "Collier": "Collier 21", "Sarasota": "Sarasota 68",
}


@dataclass
class Match:
    level: str
    parcel: str | None
    reason: str


def download(county: str, year: str, base_url: str, dest_dir: Path) -> Path:
    stem = COUNTY_FILES[county]
    kind = "Final" if year.endswith("F") else "Prelim"
    fname = f"{stem} {kind} NAL {year[:4]}.zip"
    dest = dest_dir / "nal" / fname
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{base_url}/{year}/{urllib.parse.quote(fname)}"
    with urllib.request.urlopen(url, timeout=600) as resp, open(dest, "wb") as out:
        while chunk := resp.read(1 << 20):
            out.write(chunk)
    return dest


def rows(path: Path):
    z = zipfile.ZipFile(path)
    name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
    reader = csv.DictReader(io.TextIOWrapper(z.open(name), encoding="latin-1"))
    missing = [v for v in FIELD_MAP.values() if v not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"NAL fields not found: {missing}. Check the current NAL user guide.")
    yield from reader


def match(candidate: Name, records, office_cities: set[str], common_name: bool = False) -> Match:
    hits = []
    for r in records:
        for owner in parse_nal_owner(r[FIELD_MAP["owner"]]):
            verdict = same_person_name(candidate, owner)
            if verdict in ("name", "name+middle", "conflict"):
                hits.append((r, verdict))
    hits = [h for h in hits if h[1] != "conflict"]
    if not hits:
        return Match("none", None, "No individual owner record matches (may rent, or hold via LLC/trust).")
    if len(hits) > 1 or common_name:
        return Match("weak", None, f"{len(hits)} possible owner records; needs review.")
    r, verdict = hits[0]
    homestead = float(r.get(FIELD_MAP["homestead_value"]) or 0) > 0
    near = (r[FIELD_MAP["phy_city"]] or "").strip().upper() in {c.upper() for c in office_cities}
    if not homestead:
        return Match("weak", r[FIELD_MAP["parcel"]], "Owner match but no homestead exemption.")
    if not near:
        return Match("weak", r[FIELD_MAP["parcel"]], "Homestead owner match but not near the office.")
    level = "strong" if verdict == "name+middle" else "good"
    return Match(level, r[FIELD_MAP["parcel"]], f"Single homestead owner match near office ({verdict}).")
