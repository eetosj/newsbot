import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock

from newsbot.articles import Article, ContentKind
from newsbot.config import CollectionConfig, JobRankingConfig
from newsbot.delivery import Delivery, DeliveryResult, DiscordSettings, SendReceipt, eligible_items, format_message
from newsbot.ranking import rank, score_job
from newsbot.storage import ArticleStore


NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
JOB = Article("https://example.org/a", "Firmware trainee", "Company",
              "Oulu, Finland\nWe write Rust for Linux.", published_at=NOW, content_kind=ContentKind.JOB_POSTING)
RULES = JobRankingConfig(technical_roles=("firmware",), technologies=("Rust", "C++"), locations=("Oulu",))


class RankingTests(unittest.TestCase):
    def test_role_stack_location_and_experience_are_independent(self):
        target = replace(JOB, summary="Write Rust and C++.")
        self.assertEqual(score_job(target, RULES).total, 100)
        self.assertEqual(score_job(replace(target, title="Intern"), RULES).technical, 15)
        self.assertEqual(score_job(replace(target, content="Turku, Finland\nRole"), RULES).location, 0)
        self.assertGreater(score_job(target, RULES).stack, score_job(JOB, RULES).stack)
        for text, value in [("Company has 35 years of operation.", 25), ("2–4 years of experience", 25),
                            ("4+ years of software engineering experience", 5),
                            ("Vähintään 3 vuoden työkokemusta", 15)]:
            with self.subTest(text=text):
                self.assertEqual(score_job(replace(JOB, content=text), RULES).experience, value)

    def test_feedback_reorders_ties_without_changing_eligibility(self):
        second = replace(JOB, title="Firmware kernel intern", url="second")
        self.assertEqual(rank([JOB, second], [], RULES)[0].url, JOB.url)
        ranked = rank([JOB, second], [("Kernel specialist", 2, 0)], RULES)
        self.assertEqual(ranked[0].url, second.url)
        self.assertIn("Job match", format_message(ranked[0]))
        self.assertEqual(len(ranked), 2)

    def test_delivery_matches_preview_and_ranks_before_limit(self):
        with ArticleStore(":memory:") as store:
            low = replace(JOB, url="other", title="Intern", content="Turku, Finland\nRole")
            for item in (low, JOB):
                store.add(item)
                store.mark_ready(item.url, "Write Rust and C++.")
            config = CollectionConfig((), {}, job_ranking=RULES)
            preview, = eligible_items(store, config, DeliveryResult(), jobs=True, now=NOW, limit=1)
            self.assertEqual(preview.url, JOB.url)
            client = Mock()
            client.send.return_value = SendReceipt("999")
            result = Delivery(DiscordSettings("token", "45", jobs=True), store, client=client,
                              config=config, clock=lambda: NOW).deliver_ready(limit=1)
            self.assertEqual(result.posted, 1)
            client.send.assert_called_once_with(preview)

    def test_invalid_ranking_preferences(self):
        for invalid in [{"locations": "Finland"}, {"technologies": [""]}, {"max_experience_years": -1}]:
            with self.assertRaises(ValueError):
                JobRankingConfig(**invalid)
