import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from newsbot.check_discord import main


def response(**data):
    result = MagicMock()
    result.__enter__.return_value.read.return_value = json.dumps(data).encode()
    return result


@patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "sample-token", "DISCORD_NEWS_CHANNEL_ID": "10",
                         "DISCORD_JOBS_CHANNEL_ID": "20"}, clear=True)
class DiscordCheckTests(unittest.TestCase):
    def test_explicit_delivery_checks_destinations_and_confirms_each_receipt(self):
        for actual, expected in (("20", 0), ("10", 1)):
            replies = [response(id="123", bot=True), response(id="10", type=0),
                       response(permissions="3072"), response(id="20", type=0),
                       response(permissions="3072")]
            posts = [response(id="987", channel_id="10"), response(id="988", channel_id=actual)]
            for post in posts:
                post.__enter__.return_value.status = 200
                post.__enter__.return_value.headers = {}
            output = io.StringIO()
            with patch("newsbot.check_discord._open", side_effect=replies), \
                    patch("newsbot.delivery._open", side_effect=posts) as opened, \
                    redirect_stdout(output), redirect_stderr(output):
                self.assertEqual(main(send_test=True), expected)
            self.assertEqual(opened.call_count, 2)
            for call, channel, label in zip(opened.call_args_list, ("10", "20"), ("news", "jobs")):
                request = call.args[0]
                self.assertEqual(request.get_method(), "POST")
                self.assertTrue(request.full_url.endswith(f"/channels/{channel}/messages"))
                payload = json.loads(request.data)
                self.assertIn(f"{label} channel", payload["content"])
                self.assertEqual(payload["allowed_mentions"], {"parse": []})
            self.assertIn("confirmed message 987", output.getvalue())
            self.assertEqual("confirmed message 988" in output.getvalue(), expected == 0)
            self.assertNotIn("sample-token", output.getvalue())

    def test_no_test_messages_if_either_channel_fails(self):
        replies = [response(id="123", bot=True), response(id="10", type=0),
                   response(permissions="3072"), response(id="20", type=0),
                   response(permissions="1024")]
        with patch("newsbot.check_discord._open", side_effect=replies), \
                patch("newsbot.delivery._open") as opened, redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(main(send_test=True), 1)
        opened.assert_not_called()

    def test_progress_visible_before_network_and_timeout_does_not_expose_token(self):
        output = io.StringIO()

        def stalled(request):
            self.assertIn("Checking bot token with Discord", output.getvalue())
            raise TimeoutError("sample-token")

        with patch("newsbot.check_discord._open", side_effect=stalled), \
                redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(main(), 1)
        self.assertIn("timed out", output.getvalue())
        self.assertNotIn("sample-token", output.getvalue())

    def test_only_reads_bot_and_both_channels(self):
        for bits, expected in (("3072", 0), ("1024", 1), ("2048", 1)):
            replies = [response(id="123", bot=True), response(id="10", type=0),
                       response(permissions=bits), response(id="20", type=0),
                       response(permissions="3072")]
            output = io.StringIO()
            with patch("newsbot.check_discord._open", side_effect=replies) as opened, \
                    redirect_stdout(output), redirect_stderr(output):
                self.assertEqual(main(), expected)
            requests = [call.args[0] for call in opened.call_args_list]
            self.assertEqual(len(requests), 5)
            self.assertTrue(all(r.get_method() == "GET" and r.data is None for r in requests))
            self.assertTrue(requests[-1].full_url.endswith("/channels/20/permissions/member/123"))
            self.assertNotIn("sample-token", output.getvalue())

    def test_invalid_token_stops_before_channel_checks(self):
        error = HTTPError("https://discord.com", 401, "sample-token", {}, io.BytesIO())
        with patch("newsbot.check_discord._open", side_effect=error) as opened, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as output:
            self.assertEqual(main(), 1)
        opened.assert_called_once()
        self.assertIn("Invalid bot token", output.getvalue())
        self.assertNotIn("sample-token", output.getvalue())
