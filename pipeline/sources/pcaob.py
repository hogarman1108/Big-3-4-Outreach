"""PCAOB AuditorSearch (Form AP) loader.

pcaobus.org is behind a Cloudflare browser check, so this script does NOT
download it. Javier downloads the full Form AP data file by hand from
https://pcaobus.org/resources/auditorsearch and puts it in BIG34_DATA_DIR.
This module only reads that local file.

Filter: Big 4 firms, filings in the last 24 months, issuing office in Florida.
Column names differ between releases, so they are matched loosely and the
loader stops if it cannot find them rather than guessing.
"""
from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

BIG4_PATTERNS = {"KPMG": "KPMG", "DELOITTE": "Deloitte", "PRICEWATERHOUSECOOPERS": "PwC", "ERNST": "EY"}
WANTED = {
    "firm": ["firm name", "firmname", "firm_name"],
    "first": ["engagement partner first name", "partner first name", "engagementpartnerfirstname"],
    "middle": ["engagement partner middle name", "partner middle name", "engagementpartnermiddlename"],
    "last": ["engagement partner last name", "partner last name", "engagementpartnerlastname"],
    "office_city": ["firm issuing city", "issuing office city", "firmissuingcity"],
    "office_state": ["firm issuing state", "issuing office state", "firmissuingstate"],
    "filed": ["form filing date", "filing date", "formfilingdate"],
}


def _norm(h: str) -> str:
    return h.strip().lower().replace("_", " ")


def _map_headers(headers: list[str]) -> dict[str, str]:
    lookup = {_norm(h): h for h in headers}
    found = {}
    for key, options in WANTED.items():
        for opt in options:
            if _norm(opt) in lookup:
                found[key] = lookup[_norm(opt)]
                break
    missing = set(WANTED) - set(found) - {"middle"}
    if missing:
        raise ValueError(f"PCAOB file columns not recognized: {sorted(missing)}. Read the file's data dictionary.")
    return found


def _open_rows(path: Path):
    if path.suffix.lower() == ".zip":
        z = zipfile.ZipFile(path)
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        return csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8-sig", errors="replace"))
    return csv.DictReader(open(path, encoding="utf-8-sig", errors="replace"))


def florida_partners(path: Path, today: date, lookback_months: int = 24):
    rows = _open_rows(path)
    cols = _map_headers(rows.fieldnames or [])
    since = today - timedelta(days=int(lookback_months * 30.5))
    for r in rows:
        if (r[cols["office_state"]] or "").strip().upper() not in {"FL", "FLORIDA"}:
            continue
        firm_raw = (r[cols["firm"]] or "").upper()
        firm = next((v for k, v in BIG4_PATTERNS.items() if k in firm_raw), None)
        if not firm:
            continue
        filed = (r[cols["filed"]] or "")[:10]
        try:
            if date.fromisoformat(filed) < since:
                continue
        except ValueError:
            continue
        yield {
            "firm": firm,
            "first": r[cols["first"]].strip(),
            "middle": r.get(cols.get("middle", ""), "").strip() if cols.get("middle") else "",
            "last": r[cols["last"]].strip(),
            "office_city": r[cols["office_city"]].strip(),
            "filed": filed,
        }
