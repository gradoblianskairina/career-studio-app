"""Fast Pre-LLM filter and stipend extraction helpers (zero API cost)."""

from __future__ import annotations

import re

# Single-word markers matched with word boundaries so e.g. 'Lead' does not match 'Leadership'
_WORD_REJECT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PhD", re.compile(r"\bph\.?d\.?\b", re.IGNORECASE)),
    ("Postdoc", re.compile(r"\bpost-?doc(?:toral)?\b", re.IGNORECASE)),
    ("Doctoral", re.compile(r"\bdoctoral\b", re.IGNORECASE)),
    ("Senior", re.compile(r"\bsenior\b", re.IGNORECASE)),
    ("Lead", re.compile(r"\blead\b", re.IGNORECASE)),
    ("Director", re.compile(r"\bdirector\b", re.IGNORECASE)),
    ("Principal", re.compile(r"\bprincipal\b", re.IGNORECASE)),
]

# Multi-word phrase markers matched case-insensitively
_PHRASE_REJECT_MARKERS: list[str] = [
    "head of",
    "for ngos",
    "for organizations",
    "for organisations",
    "for legal entities",
    "startup competition",
    "for teams",
    "for startups",
    "student startups",
]


def pre_llm_filter(title: str, raw_description: str = "") -> tuple[bool, str]:
    """Return (passed, reject_reason). Filters clearly irrelevant titles before calling Gemini."""
    title_clean = str(title or "").strip()
    title_lower = title_clean.lower()

    for label, pattern in _WORD_REJECT_PATTERNS:
        if pattern.search(title_clean):
            return False, f"pre_llm_title_reject:{label}"

    for phrase in _PHRASE_REJECT_MARKERS:
        if phrase in title_lower:
            return False, f"pre_llm_title_reject:{phrase}"

    # Also catch explicit non-individual phrases in the first 300 chars of description
    desc_head = str(raw_description or "")[:300].lower()
    for phrase in ("for legal entities", "for ngos", "for organizations", "startup competition"):
        if phrase in desc_head:
            return False, f"pre_llm_desc_reject:{phrase}"

    return True, ""


def extract_stipend_eur(text: str) -> float:
    """Estimate monthly stipend/salary in EUR from raw text (0 if unpaid/unknown, 1000 if fully funded)."""
    blob = str(text or "").strip()
    if not blob:
        return 0.0
    lower = blob.lower()

    if any(w in lower for w in ("unpaid", "неоплачуван", "voluntary without stipend", "no remuneration")):
        return 0.0

    # Match amounts like €650, €1,200, 1200 EUR, 850€/міс, 900 eur
    matches = re.findall(
        r"(?:€|eur\s*)\s*(\d{2,5}(?:[.,]\d{1,3})?)|(\d{2,5}(?:[.,]\d{1,3})?)\s*(?:€|eur\b|євро)",
        lower,
    )
    amounts: list[float] = []
    for g1, g2 in matches:
        raw_num = (g1 or g2).replace(",", "")
        try:
            val = float(raw_num)
            if 50 <= val <= 15000:
                amounts.append(val)
        except ValueError:
            continue

    if amounts:
        # Handle combined stipends like "€720/міс + €400"
        if "+" in blob and len(amounts) >= 2 and sum(amounts[:2]) <= 6000:
            return round(sum(amounts[:2]), 2)
        return round(max(amounts), 2)

    if any(
        k in lower
        for k in (
            "fully funded",
            "fully-funded",
            "повне фінансування",
            "повне покриття",
            "all expenses covered",
            "full scholarship",
            "full grant",
        )
    ):
        return 1000.0

    return 0.0
