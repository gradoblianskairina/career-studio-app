"""Configuration constants and safe st.secrets accessors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SQLITE_DB_PATH = DATA_DIR / "career_studio.db"
SECRETS_PATH = BASE_DIR / ".streamlit" / "secrets.toml"

DEFAULT_GOOGLE_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/1NUHrY0g-N64qPdLd8q13mJOb3RZDiwIgk2yC8nz2IHA/edit"
)

# Активний виключно коли APP_PASSWORD не налаштований у .streamlit/secrets.toml
LOCAL_FALLBACK_PASSWORD = "demo1234"

# Gemini Free Tier моделі та контролер лімітів
MODEL_LITE = "gemini-3.5-flash-lite"
LITE_RPM = 15
LITE_RPD = 500
LITE_DELAY_SEC = 4.5
MAX_NEW_PER_SOURCE = 25
MAX_NEW_PER_SYNC = 120
FEED_PAGE_SIZE = 20
DEFAULT_AUTO_HIDE_THRESHOLD = 35

MODEL_HYDROGEN = "gemini-4-hydrogen"
HYDROGEN_RPM = 5
HYDROGEN_RPD = 20
HYDROGEN_DELAY_SEC = 13.0

MODEL_FALLBACK = "gemini-3.8-flash"
FALLBACK_RPD = 20
FALLBACK_WAIT_SEC = 5.0

# Доступні варіанти для профілю пошуку
ACADEMIC_YEARS = [
    "1st Year Bachelor",
    "2nd Year Bachelor",
    "3rd Year Bachelor",
    "4th Year Bachelor",
    "Master's Student",
]

TARGET_SEASONS = ["Зима", "Весна", "Літо", "Осінь"]

DEFAULT_TOPICS = [
    "International Relations",
    "Economics",
    "Development",
    "EU Policy",
    "Erasmus+",
]

DEFAULT_FORMATS = [
    "Очно Литва",
    "Очно ЄС / Erasmus+",
    "Онлайн",
]
FORMAT_OPTIONS = DEFAULT_FORMATS

DEFAULT_OPPORTUNITY_TYPES = [
    "Стажування",
    "Робота",
    "Семінар",
    "Грант",
]
OPPORTUNITY_TYPES = DEFAULT_OPPORTUNITY_TYPES

OPPORTUNITY_STATUSES = [
    "new",
    "in_progress",
    "applied",
    "additional_req",
    "interview",
    "offer",
    "rejected",
    "ignored",
]

TRACKER_STATUS_LABELS = {
    "applied": "Відправлено",
    "additional_req": "Запросили доп. документи",
    "interview": "Інтерв'ю",
    "offer": "Оффер",
    "rejected": "Відмова",
}


def _read_secrets_mapping() -> dict[str, Any]:
    """Safely read st.secrets without raising if secrets.toml is missing."""
    try:
        return dict(st.secrets)
    except Exception:
        return {}


def get_secret(key: str, default: Any = None) -> Any:
    """Return a top-level secret from st.secrets or default."""
    secrets_map = _read_secrets_mapping()
    val = secrets_map.get(key, default)
    if isinstance(val, str):
        val = val.strip()
        return val if val else default
    return val if val is not None else default


def get_gcp_service_account() -> dict[str, Any] | None:
    """Return [gcp_service_account] dict if configured and non-placeholder."""
    secrets_map = _read_secrets_mapping()
    raw = secrets_map.get("gcp_service_account")
    if not raw:
        return None
    try:
        creds = dict(raw)
    except Exception:
        return None
    private_key = str(creds.get("private_key", ""))
    client_email = str(creds.get("client_email", ""))
    if (
        not private_key
        or not client_email
        or "YOUR_PRIVATE_KEY_HERE" in private_key
        or "your-gcp-project-id" in client_email
    ):
        return None
    return creds


def has_app_password() -> bool:
    """Check whether APP_PASSWORD is explicitly configured in st.secrets."""
    return bool(get_secret("APP_PASSWORD"))


def has_gemini_key() -> bool:
    """Check whether GEMINI_API_KEY is configured in st.secrets."""
    return bool(get_secret("GEMINI_API_KEY"))


def has_gsheets_config() -> bool:
    """Check whether Google Sheets URL and valid service account credentials exist."""
    sheet_url = get_secret("GOOGLE_SHEET_URL")
    return bool(sheet_url and get_gcp_service_account())
