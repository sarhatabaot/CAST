import json
import tempfile
from io import StringIO
from unittest.mock import MagicMock, patch

import psycopg
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from candidates.ingestion import IngestOutcome, ingest_from_database
from candidates.models import Candidate, CandidateAlert, CandidateDataProduct
from candidates.services import alert_database

COMMAND = "candidates.management.commands.ingest_candidates"
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def alert_json(ra=10.0, dec=20.0):
    return json.dumps({
        "at_report": {
            "RA": {"value": ra},
            "Dec": {"value": dec},
            "discovery_datetime": ["2026-12-06 19:41:12 UTC"],
        },
        "last_report": {"mount": 9, "camera": 2, "field": "1164", "score": 18.3, "gal_dist": None},
    })


@override_settings(CACHES=LOCMEM)
class AlertSourceToggleTests(TestCase):
    def run_command(self, *args):
        out = StringIO()
        outcome = IngestOutcome(added=1, scanned=2, selected=1)
        with (
            patch(f"{COMMAND}.process_multiple_json_files", return_value=outcome) as folder,
            patch(f"{COMMAND}.ingest_from_database", return_value=outcome) as database,
        ):
            call_command("ingest_candidates", *args, stdout=out)
        return folder.called, database.called

    @override_settings(ALERT_SOURCE="folder")
    def test_folder(self):
        self.assertEqual(self.run_command(), (True, False))

    @override_settings(ALERT_SOURCE="database")
    def test_database(self):
        self.assertEqual(self.run_command(), (False, True))

    @override_settings(ALERT_SOURCE="databse")
    def test_typo_is_an_error(self):
        with self.assertRaises(CommandError):
            self.run_command()

    def test_scheduled_jobs_for_the_other_source_do_nothing(self):
        for source, expected in [("folder", (True, False)), ("database", (False, True))]:
            other = "database" if source == "folder" else "folder"
            with override_settings(ALERT_SOURCE=source):
                self.assertEqual(self.run_command("--if-source", source), expected)
                self.assertEqual(self.run_command("--if-source", other), (False, False))


@override_settings(TNS_MIRROR={})
class IngestFromDatabaseTests(TestCase):
    def setUp(self):
        self.alerts = {"a.json": alert_json(), "b.json": alert_json(ra=50.0)}
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection

        def fetch(_connection, names):
            return [alert_database.ContentFile(self.alerts[n].encode(), name=n) for n in names]

        for target, options in {
            "candidates.ingestion.alert_database.connect": {"return_value": self.connection},
            "candidates.ingestion.alert_database.list_filenames": {
                "side_effect": lambda *a, **k: list(self.alerts)},
            "candidates.ingestion.alert_database.fetch_alerts": {"side_effect": fetch},
            "candidates.ingestion.try_add_cutout": {},
            "candidates.ingestion.try_associate_host_galaxy": {},
            "candidates.services.identity.try_associate_host_galaxy": {},
            "candidates.ingestion.queue_forced_photometry": {},
            "candidates.services.identity.queue_forced_photometry": {},
        }.items():
            patcher = patch(target, **options)
            setattr(self, target.rsplit(".", 1)[1], patcher.start())
            self.addCleanup(patcher.stop)

        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        overrides = override_settings(MEDIA_ROOT=media.name)
        overrides.enable()
        self.addCleanup(overrides.disable)

    def test_new_alerts_become_candidates_once(self):
        outcome = ingest_from_database(cutoff=30)
        self.assertEqual((outcome.scanned, outcome.selected, outcome.added), (2, 2, 2))
        self.assertIsNone(outcome.new_watermark)

        candidate = Candidate.objects.get(ra=10.0)
        self.assertEqual(candidate.alert.get().filename, "a.json")
        self.assertEqual(candidate.alert.get().fieldid, 1164)
        self.assertEqual(candidate.alert.get().content, json.loads(self.alerts["a.json"]))
        self.assertFalse(candidate.data_products.filter(data_product_type="json").exists())

        self.assertEqual(ingest_from_database(cutoff=30).selected, 0)
        self.assertEqual(Candidate.objects.count(), 2)

    def test_redetection_joins_the_candidate(self):
        self.alerts = {"a.json": alert_json(), "later.json": alert_json()}
        self.assertEqual(ingest_from_database(cutoff=30).added, 1)
        self.assertEqual(Candidate.objects.get().alert.count(), 2)

    def test_alert_that_came_from_the_folder_is_not_repeated(self):
        candidate = Candidate.objects.create(ra=10.0, dec=20.0, discovery_datetime=timezone.now())
        CandidateAlert.objects.create(candidate=candidate, filename="a.json")
        CandidateDataProduct.objects.create(candidate=candidate, data_product_type="json", name="b.json")
        self.assertEqual(ingest_from_database(cutoff=30).selected, 0)

    def test_one_bad_alert_does_not_stop_the_rest(self):
        self.alerts["a.json"] = "{}"
        self.assertEqual(ingest_from_database(cutoff=30).added, 1)

    def test_a_large_backlog_is_taken_in_batches(self):
        with patch("candidates.ingestion.DATABASE_BATCH", 1):
            self.assertEqual([ingest_from_database(cutoff=30).selected for _ in range(3)], [1, 1, 0])

    def test_run_stops_before_its_lock_expires(self):
        with patch("candidates.ingestion.DATABASE_TIME_BUDGET_S", -1):
            self.assertEqual(ingest_from_database(cutoff=30).added, 0)

    def test_full_run_reports_alerts_missed_for_good(self):
        def listing(_connection, *, max_age_days=None, settle_seconds=0):
            return ["old.json", "a.json"] if max_age_days is None else ["a.json"]

        self.list_filenames.side_effect = listing
        with self.assertLogs("candidates.ingestion", "WARNING") as logs:
            outcome = ingest_from_database(cutoff=30, full=True)
        self.assertEqual(outcome.added, 1)
        self.assertIn("1 alerts older than 30 days", logs.output[0])

    @override_settings(CACHES=LOCMEM, ALERT_SOURCE="database")
    def test_unreachable_database_is_reported(self):
        self.connect.side_effect = psycopg.OperationalError("no route")
        out = StringIO()
        call_command("ingest_candidates", stdout=out)
        self.assertIn("no route", out.getvalue())


class ProcessJsonTests(TestCase):
    """The alert database hands over file objects that must behave as opened files do."""

    def test_content_file_reads_twice(self):
        from candidates.services.parsing import parse_json_file

        alert = alert_database.ContentFile(alert_json().encode(), name="a.json")
        self.assertEqual(parse_json_file(alert).ra, 10.0)
        self.assertEqual(parse_json_file(alert).filename, "a.json")
