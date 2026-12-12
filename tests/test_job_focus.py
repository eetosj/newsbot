"""Regression cases for junior software work versus physical maintenance."""

import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from newsbot.articles import Article, ArticleStatus, ContentKind
from newsbot.collection import Collector, FetchResult
from newsbot.config import FeedSource, load_config
from newsbot.evaluation import Evaluator
from newsbot.keywords import excluded_title
from newsbot.ollama import ModelError, OllamaClient, build_messages
from newsbot.storage import ArticleStore

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
CONFIG = load_config(Path(__file__).resolve().parents[1] / "config.example.json")
SOURCE = FeedSource("Example", "https://example.org/jobs", kind="job")
JOB = Article("https://example.org/1", "Junior firmware engineer", SOURCE.name,
              "Write device drivers for Linux. Debug the code on prototype boards.",
              published_at=NOW, content_kind=ContentKind.JOB_POSTING)

# Deliberately similar vocabulary, different responsibilities. All should get
# through keyword collection, leaving the decision to the classification model.
CASES = (
    (True, JOB.title, JOB.content),
    (True, "Harjoittelija, sulautetut järjestelmät",
     "Kehität antureiden laiteohjelmistoa C++:lla ja testaat koodia oikeilla laitteilla."),
    (True, "Junior data center automation engineer",
     "Write Python services that automate GPU cluster provisioning. Work with the hardware team."),
    (True, "QA trainee",
     "Run manual regression tests on our web application and reproduce software bugs."),
    (False, "Junior infrastructure specialist",
     "Our cloud runs AI software. You install server racks, replace failed drives and connect cables. "
     "Occasionally run a Python script to check inventory."),
    (False, "Harjoittelija, IT-palvelut",
     "Tehtäviisi kuuluu tietokoneiden asennus, rikkinäisten osien vaihto ja laitteiden huolto. "
     "Yhtiö kehittää myös ohjelmistoja."),
)


def collect(store, rows):
    items = "".join(
        f"<item><title>{title}</title><link>https://example.org/{i}</link>"
        f"<description>{body}</description><pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate></item>"
        for i, (title, body) in enumerate(rows)
    )
    body = f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()
    fetch = Mock(return_value=FetchResult(body, SOURCE.url, "application/rss+xml"))
    return Collector(replace(CONFIG, sources=(SOURCE,)), store, fetch=fetch).collect(jobs=True, now=NOW)


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.store = ArticleStore(":memory:")
        self.addCleanup(self.store.close)

    def test_title_rules_filter_physical_jobs_without_banning_hardware_or_employers(self):
        excluded = ["Junior Data Center Technician", "Junior DATA-CENTRE technician",
                    "Junior maintenance technician", "Harjoittelija, huoltoasentaja",
                    "Hardware maintenance intern", "Kunnossapidon harjoittelija"]
        allowed = [(title, content) for _, title, content in CASES]
        allowed.append(("Junior kernel engineer", "Develop drivers with a data center technician."))
        result = collect(self.store, [(title, "Hardware and cloud") for title in excluded] + allowed)
        self.assertEqual((result.title_excluded, result.stored), (len(excluded), len(allowed)))
        self.assertEqual([a.title for a in self.store.pending(jobs=True, now=NOW)], [t for t, _ in allowed])
        self.assertIsNone(excluded_title("Junior technical developer", ("tech",)))

    def test_config_uses_whole_phrases_and_rejects_malformed_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            base = {"sources": [], "keywords": CONFIG.keywords, "job_keywords": CONFIG.job_keywords}
            for invalid in [{"job_excluded_titles": "maintenance"}, {"job_excluded_titles": ["---"]},
                            {"job_excluded_titles": [False]}, {"job_focus": " "}, {"job_focus": []}]:
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    path.write_text(json.dumps(base | invalid))
                    load_config(path)
            path.write_text(json.dumps(base | {"job_excluded_titles": ["FIELD SERVICE"]}))
            config = load_config(path)
            self.assertEqual(excluded_title("Junior field‑service intern", config.job_excluded_titles),
                             "FIELD SERVICE")
            self.assertIsNone(config.job_focus)

    def test_previously_collected_exclusions_and_missing_descriptions_do_not_call_ollama(self):
        self.store.add(replace(JOB, title="Junior Data Center Technician", source="Verda"))
        self.store.add(replace(JOB, url="https://example.org/2", content=""))
        self.store.add(replace(JOB, url="https://example.org/3", content_kind=ContentKind.JOB_ALERT))
        self.store.reject(JOB.url, until=NOW)
        model = Mock()
        result = Evaluator(CONFIG, self.store, client=model).evaluate_pending(jobs=True, now=NOW)
        self.assertEqual((result.rejected, result.errors), (3, 0))
        self.assertEqual(self.store.get(JOB.url).status, ArticleStatus.COOLDOWN)
        self.assertEqual(self.store.ready(jobs=True, now=NOW), [])
        model.evaluate.assert_not_called()

    def test_job_acceptance_requires_a_real_quote_from_the_description(self):
        self.store.add(JOB)
        client = Evaluator(CONFIG, self.store).client
        value = {"rejected": False, "reason": "Writes drivers.", "summary": "Develop Linux drivers."}
        with patch.object(client, "_chat") as chat:
            for quote in [None, "Linux", JOB.title, "Write management reports.", 10]:
                chat.return_value = json.dumps(value | {"duty_quote": quote})
                with self.subTest(quote=quote), self.assertRaises(ModelError):
                    client.evaluate(JOB, CONFIG.job_keywords)
            chat.return_value = json.dumps(value | {"duty_quote": "Write device\n drivers for Linux"})
            decision = client.evaluate(JOB, CONFIG.job_keywords)
            self.assertFalse(decision.rejected)
            self.assertIn("duty_quote", chat.call_args.args[2]["required"])
            chat.return_value = json.dumps(value | {"duty_quote": None, "rejected": True, "summary": None})
            self.assertTrue(client.evaluate(JOB, CONFIG.job_keywords).rejected)

    def test_preference_and_evidence_are_scoped_to_job_postings(self):
        focus = CONFIG.job_focus
        self.assertTrue(focus)
        system, _ = build_messages(JOB, CONFIG.job_keywords, job_focus=focus)
        self.assertIn(focus, system["content"])
        self.assertIn("duty_quote", system["content"])
        news = replace(JOB, content_kind=ContentKind.FULL_ARTICLE)
        self.assertEqual(build_messages(news, CONFIG.keywords, job_focus=focus),
                         build_messages(news, CONFIG.keywords))
        self.assertNotIn("duty_quote", build_messages(JOB, CONFIG.job_keywords)[0]["content"])

    def test_invented_duty_never_reaches_summary_verification_or_the_outbox(self):
        self.store.add(JOB)
        fake = json.dumps({"duty_quote": "Develop the company's web app.", "rejected": False,
                           "reason": "A software job.", "summary": "Build a website."})
        with patch.object(OllamaClient, "_chat", return_value=fake) as chat, \
                self.assertLogs("newsbot.evaluation", level="WARNING"):
            result = Evaluator(CONFIG, self.store).evaluate_pending(jobs=True, now=NOW)
        self.assertEqual((result.errors, result.verification_checks), (1, 0))
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(self.store.pending(jobs=True, now=NOW), [JOB])
        self.assertEqual(self.store.ready(jobs=True, now=NOW), [])

    @unittest.skipUnless(os.environ.get("NEWSBOT_TEST_OLLAMA") == "1", "opt-in local model check")
    def test_local_model_distinguishes_software_from_physical_work(self):
        client = OllamaClient(CONFIG.ollama, job_focus=CONFIG.job_focus)
        for expected, title, body in CASES:
            with self.subTest(title=title):
                decision = client.evaluate(replace(JOB, title=title, content=body), CONFIG.job_keywords)
                self.assertEqual(not decision.rejected, expected, decision.reason)
