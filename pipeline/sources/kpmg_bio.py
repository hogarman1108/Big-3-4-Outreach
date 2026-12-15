"""KPMG US public bio pages (kpmg.com/us/en/how-we-work/people/<l>/<last>-<first>.html).

Reads only the public bio page for a named person: name, title line, office
and the page's own published/modified date. A 404 means 'no bio', which is
not evidence the person has left.
"""
from __future__ import annotations

import html
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from ..names import fold

BASE = "https://kpmg.com/us/en/how-we-work/people"
UA = "Mozilla/5.0 (compatible; lead-research-script)"


@dataclass
class Bio:
    url: str
    name: str
    title: str | None
    office: str | None
    page_date: str | None


def slug(first: str, last: str) -> str:
    last_s = fold(last).lower().replace(" ", "-")
    return f"{BASE}/{last_s[0]}/{last_s}-{fold(first).lower()}.html"


def parse(url: str, page: str) -> Bio | None:
    m = re.search(r'<meta[^>]*property="og:title"[^>]*content="([^"]*)"', page)
    if not m:
        return None
    name = html.unescape(m.group(1)).strip()
    date = re.search(r'"dateModified"\s*:\s*"([^"]+)"', page)
    body = re.sub(r"(?s)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    lines = [html.unescape(x).strip() for x in re.sub(r"<[^>]+>", "\n", body).split("\n")]
    lines = [x for x in lines if x]
    title = office = None
    for i, line in enumerate(lines):
        if line == name and i + 2 < len(lines) and "KPMG" in lines[i + 1]:
            title = lines[i + 1].replace(", KPMG US", "").strip()
            office = lines[i + 2]
            break
    return Bio(url=url, name=name, title=title, office=office, page_date=date.group(1) if date else None)


def fetch(first: str, last: str, timeout: int = 30) -> Bio | None:
    url = slug(first, last)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return parse(url, resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
