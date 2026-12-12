"""Small, queue-specific relevance signals learned from aggregate reactions."""

import re
from dataclasses import dataclass

from .articles import Article

_GENERIC = set("junior trainee internship intern harjoittelija korkeakouluharjoittelija "
               "summer entry level associate new for the and with this that from are how "
               "what why finland helsinki kesätyö".split())


def title_terms(title: str) -> set[str]:
    return {term for term in re.findall(r"[^\W_]+(?:\+\+|#)?", title.casefold())
            if len(term) > 2 or term in {"ai", "ml", "qa", "ux", "c#"}} - _GENERIC


@dataclass(frozen=True)
class Preference:
    signal: float = 0
    examples: tuple[tuple[str, str], ...] = ()


def preference(article: Article, feedback: list[tuple[str, int, int]]) -> Preference:
    terms = title_terms(article.title)
    matches = []
    for title, up, down in feedback:
        other = title_terms(title)
        common = terms & other
        if common and up != down:
            similarity = len(common) / len(terms | other)
            vote = (up - down) / (up + down)
            matches.append((similarity * vote, title[:110]))
    matches.sort(key=lambda pair: abs(pair[0]), reverse=True)
    strongest = matches[:3]
    signal = sum(value for value, _ in strongest) / max(1, sum(abs(v) for v, _ in strongest))
    examples = tuple(("liked" if value > 0 else "disliked", title) for value, title in strongest)
    return Preference(signal, examples)
