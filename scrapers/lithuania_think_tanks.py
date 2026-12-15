"""Lithuania Think Tanks & Talent Programs (GSSC, NATO ENSEC COE, TI Lithuania, SEB Talent HUB)."""

from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class LithuaniaThinkTanksScraper(BaseScraper):
    source_name = "Lithuania Think Tanks (GSSC / NATO / TI / SEB)"
    TARGETS = [
        (
            "GSSC (Geopolitics and Security Studies Center)",
            "https://www.gssc.lt/en/internship/",
            "Стажування",
            "Очно Литва (Вільнюс)",
        ),
        (
            "NATO ENSEC COE",
            "https://www.enseccoe.org/internship/",
            "Стажування",
            "Очно Литва (Вільнюс)",
        ),
        (
            "Transparency International Lithuania",
            "https://www.transparency.lt/atlik-praktika/",
            "Стажування",
            "Очно Литва (Вільнюс)",
        ),
        (
            "SEB Talent HUB",
            "https://www.seb.lt/en/talent-hub",
            "Стажування",
            "Очно Литва (Вільнюс)",
        ),
    ]

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        for org_name, page_url, opp_type, fmt_loc in self.TARGETS:
            try:
                resp = self.session.get(page_url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue

            soup = BeautifulSoup(resp.text, "lxml")
            main_block = soup.find("main") or soup.find("article") or soup.body
            body_text = main_block.get_text(" ", strip=True) if main_block else ""

            # First look for specific sub-postings on the page
            found_specific = 0
            for link in soup.find_all("a", href=True):
                href = str(link["href"]).strip()
                title = link.get_text(" ", strip=True)
                lower = f"{title} {href}".lower()
                if len(title) < 10:
                    continue
                if not any(
                    kw in lower
                    for kw in ("intern", "praktik", "trainee", "fellow", "talent", "apply", "position", "analyst")
                ):
                    continue
                full_url = urljoin(page_url, href)
                if full_url in seen or full_url.rstrip("/") == page_url.rstrip("/"):
                    continue
                seen.add(full_url)
                found_specific += 1
                results.append(
                    ScrapedOpportunity(
                        url=full_url,
                        source_name=self.source_name,
                        title=f"{org_name}: {title[:110]}",
                        organization=org_name,
                        opp_type=opp_type,
                        format_location=fmt_loc,
                        is_paid="Уточнюється на сторінці програми",
                        deadline="",
                        raw_description=body_text[:3200],
                    )
                )
                if len(results) >= limit or found_specific >= 4:
                    break

            # Always also capture the main internship program page itself if active and not yet seen
            if page_url not in seen and len(body_text) > 120:
                seen.add(page_url)
                h1 = soup.find("h1")
                heading = h1.get_text(" ", strip=True) if h1 else f"Internship Programme — {org_name}"
                results.append(
                    ScrapedOpportunity(
                        url=page_url,
                        source_name=self.source_name,
                        title=f"{org_name} — {heading[:100]}",
                        organization=org_name,
                        opp_type=opp_type,
                        format_location=fmt_loc,
                        is_paid="Уточнюється на сторінці програми",
                        deadline="",
                        raw_description=body_text[:3500],
                    )
                )
            if len(results) >= limit:
                break
        return results
