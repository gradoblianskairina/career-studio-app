"""Opportunity Desk RSS feed scraper (fellowships, grants, seminars, internships)."""

from __future__ import annotations

from bs4 import BeautifulSoup

from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class OpportunityDeskScraper(BaseScraper):
    source_name = "Opportunity Desk"
    FEED_URL = "https://opportunitydesk.org/feed/"

    def fetch_listings(self, limit: int = 35) -> list[ScrapedOpportunity]:
        resp = self.session.get(self.FEED_URL, timeout=self.timeout)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "xml")
        items = soup.find_all("item")[:limit]

        results: list[ScrapedOpportunity] = []
        for item in items:
            title = item.title.get_text(strip=True) if item.title else ""
            link = item.link.get_text(strip=True) if item.link else ""
            if not title or not link:
                continue

            desc_html = item.description.get_text() if item.description else ""
            desc_text = BeautifulSoup(desc_html, "html.parser").get_text(" ", strip=True)
            lower = f"{title} {desc_text}".lower()

            if "grant" in lower or "fellowship" in lower or "scholarship" in lower:
                opp_type = "Грант"
            elif "conference" in lower or "forum" in lower or "seminar" in lower or "summit" in lower:
                opp_type = "Семінар"
            else:
                opp_type = "Стажування"

            fmt = "Онлайн" if ("online" in lower or "virtual" in lower) else "Очно ЄС / Міжнародна"
            is_paid = "Стипендія / Грант" if ("funded" in lower or "stipend" in lower or "scholarship" in lower) else "Не вказано"

            results.append(
                ScrapedOpportunity(
                    url=link,
                    source_name=self.source_name,
                    title=title,
                    organization="Opportunity Desk Listed Partner",
                    opp_type=opp_type,
                    format_location=fmt,
                    is_paid=is_paid,
                    deadline="",
                    raw_description=desc_text[:4000],
                )
            )
        return results
