"""Article data shared by collection, evaluation, and delivery."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class ArticleStatus(StrEnum):
    PENDING = "pending"
    COOLDOWN = "cooldown"
    READY = "ready"
    POSTED = "posted"


class ContentKind(StrEnum):
    FULL_ARTICLE = "full_article"
    PARTIAL_ARTICLE = "partial_article"
    RESEARCH_ABSTRACT = "research_abstract"
    JOB_POSTING = "job_posting"
    JOB_ALERT = "job_alert"

    @property
    def is_job(self) -> bool:
        return self in (self.JOB_POSTING, self.JOB_ALERT)

    @property
    def link_only(self) -> bool:
        return self in (self.PARTIAL_ARTICLE, self.JOB_ALERT)


@dataclass(frozen=True)
class JobScore:
    technical: int
    experience: int
    stack: int
    location: int
    reactions: int

    @property
    def total(self) -> int:
        return max(0, min(100, self.technical + self.experience + self.stack + self.location + self.reactions))


@dataclass(frozen=True)
class Article:
    url: str
    title: str
    source: str
    content: str = ""
    published_at: datetime | None = None
    summary: str | None = None
    status: ArticleStatus = ArticleStatus.PENDING
    posted_at: datetime | None = None
    cooldown_until: datetime | None = None
    next_delivery_attempt: datetime | None = None
    reevaluation_priority: bool = False
    content_kind: ContentKind = ContentKind.FULL_ARTICLE
    summary_omitted: bool = False
    application_deadline: datetime | None = None
    # Recomputed when selecting deliveries so changes to preferences take effect.
    score: JobScore | None = None

    @property
    def delivery_notice(self) -> str | None:
        if self.summary_omitted:
            return "AI summary omitted after repeated source-verification failures. Read the original source."
        if self.content_kind == ContentKind.PARTIAL_ARTICLE:
            return "Full article text was not retrieved. Access may be restricted. No AI summary."
        if self.content_kind == ContentKind.RESEARCH_ABSTRACT:
            return "Abstract-based research preview; the full paper was not reviewed."
        if self.content_kind == ContentKind.JOB_POSTING:
            return "Check the original listing for current requirements and deadlines."
        if self.content_kind == ContentKind.JOB_ALERT:
            return "Title from a job alert. Check the listing for the posting date and requirements."
        return None
