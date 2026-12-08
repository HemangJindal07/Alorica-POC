"""
The one place a client run happens.

All triggers call this:
    * the dashboard's "Start acquisition" button      -> run_feed(client, "manual")
    * the orchestrator at the scheduled time          -> begin_run(...) then execute_run(...)
    * an automatic or "Retry now" retry of a failure  -> trigger "retry"

So every run does exactly the same work, is recorded the same way in the `runs` table, and
can never run the same client at the same time as another.

A run is:   receive files (acquisition.py)  ->  validate, rename, move (processing.py)
            ->  record and track any failures as exceptions (exceptions.py)
"""

import logging
from datetime import datetime

from . import acquisition, database, exceptions, processing
from .acquisition import AcquisitionError, AcquisitionResult
from .database import RunInProgressError, SlotAlreadyHandledError  # noqa: F401  (re-exported for callers)

logger = logging.getLogger(__name__)

MANUAL, SCHEDULED, RETRY = "manual", "scheduled", "retry"


def begin_run(client: dict, trigger: str, scheduled_for: "datetime | None" = None) -> int:
    """Claim a run for the client and return its id (raises RunInProgressError / SlotAlreadyHandledError)."""
    slot = scheduled_for.isoformat(timespec="seconds") if scheduled_for else None
    return database.start_run(client["id"], trigger, slot)


def _status(result: AcquisitionResult) -> str:
    if result.count(acquisition.FAILED) == 0:
        return "success"
    return "partial" if result.count(acquisition.PROCESSED) > 0 else "failed"


def execute_run(client: dict, run_id: int) -> dict:
    """Do the work for a claimed run, record the outcome and return the finished run."""
    trigger = database.get_run(run_id)["trigger"]
    try:
        # Step 1: receive from the sources: accepted file types land in raw/, others go to failed/.
        result = acquisition.acquire(client, run_id)
        # Step 2: validate (type, duplicate, size, arrival, format); rename + move to processed/ or failed/.
        processing.process(client, result)
        # FUTURE STEPS plug in here, so that the button, the scheduler and retries all pick them up.
    except AcquisitionError as exc:
        database.finish_run(run_id, "error", message=str(exc))
        outcome = exceptions.outcome_from_error(client, exc, trigger)
    except Exception:
        logger.exception("Run %s for client %s crashed", run_id, client["name"])
        database.finish_run(run_id, "error", message="Something unexpected went wrong. Check the logs.")
        outcome = exceptions.outcome_from_crash()
    else:
        database.finish_run(
            run_id,
            _status(result),
            processed=result.count(acquisition.PROCESSED),
            failed=result.count(acquisition.FAILED),
            skipped=result.count(acquisition.SKIPPED),
            details={
                "source": result.source,
                "files": [
                    {
                        "name": f.name,
                        "type": f.file_type,
                        "status": f.status,
                        "detail": f.detail,
                        "stored_name": f.stored_name,
                        "source": f.source,
                        "checks": f.checks,
                    }
                    for f in result.files
                ],
            },
        )
        outcome = exceptions.outcome_from_result(client, result, trigger)

    try:
        exceptions.reconcile(client, run_id, trigger, outcome)
    except Exception:   # tracking problems must never hide the run's own result
        logger.exception("Could not record exceptions for run %s", run_id)
    return database.get_run(run_id)


def run_feed(client: dict, trigger: str, scheduled_for: "datetime | None" = None) -> dict:
    """Claim and execute a run in one go. Returns the finished run (a dict from the runs table)."""
    return execute_run(client, begin_run(client, trigger, scheduled_for))