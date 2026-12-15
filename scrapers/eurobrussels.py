"""EuroBrussels internships, corporate consulting, ESG, economics & public affairs scraper."""

from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class EuroBrusselsScraper(BaseScraper):
    source_name = "EuroBrussels"
    TARGET_URLS = [
        ("EU / Brussels Internships", "https://www.eurobrussels.com/jobs/internships"),
        ("EU Economics & Finance", "https://www.eurobrussels.com/jobs/economics"),
        ("EU Public Affairs & Consulting", "https://www.eurobrussels.com/jobs/public_affairs"),
        ("EU Junior Roles", "https://www.eurobrussels.com/jobs/junior"),
    ]

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        for sector_label, list_url in self.TARGET_URLS:
            try:
                resp = self.session.get(list_url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            for link in soup.select("a[href*='/job_display/']"):
                href = str(link.get("href") or "").strip()
                title = link.get_text(" ", strip=True)
                if not href or not title or len(title) < 6:
                    continue
                full_url = urljoin(list_url, href)
                if full_url in seen:
                    continue
                seen.add(full_url)

                card = link.find_parent(["div", "li", "article", "tr"])
                card_text = card.get_text(" | ", strip=True) if card else title
                lower = f"{title} {card_text}".lower()
                opp_type = "Стажування" if ("intern" in lower or "trainee" in lower or "stage" in lower) else "Робота"

                results.append(
                    ScrapedOpportunity(
                        url=full_url,
                        source_name=self.source_name,
                        title=title,
                        organization=sector_label,
                        opp_type=opp_type,
                        format_location="Очно ЄС / Erasmus+ (Брюссель / ЄС)",
                        is_paid="Уточнюється в оголошенні",
                        deadline="",
                        raw_description=card_text[:3500],
                    )
                )
                if len(results) >= limit:
                    return results
        return results
