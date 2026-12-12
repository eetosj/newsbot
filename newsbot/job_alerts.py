"""Read LinkedIn and Duunitori search alerts without following email links."""

import imaplib
import os
import re
import ssl
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

from .articles import Article, ContentKind


MAX_MESSAGE_BYTES = 2_000_000
PROVIDERS = {"linkedin.com": "LinkedIn", "duunitori.fi": "Duunitori"}


def _domain(host: str) -> str | None:
    return next((d for d in PROVIDERS if host == d or host.endswith("." + d)), None)


def _listing_url(raw: str, domain: str) -> str | None:
    # Rebuild from a known listing identifier. No tracking parameters, redirect
    # targets, unsubscribe URLs, arbitrary paths or private mailbox tokens.
    try:
        parts = urlsplit(raw)
        if (parts.scheme != "https" or parts.username is not None or parts.port is not None
                or _domain(parts.hostname or "") != domain):
            return None
    except ValueError:
        return None
    if domain == "linkedin.com":
        match = re.fullmatch(r"/(?:comm/)?jobs/view/(?:[^/]+-)?([0-9]+)/?", parts.path)
        if match:
            return f"https://www.linkedin.com/jobs/view/{match[1]}"
    if domain == "duunitori.fi":
        match = re.fullmatch(r"/tyopaikat/tyo/([\w-]+)/?", parts.path)
        if match:
            return f"https://duunitori.fi/tyopaikat/tyo/{match[1]}"
    return None


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.href = None
        self.label = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(self.label)))
            self.href = None


def _links(text: str, html: bool) -> Iterator[tuple[str, str]]:
    if html:
        parser = _Links()
        parser.feed(text)
        parser.close()
        yield from parser.links
    else:
        previous = ""
        for line in text.splitlines():
            match = re.search(r"https://[^\s<>]+", line)
            if match:
                title = line[:match.start()].strip(" \t<:-") or previous
                yield match[0], title
                previous = ""
            elif line.strip():
                previous = line.strip()


def parse_alert(raw: bytes) -> list[Article]:
    """Only import direct listing titles. Never store headers or surrounding mail."""
    if len(raw) > MAX_MESSAGE_BYTES:
        return []
    message = BytesParser(policy=policy.default).parsebytes(raw)
    sender = message.get("From")
    if not sender or len(sender.addresses) != 1 or len(message.get_all("From")) != 1:
        return []
    domain = _domain(sender.addresses[0].domain.casefold())
    if not domain:
        return []
    try:
        sent = parsedate_to_datetime(str(message.get("Date", "")))
    except (ValueError, OverflowError):
        return []
    if sent.tzinfo is None:
        return []
    items = {}
    # Some providers use tracking redirects in HTML but include the direct URL
    # in the plain-text alternative. Never follow a redirect to discover a job.
    for subtype in ("html", "plain"):
        body = message.get_body(preferencelist=(subtype,))
        if body is None:
            continue
        for href, label in _links(body.get_content(), subtype == "html"):
            url = _listing_url(href, domain)
            title = " ".join(label.split())
            if not url or not 3 <= len(title) <= 250 or "@" in title or "://" in title:
                continue
            if url not in items or len(title) > len(items[url].title):
                items[url] = Article(url, title, PROVIDERS[domain], published_at=sent,
                                     content_kind=ContentKind.JOB_ALERT)
    return list(items.values())


def local_alerts(directory: Path) -> Iterator[bytes]:
    """Read exported .eml messages or a synchronized, dedicated Maildir."""
    if not directory.exists():
        return
    if not directory.is_dir():
        raise ValueError("job_alerts_dir must be a directory")
    for folder in (directory, directory / "new", directory / "cur"):
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in sorted(folder.iterdir()):
            if folder == directory and path.suffix.casefold() != ".eml":
                continue
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as stream:
                    yield stream.read(MAX_MESSAGE_BYTES + 1)


def mailbox_alerts(now: datetime, days: float) -> Iterator[bytes]:
    """Opt-in, read-only IMAP access to a dedicated alerts folder over TLS."""
    host = os.environ.get("NEWSBOT_IMAP_HOST")
    if not host:
        return
    user = os.environ.get("NEWSBOT_IMAP_USER")
    password = os.environ.get("NEWSBOT_IMAP_PASSWORD")
    folder = os.environ.get("NEWSBOT_IMAP_FOLDER", "JobAlerts")
    if not user or not password or not re.fullmatch(r"[\w./-]+", folder):
        raise ValueError("Invalid job alert mailbox configuration")
    since = now - timedelta(days=days + 1)
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[since.month - 1]
    date = f"{since.day:02}-{month}-{since.year}"
    with imaplib.IMAP4_SSL(host, ssl_context=ssl.create_default_context(), timeout=20) as mail:
        mail.login(user, password)
        if mail.select(folder, readonly=True)[0] != "OK":
            raise ValueError("Could not open the job alert folder")
        status, result = mail.uid("search", None, "SINCE", date, "SMALLER", str(MAX_MESSAGE_BYTES + 1),
                                  "OR", "FROM", "linkedin.com", "FROM", "duunitori.fi")
        if status != "OK":
            raise ValueError("Could not search the job alert folder")
        if not result or not result[0]:
            return
        for uid in reversed(result[0].split()):
            status, records = mail.uid("fetch", uid, "(BODY.PEEK[])")
            if status != "OK":
                raise ValueError("Unable to read a job alert")
            for part in records:
                if isinstance(part, tuple) and isinstance(part[1], bytes):
                    yield part[1]
