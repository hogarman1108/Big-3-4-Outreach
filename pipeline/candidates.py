"""Step 3: build the Florida candidate list from all name sources. No paid calls.

Inputs (all in BIG34_DATA_DIR, never in the repo):
  directory/<firm>.jsonl   harvested firm bio pages (pipeline.sources.directory)
  search_candidates.json   people found through web search / news snippets for
                           firms whose sites block automated access
  pcaob/*.zip|csv          optional, hand-downloaded PCAOB Form AP file

Output: rows in the private DB (batch 'pilot-fl') and a counts-only summary
(by firm and source) that is safe to share. Names stay in the private report.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from . import db
from .names import person_key
from .rules import title_ok

FL_CITIES = {
    "miami", "fort lauderdale", "ft. lauderdale", "tampa", "orlando", "jacksonville", "west palm beach",
    "palm beach", "palm beach gardens", "boca raton", "naples", "sarasota", "tallahassee", "st. petersburg",
    "saint petersburg", "coral gables", "miami beach", "doral", "fort myers", "lakeland", "clearwater",
    "gainesville", "pensacola", "melbourne", "daytona beach", "brickell",
}


def is_florida(rec: dict) -> bool:
    region = (rec.get("region") or "").strip().lower()
    if region in {"fl", "florida"}:
        return True
    if region and region not in {"fl", "florida"}:
        return False
    city = (rec.get("city") or "").lower().strip()
    if ", fl" in city or "florida" in city:
        return True
    if "," in city:  # "Melbourne, Australia": something other than Florida after the comma
        return False
    return city in FL_CITIES


def classify(rec: dict, cfg: dict) -> str:
    """partner_level / below_bar / title_unclear"""
    title = rec.get("title") or ""
    ok = title_ok(title, rec["firm"], cfg) if title else None
    rec["rank_from_bio"] = False
    if ok is None and rec.get("rank") and rec["rank"] not in title.lower():
        ok = title_ok(rec["rank"], rec["firm"], cfg)
        rec["rank_from_bio"] = ok is not None
    return {True: "partner_level", False: "below_bar", None: "title_unclear"}[ok]


def recent(page_date: str | None, today: date, months: int) -> bool:
    if not page_date:
        return False
    s = page_date.replace("-", "")
    try:
        d = date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return False
    return (today - d).days <= months * 30.5


def load_directory(data: Path) -> list[dict]:
    out = []
    for f in sorted((data / "directory").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                if not r.get("missing") and r.get("name"):
                    r["source"] = "firm_directory"
                    out.append(r)
    return out


def load_search(data: Path) -> list[dict]:
    f = data / "search_candidates.json"
    if not f.exists():
        return []
    recs = json.loads(f.read_text())
    for r in recs:
        r.setdefault("source", "web_search")
    return recs


def build(data: Path, cfg: dict, today: date) -> dict:
    """Return counts and the private candidate rows; write them to the DB."""
    months = cfg["evidence"]["current_employment_max_age_months"]
    all_recs = load_directory(data) + load_search(data)
    seen: dict[str, dict] = {}
    scanned = Counter()
    for r in all_recs:
        scanned[(r["firm"], r["source"])] += 1
        if not is_florida(r):
            continue
        r["level"] = classify(r, cfg)
        if r.get("rank_from_bio"):
            r["note"] = ((r.get("note") or "") + " Rank taken from bio text, not the title.").strip()
        r["recent_source"] = recent(r.get("page_date"), today, months)
        key = person_key(r["name"], r["firm"])
        if key in seen:  # same person from two sources: keep both sources
            seen[key]["sources"].append(r["source"])
            seen[key]["urls"].append(r["url"])
            continue
        r["sources"], r["urls"] = [r["source"]], [r["url"]]
        seen[key] = r

    counts = defaultdict(Counter)
    db.init(data / "pipeline.db")
    with db.connect(data / "pipeline.db") as con:
        for key, r in seen.items():
            for src in r["sources"]:
                counts[(r["firm"], src)]["florida_found"] += 1
                counts[(r["firm"], src)][r["level"]] += 1
                if r["level"] == "partner_level" and r["recent_source"]:
                    counts[(r["firm"], src)]["partner_level_dated_12m"] += 1
            db.upsert_person(con, person_key=key, full_name=r["name"], firm_listed=r["firm"], batch="pilot-fl",
                             firm_found=r["firm"], title_found=r.get("title"), office_city=r.get("city"),
                             office_state="FL")
            for src, url in zip(r["sources"], r["urls"]):
                db.add_evidence(con, key, claim="firm+title+office", value=f"{r.get('title')} | {r.get('city')}",
                                source_url=url, source_kind=src,
                                strength="primary" if src == "firm_directory" else "weak",
                                source_date=r.get("page_date"))
            decision = {"partner_level": ("candidate", "ok", "Partner-level title at a Florida office."),
                        "below_bar": ("reject", "seniority", f"Title '{r.get('title')}' is below the pilot level."),
                        "title_unclear": ("review", "title", f"Title '{r.get('title')}' does not state a rank.")}[r["level"]]
            prev = db.latest_decision(con, key, "step3")
            if not prev or prev["decision"] != decision[0]:
                db.add_decision(con, key, stage="step3", decision=decision[0], reason_code=decision[1], reason=decision[2])
    return {"scanned": scanned, "counts": counts, "rows": list(seen.values())}


def summary_table(result: dict, firms: list[str]) -> str:
    """Counts only, no names: safe for the progress sheet."""
    cols = ["florida_found", "partner_level", "partner_level_dated_12m", "below_bar", "title_unclear"]
    lines = ["| Firm | Source | Pages scanned | " + " | ".join(c.replace("_", " ") for c in cols) + " |",
             "|---|---|---|" + "---|" * len(cols)]
    keys = sorted(set(result["scanned"]) | set(result["counts"]), key=lambda k: (firms.index(k[0]) if k[0] in firms else 99, k[1]))
    for firm in firms:
        fkeys = [k for k in keys if k[0] == firm]
        if not fkeys:
            lines.append(f"| {firm} | (none) | 0 | " + " | ".join("0" for _ in cols) + " |")
        for k in fkeys:
            c = result["counts"].get(k, Counter())
            lines.append(f"| {firm} | {k[1]} | {result['scanned'].get(k, 0)} | " + " | ".join(str(c[x]) for x in cols) + " |")
    return "\n".join(lines)
