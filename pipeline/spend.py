"""Spend guard. Every paid call must go through reserve() first.

- Refuses all paid calls unless config [spend].paid_calls_enabled is true
  AND the BIG34_ALLOW_SPEND environment variable is set for this run.
- Enforces the weekly cap across all providers.
- Refuses a repeat lookup of the same person within the no-repeat window.
- Records the reservation before the call, keyed by request_id, so a crash
  and re-run does not charge twice.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from . import db


class SpendBlocked(RuntimeError):
    pass


def week_spend(con) -> float:
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    row = con.execute(
        "SELECT IFNULL(SUM(cost_usd),0) FROM spend WHERE status IN ('reserved','charged') AND created_at >= ?",
        (since,),
    ).fetchone()
    return float(row[0])


def reserve(con, cfg: dict, *, provider: str, person_key: str, request_id: str, est_cost: float) -> None:
    s = cfg["spend"]
    if not s["paid_calls_enabled"] or os.environ.get("BIG34_ALLOW_SPEND") != "yes":
        raise SpendBlocked("Paid calls are switched off. Javier must approve spending first.")
    prev = con.execute("SELECT status FROM spend WHERE request_id=?", (request_id,)).fetchone()
    if prev and prev[0] != "failed":
        raise SpendBlocked(f"Request {request_id} already recorded; not repeating.")
    window = datetime.now(timezone.utc) - timedelta(days=int(s["no_repeat_lookup_months"] * 30.5))
    if con.execute(
        "SELECT 1 FROM spend WHERE person_key=? AND provider=? AND status='charged' AND created_at >= ?",
        (person_key, provider, window.isoformat()),
    ).fetchone():
        raise SpendBlocked("Already looked up within the no-repeat window.")
    if week_spend(con) + est_cost > s["weekly_cap_usd"]:
        raise SpendBlocked("Weekly spend cap would be exceeded.")
    if prev:  # earlier attempt failed without a charge: retry under the same id
        con.execute("DELETE FROM spend WHERE request_id=?", (request_id,))
    con.execute(
        "INSERT INTO spend (person_key, provider, request_id, status, cost_usd, created_at) VALUES (?,?,?,?,?,?)",
        (person_key, provider, request_id, "reserved", est_cost, db.now()),
    )
    con.commit()


def settle(con, request_id: str, *, charged: bool, cost_usd: float | None = None) -> None:
    con.execute(
        "UPDATE spend SET status=?, cost_usd=IFNULL(?, cost_usd) WHERE request_id=?",
        ("charged" if charged else "failed", cost_usd, request_id),
    )
    con.commit()
