"""
The one place a client run happens.

Both triggers call this:
    * the dashboard's "Start acquisition" button      -> run_feed(client, "manual")
    * the orchestrator at the scheduled time          -> begin_run(...) then execute_run(...)

So a manual run and an automatic run do exactly the same work, are recorded the
same way in the `runs` table, and can never run the same client at the same time.
"""

import logging
from datetime import datetime

from . import acquisition, database, processing
from .acquisition import AcquisitionError, AcquisitionResult
from .database import RunInProgressError, SlotAlreadyHandledError  # noqa: F401  (re-exported for callers)

logger = logging.getLogger(__name__)

MANUAL, SCHEDULED = "manual", "scheduled"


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
    try:
        # Step 1: receive from the source: accepted file types land in raw/, others go to failed/.
        result = acquisition.acquire(client, run_id)
        # Step 2: format check, then rename + move to processed/ (or failed/).
        processing.process(client, result)
        # FUTURE STEPS plug in here, so that the button and the scheduler both pick them up.
    except AcquisitionError as exc:
        database.finish_run(run_id, "error", message=str(exc))
    except Exception:
        logger.exception("Run %s for client %s crashed", run_id, client["name"])
        database.finish_run(run_id, "error", message="Something unexpected went wrong. Check the logs.")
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
                    }
                    for f in result.files
                ],
            },
        )
    return database.get_run(run_id)


def run_feed(client: dict, trigger: str, scheduled_for: "datetime | None" = None) -> dict:
    """Claim and execute a run in one go. Returns the finished run (a dict from the runs table)."""
    return execute_run(client, begin_run(client, trigger, scheduled_for))