"""Corporate ATS JSON API scraper (Greenhouse, Lever, SmartRecruiters, Workday) for Vilnius & Brussels."""

from __future__ import annotations

from typing import Any

from config import MAX_NEW_PER_SOURCE
from scrapers.base_scraper import BaseScraper, ScrapedOpportunity

# Target international employers with Vilnius / Brussels offices using public ATS JSON APIs
CORPORATE_TARGETS: list[dict[str, Any]] = [
    # SmartRecruiters public postings API
    {"company": "Citco", "ats": "smartrecruiters", "slug": "TheCitcoGroupOfCompanies"},
    {"company": "Danske Bank", "ats": "smartrecruiters", "slug": "DanskeBank"},
    {"company": "EY", "ats": "smartrecruiters", "slug": "EY"},
    # Lever public postings API
    {"company": "Revolut", "ats": "lever", "slug": "revolut"},
    {"company": "Vinted", "ats": "lever", "slug": "vinted"},
    # Greenhouse public boards API
    {"company": "Nord Security", "ats": "greenhouse", "slug": "nordsecurity"},
    {"company": "Moody's / Analytics Partner", "ats": "greenhouse", "slug": "moodys"},
    # Workday public CXS search JSON API (Vilnius / Brussels hubs)
    {
        "company": "Moody's",
        "ats": "workday",
        "url": "https://moodys.wd5.myworkdayjobs.com/wday/cxs/moodys/External/jobs",
        "base_job_url": "https://moodys.wd5.myworkdayjobs.com/en-US/External",
    },
    {
        "company": "Nasdaq",
        "ats": "workday",
        "url": "https://nasdaq.wd1.myworkdayjobs.com/wday/cxs/nasdaq/Global_External_Site/jobs",
        "base_job_url": "https://nasdaq.wd1.myworkdayjobs.com/en-US/Global_External_Site",
    },
    {
        "company": "SEB",
        "ats": "workday",
        "url": "https://sebgroup.wd3.myworkdayjobs.com/wday/cxs/sebgroup/SEB_Career/jobs",
        "base_job_url": "https://sebgroup.wd3.myworkdayjobs.com/en-US/SEB_Career",
    },
]

LOCATION_MARKERS = (
    "vilnius",
    "kaunas",
    "lithuania",
    "lietuva",
    "brussels",
    "bruxelles",
    "belgium",
    "remote",
    "europe",
)

ROLE_MARKERS = (
    "intern",
    "internship",
    "trainee",
    "student",
    "graduate",
    "junior",
    "analyst",
    "economics",
    "economic",
    "finance",
    "financial",
    "esg",
    "sustainability",
    "operations",
    "research",
    "policy",
    "risk",
    "compliance",
)


def _matches_student_scope(title: str, location: str, extra: str = "") -> bool:
    t_low = title.lower()
    l_low = location.lower()
    loc_ok = any(m in l_low for m in LOCATION_MARKERS) or not l_low
    role_ok = any(m in t_low for m in ROLE_MARKERS) or any(
        m in extra.lower()[:400] for m in ("internship", "student", "trainee")
    )
    return loc_ok and role_ok


class CorporateATSScraper(BaseScraper):
    source_name = "Corporate ATS (Vilnius & Brussels)"

    def fetch_listings(self, limit: int = MAX_NEW_PER_SOURCE) -> list[ScrapedOpportunity]:
        results: list[ScrapedOpportunity] = []
        seen: set[str] = set()

        for target in CORPORATE_TARGETS:
            if len(results) >= limit:
                break
            ats = target["ats"]
            try:
                if ats == "smartrecruiters":
                    batch = self._fetch_smartrecruiters(target)
                elif ats == "lever":
                    batch = self._fetch_lever(target)
                elif ats == "greenhouse":
                    batch = self._fetch_greenhouse(target)
                elif ats == "workday":
                    batch = self._fetch_workday(target)
                else:
                    batch = []
            except Exception:
                continue

            for opp in batch:
                if opp.url in seen:
                    continue
                seen.add(opp.url)
                results.append(opp)
                if len(results) >= limit:
                    break
        return results

    def _format_loc(self, raw_loc: str) -> str:
        low = raw_loc.lower()
        if any(k in low for k in ("vilnius", "kaunas", "lithuania")):
            return f"Очно Литва ({raw_loc[:40]})"
        if "remote" in low:
            return f"Онлайн ({raw_loc[:40]})"
        return f"Очно ЄС / Erasmus+ ({raw_loc[:40] or 'Брюссель / ЄС'})"

    def _fetch_smartrecruiters(self, target: dict[str, Any]) -> list[ScrapedOpportunity]:
        url = f"https://api.smartrecruiters.com/v1/companies/{target['slug']}/postings"
        resp = self.session.get(
            url, params={"limit": 30, "q": "intern"}, timeout=self.timeout
        )
        resp.raise_for_status()
        out: list[ScrapedOpportunity] = []
        for item in resp.json().get("content", []):
            title = str(item.get("name") or "").strip()
            loc_obj = item.get("location") or {}
            loc_str = ", ".join(
                p for p in (loc_obj.get("city"), loc_obj.get("country")) if p
            )
            ref_id = item.get("id") or ""
            job_url = f"https://jobs.smartrecruiters.com/{target['slug']}/{ref_id}"
            if not title or not ref_id or not _matches_student_scope(title, loc_str):
                continue
            out.append(
                ScrapedOpportunity(
                    url=job_url,
                    source_name=self.source_name,
                    title=title,
                    organization=target["company"],
                    opp_type="Стажування" if "intern" in title.lower() else "Робота",
                    format_location=self._format_loc(loc_str),
                    is_paid="Оплачувана корпоративна позиція (уточнюється)",
                    deadline="",
                    raw_description=f"{title} | {target['company']} | {loc_str}",
                )
            )
        return out

    def _fetch_lever(self, target: dict[str, Any]) -> list[ScrapedOpportunity]:
        url = f"https://api.lever.co/v0/postings/{target['slug']}?mode=json"
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        out: list[ScrapedOpportunity] = []
        for item in resp.json():
            title = str(item.get("text") or "").strip()
            cats = item.get("categories") or {}
            loc_str = str(cats.get("location") or "")
            job_url = str(item.get("hostedUrl") or "").strip()
            desc = str(item.get("descriptionPlain") or "")[:2500]
            if not title or not job_url or not _matches_student_scope(title, loc_str, desc):
                continue
            out.append(
                ScrapedOpportunity(
                    url=job_url,
                    source_name=self.source_name,
                    title=title,
                    organization=target["company"],
                    opp_type="Стажування" if "intern" in title.lower() else "Робота",
                    format_location=self._format_loc(loc_str),
                    is_paid="Оплачувана корпоративна позиція (уточнюється)",
                    deadline="",
                    raw_description=desc or f"{title} at {target['company']} ({loc_str})",
                )
            )
        return out

    def _fetch_greenhouse(self, target: dict[str, Any]) -> list[ScrapedOpportunity]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{target['slug']}/jobs"
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        out: list[ScrapedOpportunity] = []
        for item in resp.json().get("jobs", []):
            title = str(item.get("title") or "").strip()
            loc_str = str((item.get("location") or {}).get("name") or "")
            job_url = str(item.get("absolute_url") or "").strip()
            if not title or not job_url or not _matches_student_scope(title, loc_str):
                continue
            out.append(
                ScrapedOpportunity(
                    url=job_url,
                    source_name=self.source_name,
                    title=title,
                    organization=target["company"],
                    opp_type="Стажування" if "intern" in title.lower() else "Робота",
                    format_location=self._format_loc(loc_str),
                    is_paid="Оплачувана корпоративна позиція (уточнюється)",
                    deadline="",
                    raw_description=f"{title} | {target['company']} | {loc_str}",
                )
            )
        return out

    def _fetch_workday(self, target: dict[str, Any]) -> list[ScrapedOpportunity]:
        payload = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "intern"}
        resp = self.session.post(
            target["url"],
            json=payload,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        out: list[ScrapedOpportunity] = []
        for item in resp.json().get("jobPostings", []):
            title = str(item.get("title") or "").strip()
            loc_str = str(item.get("locationsText") or "")
            ext_path = str(item.get("externalPath") or "").strip()
            if not title or not ext_path or not _matches_student_scope(title, loc_str):
                continue
            job_url = f"{target['base_job_url']}{ext_path}"
            out.append(
                ScrapedOpportunity(
                    url=job_url,
                    source_name=self.source_name,
                    title=title,
                    organization=target["company"],
                    opp_type="Стажування" if "intern" in title.lower() else "Робота",
                    format_location=self._format_loc(loc_str),
                    is_paid="Оплачувана корпоративна позиція (уточнюється)",
                    deadline="",
                    raw_description=f"{title} | {target['company']} | {loc_str}",
                )
            )
        return out
