"""Lithuania career portals scraper (Work in Lithuania + workwork.lt + EESC)."""

from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class LithuaniaHubsScraper(BaseScraper):
    source_name = "Work in Lithuania & WorkWork"
    SOURCES = [
        ("Work in Lithuania (Intern)", "https://workinlithuania.com/jobs/?search=intern"),
        ("Work in Lithuania (Analyst)", "https://workinlithuania.com/jobs/?search=analyst"),
        ("Work in Lithuania (Economics/ESG)", "https://workinlithuania.com/jobs/?search=economics"),
        ("Work in Lithuania (Junior)", "https://workinlithuania.com/jobs/?search=junior"),
        ("workwork.lt", "https://workwork.lt/"),
        ("EESC Vilnius", "https://www.eesc.lt/en/about-us/career/"),
    ]
    RELEVANT_KEYWORDS = (
        "intern",
        "internship",
        "praktik",
        "trainee",
        "fellow",
        "research",
        "analyst",
        "analytics",
        "policy",
        "junior",
        "economics",
        "finance",
        "fintech",
        "esg",
        "consult",
        "student",
    )

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        for org_label, url in self.SOURCES:
            try:
                resp = self.session.get(url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            for link in soup.find_all("a", href=True):
                href = str(link["href"]).strip()
                title = link.get_text(" ", strip=True)
                lower = f"{title} {href}".lower()
                if len(title) < 8:
                    continue
                if not any(kw in lower for kw in self.RELEVANT_KEYWORDS):
                    continue
                full_url = urljoin(url, href)
                if full_url in seen:
                    continue
                seen.add(full_url)

                card = link.find_parent(["article", "div", "li"])
                snippet = card.get_text(" | ", strip=True) if card else title
                city = "Каунас" if "kaunas" in snippet.lower() else "Вільнюс"
                opp_type = (
                    "Стажування"
                    if ("intern" in lower or "trainee" in lower or "praktik" in lower)
                    else "Робота"
                )

                results.append(
                    ScrapedOpportunity(
                        url=full_url,
                        source_name=self.source_name,
                        title=title,
                        organization=org_label,
                        opp_type=opp_type,
                        format_location=f"Очно Литва ({city})",
                        is_paid="Уточнюється в оголошенні",
                        deadline="",
                        raw_description=snippet[:3500],
                    )
                )
                if len(results) >= limit:
                    return results
        return results
