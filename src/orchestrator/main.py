"""
Orchestrator entry point.

Run from the project root, in a second terminal next to the dashboard:

    python src/orchestrator/main.py

Environment variables (all optional):
    SCHEDULE_TIMEZONE            time zone the schedule times are in        (default UTC)
    ORCHESTRATOR_TICK_SECONDS    how often it checks for due clients        (default 30)
    ORCHESTRATOR_GRACE_MINUTES   how late a run may still start            (default 60)
    ORCHESTRATOR_MAX_PARALLEL    clients acquired at the same time          (default 4)
"""

import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

# Make `ingestion` importable when this file is run as a script.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ingestion import database, schedule  # noqa: E402
from orchestrator import scheduler  # noqa: E402

logger = logging.getLogger("orchestrator")


def _log_startup(tick_seconds: int) -> None:
    now = datetime.now(timezone.utc)
    logger.info(
        "Orchestrator started (pid %s). Schedule time zone: %s, checks every %ss, grace %s min.",
        os.getpid(), schedule.timezone_name(), tick_seconds, int(scheduler.grace_period().total_seconds() // 60),
    )
    auto = [c for c in database.get_clients() if c["auto_run"]]
    if not auto:
        logger.info("No client has auto-run switched on yet.")
    for client in auto:
        nxt = schedule.next_slot(client, now)
        logger.info(
            "  %-24s %-14s next run: %s UTC",
            client["name"], schedule.frequency_label(client), nxt.strftime("%d %b %Y %H:%M") if nxt else "-",
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    tick_seconds = int(os.environ.get("ORCHESTRATOR_TICK_SECONDS", "30"))
    max_parallel = int(os.environ.get("ORCHESTRATOR_MAX_PARALLEL", "4"))

    database.init_db()
    _log_startup(tick_seconds)

    # Leaving the `with` block waits for runs that are still in progress.
    with ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix="acquire") as pool:
        try:
            while True:
                try:
                    database.heartbeat(os.getpid())
                    scheduler.tick(datetime.now(timezone.utc), pool)
                except Exception:
                    logger.exception("Scheduler cycle failed; will retry")
                time.sleep(tick_seconds)
        except KeyboardInterrupt:
            logger.info("Stopping, waiting for runs in progress to finish...")


if __name__ == "__main__":
    main()