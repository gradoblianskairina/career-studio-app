"""Base scraper class with URL deduplication and 3-consecutive-duplicate cursor stop."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse, urlunparse

import requests

from config import MAX_NEW_PER_SYNC


@dataclass
class ScrapedOpportunity:
    url: str
    source_name: str
    title: str
    organization: str
    opp_type: str = "Стажування"
    format_location: str = "Онлайн"
    is_paid: str = "Не вказано"
    deadline: str = ""
    raw_description: str = ""


def normalize_url(url: str) -> str:
    """Normalize URL by stripping query fragments/trailing slashes for reliable dedup."""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), clean_path, "", "", ""))


class BaseScraper:
    """Abstract base scraper enforcing newest-first traversal and cursor stop."""

    source_name: str = "BaseSource"

    def __init__(self, timeout: int = 12) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            }
        )

    def fetch_listings(self, limit: int = MAX_NEW_PER_SYNC) -> list[ScrapedOpportunity]:
        """Fetch raw listings sorted from newest to oldest."""
        raise NotImplementedError

    def fetch_with_cursor_stop(
        self,
        existing_urls: set[str],
        max_new: int = MAX_NEW_PER_SYNC,
        consecutive_dup_limit: int = 3,
    ) -> dict[str, Any]:
        """Walk listings newest->oldest, skip known URLs, stop after 3 consecutive duplicates."""
        normalized_existing = {normalize_url(u) for u in existing_urls if u}
        try:
            listings = self.fetch_listings(limit=max_new + consecutive_dup_limit + 10)
        except Exception as exc:
            return {
                "source_name": self.source_name,
                "new_items": [],
                "stopped_reason": f"fetch_error: {exc}",
            }

        new_items: list[ScrapedOpportunity] = []
        consecutive_dups = 0
        stopped_reason = "source_exhausted"

        for item in listings:
            norm = normalize_url(item.url)
            if not norm:
                continue
            item.url = norm

            if norm in normalized_existing:
                consecutive_dups += 1
                if consecutive_dups >= consecutive_dup_limit:
                    stopped_reason = f"cursor_stop_{consecutive_dup_limit}_consecutive_duplicates"
                    break
                continue

            consecutive_dups = 0
            normalized_existing.add(norm)
            new_items.append(item)
            if len(new_items) >= max_new:
                stopped_reason = f"max_new_limit_reached_{max_new}"
                break

        return {
            "source_name": self.source_name,
            "new_items": new_items,
            "stopped_reason": stopped_reason,
        }
