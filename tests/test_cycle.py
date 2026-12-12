import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from newsbot.articles import Article, ContentKind
from newsbot.cycle import main
from newsbot.delivery import SendReceipt
from newsbot.storage import ArticleStore


class CycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "cycle.sqlite3"
        config = root / "config.json"
        config.write_text(json.dumps({"keywords": {"tech": []}, "job_keywords": {"junior": []},
                                      "sources": [], "ollama": {"model": "test"}}))
        self.args = ["newsbot.cycle", "--config", str(config), "--database", str(self.db)]
        (root / "discord.token").write_text("private")
        self.env = {"DISCORD_NEWS_CHANNEL_ID": "111", "DISCORD_JOBS_CHANNEL_ID": "222",
                    "CREDENTIALS_DIRECTORY": str(root)}
        with ArticleStore(self.db) as store:
            for kind in (ContentKind.FULL_ARTICLE, ContentKind.JOB_POSTING):
                for i in range(3):
                    name = f"{kind}-{i}"
                    store.add(Article(f"https://example.org/{name}", name, "Example",
                                      published_at=datetime.now(timezone.utc), content_kind=kind))
                    store.mark_ready(f"https://example.org/{name}", "Summary")

    def test_preview_works_offline_without_credentials(self):
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch("sys.argv", self.args + ["--preview"]), \
                redirect_stdout(output), patch("newsbot.delivery._open") as request:
            self.assertEqual(main(), 0)
        request.assert_not_called()
        self.assertEqual(output.getvalue().count("Summary"), 4)
        with ArticleStore(self.db) as store:
            self.assertEqual(len(store.ready(jobs=True)), 3)

    def test_separate_delivery_caps_and_no_reposts_on_later_runs(self):
        with patch.dict(os.environ, self.env, clear=True), patch("sys.argv", self.args), \
                patch("newsbot.cycle.refresh"), patch("newsbot.delivery.DiscordClient.send", autospec=True) as send:
            send.side_effect = [SendReceipt(str(i)) for i in range(10, 16)]
            self.assertEqual(main(), 0)
            self.assertEqual([call.args[0].settings.channel_id for call in send.call_args_list],
                             ["111", "111", "222", "222"])
            self.assertEqual(main(), 0)
            self.assertEqual(main(), 0)
            self.assertEqual(send.call_count, 6)

    def test_failure_does_not_skip_other_channel(self):
        with patch.dict(os.environ, {}, clear=True), patch("sys.argv", self.args + ["--preview"]), \
                patch("newsbot.cycle.run_queue", side_effect=[RuntimeError(), False]) as run, \
                self.assertLogs("newsbot.cycle", level="ERROR"):
            self.assertEqual(main(), 1)
        self.assertEqual([call.args[2] for call in run.call_args_list], [False, True])
