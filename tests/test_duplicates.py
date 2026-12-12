import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from newsbot.articles import Article, ContentKind
from newsbot.delivery import DeliveryResult, eligible_items
from newsbot.duplicates import same_vacancy
from newsbot.storage import ArticleStore

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
ONE = Article("https://example.org/a", "Web Developer Trainee", "LinkedIn · Test Co",
              "Tampere, Finland\nWrite code", NOW, content_kind=ContentKind.JOB_POSTING)
TWO = replace(ONE, url="https://example.org/b", title="WEB-developer trainee (Tampere)",
              source="Duunitori · Test Co Oy", content="Tampere, Finland\nDevelop new web features")


class DuplicateTests(unittest.TestCase):
    def test_company_title_location_and_time_are_all_required(self):
        self.assertTrue(same_vacancy(ONE, TWO))
        self.assertTrue(same_vacancy(ONE, replace(TWO, source="Test Co Oyj")))
        for other in [replace(TWO, source="Duunitori · Other"),
                      replace(TWO, content="Turku, Finland\nDifferent site"),
                      replace(TWO, title="Junior web developer"),
                      replace(TWO, published_at=NOW - timedelta(days=31)),
                      replace(TWO, content="Unknown city")]:
            self.assertFalse(same_vacancy(ONE, other))
        self.assertFalse(same_vacancy(replace(ONE, title="C++ developer"),
                                      replace(TWO, title="C# developer")))

    def test_unstructured_location_needs_strong_text_overlap(self):
        body = " ".join(f"term{i}" for i in range(40))
        self.assertTrue(same_vacancy(replace(ONE, content=body),
                                     replace(TWO, title=ONE.title, content=body + " more")))

    def test_existing_queue_collapses_before_limit_and_posted_jobs_stay_hidden(self):
        with ArticleStore(":memory:") as store:
            other = replace(TWO, url="other", title="Kernel intern")
            for item in (ONE, TWO, other):
                store.add(item)
                store.mark_ready(item.url, "Summary")
            for _ in range(2):
                result = DeliveryResult()
                visible = eligible_items(store, None, result, jobs=True, now=NOW, limit=2)
                self.assertEqual([a.url for a in visible], [ONE.url, other.url])
                self.assertEqual(result.cross_postings, 1)
            store.mark_posted(ONE.url, at=NOW)
            visible = eligible_items(store, None, DeliveryResult(), jobs=True, now=NOW, limit=1)
            self.assertEqual([a.url for a in visible], [other.url])
