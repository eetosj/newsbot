"""Check bot permissions. Sending test messages requires explicit opt-in."""

import argparse
import json
import os
import sys
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request

from .delivery import DeliveryError, DiscordClient, DiscordSettings, DeliverySetupError, _open, _snowflake


VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11


def _get(token: str, path: str) -> dict:
    request = Request("https://discord.com/api/v10" + path, method="GET",
                      headers={"Authorization": "Bot " + token,
                               "User-Agent": "newsbot (personal bot)"})
    try:
        with _open(request) as response:
            data = json.loads(response.read(1_000_001))
    except HTTPError as error:
        error.close()
        guidance = {401: "Invalid bot token", 403: "Bot lacks access",
                    404: "Channel or member unavailable", 429: "Rate limited, try again later"}
        raise DeliverySetupError(guidance.get(error.code, f"Discord HTTP {error.code}")) from None
    except TimeoutError:
        raise DeliverySetupError("Discord request timed out") from None
    except OSError:
        raise DeliverySetupError("Could not connect to Discord. Check DNS and network access.") from None
    except (HTTPException, ValueError):
        raise DeliverySetupError("Could not read the Discord response") from None
    if not isinstance(data, dict):
        raise DeliverySetupError("Unexpected Discord response")
    return data


def _check_channel(settings: DiscordSettings, bot_id: str) -> None:
    path = f"/channels/{settings.channel_id}"
    channel = _get(settings.token, path)
    if channel.get("id") != settings.channel_id or channel.get("type") not in (0, 5):
        raise DeliverySetupError("Expected a server text or announcement channel")
    print("Checking bot permissions...", flush=True)
    result = _get(settings.token, f"{path}/permissions/member/{bot_id}")
    bits = result.get("permissions")
    if not isinstance(bits, str) or not bits.isdecimal() or len(bits) > 20:
        raise DeliverySetupError("Discord returned invalid permissions")
    for flag, name in ((VIEW_CHANNEL, "View Channel"), (SEND_MESSAGES, "Send Messages")):
        if not int(bits) & flag:
            raise DeliverySetupError(f"Missing {name} permission")


def main(*, send_test: bool = False) -> int:
    print("Checking Discord settings...", flush=True)
    try:
        news = DiscordSettings.from_environment()
        channels = {"News": news}
        if "DISCORD_JOBS_CHANNEL_ID" in os.environ:
            channels["Jobs"] = DiscordSettings.from_environment(jobs=True)
        print("Checking bot token with Discord...", flush=True)
        me = _get(news.token, "/users/@me")
        if not _snowflake(me.get("id")) or me.get("bot") is not True:
            raise DeliverySetupError("Discord did not confirm a bot identity")
    except (ValueError, DeliverySetupError) as error:
        print(f"Discord check failed: {error}", file=sys.stderr)
        return 1
    print("Bot token accepted.", flush=True)
    failed = False
    for label, settings in channels.items():
        print(f"Checking {label} channel ({settings.channel_id})...", flush=True)
        try:
            _check_channel(settings, me["id"])
        except DeliverySetupError as error:
            print(f"{label} ({settings.channel_id}): {error}", file=sys.stderr)
            failed = True
        else:
            print(f"{label} ({settings.channel_id}): View Channel and Send Messages allowed.", flush=True)
    if send_test and not failed:
        for label, settings in channels.items():
            try:
                receipt = DiscordClient(settings).send_test()
            except DeliveryError as error:
                print(f"{label} test unconfirmed: {error}", file=sys.stderr)
                return 1
            print(f"{label} ({settings.channel_id}): Discord confirmed message {receipt.message_id}.",
                  flush=True)
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send-test", action="store_true",
                        help="After checks pass, post one test message per configured channel")
    raise SystemExit(main(send_test=parser.parse_args().send_test))
