"""Conservative identity checks for one vacancy advertised on multiple sites."""

import re
import unicodedata
from datetime import timedelta

from .articles import Article

WINDOW = timedelta(days=30)
_SUFFIXES = {"oy", "oyj", "ab", "abp", "ltd", "inc", "llc", "gmbh"}


def _words(text: str) -> tuple[str, ...]:
    # Preserve C, C++ and C# as different specializations.
    return tuple(re.findall(r"[^\W_]+(?:\+\+|#)?", unicodedata.normalize("NFKC", text).casefold()))


def _employer(article: Article) -> tuple[str, ...]:
    # The two public-sector feeds represent many employers.
    if article.source in {"Valtiolle", "Kuntarekry"}:
        return ()
    name = _words(article.source.partition(" · ")[2] or article.source)
    while name and name[-1] in _SUFFIXES:
        name = name[:-1]
    return name


def _cities(article: Article) -> set[str]:
    # The collector puts structured board locations on their own first line.
    first, separator, _ = article.content.partition("\n")
    if not separator or len(first) > 180:
        return set()
    cities = set()
    for location in first.split(";"):
        parts = [s.strip().casefold() for s in location.split(",")]
        if len(parts) > 1 and parts[-1] in {"finland", "suomi", "fi"} and parts[0]:
            cities.add(parts[0])
    return cities


def _title(article: Article, cities: set[str]) -> tuple[str, ...]:
    tokens = _words(article.title)
    if tokens and tokens[-1] in cities:
        tokens = tokens[:-1]
    return tokens


def same_vacancy(a: Article, b: Article) -> bool:
    if a.url == b.url:
        return True
    if not (a.content_kind.is_job and b.content_kind.is_job and a.published_at and b.published_at):
        return False
    if a.source == b.source or abs(a.published_at - b.published_at) > WINDOW:
        return False
    employer = _employer(a)
    if not employer or employer != _employer(b):
        return False
    left, right = _cities(a), _cities(b)
    if left and right and not left.intersection(right):
        return False
    cities = left | right
    title = _title(a, cities)
    if not title or title != _title(b, cities):
        return False
    if left and right:
        return True
    # Without a confirmed shared city require nearly identical descriptions.
    one, two = set(_words(a.content)), set(_words(b.content))
    return len(one & two) >= 20 and len(one & two) / len(one | two) >= 0.9


def distinct_jobs(items: list[Article], posted: list[Article]) -> list[Article]:
    kept = []
    for item in items:
        if not any(same_vacancy(item, old) for old in posted + kept):
            kept.append(item)
    return kept
