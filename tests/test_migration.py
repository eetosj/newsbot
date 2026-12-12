import sqlite3
from contextlib import closing
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from newsbot.articles import Article, ArticleStatus, ContentKind
from newsbot.storage import ArticleStore


class MigrationTests(unittest.TestCase):
    def test_v4_job_deadline_survives_upgrade_and_alerts_use_job_queue(self):
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        deadline = datetime(2026, 12, 15, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v4.sqlite3"
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.executescript("""
                    PRAGMA user_version=4;
                    CREATE TABLE articles (
                        url TEXT PRIMARY KEY, title TEXT, source TEXT, content TEXT,
                        published_at TEXT, summary TEXT, status TEXT, posted_at TEXT,
                        cooldown_until TEXT, next_delivery_attempt TEXT,
                        reevaluation_priority INTEGER, content_kind TEXT,
                        summary_omitted INTEGER, application_deadline TEXT);
                    INSERT INTO articles VALUES ('job','Junior','Example','Body',NULL,
                        'Summary','ready',NULL,NULL,NULL,0,'job_posting',0,
                        '2026-12-15T00:00:00.000000+00:00');
                """)
            with ArticleStore(path) as store:
                self.assertEqual(store.ready(jobs=True, now=now)[0].application_deadline, deadline)
                self.assertEqual(store.ready(jobs=True, now=deadline), [])
                item = Article("alert", "Trainee", "LinkedIn", content_kind=ContentKind.JOB_ALERT)
                store.add(item)
                store.mark_ready(item.url)
            with ArticleStore(path) as store:
                self.assertEqual(store.ready(now=now), [])
                self.assertEqual([row.url for row in store.ready(jobs=True, now=now)], ["job", "alert"])

    def test_v3_migration_preserves_omissions_and_channel_pauses_and_allows_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v3.sqlite3"
            deadline = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
            now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.executescript("""
                    PRAGMA user_version=3;
                    CREATE TABLE articles (
                        url TEXT PRIMARY KEY, title TEXT, source TEXT, content TEXT,
                        published_at TEXT, summary TEXT, status TEXT, posted_at TEXT,
                        cooldown_until TEXT, next_delivery_attempt TEXT,
                        reevaluation_priority INTEGER, content_kind TEXT
                          CHECK(content_kind IN ('full_article','partial_article','research_abstract')),
                        summary_omitted INTEGER);
                    INSERT INTO articles VALUES ('old','News','Example','Body',NULL,NULL,'ready',
                        NULL,NULL,NULL,0,'full_article',1);
                    CREATE TABLE delivery_cooldowns (channel_id TEXT PRIMARY KEY, next_attempt TEXT);
                """)
                connection.execute("INSERT INTO delivery_cooldowns VALUES ('123', ?)",
                                   (deadline.isoformat(timespec="microseconds"),))
            job = Article("new", "Junior developer", "Example", content_kind=ContentKind.JOB_POSTING,
                          application_deadline=deadline)
            with ArticleStore(path) as store:
                store.add(job)
            with ArticleStore(path) as store:
                self.assertEqual(store.pending(now=now, jobs=True), [job])
                self.assertTrue(store.ready(now=now)[0].summary_omitted)
                self.assertEqual(store.delivery_paused_until("123", now=now), deadline)

    def test_v2_migration_preserves_content_kinds_and_all_rows(self):
        v2_kinds = (ContentKind.FULL_ARTICLE, ContentKind.PARTIAL_ARTICLE, ContentKind.RESEARCH_ABSTRACT)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v2.sqlite3"
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.execute('''CREATE TABLE articles (
                    url TEXT PRIMARY KEY, title TEXT, source TEXT, content TEXT,
                    published_at TEXT, summary TEXT, status TEXT, posted_at TEXT,
                    cooldown_until TEXT, next_delivery_attempt TEXT,
                    reevaluation_priority INTEGER, content_kind TEXT)''')
                connection.execute("PRAGMA user_version=2")
                for kind in v2_kinds:
                    connection.execute("INSERT INTO articles VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (f"https://example.com/{kind.value}", "Title", "Source", "Body",
                         None, None if kind == ContentKind.PARTIAL_ARTICLE else "Saved summary",
                         "ready", None, None, None, 0, kind.value))
            for _ in range(2):
                with ArticleStore(path) as store:
                    self.assertEqual(len(store.ready()), 3)
                    for kind in v2_kinds:
                        saved = store.get(f"https://example.com/{kind.value}")
                        self.assertEqual(saved.content_kind, kind)
                        self.assertFalse(saved.summary_omitted)
                        self.assertEqual(saved.content, "Body")
                        self.assertEqual(saved.summary,
                                         None if kind == ContentKind.PARTIAL_ARTICLE else "Saved summary")
            with closing(sqlite3.connect(path)) as connection, connection:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)

    def test_original_records_keep_all_state_and_migration_is_repeatable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            timestamp = "2026-10-09T12:00:00.000000+00:00"
            with closing(sqlite3.connect(path)) as connection, connection:
                # Original schema, before content kinds were introduced.
                connection.execute('''CREATE TABLE articles (
                    url TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL,
                    source TEXT NOT NULL, content TEXT NOT NULL, published_at TEXT,
                    summary TEXT, status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'cooldown', 'ready', 'posted')),
                    posted_at TEXT, cooldown_until TEXT, next_delivery_attempt TEXT,
                    reevaluation_priority INTEGER NOT NULL DEFAULT 0
                    CHECK (reevaluation_priority IN (0,1)),
                    CHECK ((status = 'posted') = (posted_at IS NOT NULL)),
                    CHECK ((status = 'cooldown') = (cooldown_until IS NOT NULL)),
                    CHECK (status NOT IN ('ready', 'posted') OR
                           (summary IS NOT NULL AND length(trim(summary)) > 0)),
                    CHECK (next_delivery_attempt IS NULL OR status = 'ready'))''')
                connection.execute("CREATE INDEX articles_status ON articles(status)")
                for status in ("pending", "cooldown", "ready", "posted"):
                    connection.execute("INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (f"https://example.com/{status}", status, "Example", "Saved body", timestamp,
                         "Saved summary" if status in {"ready", "posted"} else None, status,
                         timestamp if status == "posted" else None,
                         "2099-01-01T00:00:00.000000+00:00" if status == "cooldown" else None,
                         timestamp if status == "ready" else None, int(status == "pending")))
            for _ in range(2):
                with ArticleStore(path) as store:
                    for status in ("pending", "cooldown", "ready", "posted"):
                        saved = store.get(f"https://example.com/{status}")
                        self.assertEqual(saved.status, ArticleStatus(status))
                        self.assertEqual(saved.content, "Saved body")
                        self.assertEqual(saved.content_kind, ContentKind.FULL_ARTICLE)
                        self.assertEqual(saved.published_at,
                                         datetime(2026, 10, 9, 12, tzinfo=timezone.utc))
                    self.assertTrue(store.get("https://example.com/pending").reevaluation_priority)
                    self.assertIsNotNone(store.get("https://example.com/cooldown").cooldown_until)
                    self.assertEqual(store.get("https://example.com/ready").summary, "Saved summary")
                    self.assertIsNotNone(store.get("https://example.com/ready").next_delivery_attempt)
                    self.assertIsNotNone(store.get("https://example.com/posted").posted_at)
            with closing(sqlite3.connect(path)) as connection, connection:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)


if __name__ == "__main__":
    unittest.main()
