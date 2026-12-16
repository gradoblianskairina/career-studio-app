"""Fast Pre-LLM filter, student-paid program blocker, and stipend extraction helpers (zero API cost)."""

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

# Stop-phrases indicating the student/participant must pay to attend
STUDENT_PAID_MARKERS: list[str] = [
    "tuition fee",
    "program fee",
    "programme fee",
    "participation fee",
    "registration fee",
    "course fee",
    "self-funded",
    "self funded",
    "self-financed",
    "self financed",
    "fee-paying",
    "fee paying",
    "tuition-based",
    "costs €",
    "costs eur",
    "fee: €",
    "fee: eur",
    "pay to participate",
    "paid by participant",
]

# Phrases that negate a fee mention (e.g. "no tuition fee", "tuition fee waived")
_FEE_NEGATION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bno\s+(?:tuition|program|programme|participation|registration|course)\s+fee", re.IGNORECASE),
    re.compile(r"\b(?:tuition|program|programme|participation|registration|course)\s+fee\s*(?:is\s*)?(?:waived|covered|free|€\s*0|0\s*€|0\s*eur)", re.IGNORECASE),
    re.compile(r"\bfree\s+of\s+(?:charge|tuition)", re.IGNORECASE),
    re.compile(r"\btuition[-\s]free\b", re.IGNORECASE),
    re.compile(r"\btuition\s+waiver\b", re.IGNORECASE),
]

# Positive funding phrases required for commercial catalogs like Summer Schools in Europe
FREE_OR_SCHOLARSHIP_MARKERS: tuple[str, ...] = (
    "scholarship",
    "fully funded",
    "fully-funded",
    "tuition waiver",
    "free of charge",
)


def is_student_paid_program(title: str, raw_description: str = "") -> tuple[bool, str]:
    """Return (is_student_paid, matched_marker) if program charges tuition/participation fees."""
    blob = f"{title or ''} {raw_description or ''}"
    cleaned = blob
    for pat in _FEE_NEGATION_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    cleaned_lower = cleaned.lower()

    for marker in STUDENT_PAID_MARKERS:
        if marker in cleaned_lower:
            return True, marker

    # Catch standalone "tuition" when no scholarship/waiver is present
    if re.search(r"\btuition\b", cleaned_lower) and not any(
        k in blob.lower() for k in ("fully funded", "fully-funded", "full scholarship", "tuition waiver")
    ):
        return True, "tuition"

    return False, ""


def pre_llm_filter(title: str, raw_description: str = "") -> tuple[bool, str]:
    """Return (passed, reject_reason). Filters irrelevant or student-paid listings before Gemini."""
    title_clean = str(title or "").strip()
    title_lower = title_clean.lower()

    for label, pattern in _WORD_REJECT_PATTERNS:
        if pattern.search(title_clean):
            return False, f"pre_llm_title_reject:{label}"

    for phrase in _PHRASE_REJECT_MARKERS:
        if phrase in title_lower:
            return False, f"pre_llm_title_reject:{phrase}"

    paid_by_student, marker = is_student_paid_program(title_clean, str(raw_description or "")[:1200])
    if paid_by_student:
        return False, f"pre_llm_student_paid_reject:{marker}"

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

    if any(w in lower for w in ("unpaid", "неоплачуван", "voluntary without stipend", "no remuneration", "без виплат")):
        return 0.0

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


def infer_funding_type(stipend_eur: float, is_paid_text: str = "") -> str:
    """Infer funding_type ('paid', 'fully_funded', or 'free_unpaid')."""
    low = str(is_paid_text or "").lower()
    if any(
        k in low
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
        return "fully_funded"
    if stipend_eur > 0:
        return "paid"
    if any(w in low for w in ("unpaid", "неоплачуван", "без виплат", "не вказано", "платно для учасника")):
        return "free_unpaid"
    if re.search(r"\bpaid\b", low) or any(
        k in low for k in ("так", "стипенд", "грант", "оплачуван", "stipend", "salary", "€", "eur")
    ):
        return "paid"
    return "free_unpaid"
