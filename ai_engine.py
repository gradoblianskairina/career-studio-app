"""Gemini AI engine with strict Free-Tier rate limiting, session counters, and fallback."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from google import genai
from google.genai import types

from config import (
    FALLBACK_WAIT_SEC,
    HYDROGEN_DELAY_SEC,
    LITE_DELAY_SEC,
    MODEL_FALLBACK,
    MODEL_HYDROGEN,
    MODEL_LITE,
    get_secret,
)
from filters import extract_stipend_eur, infer_funding_type, is_student_paid_program

ProgressCallback = Callable[[int, int, str], None]
StatusCallback = Callable[[str], None]


class SessionRateLimiter:
    """Tracks per-model timestamps and session request counts."""

    def __init__(
        self,
        lite_delay: float = LITE_DELAY_SEC,
        hydrogen_delay: float = HYDROGEN_DELAY_SEC,
        fallback_wait: float = FALLBACK_WAIT_SEC,
    ) -> None:
        self.lite_delay = lite_delay
        self.hydrogen_delay = hydrogen_delay
        self.fallback_wait = fallback_wait
        self.last_call_ts: dict[str, float] = {}
        self.usage: dict[str, int] = {
            "lite": 0,
            "hydrogen": 0,
            "fallback": 0,
        }

    def wait_for_slot(
        self,
        bucket: str,
        min_delay: float,
        sleep_fn: Callable[[float], None] = time.sleep,
        on_wait: Callable[[float], None] | None = None,
    ) -> float:
        """Enforce minimum delay since the previous call to the same model bucket."""
        now = time.monotonic()
        last = self.last_call_ts.get(bucket)
        waited = 0.0
        if last is not None:
            elapsed = now - last
            remaining = min_delay - elapsed
            if remaining > 0:
                if on_wait:
                    on_wait(remaining)
                sleep_fn(remaining)
                waited = remaining
        self.last_call_ts[bucket] = time.monotonic()
        return waited

    def record_call(self, bucket: str) -> None:
        self.usage[bucket] = self.usage.get(bucket, 0) + 1

    def get_usage(self) -> dict[str, int]:
        return dict(self.usage)


def _is_quota_or_transient_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    markers = (
        "429",
        "resource_exhausted",
        "quota",
        "rate limit",
        "too many requests",
        "503",
        "500",
        "unavailable",
        "temporarily",
        "not found",
        "404",
    )
    return any(m in msg for m in markers)


def _detect_hard_disqualification(opp: dict[str, Any]) -> str | None:
    """Detect non-individual, startup/team, or Master/PhD-only requirements."""
    text_blob = " ".join(
        [
            str(opp.get("title", "")),
            str(opp.get("organization", "")),
            str(opp.get("raw_description", "")),
        ]
    ).lower()

    org_markers = (
        "for organizations",
        "for organisations",
        "for ngos",
        "for non-profits",
        "for nonprofits",
        "legal entities only",
        "registered organizations",
        "registered ngos",
        "civil society organizations",
        "capacity building grant for ngos",
        "apply as an organization",
        "eligible applicants: organizations",
        "eligible applicants: ngos",
        "municipalities and ngos",
    )
    if any(m in text_blob for m in org_markers):
        return "Програма призначена для організацій / НКО / юридичних осіб, а не для індивідуального студента."

    team_markers = (
        "for student startups",
        "student startups",
        "startup teams",
        "for startups",
        "pre-seed",
        "accelerator for teams",
        "incubator for startups",
        "team of 2",
        "team of 3",
        "teams of ",
        "co-founders",
        "early-stage startup",
        "venture building",
        "existing teams only",
    )
    if any(m in text_blob for m in team_markers):
        return "Конкурс/інкубатор для сформованих команд або студентських стартапів, а не індивідуальна подача."

    degree_markers = (
        "master's degree required",
        "masters degree required",
        "master degree required",
        "must hold a master",
        "completed master",
        "phd required",
        "doctorate required",
        "doctoral candidate",
        "phd students only",
        "postdoc",
        "postdoctoral",
        "post-doctoral",
        "doctoral researchers",
    )
    if any(m in text_blob for m in degree_markers):
        return "Суворо вимагається диплом магістра або статус PhD / Postdoc."

    return None


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


class CareerAIEngine:
    """Hybrid Gemini AI controller using google-genai with automatic fallback."""

    def __init__(
        self,
        rate_limiter: SessionRateLimiter | None = None,
        api_key: str | None = None,
        client: Any | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rate_limiter = rate_limiter or SessionRateLimiter()
        self.api_key = api_key if api_key is not None else (get_secret("GEMINI_API_KEY") or "")
        self.sleep_fn = sleep_fn
        self._client = client
        if self._client is None and self.api_key:
            self._client = genai.Client(api_key=self.api_key)

    @property
    def is_live(self) -> bool:
        return self._client is not None

    # ------------------------------------------------------------------
    # Low-level Gemini calls with rate limits
    # ------------------------------------------------------------------
    def _call_lite(
        self,
        prompt: str,
        system_instruction: str,
        idx: int = 1,
        total: int = 1,
        progress_cb: ProgressCallback | None = None,
    ) -> str:
        msg = (
            f"Аналізую оголошення {idx} з {total} "
            f"(витримую паузу {self.rate_limiter.lite_delay} сек для захисту лімітів API)..."
        )
        if progress_cb:
            progress_cb(idx, total, msg)

        # Обов'язкова пауза >= 4.5 сек між викликами gemini-3.5-flash-lite
        # (та гарантована пауза під час циклу парсингу, щоб захистити RPM)
        if self.rate_limiter.last_call_ts.get("lite") is None and total > 1:
            self.sleep_fn(self.rate_limiter.lite_delay)
            self.rate_limiter.last_call_ts["lite"] = time.monotonic()
        else:
            self.rate_limiter.wait_for_slot(
                "lite",
                self.rate_limiter.lite_delay,
                sleep_fn=self.sleep_fn,
            )

        self.rate_limiter.record_call("lite")
        if self._client is None:
            raise RuntimeError("GEMINI_API_KEY not configured")

        response = self._client.models.generate_content(
            model=MODEL_LITE,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.2,
                response_mime_type="application/json",
            ),
        )
        return response.text or ""

    def _call_hydrogen_with_fallback(
        self,
        prompt: str,
        system_instruction: str,
        response_mime_type: str | None = None,
        status_cb: StatusCallback | None = None,
    ) -> tuple[str, str]:
        """Call gemini-4-hydrogen (13s cooldown) with 5s wait + fallback to gemini-3.8-flash."""
        self.rate_limiter.wait_for_slot(
            "hydrogen",
            self.rate_limiter.hydrogen_delay,
            sleep_fn=self.sleep_fn,
            on_wait=lambda rem: status_cb(
                f"Витримую паузу {rem:.1f} сек перед викликом {MODEL_HYDROGEN}..."
            )
            if status_cb
            else None,
        )

        if self._client is None:
            raise RuntimeError("GEMINI_API_KEY not configured")

        cfg_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "temperature": 0.4,
        }
        if response_mime_type:
            cfg_kwargs["response_mime_type"] = response_mime_type
        cfg = types.GenerateContentConfig(**cfg_kwargs)

        try:
            self.rate_limiter.record_call("hydrogen")
            resp = self._client.models.generate_content(
                model=MODEL_HYDROGEN,
                contents=prompt,
                config=cfg,
            )
            return (resp.text or ""), MODEL_HYDROGEN
        except Exception as exc:
            if not _is_quota_or_transient_error(exc):
                raise
            if status_cb:
                status_cb(
                    f"Квота або доступність {MODEL_HYDROGEN} обмежена ({exc}). "
                    f"Пауза {self.rate_limiter.fallback_wait} сек та переключення на {MODEL_FALLBACK}..."
                )
            self.sleep_fn(self.rate_limiter.fallback_wait)
            self.rate_limiter.record_call("fallback")
            resp = self._client.models.generate_content(
                model=MODEL_FALLBACK,
                contents=prompt,
                config=cfg,
            )
            return (resp.text or ""), MODEL_FALLBACK

    # ------------------------------------------------------------------
    # High-level features
    # ------------------------------------------------------------------
    def evaluate_opportunity(
        self,
        opp: dict[str, Any],
        search_settings: dict[str, Any],
        idx: int = 1,
        total: int = 1,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Evaluate and score an opportunity using gemini-3.5-flash-lite (or offline heuristic)."""
        hard_reason = _detect_hard_disqualification(opp)
        paid_by_student, paid_marker = is_student_paid_program(
            title=str(opp.get("title") or ""),
            raw_description=str(opp.get("raw_description") or ""),
            url=str(opp.get("url") or ""),
            organization=str(opp.get("organization") or ""),
            source_name=str(opp.get("source_name") or ""),
        )
        if not self.is_live:
            msg = (
                f"Аналізую оголошення {idx} з {total} "
                f"(демо-режим без GEMINI_API_KEY; імітація контролера 4.5 сек)..."
            )
            if progress_cb:
                progress_cb(idx, total, msg)
            self.rate_limiter.record_call("lite")
            return self._heuristic_evaluation(
                opp,
                search_settings,
                hard_reason=hard_reason,
                paid_by_student_reason=paid_marker if paid_by_student else None,
            )

        custom_types = search_settings.get("opportunity_types") or [
            "Стажування",
            "Робота",
            "Семінар",
            "Грант",
        ]
        custom_formats = search_settings.get("formats") or [
            "Очно Литва",
            "Очно ЄС / Erasmus+",
            "Онлайн",
        ]
        types_str = " | ".join(f'"{t}"' for t in custom_types)
        formats_str = " | ".join(f'"{f}"' for f in custom_formats)

        system_instruction = (
            "Ти — суворий кар'єрний аналітик для ІНДИВІДУАЛЬНОЇ студентки 2-го курсу бакалаврату в Литві "
            "(спеціальність: International Relations, Economics & Development). "
            "Оцінюй можливості чесно, лаконічно українською мовою та повертай виключно валідний JSON.\n\n"
            "ПРАВИЛО ВІДСІЮВАННЯ ПЛАТНИХ ДЛЯ СТУДЕНТА ПРОГРАМ (КРИТИЧНО):\n"
            "- Якщо програма вимагає від студента оплати за навчання, участь, реєстрацію або проживання за власний рахунок "
            "(tuition fee / program fee / participation fee / self-funded / fee-paying), ОБОВ'ЯЗКОВО став "
            '"is_paid_by_student": true та "ai_score": 0.\n\n'
            "ПРАВИЛА ЖОРСТКОГО ВІДСІВУ — АВТОМАТИЧНО СТАВ ai_score = 1 та is_irrelevant = true, ЯКЩО:\n"
            "1. Програма призначена ДЛЯ ОРГАНІЗАЦІЙ / НКО / ЮРИДИЧНИХ ОСІБ / УНІВЕРСИТЕТІВ, а не для індивідуального студента.\n"
            "2. Це конкурс, грант чи інкубатор для СФОРМОВАНИХ КОМАНД або СТУДЕНТСЬКИХ СТАРТАПІВ, а не індивідуальна подача.\n"
            "3. Суворо вимагається ДИПЛОМ МАГІСТРА або СТАТУС ДОКТОРАНТА (PhD / Postdoc)."
        )
        prompt = (
            f"Цільовий профіль пошуку: індивідуальний студент ({search_settings.get('academic_year')}).\n"
            f"- Цільовий сезон: {search_settings.get('target_season')}\n"
            f"- Теми інтересів: {', '.join(search_settings.get('topics', []))}\n"
            f"- Бажані формати/локації: {', '.join(custom_formats)}\n"
            f"- Типи можливостей: {', '.join(custom_types)}\n\n"
            f"Оголошення:\n"
            f"- Назва: {opp.get('title')}\n"
            f"- Організація: {opp.get('organization')}\n"
            f"- Джерело: {opp.get('source_name')}\n"
            f"- Дедлайн (сирий): {opp.get('deadline')}\n"
            f"- Опис:\n{str(opp.get('raw_description', ''))[:3500]}\n\n"
            "Поверни JSON об'єкт із точними ключами:\n"
            "{\n"
            '  "is_paid_by_student": true/false (true, якщо студент має платити tuition/program/participation fee або self-funded),\n'
            '  "is_irrelevant": true/false (true, якщо спрацювало будь-яке з 3 правил жорсткого відсіву),\n'
            '  "irrelevant_reason": "причина відсіву або порожній рядок",\n'
            '  "ai_score": 0..100 (0 якщо is_paid_by_student=true; 1 якщо is_irrelevant=true; 80+ якщо чудово підходить індивідуальному студенту 2-го курсу бакалаврату),\n'
            '  "ai_summary": "2-3 речення українською: суть позиції і чому підходить/не підходить (починай з [НЕРЕЛЕВАНТНО], якщо ai_score<=1)",\n'
            f'  "opp_type": один із [{types_str}],\n'
            f'  "format_location": формат/локація (орієнтуйся на [{formats_str}] із можливим уточненням міста),\n'
            '  "funding_type": "paid" | "fully_funded" | "free_unpaid" ("paid" = студенту платять зарплату/стипендію; "fully_funded" = безкоштовна участь + покриття перельоту/проживання; "free_unpaid" = безкоштовна участь/стажування без грошових виплат),\n'
            '  "is_paid": "Так (...)" | "Повне фінансування (Fully Funded)" | "Безкоштовна участь (без виплат)" | "Платно для учасника",\n'
            '  "stipend_eur_monthly": число (реальна місячна сума в євро для "paid"; 1000 для "fully_funded" якщо сума кишенькових не вказана; 0 для "free_unpaid" або is_paid_by_student),\n'
            '  "deadline": "YYYY-MM-DD або текст",\n'
            '  "ai_requirements_json": {\n'
            '    "who_they_seek": "кого шукають",\n'
            '    "year_eligibility": "чи підходить 2-й курс бакалаврату",\n'
            '    "is_eligible_for_year": true/false,\n'
            '    "documents_required": ["список документів"],\n'
            '    "conditions": "локація, тривалість, оплата",\n'
            '    "key_skills": ["ключові навички"],\n'
            '    "language_of_application": "мова подачі"\n'
            "  }\n"
            "}"
        )

        try:
            raw_text = self._call_lite(
                prompt, system_instruction, idx=idx, total=total, progress_cb=progress_cb
            )
            parsed = _extract_json_object(raw_text)
            if parsed:
                return self._normalize_evaluation(
                    parsed,
                    opp,
                    hard_reason=hard_reason,
                    paid_by_student_reason=paid_marker if paid_by_student else None,
                )
        except Exception:
            pass
        return self._heuristic_evaluation(
            opp,
            search_settings,
            hard_reason=hard_reason,
            paid_by_student_reason=paid_marker if paid_by_student else None,
        )

    def analyze_requirements_deep(
        self,
        opp: dict[str, Any],
        user_profile: dict[str, Any],
        search_settings: dict[str, Any],
        status_cb: StatusCallback | None = None,
    ) -> dict[str, Any]:
        """Deep requirement breakdown using gemini-4-hydrogen with automatic fallback."""
        if not self.is_live:
            self.rate_limiter.record_call("hydrogen")
            existing = opp.get("ai_requirements") or {}
            if existing:
                return existing
            return self._heuristic_evaluation(opp, search_settings)["ai_requirements_json"]

        system_instruction = (
            "Ти — досвідчений академічний та кар'єрний ментор для студентки в Литві "
            "(International Relations, Economics & Development). Поверни чіткий структурований JSON українською."
        )
        prompt = (
            f"Проаналізуй вимоги вакансії відносно профілю студентки ({search_settings.get('academic_year')}).\n"
            f"CV студентки:\n{str(user_profile.get('cv_text', ''))[:2500]}\n\n"
            f"Можливість: {opp.get('title')} ({opp.get('organization')})\n"
            f"Дедлайн: {opp.get('deadline')}\n"
            f"Опис:\n{str(opp.get('raw_description', ''))[:4500]}\n\n"
            "Поверни JSON:\n"
            "{\n"
            '  "who_they_seek": "...",\n'
            '  "year_eligibility": "...",\n'
            '  "is_eligible_for_year": true/false,\n'
            '  "documents_required": ["..."],\n'
            '  "conditions": "...",\n'
            '  "key_skills": ["..."],\n'
            '  "language_of_application": "...",\n'
            '  "fit_analysis": "сильні сторони та прогалини студентки під цю роль"\n'
            "}"
        )
        raw_text, used_model = self._call_hydrogen_with_fallback(
            prompt,
            system_instruction,
            response_mime_type="application/json",
            status_cb=status_cb,
        )
        parsed = _extract_json_object(raw_text)
        if parsed:
            parsed["_model_used"] = used_model
            return parsed
        return opp.get("ai_requirements") or {}

    def generate_cover_letter(
        self,
        opp: dict[str, Any],
        requirements: dict[str, Any],
        user_profile: dict[str, Any],
        search_settings: dict[str, Any],
        extra_instructions: str = "",
        status_cb: StatusCallback | None = None,
    ) -> tuple[str, str]:
        """Generate a personalized cover letter matching the student's authentic writing style."""
        cv_text = str(user_profile.get("cv_text") or "").strip()
        style_samples = user_profile.get("style_samples") or []
        lang = str(requirements.get("language_of_application") or "English")

        if not self.is_live:
            self.rate_limiter.record_call("hydrogen")
            return self._offline_cover_letter(opp, requirements, cv_text, style_samples), "demo-offline"

        samples_text = "\n\n---\n\n".join(
            f"Зразок «{s.get('title', 'Текст')}»:\n{str(s.get('text', ''))[:2000]}"
            for s in style_samples[:5]
            if str(s.get("text", "")).strip()
        )
        if not samples_text:
            samples_text = "Зразки стилю не завантажені — пиши ясно, аргументовано, без канцеляризмів."

        system_instruction = (
            "Ти — редактор та співавтор студентки 2-го курсу в Литві (International Relations, Economics & Development). "
            "Твоє завдання — написати мотиваційний лист (cover letter), що звучить як її справжній голос.\n"
            "СУВОРІ ПРАВИЛА:\n"
            "1. Спочатку проаналізуй лексику, ритм речень (короткі/довгі, аналітичні переходи) і манеру аргументації зі зразків стилю (style_samples) і відтвори цей голос.\n"
            "2. Використовуй ВИКЛЮЧНО реальні факти, проєкти, курси та навички з CV. Не вигадуй неіснуючий досвід.\n"
            "3. Прямо закрий вимоги з опису вакансії.\n"
            "4. ЗАБОРОНЕНО типові ШІ-кліше ('I am thrilled to apply', 'I am writing to express my enthusiastic interest', 'In today's fast-paced world', 'passionate team player', 'synergy', 'testament to').\n"
            f"5. Мова листа: {lang}."
        )
        prompt = (
            f"Академічний статус: {search_settings.get('academic_year')}, цільовий сезон: {search_settings.get('target_season')}.\n\n"
            f"=== ЗРАЗКИ АВТОРСЬКОГО СТИЛЮ СТУДЕНТКИ ===\n{samples_text}\n\n"
            f"=== ФАКТИ З CV ===\n{cv_text[:3500]}\n\n"
            f"=== ВАКАНСІЯ / ПРОГРАМА ===\n"
            f"Назва: {opp.get('title')}\n"
            f"Організація: {opp.get('organization')}\n"
            f"Кого шукають: {requirements.get('who_they_seek', '')}\n"
            f"Ключові навички: {', '.join(requirements.get('key_skills', []))}\n"
            f"Опис:\n{str(opp.get('raw_description', ''))[:3000]}\n\n"
            f"Додаткові побажання: {extra_instructions or 'Немає'}\n\n"
            "Напиши готовий до редагування текст мотиваційного листа (280–380 слів), без зайвих коментарів до або після листа."
        )
        text, used_model = self._call_hydrogen_with_fallback(
            prompt,
            system_instruction,
            response_mime_type=None,
            status_cb=status_cb,
        )
        return text.strip(), used_model

    # ------------------------------------------------------------------
    # Helpers & Offline Fallbacks
    # ------------------------------------------------------------------
    def _normalize_evaluation(
        self,
        parsed: dict[str, Any],
        opp: dict[str, Any],
        hard_reason: str | None = None,
        paid_by_student_reason: str | None = None,
    ) -> dict[str, Any]:
        is_paid_by_student = bool(parsed.get("is_paid_by_student")) or bool(paid_by_student_reason)
        try:
            score = max(0, min(100, int(parsed.get("ai_score", 60))))
        except (TypeError, ValueError):
            score = 60
        req = parsed.get("ai_requirements_json")
        if not isinstance(req, dict):
            req = {}

        is_irrelevant = bool(parsed.get("is_irrelevant")) or bool(hard_reason) or (score == 1)
        summary = str(parsed.get("ai_summary") or opp.get("ai_summary") or "").strip()

        if is_paid_by_student or score == 0:
            is_paid_by_student = True
            score = 0
            req["is_eligible_for_year"] = False
            reason = paid_by_student_reason or "Програма вимагає оплати зі сторони учасника (self-funded / fee-paying)."
            summary = f"[ПЛАТНО ДЛЯ СТУДЕНТА] {reason}".strip()
            return {
                "ai_score": 0,
                "ai_summary": summary,
                "opp_type": str(parsed.get("opp_type") or opp.get("opp_type") or "Семінар"),
                "format_location": str(parsed.get("format_location") or opp.get("format_location") or "Онлайн"),
                "is_paid": "Платно для учасника",
                "funding_type": "free_unpaid",
                "stipend_eur_monthly": 0.0,
                "is_paid_by_student": True,
                "deadline": str(parsed.get("deadline") or opp.get("deadline") or ""),
                "ai_requirements_json": req,
            }

        if is_irrelevant:
            score = 1
            req["is_eligible_for_year"] = False
            reason = str(parsed.get("irrelevant_reason") or hard_reason or "").strip()
            if not summary.startswith("[НЕРЕЛЕВАНТНО]"):
                prefix = f"[НЕРЕЛЕВАНТНО] {reason} " if reason else "[НЕРЕЛЕВАНТНО] "
                summary = f"{prefix}{summary}".strip()

        is_paid_str = str(parsed.get("is_paid") or opp.get("is_paid") or "Не вказано")
        try:
            stipend_eur = float(parsed.get("stipend_eur_monthly", 0) or 0)
        except (TypeError, ValueError):
            stipend_eur = 0.0
        if stipend_eur <= 0:
            stipend_eur = extract_stipend_eur(
                f"{is_paid_str} {req.get('conditions', '')} {str(opp.get('raw_description', ''))[:600]}"
            )

        raw_ft = str(parsed.get("funding_type") or "").strip().lower()
        if raw_ft in ("paid", "fully_funded", "free_unpaid"):
            funding_type = raw_ft
        else:
            funding_type = infer_funding_type(stipend_eur, f"{is_paid_str} {req.get('conditions', '')}")

        if funding_type == "fully_funded" and stipend_eur <= 0:
            stipend_eur = 1000.0
        elif funding_type == "free_unpaid":
            stipend_eur = 0.0

        return {
            "ai_score": score,
            "ai_summary": summary,
            "opp_type": str(parsed.get("opp_type") or opp.get("opp_type") or "Стажування"),
            "format_location": str(
                parsed.get("format_location") or opp.get("format_location") or "Онлайн"
            ),
            "is_paid": is_paid_str,
            "funding_type": funding_type,
            "stipend_eur_monthly": round(max(0.0, stipend_eur), 2),
            "is_paid_by_student": False,
            "deadline": str(parsed.get("deadline") or opp.get("deadline") or ""),
            "ai_requirements_json": req,
        }

    def _heuristic_evaluation(
        self,
        opp: dict[str, Any],
        search_settings: dict[str, Any],
        hard_reason: str | None = None,
        paid_by_student_reason: str | None = None,
    ) -> dict[str, Any]:
        if paid_by_student_reason is None:
            is_sp, sp_marker = is_student_paid_program(
                str(opp.get("title") or ""),
                str(opp.get("raw_description") or ""),
            )
            if is_sp:
                paid_by_student_reason = sp_marker

        if paid_by_student_reason:
            return {
                "ai_score": 0,
                "ai_summary": f"[ПЛАТНО ДЛЯ СТУДЕНТА] Виявлено вимогу оплати учасником ({paid_by_student_reason}).",
                "opp_type": str(opp.get("opp_type") or "Семінар"),
                "format_location": str(opp.get("format_location") or "Онлайн"),
                "is_paid": "Платно для учасника",
                "funding_type": "free_unpaid",
                "stipend_eur_monthly": 0.0,
                "is_paid_by_student": True,
                "deadline": str(opp.get("deadline") or ""),
                "ai_requirements_json": {"is_eligible_for_year": False},
            }

        if hard_reason is None:
            hard_reason = _detect_hard_disqualification(opp)

        text_blob = " ".join(
            [
                str(opp.get("title", "")),
                str(opp.get("organization", "")),
                str(opp.get("raw_description", "")),
                str(opp.get("format_location", "")),
            ]
        ).lower()

        topics = [t.lower() for t in search_settings.get("topics", [])]
        topic_hits = sum(1 for t in topics if t and t in text_blob)
        base_score = 52 + min(30, topic_hits * 10)

        if any(w in text_blob for w in ("lithuania", "vilnius", "kaunas", "baltic", "erasmus", "brussels", "eu ")):
            base_score += 8
        if any(w in text_blob for w in ("intern", "trainee", "student", "bachelor", "undergraduate", "fellow")):
            base_score += 7
        if any(w in text_blob for w in ("10 years", "senior director")):
            base_score -= 25
        score = 1 if hard_reason else max(20, min(97, base_score))

        opp_type = str(opp.get("opp_type") or "Стажування")
        if "grant" in text_blob or "fellowship" in text_blob or "scholarship" in text_blob:
            opp_type = "Грант"
        elif "seminar" in text_blob or "summer school" in text_blob or "conference" in text_blob:
            opp_type = "Семінар"
        elif "intern" in text_blob or "trainee" in text_blob:
            opp_type = "Стажування"

        fmt = str(opp.get("format_location") or "")
        if not fmt:
            if any(k in text_blob for k in ("vilnius", "kaunas", "lithuania")):
                fmt = "Очно Литва"
            elif any(k in text_blob for k in ("remote", "online", "virtual")):
                fmt = "Онлайн"
            else:
                fmt = "Очно ЄС / Erasmus+"

        is_paid = str(opp.get("is_paid") or "")
        if not is_paid:
            if any(k in text_blob for k in ("paid", "stipend", "€", "eur", "grant", "salary", "remunerated")):
                is_paid = "Так / Стипендія (уточнити суму)"
            else:
                is_paid = "Не вказано"

        reqs = opp.get("ai_requirements") or opp.get("ai_requirements_json")
        if not isinstance(reqs, dict) or not reqs:
            reqs = {
                "who_they_seek": "Студенти або молоді дослідники у сфері міжнародних відносин, економіки та розвитку.",
                "year_eligibility": hard_reason or f"Потрібна перевірка відповідності для {search_settings.get('academic_year')}.",
                "is_eligible_for_year": not bool(hard_reason),
                "documents_required": [
                    "CV (англійською мовою)",
                    "Мотиваційний лист",
                    "Академічна довідка / транскрипт (за запитом)",
                ],
                "conditions": f"{fmt} | Оплата: {is_paid}",
                "key_skills": search_settings.get("topics", [])[:4],
                "language_of_application": "English",
            }
        elif hard_reason:
            reqs["is_eligible_for_year"] = False

        summary = str(opp.get("ai_summary") or "").strip()
        if hard_reason:
            summary = f"[НЕРЕЛЕВАНТНО] {hard_reason}"
        elif not summary:
            summary = (
                f"Можливість від {opp.get('organization', 'організації')} у форматі «{fmt}». "
                f"Релевантність за темами профілю оцінена в {score}/100 (локальний аналіз)."
            )

        stipend_eur = extract_stipend_eur(f"{is_paid} {text_blob[:1200]}")
        funding_type = infer_funding_type(stipend_eur, f"{is_paid} {text_blob[:600]}")
        if funding_type == "fully_funded" and stipend_eur <= 0:
            stipend_eur = 1000.0
        elif funding_type == "free_unpaid":
            stipend_eur = 0.0
        return {
            "ai_score": score,
            "ai_summary": summary,
            "opp_type": opp_type,
            "format_location": fmt,
            "is_paid": is_paid,
            "funding_type": funding_type,
            "stipend_eur_monthly": stipend_eur,
            "is_paid_by_student": False,
            "deadline": str(opp.get("deadline") or ""),
            "ai_requirements_json": reqs,
        }

    def _offline_cover_letter(
        self,
        opp: dict[str, Any],
        requirements: dict[str, Any],
        cv_text: str,
        style_samples: list[dict[str, str]],
    ) -> str:
        first_cv_fact = "quantitative coursework in macroeconomics and European policy research"
        for line in cv_text.splitlines():
            clean = line.strip("-• ").strip()
            if len(clean) > 35 and "EDUCATION" not in clean.upper():
                first_cv_fact = clean
                break

        style_hint = "concise analytical framing"
        if style_samples:
            style_hint = f"evidence-led approach modeled on «{style_samples[0].get('title', 'your essay')}»"

        skills = ", ".join(requirements.get("key_skills", [])[:3]) or "policy analysis and economic research"
        return (
            f"Dear {opp.get('organization', 'Selection Committee')} Team,\n\n"
            f"As a second-year Bachelor student in International Relations, Economics, and Development in Lithuania, "
            f"I look at policy institutions through both geopolitical incentives and measurable economic trade-offs. "
            f"I am applying for the {opp.get('title', 'role')} because its focus aligns directly with my academic "
            f"training and practical work.\n\n"
            f"In my recent experience ({first_cv_fact}), I focused on turning complex empirical material into clear, "
            f"decision-ready policy notes. Building on {skills}, I am comfortable handling statistical tables, "
            f"tracking EU legislative developments, and drafting concise briefings.\n\n"
            f"Thank you for considering my application. (Демо-чернетка сформована локально без GEMINI_API_KEY; "
            f"стилістичний орієнтир: {style_hint}.)\n\n"
            "Sincerely,\n[Ваше Ім'я]"
        )
