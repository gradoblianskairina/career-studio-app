"""Source health tracker for scrapers (status, last count, error/layout warnings)."""

from __future__ import annotations

from typing import Any


def classify_stopped_reason(new_found: int, stopped_reason: str) -> tuple[str, str]:
    """Return (status_code, badge_icon) for a sync_logs entry."""
    reason = str(stopped_reason or "").lower()
    if "error" in reason or "fail" in reason or "timeout" in reason or "blocked" in reason:
        return "warning", "⚠️"
    if "skipped" in reason:
        return "ok", "✅"
    if new_found > 0 or "cursor_stop" in reason:
        return "ok", "✅"
    # 0 items found and exhausted without hitting duplicates -> possible layout change or empty feed
    if "exhausted" in reason and new_found == 0:
        return "warning", "⚠️"
    return "ok", "✅"


def get_sources_health(db: Any, source_names: list[str]) -> dict[str, dict[str, Any]]:
    """Build latest health summary per source from db.sync_logs."""
    logs = db.get_sync_logs(limit=120)
    latest_by_source: dict[str, dict[str, Any]] = {}
    for entry in logs:
        name = str(entry.get("source_name") or "").strip()
        if name and name not in latest_by_source:
            latest_by_source[name] = entry

    summary: dict[str, dict[str, Any]] = {}
    for name in source_names:
        entry = latest_by_source.get(name)
        if not entry:
            summary[name] = {
                "status": "unknown",
                "icon": "⚪",
                "new_found": 0,
                "run_date": "Ще не запускалось",
                "stopped_reason": "never_run",
            }
            continue

        try:
            cnt = int(entry.get("new_found_count") or 0)
        except (TypeError, ValueError):
            cnt = 0
        reason = str(entry.get("stopped_reason") or "")
        status, icon = classify_stopped_reason(cnt, reason)
        summary[name] = {
            "status": status,
            "icon": icon,
            "new_found": cnt,
            "run_date": str(entry.get("run_date") or ""),
            "stopped_reason": reason,
        }
    return summary
