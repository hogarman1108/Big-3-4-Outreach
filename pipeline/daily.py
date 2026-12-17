"""Daily wide-net run (Javier, 2026-12-16): Deloitte US partners, work email from the bio.

No Tracerfy, no home addresses, no phones. For each Deloitte US bio in the sitemap
that this run has not seen before:
  fetch the bio -> partner level? -> US? -> exactly one @deloitte.com mailto -> GHL.
The email is copied verbatim from the bio's mailto link; nothing is guessed.

State between runs lives in ledger/seen.txt in the repo: one line per bio,
"<sha256 of URL, 16 hex>\t<outcome>\t<date>". No names, emails or URLs.
GHL itself catches duplicates (email, then name + company) before any create.
"""
from __future__ import annotations

import hashlib
import re
import contextlib
import math
import tempfile
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from pipeline import db
from pipeline.candidates import classify
from pipeline.ghl.client import write_contact
from pipeline.sources import directory

FIRM = "Deloitte"
EMAIL_RX = re.compile(r'mailto:([A-Za-z0-9._%+\-]+@deloitte\.com)\b', re.I)
RETRY_DAYS = {"fetch_failed": 7, "parse_failed": 30, "title_unclear": 90, "below_bar": 180, "no_email": 30}
STATE_TZ = {**{s: "America/New_York" for s in "CT DE DC FL GA IN KY ME MD MA MI NH NJ NY NC OH PA RI SC VT VA WV".split()},
            **{s: "America/Chicago" for s in "AL AR IL IA KS LA MN MS MO NE ND OK SD TN TX WI".split()},
            **{s: "America/Denver" for s in "CO MT NM UT WY".split()}, "AZ": "America/Phoenix", "ID": "America/Boise",
            **{s: "America/Los_Angeles" for s in "CA NV OR WA".split()}, "AK": "America/Anchorage", "HI": "Pacific/Honolulu"}
STATE_ABBR = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
              "connecticut": "CT", "delaware": "DE", "district of columbia": "DC", "florida": "FL", "georgia": "GA",
              "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
              "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA",
              "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
              "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
              "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
              "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
              "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
              "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY"}
SUFFIX = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "cpa", "cfa", "phd", "md", "esq"}


def key(url: str) -> str:
    return hashlib.sha256(url.strip().lower().encode()).hexdigest()[:16]


def load_ledger(path: Path) -> dict[str, tuple[str, str]]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                out[parts[0]] = (parts[1], parts[2])
    return out


def due(entry: tuple[str, str] | None, today: date) -> bool:
    """True if the bio should be (re)checked today."""
    if entry is None:
        return True
    outcome, when = entry
    wait = RETRY_DAYS.get(outcome)
    return wait is not None and date.fromisoformat(when) + timedelta(days=wait) <= today


def split_name(name: str) -> tuple[str, str] | None:
    toks = [t for t in re.sub(r"\s+", " ", name).strip().split(" ") if t.lower().strip(",") not in SUFFIX]
    if len(toks) < 2:
        return None
    return toks[0], toks[-1]


def assess(url: str, page: str, cfg: dict) -> tuple[str, dict | None]:
    rec = directory.parse(FIRM, url, page)
    if not rec or not rec.get("name"):
        return "parse_failed", None
    country = (rec.get("country") or "").lower()
    if country not in ("", "us", "usa", "united states", "united states of america"):
        return "non_us", None
    level = classify(rec, cfg)
    if level != "partner_level":
        return ("below_bar" if level == "below_bar" else "title_unclear"), None
    emails = {e for e in EMAIL_RX.findall(page)}
    if len(emails) != 1:
        return "no_email", None
    names = split_name(rec["name"])
    if not names:
        return "parse_failed", None
    state = STATE_ABBR.get((rec.get("region") or "").lower(), (rec.get("region") or "")[:2].upper() or None)
    first, last = names
    return "ok", {
        "first_name": first, "last_name": last, "email": emails.pop(), "firm": FIRM,
        "title": rec.get("title") or "", "city": rec.get("city") or "", "state": state or "",
        "time_zone": STATE_TZ.get(state or "", "America/New_York"),
        "match_strength": "work email from firm bio", "data_source": "Deloitte bio (work email)",
    }


WINDOW_EPOCH = date(2026, 12, 18)


def run(cfg: dict, ghl, ledger_path: Path, *, max_add: int, max_fetch: int, live: bool,
        today: date | None = None, fetch=directory.get, urls=None, delay: float = 2.0) -> Counter:
    today = today or date.today()
    ledger = load_ledger(ledger_path)
    urls = urls if urls is not None else directory.sitemap_urls(FIRM)
    todo = [u for u in urls if due(ledger.get(key(u)), today)]
    counts: Counter = Counter(sitemap=len(urls), due=len(todo))
    window = cfg.get("daily", {}).get("window")
    if window:
        # Scheduled sessions cannot save the ledger, so each day reads its own
        # fixed slice of the bios (stable hash order), cycling through all of
        # them. People already added are caught by the GHL duplicate check.
        order = sorted(urls, key=key)
        slices = max(1, math.ceil(len(order) / window))
        i = (today - WINDOW_EPOCH).days % slices
        part = set(order[i * window:(i + 1) * window])
        todo = [u for u in sorted(todo, key=key) if u in part]
        counts["window"] = i + 1
        counts["windows"] = slices
        counts["due"] = len(todo)
    tag = cfg["ghl"]["tags"]["Big4"]
    tmp = Path(tempfile.mkdtemp()) / "run.db"
    db.init(tmp)
    pending: list[tuple[str, str]] = []
    led_cm = ledger_path.open("a") if live else contextlib.nullcontext()
    with db.connect(tmp) as con, led_cm as led:
        for url in todo:
            if counts["written"] >= max_add or counts["fetched"] >= max_fetch:
                break
            page = fetch(url)
            counts["fetched"] += 1
            if delay:
                time.sleep(delay)
            outcome, record = ("fetch_failed", None) if page is None else assess(url, page, cfg)
            if outcome == "ok":
                if not live:
                    outcome = "would_add"
                else:
                    pk = key(url)
                    db.upsert_person(con, person_key=pk, full_name=f"{record['first_name']} {record['last_name']}",
                                     batch="daily", firm_found=FIRM)
                    status = write_contact(con, cfg, ghl, pk, record, tag, defer_tag=True)
                    if status != "review_duplicate":
                        counts["written"] += 1  # anything created in GHL counts toward the cap
                    if status == "pending_tag":
                        pending.append((pk, url))
                        continue  # ledger line written after tagging
                    outcome = {"review_duplicate": "duplicate"}.get(status, status)
            counts[outcome] += 1
            if live:
                led.write(f"{key(url)}\t{outcome}\t{today.isoformat()}\n")
                led.flush()
        if pending:
            _tag_all(con, ghl, pending, tag, counts, led, today)
    return counts


def _tag_all(con, ghl, pending, tag, counts, led, today) -> None:
    """One wait for the account's automations, then strip their tags and add ours, per contact."""
    from pipeline.ghl.client import GHLVerifyFailed
    if ghl.strip_wait:
        time.sleep(ghl.strip_wait)
    for pk, url in pending:
        cid = con.execute("select contact_id from ghl_writes where person_key=?", (pk,)).fetchone()[0]
        try:
            ghl.finish_tags(cid, tag, wait=False)
            outcome = "added"
        except GHLVerifyFailed:
            outcome = "review_tags"
        con.execute("update ghl_writes set last_step='add_tag', status=? where person_key=?",
                    ("done" if outcome == "added" else outcome, pk))
        counts[outcome] += 1
        led.write(f"{key(url)}\t{outcome}\t{today.isoformat()}\n")
        led.flush()
    con.commit()
    if ghl.strip_wait:  # re-check once: the automation must not have replaced our tag
        time.sleep(15)
        for pk, url in pending:
            cid = con.execute("select contact_id from ghl_writes where person_key=?", (pk,)).fetchone()[0]
            tags = {t.lower() for t in ghl.http("GET", f"/contacts/{cid}")["contact"].get("tags") or []}
            if tag.lower() not in tags:
                counts["tag_lost_on_recheck"] += 1
