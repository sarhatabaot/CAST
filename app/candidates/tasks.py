"""Background tasks (django-tasks).

Run out-of-band by the ``db_worker`` service when TASKS uses the database backend;
with the default immediate backend they run inline (fine for dev/tests).
"""
import logging

from django_tasks import ResultStatus, task
from django_tasks.backends.database.models import DBTaskResult

from candidates.models import Candidate
from candidates.photometry_utils import get_atlas_fp, get_lasair_api_token, get_ztf_fp
from candidates.services.enrichment import try_forced_photometry

logger = logging.getLogger(__name__)


@task()
def run_forced_photometry(candidate_id: int) -> None:
    """Fetch ATLAS (and, if configured, ZTF) forced photometry for one candidate.

    Deferred out of ingest because the submit-and-poll against ATLAS/ZTF is slow and
    rate-limited; running it here keeps candidate ingestion fast. Best-effort: per-source
    failures are logged (via try_forced_photometry), not raised, so one bad candidate
    doesn't wedge the worker.
    """
    candidate = Candidate.objects.filter(id=candidate_id).first()
    if candidate is None:
        logger.warning("run_forced_photometry: candidate %s no longer exists", candidate_id)
        return

    try_forced_photometry(candidate, get_atlas_fp, "Atlas")

    if get_lasair_api_token():
        try_forced_photometry(candidate, get_ztf_fp, "ZTF")
    else:
        logger.info(
            "Skipping ZTF forced photometry for candidate %s: LASAIR not configured",
            candidate_id,
        )


def queue_forced_photometry(candidate_id: int) -> None:
    """Queue forced photometry, unless a request for this candidate is already waiting.

    ATLAS and ZTF take 10-20 min per candidate, so ingest must never call them itself.
    Best-effort: ingest carries on if queueing fails.
    """
    try:
        waiting = DBTaskResult.objects.filter(
            status=ResultStatus.NEW,
            task_path=run_forced_photometry.module_path,
            args_kwargs={"args": [candidate_id], "kwargs": {}},
        )
        if not waiting.exists():
            run_forced_photometry.enqueue(candidate_id)
    except Exception as e:
        logger.warning("Failed to queue forced photometry for candidate %s: %s", candidate_id, e)


# Asked for by a person, so it goes ahead of the forced photometry queued by ingest.
REFRESH_PRIORITY = 10
REFRESH_SOURCES = {"atlas": "ATLAS", "ztf": "ZTF"}


@task(priority=REFRESH_PRIORITY)
def refresh_forced_photometry(candidate_id: int, source: str, days_ago: int) -> None:
    """The Refresh ATLAS / Refresh ZTF buttons: fetch one source's last ``days_ago`` days."""
    candidate = Candidate.objects.filter(id=candidate_id).first()
    if candidate is None:
        logger.warning("refresh_forced_photometry: candidate %s no longer exists", candidate_id)
        return
    fetch = {"atlas": get_atlas_fp, "ztf": get_ztf_fp}[source]
    fetch(candidate, days_ago)


def queue_photometry_refresh(candidate_id: int, source: str, days_ago: int) -> bool:
    """Queue a refresh. False if the same refresh is already waiting."""
    if source not in REFRESH_SOURCES:
        raise ValueError(f"Unknown photometry source: {source!r}")
    args = {"args": [candidate_id, source, days_ago], "kwargs": {}}
    waiting = DBTaskResult.objects.filter(
        status=ResultStatus.NEW,
        task_path=refresh_forced_photometry.module_path,
        args_kwargs=args,
    )
    if waiting.exists():
        return False
    refresh_forced_photometry.enqueue(candidate_id, source, days_ago)
    return True
