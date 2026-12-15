#!/usr/bin/env python3
"""Pre-commit guard: block personal data and secrets from the repo.

Blocks: data file types, files over 200 KB, anything that looks like an API
key, email address, US phone number, or a name from the private data folder
(if BIG34_DATA_DIR is set and holds names.txt, one name per line).
Install:  ln -sf ../../scripts/check_no_pii.py .git/hooks/pre-commit
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

BLOCK_EXT = {".csv", ".tsv", ".xlsx", ".db", ".sqlite", ".sqlite3", ".zip", ".json", ".env", ".pem", ".key"}
ALLOW_PATHS = {"config/pilot.toml"}
PATTERNS = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "phone": re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)"),
    "secret": re.compile(r"(?i)(api[_-]?key|secret|token|bearer)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}"),
}
ALLOWED_EMAILS = {"noreply@anthropic.com"}


def staged() -> list[str]:
    out = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
                         capture_output=True, text=True, check=True).stdout
    return [p for p in out.splitlines() if p]


def private_names() -> list[str]:
    d = os.environ.get("BIG34_DATA_DIR")
    f = Path(d) / "names.txt" if d else None
    if f and f.exists():
        return [n.strip().lower() for n in f.read_text().splitlines() if len(n.strip()) > 4]
    return []


def main() -> int:
    problems = []
    names = private_names()
    for path in staged():
        p = Path(path)
        if p.suffix.lower() in BLOCK_EXT and path not in ALLOW_PATHS:
            problems.append(f"{path}: data file type {p.suffix} is not allowed")
            continue
        if p.stat().st_size > 200_000:
            problems.append(f"{path}: file over 200 KB")
            continue
        text = p.read_text(errors="ignore")
        for label, rx in PATTERNS.items():
            for m in rx.finditer(text):
                if label == "email" and m.group(0) in ALLOWED_EMAILS:
                    continue
                problems.append(f"{path}: looks like a {label}: {m.group(0)[:6]}...")
                break
        low = text.lower()
        for n in names:
            if n in low:
                problems.append(f"{path}: contains a name from the private list")
                break
    if problems:
        print("Commit blocked (personal data or secrets):", *problems, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
