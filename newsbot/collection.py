"""One collection pass: feeds → source text → keywords → pending storage."""

import calendar
import base64
import imaplib
import json
import logging
import math
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.errors import MessageError
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

import feedparser
import trafilatura

from .articles import Article, ContentKind
from .config import CollectionConfig, FeedSource, HttpConfig, http_url
from .job_boards import board_entries
from .job_alerts import local_alerts, mailbox_alerts, parse_alert
from .keywords import KeywordMatcher
from .recency import exclusion_reason, utc_now
from .storage import ArticleStore


logger = logging.getLogger(__name__)


class FetchError(Exception):
    """An HTTP resource could not be retrieved for this collection pass."""


@dataclass(frozen=True)
class FetchResult:
    body: bytes
    url: str
    content_type: str


class HttpFetcher:
    """Whole-fetch deadlines with cancellable workers and per-host spacing.

    A worker process bounds DNS, all connection attempts, redirects, and body
    reads together. Socket timeouts alone cannot enforce that deadline. Host
    spacing happens before the deadline; parsing/extraction happen afterward.
    """

    def __init__(self, *, timeout: float = 15, max_bytes: int = 5_000_000,
                 address_family: str = "ipv4"):
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("HTTP deadline must be positive and finite")
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("HTTP size limit must be a positive integer")
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.address_family = HttpConfig(address_family).address_family
        self._last_request: dict[str, float] = {}

    def __call__(self, url: str) -> FetchResult:
        if not http_url(url):
            raise FetchError("Only HTTP(S) resources are supported")
        host = urlsplit(url).hostname or ""
        gap = 3.0 if host == "arxiv.org" or host.endswith(".arxiv.org") else 0.5
        remaining = self._last_request.get(host, 0) + gap - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        started = time.monotonic()
        self._last_request[host] = started
        logger.info("Fetching %s (%s; %.1fs deadline)", url, self.address_family, self.timeout)
        process = None
        try:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("_fetch_worker.py")),
                 url, str(self.timeout), str(self.max_bytes), self.address_family],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            remaining = self.timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise FetchError(f"HTTP fetch exceeded its {self.timeout:g}s deadline")
            output, error_output = process.communicate(timeout=remaining)
            if process.returncode:
                detail = error_output.decode("utf-8", errors="replace").strip()
                raise FetchError(detail or f"HTTP worker exited with code {process.returncode}")
            result = json.loads(output)
            body = base64.b64decode(result["body"], validate=True)
            if len(body) > self.max_bytes:
                raise FetchError("Resource exceeds the collection size limit")
            logger.info("Fetched %s in %.1fs (%d bytes)", url, time.monotonic() - started, len(body))
            return FetchResult(body, result["url"], result["content_type"])
        except subprocess.TimeoutExpired as error:
            raise FetchError(f"HTTP fetch exceeded its {self.timeout:g}s deadline") from error
        except (OSError, ValueError, KeyError) as error:
            raise FetchError(str(error)) from error
        except FetchError:
            raise
        finally:
            # Also runs on Ctrl+C: do not leave a blocked HTTP worker behind.
            if process is not None and process.poll() is None:
                process.kill()
                process.communicate()
            if process is not None:
                if process.stdout is not None:
                    process.stdout.close()
                if process.stderr is not None:
                    process.stderr.close()
            logger.info("Fetch ended for %s after %.1fs", url, time.monotonic() - started)


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag in {"p", "br", "div", "li"} and not self.hidden:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1
        if not self.hidden:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(html: str) -> str:
    parser = _TextParser()
    parser.feed(html)
    parser.close()
    return " ".join("".join(parser.parts).split())


def _job_content(entry, excerpt: str) -> str:
    # Atom content and RSS content:encoded can contain more than the summary.
    descriptions = [plain_text(part.get("value", "")) for part in entry.get("content", [])
                    if part.get("type") in {"text/plain", "text/html", "application/xhtml+xml"}]
    description = "\n".join(filter(None, descriptions))
    if excerpt and excerpt not in description:
        description = "\n".join(filter(None, (excerpt, description)))
    location = ", ".join(plain_text(entry[key]) for key in ("tt_city", "tt_country")
                         if entry.get(key))
    return "\n".join(filter(None, [entry.get("job_location") or location, description]))


def _entries(source: FeedSource, response: FetchResult) -> list:
    if source.format != "feed":
        return board_entries(response.body, source)
    feed = feedparser.parse(response.body, response_headers={
        "content-location": response.url, "content-type": response.content_type,
    })
    if not feed.version:
        raise FetchError("Response is not a supported RSS/Atom feed")
    if feed.bozo:
        logger.warning("Feed %s has parsing issues: %s", source.name, feed.get("bozo_exception"))
    return feed.entries


def _publication_date(entry) -> datetime | None:
    # An updated timestamp does not prove a new publication.
    date = entry.get("published_parsed")
    if date:
        try:
            return datetime.fromtimestamp(calendar.timegm(date), timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    return None


def canonical_url(url: str) -> str:
    """Remove fragments and common tracking parameters; preserve semantic queries."""
    parsed = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if not key.casefold().startswith("utm_") and key.casefold() not in {"fbclid", "gclid"}]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def _restricted_html(html: str) -> bool:
    # Detect declared paid content before extraction, even if HTML contains text.
    for script in re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S):
        try:
            data = json.loads(script)
        except (ValueError, TypeError):
            continue

        def restricted(value):
            if isinstance(value, dict):
                free = value.get("isAccessibleForFree")
                if free is False or (isinstance(free, str) and free.casefold() == "false"):
                    return True
                return any(restricted(child) for child in value.values())
            if isinstance(value, list):
                return any(restricted(child) for child in value)
            return False

        if restricted(data):
            return True
    return bool(re.search(
        r"subscribe to (?:continue|keep) reading|subscription required to read|"
        r"tilaa lukeaksesi|kirjaudu lukeaksesi|vain tilaajille", plain_text(html), re.I
    ))


def extract_article(response: FetchResult) -> str | None:
    """Best-effort main-body extraction; never treat a declared paywall as full text."""
    if response.content_type and not any(
        value in response.content_type.casefold() for value in ("text/html", "application/xhtml+xml")
    ):
        return None
    html = trafilatura.utils.decode_file(response.body)
    if _restricted_html(html):
        return None
    text = trafilatura.extract(html, url=response.url, include_comments=False,
                               include_tables=True)
    # A short teaser is not enough evidence that the article body was retrieved.
    return text if text and len(text.strip()) >= 200 else None


@dataclass
class CollectionResult:
    discovered: int = 0
    stored: int = 0
    duplicates: int = 0
    unmatched: int = 0
    partial: int = 0
    abstracts: int = 0
    jobs: int = 0
    alerts: int = 0
    source_errors: int = 0
    date_excluded: int = 0
    deferred_for_reevaluation: bool = False


class Collector:
    def __init__(self, config: CollectionConfig, store: ArticleStore, *,
                 fetch: Callable[[str], FetchResult] | None = None,
                 extract: Callable[[FetchResult], str | None] = extract_article):
        self.config = config
        self.store = store
        self.fetch = fetch or HttpFetcher(address_family=config.http.address_family)
        self.extract = extract

    def collect(self, *, limit_per_source: int | None = None, jobs: bool = False,
                now: datetime | None = None) -> CollectionResult:
        if limit_per_source is not None and limit_per_source < 1:
            raise ValueError("limit_per_source must be positive")
        groups = self.config.job_keywords if jobs else self.config.keywords
        if not groups:
            raise ValueError("Configure job_keywords before collecting jobs")
        matcher = KeywordMatcher(groups)
        result = CollectionResult()
        now = now or utc_now()
        first = self.store.pending(now=now, jobs=jobs, limit=1)
        if first and first[0].reevaluation_priority:
            result.deferred_for_reevaluation = True
            logger.info("Collection deferred: priority reevaluations must be processed first")
            return result
        for source in self.config.sources:
            if not source.enabled or (source.kind == "job") != jobs:
                continue
            started = time.monotonic()
            stored_before = result.stored
            logger.info("Reading feed %s: %s", source.name, source.url)
            try:
                response = self.fetch(source.url)
                available = _entries(source, response)
                entries = available[:limit_per_source]
                logger.info("Feed %s: checking %d of %d items", source.name, len(entries), len(available))
                for entry in entries:
                    self._collect_entry(source, entry, response.url, result, now, matcher)
            except (FetchError, ValueError) as error:
                result.source_errors += 1
                logger.warning("Source %s failed: %s", source.name, error)
            logger.info("Feed %s finished in %.1fs; %d candidates stored", source.name,
                        time.monotonic() - started, result.stored - stored_before)
        if jobs:
            if self.config.job_alerts_dir:
                self._collect_alerts(local_alerts(self.config.job_alerts_dir), "local", result,
                                     matcher, now, limit_per_source)
            self._collect_alerts(mailbox_alerts(now, self.config.evaluation.job_max_age_days),
                                 "IMAP", result, matcher, now, limit_per_source)
        return result

    def _collect_alerts(self, messages: Iterator[bytes], label: str, result: CollectionResult,
                        matcher: KeywordMatcher, now: datetime, limit: int | None) -> None:
        counts = {}
        scanned = 0
        try:
            for raw in messages:
                scanned += 1
                try:
                    items = parse_alert(raw)
                except (ValueError, LookupError, MessageError, RecursionError):
                    logger.warning("Skipping malformed %s alert", label)
                    continue
                for item in items:
                    count = counts.get(item.source, 0)
                    if limit is not None and count >= limit:
                        continue
                    counts[item.source] = count + 1
                    result.discovered += 1
                    if exclusion_reason(item.published_at, item.content_kind, self.config.evaluation, now=now):
                        result.date_excluded += 1
                        continue
                    self._save(item, result, matcher)
        except (OSError, ValueError, imaplib.IMAP4.error) as error:
            result.source_errors += 1
            # Server errors may include private mailbox or authentication data.
            logger.warning("Could not read %s job alerts (%s)", label, type(error).__name__)
        if scanned and not counts:
            logger.warning("Found no direct job links in %d %s messages", scanned, label)
        for provider, count in counts.items():
            logger.info("Checked %d %s job alerts via %s", count, provider, label)

    def _collect_entry(self, source: FeedSource, entry, feed_url: str,
                       result: CollectionResult, now: datetime, matcher: KeywordMatcher) -> None:
        result.discovered += 1
        try:
            url = canonical_url(urljoin(feed_url, entry.get("link", "")))
        except ValueError:
            logger.warning("Skipping malformed link from %s", source.name)
            return
        title = plain_text(entry.get("title", ""))
        if not entry.get("link") or not title or not http_url(url):
            logger.warning("Skipping malformed item from %s", source.name)
            return
        if self.store.get(url) is not None:
            result.duplicates += 1
            return
        published_at = _publication_date(entry)
        kind = {"news": ContentKind.FULL_ARTICLE, "research": ContentKind.RESEARCH_ABSTRACT,
                "job": ContentKind.JOB_POSTING}[source.kind]
        reason = exclusion_reason(published_at, kind, self.config.evaluation, now=now)
        if reason:
            result.date_excluded += 1
            logger.debug("Excluded %s: %s", url, reason)
            return
        excerpt = plain_text(entry.get("summary", ""))
        deadline = None
        if kind == ContentKind.JOB_POSTING:
            if source.format != "feed":
                deadline = entry.get("application_deadline")
            # Kuntarekry and Valtiolle publish a timezone-aware application cutoff.
            if entry.get("kr_enddate"):
                try:
                    deadline = datetime.strptime(entry["kr_enddate"], "%Y-%m-%d %H:%M:%S %z")
                except ValueError:
                    logger.warning("Skipping job with invalid application deadline: %s", url)
                    result.date_excluded += 1
                    return
            if deadline and deadline <= now:
                result.date_excluded += 1
                return
            country = entry.get("tt_country")
            if source.country and country and country.casefold() != source.country.strip().casefold():
                result.unmatched += 1
                return
            content = _job_content(entry, excerpt)
        elif kind == ContentKind.RESEARCH_ABSTRACT:
            # Current arXiv RSS descriptions prefix the abstract with metadata.
            abstract = re.split(r"\bAbstract:\s*", excerpt, maxsplit=1)
            content = abstract[-1].strip()
            if not content:
                logger.warning("Skipping research item without an abstract: %s", url)
                return
        else:
            try:
                content = self.extract(self.fetch(url))
            except (FetchError, ValueError) as error:
                logger.warning("Article retrieval failed for %s: %s", url, error)
                content = None
            kind = ContentKind.FULL_ARTICLE if content else ContentKind.PARTIAL_ARTICLE
            content = content or excerpt
        item = Article(url=url, title=title, source=source.name, content=content,
                       published_at=published_at, content_kind=kind, application_deadline=deadline)
        self._save(item, result, matcher)

    def _save(self, item: Article, result: CollectionResult, matcher: KeywordMatcher) -> None:
        kind = item.content_kind
        matches = matcher.match(f"{item.title}\n{item.content}")
        required = len(self.config.job_keywords) if kind.is_job else 1
        if len(matches) < required or (kind.is_job and self.config.job_title_groups
                and not set(self.config.job_title_groups).issubset(matcher.match(item.title))):
            result.unmatched += 1
            return
        if self.store.add(item):
            result.stored += 1
            result.partial += int(kind == ContentKind.PARTIAL_ARTICLE)
            result.abstracts += int(kind == ContentKind.RESEARCH_ABSTRACT)
            result.jobs += int(kind.is_job)
            result.alerts += int(kind == ContentKind.JOB_ALERT)
        else:
            result.duplicates += 1
