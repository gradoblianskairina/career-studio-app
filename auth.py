"""Authentication helpers: 14-day signed browser cookie, password verification & reset."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from config import LOCAL_FALLBACK_PASSWORD, SECRETS_PATH, get_secret

COOKIE_NAME = "career_studio_auth"
COOKIE_MAX_AGE_DAYS = 14
COOKIE_MAX_AGE_SEC = COOKIE_MAX_AGE_DAYS * 24 * 3600


def hash_password(password: str, salt_hex: str | None = None) -> str:
    """Create a salted PBKDF2-SHA256 hash string (`pbkdf2_sha256$<salt>$<digest>`)."""
    salt = bytes.fromhex(salt_hex) if salt_hex else os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def verify_password_hash(password: str, stored: str) -> bool:
    """Verify password against a PBKDF2 hash produced by `hash_password`."""
    try:
        scheme, salt_hex, expected_hex = stored.split("$", 2)
        if scheme != "pbkdf2_sha256":
            return False
        candidate = hash_password(password, salt_hex=salt_hex)
        return hmac.compare_digest(candidate, stored)
    except Exception:
        return False


def get_signing_secret(db: Any | None = None) -> str:
    """Derive a stable HMAC signing secret tied to the active password."""
    override_hash = db.get_password_override_hash() if db is not None else None
    active_pw_part = override_hash or str(get_secret("APP_PASSWORD") or LOCAL_FALLBACK_PASSWORD)
    gemini_part = str(get_secret("GEMINI_API_KEY") or "career-studio-local-salt")
    return hashlib.sha256(f"{active_pw_part}::{gemini_part}".encode("utf-8")).hexdigest()


def verify_user_password(entered: str, db: Any | None = None) -> bool:
    """Check password against Google Sheets/SQLite override first, then st.secrets."""
    if db is not None:
        override_hash = db.get_password_override_hash()
        if override_hash:
            return verify_password_hash(entered, override_hash)
    configured = get_secret("APP_PASSWORD")
    expected = str(configured) if configured else LOCAL_FALLBACK_PASSWORD
    return hmac.compare_digest(entered, expected)


def verify_owner_master_key(entered_key: str) -> bool:
    """Verify owner identity using GEMINI_API_KEY as master recovery key."""
    configured_key = str(get_secret("GEMINI_API_KEY") or "").strip()
    if not configured_key or not entered_key.strip():
        return False
    return hmac.compare_digest(entered_key.strip(), configured_key)


def create_auth_cookie_token(signing_secret: str, ttl_sec: int = COOKIE_MAX_AGE_SEC) -> str:
    """Create signed expiration token `<exp_ts>.<hmac_sha256>`."""
    exp_ts = int(time.time()) + int(ttl_sec)
    payload = str(exp_ts)
    sig = hmac.new(
        signing_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{sig}"


def validate_auth_cookie_token(token: str, signing_secret: str) -> bool:
    """Validate signature and expiry of an auth cookie token."""
    raw = str(token or "").strip()
    if "." not in raw:
        return False
    payload, sig = raw.split(".", 1)
    if not payload.isdigit():
        return False
    if int(payload) <= int(time.time()):
        return False
    expected_sig = hmac.new(
        signing_secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(sig, expected_sig)


def read_auth_cookie() -> str:
    """Safely read auth cookie from `st.context.cookies`."""
    try:
        return str(st.context.cookies.get(COOKIE_NAME, "") or "")
    except Exception:
        return ""


def inject_set_cookie_js(token: str) -> None:
    """Persist auth cookie for 14 days via parent document.cookie."""
    safe_token = json.dumps(token)
    safe_name = json.dumps(COOKIE_NAME)
    html = f"""
    <script>
    (function() {{
        const cStr = {safe_name} + "=" + encodeURIComponent({safe_token}) + "; path=/; max-age={COOKIE_MAX_AGE_SEC}; SameSite=Lax";
        try {{
            window.parent.document.cookie = cStr;
        }} catch (e) {{
            document.cookie = cStr;
        }}
    }})();
    </script>
    """
    components.html(html, height=0, width=0)


def inject_clear_cookie_js() -> None:
    """Remove auth cookie immediately on logout."""
    safe_name = json.dumps(COOKIE_NAME)
    html = f"""
    <script>
    (function() {{
        const cStr = {safe_name} + "=; path=/; max-age=0; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax";
        try {{
            window.parent.document.cookie = cStr;
        }} catch (e) {{
            document.cookie = cStr;
        }}
    }})();
    </script>
    """
    components.html(html, height=0, width=0)


def update_local_secrets_password(new_password: str) -> bool:
    """Update APP_PASSWORD inside local .streamlit/secrets.toml when writable."""
    if not SECRETS_PATH.exists():
        return False
    try:
        content = SECRETS_PATH.read_text(encoding="utf-8")
        encoded_line = f"APP_PASSWORD = {json.dumps(new_password)}"
        if re.search(r"(?m)^APP_PASSWORD\s*=.*$", content):
            updated = re.sub(r"(?m)^APP_PASSWORD\s*=.*$", encoded_line, content, count=1)
        else:
            updated = f"{encoded_line}\n{content}"
        SECRETS_PATH.write_text(updated, encoding="utf-8")
        return True
    except Exception:
        return False


def change_password(new_password: str, db: Any | None = None) -> tuple[bool, str]:
    """Persist new password hash in DB (Google Sheets/SQLite) and local secrets.toml."""
    if len(new_password) < 4:
        return False, "Пароль має містити щонайменше 4 символи."
    pw_hash = hash_password(new_password)
    saved_to_db = False
    if db is not None:
        db.save_password_override_hash(pw_hash)
        saved_to_db = True
    saved_to_secrets = update_local_secrets_password(new_password)

    if saved_to_db and saved_to_secrets:
        return True, "Пароль оновлено в базі налаштувань та локальному `secrets.toml`."
    if saved_to_db:
        return True, "Пароль оновлено в базі налаштувань (пріоритет над дефолтним)."
    if saved_to_secrets:
        return True, "Пароль оновлено в локальному `secrets.toml`."
    return False, "Не вдалося зберегти новий пароль."
