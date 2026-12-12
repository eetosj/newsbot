import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from newsbot.articles import Article, ArticleStatus, ContentKind
from newsbot.collection import MAX_SOURCE_BYTES, Collector, FetchResult
from newsbot.config import CollectionConfig, FeedSource, load_config
from newsbot.delivery import Delivery, DiscordSettings, SendReceipt, format_message
from newsbot.evaluation import Evaluator
from newsbot.ollama import (
    EvaluationDecision, ModelError, VerificationDecision, build_messages, response_schema,
)
from newsbot.storage import ArticleStore

NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
CONFIG = CollectionConfig((), {"news": []}, job_keywords={"junior": ["trainee"], "technology": ["ICT"]},
                          job_title_groups=("junior",))
FI = {"location": "Espoo", "address": {"postalAddress": {"addressCountry": "Finland"}}}
UK = {"location": "London", "address": {"postalAddress": {"addressCountry": "UK"}}}
ASHBY = dict(UK, title="Junior ICT analyst", jobUrl="https://jobs.example.com/1?utm_source=a",
             publishedAt=NOW.isoformat(), descriptionHtml="<p>Technical support</p>",
             isListed=True, secondaryLocations=[FI])
GREENHOUSE = dict(title="Junior developer", absolute_url="https://jobs.example.com/2",
                  location={"name": "Lisbon, Portugal; Helsinki, Uusimaa, Finland"},
                  first_published=NOW.isoformat(), content="&lt;p&gt;ICT services&lt;/p&gt;")


class JobBoardTests(unittest.TestCase):
    def setUp(self):
        self.store = ArticleStore(":memory:")
        self.addCleanup(self.store.close)

    def collect(self, board, rows, limit=None):
        source = FeedSource("Employer", "https://example.org/jobs", kind="job",
                            format=board, country="Finland")
        response = FetchResult(json.dumps({"jobs": rows}).encode(), source.url, "application/json")
        fetch = Mock(return_value=response)
        config = replace(CONFIG, sources=(source,))
        result = Collector(config, self.store, fetch=fetch).collect(jobs=True, now=NOW, limit_per_source=limit)
        fetch.assert_called_once_with(source.url)
        return result

    def test_ashby_listed_secondary_location_and_duplicates(self):
        rows = [ASHBY | {"isListed": False}, ASHBY | {"secondaryLocations": []}, ASHBY, ASHBY]
        result = self.collect("ashby", rows)
        self.assertEqual((result.stored, result.duplicates), (1, 1))
        saved, = self.store.pending(jobs=True, now=NOW)
        self.assertEqual(saved.content, "Espoo, Finland\nTechnical support")
        self.assertEqual(saved.url, "https://jobs.example.com/1")

    def test_greenhouse_first_publication_not_update_and_deadline(self):
        expired = GREENHOUSE | {"application_deadline": NOW.isoformat()}
        undated = GREENHOUSE | {"first_published": None, "updated_at": NOW.isoformat()}
        future = GREENHOUSE | {"first_published": (NOW + timedelta(days=1)).isoformat()}
        old = GREENHOUSE | {"first_published": (NOW - timedelta(days=45)).isoformat()}
        deadline = NOW + timedelta(hours=5)
        valid = GREENHOUSE | {"application_deadline": deadline.isoformat()}
        result = self.collect("greenhouse", [expired, undated, future, old, valid])
        self.assertEqual((result.stored, result.date_excluded), (1, 4))
        saved, = self.store.pending(jobs=True, now=NOW)
        self.assertEqual(saved.content, "Helsinki, Uusimaa, Finland\nICT services")
        self.assertEqual(saved.application_deadline, deadline)
        self.assertEqual(self.store.pending(jobs=True, now=deadline), [])

    def test_title_only_requirement_prevents_senior_mentoring_juniors(self):
        row = ASHBY | {"title": "Senior ICT specialist", "descriptionHtml": "Mentor a junior."}
        self.assertEqual(self.collect("ashby", [row]).unmatched, 1)

    def test_title_match_prompt_uses_specific_alternatives_and_preserves_groups(self):
        self.collect("ashby", [ASHBY])
        item, = self.store.pending(jobs=True, now=NOW)
        groups = {"junior": ["entry-level"], "technology": ["data scientist", "network engineer"]}
        role = replace(item, title="Data Scientist (Entry-Level)")
        prompt = build_messages(role, groups)[0]["content"]
        self.assertIn('"technology": ["data scientist"]', prompt)
        self.assertIn('"junior": ["entry-level"]', prompt)
        self.assertNotIn("network engineer", prompt)
        partial = replace(item, title="Entry-Level Associate")
        self.assertIn("network engineer", build_messages(partial, groups)[0]["content"])
        ambiguous = replace(item, title="Junior procurement assistant, IT department")
        groups["technology"].append("IT")
        self.assertIn("network engineer", build_messages(ambiguous, groups)[0]["content"])

    def test_malformed_board_does_not_block_independent_sources(self):
        one, two = [FeedSource(f"Company {i}", f"https://example.org/{i}", kind="job",
                               format="greenhouse", country="Finland") for i in [1, 2]]
        rows = [None, GREENHOUSE | {"location": "other"}, GREENHOUSE]
        fetch = Mock(side_effect=[FetchResult(b'{"error":"unavailable"}', one.url, "application/json"),
                                  FetchResult(json.dumps({"jobs": rows}).encode(), two.url, "application/json")])
        with self.assertLogs("newsbot.collection", level="WARNING"):
            result = Collector(replace(CONFIG, sources=(one, two)), self.store, fetch=fetch).collect(
                now=NOW, jobs=True, limit_per_source=1)
        self.assertEqual((result.source_errors, result.stored), (1, 1))

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            FeedSource("News", "https://example.org", format="ashby")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            base = {"sources": [], "keywords": CONFIG.keywords, "job_keywords": CONFIG.job_keywords}
            source = {"name": "Export", "kind": "job", "format": "listings", "file": "local.json"}
            for invalid in [{"job_title_groups": ["missing"]}, {"sources": [source | {"file": False}]},
                            {"sources": [source | {"file": " "}]}, {"sources": [source | {"kind": "news"}]},
                            {"sources": [source | {"url": "https://example.org"}]},
                            {"sources": [source | {"format": "feed"}]}]:
                path.write_text(json.dumps(base | invalid))
                with self.assertRaises(ValueError):
                    load_config(path)
            path.write_text(json.dumps(base | {"sources": [source]}))
            self.assertEqual(load_config(path).sources[0].file, path.parent / "local.json")


class ListingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "job-listings.json"
        self.store = ArticleStore(":memory:")
        self.addCleanup(self.store.close)
        self.source = FeedSource("Export", file=self.path, kind="job", format="listings", country="Finland")
        self.config = replace(CONFIG, sources=(self.source,))
        self.fetch = Mock()
        self.collector = Collector(self.config, self.store, fetch=self.fetch)
        self.li = {"url": "https://fi.linkedin.com/jobs/view/analyst-123?trk=private",
                   "title": "Junior analyst", "company": "Example", "city": "Espoo", "country": "Finland",
                   "description": "Work in <b>ICT</b> services.", "published": "2026-12-11"}
        self.duuni = self.li | {"url": "https://duunitori.fi/tyopaikat/tyo/ict-555/?token=private#apply",
                                 "published": "2026-12-12T10:00:00+02:00", "title": "ICT trainee"}

    def collect(self, rows, limit=None):
        self.path.write_text(json.dumps({"jobs": rows}))
        return self.collector.collect(jobs=True, now=NOW, limit_per_source=limit)

    def test_collection_to_verified_jobs_channel_only(self):
        self.path.write_text(json.dumps({"jobs": [self.li, self.duuni]}))
        self.assertEqual(self.collector.collect(now=NOW).stored, 0)
        result = self.collector.collect(jobs=True, now=NOW)
        self.assertEqual((result.jobs, result.stored), (2, 2))
        self.assertEqual(self.collector.collect(now=NOW, jobs=True).duplicates, 2)
        self.fetch.assert_not_called()
        model = Mock()
        model.evaluate.return_value = EvaluationDecision(False, "Relevant", "An ICT role in Espoo.")
        model.verify.return_value = VerificationDecision(True, ())
        result = Evaluator(self.config, self.store, client=model).evaluate_pending(jobs=True, now=NOW)
        self.assertEqual((result.accepted, result.verification_checks), (2, 2))
        self.assertEqual(self.store.ready(now=NOW), [])
        ready = self.store.ready(jobs=True, now=NOW)
        self.assertEqual([item.url for item in ready], [
            "https://www.linkedin.com/jobs/view/123", "https://duunitori.fi/tyopaikat/tyo/ict-555"])
        self.assertEqual(ready[0].published_at, NOW - timedelta(hours=36))
        self.assertEqual(ready[1].published_at, NOW - timedelta(hours=4))
        for item, provider in zip(ready, ("LinkedIn", "Duunitori")):
            self.assertEqual(item.content_kind, ContentKind.JOB_POSTING)
            self.assertIn(f"Job listing · {provider} · Example", format_message(item))
            self.assertIn("An ICT role in Espoo.", format_message(item))
            self.assertNotIn("private", format_message(item))
            self.assertEqual(item.content, "Espoo, Finland\nWork in ICT services.")
        client = Mock()
        client.send.side_effect = [SendReceipt("998"), SendReceipt("999")]
        sender = Delivery(DiscordSettings("token", "20", jobs=True), self.store, client=client,
                          clock=lambda: NOW)
        self.assertEqual(sender.deliver_ready().posted, 2)
        self.assertEqual(sender.deliver_ready().posted, 0)
        self.assertTrue(all(self.store.get(row.url).status == ArticleStatus.POSTED for row in ready))

    def test_remote_feed_only_fetches_configured_export(self):
        source = replace(self.source, file=None, url="https://example.org/export.json")
        body = json.dumps({"jobs": [self.li, self.li | {"url": "https://www.linkedin.com/jobs/view/123"},
                                   self.duuni]}).encode()
        self.fetch.return_value = FetchResult(body, source.url, "application/json")
        collector = Collector(replace(CONFIG, sources=(source,)), self.store, fetch=self.fetch)
        result = collector.collect(jobs=True, now=NOW, limit_per_source=2)
        self.fetch.assert_called_once_with(source.url)
        self.assertEqual((result.stored, result.duplicates), (1, 1))

    def test_invalid_urls_and_incomplete_listings_are_skipped(self):
        urls = ["https://linkedin.com.example.com/jobs/view/14", "http://linkedin.com/jobs/view/14",
                "https://user@linkedin.com/jobs/view/14", "https://linkedin.com/unsubscribe",
                "https://duunitori.fi/search", "https://duunitori.fi:43/tyopaikat/tyo/test", "https://[bad"]
        rows = [self.li | {"url": url} for url in urls]
        rows.extend(self.li | {key: None} for key in ["title", "company", "country", "description"])
        rows.extend([None, {}, self.li | {"application_deadline": "2026-12-12"}])
        result = self.collect(rows + [self.duuni])
        self.assertEqual((result.discovered, result.stored), (1, 1))

    def test_age_country_title_and_deadline_filters(self):
        expired = self.li | {"application_deadline": NOW.isoformat()}
        old = self.li | {"published": "2026-10-10"}
        future = self.li | {"published": "2026-12-13"}
        undated = self.li | {"published": None}
        foreign = self.li | {"country": "Sweden"}
        senior = self.li | {"title": "Senior ICT analyst", "description": "Train junior analysts"}
        deadline = NOW + timedelta(hours=2)
        valid = self.duuni | {"application_deadline": deadline.isoformat()}
        result = self.collect([expired, old, future, undated, foreign, senior, valid])
        self.assertEqual((result.date_excluded, result.unmatched, result.stored), (4, 1, 1))
        saved, = self.store.pending(jobs=True, now=NOW)
        self.assertEqual(saved.application_deadline, deadline)
        self.assertEqual(self.store.pending(jobs=True, now=deadline), [])

    def test_missing_optional_file_and_broken_export(self):
        self.assertEqual(self.collector.collect(jobs=True, now=NOW).source_errors, 0)
        self.path.write_text("invalid json")
        with self.assertLogs("newsbot.collection", level="WARNING"):
            self.assertEqual(self.collector.collect(jobs=True, now=NOW).source_errors, 1)
        self.fetch.assert_not_called()

    def test_oversized_file_does_not_block_independent_boards(self):
        self.path.write_bytes(b" " * (MAX_SOURCE_BYTES + 1))
        board = FeedSource("Employer", "https://example.org", kind="job", format="ashby")
        config = replace(self.config, sources=(self.source, board))
        body = json.dumps({"jobs": [ASHBY]}).encode()
        self.fetch.return_value = FetchResult(body, board.url, "application/json")
        with self.assertLogs("newsbot.collection", level="WARNING"):
            result = Collector(config, self.store, fetch=self.fetch).collect(jobs=True, now=NOW)
        self.assertEqual((result.source_errors, result.stored), (1, 1))
        self.fetch.assert_called_once_with(board.url)

    def test_empty_html_cannot_be_used_as_summary_evidence(self):
        with self.assertLogs("newsbot.collection", level="WARNING"):
            result = self.collect([self.duuni | {"description": "<p></p><script>ICT</script>"}])
        self.assertEqual(result.stored, 0)

    def test_legacy_title_only_rows_cannot_gain_ai_summaries(self):
        kind = ContentKind.JOB_ALERT
        item = Article(self.duuni["url"], "Junior ICT", "Duunitori", content_kind=kind)
        self.store.add(item)
        with self.assertRaises(ValueError):
            self.store.mark_ready(item.url, "Unsupported summary")
        self.assertEqual(response_schema(kind)["properties"]["summary"]["type"], "null")
        with self.assertRaises(ModelError):
            EvaluationDecision.parse('{"rejected":false,"reason":"yes","summary":"unsupported"}', kind)
