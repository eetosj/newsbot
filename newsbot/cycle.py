"""One scheduled collection, evaluation and delivery cycle for both channels."""

import argparse
import logging
import os
from dataclasses import asdict

from .collection import Collector
from .config import load_config
from .delivery import Delivery, DeliveryError, DeliveryResult, DiscordSettings, eligible_items, format_message
from .feedback import refresh
from .evaluation import Evaluator
from .recency import utc_now
from .storage import ArticleStore

logger = logging.getLogger(__name__)


def run_queue(config, store, jobs, settings, *, evaluation_limit, delivery_limit, news_limit):
    label = "jobs" if jobs else "news"
    if settings:
        try:
            refresh(store, settings)
        except DeliveryError as error:
            logger.warning("Feedback unavailable for %s, keeping saved preferences: %s", label, error)
    evaluator = Evaluator(config, store)
    failed = False
    # The collector defers new work until previously rejected items are reviewed.
    priority = sum(a.reevaluation_priority for a in store.pending(jobs=jobs))
    if priority:
        review = evaluator.evaluate_pending(jobs=jobs, limit=min(priority, evaluation_limit))
        logger.info("%s priority review %s", label, asdict(review))
        failed = bool(review.errors)
    collected = Collector(config, store).collect(jobs=jobs, limit_per_source=None if jobs else news_limit)
    logger.info("%s collection %s", label, asdict(collected))
    failed |= bool(collected.source_errors)
    if not collected.deferred_for_reevaluation:
        result = evaluator.evaluate_pending(jobs=jobs, limit=evaluation_limit)
        logger.info("%s evaluation %s", label, asdict(result))
        failed |= bool(result.errors)
    if settings is None:
        delivered = DeliveryResult()
        for item in eligible_items(store, config, delivered, jobs=jobs, now=utc_now(), limit=delivery_limit):
            print(format_message(item), end="\n\n")
            delivered.examined += 1
        logger.info("%s preview %s", label, asdict(delivered))
    else:
        delivered = Delivery(settings, store, config=config).deliver_ready(limit=delivery_limit)
        logger.info("%s delivery %s", label, asdict(delivered))
    return failed or bool(delivered.errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.example.json")
    parser.add_argument("--database", default="newsbot.sqlite3")
    parser.add_argument("--preview", action="store_true", help="Run both queues without Discord access")
    parser.add_argument("--evaluation-limit", type=int, default=15)
    parser.add_argument("--delivery-limit", type=int, default=2)
    parser.add_argument("--news-limit", type=int, default=8, help="News entries to check per feed")
    args = parser.parse_args()
    if min(args.evaluation_limit, args.delivery_limit, args.news_limit) < 1:
        parser.error("All limits must be positive")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    config = load_config(args.config)
    if not config.job_keywords or not config.ollama.model:
        parser.error("Both job_keywords and ollama.model are required for a cycle")
    settings = {False: None, True: None}
    if not args.preview:
        settings = {jobs: DiscordSettings.from_environment(jobs=jobs) for jobs in settings}
        # Fetch workers should never inherit the Discord token.
        os.environ.pop("DISCORD_BOT_TOKEN", None)
    failed = False
    with ArticleStore(args.database) as store:
        for jobs, target in settings.items():
            try:
                failed |= run_queue(config, store, jobs, target, evaluation_limit=args.evaluation_limit,
                                    delivery_limit=args.delivery_limit, news_limit=args.news_limit)
            except Exception:
                logger.exception("Failed %s pass", "jobs" if jobs else "news")
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
