"""International Schools, Fellowships & NGO Internships (Idealist, Alpbach, Summer Schools, TI School, Think Tank School)."""

from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from config import MAX_NEW_PER_SOURCE
from filters import (
    FREE_OR_SCHOLARSHIP_MARKERS,
    has_positive_fee_amount,
    is_student_paid_program,
)
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity


class InternationalSchoolsScraper(BaseScraper):
    source_name = "EU Schools & Fellowships (Alpbach / TI / Idealist)"
    PROGRAM_PAGES = [
        (
            "European Forum Alpbach",
            "https://www.alpbach.org/blog/scholarship-programme",
            "Грант",
            "Очно ЄС / Erasmus+ (Австрія)",
            "Повне фінансування (Fully Funded scholarship)",
        ),
        (
            "TI School on Integrity",
            "https://transparencyschool.org/transparency-fellowship/",
            "Семінар",
            "Очно Литва (Вільнюс)",
            "Стипендія / Грант (TI Fellowship)",
        ),
        (
            "Think Tank School (New Eastern Europe)",
            "https://neweasterneurope.eu/think-tank-school/",
            "Семінар",
            "Очно ЄС / Erasmus+",
            "Стипендія / Грант (уточнюється)",
        ),
    ]

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        # 1. Flagship scholarship & fellowship schools
        for org_name, url, opp_type, fmt_loc, paid_hint in self.PROGRAM_PAGES:
            try:
                resp = self.session.get(url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue
            soup = BeautifulSoup(resp.text, "lxml")
            main_el = soup.find("main") or soup.find("article") or soup.body
            body_text = main_el.get_text(" ", strip=True) if main_el else ""
            h1 = soup.find("h1")
            title = h1.get_text(" ", strip=True) if h1 else f"{org_name} Programme"
            if url not in seen and body_text:
                seen.add(url)
                results.append(
                    ScrapedOpportunity(
                        url=url,
                        source_name=self.source_name,
                        title=f"{org_name} — {title[:100]}",
                        organization=org_name,
                        opp_type=opp_type,
                        format_location=fmt_loc,
                        is_paid=paid_hint,
                        deadline="",
                        raw_description=body_text[:3500],
                    )
                )

        # 2. Summer Schools in Europe (Economics / International Relations / EU Policy)
        for ss_url in (
            "https://www.summerschoolsineurope.eu/search/discipline;Economics",
            "https://www.summerschoolsineurope.eu/search/discipline;Political%20Science",
            "https://www.summerschoolsineurope.eu/",
        ):
            if len(results) >= limit:
                break
            try:
                resp = self.session.get(ss_url, timeout=self.timeout)
                resp.raise_for_status()
            except Exception:
                continue
            soup = BeautifulSoup(resp.text, "lxml")
            for link in soup.select("a[href*='/course/']"):
                href = str(link.get("href") or "").strip()
                title = link.get_text(" ", strip=True)
                if not href or len(title) < 8:
                    continue
                full_url = urljoin(ss_url, href)
                if full_url in seen:
                    continue
                seen.add(full_url)
                card = link.find_parent(["article", "div", "li"])
                snippet = card.get_text(" | ", strip=True) if card else title
                if has_positive_fee_amount(f"{title} {snippet}")[0]:
                    continue

                # Заходимо на сторінку конкретного курсу, щоб перевірити блок Fee:
                detail_text = ""
                try:
                    detail_resp = self.session.get(full_url, timeout=self.timeout)
                    detail_resp.raise_for_status()
                    detail_soup = BeautifulSoup(detail_resp.text, "lxml")
                    detail_main = detail_soup.find("main") or detail_soup.find("article") or detail_soup.body
                    detail_text = detail_main.get_text(" ", strip=True) if detail_main else ""
                except Exception:
                    # Якщо сторінку курсу не вдалося відкрити, не пропускаємо потенційно платний курс без доказів
                    continue

                combined_text = f"{title} {snippet} {detail_text}"
                if has_positive_fee_amount(combined_text)[0]:
                    continue
                if not any(m in combined_text.lower() for m in FREE_OR_SCHOLARSHIP_MARKERS):
                    continue
                if is_student_paid_program(
                    title=title,
                    raw_description=detail_text or snippet,
                    url=full_url,
                    organization="Summer Schools in Europe",
                    source_name=self.source_name,
                )[0]:
                    continue

                results.append(
                    ScrapedOpportunity(
                        url=full_url,
                        source_name=self.source_name,
                        title=title,
                        organization="Summer Schools in Europe",
                        opp_type="Семінар",
                        format_location="Очно ЄС / Erasmus+",
                        is_paid="Стипендія / Повне фінансування (Scholarship)",
                        deadline="",
                        raw_description=(detail_text or snippet)[:3500],
                    )
                )
                if len(results) >= limit:
                    break

        # 3. Idealist Internships
        if len(results) < limit:
            try:
                resp = self.session.get("https://www.idealist.org/en/internships", timeout=self.timeout)
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "lxml")
                for link in soup.select("a[href*='/en/internship/']"):
                    href = str(link.get("href") or "").strip()
                    title = link.get_text(" ", strip=True)
                    if not href or len(title) < 6:
                        continue
                    full_url = urljoin("https://www.idealist.org", href)
                    if full_url in seen:
                        continue
                    seen.add(full_url)
                    card = link.find_parent(["article", "div", "li"])
                    snippet = card.get_text(" | ", strip=True) if card else title
                    results.append(
                        ScrapedOpportunity(
                            url=full_url,
                            source_name=self.source_name,
                            title=title,
                            organization="Idealist NGO Partner",
                            opp_type="Стажування",
                            format_location="Онлайн / Міжнародна",
                            is_paid="Уточнюється в оголошенні",
                            deadline="",
                            raw_description=snippet[:3000],
                        )
                    )
                    if len(results) >= limit:
                        break
            except Exception:
                pass

        return results
