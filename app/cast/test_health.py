import os
import tempfile
import time
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from django_tasks import ResultStatus
from django_tasks.backends.database.models import DBTaskResult

from candidates.models import Candidate, CandidateAlert
from cast import health

QUEUE = {"default": {"BACKEND": "django_tasks.backends.database.DatabaseBackend"}}


@override_settings(
    ALERT_SOURCE="folder",
    ALERT_DATABASE={"user": ""},
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class HealthTests(TestCase):
    def setUp(self):
        cache.clear()
        self.transients = tempfile.TemporaryDirectory()
        self.addCleanup(self.transients.cleanup)
        os.mkdir(os.path.join(self.transients.name, "json"))
        settings = override_settings(TRANSIENT_DIR=self.transients.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.candidate = Candidate.objects.create(ra=10.0, dec=20.0, discovery_datetime=timezone.now())

    def alert_file(self, name, age_s):
        path = os.path.join(self.transients.name, "json", name)
        open(path, "w").close()
        os.utime(path, (time.time() - age_s, time.time() - age_s))

    def test_all_well(self):
        self.alert_file("have.json", 3600)
        CandidateAlert.objects.create(candidate=self.candidate, filename="have.json")
        cache.set(health.INGEST_LAST_RUN_KEY, time.time())

        response = self.client.get("/health/")

        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()["checks"]["archiver"]["skipped"], "no alert database login")

    def test_failures_are_reported(self):
        self.alert_file("have.json", 3600)
        self.alert_file("missed.json", 3600)
        self.alert_file("arriving.json", 60)  # may still be on its way
        self.alert_file("ancient.json", 30 * 86400)  # outside the lookback
        CandidateAlert.objects.create(candidate=self.candidate, filename="have.json")
        # Work waiting, and the worker hasn't done anything for hours.
        with override_settings(TASKS=QUEUE), self.captureOnCommitCallbacks(execute=True):
            from candidates.tasks import run_forced_photometry
            run_forced_photometry.enqueue(self.candidate.id)
        DBTaskResult.objects.update(finished_at=None)
        DBTaskResult.objects.create(
            task_path="x", args_kwargs={}, queue_name="default", backend_name="default",
            status=ResultStatus.SUCCEEDED, finished_at=timezone.now() - timedelta(hours=3),
        )

        response = self.client.get("/health/")

        self.assertEqual(response.status_code, 503)
        checks = response.json()["checks"]
        self.assertEqual(
            {name: c["ok"] for name, c in checks.items()},
            {"database": True, "scheduler": False, "worker": False, "ingest": False, "archiver": True},
        )
        self.assertEqual(checks["ingest"]["examples"], ["missed.json"])
        self.assertEqual(checks["worker"]["waiting"], 1)

        metrics = self.client.get("/health/metrics").content.decode()
        self.assertIn("cast_up 0\n", metrics)
        self.assertIn('cast_check_ok{check="ingest"} 0\n', metrics)
        self.assertIn("cast_alerts_not_ingested 1\n", metrics)

    def test_a_broken_check_fails_without_breaking_the_others(self):
        with override_settings(TRANSIENT_DIR="/nonexistent"):
            report = health.run_checks()
        self.assertFalse(report["checks"]["ingest"]["ok"])
        self.assertIn("FileNotFoundError", report["checks"]["ingest"]["error"])
        self.assertTrue(report["checks"]["database"]["ok"])
