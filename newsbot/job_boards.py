"""Normalize public Ashby and Greenhouse job boards for the feed collector."""

import json
from datetime import datetime
from html import unescape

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
        deadline = _instant(row.get("application_deadline"))
        if not http_url(url) or (row.get("application_deadline") and deadline is None):
            continue
        entries.append({"link": url, "title": _text(row.get("title")), "summary": description,
                        "job_location": "; ".join(locations), "application_deadline": deadline,
                        "published_parsed": published.utctimetuple() if published else None})
    return entries
