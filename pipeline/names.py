"""Name normalization used for matching people to sources and to property records.

Handles accents, hyphens, suffixes, middle names/initials, "LAST FIRST M"
ordering (as in the Florida NAL owner field) and joint owners ("&", "AND").
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

SUFFIXES = {"JR", "SR", "II", "III", "IV", "V", "CPA", "MBA", "PHD", "ESQ", "MD"}
JOINT_SPLIT = re.compile(r"\s*(?:&|\bAND\b|;|/)\s*")
NON_PERSON = re.compile(r"\b(LLC|L L C|INC|CORP|TRUST|TR|TRUSTEE|LP|LTD|ESTATE|EST|BANK|ASSN|ASSOC|HOLDINGS)\b")


def fold(text: str) -> str:
    """Upper-case, strip accents, keep letters, spaces and hyphens."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^A-Za-z\s\-']", " ", text).replace("'", "")
    return re.sub(r"\s+", " ", text).strip().upper()


@dataclass
class Name:
    first: str
    last_parts: list[str]           # all surname parts (hyphen and double surnames split)
    middles: list[str] = field(default_factory=list)

    @property
    def last(self) -> str:
        return " ".join(self.last_parts)

    def key(self) -> str:
        return f"{self.first}|{'-'.join(self.last_parts)}"


def parse_person(full_name: str) -> Name:
    """Parse 'First [Middle] Last[-Last2] [Last3]' as written on a bio or list.

    Spanish-style double surnames ("Muro Abad", "Pasion Morales") are kept as
    multiple surname parts so either part can match a record.
    """
    tokens = [t for t in fold(full_name).replace("-", " ").split() if t not in SUFFIXES]
    if len(tokens) < 2:
        raise ValueError(f"need first and last name: {full_name!r}")
    first, rest = tokens[0], tokens[1:]
    # Without more information, everything after the first name is treated as surname,
    # except a single-letter token, which is a middle initial.
    middles = [t for t in rest if len(t) == 1]
    surname = [t for t in rest if len(t) > 1]
    return Name(first=first, last_parts=surname, middles=middles)


def parse_nal_owner(owner: str) -> list[Name]:
    """Parse a NAL owner field, 'LAST FIRST M & FIRST2 M2', into people.

    Returns an empty list for entity owners (LLC, trust, etc.); those are a
    'None' match by rule.
    """
    if not owner or NON_PERSON.search(fold(owner)):
        return []
    people: list[Name] = []
    last_seen: list[str] | None = None
    for chunk in JOINT_SPLIT.split(owner.upper()):
        toks = [t for t in fold(chunk).replace("-", " ").split() if t not in SUFFIXES]
        if not toks:
            continue
        if len(toks) == 1 and last_seen:
            people.append(Name(first=toks[0], last_parts=last_seen))  # "& JANE" shares surname
            continue
        last, first, rest = [toks[0]], toks[1] if len(toks) > 1 else "", toks[2:]
        middles = [t for t in rest if len(t) == 1]
        extra_last = [t for t in rest if len(t) > 1]
        people.append(Name(first=first, last_parts=last + extra_last, middles=middles))
        last_seen = last
    return people


def surname_overlap(a: Name, b: Name) -> bool:
    return bool(set(a.last_parts) & set(b.last_parts))


def same_person_name(candidate: Name, record: Name) -> str:
    """Compare a candidate to a record name.

    Returns 'conflict', 'no', 'name' (first+last agree, no middle info) or
    'name+middle' (middle name/initial also agrees).
    """
    if candidate.first != record.first or not surname_overlap(candidate, record):
        return "no"
    if candidate.middles and record.middles:
        if candidate.middles[0][0] != record.middles[0][0]:
            return "conflict"
        return "name+middle"
    return "name"


def person_key(full_name: str, firm_listed: str | None) -> str:
    return f"{parse_person(full_name).key()}|{fold(firm_listed or '')}"
