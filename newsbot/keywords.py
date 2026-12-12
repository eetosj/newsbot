"""Broad candidate filtering; model relevance assessment comes afterward."""

import re
import unicodedata


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def excluded_title(title: str, phrases: tuple[str, ...]) -> str | None:
    """Match whole title phrases across punctuation, including non-ASCII hyphens."""
    def words(value: str) -> str:
        return " " + " ".join(re.findall(r"[^\W_]+", _normalize(value))) + " "

    normalized = words(title)
    return next((phrase for phrase in phrases if words(phrase) in normalized), None)


class KeywordMatcher:
    def __init__(self, groups: dict[str, list[str]]):
        self._patterns = {}
        for key, synonyms in groups.items():
            terms = {_normalize(term) for term in [key, *synonyms] if term.strip()}
            if not terms:
                raise ValueError("Keyword groups must not be empty")
            self._patterns[key] = re.compile(
                r"(?<!\w)(?:" + "|".join(re.escape(term) for term in sorted(terms)) + r")(?!\w)"
            )

    def match(self, text: str) -> tuple[str, ...]:
        normalized = _normalize(text)
        return tuple(key for key, pattern in self._patterns.items() if pattern.search(normalized))

    def matching_terms(self, text: str) -> dict[str, list[str]]:
        """Only the exact normalized alternatives present, grouped by configured topic."""
        normalized = _normalize(text)
        return {key: sorted(set(pattern.findall(normalized)))
                for key, pattern in self._patterns.items()}
