"""
Automated exception management.

Every failure a run runs into becomes an *exception* record that is detected, logged,
retried when that makes sense, escalated when it can't be fixed automatically, and closed
when the problem goes away. Each exception keeps a history of what happened to it.

What happens to each kind of failure (the policy table from the use case):

    source_unavailable      RETRY      retried on a delay, escalated if it keeps failing
    missing_file            RETRY      arrival is re-checked on a delay, then escalated
    transfer_failure        RETRY      same
    authentication_failure  ESCALATE   logged, intervention requested (nothing to retry)
    validation_failure      ESCALATE   file already moved to failed/, someone must follow up
    configuration_error     ESCALATE   the client's setup needs fixing
    unexpected_error        ESCALATE   look at the logs
    duplicate_file          FLAG       flagged and kept out of processing, no retry or escalation

The same problem is never recorded twice while it is still open: it is the same exception
with another "occurred again" entry. Retries are started by the orchestrator (retry policy:
RETRY_MAX_ATTEMPTS, default 3, every RETRY_DELAY_MINUTES, default 10).
"""

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import database
from .acquisition import FAILED, PROCESSED, SKIPPED, AcquisitionError, AcquisitionResult

logger = logging.getLogger(__name__)

RETRY, ESCALATE, FLAG = "retry", "escalate", "flag"

# Run triggers (the same values service.py uses)
SCHEDULED_TRIGGER, RETRY_TRIGGER = "scheduled", "retry"
EXPECT_FILES = (SCHEDULED_TRIGGER, RETRY_TRIGGER)   # runs that are expected to find a new file

# type -> (label, policy, recommended action)
TYPES = {
    "source_unavailable": (
        "Source unavailable", RETRY,
        "Retried automatically. If it keeps failing, check that the source is reachable and the path is right.",
    ),
    "missing_file": (
        "Missing file", RETRY,
        "Arrival is re-checked automatically. If the file still hasn't arrived, ask the client to send it.",
    ),
    "transfer_failure": (
        "Transfer failed", RETRY,
        "Retried automatically. If it keeps failing, check the source file and the landing folder.",
    ),
    "authentication_failure": (
        "Access or sign-in problem", ESCALATE,
        "Needs intervention: sign in to the source again, or ask IT to check the access.",
    ),
    "validation_failure": (
        "Validation failed", ESCALATE,
        "The file failed validation and was moved to failed/. Ask the client to correct and resend it.",
    ),
    "configuration_error": (
        "Configuration issue", ESCALATE,
        "The client isn't set up correctly (file types or sources). Fix its settings.",
    ),
    "unexpected_error": (
        "Unexpected error", ESCALATE,
        "Something unexpected went wrong. Check the orchestrator and dashboard logs.",
    ),
    "duplicate_file": (
        "Duplicate file", FLAG,
        "Identical content was already received, so the file was not reprocessed. "
        "Check whether the client sent it twice by mistake, then mark this resolved.",
    ),
}


def label(exception_type: str) -> str:
    return TYPES[exception_type][0]


def retry_policy() -> tuple:
    """(maximum automatic retries, delay between them)."""
    return (
        int(os.environ.get("RETRY_MAX_ATTEMPTS", "3")),
        timedelta(minutes=int(os.environ.get("RETRY_DELAY_MINUTES", "10"))),
    )


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _hhmm(moment: datetime) -> str:
    return moment.strftime("%H:%M UTC")


# --------------------------------------------------------------------------
# What a run observed
# --------------------------------------------------------------------------
@dataclass
class Observed:
    """A failure seen during a run."""
    type: str
    reason: str
    file_name: "str | None" = None
    source: "str | None" = None
    file_id: "int | None" = None

    @property
    def key(self) -> tuple:
        return (self.type, self.file_name or "", self.source or "")


@dataclass
class Outcome:
    """Everything reconcile() needs to know about a finished run."""
    observed: list = field(default_factory=list)
    sources_ok: set = field(default_factory=set)       # sources read without a problem
    new_files: int = 0                                  # files received that weren't seen before
    processed_names: set = field(default_factory=set)  # files that passed validation in this run
    handled_names: set = field(default_factory=set)    # files processed or already known
    completed: bool = True                              # False if the run crashed: nothing is auto-resolved


def _problem_type(kind: str) -> str:
    return "authentication_failure" if kind == "auth" else "source_unavailable"


def _failed_file(f) -> Observed:
    failed_checks = [c for c in f.checks if c["status"] == "fail"]
    if any(c["name"] == "duplicate" for c in failed_checks):
        kind = "duplicate_file"
    elif failed_checks:
        kind = "validation_failure"
    else:
        kind = "transfer_failure"
    return Observed(kind, f.detail, file_name=f.name, source=f.source, file_id=f.file_id)


def outcome_from_result(client: dict, result: AcquisitionResult, trigger: str) -> Outcome:
    observed = [Observed(_problem_type(kind), message, source=source) for source, kind, message in result.problems]
    observed += [_failed_file(f) for f in result.files if f.status == FAILED and f.kind != "source_problem"]

    new_files = sum(1 for f in result.files if f.file_id is not None and f.status in (PROCESSED, FAILED))
    if trigger in EXPECT_FILES and new_files == 0 and not observed:
        observed.append(Observed("missing_file", f"No new file has arrived ({result.source})."))

    return Outcome(
        observed=observed,
        sources_ok=set(result.sources_ok),
        new_files=new_files,
        processed_names={f.name for f in result.files if f.status == PROCESSED},
        handled_names={f.name for f in result.files if f.status in (PROCESSED, SKIPPED)},
    )


def outcome_from_error(client: dict, exc: AcquisitionError, trigger: str) -> Outcome:
    observed = []
    if exc.problems:
        observed = [Observed(_problem_type(kind), message, source=source) for source, kind, message in exc.problems]
    elif exc.kind == "missing":
        if trigger in EXPECT_FILES:
            observed = [Observed("missing_file", str(exc))]
    elif exc.kind == "config":
        observed = [Observed("configuration_error", str(exc))]
    else:
        observed = [Observed(_problem_type(exc.kind), str(exc))]
    return Outcome(observed=observed, sources_ok=set(exc.sources_ok))


def outcome_from_crash() -> Outcome:
    return Outcome(
        observed=[Observed("unexpected_error", "Something unexpected went wrong. Check the logs.")],
        completed=False,
    )


# --------------------------------------------------------------------------
# Recording
# --------------------------------------------------------------------------
def _open(client: dict, run_id: int, obs: Observed, now: datetime) -> None:
    type_label, policy, action = TYPES[obs.type]
    max_attempts, delay = retry_policy()

    if policy == RETRY:
        status, next_retry, escalated = "retrying", _iso(now + delay), False
    elif policy == ESCALATE:
        status, next_retry, escalated = "escalated", None, True
    else:
        status, next_retry, escalated = "open", None, False

    exception_id = database.create_exception(
        client["id"], obs.type, obs.reason, action, retryable=policy == RETRY, status=status,
        max_attempts=max_attempts if policy == RETRY else 0, next_retry_at=next_retry,
        file_name=obs.file_name, file_id=obs.file_id, source=obs.source, run_id=run_id, escalated=escalated,
    )
    database.add_exception_event(exception_id, "opened", f"{type_label}: {obs.reason}")
    if policy == RETRY:
        database.add_exception_event(
            exception_id, "retry_scheduled", f"Automatic retry 1 of {max_attempts} at {_hhmm(now + delay)}."
        )
    elif policy == ESCALATE:
        _escalate_event(exception_id, client, type_label, obs.reason, action)
    logger.warning("%s: new exception #%s (%s): %s", client["name"], exception_id, obs.type, obs.reason)


def _escalate_event(exception_id: int, client: dict, type_label: str, reason: str, action: str) -> None:
    database.add_exception_event(exception_id, "escalated", f"Escalated for intervention. {action}")
    # Hook: this is where a notification (email, Teams, ServiceNow incident) would be sent.
    logger.error("ESCALATED %s | %s: %s | %s", client["name"], type_label, reason, action)


def _recur(client: dict, run_id: int, exc: dict, obs: Observed, trigger: str, now: datetime) -> None:
    fields = {"reason": obs.reason}
    if obs.file_id:
        fields["file_id"] = obs.file_id

    if trigger == RETRY_TRIGGER and exc["status"] == "retrying":
        attempts = exc["attempts"] + 1
        fields["attempts"] = attempts
        exception_id = exc["id"]
        database.add_exception_event(
            exception_id, "retry_failed", f"Retry {attempts} of {exc['max_attempts']} failed: {obs.reason}"
        )
        if attempts >= exc["max_attempts"]:
            fields.update(status="escalated", next_retry_at=None, escalated_at=_iso(now))
            type_label = label(exc["type"])
            _escalate_event(
                exception_id, client, type_label, obs.reason,
                f"All {exc['max_attempts']} automatic retries failed. " + TYPES[exc["type"]][2],
            )
        else:
            _, delay = retry_policy()
            fields["next_retry_at"] = _iso(now + delay)
            database.add_exception_event(
                exception_id, "retry_scheduled",
                f"Automatic retry {attempts + 1} of {exc['max_attempts']} at {_hhmm(now + delay)}.",
            )
    else:
        database.add_exception_event(exc["id"], "occurred_again", f"Seen again in run #{run_id}: {obs.reason}")
    database.update_exception(exc["id"], **fields)


def _auto_resolution(exc: dict, outcome: Outcome, trigger: str, run_id: int) -> "str | None":
    """How this run closed the exception, or None if it is still open."""
    kind = exc["type"]
    if kind in ("source_unavailable", "authentication_failure"):
        cleared = exc["source"] in outcome.sources_ok
    elif kind == "missing_file":
        cleared = outcome.new_files > 0
    elif kind == "transfer_failure":
        cleared = exc["file_name"] in outcome.handled_names
    elif kind == "validation_failure":
        if exc["file_name"] in outcome.processed_names:
            return f"A corrected file passed validation in run #{run_id}."
        cleared = False
    else:
        cleared = False

    # A retry that no longer runs into the problem has recovered from it.
    if not cleared and trigger == RETRY_TRIGGER and exc["status"] == "retrying":
        cleared = True

    if not cleared:
        return None
    return f"Recovered on retry (run #{run_id})." if trigger == RETRY_TRIGGER else f"Cleared by run #{run_id}."


def reconcile(client: dict, run_id: int, trigger: str, outcome: Outcome) -> None:
    """Record a finished run's failures and close the exceptions it has fixed."""
    now = datetime.now(timezone.utc)
    open_by_key = {
        (e["type"], e["file_name"] or "", e["source"] or ""): e for e in database.open_exceptions(client["id"])
    }

    seen = set()
    for obs in outcome.observed:
        seen.add(obs.key)
        existing = open_by_key.get(obs.key)
        if existing is None:
            _open(client, run_id, obs, now)
        else:
            _recur(client, run_id, existing, obs, trigger, now)

    if not outcome.completed:
        return
    for key, exc in open_by_key.items():
        if key in seen:
            continue
        resolution = _auto_resolution(exc, outcome, trigger, run_id)
        if resolution:
            database.resolve_exception(exc["id"], resolution)
            database.add_exception_event(exc["id"], "resolved", resolution)
            logger.info("%s: exception #%s resolved. %s", client["name"], exc["id"], resolution)


def resolve_by_analyst(exception_id: int, note: str = "") -> None:
    """The analyst closes an exception (after fixing it, or confirming a flagged duplicate is fine)."""
    resolution = "Marked resolved by an analyst." + (f" {note.strip()}" if note.strip() else "")
    database.resolve_exception(exception_id, resolution)
    database.add_exception_event(exception_id, "resolved", resolution)