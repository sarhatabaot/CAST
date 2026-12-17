"""Is CAST working? The checks behind /health/ (JSON) and /health/metrics (Prometheus).

Each check says ok or not, with the numbers behind it. A quiet night is not a failure: the
checks compare CAST with its alert source, not with the clock.
"""
import os
import time
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from django_tasks import ResultStatus
from django_tasks.backends.database.models import DBTaskResult

from candidates.models import CandidateAlert

# Set by every ingest_candidates run, scheduled or not.
INGEST_LAST_RUN_KEY = "ingest:last_run"

CACHE_KEY = "health:report"
CACHE_SECONDS = 60
# The ingest jobs run every minute (database) or every 5 minutes (folder).
SCHEDULER_MAX_AGE_S = 15 * 60
# Alerts younger than this may still be on their way, so they don't count as missing.
SETTLE_S = 15 * 60
LOOKBACK_DAYS = 2
# A task takes up to ~15 minutes. Longer than this with work waiting: the worker is not working.
WORKER_MAX_IDLE_S = 45 * 60
TASK_MAX_RUNNING_S = 60 * 60


def _seconds_since(moment):
    return None if moment is None else round((timezone.now() - moment).total_seconds())


def _check_database():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    newest = CandidateAlert.objects.order_by("-created_at").values_list("created_at", flat=True).first()
    return {"ok": True, "last_alert_age_seconds": _seconds_since(newest)}


def _check_scheduler():
    last_run = cache.get(INGEST_LAST_RUN_KEY)
    age = None if last_run is None else round(time.time() - last_run)
    return {"ok": age is not None and age <= SCHEDULER_MAX_AGE_S, "last_ingest_age_seconds": age}


def _check_worker():
    now = timezone.now()
    waiting = DBTaskResult.objects.ready().count()
    running = DBTaskResult.objects.filter(status=ResultStatus.RUNNING)
    oldest_running = running.order_by("started_at").values_list("started_at", flat=True).first()
    last_activity = max(
        filter(None, [
            DBTaskResult.objects.exclude(finished_at=None).order_by("-finished_at")
            .values_list("finished_at", flat=True).first(),
            running.order_by("-started_at").values_list("started_at", flat=True).first(),
        ]),
        default=None,
    )
    stuck = oldest_running is not None and now - oldest_running > timedelta(seconds=TASK_MAX_RUNNING_S)
    idle = waiting > 0 and (
        last_activity is None or now - last_activity > timedelta(seconds=WORKER_MAX_IDLE_S)
    )
    return {
        "ok": not (stuck or idle),
        "waiting": waiting,
        "running": running.count(),
        "failed": DBTaskResult.objects.filter(status=ResultStatus.FAILED).count(),
        "oldest_running_seconds": _seconds_since(oldest_running),
        "last_activity_age_seconds": _seconds_since(last_activity),
    }


def _settled_folder_alerts():
    """JSON files in the alert folder from the last few days, old enough to be complete."""
    now = time.time()
    oldest, newest = now - LOOKBACK_DAYS * 86400, now - SETTLE_S
    directory = os.path.join(settings.TRANSIENT_DIR, "json")
    names = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name.endswith(".json") and oldest < entry.stat().st_mtime <= newest:
                names.append(entry.name)
    return names


def _database_configured():
    return bool(settings.ALERT_DATABASE.get("user"))


def _check_ingest():
    """Alerts in the alert source that CAST doesn't have."""
    from candidates.ingestion import get_json_names_from_db
    from candidates.services import alert_database

    source = settings.ALERT_SOURCE
    if source == "database":
        with alert_database.connect() as conn:
            names = alert_database.list_filenames(
                conn, max_age_days=LOOKBACK_DAYS, settle_seconds=SETTLE_S
            )
    else:
        names = _settled_folder_alerts()
    have = get_json_names_from_db()
    missing = sorted(name for name in names if name not in have)
    return {"ok": not missing, "source": source, "missing": len(missing), "examples": missing[:5]}


def _check_archiver():
    """Alert files that euclid's archiver hasn't copied into its database."""
    from candidates.services import alert_database

    if not _database_configured():
        return {"ok": True, "skipped": "no alert database login"}
    names = _settled_folder_alerts()
    with alert_database.connect() as conn:
        archived = {
            name for (name,) in conn.execute(
                "SELECT filename FROM transient_alerts WHERE filename = ANY(%s)", (names,)
            )
        }
    missing = sorted(set(names) - archived)
    return {"ok": not missing, "missing": len(missing), "examples": missing[:5]}


CHECKS = {
    "database": _check_database,
    "scheduler": _check_scheduler,
    "worker": _check_worker,
    "ingest": _check_ingest,
    "archiver": _check_archiver,
}


def run_checks():
    checks = {}
    for name, check in CHECKS.items():
        try:
            checks[name] = check()
        except Exception as e:
            checks[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {
        "ok": all(c["ok"] for c in checks.values()),
        "checked_at": timezone.now().isoformat(timespec="seconds"),
        "checks": checks,
    }


def get_report():
    """The latest report, at most a minute old, so frequent probes cost little."""
    report = cache.get(CACHE_KEY)
    if report is None:
        report = run_checks()
        cache.set(CACHE_KEY, report, CACHE_SECONDS)
    return report


def to_prometheus(report):
    lines = [
        "# HELP cast_up 1 when every CAST check passes.",
        "# TYPE cast_up gauge",
        f"cast_up {int(report['ok'])}",
        "# HELP cast_check_ok 1 when the named check passes.",
        "# TYPE cast_check_ok gauge",
    ]
    lines += [f'cast_check_ok{{check="{name}"}} {int(c["ok"])}' for name, c in report["checks"].items()]
    gauges = {
        "cast_last_alert_age_seconds": ("database", "last_alert_age_seconds"),
        "cast_last_ingest_age_seconds": ("scheduler", "last_ingest_age_seconds"),
        "cast_tasks_waiting": ("worker", "waiting"),
        "cast_tasks_running": ("worker", "running"),
        "cast_tasks_failed": ("worker", "failed"),
        "cast_alerts_not_ingested": ("ingest", "missing"),
        "cast_alerts_not_archived": ("archiver", "missing"),
    }
    for metric, (check, field) in gauges.items():
        value = report["checks"].get(check, {}).get(field)
        if value is not None:
            lines += [f"# TYPE {metric} gauge", f"{metric} {value}"]
    return "\n".join(lines) + "\n"
