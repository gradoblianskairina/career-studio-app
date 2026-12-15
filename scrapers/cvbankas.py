"""CVbankas.lt scraper for English-speaking & student internships/analyst roles in Lithuania."""

from __future__ import annotations

from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class CVBankasScraper(BaseScraper):
    source_name = "CVbankas.lt"
    BASE_URL = "https://en.cvbankas.lt/"
    DIRECT_URLS = [
        "https://en.cvbankas.lt/raktazodis/internship",
        "https://en.cvbankas.lt/?keyw=intern",
        "https://en.cvbankas.lt/?keyw=analyst",
        "https://en.cvbankas.lt/?keyw=economics",
        "https://en.cvbankas.lt/?keyw=junior",
    ]

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        for search_url in self.DIRECT_URLS:
            try:
                resp = self.session.get(search_url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            cards = soup.select("article.list_article, a.list_a")
            for node in cards:
                link = node if node.name == "a" else node.select_one("a[href]")
                if link is None:
                    continue
                href = str(link.get("href") or "").strip()
                if not href or "cvbankas.lt" not in urljoin(self.BASE_URL, href):
                    continue
                full_url = urljoin(self.BASE_URL, href)
                if full_url in seen:
                    continue

                title_el = node.select_one("h3.list_h3") or link
                title = title_el.get_text(" ", strip=True)
                if len(title) < 5:
                    continue

                company_el = node.select_one(".dib.mt5, .list_employer, .txt_list_2")
                company = company_el.get_text(" ", strip=True) if company_el else "Lithuania Company (CVbankas)"
                city_el = node.select_one(".list_city")
                city = city_el.get_text(" ", strip=True) if city_el else "Вільнюс / Литва"
                salary_el = node.select_one(".salary_amount, .salary_inner")
                salary = salary_el.get_text(" ", strip=True) if salary_el else "Уточнюється"

                seen.add(full_url)
                card_text = node.get_text(" | ", strip=True)
                lower = f"{title} {card_text}".lower()
                opp_type = (
                    "Стажування"
                    if ("intern" in lower or "praktik" in lower or "trainee" in lower)
                    else "Робота"
                )

                results.append(
                    ScrapedOpportunity(
                        url=full_url,
                        source_name=self.source_name,
                        title=title,
                        organization=company[:120],
                        opp_type=opp_type,
                        format_location=f"Очно Литва ({city})",
                        is_paid=salary if salary else "Уточнюється",
                        deadline="",
                        raw_description=card_text[:3500],
                    )
                )
                if len(results) >= limit:
                    return results
        return results
