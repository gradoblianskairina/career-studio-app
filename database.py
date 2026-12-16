"""Database layer supporting Google Sheets (gspread) with safe local SQLite fallback."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

import gspread
from google.oauth2.service_account import Credentials

from config import (
    DEFAULT_AUTO_HIDE_THRESHOLD,
    DEFAULT_FORMATS,
    DEFAULT_OPPORTUNITY_TYPES,
    DEFAULT_TOPICS,
    SQLITE_DB_PATH,
    get_gcp_service_account,
    get_secret,
)
from filters import extract_stipend_eur, infer_funding_type, is_student_paid_program

SHEET_SCHEMAS: dict[str, list[str]] = {
    "opportunities": [
        "id",
        "url",
        "source_name",
        "title",
        "organization",
        "opp_type",
        "format_location",
        "is_paid",
        "deadline",
        "raw_description",
        "ai_summary",
        "ai_requirements_json",
        "ai_score",
        "status",
        "created_at",
        "stipend_eur_monthly",
        "is_favorite",
        "funding_type",
    ],
    "applications": [
        "id",
        "opportunity_id",
        "title",
        "organization",
        "draft_letter",
        "applied_date",
        "response_received",
        "response_notes",
        "additional_requests",
        "conditions_notes",
        "checklist_json",
    ],
    "search_settings": [
        "academic_year",
        "target_season",
        "topics",
        "formats",
        "opportunity_types",
        "extra_settings_json",
    ],
    "user_profile": [
        "cv_text",
        "style_samples",
        "updated_at",
    ],
    "sync_logs": [
        "source_name",
        "run_date",
        "new_found_count",
        "stopped_reason",
    ],
}

GSHEET_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_json_field(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return default


def _to_json_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


class SQLiteBackend:
    """Local SQLite database mirroring the 5 Google Sheets tables."""

    def __init__(self, db_path: Path = SQLITE_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS opportunities (
                    id TEXT PRIMARY KEY,
                    url TEXT UNIQUE NOT NULL,
                    source_name TEXT,
                    title TEXT,
                    organization TEXT,
                    opp_type TEXT,
                    format_location TEXT,
                    is_paid TEXT,
                    deadline TEXT,
                    raw_description TEXT,
                    ai_summary TEXT,
                    ai_requirements_json TEXT,
                    ai_score INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'new',
                    created_at TEXT,
                    stipend_eur_monthly REAL DEFAULT 0,
                    is_favorite TEXT DEFAULT 'FALSE',
                    funding_type TEXT DEFAULT ''
                )
                """
            )
            opp_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(opportunities)").fetchall()
            }
            if "stipend_eur_monthly" not in opp_cols:
                conn.execute("ALTER TABLE opportunities ADD COLUMN stipend_eur_monthly REAL DEFAULT 0")
            if "is_favorite" not in opp_cols:
                conn.execute("ALTER TABLE opportunities ADD COLUMN is_favorite TEXT DEFAULT 'FALSE'")
            if "funding_type" not in opp_cols:
                conn.execute("ALTER TABLE opportunities ADD COLUMN funding_type TEXT DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    id TEXT PRIMARY KEY,
                    opportunity_id TEXT,
                    title TEXT,
                    organization TEXT,
                    draft_letter TEXT,
                    applied_date TEXT,
                    response_received TEXT,
                    response_notes TEXT,
                    additional_requests TEXT,
                    conditions_notes TEXT,
                    checklist_json TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_settings (
                    academic_year TEXT,
                    target_season TEXT,
                    topics TEXT,
                    formats TEXT,
                    opportunity_types TEXT,
                    extra_settings_json TEXT DEFAULT '{}'
                )
                """
            )
            cur_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(search_settings)").fetchall()
            }
            if "extra_settings_json" not in cur_cols:
                conn.execute(
                    "ALTER TABLE search_settings ADD COLUMN extra_settings_json TEXT DEFAULT '{}'"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_profile (
                    cv_text TEXT,
                    style_samples TEXT,
                    updated_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_logs (
                    source_name TEXT,
                    run_date TEXT,
                    new_found_count INTEGER,
                    stopped_reason TEXT
                )
                """
            )
            conn.commit()

    def get_all_rows(self, table: str) -> list[dict[str, Any]]:
        cols = SHEET_SCHEMAS[table]
        with closing(self._connect()) as conn:
            cur = conn.execute(f"SELECT {', '.join(cols)} FROM {table}")
            return [dict(row) for row in cur.fetchall()]

    def insert_row(self, table: str, record: dict[str, Any]) -> bool:
        cols = SHEET_SCHEMAS[table]
        values = [record.get(col, "") for col in cols]
        placeholders = ", ".join(["?"] * len(cols))
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                    values,
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def update_row_by_key(
        self, table: str, key_col: str, key_val: str, updates: dict[str, Any]
    ) -> bool:
        valid_cols = set(SHEET_SCHEMAS[table])
        filtered = {k: v for k, v in updates.items() if k in valid_cols}
        if not filtered:
            return False
        assignments = ", ".join([f"{col} = ?" for col in filtered])
        params = list(filtered.values()) + [key_val]
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"UPDATE {table} SET {assignments} WHERE {key_col} = ?",
                params,
            )
            return cur.rowcount > 0

    def replace_single_row(self, table: str, record: dict[str, Any]) -> None:
        cols = SHEET_SCHEMAS[table]
        values = [record.get(col, "") for col in cols]
        placeholders = ", ".join(["?"] * len(cols))
        with closing(self._connect()) as conn, conn:
            conn.execute(f"DELETE FROM {table}")
            conn.execute(
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                values,
            )

    def delete_rows_by_key(
        self, table: str, key_col: str, key_vals: list[str]
    ) -> int:
        if not key_vals:
            return 0
        placeholders = ", ".join(["?"] * len(key_vals))
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                f"DELETE FROM {table} WHERE {key_col} IN ({placeholders})",
                list(key_vals),
            )
            return int(cur.rowcount or 0)


class GoogleSheetsBackend:
    """Google Sheets backend using gspread + service account credentials."""

    def __init__(self, sheet_url: str, service_account_info: dict[str, Any]) -> None:
        creds = Credentials.from_service_account_info(
            service_account_info, scopes=GSHEET_SCOPES
        )
        self.client = gspread.authorize(creds)
        self.spreadsheet = self.client.open_by_url(sheet_url)
        self.worksheets: dict[str, gspread.Worksheet] = {}
        self._ensure_worksheets()

    def _ensure_worksheets(self) -> None:
        existing = {ws.title: ws for ws in self.spreadsheet.worksheets()}
        for name, headers in SHEET_SCHEMAS.items():
            if name in existing:
                ws = existing[name]
                if ws.col_count < len(headers):
                    ws.add_cols(len(headers) - ws.col_count)
                current_headers = ws.row_values(1)
                if current_headers != headers:
                    ws.update(values=[headers], range_name="A1")
            else:
                ws = self.spreadsheet.add_worksheet(
                    title=name, rows=1000, cols=max(len(headers), 10)
                )
                ws.update(values=[headers], range_name="A1")
            self.worksheets[name] = ws

    def get_all_rows(self, table: str) -> list[dict[str, Any]]:
        ws = self.worksheets[table]
        headers = SHEET_SCHEMAS[table]
        values = ws.get_all_values()
        if len(values) <= 1:
            return []
        rows: list[dict[str, Any]] = []
        for raw_row in values[1:]:
            if not any(cell.strip() for cell in raw_row):
                continue
            padded = raw_row + [""] * (len(headers) - len(raw_row))
            rows.append({col: padded[idx] for idx, col in enumerate(headers)})
        return rows

    def insert_row(self, table: str, record: dict[str, Any]) -> bool:
        ws = self.worksheets[table]
        headers = SHEET_SCHEMAS[table]
        if table == "opportunities":
            existing_urls = {r.get("url", "").strip() for r in self.get_all_rows(table)}
            if str(record.get("url", "")).strip() in existing_urls:
                return False
        row_values = [str(record.get(col, "")) for col in headers]
        ws.append_row(row_values, value_input_option="USER_ENTERED")
        return True

    def update_row_by_key(
        self, table: str, key_col: str, key_val: str, updates: dict[str, Any]
    ) -> bool:
        ws = self.worksheets[table]
        headers = SHEET_SCHEMAS[table]
        key_idx = headers.index(key_col)
        values = ws.get_all_values()
        for row_num, raw_row in enumerate(values[1:], start=2):
            current_key = raw_row[key_idx] if key_idx < len(raw_row) else ""
            if str(current_key).strip() == str(key_val).strip():
                padded = raw_row + [""] * (len(headers) - len(raw_row))
                for col, val in updates.items():
                    if col in headers:
                        padded[headers.index(col)] = str(val)
                end_cell = gspread.utils.rowcol_to_a1(row_num, len(headers))
                ws.update(
                    values=[padded[: len(headers)]],
                    range_name=f"A{row_num}:{end_cell}",
                )
                return True
        return False

    def replace_single_row(self, table: str, record: dict[str, Any]) -> None:
        ws = self.worksheets[table]
        headers = SHEET_SCHEMAS[table]
        row_values = [str(record.get(col, "")) for col in headers]
        ws.clear()
        ws.update(values=[headers, row_values], range_name="A1")

    def delete_rows_by_key(
        self, table: str, key_col: str, key_vals: list[str]
    ) -> int:
        if not key_vals:
            return 0
        ws = self.worksheets[table]
        headers = SHEET_SCHEMAS[table]
        key_idx = headers.index(key_col)
        target_set = {str(v).strip() for v in key_vals}
        values = ws.get_all_values()
        rows_to_delete = [
            row_num
            for row_num, raw_row in enumerate(values[1:], start=2)
            if (raw_row[key_idx].strip() if key_idx < len(raw_row) else "") in target_set
        ]
        if not rows_to_delete:
            return 0
        # For large batches, rewrite sheet atomically to avoid quota & row-shift issues;
        # for small batches, delete strictly in reverse index order (bottom to top).
        if len(rows_to_delete) > 5:
            row_num_set = set(rows_to_delete)
            kept_rows = [
                (raw_row + [""] * (len(headers) - len(raw_row)))[: len(headers)]
                for row_num, raw_row in enumerate(values[1:], start=2)
                if row_num not in row_num_set
            ]
            ws.clear()
            ws.update(values=[headers] + kept_rows, range_name="A1")
        else:
            for row_num in reversed(rows_to_delete):
                ws.delete_rows(row_num)
        return len(rows_to_delete)


class DatabaseManager:
    """Unified high-level repository for all 5 tables/sheets."""

    CACHE_TTL_SEC = 45.0

    def __init__(self, force_sqlite: bool = False, sqlite_path: Path | None = None) -> None:
        self.backend_mode = "sqlite"
        self.backend_note = "Локальна SQLite база (secrets.toml для Google Sheets ще не налаштований)"
        self.backend: SQLiteBackend | GoogleSheetsBackend
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

        sheet_url = None if force_sqlite else get_secret("GOOGLE_SHEET_URL")
        sa_info = None if force_sqlite else get_gcp_service_account()

        if sheet_url and sa_info:
            try:
                self.backend = GoogleSheetsBackend(sheet_url, sa_info)
                self.backend_mode = "gsheets"
                self.backend_note = "Підключено до Google Sheets"
            except Exception as exc:
                self.backend = SQLiteBackend(sqlite_path or SQLITE_DB_PATH)
                self.backend_mode = "sqlite"
                self.backend_note = (
                    f"Помилка підключення Google Sheets ({exc}); активовано локальний fallback SQLite"
                )
        else:
            self.backend = SQLiteBackend(sqlite_path or SQLITE_DB_PATH)

        self.seed_demo_data_if_empty()

    def _get_rows_cached(self, table: str) -> list[dict[str, Any]]:
        now = time.monotonic()
        cached = self._cache.get(table)
        if cached and (now - cached[0]) < self.CACHE_TTL_SEC:
            return cached[1]
        rows = self.backend.get_all_rows(table)
        self._cache[table] = (now, rows)
        return rows

    def _invalidate(self, table: str | None = None) -> None:
        if table is None:
            self._cache.clear()
        else:
            self._cache.pop(table, None)

    # ------------------------------------------------------------------
    # Opportunities
    # ------------------------------------------------------------------
    def get_existing_urls(self) -> set[str]:
        rows = self._get_rows_cached("opportunities")
        return {str(r.get("url", "")).strip() for r in rows if str(r.get("url", "")).strip()}

    def get_opportunities(self, include_ignored: bool = True) -> list[dict[str, Any]]:
        rows = self._get_rows_cached("opportunities")
        parsed: list[dict[str, Any]] = []
        for r in rows:
            status = str(r.get("status") or "new").strip()
            if not include_ignored and status == "ignored":
                continue
            item = dict(r)
            try:
                item["ai_score"] = int(float(r.get("ai_score") or 0))
            except (TypeError, ValueError):
                item["ai_score"] = 0
            raw_stipend = r.get("stipend_eur_monthly")
            try:
                stipend_val = float(raw_stipend) if raw_stipend not in (None, "") else 0.0
            except (TypeError, ValueError):
                stipend_val = 0.0
            if stipend_val <= 0:
                stipend_val = extract_stipend_eur(str(r.get("is_paid") or ""))
            item["stipend_eur_monthly"] = stipend_val
            raw_ft = str(r.get("funding_type") or "").strip().lower()
            if raw_ft in ("paid", "fully_funded", "free_unpaid"):
                item["funding_type"] = raw_ft
            else:
                item["funding_type"] = infer_funding_type(
                    stipend_val, str(r.get("is_paid") or "")
                )
            item["is_favorite"] = str(r.get("is_favorite") or "").strip().lower() in (
                "true",
                "1",
                "yes",
                "так",
            )
            item["ai_requirements"] = _parse_json_field(
                r.get("ai_requirements_json"), {}
            )
            parsed.append(item)
        return parsed

    def get_opportunity_by_id(self, opp_id: str) -> dict[str, Any] | None:
        for opp in self.get_opportunities(include_ignored=True):
            if str(opp.get("id")) == str(opp_id):
                return opp
        return None

    def add_opportunity(self, data: dict[str, Any]) -> str | None:
        url = str(data.get("url", "")).strip()
        if not url:
            return None
        if url in self.get_existing_urls():
            return None

        opp_id = str(data.get("id") or uuid.uuid4().hex[:10])
        req_json = _to_json_str(data.get("ai_requirements_json") or {})
        record = {
            "id": opp_id,
            "url": url,
            "source_name": str(data.get("source_name") or "Manual"),
            "title": str(data.get("title") or "Untitled Opportunity"),
            "organization": str(data.get("organization") or "Unknown Organization"),
            "opp_type": str(data.get("opp_type") or "Стажування"),
            "format_location": str(data.get("format_location") or "Онлайн"),
            "is_paid": str(data.get("is_paid") or "Не вказано"),
            "deadline": str(data.get("deadline") or ""),
            "raw_description": str(data.get("raw_description") or ""),
            "ai_summary": str(data.get("ai_summary") or ""),
            "ai_requirements_json": req_json,
            "ai_score": int(data.get("ai_score") or 0),
            "status": str(data.get("status") or "new"),
            "created_at": str(data.get("created_at") or _now_iso()),
            "stipend_eur_monthly": float(
                data.get("stipend_eur_monthly")
                if data.get("stipend_eur_monthly") not in (None, "")
                else extract_stipend_eur(str(data.get("is_paid") or ""))
            ),
            "is_favorite": "TRUE" if bool(data.get("is_favorite", False)) else "FALSE",
            "funding_type": str(
                data.get("funding_type")
                or infer_funding_type(
                    float(data.get("stipend_eur_monthly") or 0),
                    str(data.get("is_paid") or ""),
                )
            ),
        }
        inserted = self.backend.insert_row("opportunities", record)
        if inserted:
            self._invalidate("opportunities")
        return opp_id if inserted else None

    def update_opportunity(self, opp_id: str, updates: dict[str, Any]) -> bool:
        payload = dict(updates)
        if "ai_requirements_json" in payload and not isinstance(
            payload["ai_requirements_json"], str
        ):
            payload["ai_requirements_json"] = _to_json_str(
                payload["ai_requirements_json"]
            )
        if "is_favorite" in payload and isinstance(payload["is_favorite"], bool):
            payload["is_favorite"] = "TRUE" if payload["is_favorite"] else "FALSE"
        ok = self.backend.update_row_by_key("opportunities", "id", opp_id, payload)
        if ok:
            self._invalidate("opportunities")
        return ok

    def cleanup_student_paid_opportunities(self) -> tuple[int, list[str]]:
        """Remove existing opportunities that charge tuition/participation/program fees."""
        self._invalidate("opportunities")
        all_opps = self.get_opportunities(include_ignored=True)
        to_delete_ids: list[str] = []
        removed_titles: list[str] = []
        for opp in all_opps:
            title = str(opp.get("title") or "")
            desc_blob = " ".join(
                [
                    str(opp.get("is_paid") or ""),
                    str(opp.get("ai_summary") or ""),
                    str(opp.get("raw_description") or ""),
                    str(opp.get("ai_requirements_json") or ""),
                ]
            )
            is_paid_flag, _marker = is_student_paid_program(
                title=title,
                raw_description=desc_blob,
                url=str(opp.get("url") or ""),
                organization=str(opp.get("organization") or ""),
                source_name=str(opp.get("source_name") or ""),
            )
            if is_paid_flag:
                to_delete_ids.append(str(opp["id"]))
                removed_titles.append(title or str(opp.get("url") or opp["id"]))
        if not to_delete_ids:
            return 0, []
        removed = self.backend.delete_rows_by_key("opportunities", "id", to_delete_ids)
        self._invalidate("opportunities")
        return removed, removed_titles[:removed] if removed < len(removed_titles) else removed_titles

    # ------------------------------------------------------------------
    # Applications
    # ------------------------------------------------------------------
    def get_applications(self) -> list[dict[str, Any]]:
        rows = self._get_rows_cached("applications")
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["checklist"] = _parse_json_field(r.get("checklist_json"), [])
            result.append(item)
        return result

    def get_application_by_opportunity(self, opp_id: str) -> dict[str, Any] | None:
        for app_row in self.get_applications():
            if str(app_row.get("opportunity_id")) == str(opp_id):
                return app_row
        return None

    def upsert_application(self, opp_id: str, data: dict[str, Any]) -> str:
        existing = self.get_application_by_opportunity(opp_id)
        payload = dict(data)
        if "checklist" in payload and "checklist_json" not in payload:
            payload["checklist_json"] = _to_json_str(payload.pop("checklist"))
        elif "checklist_json" in payload and not isinstance(
            payload["checklist_json"], str
        ):
            payload["checklist_json"] = _to_json_str(payload["checklist_json"])

        if existing:
            self.backend.update_row_by_key(
                "applications", "id", existing["id"], payload
            )
            self._invalidate("applications")
            return str(existing["id"])

        app_id = str(payload.get("id") or uuid.uuid4().hex[:10])
        record = {
            "id": app_id,
            "opportunity_id": opp_id,
            "title": str(payload.get("title") or ""),
            "organization": str(payload.get("organization") or ""),
            "draft_letter": str(payload.get("draft_letter") or ""),
            "applied_date": str(payload.get("applied_date") or ""),
            "response_received": str(payload.get("response_received") or "Ні"),
            "response_notes": str(payload.get("response_notes") or ""),
            "additional_requests": str(payload.get("additional_requests") or ""),
            "conditions_notes": str(payload.get("conditions_notes") or ""),
            "checklist_json": str(payload.get("checklist_json") or "[]"),
        }
        self.backend.insert_row("applications", record)
        self._invalidate("applications")
        return app_id

    def update_application(self, app_id: str, updates: dict[str, Any]) -> bool:
        payload = dict(updates)
        if "checklist" in payload and "checklist_json" not in payload:
            payload["checklist_json"] = _to_json_str(payload.pop("checklist"))
        elif "checklist_json" in payload and not isinstance(
            payload["checklist_json"], str
        ):
            payload["checklist_json"] = _to_json_str(payload["checklist_json"])
        ok = self.backend.update_row_by_key("applications", "id", app_id, payload)
        if ok:
            self._invalidate("applications")
        return ok

    # ------------------------------------------------------------------
    # Search Settings & Password Override
    # ------------------------------------------------------------------
    def _get_extra_settings(self) -> dict[str, Any]:
        rows = self._get_rows_cached("search_settings")
        if not rows:
            return {}
        return _parse_json_field(rows[0].get("extra_settings_json"), {})

    def get_password_override_hash(self) -> str | None:
        extra = self._get_extra_settings()
        val = str(extra.get("password_hash") or "").strip()
        return val or None

    def save_password_override_hash(self, pw_hash: str) -> None:
        settings = self.get_search_settings()
        extra = self._get_extra_settings()
        extra["password_hash"] = pw_hash
        self._save_search_settings_raw(settings, extra)

    def get_search_settings(self) -> dict[str, Any]:
        rows = self._get_rows_cached("search_settings")
        if not rows:
            return {
                "academic_year": "2nd Year Bachelor",
                "target_season": "Літо",
                "topics": list(DEFAULT_TOPICS),
                "formats": list(DEFAULT_FORMATS),
                "opportunity_types": list(DEFAULT_OPPORTUNITY_TYPES),
                "auto_hide_low_score": False,
                "auto_hide_threshold": DEFAULT_AUTO_HIDE_THRESHOLD,
            }
        row = rows[0]
        extra = _parse_json_field(row.get("extra_settings_json"), {})
        try:
            threshold = int(extra.get("auto_hide_threshold", DEFAULT_AUTO_HIDE_THRESHOLD))
        except (TypeError, ValueError):
            threshold = DEFAULT_AUTO_HIDE_THRESHOLD
        return {
            "academic_year": row.get("academic_year") or "2nd Year Bachelor",
            "target_season": row.get("target_season") or "Літо",
            "topics": _parse_json_field(row.get("topics"), list(DEFAULT_TOPICS)),
            "formats": _parse_json_field(row.get("formats"), list(DEFAULT_FORMATS)),
            "opportunity_types": _parse_json_field(
                row.get("opportunity_types"), list(DEFAULT_OPPORTUNITY_TYPES)
            ),
            "auto_hide_low_score": bool(extra.get("auto_hide_low_score", False)),
            "auto_hide_threshold": max(1, min(95, threshold)),
        }

    def _save_search_settings_raw(
        self, settings: dict[str, Any], extra: dict[str, Any]
    ) -> None:
        record = {
            "academic_year": str(settings.get("academic_year") or "2nd Year Bachelor"),
            "target_season": str(settings.get("target_season") or "Літо"),
            "topics": _to_json_str(settings.get("topics") or list(DEFAULT_TOPICS)),
            "formats": _to_json_str(settings.get("formats") or list(DEFAULT_FORMATS)),
            "opportunity_types": _to_json_str(
                settings.get("opportunity_types") or list(DEFAULT_OPPORTUNITY_TYPES)
            ),
            "extra_settings_json": _to_json_str(extra),
        }
        self.backend.replace_single_row("search_settings", record)
        self._invalidate("search_settings")

    def save_search_settings(self, settings: dict[str, Any]) -> None:
        extra = self._get_extra_settings()
        extra["auto_hide_low_score"] = bool(settings.get("auto_hide_low_score", False))
        try:
            extra["auto_hide_threshold"] = int(
                settings.get("auto_hide_threshold", DEFAULT_AUTO_HIDE_THRESHOLD)
            )
        except (TypeError, ValueError):
            extra["auto_hide_threshold"] = DEFAULT_AUTO_HIDE_THRESHOLD
        self._save_search_settings_raw(settings, extra)

    # ------------------------------------------------------------------
    # User Profile & Style Vault
    # ------------------------------------------------------------------
    def get_user_profile(self) -> dict[str, Any]:
        rows = self._get_rows_cached("user_profile")
        if not rows:
            return {"cv_text": "", "style_samples": [], "updated_at": ""}
        row = rows[0]
        return {
            "cv_text": str(row.get("cv_text") or ""),
            "style_samples": _parse_json_field(row.get("style_samples"), []),
            "updated_at": str(row.get("updated_at") or ""),
        }

    def save_user_profile(self, cv_text: str, style_samples: list[dict[str, str]]) -> None:
        record = {
            "cv_text": cv_text,
            "style_samples": _to_json_str(style_samples),
            "updated_at": _now_iso(),
        }
        self.backend.replace_single_row("user_profile", record)
        self._invalidate("user_profile")

    # ------------------------------------------------------------------
    # Sync Logs
    # ------------------------------------------------------------------
    def add_sync_log(
        self, source_name: str, new_found_count: int, stopped_reason: str
    ) -> None:
        record = {
            "source_name": source_name,
            "run_date": _now_iso(),
            "new_found_count": int(new_found_count),
            "stopped_reason": stopped_reason,
        }
        self.backend.insert_row("sync_logs", record)
        self._invalidate("sync_logs")

    def get_sync_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self._get_rows_cached("sync_logs")
        return list(reversed(rows[-limit:]))

    # ------------------------------------------------------------------
    # Demo Seed Data (3 realistic opportunities/applications)
    # ------------------------------------------------------------------
    def seed_demo_data_if_empty(self) -> None:
        if not self.backend.get_all_rows("search_settings"):
            self.save_search_settings(
                {
                    "academic_year": "2nd Year Bachelor",
                    "target_season": "Літо",
                    "topics": list(DEFAULT_TOPICS),
                    "formats": list(DEFAULT_FORMATS),
                    "opportunity_types": list(DEFAULT_OPPORTUNITY_TYPES),
                    "auto_hide_low_score": False,
                    "auto_hide_threshold": DEFAULT_AUTO_HIDE_THRESHOLD,
                }
            )

        if not self.backend.get_all_rows("user_profile"):
            demo_cv = (
                "EDUCATION\n"
                "BA in International Relations, Economics & Development (2nd Year, GPA 9.2/10)\n"
                "Vilnius / Kaunas University Program, Lithuania (2024–2028)\n"
                "Relevant coursework: Macroeconomics, EU Institutional Law, Development Economics, "
                "Quantitative Research Methods, Baltic Security Studies.\n\n"
                "EXPERIENCE & PROJECTS\n"
                "- Research Assistant (Volunteer), Baltic Policy Youth Lab (2025–present): "
                "Co-authored two policy briefs on EU Eastern Partnership trade resilience and green transition funding.\n"
                "- Model European Union Delegate, Vilnius (2025): Drafted amendments on Cohesion Policy & Erasmus+ mobility.\n"
                "- Quantitative Mini-Project: Panel data analysis of FDI inflows in the Baltic states (R / Python / Excel).\n\n"
                "SKILLS & LANGUAGES\n"
                "Languages: Ukrainian (Native), English (C1), Lithuanian (B1), German (A2).\n"
                "Tools: Excel, Stata/R basics, policy brief drafting, archival & statistical research."
            )
            demo_samples = [
                {
                    "id": "sample-1",
                    "title": "Есе: EU Cohesion Policy and Asymmetric Shocks in the Baltic Region",
                    "text": (
                        "When evaluating European integration through the lens of peripheral member states, "
                        "cohesion funding is rarely just a fiscal transfer; it functions as an institutional anchor. "
                        "In my coursework on Baltic macroeconomic convergence, what struck me most was not the headline "
                        "GDP growth, but the speed at which regional municipalities learned to pair EU structural grants "
                        "with digital governance reforms. Rather than treating policy design as an abstract top-down "
                        "exercise, I prefer starting with concrete trade-offs: who bears adjustment costs, which local "
                        "capacities lag behind, and how measurable benchmarks keep reform credible."
                    ),
                },
                {
                    "id": "sample-2",
                    "title": "Фрагмент мотиваційного листа (Model EU / Youth Forum)",
                    "text": (
                        "Studying International Relations alongside Economics in Lithuania has taught me to read "
                        "geopolitical shifts through balance sheets as much as treaties. Working with our student policy "
                        "lab on Eastern Partnership supply corridors forced me to test theoretical models against messy "
                        "customs and infrastructure data. I bring curiosity, disciplined empirical habits, and the "
                        "willingness to take ownership of unglamorous research tasks—from cleaning Eurostat tables to "
                        "synthesizing dense committee briefings into clear, decision-ready memos."
                    ),
                },
            ]
            self.save_user_profile(demo_cv, demo_samples)

        if self.backend.get_all_rows("opportunities"):
            return

        today = date.today()
        d_plus_25 = (today + timedelta(days=25)).isoformat()
        d_plus_40 = (today + timedelta(days=40)).isoformat()
        d_plus_18 = (today + timedelta(days=18)).isoformat()
        d_minus_6 = (today - timedelta(days=6)).isoformat()
        d_plus_7 = (today + timedelta(days=7)).isoformat()

        demo_opportunities = [
            {
                "id": "demo-opp-1",
                "url": "https://eesc.lt/careers/summer-research-intern-baltic-economic-security-demo",
                "source_name": "Lithuania Hubs",
                "title": "Summer Research Intern — European Economic Policy & Baltic Security",
                "organization": "Eastern Europe Studies Centre (EESC), Vilnius",
                "opp_type": "Стажування",
                "format_location": "Очно Литва (Вільнюс)",
                "is_paid": "Так (€650/міс)",
                "deadline": d_plus_25,
                "raw_description": (
                    "EESC in Vilnius invites 2nd and 3rd year Bachelor students in International Relations, "
                    "Economics, or Political Science for a 10-week paid summer research internship. Tasks include "
                    "monitoring EU sanctions enforcement, Baltic energy security policy, and Eastern Partnership "
                    "economic resilience. Required: CV, 1-page motivation letter, academic transcript, English C1."
                ),
                "ai_summary": (
                    "Оплачуване 10-тижневе літнє дослідницьке стажування у Вільнюсі (EESC) з фокусом на "
                    "економічну безпеку Балтії та політику ЄС. Прямо допускає студентів 2-го курсу бакалаврату."
                ),
                "ai_requirements_json": {
                    "who_they_seek": "Студенти 2–3 курсу бакалаврату (IR, Economics, Political Science) з інтересом до політики ЄС та Балтійського регіону.",
                    "year_eligibility": "Підходить для 2-го курсу бакалаврату (явно вказано 2nd & 3rd year).",
                    "is_eligible_for_year": True,
                    "documents_required": [
                        "CV (англійською мовою)",
                        "Мотиваційний лист (до 1 сторінки)",
                        "Витяг оцінок (Academic Transcript)",
                    ],
                    "conditions": "Очно у Вільнюсі, 10 тижнів улітку, стипендія €650/міс.",
                    "key_skills": ["Policy analysis", "Macroeconomics", "English C1", "EU Policy"],
                    "language_of_application": "English",
                },
                "ai_score": 94,
                "status": "new",
            },
            {
                "id": "demo-opp-2",
                "url": "https://erasmusintern.org/traineeship/eu-development-cooperation-epc-demo",
                "source_name": "ErasmusIntern",
                "title": "Erasmus+ Traineeship — EU Development Cooperation & Trade Desk",
                "organization": "European Policy Centre (EPC), Brussels",
                "opp_type": "Стажування",
                "format_location": "Очно ЄС / Erasmus+ (Брюссель)",
                "is_paid": "Стипендія / Грант (Erasmus+ €720/міс + €400)",
                "deadline": d_plus_40,
                "raw_description": (
                    "Join EPC's Europe in the World programme under an Erasmus+ Traineeship grant. Open to "
                    "undergraduate students (completed at least 3 semesters) studying International Relations, "
                    "Development Economics, or European Studies. Responsibilities: policy event notes, EU Global "
                    "Gateway tracking, stakeholder mapping. Submit CV, motivation letter, and 500-word writing sample."
                ),
                "ai_summary": (
                    "Престижне стажування в Брюсселі під грант Erasmus+ (додатково €400/міс від організації). "
                    "Ідеально збігається з напрямом Development & EU Policy; вимагає мінімум 3 завершені семестри."
                ),
                "ai_requirements_json": {
                    "who_they_seek": "Студенти бакалаврату (від 3 завершених семестрів) за спеціальностями IR, Development Economics, European Studies.",
                    "year_eligibility": "Підходить для 2-го курсу (потрібно ≥ 3 семестри).",
                    "is_eligible_for_year": True,
                    "documents_required": [
                        "CV (Europass або академічне)",
                        "Мотиваційний лист під програму Erasmus+",
                        "Короткий аналітичний текст (Writing Sample ~500 слів)",
                        "Підтвердження права на грант Erasmus+ від університету в Литві",
                    ],
                    "conditions": "Брюссель, очно, фінансування Erasmus+ (~€720/міс) + доплата €400/міс.",
                    "key_skills": ["EU Global Gateway", "Development Economics", "Writing Sample", "English C1"],
                    "language_of_application": "English",
                },
                "ai_score": 89,
                "status": "in_progress",
            },
            {
                "id": "demo-opp-3",
                "url": "https://norden.lt/grants/junior-policy-fellowship-sustainable-development-demo",
                "source_name": "Lithuania Hubs",
                "title": "Junior Policy Fellowship — Sustainable Development & Eastern Partnership",
                "organization": "Nordic Council of Ministers Office in Lithuania",
                "opp_type": "Грант",
                "format_location": "Очно Литва (Вільнюс / Гібрид)",
                "is_paid": "Так (€900 грант + поїздка)",
                "deadline": d_plus_18,
                "raw_description": (
                    "Short-term youth policy fellowship supporting undergraduate students in Lithuania researching "
                    "Nordic-Baltic sustainable development cooperation and democratic resilience. Includes €900 research "
                    "stipend and funded study visit to Copenhagen. Documents: CV, cover letter, 1 academic reference."
                ),
                "ai_summary": (
                    "Молодіжний дослідницький грант у Вільнюсі від Офісу Північної Ради Міністрів (€900 + навчальна поїздка). "
                    "Сфокусовано на сталому розвитку та співпраці країн Балтії і Північної Європи."
                ),
                "ai_requirements_json": {
                    "who_they_seek": "Студенти університетів Литви (бакалаврат 2–4 курс), які досліджують сталий розвиток та регіональну співпрацю.",
                    "year_eligibility": "Підходить для 2-го курсу бакалаврату в Литві.",
                    "is_eligible_for_year": True,
                    "documents_required": [
                        "CV",
                        "Мотиваційний лист із міні-ідеєю дослідження",
                        "Академічна рекомендація (запрошена додатково)",
                    ],
                    "conditions": "€900 стипендія + повністю оплачена поїздка до Копенгагена.",
                    "key_skills": ["Sustainable Development", "Nordic-Baltic Policy", "Research Proposal"],
                    "language_of_application": "English",
                },
                "ai_score": 91,
                "status": "additional_req",
            },
        ]

        for opp in demo_opportunities:
            self.add_opportunity(opp)

        # Демо-чернетка в Мастерській (для opp-2)
        self.upsert_application(
            "demo-opp-2",
            {
                "title": "Erasmus+ Traineeship — EU Development Cooperation & Trade Desk",
                "organization": "European Policy Centre (EPC), Brussels",
                "draft_letter": (
                    "Dear Europe in the World Programme Team,\n\n"
                    "Studying International Relations, Economics, and Development in Lithuania has taught me to "
                    "read European policy through balance sheets and institutional incentives alike. I am writing "
                    "to apply for the Erasmus+ Traineeship at the European Policy Centre's Trade & Development Desk.\n\n"
                    "In my recent work with the Baltic Policy Youth Lab, I co-authored briefs tracking how EU "
                    "corridor financing translates into local administrative capacity. Rather than treating Global "
                    "Gateway initiatives as abstract diplomatic pledges, I focus on concrete metrics—procurement "
                    "bottlenecks, co-financing ratios, and regulatory alignment. Alongside my quantitative coursework "
                    "in macroeconomics and R, this habit prepares me to support your analysts with concise event "
                    "memos, stakeholder mapping, and reliable data synthesis.\n\n"
                    "My home university in Lithuania has confirmed my eligibility for an Erasmus+ traineeship grant "
                    "for the upcoming summer term. Thank you for considering my application.\n\n"
                    "Sincerely,\n[Ваше Ім'я]"
                ),
                "applied_date": "",
                "response_received": "Ні",
                "response_notes": "Чернетка у роботі; залишилось додати Writing Sample.",
                "additional_requests": "",
                "conditions_notes": "Erasmus+ €720/міс + доплата €400/міс від EPC",
                "checklist": [
                    {"item": "CV (Europass або академічне)", "done": True},
                    {"item": "Мотиваційний лист під програму Erasmus+", "done": False},
                    {"item": "Короткий аналітичний текст (Writing Sample ~500 слів)", "done": False},
                    {"item": "Підтвердження права на грант Erasmus+ від університету в Литві", "done": True},
                ],
            },
        )

        # Демо-подана заявка в Трекері (для opp-3)
        self.upsert_application(
            "demo-opp-3",
            {
                "title": "Junior Policy Fellowship — Sustainable Development & Eastern Partnership",
                "organization": "Nordic Council of Ministers Office in Lithuania",
                "draft_letter": (
                    "Dear Selection Committee,\n\n"
                    "As a second-year Bachelor student in International Relations, Economics, and Development in Lithuania, "
                    "I examine how small open economies turn green-transition mandates into durable growth. I am eager "
                    "to contribute to the Junior Policy Fellowship at the Nordic Council of Ministers Office in Vilnius.\n\n"
                    "Through my volunteer research at the Baltic Policy Youth Lab and quantitative coursework in "
                    "macroeconomics, I have analyzed how Nordic-Baltic municipal partnerships accelerate sustainable "
                    "infrastructure in partner regions. I would be glad to dedicate the fellowship to comparing "
                    "green municipal financing tools applicable to Eastern Partnership recovery.\n\n"
                    "Thank you for your time and consideration.\n\n"
                    "Warm regards,\n[Ваше Ім'я]"
                ),
                "applied_date": d_minus_6,
                "response_received": "Так",
                "response_notes": "Отримано підтвердження першого етапу відбору; просять рекомендацію викладача.",
                "additional_requests": f"{d_plus_7} | Надіслати академічну рекомендацію від викладача макроекономіки",
                "conditions_notes": "€900 стипендія + покриття перельоту та проживання у Копенгагені",
                "checklist": [
                    {"item": "CV", "done": True},
                    {"item": "Мотиваційний лист із міні-ідеєю дослідження", "done": True},
                    {"item": "Академічна рекомендація (запрошена додатково)", "done": False},
                ],
            },
        )
