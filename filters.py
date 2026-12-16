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
    "fee:",
    "tuition",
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

# Phrases that negate a fee mention (e.g. "no tuition fee", "tuition fee waived", "fee: 0")
_FEE_NEGATION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bno\s+(?:tuition|program|programme|participation|registration|course)\s+fee", re.IGNORECASE),
    re.compile(r"\b(?:tuition|program|programme|participation|registration|course)\s+fee\s*(?:is\s*)?(?:waived|covered|free|€\s*0|0\s*€|0\s*eur)", re.IGNORECASE),
    re.compile(r"\bfee\s*:\s*(?:€\s*)?0(?:\.0+)?\s*(?:€|eur|usd|\$)?\b", re.IGNORECASE),
    re.compile(r"\bfree\s+of\s+(?:charge|tuition)", re.IGNORECASE),
    re.compile(r"\btuition[-\s]free\b", re.IGNORECASE),
    re.compile(r"\btuition\s+waiver\b", re.IGNORECASE),
]

# Positive funding phrases required for commercial catalogs like Summer Schools in Europe
FREE_OR_SCHOLARSHIP_MARKERS: tuple[str, ...] = (
    "fully funded",
    "fully-funded",
    "full scholarship",
    "tuition waiver",
    "free of charge",
)

_POSITIVE_COMPENSATION_WORDS: tuple[str, ...] = (
    "stipend",
    "salary",
    "grant",
    "allowance",
    "award",
    "remuneration",
    "gross",
    "net",
    "hourly",
    "per month",
    "/month",
    "/міс",
    "стипенд",
    "зарплат",
    "грант",
)

_FEE_AMOUNT_RE = re.compile(
    r"\b(?:fee|cost|costs|tuition|price)\s*:?\s*(?:€|\$|eur|usd)?\s*([1-9]\d*(?:[.,]\d+)?)",
    re.IGNORECASE,
)
_CURRENCY_AMOUNT_RE = re.compile(
    r"\b([1-9]\d{1,5}(?:[.,]\d+)?)\s*(?:eur|€|usd|\$)\b|(?:€|\$|eur|usd)\s*([1-9]\d{1,5}(?:[.,]\d+)?)\b",
    re.IGNORECASE,
)


def has_positive_fee_amount(text: str) -> tuple[bool, str]:
    """Return (True, match_str) if text specifies a fee/cost > 0 (e.g. 'Fee: 2725 EUR')."""
    cleaned = str(text or "")
    for pat in _FEE_NEGATION_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    m = _FEE_AMOUNT_RE.search(cleaned)
    if m:
        return True, m.group(0).strip()
    return False, ""


def is_student_paid_program(
    title: str,
    raw_description: str = "",
    url: str = "",
    organization: str = "",
    source_name: str = "",
    extra_text: str = "",
) -> tuple[bool, str]:
    """Return (is_student_paid, matched_marker) if program charges tuition/participation fees."""
    blob = " ".join(
        part
        for part in (title, raw_description, extra_text, organization, source_name)
        if part
    )
    cleaned = blob
    for pat in _FEE_NEGATION_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    cleaned_lower = cleaned.lower()
    blob_lower = blob.lower()
    url_lower = str(url or "").lower()

    # 1. Explicit fee > 0 (e.g. "Fee: 2725 EUR", "Cost: 500 EUR")
    has_fee, fee_match = has_positive_fee_amount(blob)
    if has_fee:
        return True, fee_match

    # 2. Explicit stop substrings (fee:, tuition, program fee, self-funded, etc.)
    for marker in STUDENT_PAID_MARKERS:
        if marker == "tuition" and any(
            k in blob_lower for k in ("fully funded", "fully-funded", "full scholarship", "tuition waiver")
        ):
            continue
        if marker in cleaned_lower:
            return True, marker

    # 3. Any currency amount near text WITHOUT salary/stipend/grant/allowance/award words
    if _CURRENCY_AMOUNT_RE.search(cleaned) and not any(
        pos in blob_lower for pos in _POSITIVE_COMPENSATION_WORDS
    ):
        # Avoid flagging obvious internship descriptions if not a school/course unless fee/cost context exists
        if any(
            ctx in blob_lower
            for ctx in ("summer school", "winter school", "course", "programme", "program", "university", "academy", "masaryk")
        ):
            return True, "currency_amount_without_stipend"

    # 4. Domain / source rule for summerschoolsineurope.eu
    is_summer_schools_catalog = (
        "summerschoolsineurope.eu" in url_lower
        or "summer schools in europe" in blob_lower
    )
    if is_summer_schools_catalog:
        if not any(m in blob_lower for m in FREE_OR_SCHOLARSHIP_MARKERS):
            return True, "summerschoolsineurope_without_confirmed_scholarship"

    return False, ""


def pre_llm_filter(
    title: str,
    raw_description: str = "",
    url: str = "",
    organization: str = "",
    source_name: str = "",
) -> tuple[bool, str]:
    """Return (passed, reject_reason). Filters irrelevant or student-paid listings before Gemini."""
    title_clean = str(title or "").strip()
    title_lower = title_clean.lower()

    for label, pattern in _WORD_REJECT_PATTERNS:
        if pattern.search(title_clean):
            return False, f"pre_llm_title_reject:{label}"

    for phrase in _PHRASE_REJECT_MARKERS:
        if phrase in title_lower:
            return False, f"pre_llm_title_reject:{phrase}"

    paid_by_student, marker = is_student_paid_program(
        title=title_clean,
        raw_description=str(raw_description or "")[:1500],
        url=url,
        organization=organization,
        source_name=source_name,
    )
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
