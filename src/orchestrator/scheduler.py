"""
One scheduler pass ("tick"): start the runs that are due, then the retries that are due.

The rules, for every client with auto-run on:
  1. Find its latest schedule slot that is not older than the client itself.
  2. If that slot already has a run (or a "missed" record), do nothing.
  3. If we are within the grace window of the slot, start the run.
  4. Otherwise the slot was missed (e.g. the orchestrator was down): record it.

Retries: an exception with a retry due (see exceptions.py) gets a "retry" run for its client.
State lives in the database, so restarting the orchestrator never loses or repeats a run.
"""

import logging
import os
from concurrent.futures import Executor
from datetime import datetime, timedelta, timezone

from ingestion import database, exceptions, schedule, service

logger = logging.getLogger(__name__)


def grace_period() -> timedelta:
    return timedelta(minutes=int(os.environ.get("ORCHESTRATOR_GRACE_MINUTES", "60")))


def _created_at(client: dict) -> datetime:
    return datetime.strptime(client["created_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def tick(now: datetime, executor: Executor) -> None:
    clients = database.get_clients()
    _start_due_runs(now, executor, clients)
    _start_due_retries(now, executor, clients)


def _start_due_retries(now: datetime, executor: Executor, clients: list) -> None:
    """Start one retry run for every client that has an automatic retry due."""
    by_id = {c["id"]: c for c in clients}
    _, delay = exceptions.retry_policy()

    for client_id in sorted({e["client_id"] for e in database.due_retries(now.isoformat(timespec="seconds"))}):
        client = by_id.get(client_id)
        if client is None:
            continue
        try:
            run_id = service.begin_run(client, service.RETRY)
        except service.RunInProgressError:
            continue   # still busy: it will be picked up again on a later cycle
        # Push the pending retries out so they can't be started twice if this run is slow.
        database.claim_retries(client_id, (now + delay).isoformat(timespec="seconds"))
        logger.info("%s: starting retry run #%s", client["name"], run_id)
        future = executor.submit(service.execute_run, client, run_id)
        future.add_done_callback(lambda f, name=client["name"]: _log_outcome(name, f))


def _start_due_runs(now: datetime, executor: Executor, clients: list) -> None:
    grace = grace_period()

    for client in clients:
        if not client["auto_run"]:
            continue

        slot = schedule.latest_slot(client, now)
        if slot is None or slot < _created_at(client):
            continue   # nothing due yet (or the slot is from before the client existed)

        slot_iso = slot.isoformat(timespec="seconds")
        if database.scheduled_run_exists(client["id"], slot_iso):
            continue

        if now - slot > grace:
            if database.record_missed(client["id"], slot_iso):
                logger.warning("%s: slot %s was missed (scheduler not running)", client["name"], slot_iso)
            continue

        try:
            run_id = service.begin_run(client, service.SCHEDULED, slot)
        except service.RunInProgressError:
            logger.info("%s: a run is already in progress, will try again next cycle", client["name"])
            continue
        except service.SlotAlreadyHandledError:
            continue

        logger.info("%s: starting scheduled run #%s for slot %s", client["name"], run_id, slot_iso)
        future = executor.submit(service.execute_run, client, run_id)
        future.add_done_callback(lambda f, name=client["name"]: _log_outcome(name, f))


def _log_outcome(client_name: str, future) -> None:
    try:
        run = future.result()
    except Exception:
        logger.exception("%s: scheduled run crashed", client_name)
        return
    logger.info(
        "%s: run #%s finished: %s (%s processed, %s failed, %s skipped)%s",
        client_name, run["id"], run["status"], run["processed"], run["failed"], run["skipped"],
        f" - {run['message']}" if run["message"] else "",
    )