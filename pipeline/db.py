"""Private SQLite database: one row per person, plus evidence, decisions and spend.

Safe to re-run: schema creation is idempotent, people are keyed by a stable
person_key, and paid lookups are recorded before results are used so a
crash never causes a repeat charge.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    person_key      TEXT PRIMARY KEY,      -- normalized "first|last|firm-listed"
    full_name       TEXT NOT NULL,
    firm_listed     TEXT,                  -- firm as given in the input list
    firm_found      TEXT,                  -- firm supported by evidence
    title_found     TEXT,
    office_city     TEXT,
    office_state    TEXT,
    batch           TEXT NOT NULL,         -- e.g. 'process-check', 'pilot-fl'
    never_upload    INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key      TEXT NOT NULL REFERENCES people(person_key),
    claim           TEXT NOT NULL,         -- firm / title / office / current / former
    value           TEXT,
    source_url      TEXT NOT NULL,
    source_kind     TEXT NOT NULL,         -- firm_site / pcaob / news / aggregator / search_snippet
    source_date     TEXT,                  -- date shown on the source, if any
    strength        TEXT NOT NULL,         -- primary / secondary / weak
    retrieved_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key      TEXT NOT NULL REFERENCES people(person_key),
    stage           TEXT NOT NULL,         -- step1 / address / contact / tier / ghl
    decision        TEXT NOT NULL,         -- pass / reject / review / not_enough_evidence
    reason_code     TEXT NOT NULL,         -- seniority / state / former / identity / ...
    reason          TEXT NOT NULL,
    flags           TEXT,                  -- misspelling, multiple matches, etc.
    decided_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spend (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key      TEXT,
    provider        TEXT NOT NULL,
    request_id      TEXT UNIQUE,           -- idempotency key, set before the call
    status          TEXT NOT NULL,         -- reserved / charged / failed
    cost_usd        REAL NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path: Path):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init(path: Path) -> None:
    with connect(path) as con:
        con.executescript(SCHEMA)


def upsert_person(con, *, person_key, full_name, batch, firm_listed=None, never_upload=False, **fields):
    con.execute(
        """INSERT INTO people (person_key, full_name, firm_listed, batch, never_upload, created_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(person_key) DO NOTHING""",
        (person_key, full_name, firm_listed, batch, int(never_upload), now()),
    )
    allowed = {"firm_found", "title_found", "office_city", "office_state"}
    for col, val in fields.items():
        if col not in allowed:
            raise ValueError(f"unknown field {col}")
        con.execute(f"UPDATE people SET {col}=? WHERE person_key=?", (val, person_key))


def add_evidence(con, person_key, *, claim, value, source_url, source_kind, strength, source_date=None):
    exists = con.execute(
        "SELECT 1 FROM evidence WHERE person_key=? AND claim=? AND source_url=? AND IFNULL(value,'')=IFNULL(?, '')",
        (person_key, claim, source_url, value),
    ).fetchone()
    if not exists:
        con.execute(
            """INSERT INTO evidence (person_key, claim, value, source_url, source_kind, source_date, strength, retrieved_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (person_key, claim, value, source_url, source_kind, source_date, strength, now()),
        )


def add_decision(con, person_key, *, stage, decision, reason_code, reason, flags=None):
    con.execute(
        """INSERT INTO decisions (person_key, stage, decision, reason_code, reason, flags, decided_at)
           VALUES (?,?,?,?,?,?,?)""",
        (person_key, stage, decision, reason_code, reason, flags, now()),
    )


def latest_decision(con, person_key, stage):
    return con.execute(
        "SELECT * FROM decisions WHERE person_key=? AND stage=? ORDER BY id DESC LIMIT 1",
        (person_key, stage),
    ).fetchone()
