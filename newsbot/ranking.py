"""Explainable job ordering after eligibility and factual checks."""

import re
from dataclasses import replace
from functools import lru_cache

from .articles import Article, JobScore
from .config import JobRankingConfig
from .keywords import KeywordMatcher
from .preferences import preference


_EXPERIENCE = re.compile(
    r"(?<![\d.])(\d{1,2})(?:\s*[-–]\s*\d{1,2})?\+?\s*"
    r"(?:years?['’]?\s+(?:of\s+)?(?:[\w-]+\s+){0,3}experience|"
    r"(?:vuoden|vuotta)\s+(?:[\w-]+\s+){0,3}(?:työ)?kokemu\w*)\b", re.I
)


@lru_cache(maxsize=32)
def _terms(terms: tuple[str, ...]) -> KeywordMatcher:
    return KeywordMatcher({term: [] for term in terms})


def score_job(article: Article, config: JobRankingConfig, signal: float = 0) -> JobScore:
    role = f"{article.title}\n{article.summary or ''}"
    roles = _terms(config.technical_roles)
    technical = 30
    if roles.match(article.title):
        technical = 40
    elif config.technical_roles and not roles.match(role):
        technical = 15
    # Use the lower end of an experience range. Ignore company age and study years.
    years = [int(m[1]) for m in _EXPERIENCE.finditer(article.content)]
    experience = 25
    if years:
        experience = max(0, 25 - 10 * max(0, max(years) - config.max_experience_years))
    elif not re.search(r"intern|trainee|harjoittel|entry.level|kesätyö|graduate", article.title, re.I):
        experience = 20
    # The first line holds the structured city/country for employer boards.
    first, separator, _ = article.content.partition("\n")
    location = f"{first if separator else ''}\n{role}"
    local = not config.locations or _terms(config.locations).match(location)
    # A passing mention in company boilerplate weighs less than a skill in
    # the title or verified description of the job.
    skills = _terms(config.technologies)
    direct = set(skills.match(role))
    secondary = set(skills.match(article.content)) - direct
    stack = min(20, 10 * len(direct) + min(10, 4 * len(secondary))) if config.technologies else 20
    return JobScore(technical, experience, stack, 15 if local else 0, round(10 * signal))


def rank(items: list[Article], feedback: list[tuple[str, int, int]],
         ranking: JobRankingConfig | None) -> list[Article]:
    """Stable sort keeps original queue order for ties."""
    if ranking is None:
        return sorted(items, key=lambda a: preference(a, feedback).signal, reverse=True) if feedback else items
    scored = [replace(a, score=score_job(a, ranking, preference(a, feedback).signal)) for a in items]
    return sorted(scored, key=lambda a: a.score.total, reverse=True)
