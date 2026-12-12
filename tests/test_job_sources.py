import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import Mock, patch

from newsbot.articles import ArticleStatus, ContentKind
from newsbot.collection import Collector, FetchResult
from newsbot.config import CollectionConfig, FeedSource, load_config
from newsbot.delivery import Delivery, DiscordSettings, SendReceipt, format_message
from newsbot.evaluation import Evaluator
from newsbot.job_alerts import parse_alert
from newsbot.ollama import EvaluationDecision, ModelError, build_messages, response_schema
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


def message(domain, body, html=True, date=NOW):
    mail = EmailMessage()
    mail["From"] = f"Alerts <jobs@{domain}>"
    if date:
        mail["Date"] = format_datetime(date)
    mail["Subject"] = "Private recipient information"
    mail.set_content(body, subtype="html" if html else "plain")
    return mail.as_bytes()


@patch.dict(os.environ, {}, clear=True)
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
            for invalid in [{"job_title_groups": ["missing"]}, {"job_alerts_dir": False}]:
                path.write_text(json.dumps(base | invalid))
                with self.assertRaises(ValueError):
                    load_config(path)
            path.write_text(json.dumps(base | {"job_alerts_dir": "local"}))
            self.assertEqual(load_config(path).job_alerts_dir, path.parent / "local")


@patch.dict(os.environ, {}, clear=True)
class AlertTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.store = ArticleStore(":memory:")
        self.addCleanup(self.store.close)
        self.config = replace(CONFIG, job_alerts_dir=self.folder)
        self.li = message("alerts.linkedin.com", """
            <a href="https://www.linkedin.com/comm/jobs/view/123?trk=private"><b>Junior</b> ICT engineer</a>
            <a href="https://fi.linkedin.com/jobs/view/engineer-123">View</a>
            <a href="https://www.linkedin.com/jobs/view/456">Senior ICT</a>""")
        self.duuni = message("duunitori.fi", "Junior ICT developer\n"
                             "https://duunitori.fi/tyopaikat/tyo/ict-555?token=private", html=False)

    def test_local_and_maildir_collection_to_confirmed_job_delivery(self):
        (self.folder / "alerts.eml").write_bytes(self.li)
        (self.folder / "new").mkdir()
        (self.folder / "new" / "123").write_bytes(self.duuni)
        fetch = Mock()
        collector = Collector(self.config, self.store, fetch=fetch)
        self.assertEqual(collector.collect(now=NOW).stored, 0)
        result = collector.collect(now=NOW, jobs=True)
        self.assertEqual((result.alerts, result.stored, result.unmatched), (2, 2, 1))
        self.assertEqual(collector.collect(now=NOW, jobs=True).duplicates, 2)
        fetch.assert_not_called()
        model = Mock()
        model.evaluate.return_value = EvaluationDecision(False, "Relevant", None)
        Evaluator(self.config, self.store, client=model).evaluate_pending(jobs=True, now=NOW)
        model.verify.assert_not_called()
        self.assertEqual(self.store.ready(now=NOW), [])
        ready = self.store.ready(jobs=True, now=NOW)
        self.assertEqual({item.url for item in ready}, {
            "https://www.linkedin.com/jobs/view/123", "https://duunitori.fi/tyopaikat/tyo/ict-555"})
        for item in ready:
            self.assertEqual(item.content_kind, ContentKind.JOB_ALERT)
            self.assertIn("Alert sent 2026-12-12 UTC", format_message(item))
            self.assertNotIn("private", format_message(item).lower())
            self.assertEqual(item.content, "")
        client = Mock()
        client.send.return_value = SendReceipt("999")
        sender = Delivery(DiscordSettings("token", "20", jobs=True), self.store, client=client,
                          clock=lambda: NOW)
        self.assertEqual(sender.deliver_ready().posted, 2)
        self.assertEqual(sender.deliver_ready().posted, 0)
        self.assertTrue(all(self.store.get(row.url).status == ArticleStatus.POSTED for row in ready))

    def test_alerts_cannot_gain_ai_summaries(self):
        item = parse_alert(self.duuni)[0]
        self.store.add(item)
        with self.assertRaises(ValueError):
            self.store.mark_ready(item.url, "Unsupported summary")
        kind = ContentKind.JOB_ALERT
        self.assertEqual(response_schema(kind)["properties"]["summary"]["type"], "null")
        with self.assertRaises(ModelError):
            EvaluationDecision.parse('{"rejected":false,"reason":"yes","summary":"unsupported"}', kind)

    def test_plain_alternative_with_direct_link_and_html_tracking_link(self):
        mail = EmailMessage()
        mail["From"] = "jobs@linkedin.com"
        mail["Date"] = format_datetime(NOW)
        mail.set_content("Junior ICT analyst\nhttps://fi.linkedin.com/jobs/view/analyst-123?trk=private")
        mail.add_alternative('<a href="https://tracking.example.org/redirect">Junior ICT analyst</a>',
                             subtype="html")
        item, = parse_alert(mail.as_bytes())
        self.assertEqual(item.url, "https://www.linkedin.com/jobs/view/123")
        self.assertEqual(item.title, "Junior ICT analyst")

    def test_reject_foreign_urls_mismatched_sender_and_private_data(self):
        for url in ["https://linkedin.com.example.com/jobs/view/14", "http://linkedin.com/jobs/view/14",
                    "https://user@linkedin.com/jobs/view/14", "https://linkedin.com/unsubscribe",
                    "https://duunitori.fi/tyopaikat/tyo/job-1", "https://[bad"]:
            self.assertEqual(parse_alert(message("linkedin.com", f'<a href="{url}">Junior ICT</a>')), [])
        link = '<a href="https://www.linkedin.com/jobs/view/432">Junior ICT</a>'
        self.assertEqual(parse_alert(message("notlinkedin.com", link)), [])
        self.assertEqual(parse_alert(message("linkedin.com", link, date=None)), [])

    def test_old_alerts_stay_out_of_queue(self):
        (self.folder / "old.eml").write_bytes(self.li)
        result = Collector(self.config, self.store).collect(jobs=True, now=NOW + timedelta(days=50))
        self.assertEqual((result.date_excluded, result.stored), (2, 0))

    def test_optional_mailbox_read_only_peek_and_no_secrets_in_error(self):
        settings = {"NEWSBOT_IMAP_HOST": "imap.example.org", "NEWSBOT_IMAP_USER": "private",
                    "NEWSBOT_IMAP_PASSWORD": "secret"}
        with patch.dict(os.environ, settings), patch("newsbot.job_alerts.imaplib.IMAP4_SSL") as connect:
            mail = connect.return_value.__enter__.return_value
            mail.select.return_value = "OK", [b"1"]
            mail.uid.side_effect = [("OK", [b"12"]), ("OK", [(b"header", self.duuni)])]
            result = Collector(self.config, self.store).collect(jobs=True, now=NOW)
            self.assertEqual(result.alerts, 1)
            mail.select.assert_called_once_with("JobAlerts", readonly=True)
            mail.uid.assert_called_with("fetch", b"12", "(BODY.PEEK[])")
            mail.login.side_effect = OSError("secret")
            with self.assertLogs("newsbot.collection", level="WARNING") as logs:
                failed = Collector(self.config, self.store).collect(jobs=True, now=NOW)
            self.assertNotIn("secret", str(logs.output))
            self.assertEqual(failed.source_errors, 1)
