"""Firm people-directory harvester (Step 1 name source: firm websites).

Reads each firm's public sitemap, then each public bio page, politely
(one request at a time per site, with a delay). Only sites whose robots.txt
allows it are used. BCG and PwC block automated access, so they are not
harvested here.

Kept per page: name, title, office city/region/country, page date, URL.
NOT kept: email, phone, photo, biography text. Pages often list a work email
and phone; contact data comes only from the paid provider in Step 3.

Output: JSON lines in BIG34_DATA_DIR/directory/<firm>.jsonl. Resumable:
URLs already in the file are skipped.
"""
from __future__ import annotations

import gzip
import html
import json
import threading
from concurrent.futures import ThreadPoolExecutor
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (compatible; lead-research-script)"

FIRMS = {
    "KPMG": {"sitemap": "https://kpmg.com/us/en/sitemap.xml", "match": r"/us/en/how-we-work/people/[a-z]/[^<]+\.html"},
    "Deloitte": {"sitemap": "https://www.deloitte.com/us/sitemaps/secured/sitemap_us_en.xml", "match": r"/us/en/about/people/profiles\.[^<]+\.html"},
    "EY": {"sitemap": "https://www.ey.com/en_us/sitemap/people.xml", "match": r"/en_us/people/[^<]+"},
    # Bain has no Florida office (checked its office menu), so it is not harvested for the pilot.
    "Bain": {"sitemap": "https://www.bain.com/en/sitemap.xml", "match": r"/our-team/(?!careers?-)(?![^<]*(?:alumni|recruiting))[^<]+/"},
}


def get(url: str, timeout: int = 60) -> str | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return None
            if e.code in (403, 429) or e.code >= 500:
                time.sleep(30 * (attempt + 1))
                continue
            return None
        except (urllib.error.URLError, TimeoutError):
            time.sleep(5 * (attempt + 1))
    return None


def sitemap_urls(firm: str) -> list[str]:
    cfg = FIRMS[firm]
    xml = get(cfg["sitemap"]) or ""
    locs = re.findall(r"<loc>([^<]+)</loc>", xml)
    rx = re.compile(cfg["match"])
    return sorted({u.strip() for u in locs if rx.search(u)})


def _ld_person(page: str) -> dict:
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            d = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        me = d.get("mainEntity", d) if isinstance(d, dict) else {}
        if isinstance(me, dict) and me.get("@type") == "Person":
            return me
    return {}


def _meta(page: str, key: str) -> str | None:
    m = re.search(r'<meta[^>]*(?:property|name)="' + re.escape(key) + r'"[^>]*content="([^"]*)"', page)
    return html.unescape(m.group(1)).strip() if m else None


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _page_date(page: str) -> str | None:
    m = re.search(r'"(?:dateModified|last_published_date|lastModified)"\s*:\s*"([0-9]{4}-?[0-9]{2}-?[0-9]{2})', page)
    if m:
        return m.group(1)
    m = re.search(r'"dateModified"\s*:\s*"([0-9]{1,2}) ([A-Za-z]{3})[a-z]* ([0-9]{4})"', page)
    if m and m.group(2).lower() in MONTHS:
        return f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    return None


def refresh_dates(firm: str, out_dir: Path, keep) -> int:
    """Re-fetch only the records `keep(rec)` selects and fill in page_date."""
    f = out_dir / "directory" / f"{firm}.jsonl"
    recs = [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
    n = 0
    for r in recs:
        if not r.get("missing") and not r.get("page_date") and keep(r):
            page = get(r["url"])
            r["page_date"] = _page_date(page) if page else None
            n += 1
            time.sleep(1.0)
    f.write_text("".join(json.dumps(r) + "\n" for r in recs))
    return n


RANK_RX = re.compile(r"\b(senior partner|managing director|managing partner|partner|principal|senior manager|"
                     r"manager|senior director|director|senior consultant|consultant|senior associate|associate|analyst)\b", re.I)


def rank_hint(text: str | None) -> str | None:
    """First rank word in a title or the opening of a bio. Only the word is kept."""
    m = RANK_RX.search((text or "")[:300])
    return m.group(1).lower() if m else None


def parse(firm: str, url: str, page: str) -> dict | None:
    rec = {"firm": firm, "url": url, "name": None, "title": None, "city": None, "region": None,
           "country": None, "page_date": _page_date(page), "rank": None}
    if firm == "KPMG":
        from .kpmg_bio import parse as kparse
        b = kparse(url, page)
        if not b:
            return None
        rec.update(name=b.name, title=b.title, city=b.office, country="US", page_date=b.page_date or rec["page_date"],
                   rank=rank_hint(b.title))
    elif firm in ("Deloitte", "EY"):
        p = _ld_person(page)
        if not p:
            return None
        name = p.get("name", "")
        rec["name"] = re.split(r",| – | \| ", name)[0].strip()
        rec["title"] = (p.get("jobTitle") or "").strip() or None
        addr = p.get("address") or (p.get("workLocation") or {}).get("address") or {}
        if isinstance(addr, list):
            addr = addr[0] if addr else {}
        rec["city"] = addr.get("addressLocality")
        rec["region"] = addr.get("addressRegion")
        c = addr.get("addressCountry")
        rec["country"] = c.get("name") if isinstance(c, dict) else c
        if firm == "EY" and not rec["city"]:
            m = re.search(r"based in ([^\"]+?)\"", page)
            rec["city"] = m.group(1).strip() if m else None
        rec["rank"] = rank_hint(rec["title"]) or rank_hint(p.get("description"))
    elif firm == "Bain":
        rec["name"] = _meta(page, "og:title")
        offices = re.search(r'"offices":\[([^\]]*)\]', page)
        rec["city"] = ", ".join(json.loads("[" + offices.group(1) + "]")) if offices else None
        t = re.search(r"<title>\s*([^<]+?)\s*</title>", page)
        if t and " - " in t.group(1):
            rec["title"] = html.unescape(t.group(1)).split(" - ", 1)[1].split("|")[0].strip()
        if not rec["name"]:
            return None
    return rec


def harvest(firm: str, out_dir: Path, delay: float = 1.0, limit: int | None = None, workers: int = 4) -> Path:
    out = out_dir / "directory" / f"{firm}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(line)["url"] for line in out.read_text().splitlines() if line.strip()}
    urls = [u for u in sitemap_urls(firm) if u not in done]
    if limit:
        urls = urls[:limit]
    print(f"{firm}: {len(done)} done, {len(urls)} to fetch", flush=True)
    lock = threading.Lock()
    count = [0]

    def work(url: str) -> None:
        page = get(url)
        rec = parse(firm, url, page) if page else None
        with lock:
            fh.write(json.dumps(rec or {"firm": firm, "url": url, "missing": True}) + "\n")
            fh.flush()
            count[0] += 1
            if count[0] % 200 == 0:
                print(f"{firm}: {count[0]}/{len(urls)}", flush=True)
        time.sleep(delay)

    # A few requests at a time per site, each worker pausing between pages.
    with open(out, "a") as fh, ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, urls))
    return out


if __name__ == "__main__":
    from ..config import data_dir
    harvest(sys.argv[1], data_dir(), delay=float(sys.argv[2]) if len(sys.argv) > 2 else 1.0,
            limit=int(sys.argv[3]) if len(sys.argv) > 3 else None)
