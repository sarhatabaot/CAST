"""LAST alerts from euclid's `transients` database, instead of the folder of JSON files.

An archiver on euclid loads every JSON file into `transient_alerts`, one row per file, with
the file's content in `data`. Cutouts are not in there: those still come from TRANSIENT_DIR.
"""
import psycopg
from django.conf import settings
from django.core.files.base import ContentFile

CONNECT_TIMEOUT_S = 10
STATEMENT_TIMEOUT_MS = 30_000


def connect() -> psycopg.Connection:
    config = settings.ALERT_DATABASE
    return psycopg.connect(
        host=config["host"],
        port=config["port"],
        dbname=config["dbname"],
        user=config["user"],
        password=config["password"],
        sslmode="require",
        connect_timeout=CONNECT_TIMEOUT_S,
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on",
        autocommit=True,
    )


def list_filenames(
    connection, *, max_age_days: int | None = None, settle_seconds: int = 0
) -> list[str]:
    """Filenames of the alerts, oldest first.

    ``max_age_days`` goes by the age of the JSON file, as it does for the folder.
    ``settle_seconds`` leaves out alerts that only just arrived, whose cutouts may not have.
    """
    rows = connection.execute(
        """
        SELECT filename FROM transient_alerts
        WHERE ingested_at <= now() - make_interval(secs => %(settle)s)
          AND (%(max_age)s::int IS NULL
               OR source_mtime_ns >
                  extract(epoch FROM now() - make_interval(days => %(max_age)s::int)) * 1e9)
        ORDER BY discovery_time, filename
        """,
        {"settle": settle_seconds, "max_age": max_age_days},
    )
    return [filename for (filename,) in rows]


def fetch_alerts(connection, filenames: list[str]) -> list[ContentFile]:
    """The alerts as file objects, in the order asked for, just like opened JSON files."""
    contents = dict(connection.execute(
        "SELECT filename, data::text FROM transient_alerts WHERE filename = ANY(%s)",
        (filenames,),
    ).fetchall())
    return [
        ContentFile(contents[name].encode(), name=name) for name in filenames if name in contents
    ]
