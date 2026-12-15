"""ErasmusIntern traineeships scraper (Economics, International Relations, Business/Policy)."""

from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class ErasmusInternScraper(BaseScraper):
    source_name = "ErasmusIntern"
    TARGET_URLS = [
        "https://erasmusintern.org/traineeships?search_api_views_fulltext=economics",
        "https://erasmusintern.org/traineeships?search_api_views_fulltext=international+relations",
        "https://erasmusintern.org/traineeships?search_api_views_fulltext=policy+business",
        "https://erasmusintern.org/traineeships",
    ]

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        for list_url in self.TARGET_URLS:
            try:
                resp = self.session.get(list_url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            for link in soup.select("a[href*='/traineeship/']"):
                href = str(link.get("href") or "").strip()
                title = link.get_text(" ", strip=True)
                if not href or not title or len(title) < 6:
                    continue
                full_url = urljoin(list_url, href)
                if full_url in seen:
                    continue
                seen.add(full_url)

                card = link.find_parent(["div", "article", "li"])
                card_text = card.get_text(" | ", strip=True) if card else title
                results.append(
                    ScrapedOpportunity(
                        url=full_url,
                        source_name=self.source_name,
                        title=title,
                        organization="ErasmusIntern Host Organization",
                        opp_type="Стажування",
                        format_location="Очно ЄС / Erasmus+",
                        is_paid="Грант Erasmus+ (плюс можлива доплата)",
                        deadline="",
                        raw_description=card_text[:3500],
                    )
                )
                if len(results) >= limit:
                    return results
        return results
