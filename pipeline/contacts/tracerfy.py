"""Tracerfy batch trace (Step 3). NOT IMPLEMENTED YET: stub with guards.

Rules this module must keep when built (step 4 of the build order):
- Check the current Tracerfy API docs for fields and price before coding.
- Go through spend.reserve() before every call.
- Accept a result only if the returned name matches the candidate.
- Keep Do Not Call and litigator flags; litigators are never uploaded.
- Drop date of birth and relatives from the response before storing.
- Values are copied from the provider response unchanged. No model may
  guess, complete, correct or retype an email or phone number.
"""
from __future__ import annotations

DROP_FIELDS = {"dob", "date_of_birth", "age", "relatives", "associates"}


def trace(*_args, **_kwargs):
    raise NotImplementedError("Tracerfy is not wired up until step 4 is approved.")


def scrub(record: dict) -> dict:
    """Remove fields we must never keep."""
    return {k: v for k, v in record.items() if k.lower() not in DROP_FIELDS}
