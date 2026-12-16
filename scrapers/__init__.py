"""Scraper registry and full sync orchestrator with Pre-LLM filter & source selection."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Callable

from config import DEFAULT_AUTO_HIDE_THRESHOLD, MAX_NEW_PER_SOURCE, MAX_NEW_PER_SYNC
from filters import pre_llm_filter
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity
from scrapers.corporate_ats import CorporateATSScraper
from scrapers.cvbankas import CVBankasScraper
from scrapers.erasmus_intern import ErasmusInternScraper
from scrapers.eurobrussels import EuroBrusselsScraper
from scrapers.international_schools import InternationalSchoolsScraper
from scrapers.lithuania_hubs import LithuaniaHubsScraper
from scrapers.lithuania_think_tanks import LithuaniaThinkTanksScraper
from scrapers.opportunity_desk import OpportunityDeskScraper
from scrapers.reliefweb import ReliefWebScraper

ProgressCallback = Callable[[int, int, str], None]


def get_all_scrapers() -> list[BaseScraper]:
    return [
        CorporateATSScraper(),
        LithuaniaThinkTanksScraper(),
        LithuaniaHubsScraper(),
        CVBankasScraper(),
        ErasmusInternScraper(),
        EuroBrusselsScraper(),
        InternationalSchoolsScraper(),
        ReliefWebScraper(),
        OpportunityDeskScraper(),
    ]


def run_full_sync(
    db: Any,
    ai_engine: Any,
    search_settings: dict[str, Any],
    progress_cb: ProgressCallback | None = None,
    scrapers: list[BaseScraper] | None = None,
    selected_sources: list[str] | None = None,
    max_new_per_source: int = MAX_NEW_PER_SOURCE,
    max_new_total: int = MAX_NEW_PER_SYNC,
) -> dict[str, Any]:
    """Run selected scrapers with dedup + cursor stop, Pre-LLM reject filter, and Lite scoring."""
    existing_urls = db.get_existing_urls()
    active_scrapers = scrapers if scrapers is not None else get_all_scrapers()
    if selected_sources is not None:
        allowed = set(selected_sources)
        active_scrapers = [sc for sc in active_scrapers if sc.source_name in allowed]

    collected: list[ScrapedOpportunity] = []
    source_reports: list[dict[str, Any]] = []
    pre_filtered_count = 0

    for scraper in active_scrapers:
        remaining_total = max_new_total - len(collected)
        if remaining_total <= 0:
            db.add_sync_log(scraper.source_name, 0, f"skipped_total_cap_{max_new_total}")
            source_reports.append(
                {
                    "source_name": scraper.source_name,
                    "new_found": 0,
                    "stopped_reason": f"skipped_total_cap_{max_new_total}",
                }
            )
            continue

        per_source_cap = min(max_new_per_source, remaining_total)
        res = scraper.fetch_with_cursor_stop(
            existing_urls=existing_urls,
            max_new=per_source_cap,
            consecutive_dup_limit=3,
        )
        new_items: list[ScrapedOpportunity] = res["new_items"]
        accepted_items: list[ScrapedOpportunity] = []

        for item in new_items:
            existing_urls.add(item.url)
            passed, _reject_reason = pre_llm_filter(
                item.title,
                item.raw_description,
                url=item.url,
                organization=item.organization,
                source_name=item.source_name,
            )
            if not passed:
                pre_filtered_count += 1
                continue
            accepted_items.append(item)

        collected.extend(accepted_items)
        db.add_sync_log(
            scraper.source_name,
            len(accepted_items),
            res["stopped_reason"],
        )
        source_reports.append(
            {
                "source_name": scraper.source_name,
                "new_found": len(accepted_items),
                "stopped_reason": res["stopped_reason"],
            }
        )

    auto_hide_enabled = bool(search_settings.get("auto_hide_low_score", False))
    try:
        auto_hide_threshold = int(
            search_settings.get("auto_hide_threshold", DEFAULT_AUTO_HIDE_THRESHOLD)
        )
    except (TypeError, ValueError):
        auto_hide_threshold = DEFAULT_AUTO_HIDE_THRESHOLD

    total_to_eval = len(collected)
    saved_count = 0
    auto_hidden_count = 0
    student_paid_rejected = 0

    for idx, item in enumerate(collected, start=1):
        opp_dict = asdict(item)
        eval_res = ai_engine.evaluate_opportunity(
            opp_dict,
            search_settings,
            idx=idx,
            total=total_to_eval,
            progress_cb=progress_cb,
        )
        if eval_res.get("is_paid_by_student"):
            student_paid_rejected += 1
            continue

        score = int(eval_res["ai_score"])
        initial_status = "new"
        if auto_hide_enabled and (score < auto_hide_threshold or score <= 1):
            initial_status = "ignored"
            auto_hidden_count += 1

        opp_dict.update(
            {
                "ai_score": score,
                "ai_summary": eval_res["ai_summary"],
                "opp_type": eval_res["opp_type"],
                "format_location": eval_res["format_location"],
                "is_paid": eval_res["is_paid"],
                "funding_type": eval_res.get("funding_type", "free_unpaid"),
                "stipend_eur_monthly": eval_res.get("stipend_eur_monthly", 0.0),
                "deadline": eval_res["deadline"] or opp_dict.get("deadline", ""),
                "ai_requirements_json": eval_res["ai_requirements_json"],
                "status": initial_status,
                "is_favorite": False,
            }
        )
        inserted_id = db.add_opportunity(opp_dict)
        if inserted_id:
            saved_count += 1

    return {
        "new_saved": saved_count,
        "auto_hidden": auto_hidden_count,
        "pre_filtered": pre_filtered_count,
        "student_paid_rejected": student_paid_rejected,
        "total_collected": total_to_eval,
        "source_reports": source_reports,
    }
