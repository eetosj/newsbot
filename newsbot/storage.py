"""Persistent article state. External API calls belong outside transactions."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

from .articles import Article, ArticleStatus, ContentKind


# Apply the same selection before ordering and limiting both work queues.
_QUEUE_FILTER = """
    (content_kind IN ('job_posting', 'job_alert')) = :jobs
    AND (application_deadline IS NULL OR application_deadline > :now)
"""


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must include a timezone")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _now(value: datetime | None) -> str:
    return str(_timestamp(value or datetime.now(timezone.utc)))


def _article(row: sqlite3.Row) -> Article:
    data = dict(row)
    for field in ("published_at", "posted_at", "cooldown_until", "next_delivery_attempt",
                  "application_deadline"):
        data[field] = datetime.fromisoformat(data[field]) if data[field] else None
    data["status"] = ArticleStatus(data["status"])
    data["content_kind"] = ContentKind(data["content_kind"])
    data["reevaluation_priority"] = bool(data["reevaluation_priority"])
    data["summary_omitted"] = bool(data["summary_omitted"])
    return Article(**data)


class ArticleStore:
    """A single local SQLite connection; use it from one thread at a time.

    All writes commit before returning. URLs are exact identifiers: collectors
    should normalize URLs before insertion if their feeds use tracking variants.
    """

    def __init__(self, path: str | Path):
        self._connection = sqlite3.connect(str(path), timeout=5)
        self._connection.row_factory = sqlite3.Row
        try:
            self._initialize()
        except Exception:
            self._connection.close()
            raise

    def _initialize(self) -> None:
        # An explicit transaction makes the table rebuild atomic, including DDL.
        self._connection.execute("BEGIN IMMEDIATE")
        with self._connection:
            version = self._connection.execute("PRAGMA user_version").fetchone()[0]
            if version > 5:
                raise ValueError("Database schema is newer than this application")
            exists = self._connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'articles'"
            ).fetchone()
            columns = {row["name"] for row in self._connection.execute(
                "PRAGMA table_info(articles)"
            )}
            if exists and version < 5:
                self._create_table("articles_v5")
                names = ("url, title, source, content, published_at, summary, status, "
                         "posted_at, cooldown_until, next_delivery_attempt, reevaluation_priority")
                for column in ("content_kind", "summary_omitted", "application_deadline"):
                    if column in columns:
                        names += ", " + column
                self._connection.execute(
                    f"INSERT INTO articles_v5 ({names}) SELECT {names} FROM articles ORDER BY rowid"
                )
                self._connection.execute("DROP TABLE articles")
                self._connection.execute("ALTER TABLE articles_v5 RENAME TO articles")
            elif not exists:
                self._create_table("articles")
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS articles_status ON articles(status)"
            )
            self._connection.execute("PRAGMA user_version = 5")
            self._connection.execute("""
                CREATE TABLE IF NOT EXISTS delivery_cooldowns (
                    channel_id TEXT PRIMARY KEY NOT NULL,
                    next_attempt TEXT NOT NULL
                )
            """)

            self._connection.execute("""
                CREATE TABLE IF NOT EXISTS discord_messages (
                    url TEXT PRIMARY KEY NOT NULL REFERENCES articles(url),
                    channel_id TEXT NOT NULL,
                    message_id TEXT NOT NULL UNIQUE,
                    upvotes INTEGER NOT NULL DEFAULT 0 CHECK(upvotes >= 0),
                    downvotes INTEGER NOT NULL DEFAULT 0 CHECK(downvotes >= 0),
                    checked_at TEXT,
                    deleted INTEGER NOT NULL DEFAULT 0
                )
            """)

    def _create_table(self, name: str) -> None:
        # Names are fixed internal constants, never supplied by configuration.
        self._connection.execute(f"""
                CREATE TABLE {name} (
                    url TEXT PRIMARY KEY NOT NULL,
                    title TEXT NOT NULL,
                    source TEXT NOT NULL,
                    content TEXT NOT NULL,
                    published_at TEXT,
                    summary TEXT,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'cooldown', 'ready', 'posted')),
                    posted_at TEXT,
                    cooldown_until TEXT,
                    next_delivery_attempt TEXT,
                    reevaluation_priority INTEGER NOT NULL DEFAULT 0
                        CHECK (reevaluation_priority IN (0, 1)),
                    content_kind TEXT NOT NULL DEFAULT 'full_article'
                        CHECK (content_kind IN ('full_article', 'partial_article',
                                                'research_abstract', 'job_posting', 'job_alert')),
                    summary_omitted INTEGER NOT NULL DEFAULT 0 CHECK (summary_omitted IN (0, 1)),
                    application_deadline TEXT
                        CHECK (application_deadline IS NULL OR content_kind = 'job_posting'),
                    CHECK (summary_omitted = 0 OR (summary IS NULL
                           AND content_kind NOT IN ('partial_article', 'job_alert') AND status IN ('ready', 'posted'))),
                    CHECK ((status = 'posted') = (posted_at IS NOT NULL)),
                    CHECK ((status = 'cooldown') = (cooldown_until IS NOT NULL)),
                    CHECK (content_kind NOT IN ('partial_article', 'job_alert') OR summary IS NULL),
                    CHECK (status NOT IN ('ready', 'posted') OR content_kind IN ('partial_article', 'job_alert')
                           OR summary_omitted = 1
                           OR (summary IS NOT NULL AND length(trim(summary)) > 0)),
                    CHECK (next_delivery_attempt IS NULL OR status = 'ready')
                )
            """)

    def __enter__(self) -> "ArticleStore":
        return self

    def __exit__(self, exc_type: type[BaseException] | None,
                 exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        self._connection.close()

    def add(self, article: Article) -> bool:
        """Insert a new pending article. Existing URLs keep their current state."""
        if not all(value.strip() for value in (article.url, article.title, article.source)):
            raise ValueError("URL, title, and source must not be blank")
        if (article.status != ArticleStatus.PENDING or article.summary is not None
                or article.posted_at is not None or article.cooldown_until is not None
                or article.next_delivery_attempt is not None or article.reevaluation_priority
                or article.summary_omitted):
            raise ValueError("New articles must be pending without processing state")
        with self._connection:
            cursor = self._connection.execute("""
                INSERT INTO articles (url, title, source, content, published_at, content_kind,
                                      application_deadline)
                VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(url) DO NOTHING
            """, (article.url, article.title, article.source, article.content,
                  _timestamp(article.published_at), ContentKind(article.content_kind).value,
                  _timestamp(article.application_deadline)))
        return cursor.rowcount == 1

    def get(self, url: str) -> Article | None:
        row = self._connection.execute(
            "SELECT * FROM articles WHERE url = ?", (url,)
        ).fetchone()
        return _article(row) if row else None

    def recent_jobs(self, since: datetime, *, posted_only: bool = False) -> list[Article]:
        return self._select("""
            SELECT * FROM articles WHERE content_kind IN ('job_posting', 'job_alert')
                AND published_at >= :since AND (:posted_only = 0 OR status = 'posted')
        """, {"since": _timestamp(since), "posted_only": posted_only}, None)

    def pending(self, *, now: datetime | None = None, jobs: bool = False,
                limit: int | None = None) -> list[Article]:
        """Release expired cooldowns and prioritize reevaluations in this queue."""
        params = {"now": _now(now), "jobs": jobs}
        with self._connection:
            self._connection.execute(f"""
                UPDATE articles SET status = 'pending', cooldown_until = NULL,
                    reevaluation_priority = 1
                WHERE status = 'cooldown' AND cooldown_until <= :now AND {_QUEUE_FILTER}
            """, params)
        return self._select(f"""
            SELECT * FROM articles WHERE status = 'pending' AND {_QUEUE_FILTER}
            ORDER BY reevaluation_priority DESC, rowid
        """, params, limit)

    def reset_cooldowns(self) -> int:
        """Call when preferences change; posted and ready articles stay intact."""
        with self._connection:
            cursor = self._connection.execute("""
                UPDATE articles SET status = 'pending', cooldown_until = NULL,
                    reevaluation_priority = 1
                WHERE status = 'cooldown'
            """)
        return cursor.rowcount

    def reject(self, url: str, *, until: datetime) -> None:
        self._transition("""
            UPDATE articles SET status = 'cooldown', cooldown_until = ?,
                reevaluation_priority = 0
            WHERE url = ? AND status = 'pending'
        """, (_timestamp(until), url), url, ArticleStatus.PENDING)

    def mark_ready(self, url: str, summary: str | None = None, *,
                   summary_omitted: bool = False) -> None:
        """Queue a summary, partial news, or an explicit verification fallback."""
        if type(summary_omitted) is not bool:
            raise ValueError("summary_omitted must be a boolean")
        item = self.get(url)
        if item is None:
            raise KeyError(url)
        if item.content_kind.link_only:
            if summary is not None or summary_omitted:
                raise ValueError("Partial news and job alerts cannot have an AI summary")
        elif summary_omitted:
            if summary is not None:
                raise ValueError("An omitted summary must be null")
        elif summary is None or not summary.strip():
            raise ValueError("Full articles, abstract previews and jobs require a summary")
        self._transition("""
            UPDATE articles SET status = 'ready', summary = ?, summary_omitted = ?,
                reevaluation_priority = 0
            WHERE url = ? AND status = 'pending'
        """, (summary, int(summary_omitted), url), url, ArticleStatus.PENDING)

    def ready(self, *, now: datetime | None = None, jobs: bool = False,
              limit: int | None = None) -> list[Article]:
        return self._select(f"""
            SELECT * FROM articles WHERE status = 'ready' AND {_QUEUE_FILTER}
                AND (next_delivery_attempt IS NULL OR next_delivery_attempt <= :now)
            ORDER BY rowid
        """, {"now": _now(now), "jobs": jobs}, limit)

    def defer_delivery(self, url: str, *, until: datetime) -> None:
        """Keep the summary queued after a failed send; do not mark it posted."""
        self._transition("""
            UPDATE articles SET next_delivery_attempt = ?
            WHERE url = ? AND status = 'ready'
        """, (_timestamp(until), url), url, ArticleStatus.READY)

    def pause_delivery(self, channel_id: str, *, until: datetime) -> None:
        """Persist a channel-wide break, including for newly queued articles."""
        with self._connection:
            self._connection.execute("""
                INSERT INTO delivery_cooldowns VALUES (?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    next_attempt = max(next_attempt, excluded.next_attempt)
            """, (channel_id, _timestamp(until)))

    def delivery_paused_until(self, channel_id: str, *, now: datetime | None = None) -> datetime | None:
        row = self._connection.execute(
            "SELECT next_attempt FROM delivery_cooldowns WHERE channel_id = ? AND next_attempt > ?",
            (channel_id, _now(now)),
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def mark_posted(self, url: str, *, at: datetime | None = None,
                    channel_id: str | None = None, message_id: str | None = None) -> None:
        """Commit the confirmed receipt and queue transition together."""
        if (channel_id is None) != (message_id is None):
            raise ValueError("Both channel and message ID are required")
        with self._connection:
            changed = self._connection.execute("""
                UPDATE articles SET status = 'posted', posted_at = ?, next_delivery_attempt = NULL
                WHERE url = ? AND status = 'ready'
            """, (_now(at), url))
            if changed.rowcount != 1:
                if self.get(url) is None:
                    raise KeyError(url)
                raise ValueError("Article must be ready for this operation")
            if message_id is not None:
                self._connection.execute("""
                    INSERT INTO discord_messages(url, channel_id, message_id) VALUES (?, ?, ?)
                """, (url, channel_id, message_id))

    def feedback_due(self, channel_id: str, *, since: datetime, limit: int) -> list[str]:
        rows = self._connection.execute("""
            SELECT message_id FROM discord_messages JOIN articles USING(url)
            WHERE channel_id = ? AND deleted = 0 AND posted_at >= ?
            ORDER BY checked_at, posted_at DESC LIMIT ?
        """, (channel_id, _timestamp(since), limit))
        return [row[0] for row in rows]

    def update_feedback(self, message_id: str, up: int, down: int, *, deleted: bool = False) -> None:
        with self._connection:
            self._connection.execute("""
                UPDATE discord_messages SET upvotes = ?, downvotes = ?, checked_at = ?, deleted = ?
                WHERE message_id = ?
            """, (up, down, _now(None), deleted, message_id))

    def feedback(self, *, jobs: bool) -> list[tuple[str, int, int]]:
        rows = self._connection.execute("""
            SELECT title, upvotes, downvotes FROM discord_messages JOIN articles USING(url)
            WHERE (content_kind IN ('job_posting', 'job_alert')) = ?
                AND deleted = 0 AND upvotes != downvotes
            ORDER BY posted_at DESC LIMIT 200
        """, (jobs,))
        return [(row[0], row[1], row[2]) for row in rows]

    def _select(self, sql: str, parameters: dict, limit: int | None) -> list[Article]:
        if limit is not None:
            if limit < 1:
                raise ValueError("Queue limit must be positive")
            sql += " LIMIT :limit"
            parameters["limit"] = limit
        return [_article(row) for row in self._connection.execute(sql, parameters)]

    def _transition(self, sql: str, parameters: tuple, url: str,
                    expected: ArticleStatus) -> None:
        with self._connection:
            cursor = self._connection.execute(sql, parameters)
            if cursor.rowcount != 1:
                if self.get(url) is None:
                    raise KeyError(url)
                raise ValueError(f"Article must be {expected.value} for this operation")
