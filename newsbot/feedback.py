"""Refresh thumbs-up and thumbs-down totals on confirmed bot messages."""

import argparse
import logging
import re
from datetime import timedelta

from .delivery import (DeliveryError, DeliverySetupError, DiscordClient, DiscordSettings,
                       RateLimited)
from .recency import utc_now
from .storage import ArticleStore

logger = logging.getLogger(__name__)


def counts(reactions: list[dict]) -> tuple[int, int]:
    totals = {"👍": 0, "👎": 0}
    for reaction in reactions:
        if not isinstance(reaction, dict) or not isinstance(reaction.get("emoji"), dict):
            raise DeliverySetupError("Invalid Discord reaction")
        emoji = reaction["emoji"]
        if emoji.get("id") is not None or not isinstance(emoji.get("name"), str):
            continue
        name = re.sub("[\ufe0f\U0001F3FB-\U0001F3FF]", "", emoji["name"])
        if name in totals:
            count = reaction.get("count")
            if type(count) is not int or count < 0:
                raise DeliverySetupError("Invalid Discord reaction count")
            totals[name] += count
    return totals["👍"], totals["👎"]


def refresh(store: ArticleStore, settings: DiscordSettings, *, limit: int = 24) -> int:
    client = DiscordClient(settings)
    checked = 0
    now = utc_now()
    if store.delivery_paused_until(settings.channel_id, now=now):
        return 0
    for message in store.feedback_due(settings.channel_id, since=now - timedelta(days=30), limit=limit):
        try:
            reactions, wait = client.reactions(message)
        except RateLimited as error:
            store.pause_delivery(settings.channel_id, until=utc_now() + timedelta(seconds=error.retry_after))
            logger.warning("Discord feedback rate limited, waiting for the next pass")
            break
        up, down = counts(reactions or [])
        store.update_feedback(message, up, down, deleted=reactions is None)
        checked += 1
        if wait:
            store.pause_delivery(settings.channel_id, until=utc_now() + timedelta(seconds=wait))
            break
    logger.info("Refreshed %s feedback snapshots for %s", checked, "jobs" if settings.jobs else "news")
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="newsbot.sqlite3")
    parser.add_argument("--jobs", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        settings = DiscordSettings.from_environment(jobs=args.jobs)
        with ArticleStore(args.database) as store:
            refresh(store, settings)
    except (DeliveryError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
