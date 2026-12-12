"""Normalize public employer boards and exported listings for the feed collector."""

import json
import re
from datetime import datetime
from html import unescape
from urllib.parse import urlsplit

from .config import FeedSource, http_url


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _instant(value) -> datetime | None:
    try:
        date = datetime.fromisoformat(_text(value))
        if date.tzinfo is not None:
            return date
    except ValueError:
        pass
    return None


def _listing(row: dict, source: FeedSource) -> dict | None:
    """Keep only direct listing links and collapse tracking and locale variants."""
    url = _text(row.get("url"))
    if not http_url(url):
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.port is not None:
        return None
    host = parts.hostname or ""
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        match = re.fullmatch(r"/jobs/view/(?:[\w-]+-)?([0-9]+)/?", parts.path)
        if not match:
            return None
        url = f"https://www.linkedin.com/jobs/view/{match[1]}"
        provider = "LinkedIn"
    elif host in {"duunitori.fi", "www.duunitori.fi"}:
        if not re.fullmatch(r"/tyopaikat/tyo/[\w-]+/?", parts.path):
            return None
        url = "https://duunitori.fi" + parts.path.rstrip("/")
        provider = "Duunitori"
    else:
        return None
    country = _text(row.get("country"))
    if source.country and country.casefold() != source.country.strip().casefold():
        return None
    company = _text(row.get("company"))
    title = _text(row.get("title"))
    description = _text(row.get("description"))
    if not (company and title and description):
        return None
    published = _text(row.get("published"))
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", published):
        published += "T00:00:00+00:00"
    date = _instant(published)
    location = ", ".join(filter(None, (_text(row.get("city")), country)))
    return {"link": url, "title": title, "summary": description,
            "job_source": f"{provider} · {company}", "job_location": location,
            "published_parsed": date.utctimetuple() if date else None}


def _locations(row: dict, source: FeedSource) -> list[str]:
    target = (source.country or "").strip().casefold()
    if source.format == "greenhouse":
        # The board can return several "city, region, country" locations.
        locations = _text((row.get("location") or {}).get("name")).split(";")
        return [s.strip() for s in locations if s.strip() and
                (not target or target == s.split(",")[-1].strip().casefold())]

    locations = []
    for office in [row, *(row.get("secondaryLocations") or [])]:
        address = (office.get("address") or {}).get("postalAddress") or {}
        country = _text(address.get("addressCountry"))
        if target and target != country.casefold():
            continue
        city = _text(office.get("location"))
        location = ", ".join(dict.fromkeys(filter(None, (city, country))))
        if location:
            locations.append(location)
    return locations


def board_entries(body: bytes, source: FeedSource) -> list[dict]:
    data = json.loads(body)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError(f"Expected a {source.format} jobs array")
    entries = []
    for row in data["jobs"]:
        if not isinstance(row, dict):
            continue
        deadline = _instant(row.get("application_deadline"))
        if row.get("application_deadline") not in (None, "") and deadline is None:
            continue
        if source.format == "listings":
            listing = _listing(row, source)
            if listing:
                listing["application_deadline"] = deadline
                entries.append(listing)
            continue
        try:
            locations = _locations(row, source)
        except (AttributeError, TypeError):
            continue
        if source.country and not locations:
            continue
        if source.format == "ashby":
            if row.get("isListed") is not True:
                continue
            url = _text(row.get("jobUrl"))
            description = _text(row.get("descriptionHtml")) or _text(row.get("descriptionPlain"))
            published = _instant(row.get("publishedAt"))
        else:
            url = _text(row.get("absolute_url"))
            description = unescape(_text(row.get("content")))
            # updated_at can reflect an edit to an old listing.
            published = _instant(row.get("first_published"))
        if not http_url(url):
            continue
        entries.append({"link": url, "title": _text(row.get("title")), "summary": description,
                        "job_location": "; ".join(locations), "application_deadline": deadline,
                        "published_parsed": published.utctimetuple() if published else None})
    return entries
