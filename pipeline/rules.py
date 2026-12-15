"""Step 1 rules: does a person qualify for the Florida pilot?

The decision is made only from recorded evidence. If evidence is missing the
answer is 'not_enough_evidence', never a guess.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass
class Step1Facts:
    firm: str | None              # canonical firm name if supported by evidence
    title: str | None
    office_state: str | None      # office is a clue, not proof of residence
    is_former: bool = False
    current_evidence_date: date | None = None   # newest dated source showing current employment
    identity_confident: bool = True


@dataclass
class Step1Result:
    decision: str                 # pass / reject / review / not_enough_evidence
    reason_code: str
    reason: str


def title_ok(title: str, firm: str, cfg: dict) -> bool | None:
    """True = accepted title, False = below the bar, None = unknown wording."""
    t = title.lower()
    big4 = firm in cfg["firms"]["Big4"]
    if "associate partner" in t:          # McKinsey associate/expert associate partner: below partner
        return False
    if "alliance partner" in t:           # a relationship role, not a rank
        return None
    if "associate director" in t:         # e.g. BCG "Partner & Associate Director": specialist track, human check
        return None
    if "partner" in t:
        return True
    if "principal" in t:
        return big4
    for below in cfg["titles"]["below_bar"]:
        if t.startswith(below.lower()) or f" {below.lower()}" in f" {t}":
            return False
    return None


def evaluate(f: Step1Facts, cfg: dict, today: date) -> Step1Result:
    firms = cfg["firms"]["Big3"] + cfg["firms"]["Big4"]
    if not f.identity_confident:
        return Step1Result("review", "identity", "Several people share this name or identity is unclear.")
    if f.is_former:
        return Step1Result("reject", "former", "Evidence shows the person has left the firm.")
    if not f.firm:
        return Step1Result("not_enough_evidence", "firm", "No evidence tying the person to a target firm.")
    if f.firm not in firms:
        return Step1Result("reject", "firm", f"Firm {f.firm} is not one of the seven target firms.")
    if not f.title:
        return Step1Result("not_enough_evidence", "title", "Firm found but no title evidence.")
    ok = title_ok(f.title, f.firm, cfg)
    if ok is False:
        return Step1Result("reject", "seniority", f"Title '{f.title}' is below the pilot level.")
    if ok is None:
        return Step1Result("review", "title", f"Title '{f.title}' needs a human check.")
    if f.office_state and f.office_state != cfg["pilot"]["state"]:
        return Step1Result("reject", "state", f"Office is in {f.office_state}, not Florida.")
    if not f.office_state:
        return Step1Result("not_enough_evidence", "state", "No location evidence.")
    max_age = cfg["evidence"]["current_employment_max_age_months"]
    if not f.current_evidence_date or (today - f.current_evidence_date).days > max_age * 30.5:
        return Step1Result("review", "currency", f"No dated source within {max_age} months confirms current employment.")
    return Step1Result("pass", "ok", "Meets pilot rules; residence still to be shown by property record.")
