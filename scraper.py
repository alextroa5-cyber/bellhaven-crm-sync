"""Scraper for the Bellhaven Senior Living public website.

Crawls the homepage, About page, and all paginated /communities pages so that
both directory listings AND newly announced communities linked from the
homepage (e.g. Bellhaven Meadows of Findlay) are discovered.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

DEFAULT_BASE_URL = os.getenv(
    "BELLHAVEN_BASE_URL",
    "https://analyst-assessment-production.up.railway.app",
).rstrip("/")


@dataclass
class WebsiteLocation:
    slug: str
    url: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: list[str]
    crm_care_type: str
    administrator: str
    phone: str

    def to_dict(self) -> dict:
        return asdict(self)


def map_care_type(care_offerings: list[str]) -> str:
    """Map website care badges to CRM care_type values."""
    lowered = [c.lower() for c in care_offerings]
    if any("rehabilitation" in c or "nursing" in c for c in lowered):
        return "Skilled Nursing"
    if any("assisted living" in c for c in lowered):
        return "Assisted Living"
    if any("memory" in c for c in lowered):
        return "Memory Care"
    if any("independent" in c for c in lowered):
        return "Independent Living"
    return care_offerings[0] if care_offerings else ""


def _extract_community_links(soup: BeautifulSoup) -> list[str]:
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if re.match(r"^/communities/[a-z0-9-]+$", href):
            if href not in links:
                links.append(href)
    return links


def _parse_detail_page(html: str, slug: str, url: str) -> WebsiteLocation:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    name = h1.get_text(" ", strip=True) if h1 else ""

    fields: dict[str, object] = {}
    dl = soup.find("dl", class_="detail")
    if dl:
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            key = dt.get_text(" ", strip=True).lower()
            fields[key] = dd

    street, city, state, zip_code = "", "", "", ""
    addr_dd = fields.get("address")
    if addr_dd is not None:
        parts = [p.strip() for p in addr_dd.get_text("\n").splitlines() if p.strip()]
        if parts:
            street = parts[0]
        if len(parts) > 1:
            m = re.match(r"^(.+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)$", parts[1])
            if m:
                city, state, zip_code = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()

    care_offerings: list[str] = []
    care_dd = fields.get("care offerings")
    if care_dd is not None:
        care_offerings = [
            span.get_text(" ", strip=True)
            for span in care_dd.find_all("span", class_="badge")
        ]

    admin_dd = fields.get("administrator")
    administrator = admin_dd.get_text(" ", strip=True) if admin_dd is not None else ""

    phone_dd = fields.get("phone")
    phone = phone_dd.get_text(" ", strip=True) if phone_dd is not None else ""

    return WebsiteLocation(
        slug=slug,
        url=url,
        name=name,
        street=street,
        city=city,
        state=state,
        zip=zip_code,
        care_offerings=care_offerings,
        crm_care_type=map_care_type(care_offerings),
        administrator=administrator,
        phone=phone,
    )


def scrape_bellhaven_locations(base_url: str = DEFAULT_BASE_URL, timeout: float = 20.0) -> list[WebsiteLocation]:
    """Crawl the Bellhaven website and scrape every community detail page."""
    base_url = base_url.rstrip("/")
    discovered_paths: list[str] = []

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        # 1. Crawl homepage and /about to catch featured/new communities not yet in directory
        for entry_path in ("/", "/about"):
            resp = client.get(f"{base_url}{entry_path}")
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            for path in _extract_community_links(soup):
                if path not in discovered_paths:
                    discovered_paths.append(path)

        # 2. Crawl paginated /communities directory
        next_url: str | None = f"{base_url}/communities"
        visited_pages: set[str] = set()
        while next_url and next_url not in visited_pages:
            visited_pages.add(next_url)
            resp = client.get(next_url)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            for path in _extract_community_links(soup):
                if path not in discovered_paths:
                    discovered_paths.append(path)

            # Follow "Next" pagination link if present
            next_link = None
            pager = soup.find("div", class_="pager")
            if pager:
                for a in pager.find_all("a", href=True):
                    if "next" in a.get_text(" ", strip=True).lower():
                        next_link = urljoin(base_url, a["href"])
                        break
            next_url = next_link

        # 3. Fetch every community detail page
        locations: list[WebsiteLocation] = []
        for path in discovered_paths:
            url = f"{base_url}{path}"
            resp = client.get(url)
            resp.raise_for_status()
            slug = path.rsplit("/", 1)[-1]
            locations.append(_parse_detail_page(resp.text, slug=slug, url=url))

    return locations


if __name__ == "__main__":
    locs = scrape_bellhaven_locations()
    print(f"Scraped {len(locs)} Bellhaven locations:")
    for i, loc in enumerate(locs, 1):
        print(f"  {i:2d}. {loc.name} | {loc.street}, {loc.city}, {loc.state} {loc.zip} | {loc.care_offerings}")
