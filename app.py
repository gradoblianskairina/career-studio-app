"""Personal Career & Opportunity Studio — Streamlit Application."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pandas as pd
import streamlit as st

from ai_engine import CareerAIEngine, SessionRateLimiter
from auth import (
    COOKIE_MAX_AGE_DAYS,
    change_password,
    create_auth_cookie_token,
    get_signing_secret,
    inject_clear_cookie_js,
    inject_set_cookie_js,
    read_auth_cookie,
    validate_auth_cookie_token,
    verify_owner_master_key,
    verify_user_password,
)
from config import (
    ACADEMIC_YEARS,
    DEFAULT_AUTO_HIDE_THRESHOLD,
    DEFAULT_FORMATS,
    DEFAULT_GOOGLE_SHEET_URL,
    DEFAULT_OPPORTUNITY_TYPES,
    FALLBACK_RPD,
    FEED_PAGE_SIZE,
    HYDROGEN_RPD,
    LITE_RPD,
    LOCAL_FALLBACK_PASSWORD,
    MAX_NEW_PER_SOURCE,
    MAX_NEW_PER_SYNC,
    MODEL_FALLBACK,
    MODEL_HYDROGEN,
    MODEL_LITE,
    TARGET_SEASONS,
    TRACKER_STATUS_LABELS,
    get_secret,
    has_app_password,
)
from database import DatabaseManager
from file_parser import extract_text_from_bytes
from health import get_sources_health
from scrapers import get_all_scrapers, run_full_sync

st.set_page_config(
    page_title="Personal Career & Opportunity Studio",
    page_icon="🎓",
    layout="wide",
    initial_sidebar_state="expanded",
)

TABS = [
    "🔍 Стрічка можливостей",
    "✍️ Мастерська подачі",
    "📊 Трекер подач",
    "🧠 База знань і мій стиль",
    "📖 Як користуватися",
]

CUSTOM_CSS = """
<style>
.studio-card {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
    padding: 1rem 1.2rem;
    margin-bottom: 0.9rem;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}
.badge {
    display: inline-block;
    padding: 0.18rem 0.6rem;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
    margin-right: 0.35rem;
    margin-bottom: 0.25rem;
}
.badge-score-high { background: #DCFCE7; color: #166534; }
.badge-score-mid { background: #FEF3C7; color: #92400E; }
.badge-score-low { background: #FEE2E2; color: #991B1B; }
.badge-info { background: #EFF6FF; color: #1E40AF; }
.badge-neutral { background: #F1F5F9; color: #334155; }
.badge-paid { background: #DCFCE7; color: #166534; }
.badge-funded { background: #DBEAFE; color: #1D4ED8; }
div[data-testid="stHorizontalBlock"] > div {
    align-items: stretch;
}
</style>
"""


# ------------------------------------------------------------------
# Session State & Auth Helpers
# ------------------------------------------------------------------
def get_db() -> DatabaseManager:
    db = st.session_state.get("db_manager")
    if (
        db is None
        or not isinstance(db, DatabaseManager)
        or not hasattr(db, "cleanup_student_paid_opportunities")
    ):
        db = DatabaseManager()
        st.session_state["db_manager"] = db
    return db


def get_ai() -> CareerAIEngine:
    return CareerAIEngine(rate_limiter=st.session_state["rate_limiter"])


def init_session_state() -> None:
    if "authenticated" not in st.session_state:
        st.session_state["authenticated"] = False
    if "just_logged_out" not in st.session_state:
        st.session_state["just_logged_out"] = False
    if "pending_cookie_set" not in st.session_state:
        st.session_state["pending_cookie_set"] = None
    if "pending_cookie_clear" not in st.session_state:
        st.session_state["pending_cookie_clear"] = False
    if "rate_limiter" not in st.session_state:
        st.session_state["rate_limiter"] = SessionRateLimiter()
    if "active_tab" not in st.session_state:
        st.session_state["active_tab"] = TABS[0]
    if "pending_tab" not in st.session_state:
        st.session_state["pending_tab"] = None
    if "selected_opp_id" not in st.session_state:
        st.session_state["selected_opp_id"] = None
    if "expanded_opp_ids" not in st.session_state:
        st.session_state["expanded_opp_ids"] = set()
    if "last_sync_report" not in st.session_state:
        st.session_state["last_sync_report"] = None
    if "last_cleanup_report" not in st.session_state:
        st.session_state["last_cleanup_report"] = None
    if "feed_page" not in st.session_state:
        st.session_state["feed_page"] = 1

    # Перевіряємо підписану 14-денну cookie, якщо користувач щойно не натиснув Logout
    if not st.session_state["authenticated"] and not st.session_state["just_logged_out"]:
        cookie_token = read_auth_cookie()
        if cookie_token:
            db = get_db()
            secret = get_signing_secret(db)
            if validate_auth_cookie_token(cookie_token, secret):
                st.session_state["authenticated"] = True


def parse_date_safe(value: str) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def extract_deadline_from_additional_req(text: str) -> tuple[date | None, str]:
    raw = str(text or "").strip()
    if not raw:
        return None, ""
    if "|" in raw:
        left, right = raw.split("|", 1)
        parsed = parse_date_safe(left.strip())
        if parsed:
            return parsed, right.strip()
    first_token = raw.split()[0]
    parsed = parse_date_safe(first_token)
    return parsed, raw


def render_login_screen() -> None:
    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)
    if st.session_state.get("pending_cookie_clear"):
        inject_clear_cookie_js()
        st.session_state["pending_cookie_clear"] = False

    db = get_db()
    _, col, _ = st.columns([1, 1.35, 1])
    with col:
        st.markdown("## 🎓 Personal Career & Opportunity Studio")
        st.caption(
            "Персональний ШІ-асистент для пошуку стажувань, грантів та підготовки заявок "
            "(International Relations, Economics & Development · Литва)."
        )
        with st.container(border=True):
            st.subheader("🔐 Вхід у студію")
            if not has_app_password() and not db.get_password_override_hash():
                st.info(
                    f"`APP_PASSWORD` ще не заданий у `.streamlit/secrets.toml`. "
                    f"Для локального першого запуску та тестування використовуйте пароль: `{LOCAL_FALLBACK_PASSWORD}`."
                )

            with st.form("login_form", clear_on_submit=False):
                password = st.text_input(
                    "Пароль доступу",
                    type="password",
                    placeholder="Введіть пароль",
                )
                remember = st.checkbox(
                    f"Запам'ятати вхід у браузері на {COOKIE_MAX_AGE_DAYS} днів",
                    value=True,
                )
                submitted = st.form_submit_button("Увійти", type="primary", use_container_width=True)

            if submitted:
                if verify_user_password(password, db):
                    st.session_state["authenticated"] = True
                    st.session_state["just_logged_out"] = False
                    if remember:
                        token = create_auth_cookie_token(get_signing_secret(db))
                        st.session_state["pending_cookie_set"] = token
                    st.rerun()
                else:
                    st.error("Невірний пароль. Спробуйте ще раз.")

            with st.expander("🔑 Забули пароль або хочете його змінити?"):
                st.caption(
                    "Введіть ваш `GEMINI_API_KEY` як майстер-ключ власника та задайте новий пароль."
                )
                with st.form("reset_password_form", clear_on_submit=True):
                    master_key = st.text_input(
                        "Майстер-ключ (GEMINI_API_KEY)",
                        type="password",
                        placeholder="AQ....",
                    )
                    new_pw = st.text_input(
                        "Новий пароль (мін. 4 символи)",
                        type="password",
                    )
                    confirm_pw = st.text_input(
                        "Підтвердіть новий пароль",
                        type="password",
                    )
                    reset_submit = st.form_submit_button("Змінити пароль", use_container_width=True)

                if reset_submit:
                    if not verify_owner_master_key(master_key):
                        st.error("Невірний `GEMINI_API_KEY`. Відновлення відхилено.")
                    elif new_pw != confirm_pw:
                        st.error("Паролі не співпадають.")
                    else:
                        ok, msg = change_password(new_pw, db)
                        if ok:
                            st.success(f"{msg} Тепер увійдіть із новим паролем.")
                        else:
                            st.error(msg)


# ------------------------------------------------------------------
# Sidebar
# ------------------------------------------------------------------
def render_sidebar(db: DatabaseManager, ai: CareerAIEngine) -> dict[str, Any]:
    settings = db.get_search_settings()
    usage = st.session_state["rate_limiter"].get_usage()
    sheet_url = str(get_secret("GOOGLE_SHEET_URL") or DEFAULT_GOOGLE_SHEET_URL)

    with st.sidebar:
        st.markdown("### 🎓 Career Studio")
        if db.backend_mode == "gsheets":
            st.success("🗄️ БД: Google Sheets", icon="✅")
            st.link_button(
                "📊 Відкрити Google Таблицю",
                url=sheet_url,
                use_container_width=True,
            )
        else:
            st.info(f"🗄️ БД: SQLite (локальний режим)\n\n{db.backend_note}")

        if ai.is_live:
            st.success("🤖 AI: Gemini API підключено")
        else:
            st.warning("🤖 AI: Локальний демо-режим (додайте `GEMINI_API_KEY` у secrets.toml)")

        st.divider()

        # Оновлення бази можливостей + стан джерел і вибір сайтів
        all_source_names = [sc.source_name for sc in get_all_scrapers()]
        health_map = get_sources_health(db, all_source_names)

        selected_sources: list[str] = []
        with st.expander("🩺 Стан джерел та вибір сайтів", expanded=False):
            st.caption("Оберіть джерела для наступного оновлення бази:")
            for src_idx, src_name in enumerate(all_source_names):
                h = health_map.get(src_name, {})
                icon = h.get("icon", "⚪")
                reason = h.get("stopped_reason", "never_run")
                last_cnt = h.get("new_found", 0)
                run_dt = h.get("run_date", "")
                checked = st.checkbox(
                    f"{icon} {src_name}",
                    value=True,
                    key=f"src_sel_{src_idx}",
                    help=f"Останній запуск: {run_dt} | Знайдено: {last_cnt} | Статус: {reason}",
                )
                if checked:
                    selected_sources.append(src_name)

        per_source_limit = st.slider(
            "Макс. нових з 1 джерела за прохід",
            min_value=10,
            max_value=30,
            value=MAX_NEW_PER_SOURCE,
            step=5,
            help="Рекомендовано 25–30. Дотримується пауза Rate Limiter 4.5 сек на кожне нове оголошення.",
        )

        if st.button("🔄 Оновити базу можливостей", type="primary", use_container_width=True):
            if not selected_sources:
                st.warning("Оберіть хоча б одне джерело в блоці «🩺 Стан джерел та вибір сайтів».")
            else:
                progress_bar = st.progress(0, text="Запускаю парсери джерел...")
                status_box = st.empty()

                def on_progress(idx: int, total: int, msg: str) -> None:
                    ratio = min(1.0, idx / max(1, total))
                    progress_bar.progress(ratio, text=msg)
                    status_box.caption(msg)

                report = run_full_sync(
                    db=db,
                    ai_engine=ai,
                    search_settings=settings,
                    progress_cb=on_progress,
                    selected_sources=selected_sources,
                    max_new_per_source=per_source_limit,
                    max_new_total=MAX_NEW_PER_SYNC,
                )
                progress_bar.progress(1.0, text="Синхронізацію завершено!")
                st.session_state["last_sync_report"] = report
                st.session_state["feed_page"] = 1
                st.rerun()

        if st.session_state.get("last_sync_report"):
            rep = st.session_state["last_sync_report"]
            hidden_note = (
                f", авто-приховано: **{rep.get('auto_hidden', 0)}**"
                if rep.get("auto_hidden")
                else ""
            )
            prefilt_note = (
                f", відсіяно Pre-LLM (0 API): **{rep.get('pre_filtered', 0)}**"
                if rep.get("pre_filtered")
                else ""
            )
            sp_note = (
                f", відсіяно платних (AI): **{rep.get('student_paid_rejected', 0)}**"
                if rep.get("student_paid_rejected")
                else ""
            )
            st.success(
                f"Знайдено нових: **{rep['total_collected']}**, збережено: **{rep['new_saved']}**{hidden_note}{prefilt_note}{sp_note}"
            )

        if st.button(
            "🧹 Очистити базу від платних для студента програм",
            use_container_width=True,
            help="Видаляє з аркуша opportunities існуючі записи зі згадкою Fee:, tuition, program/participation fee, self-funded або платні курси без підтвердженої стипендії.",
        ):
            removed_count, removed_titles = db.cleanup_student_paid_opportunities()
            st.cache_data.clear()
            st.session_state["last_cleanup_report"] = {
                "count": removed_count,
                "titles": removed_titles,
            }
            st.rerun()

        if st.session_state.get("last_cleanup_report") is not None:
            crep = st.session_state["last_cleanup_report"]
            if crep["count"] > 0:
                st.success(f"Видалено платних для студента програм: **{crep['count']}**")
                with st.expander("Перелік видалених програм", expanded=True):
                    for t in crep["titles"]:
                        st.caption(f"• {t}")
            else:
                st.info("У базі не знайдено програм із платою зі сторони студента.")

        with st.expander("📜 Останні логи синхронізації", expanded=False):
            logs = db.get_sync_logs(limit=15)
            if not logs:
                st.caption("Ще немає запусків парсингу.")
            else:
                for lg in logs:
                    st.caption(
                        f"**{lg['source_name']}** · +{lg['new_found_count']} · `{lg['stopped_reason']}` ({lg['run_date']})"
                    )

        st.divider()

        # Лічильник використаних запитів за сесію
        st.markdown("#### 📊 Запити до AI за сесію")
        c1, c2, c3 = st.columns(3)
        c1.metric("Lite", f"{usage.get('lite', 0)}", help=f"{MODEL_LITE} (ліміт {LITE_RPD}/день)")
        c2.metric("Hydrogen", f"{usage.get('hydrogen', 0)}", help=f"{MODEL_HYDROGEN} (ліміт {HYDROGEN_RPD}/день)")
        c3.metric("Fallback", f"{usage.get('fallback', 0)}", help=f"{MODEL_FALLBACK} (ліміт {FALLBACK_RPD}/день)")

        st.divider()

        # Блок гнучких налаштувань профілю пошуку
        st.markdown("#### ⚙️ Налаштування профілю пошуку")

        current_year = settings.get("academic_year", "2nd Year Bachelor")
        year_idx = ACADEMIC_YEARS.index(current_year) if current_year in ACADEMIC_YEARS else 1
        selected_year = st.selectbox("Курс навчання", ACADEMIC_YEARS, index=year_idx)

        current_season = settings.get("target_season", "Літо")
        season_idx = TARGET_SEASONS.index(current_season) if current_season in TARGET_SEASONS else 2
        selected_season = st.selectbox("Цільовий сезон подачі", TARGET_SEASONS, index=season_idx)

        # 1. Теми
        topics: list[str] = list(settings.get("topics") or [])
        selected_topics = st.multiselect(
            "Активні теми (зніміть тег, щоб видалити)",
            options=list(dict.fromkeys(topics)),
            default=topics,
        )
        t_col1, t_col2 = st.columns([3, 1])
        with t_col1:
            new_topic = st.text_input("Нова тема", placeholder="Додати тему (напр.: ESG)", label_visibility="collapsed")
        with t_col2:
            if st.button("➕", key="add_topic_btn", help="Додати тему", use_container_width=True):
                cleaned = new_topic.strip()
                if cleaned and cleaned not in selected_topics:
                    settings["topics"] = selected_topics + [cleaned]
                    settings["academic_year"] = selected_year
                    settings["target_season"] = selected_season
                    db.save_search_settings(settings)
                    st.rerun()

        # 2. Гнучкі формати / локації
        formats_list: list[str] = list(settings.get("formats") or DEFAULT_FORMATS)
        selected_formats = st.multiselect(
            "Формати та локації (можна додавати свої)",
            options=list(dict.fromkeys(formats_list)),
            default=formats_list,
        )
        f_col1, f_col2 = st.columns([3, 1])
        with f_col1:
            new_format = st.text_input(
                "Новий формат/локація",
                placeholder="Напр.: Брюссель / Скандинавія",
                label_visibility="collapsed",
            )
        with f_col2:
            if st.button("➕", key="add_format_btn", help="Додати формат/локацію", use_container_width=True):
                cleaned = new_format.strip()
                if cleaned and cleaned not in selected_formats:
                    settings["formats"] = selected_formats + [cleaned]
                    settings["academic_year"] = selected_year
                    settings["target_season"] = selected_season
                    settings["topics"] = selected_topics
                    db.save_search_settings(settings)
                    st.rerun()

        # 3. Гнучкі типи можливостей
        types_list: list[str] = list(settings.get("opportunity_types") or DEFAULT_OPPORTUNITY_TYPES)
        selected_types = st.multiselect(
            "Типи можливостей (можна додавати свої)",
            options=list(dict.fromkeys(types_list)),
            default=types_list,
        )
        tp_col1, tp_col2 = st.columns([3, 1])
        with tp_col1:
            new_type = st.text_input(
                "Новий тип",
                placeholder="Напр.: Літня школа / Волонтерство",
                label_visibility="collapsed",
            )
        with tp_col2:
            if st.button("➕", key="add_type_btn", help="Додати тип", use_container_width=True):
                cleaned = new_type.strip()
                if cleaned and cleaned not in selected_types:
                    settings["opportunity_types"] = selected_types + [cleaned]
                    settings["academic_year"] = selected_year
                    settings["target_season"] = selected_season
                    settings["topics"] = selected_topics
                    settings["formats"] = selected_formats or list(DEFAULT_FORMATS)
                    db.save_search_settings(settings)
                    st.rerun()

        # 4. Авто-відсів нижче порогу
        auto_hide_enabled = st.toggle(
            "Приховувати оголошення нижче порогу рейтингу автоматично",
            value=bool(settings.get("auto_hide_low_score", False)),
            help="Також приховує нерелевантні позиції (для НКО, стартап-команд або суворо PhD/Master з ai_score = 1).",
        )
        auto_hide_threshold = st.number_input(
            "Поріг рейтингу (0–100)",
            min_value=1,
            max_value=95,
            value=int(settings.get("auto_hide_threshold", DEFAULT_AUTO_HIDE_THRESHOLD)),
            step=5,
        )

        updated_settings = {
            "academic_year": selected_year,
            "target_season": selected_season,
            "topics": selected_topics,
            "formats": selected_formats or list(DEFAULT_FORMATS),
            "opportunity_types": selected_types or list(DEFAULT_OPPORTUNITY_TYPES),
            "auto_hide_low_score": bool(auto_hide_enabled),
            "auto_hide_threshold": int(auto_hide_threshold),
        }

        col_save, col_re = st.columns(2)
        with col_save:
            if st.button("💾 Зберегти", use_container_width=True):
                db.save_search_settings(updated_settings)
                st.success("Збережено")
        with col_re:
            if st.button("🔁 Переоцінити", help="Переоцінити поточну базу під нові налаштування", use_container_width=True):
                db.save_search_settings(updated_settings)
                active_opps = [
                    o for o in db.get_opportunities(include_ignored=False)
                    if o.get("status") in ("new", "in_progress")
                ]
                if not active_opps:
                    st.info("Немає активних оголошень для переоцінки.")
                else:
                    pbar = st.progress(0, text="Переоцінюємо базу...")
                    for i, opp in enumerate(active_opps, start=1):
                        res = ai.evaluate_opportunity(
                            opp,
                            updated_settings,
                            idx=i,
                            total=len(active_opps),
                            progress_cb=lambda ix, tot, msg: pbar.progress(min(1.0, ix / max(1, tot)), text=msg),
                        )
                        updates: dict[str, Any] = {
                            "ai_score": res["ai_score"],
                            "ai_summary": res["ai_summary"],
                            "is_paid": res.get("is_paid", opp.get("is_paid", "")),
                            "funding_type": res.get("funding_type", "free_unpaid"),
                            "stipend_eur_monthly": res.get("stipend_eur_monthly", 0.0),
                            "ai_requirements_json": res["ai_requirements_json"],
                        }
                        if res.get("is_paid_by_student") or (
                            updated_settings["auto_hide_low_score"]
                            and (
                                res["ai_score"] < updated_settings["auto_hide_threshold"]
                                or res["ai_score"] <= 1
                            )
                        ):
                            updates["status"] = "ignored"
                        db.update_opportunity(opp["id"], updates)
                    pbar.progress(1.0, text="Базу переоцінено!")
                    st.rerun()

        st.divider()
        if st.button("🚪 Вийти (Logout)", use_container_width=True):
            st.session_state["authenticated"] = False
            st.session_state["just_logged_out"] = True
            st.session_state["pending_cookie_clear"] = True
            st.session_state["pending_cookie_set"] = None
            st.rerun()

    return updated_settings


# ------------------------------------------------------------------
# Tab 1: Discovery Feed
# ------------------------------------------------------------------
def _score_badge_class(score: int) -> str:
    if score >= 80:
        return "badge-score-high"
    if score >= 55:
        return "badge-score-mid"
    return "badge-score-low"


def _format_payment_badge(opp: dict[str, Any]) -> tuple[str, str]:
    """Return (css_class, label) for funding_type & stipend badge."""
    stipend = float(opp.get("stipend_eur_monthly") or 0.0)
    funding_type = str(opp.get("funding_type") or "").strip().lower()
    is_paid_txt = str(opp.get("is_paid") or "").strip()
    low = is_paid_txt.lower()

    if funding_type == "fully_funded" or any(
        k in low for k in ("fully funded", "fully-funded", "повне фінансування", "повне покриття")
    ):
        return "badge-funded", "🎓 Повне фінансування (Fully Funded)"

    if funding_type == "paid" or stipend > 0:
        if stipend > 0:
            return "badge-paid", f"💶 Оплачувана (~{int(round(stipend))} €/міс)"
        return "badge-paid", "💶 Оплачувана"

    if not any(w in low for w in ("unpaid", "неоплачуван", "без виплат")) and any(
        k in low for k in ("так", "стипенд", "грант", "оплачуван", "stipend", "salary")
    ):
        return "badge-paid", "💶 Оплачувана"

    return "badge-neutral", "🆓 Безкоштовна участь (без виплат)"


def render_discovery_feed(db: DatabaseManager, ai: CareerAIEngine, settings: dict[str, Any]) -> None:
    st.subheader("🔍 Стрічка можливостей (Discovery Feed)")

    opps = db.get_opportunities(include_ignored=False)
    visible_opps = [o for o in opps if o.get("status") in ("new", "in_progress")]

    custom_types = list(settings.get("opportunity_types") or DEFAULT_OPPORTUNITY_TYPES)
    custom_formats = list(settings.get("formats") or DEFAULT_FORMATS)
    all_types_in_db = [str(o.get("opp_type")) for o in visible_opps if o.get("opp_type")]
    type_options = list(dict.fromkeys(custom_types + all_types_in_db))

    auto_hide_enabled = bool(settings.get("auto_hide_low_score", False))
    auto_hide_threshold = int(settings.get("auto_hide_threshold", DEFAULT_AUTO_HIDE_THRESHOLD))

    # Живий пошук + Тільки Обране
    s_col1, s_col2 = st.columns([3.4, 1.0])
    with s_col1:
        search_query = st.text_input(
            "🔎 Швидкий пошук",
            placeholder="Пошук за назвою, організацією, локацією або текстом опису...",
            label_visibility="collapsed",
            key="feed_search_query",
        ).strip().lower()
    with s_col2:
        favorites_only = st.checkbox("Тільки ⭐ Обране", value=False, key="feed_fav_only")

    f1, f2, f3, f4, f5 = st.columns([1.2, 1.2, 1.0, 1.4, 1.5])
    with f1:
        type_filter = st.multiselect("Тип", type_options, default=[])
    with f2:
        fmt_filter = st.multiselect("Формат / Локація", custom_formats, default=[])
    with f3:
        paid_or_funded_only = st.checkbox(
            "Тільки оплачувані та Fully Funded (приховати безкоштовні без виплат)",
            value=False,
        )
    with f4:
        score_range = st.slider(
            "AI-рейтинг (діапазон збігу)",
            min_value=0,
            max_value=100,
            value=(0, 100),
            step=5,
        )
    with f5:
        sort_by = st.selectbox(
            "Сортування",
            [
                "За AI-рейтингом (спочатку найкращі збіги)",
                "За розміром стипендії / оплати (від найбільшої)",
                "За дедлайном (найближчі)",
                "За датою додавання (найновіші)",
            ],
            index=0,
        )

    filtered: list[dict[str, Any]] = []
    auto_hidden_in_view = 0
    for opp in visible_opps:
        score_val = int(opp.get("ai_score") or 0)
        if auto_hide_enabled and (score_val < auto_hide_threshold or score_val <= 1):
            auto_hidden_in_view += 1
            continue
        if favorites_only and not bool(opp.get("is_favorite", False)):
            continue
        if search_query:
            haystack = " ".join(
                [
                    str(opp.get("title") or ""),
                    str(opp.get("organization") or ""),
                    str(opp.get("format_location") or ""),
                    str(opp.get("ai_summary") or ""),
                    str(opp.get("raw_description") or ""),
                    str(opp.get("source_name") or ""),
                ]
            ).lower()
            if search_query not in haystack:
                continue
        if type_filter and opp.get("opp_type") not in type_filter:
            continue
        if fmt_filter:
            loc = str(opp.get("format_location") or "")
            if not any(f.lower() in loc.lower() for f in fmt_filter):
                continue
        if paid_or_funded_only:
            ft = str(opp.get("funding_type") or "free_unpaid")
            if ft not in ("paid", "fully_funded"):
                continue
        if not (score_range[0] <= score_val <= score_range[1]):
            continue
        filtered.append(opp)

    if sort_by == "За AI-рейтингом (спочатку найкращі збіги)":
        filtered.sort(
            key=lambda o: (
                -int(o.get("ai_score") or 0),
                parse_date_safe(o.get("deadline", "")) or date(2099, 12, 31),
            )
        )
    elif sort_by == "За розміром стипендії / оплати (від найбільшої)":
        filtered.sort(
            key=lambda o: (
                -float(o.get("stipend_eur_monthly") or 0.0),
                -int(o.get("ai_score") or 0),
            )
        )
    elif sort_by == "За дедлайном (найближчі)":
        filtered.sort(
            key=lambda o: (
                parse_date_safe(o.get("deadline", "")) or date(2099, 12, 31),
                -int(o.get("ai_score") or 0),
            )
        )
    else:
        filtered.sort(key=lambda o: str(o.get("created_at") or ""), reverse=True)

    with st.expander("➕ Додати вакансію / грант вручну", expanded=False):
        with st.form("manual_opp_form"):
            m_col1, m_col2 = st.columns(2)
            with m_col1:
                m_title = st.text_input("Назва позиції*")
                m_org = st.text_input("Організація*")
                m_url = st.text_input("Посилання (URL)*")
            with m_col2:
                m_type = st.selectbox("Тип", type_options)
                m_fmt = st.selectbox("Формат", custom_formats)
                m_paid = st.text_input("Оплата / стипендія", value="Уточнюється")
                m_deadline = st.date_input("Дедлайн", value=date.today())
            m_desc = st.text_area("Опис вакансії / вимоги", height=110)
            m_submit = st.form_submit_button("Оцінити через AI та додати", type="primary")

        if m_submit:
            if not m_title.strip() or not m_url.strip():
                st.error("Вкажіть хоча б назву та URL.")
            else:
                raw_opp = {
                    "url": m_url.strip(),
                    "source_name": "Manual",
                    "title": m_title.strip(),
                    "organization": m_org.strip() or "Не вказано",
                    "opp_type": m_type,
                    "format_location": m_fmt,
                    "is_paid": m_paid.strip(),
                    "deadline": m_deadline.isoformat(),
                    "raw_description": m_desc.strip(),
                }
                eval_res = ai.evaluate_opportunity(raw_opp, settings, idx=1, total=1)
                if eval_res.get("is_paid_by_student"):
                    st.warning(
                        f"Не додано: виявлено плату зі сторони студента ({eval_res.get('ai_summary', '')})."
                    )
                else:
                    raw_opp.update(eval_res)
                    added_id = db.add_opportunity(raw_opp)
                    if added_id:
                        st.success("Можливість додана в стрічку!")
                        st.rerun()
                    else:
                        st.warning("Такий URL уже є в базі (захист від дублів).")

    auto_note = (
        f" · Авто-приховано нижче {auto_hide_threshold}: **{auto_hidden_in_view}**"
        if auto_hide_enabled and auto_hidden_in_view
        else ""
    )
    st.caption(f"Показано можливостей: **{len(filtered)}** із {len(visible_opps)} активних{auto_note}.")

    if not filtered:
        st.info("За поточними фільтрами можливостей не знайдено. Змініть фільтри або оновіть базу.")
        return

    # Пагінація по 20 карток на сторінку
    total_pages = max(1, math.ceil(len(filtered) / FEED_PAGE_SIZE))
    cur_page = min(max(1, int(st.session_state.get("feed_page", 1))), total_pages)
    st.session_state["feed_page"] = cur_page
    start_idx = (cur_page - 1) * FEED_PAGE_SIZE
    end_idx = start_idx + FEED_PAGE_SIZE
    page_items = filtered[start_idx:end_idx]

    if total_pages > 1:
        p1, p2, p3 = st.columns([1, 2, 1])
        with p1:
            if st.button("⬅️ Попередня", disabled=(cur_page <= 1), key="feed_prev_top", use_container_width=True):
                st.session_state["feed_page"] = cur_page - 1
                st.rerun()
        with p2:
            st.markdown(
                f"<div style='text-align:center; padding-top:0.4rem;'>Сторінка <b>{cur_page}</b> з <b>{total_pages}</b> (показано {start_idx+1}–{min(end_idx, len(filtered))})</div>",
                unsafe_allow_html=True,
            )
        with p3:
            if st.button("Наступна ➡️", disabled=(cur_page >= total_pages), key="feed_next_top", use_container_width=True):
                st.session_state["feed_page"] = cur_page + 1
                st.rerun()

    for opp in page_items:
        opp_id = str(opp["id"])
        score = int(opp.get("ai_score") or 0)
        score_cls = _score_badge_class(score)
        deadline_str = str(opp.get("deadline") or "Не вказано")
        dl_date = parse_date_safe(deadline_str)
        dl_hint = ""
        if dl_date:
            days_left = (dl_date - date.today()).days
            dl_hint = f" ({days_left} дн.)" if days_left >= 0 else " (прострочено)"

        pay_cls, pay_label = _format_payment_badge(opp)
        is_fav = bool(opp.get("is_favorite", False))
        badge_parts = [f'<span class="badge {score_cls}">AI Score: {score}/100</span>']
        if is_fav:
            badge_parts.append('<span class="badge badge-score-mid">★ Обране</span>')
        badge_parts.extend(
            [
                f'<span class="badge badge-info">{opp.get("source_name", "Source")}</span>',
                f'<span class="badge badge-neutral">{opp.get("opp_type", "")}</span>',
                f'<span class="badge badge-neutral">{opp.get("format_location", "")}</span>',
                f'<span class="badge {pay_cls}">{pay_label}</span>',
                f'<span class="badge badge-neutral">⏳ Дедлайн: {deadline_str}{dl_hint}</span>',
            ]
        )
        badges_html = f'<div style="margin-bottom:0.35rem;">{"".join(badge_parts)}</div>'

        with st.container(border=True, key=f"card_{opp_id}"):
            st.markdown(badges_html, unsafe_allow_html=True)
            st.markdown(f"#### {opp.get('title')}")
            st.caption(f"🏛️ **{opp.get('organization')}** · 🔗 [{opp.get('url')}]({opp.get('url')})")
            st.write(opp.get("ai_summary") or opp.get("raw_description", "")[:240])

            b1, b2, b3, b4, _ = st.columns([1.25, 1.35, 1.1, 0.95, 1.0])
            with b1:
                is_expanded = opp_id in st.session_state["expanded_opp_ids"]
                btn_label = "🔽 Згорнути деталі" if is_expanded else "Детальніше і вимоги"
                if st.button(btn_label, key=f"details_{opp_id}", use_container_width=True):
                    if is_expanded:
                        st.session_state["expanded_opp_ids"].discard(opp_id)
                    else:
                        st.session_state["expanded_opp_ids"].add(opp_id)
                    st.rerun()
            with b2:
                if st.button("✍️ В роботу (Мастерська)", key=f"work_{opp_id}", type="primary", use_container_width=True):
                    if opp.get("status") == "new":
                        db.update_opportunity(opp_id, {"status": "in_progress"})
                    reqs = opp.get("ai_requirements") or {}
                    docs = reqs.get("documents_required") or ["CV", "Мотиваційний лист"]
                    if not db.get_application_by_opportunity(opp_id):
                        db.upsert_application(
                            opp_id,
                            {
                                "title": opp.get("title", ""),
                                "organization": opp.get("organization", ""),
                                "conditions_notes": reqs.get("conditions", opp.get("is_paid", "")),
                                "checklist": [{"item": str(d), "done": False} for d in docs],
                            },
                        )
                    st.session_state["selected_opp_id"] = opp_id
                    st.session_state["pending_tab"] = TABS[1]
                    st.rerun()
            with b3:
                fav_label = "★ В обраному" if is_fav else "⭐ В обране"
                if st.button(fav_label, key=f"fav_{opp_id}", use_container_width=True):
                    db.update_opportunity(opp_id, {"is_favorite": not is_fav})
                    st.rerun()
            with b4:
                if st.button("❌ Приховати", key=f"hide_{opp_id}", use_container_width=True):
                    db.update_opportunity(opp_id, {"status": "ignored"})
                    st.session_state["expanded_opp_ids"].discard(opp_id)
                    st.rerun()

            if opp_id in st.session_state["expanded_opp_ids"]:
                reqs = opp.get("ai_requirements") or {}
                st.divider()
                r_col1, r_col2 = st.columns(2)
                with r_col1:
                    st.markdown(f"**Кого шукають:** {reqs.get('who_they_seek', 'Не розпізнано')}")
                    st.markdown(f"**Відповідність курсу:** {reqs.get('year_eligibility', 'Потрібна перевірка')}")
                    st.markdown(f"**Умови:** {reqs.get('conditions', opp.get('is_paid', ''))}")
                with r_col2:
                    docs = reqs.get("documents_required") or []
                    st.markdown("**Необхідні документи:**")
                    for doc in docs:
                        st.markdown(f"- {doc}")
                    skills = reqs.get("key_skills") or []
                    if skills:
                        st.markdown(f"**Ключові навички:** {', '.join(skills)}")
                with st.expander("Повний текст оголошення"):
                    st.write(opp.get("raw_description") or "Опис відсутній.")

    if total_pages > 1:
        pb1, pb2, pb3 = st.columns([1, 2, 1])
        with pb1:
            if st.button("⬅️ Попередня", disabled=(cur_page <= 1), key="feed_prev_bot", use_container_width=True):
                st.session_state["feed_page"] = cur_page - 1
                st.rerun()
        with pb2:
            st.markdown(
                f"<div style='text-align:center; padding-top:0.4rem;'>Сторінка <b>{cur_page}</b> з <b>{total_pages}</b></div>",
                unsafe_allow_html=True,
            )
        with pb3:
            if st.button("Наступна ➡️", disabled=(cur_page >= total_pages), key="feed_next_bot", use_container_width=True):
                st.session_state["feed_page"] = cur_page + 1
                st.rerun()


# ------------------------------------------------------------------
# Tab 2: Application Studio (Split Screen)
# ------------------------------------------------------------------
def render_application_studio(db: DatabaseManager, ai: CareerAIEngine, settings: dict[str, Any]) -> None:
    st.subheader("✍️ Мастерська подачі (Application Studio)")

    all_opps = db.get_opportunities(include_ignored=False)
    studio_opps = [o for o in all_opps if o.get("status") != "ignored"]
    if not studio_opps:
        st.info("Немає можливостей для підготовки заявки. Додайте або оберіть у Стрічці можливостей.")
        return

    studio_opps.sort(
        key=lambda o: (0 if o.get("status") == "in_progress" else 1, -int(o.get("ai_score") or 0))
    )
    opp_map = {str(o["id"]): o for o in studio_opps}
    opp_ids = list(opp_map.keys())

    default_id = st.session_state.get("selected_opp_id")
    default_idx = opp_ids.index(default_id) if default_id in opp_ids else 0

    selected_id = st.selectbox(
        "Оберіть можливість для підготовки пакету документів:",
        options=opp_ids,
        index=default_idx,
        format_func=lambda oid: f"[{opp_map[oid].get('status', '')}] {opp_map[oid].get('title')} — {opp_map[oid].get('organization')}",
    )
    st.session_state["selected_opp_id"] = selected_id
    opp = opp_map[selected_id]

    app_record = db.get_application_by_opportunity(selected_id) or {}
    reqs = opp.get("ai_requirements") or {}
    profile = db.get_user_profile()

    left_col, right_col = st.columns([1, 1.25], gap="large")

    with left_col:
        with st.container(border=True):
            st.markdown(f"### 📋 Вимоги: {opp.get('title')}")
            st.caption(f"🏛️ {opp.get('organization')} · ⏳ Дедлайн: {opp.get('deadline') or 'Не вказано'}")

            if st.button("🔎 Глибокий розбір вимог (Hydrogen AI)", use_container_width=True):
                status_area = st.empty()
                deep = ai.analyze_requirements_deep(
                    opp,
                    profile,
                    settings,
                    status_cb=lambda m: status_area.info(m),
                )
                db.update_opportunity(selected_id, {"ai_requirements_json": deep})
                st.success("Вимоги оновлено!")
                st.rerun()

            st.markdown(f"**Кого шукають:** {reqs.get('who_they_seek', 'Уточніть за описом')}")
            eligible = reqs.get("is_eligible_for_year", True)
            elig_icon = "✅" if eligible else "⚠️"
            st.markdown(f"**{elig_icon} Курс:** {reqs.get('year_eligibility', settings.get('academic_year'))}")
            st.markdown(f"**Умови:** {reqs.get('conditions', opp.get('is_paid', ''))}")
            if reqs.get("fit_analysis"):
                st.info(f"**Аналіз відповідності:** {reqs['fit_analysis']}")

            st.divider()
            st.markdown("#### ✅ Чек-лист документів")
            checklist = app_record.get("checklist") or [
                {"item": str(d), "done": False}
                for d in (reqs.get("documents_required") or ["CV", "Мотиваційний лист"])
            ]

            updated_checklist: list[dict[str, Any]] = []
            for idx, entry in enumerate(checklist):
                label = str(entry.get("item") or f"Документ {idx+1}")
                checked = st.checkbox(
                    label,
                    value=bool(entry.get("done", False)),
                    key=f"chk_{selected_id}_{idx}",
                )
                updated_checklist.append({"item": label, "done": checked})

            new_doc_col, add_doc_col = st.columns([3, 1])
            with new_doc_col:
                custom_doc = st.text_input("Додати пункт", placeholder="Напр.: Лист-підтвердження з університету", label_visibility="collapsed", key=f"new_doc_{selected_id}")
            with add_doc_col:
                if st.button("➕", key=f"add_doc_btn_{selected_id}", use_container_width=True):
                    if custom_doc.strip():
                        updated_checklist.append({"item": custom_doc.strip(), "done": False})
                        db.upsert_application(
                            selected_id,
                            {
                                "title": opp.get("title", ""),
                                "organization": opp.get("organization", ""),
                                "checklist": updated_checklist,
                            },
                        )
                        st.rerun()

            if st.button("Зберегти чек-лист", key=f"save_chk_{selected_id}"):
                db.upsert_application(
                    selected_id,
                    {
                        "title": opp.get("title", ""),
                        "organization": opp.get("organization", ""),
                        "checklist": updated_checklist,
                    },
                )
                st.success("Чек-лист збережено.")

    with right_col:
        with st.container(border=True):
            st.markdown("### ✉️ Мотиваційний лист")
            if not profile.get("style_samples"):
                st.warning("Додайте 2–5 прикладів ваших робіт у вкладці «База знань і мій стиль», щоб ШІ точно відтворив ваш голос.")

            extra_notes = st.text_input(
                "Додатковий акцент для ШІ (необов'язково)",
                placeholder="Напр.: підкреслити досвід кількісного аналізу FDI та знання литовської B1",
                key=f"extra_{selected_id}",
            )

            gen_col1, _ = st.columns([1.6, 1])
            with gen_col1:
                if st.button("✨ Згенерувати чернетку в моєму стилі", type="primary", use_container_width=True):
                    status_box = st.empty()
                    with st.spinner("Аналізую зразки вашого стилю, факти з CV та готую лист..."):
                        draft, used_model = ai.generate_cover_letter(
                            opp=opp,
                            requirements=reqs,
                            user_profile=profile,
                            search_settings=settings,
                            extra_instructions=extra_notes,
                            status_cb=lambda m: status_box.info(m),
                        )
                    db.upsert_application(
                        selected_id,
                        {
                            "title": opp.get("title", ""),
                            "organization": opp.get("organization", ""),
                            "draft_letter": draft,
                            "checklist": updated_checklist,
                            "conditions_notes": app_record.get("conditions_notes") or reqs.get("conditions", ""),
                        },
                    )
                    st.session_state[f"draft_area_{selected_id}"] = draft
                    st.success(f"Чернетку згенеровано (модель: `{used_model}`).")
                    st.rerun()

            letter_key = f"draft_area_{selected_id}"
            if letter_key not in st.session_state:
                st.session_state[letter_key] = app_record.get("draft_letter", "")

            letter_text = st.text_area(
                "Редактор листа",
                key=letter_key,
                height=340,
                placeholder="Тут з'явиться згенерована чернетка або ви можете написати лист вручну...",
            )

            btn_draft, btn_submit = st.columns([1, 1.5])
            with btn_draft:
                if st.button("📝 Зберегти чернетку", use_container_width=True):
                    db.upsert_application(
                        selected_id,
                        {
                            "title": opp.get("title", ""),
                            "organization": opp.get("organization", ""),
                            "draft_letter": letter_text,
                            "checklist": updated_checklist,
                        },
                    )
                    db.update_opportunity(selected_id, {"status": "in_progress"})
                    st.success("Чернетку збережено.")

            with btn_submit:
                if st.button("💾 Зберегти фінальний лист і відмітити як ВІДПРАВЛЕНО", type="primary", use_container_width=True):
                    today_iso = date.today().isoformat()
                    db.upsert_application(
                        selected_id,
                        {
                            "title": opp.get("title", ""),
                            "organization": opp.get("organization", ""),
                            "draft_letter": letter_text,
                            "applied_date": today_iso,
                            "conditions_notes": app_record.get("conditions_notes") or reqs.get("conditions", ""),
                            "checklist": updated_checklist,
                        },
                    )
                    db.update_opportunity(selected_id, {"status": "applied"})
                    st.success(f"Заявку відмічено як ВІДПРАВЛЕНО ({today_iso}) та перенесено у Трекер!")
                    st.session_state["pending_tab"] = TABS[2]
                    st.rerun()


# ------------------------------------------------------------------
# Tab 3: Application Tracker
# ------------------------------------------------------------------
def render_tracker(db: DatabaseManager) -> None:
    st.subheader("📊 Трекер подач (Application Tracker)")

    apps = db.get_applications()
    opps_by_id = {str(o["id"]): o for o in db.get_opportunities(include_ignored=True)}

    tracked_rows: list[dict[str, Any]] = []
    today = date.today()

    for app_item in apps:
        opp_id = str(app_item.get("opportunity_id") or "")
        opp = opps_by_id.get(opp_id, {})
        opp_status = str(opp.get("status") or "in_progress")
        applied_str = str(app_item.get("applied_date") or "").strip()

        if opp_status not in TRACKER_STATUS_LABELS and not applied_str:
            continue

        applied_dt = parse_date_safe(applied_str)
        days_since_applied: int | str = (today - applied_dt).days if applied_dt else "—"

        add_req_date, add_req_text = extract_deadline_from_additional_req(
            app_item.get("additional_requests", "")
        )
        opp_deadline = parse_date_safe(opp.get("deadline", ""))
        target_dl = add_req_date or opp_deadline
        days_to_dl: int | str = (target_dl - today).days if target_dl else "—"

        tracked_rows.append(
            {
                "app": app_item,
                "opp": opp,
                "opp_id": opp_id,
                "status_code": opp_status if opp_status in TRACKER_STATUS_LABELS else "applied",
                "status_label": TRACKER_STATUS_LABELS.get(opp_status, "Відправлено"),
                "days_since_applied": days_since_applied,
                "days_to_dl": days_to_dl,
                "target_dl_str": target_dl.isoformat() if target_dl else "—",
                "add_req_date": add_req_date,
                "add_req_text": add_req_text,
            }
        )

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Усього поданих заявок", len(tracked_rows))
    m2.metric(
        "Додаткові запити",
        sum(1 for r in tracked_rows if r["status_code"] == "additional_req"),
    )
    m3.metric(
        "Інтерв'ю / Оффери",
        sum(1 for r in tracked_rows if r["status_code"] in ("interview", "offer")),
    )
    m4.metric(
        "Отримано відповідь",
        sum(1 for r in tracked_rows if str(r["app"].get("response_received")) == "Так"),
    )

    if not tracked_rows:
        st.info("У трекері ще немає відправлених заявок. Завершіть підготовку листа у Мастерській подачі.")
        return

    table_data = [
        {
            "Позиція": r["app"].get("title") or r["opp"].get("title"),
            "Організація": r["app"].get("organization") or r["opp"].get("organization"),
            "Статус": r["status_label"],
            "Дата подачі": r["app"].get("applied_date") or "—",
            "Днів з подачі": r["days_since_applied"],
            "Найближчий дедлайн": r["target_dl_str"],
            "Днів до дедлайну / дозапиту": r["days_to_dl"],
            "Відповідь": r["app"].get("response_received") or "Ні",
            "Умови": r["app"].get("conditions_notes") or r["opp"].get("is_paid", ""),
        }
        for r in tracked_rows
    ]
    st.dataframe(pd.DataFrame(table_data), use_container_width=True, hide_index=True)

    st.divider()
    st.markdown("### ✏️ Редагувати картку поданої заявки")
    selected_idx = st.selectbox(
        "Оберіть заявку для редагування",
        options=list(range(len(tracked_rows))),
        format_func=lambda i: f"{tracked_rows[i]['app'].get('title')} ({tracked_rows[i]['status_label']})",
    )
    row = tracked_rows[selected_idx]
    app_item = row["app"]
    opp_id = row["opp_id"]

    with st.form(f"tracker_edit_{app_item['id']}"):
        ec1, ec2, ec3 = st.columns(3)
        status_keys = list(TRACKER_STATUS_LABELS.keys())
        cur_status_idx = status_keys.index(row["status_code"]) if row["status_code"] in status_keys else 0
        with ec1:
            new_status = st.selectbox(
                "Статус заявки",
                options=status_keys,
                index=cur_status_idx,
                format_func=lambda k: TRACKER_STATUS_LABELS[k],
            )
            applied_dt_val = parse_date_safe(app_item.get("applied_date", "")) or today
            new_applied_date = st.date_input("Дата подачі", value=applied_dt_val)
        with ec2:
            resp_idx = 0 if str(app_item.get("response_received")) == "Так" else 1
            new_resp_received = st.selectbox("Чи отримано відповідь?", ["Так", "Ні"], index=resp_idx)
            add_dl_default = row["add_req_date"] or today
            use_add_dl = st.checkbox("Є дедлайн дозапиту", value=row["add_req_date"] is not None)
            new_add_dl = st.date_input("Дедлайн дозапиту", value=add_dl_default)
        with ec3:
            new_conditions = st.text_input(
                "Умови (оплата/стипендія)",
                value=str(app_item.get("conditions_notes") or ""),
            )

        new_add_req_text = st.text_input(
            "Що додатково запросили та дедлайн",
            value=row["add_req_text"],
            placeholder="Напр.: Надіслати рекомендаційний лист та транскрипт",
        )
        new_resp_notes = st.text_area(
            "Нотатки щодо фідбеку / інтерв'ю",
            value=str(app_item.get("response_notes") or ""),
            height=90,
        )
        with st.expander("Збережений текст відправленого листа"):
            new_letter = st.text_area(
                "Текст листа",
                value=str(app_item.get("draft_letter") or ""),
                height=220,
            )

        saved = st.form_submit_button("💾 Оновити картку в трекері", type="primary")

    if saved:
        combined_add_req = (
            f"{new_add_dl.isoformat()} | {new_add_req_text.strip()}"
            if (use_add_dl and new_add_req_text.strip())
            else new_add_req_text.strip()
        )
        db.update_application(
            str(app_item["id"]),
            {
                "applied_date": new_applied_date.isoformat(),
                "response_received": new_resp_received,
                "response_notes": new_resp_notes.strip(),
                "additional_requests": combined_add_req,
                "conditions_notes": new_conditions.strip(),
                "draft_letter": new_letter,
            },
        )
        if opp_id:
            db.update_opportunity(opp_id, {"status": new_status})
        st.success("Картку оновлено!")
        st.rerun()


# ------------------------------------------------------------------
# Tab 4: Profile & Style Vault
# ------------------------------------------------------------------
def render_profile_vault(db: DatabaseManager) -> None:
    st.subheader("🧠 База знань і мій стиль (Profile & Style Vault)")
    profile = db.get_user_profile()
    cv_text = str(profile.get("cv_text") or "")
    style_samples: list[dict[str, str]] = list(profile.get("style_samples") or [])

    col_cv, col_style = st.columns(2, gap="large")

    with col_cv:
        with st.container(border=True):
            st.markdown("### 📄 Актуальне CV")
            uploaded_cv = st.file_uploader(
                "Завантажити CV (.pdf, .docx, .txt)",
                type=["pdf", "docx", "txt"],
                key="cv_uploader",
            )
            if uploaded_cv is not None:
                if st.button("📥 Витягти текст із завантаженого CV", use_container_width=True):
                    try:
                        extracted = extract_text_from_bytes(uploaded_cv.name, uploaded_cv.getvalue())
                        db.save_user_profile(extracted, style_samples)
                        st.session_state["cv_editor_area"] = extracted
                        st.success(f"CV імпортовано з {uploaded_cv.name}!")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Помилка читання файлу: {exc}")

            if "cv_editor_area" not in st.session_state:
                st.session_state["cv_editor_area"] = cv_text

            edited_cv = st.text_area(
                "Текст CV (використовується ШІ як єдине джерело фактів)",
                key="cv_editor_area",
                height=340,
            )
            if st.button("💾 Зберегти CV", type="primary", use_container_width=True):
                db.save_user_profile(edited_cv, style_samples)
                st.success("CV збережено в базі!")

    with col_style:
        with st.container(border=True):
            st.markdown("### ✍️ Зразки мого стилю (2–5 реальних робіт)")
            st.caption(
                "Завантажте есе з міжнародних відносин, курсові чи попередні мотиваційні листи — "
                "ШІ аналізуватиме вашу лексику, ритм речень та аргументацію."
            )

            uploaded_samples = st.file_uploader(
                "Завантажити файли прикладів (.pdf, .docx, .txt)",
                type=["pdf", "docx", "txt"],
                accept_multiple_files=True,
                key="samples_uploader",
            )
            if uploaded_samples:
                if st.button("📥 Додати завантажені файли до зразків стилю", use_container_width=True):
                    added = 0
                    for uf in uploaded_samples:
                        try:
                            text = extract_text_from_bytes(uf.name, uf.getvalue())
                            if text.strip():
                                style_samples.append(
                                    {
                                        "id": f"sample-{len(style_samples)+1}-{uf.name}",
                                        "title": uf.name,
                                        "text": text,
                                    }
                                )
                                added += 1
                        except Exception as exc:
                            st.error(f"{uf.name}: {exc}")
                    if added:
                        db.save_user_profile(cv_text, style_samples[:5])
                        st.success(f"Додано зразків: {added} (максимум зберігається 5).")
                        st.rerun()

            with st.expander("➕ Додати зразок текстом вручну"):
                with st.form("add_text_sample_form"):
                    s_title = st.text_input("Назва роботи", placeholder="Напр.: Есе про розширення ЄС")
                    s_text = st.text_area("Текст роботи", height=160)
                    s_add = st.form_submit_button("Додати зразок")
                if s_add and s_text.strip():
                    style_samples.append(
                        {
                            "id": f"sample-manual-{len(style_samples)+1}",
                            "title": s_title.strip() or f"Зразок #{len(style_samples)+1}",
                            "text": s_text.strip(),
                        }
                    )
                    db.save_user_profile(cv_text, style_samples[:5])
                    st.success("Зразок додано!")
                    st.rerun()

            st.divider()
            st.markdown(f"**Збережені зразки ({len(style_samples)}/5):**")
            if not style_samples:
                st.info("Зразків ще немає.")
            for idx, sample in enumerate(style_samples):
                with st.expander(f"📄 {sample.get('title', f'Зразок {idx+1}')}"):
                    st.write(sample.get("text", "")[:1500])
                    if st.button("🗑️ Видалити зразок", key=f"del_sample_{idx}"):
                        remaining = [s for i, s in enumerate(style_samples) if i != idx]
                        db.save_user_profile(cv_text, remaining)
                        st.rerun()


# ------------------------------------------------------------------
# Tab 5: User Guide
# ------------------------------------------------------------------
def render_guide() -> None:
    top_col1, top_col2 = st.columns([3, 1.4])
    with top_col1:
        st.subheader("📖 Як користуватися додатком (Гід по роботі)")
    with top_col2:
        if st.button(
            "⬅️ Повернутися до стрічки можливостей",
            type="primary",
            use_container_width=True,
            key="guide_back_top",
        ):
            st.session_state["pending_tab"] = TABS[0]
            st.rerun()

    with st.container(border=True):
        st.markdown(
            """
            ### 1. Бічна панель: Оновлення бази та налаштування профілю
            - **🔄 Оновити базу можливостей:** запускає парсери (*Work in Lithuania, CVbankas.lt, ErasmusIntern, EuroBrussels, ReliefWeb, Opportunity Desk*).
              Кожен парсер перевіряє оголошення від нових до старих і **автоматично зупиняється на 3 дублях поспіль** (щоб не витрачати API-квоту).
              Нові оголошення оцінюються через `gemini-3.5-flash-lite` із безпечною паузою **4.5 сек** між запитами.
            - **⚙️ Гнучкі теги (Теми, Формати/Локації, Типи):** ви можете додавати власні теги (наприклад, *Літня школа*, *Волонтерство*, *Брюссель*, *Скандинавія*, *ESG*) або прибирати зайві.
            - **Навіщо кнопка «💾 Зберегти»?** Вона записує обрані курс, сезон, теми, формати, типи та поріг авто-приховування в Google Таблицю для **майбутніх** запусків парсингу та фільтрації. Старі картки при цьому не перераховуються (0 запитів до AI).
            - **Навіщо кнопка «🔁 Переоцінити»?** Якщо ви суттєво змінили курс або теми інтересів, «Переоцінити» проганяє всі поточні активні оголошення в базі через AI за новими правилами та оновлює їхні `AI Score` і саммари.
            """
        )

    with st.container(border=True):
        st.markdown(
            """
            ### 2. Що означає «Мін. AI-рейтинг» та автоматичний жорсткий відсів
            - **Шкала `0–100`:**
              - **80–100 (зелений):** ідеальний збіг із вашим 2-м курсом бакалаврату, спеціальністю (*IR, Economics, Development*), форматом та темами.
              - **55–79 (жовтий):** частковий збіг (варто переглянути вимоги вручну).
              - **1 (червоний `[НЕРЕЛЕВАНТНО]`):** AI автоматично ставить рейтинг **1**, якщо програма:
                1. призначена **для організацій / НКО / юридичних осіб**, а не для індивідуального студента;
                2. це конкурс чи інкубатор **для сформованих команд або стартапів**;
                3. суворо вимагає **диплом магістра або статус PhD / Postdoc**.
            - **Двосторонній слайдер «AI-рейтинг (діапазон збігу)» у Стрічці** дозволяє задати як нижній, так і верхній поріг рейтингу без зміни бази.
            - **Перемикач «Приховувати оголошення нижче порогу рейтингу автоматично»** в налаштуваннях прибирає з подачі все, що набрало менше заданого порогу (наприклад, `35`), включно з усіма картками `ai_score = 1`.
            """
        )

    with st.container(border=True):
        st.markdown(
            """
            ### 3. Як додати вакансію вручну (з LinkedIn, Instagram чи сайту компанії) та згенерувати лист
            1. У вкладці **«🔍 Стрічка можливостей»** розгорніть блок **«➕ Додати вакансію / грант вручну»**.
            2. Заповніть поля:
               - **Назва позиції*** та **Організація*** (як вказано в пості чи оголошенні);
               - **Посилання (URL)*** — скопіюйте точний лінк на пост або сторінку подачі (він захищає від дублів);
               - **Тип**, **Формат**, **Оплата / стипендія** та **Дедлайн**;
               - **Опис вакансії / вимоги** — вставте весь текст вимог (кого шукають, обов'язки, документи). Чим детальніший текст, тим точніше AI розкладе вимоги.
            3. Натисніть **«Оцінити через AI та додати»** — картка отримає `AI Score` та структурований список вимог.
            4. На картці натисніть **«✍️ В роботу (Мастерська)»** — відкриється **Мастерська подачі**, де:
               - ліворуч буде чек-лист документів (за потреби натисніть *«🔎 Глибокий розбір вимог»*);
               - праворуч натисніть **«✨ Згенерувати чернетку в моєму стилі»** — `gemini-4-hydrogen` (або резервна `gemini-3.8-flash` при 429) вивчить ваші зразки з вкладки **«🧠 База знань і мій стиль»**, візьме реальні факти з вашого CV і напише живий лист без шаблонних кліше.
            5. Відредагуйте текст і натисніть **«💾 Зберегти фінальний лист і відмітити як ВІДПРАВЛЕНО»** — заявка з датою подачі потрапить у **📊 Трекер подач**.
            """
        )

    with st.container(border=True):
        st.markdown(
            """
            ### 4. Авторизація та збереження входу
            - Після входу з галочкою **«Запам'ятати вхід у браузері на 14 днів»** підписана cookie зберігає вашу сесію при оновленні сторінки або повторному відкритті вкладки.
            - Натискання **«🚪 Вийти (Logout)»** миттєво очищає cookie.
            - На екрані входу в спойлері **«🔑 Забули пароль або хочете його змінити?»** можна задати новий пароль, підтвердивши право власності вашим `GEMINI_API_KEY`.
            """
        )

    if st.button(
        "⬅️ Повернутися до стрічки можливостей",
        type="primary",
        key="guide_back_bottom",
    ):
        st.session_state["pending_tab"] = TABS[0]
        st.rerun()


# ------------------------------------------------------------------
# Main Entrypoint
# ------------------------------------------------------------------
def main() -> None:
    init_session_state()

    if not st.session_state["authenticated"]:
        render_login_screen()
        return

    if st.session_state.get("pending_cookie_set"):
        inject_set_cookie_js(str(st.session_state.pop("pending_cookie_set")))

    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)
    db = get_db()
    ai = get_ai()
    settings = render_sidebar(db, ai)

    st.title("🎓 Personal Career & Opportunity Studio")
    st.caption(
        f"Профіль: **{settings.get('academic_year')}** · Сезон: **{settings.get('target_season')}** · "
        f"Теми: {', '.join(settings.get('topics', []))}"
    )

    if st.session_state.get("pending_tab") in TABS:
        target_tab = st.session_state.pop("pending_tab")
        st.session_state["active_tab"] = target_tab
        st.session_state["main_nav_radio"] = target_tab
    elif "main_nav_radio" not in st.session_state:
        st.session_state["main_nav_radio"] = (
            st.session_state["active_tab"]
            if st.session_state["active_tab"] in TABS
            else TABS[0]
        )

    selected_tab = st.radio(
        "Навігація",
        options=TABS,
        horizontal=True,
        label_visibility="collapsed",
        key="main_nav_radio",
    )
    st.session_state["active_tab"] = selected_tab

    if selected_tab == TABS[0]:
        render_discovery_feed(db, ai, settings)
    elif selected_tab == TABS[1]:
        render_application_studio(db, ai, settings)
    elif selected_tab == TABS[2]:
        render_tracker(db)
    elif selected_tab == TABS[3]:
        render_profile_vault(db)
    elif selected_tab == TABS[4]:
        render_guide()


if __name__ == "__main__":
    main()
