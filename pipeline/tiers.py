"""Tiers (email-only pilot, Javier 2026-12-15).

B      = verified email                     -> can be added
review = only unverified emails, several matches, weak data
reject = litigator, never_upload, no name match, miss
(Tier A needed email + phone; phones are not used, so no one is A.)
"""
from __future__ import annotations

import json

from pipeline.contacts.verify import VALID, verify


def tier_for(contact: dict, never_upload: bool, cfg: dict) -> tuple[str, str | None, str]:
    """Return (tier, chosen_email, reason). Email is copied verbatim, never edited."""
    d = contact["decision"]
    if never_upload or d == "never_upload_litigator":
        return "reject", None, "litigator_or_never_upload"
    if d in ("miss", "no_name_match", "reject_name_mismatch"):
        return "reject", None, d
    if d != "ok":
        return "review", None, d
    emails = json.loads(contact["emails"] or "[]")  # already in Tracerfy rank order
    if not emails:
        return "reject", None, "no_email"
    status = verify(emails, cfg)
    for e in emails:
        if status.get(e) == VALID:
            return "B", e, "verified_email"
    if cfg["verify"].get("allow_unverified") and all(v == "unverified" for v in status.values()):
        return "B", emails[0], "email_unverified_allowed"  # Javier's decision, 2026-12-16
    return "review", None, "email_unverified"
