"""Editable JSON configuration for feeds and keyword groups."""

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


def http_url(value: str) -> bool:
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                and parsed.username is None and parsed.port != 0)
    except ValueError:
        return False


@dataclass(frozen=True)
class FeedSource:
    name: str
    url: str = ""
    kind: str = "news"
    enabled: bool = True
    country: str | None = None
    format: str = "feed"
    file: Path | None = None

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Each source needs a name")
        if self.file is not None:
            if self.format != "listings" or self.url != "" or not isinstance(self.file, Path):
                raise ValueError("Only listings support a local file in place of a URL")
        elif not http_url(self.url):
            raise ValueError("Each remote source needs an HTTP(S) feed URL")
        if self.kind not in {"news", "research", "job"}:
            raise ValueError("Source kind must be news, research or job")
        if self.format != "feed" and (
                self.kind != "job" or self.format not in {"ashby", "greenhouse", "listings"}):
            raise ValueError("Only job sources support ashby, greenhouse or listings in place of feed")
        if self.country is not None and (self.kind != "job" or not isinstance(self.country, str)
                                         or not self.country.strip()):
            raise ValueError("country must be a nonempty string on a job source")
        if not isinstance(self.enabled, bool):
            raise ValueError("Source enabled must be a boolean")


def _positive_number(value: float, name: str) -> None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0 or value > 36500):
        raise ValueError(f"{name} must be a positive finite number no greater than 36500")


@dataclass(frozen=True)
class EvaluationConfig:
    news_max_age_days: float = 3
    research_max_age_days: float = 14
    rejection_cooldown_hours: float = 24
    job_max_age_days: float = 14

    def __post_init__(self):
        for name in ("news_max_age_days", "research_max_age_days", "job_max_age_days",
                     "rejection_cooldown_hours"):
            _positive_number(getattr(self, name), name)


@dataclass(frozen=True)
class OllamaConfig:
    model: str | None = None
    base_url: str = "http://localhost:11434"
    timeout_seconds: float = 120
    context_tokens: int = 16384
    think: bool = False
    gpu_layers: int | None = None

    def __post_init__(self):
        if self.gpu_layers is not None and (type(self.gpu_layers) is not int or self.gpu_layers < 0):
            raise ValueError("ollama.gpu_layers must be a nonnegative integer")
        if type(self.think) is not bool:
            raise ValueError("ollama.think must be a boolean")
        if self.model is not None and (not isinstance(self.model, str) or not self.model.strip()):
            raise ValueError("Ollama model must be a nonempty string, or null until selected")
        if not isinstance(self.base_url, str) or not http_url(self.base_url):
            raise ValueError("Ollama base_url must be an HTTP(S) URL")
        parsed = urlsplit(self.base_url)
        if parsed.query or parsed.fragment:
            raise ValueError("Ollama base_url must not include a query or fragment")
        _positive_number(self.timeout_seconds, "timeout_seconds")
        if type(self.context_tokens) is not int or not 4096 <= self.context_tokens <= 1_048_576:
            raise ValueError("context_tokens must be an integer between 4096 and 1048576")


@dataclass(frozen=True)
class HttpConfig:
    address_family: str = "ipv4"

    def __post_init__(self):
        if self.address_family not in {"ipv4", "auto"}:
            raise ValueError("http.address_family must be ipv4 or auto")


@dataclass(frozen=True)
class JobRankingConfig:
    technical_roles: tuple[str, ...] = ()
    technologies: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    max_experience_years: int = 2

    def __post_init__(self):
        for key in ("technical_roles", "technologies", "locations"):
            values = getattr(self, key)
            if not isinstance(values, (tuple, list)) or not all(
                    isinstance(v, str) and v.strip() for v in values):
                raise ValueError(f"job_ranking.{key} must list nonempty phrases")
            object.__setattr__(self, key, tuple(dict.fromkeys(v.strip() for v in values)))
        if type(self.max_experience_years) is not int or self.max_experience_years < 0:
            raise ValueError("job_ranking.max_experience_years must be a nonnegative integer")


@dataclass(frozen=True)
class CollectionConfig:
    sources: tuple[FeedSource, ...]
    keywords: dict[str, list[str]]
    evaluation: EvaluationConfig = field(default_factory=EvaluationConfig)
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    job_keywords: dict[str, list[str]] = field(default_factory=dict)
    job_title_groups: tuple[str, ...] = ()
    job_excluded_titles: tuple[str, ...] = ()
    job_focus: str | None = None
    job_ranking: JobRankingConfig | None = None


def _keyword_groups(keywords, name: str) -> dict[str, list[str]]:
    if not isinstance(keywords, dict) or not keywords:
        raise ValueError(f"{name} must be a nonempty dictionary")
    for key, synonyms in keywords.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Keyword keys must be nonempty strings")
        if (not isinstance(synonyms, list)
                or any(not isinstance(term, str) or not term.strip() for term in synonyms)):
            raise ValueError("Each keyword must map to a list of nonempty synonyms")
    return keywords


def load_config(path: str | Path) -> CollectionConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a JSON object")
    keywords = _keyword_groups(data.get("keywords"), "keywords")
    sources = data.get("sources")
    if not isinstance(sources, list):
        raise ValueError("sources must be a list")
    if any(not isinstance(source, dict) for source in sources):
        raise ValueError("Each source must be an object")
    for source in sources:
        if "file" in source:
            if not isinstance(source["file"], str) or not source["file"].strip():
                raise ValueError("Source file must be a nonempty path")
            source["file"] = Path(path).parent / Path(source["file"]).expanduser()
    feeds = tuple(FeedSource(**source) for source in sources)
    job_keywords = {}
    if "job_keywords" in data or any(s.enabled and s.kind == "job" for s in feeds):
        job_keywords = _keyword_groups(data.get("job_keywords"), "job_keywords")
    title_groups = data.get("job_title_groups", [])
    if not isinstance(title_groups, list) or not all(
            isinstance(key, str) and key in job_keywords for key in title_groups):
        raise ValueError("job_title_groups must list keys from job_keywords")
    excluded = data.get("job_excluded_titles", [])
    if not isinstance(excluded, list) or not all(
            isinstance(term, str) and any(c.isalnum() for c in term) for term in excluded):
        raise ValueError("job_excluded_titles must be a list of title phrases")
    focus = data.get("job_focus")
    if focus is not None and (not isinstance(focus, str) or not focus.strip()):
        raise ValueError("job_focus must be a nonempty description of the desired work")
    ranking = data.get("job_ranking")
    if ranking is not None and not isinstance(ranking, dict):
        raise ValueError("job_ranking must be an object")
    evaluation = data.get("evaluation", {})
    ollama = data.get("ollama", {})
    http = data.get("http", {})
    if not all(isinstance(section, dict) for section in (evaluation, ollama, http)):
        raise ValueError("evaluation, ollama, and http must be objects")
    return CollectionConfig(feeds, keywords, EvaluationConfig(**evaluation), OllamaConfig(**ollama),
                            HttpConfig(**http), job_keywords=job_keywords, job_title_groups=tuple(title_groups),
                            job_excluded_titles=tuple(excluded), job_focus=focus,
                            job_ranking=JobRankingConfig(**ranking) if ranking is not None else None)
