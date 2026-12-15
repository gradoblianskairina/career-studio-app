"""ReliefWeb Jobs scraper (official API v1 + RSS fallback) filtered for internships/undergrad."""

from __future__ import annotations

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class ReliefWebScraper(BaseScraper):
    source_name = "ReliefWeb Jobs"
    API_URL = "https://api.reliefweb.int/v1/jobs"
    RSS_URL = "https://reliefweb.int/jobs/rss.xml"

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        try:
            items = self._fetch_api(limit)
            if items:
                return items
        except Exception:
            pass
        return self._fetch_rss(limit)

    def _fetch_api(self, limit: int) -> list[ScrapedOpportunity]:
        params = {
            "appname": "career-opportunity-studio",
            "limit": min(limit, 35),
            "sort[]": "date.created:desc",
            "query[value]": "intern OR internship OR trainee OR junior OR undergraduate",
            "fields[include][]": [
                "title",
                "url",
                "date.closing",
                "source.name",
                "country.name",
                "type.name",
                "experience.name",
                "body",
            ],
        }
        resp = self.session.get(self.API_URL, params=params, timeout=self.timeout)
        resp.raise_for_status()
        payload = resp.json()

        results: list[ScrapedOpportunity] = []
        for entry in payload.get("data", []):
            fields = entry.get("fields", {})
            url = str(fields.get("url") or "").strip()
            title = str(fields.get("title") or "").strip()
            if not url or not title:
                continue

            sources = fields.get("source") or []
            org = sources[0].get("name") if sources else "ReliefWeb Partner"
            countries = [c.get("name", "") for c in (fields.get("country") or []) if c.get("name")]
            loc_str = ", ".join(countries[:2]) if countries else "Онлайн / Міжнародна"
            closing = str((fields.get("date") or {}).get("closing") or "")[:10]
            body = str(fields.get("body") or "").strip()

            opp_type = "Стажування" if "intern" in title.lower() else "Робота"
            fmt = (
                "Очно Литва"
                if "lithuania" in loc_str.lower()
                else f"Очно ЄС / Міжнародна ({loc_str})"
            )

            results.append(
                ScrapedOpportunity(
                    url=url,
                    source_name=self.source_name,
                    title=title,
                    organization=org,
                    opp_type=opp_type,
                    format_location=fmt,
                    is_paid="Залежить від контракту",
                    deadline=closing,
                    raw_description=body[:4000],
                )
            )
        return results

    def _fetch_rss(self, limit: int) -> list[ScrapedOpportunity]:
        resp = self.session.get(self.RSS_URL, timeout=self.timeout)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "xml")
        results: list[ScrapedOpportunity] = []
        for item in soup.find_all("item")[: limit * 2]:
            title = item.title.get_text(strip=True) if item.title else ""
            link = item.link.get_text(strip=True) if item.link else ""
            desc_html = item.description.get_text() if item.description else ""
            desc = BeautifulSoup(desc_html, "html.parser").get_text(" ", strip=True)
            if not title or not link:
                continue
            low = f"{title} {desc[:300]}".lower()
            if not any(k in low for k in ("intern", "trainee", "junior", "student", "fellow", "graduate")):
                continue
            results.append(
                ScrapedOpportunity(
                    url=link,
                    source_name=self.source_name,
                    title=title,
                    organization="ReliefWeb Partner",
                    opp_type="Стажування" if "intern" in low else "Робота",
                    format_location="Онлайн / Міжнародна",
                    is_paid="Залежить від контракту",
                    deadline="",
                    raw_description=desc[:3500],
                )
            )
            if len(results) >= limit:
                break
        return results
