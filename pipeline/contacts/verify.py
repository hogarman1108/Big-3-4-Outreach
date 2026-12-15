"""Email verification. Memo: every email goes through a verifier.

Verifier dropped for now (provider = "none"): every email is 'unverified',
which keeps the person in review. No model judges an email's validity.
"""
from __future__ import annotations

VALID = "valid"


def verify(emails: list[str], cfg: dict) -> dict[str, str]:
    if cfg["verify"]["provider"] == "none":
        return {e: "unverified" for e in emails}
    raise NotImplementedError(f"verifier {cfg['verify']['provider']!r} not built yet")
