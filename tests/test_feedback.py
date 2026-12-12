import json
import sqlite3
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

from newsbot.articles import Article, ArticleStatus
from newsbot.config import load_config
from newsbot.delivery import DiscordClient, DiscordSettings, RateLimited
from newsbot.evaluation import Evaluator
from newsbot.feedback import counts, refresh
from newsbot.ollama import OllamaClient
from newsbot.preferences import preference
from newsbot.storage import ArticleStore

SETTINGS = DiscordSettings("secret", "10")
ITEM = Article("https://example.org/1", "New AI language models", "Example", "AI language model research",
               published_at=datetime.now(timezone.utc))


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.store = ArticleStore(":memory:")
        self.addCleanup(self.store.close)
        self.store.add(ITEM)
        self.store.mark_ready(ITEM.url, "Summary")
        self.store.mark_posted(ITEM.url, channel_id="10", message_id="88")

    def test_receipt_collision_rolls_back_posted_state(self):
        self.store.add(replace(ITEM, url="another"))
        self.store.mark_ready("another", "Summary")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.mark_posted("another", channel_id="10", message_id="88")
        self.assertEqual(self.store.get("another").status, ArticleStatus.READY)

    def test_aggregate_totals_change_without_duplicate_votes_and_are_scoped(self):
        votes = [{"emoji": {"name": name}, "count": n} for name, n in
                 [("👍", 2), ("👍🏽", 1), ("👎", 1), ("🔥", 80)]]
        self.assertEqual(counts(votes), (3, 1))
        with patch.object(DiscordClient, "reactions", side_effect=[(votes, 0), (votes, 0), ([], 0)]) as read:
            self.assertEqual(refresh(self.store, DiscordSettings("secret", "11", jobs=True)), 0)
            for _ in range(2):
                self.assertEqual(refresh(self.store, SETTINGS), 1)
                self.assertEqual(self.store.feedback(jobs=False), [(ITEM.title, 3, 1)])
                self.assertEqual(self.store.feedback(jobs=True), [])
            refresh(self.store, SETTINGS)
            self.assertEqual(self.store.feedback(jobs=False), [])
            self.assertEqual(read.call_count, 3)

    def test_deleted_messages_stop_polling(self):
        with patch.object(DiscordClient, "reactions", return_value=(None, 0)):
            self.assertEqual(refresh(self.store, SETTINGS), 1)
            self.assertEqual(refresh(self.store, SETTINGS), 0)

    def test_feedback_rate_limit_persists(self):
        with patch.object(DiscordClient, "reactions", side_effect=RateLimited("Wait", retry_after=60)):
            self.assertEqual(refresh(self.store, SETTINGS), 0)
            self.assertIsNotNone(self.store.delivery_paused_until("10"))

    def test_related_feedback_reaches_model_as_untrusted_data(self):
        self.store.update_feedback("88", 0, 3)
        new = replace(ITEM, url="next", title="AI models improve translation")
        self.store.add(new)
        self.assertLess(preference(new, self.store.feedback(jobs=False)).signal, 0)
        self.assertEqual(preference(replace(new, title="Quantum physics"), self.store.feedback(jobs=False)).signal, 0)
        rejected = json.dumps({"rejected": True, "reason": "Weak match.", "summary": None})
        with patch.object(OllamaClient, "_chat", return_value=rejected) as chat:
            result = Evaluator(load_config("config.example.json"), self.store).evaluate_pending()
        self.assertEqual(result.rejected, 1)
        system, data = chat.call_args.args[1]
        self.assertNotIn(ITEM.title, system["content"])
        self.assertEqual(json.loads(data["content"])["channel_feedback"], [["disliked", ITEM.title]])
        self.assertEqual(self.store.ready(), [])
