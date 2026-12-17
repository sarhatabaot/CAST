from unittest.mock import patch

import requests
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone

from candidates import tns_utils
from candidates.models import Candidate
from cast import metrics


def broken_view(request):
    raise RuntimeError("broken")


urlpatterns = [
    path("broken/", broken_view, name="broken"),
    path("fine/", lambda request: HttpResponse("ok"), name="fine"),
    path("health/", lambda request: HttpResponse("ok"), name="health"),
]


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class MetricsTestCase(TestCase):
    def setUp(self):
        metrics._redis.cache_clear()
        self.addCleanup(metrics._redis.cache_clear)
        metrics._local.clear()
        self.addCleanup(metrics._local.clear)

    def assertMetric(self, line):
        self.assertIn(line + "\n", metrics.to_prometheus())


@override_settings(
    ROOT_URLCONF="cast.test_metrics", MIDDLEWARE=["cast.metrics.MetricsMiddleware"]
)
class RequestMetricsTests(MetricsTestCase):
    def test_requests_are_counted_by_view(self):
        self.client.raise_request_exception = False
        self.assertMetric("cast_http_errors_total 0")
        self.client.get("/fine/")
        self.client.get("/fine/")
        self.client.get("/broken/")
        self.client.get("/health/")

        self.assertMetric('cast_http_requests_total{view="fine",status="2xx"} 2')
        self.assertMetric('cast_http_requests_total{view="fine",status="5xx"} 0')
        self.assertMetric('cast_http_requests_total{view="broken",status="5xx"} 1')
        self.assertMetric("cast_http_errors_total 1")
        self.assertNotIn('view="health"', metrics.to_prometheus())

    def test_durations_are_a_cumulative_histogram(self):
        for seconds in (0.05, 0.1, 2, 100):
            metrics.count_request("slow", 200, seconds)
        name = "cast_http_request_duration_seconds"
        for le, count in {"0.1": 2, "0.3": 2, "1": 2, "3": 3, "10": 3, "30": 3, "+Inf": 4}.items():
            self.assertMetric(f'{name}_bucket{{view="slow",le="{le}"}} {count}')
        self.assertMetric(f'{name}_sum{{view="slow"}} 102.1500')
        self.assertMetric(f'{name}_count{{view="slow"}} 4')

    def test_a_page_still_works_when_counting_fails(self):
        with patch("cast.metrics._redis", side_effect=ConnectionError), self.assertLogs("cast.metrics"):
            self.assertEqual(self.client.get("/fine/").status_code, 200)


class MetricsPageTests(MetricsTestCase):
    def test_only_direct_requests_get_the_metrics(self):
        response = self.client.get("/health/metrics")
        self.assertContains(response, "cast_up ")
        self.assertContains(response, "cast_http_errors_total 0\n")
        proxied = self.client.get("/health/metrics", headers={"X-Forwarded-For": "192.0.2.1"})
        self.assertEqual(proxied.status_code, 404)

    def test_unknown_addresses_are_counted_together(self):
        self.client.get("/no-such-page/")
        self.client.get("/another/")
        self.assertMetric('cast_http_requests_total{view="none",status="4xx"} 2')


class TNSReportMetricsTests(MetricsTestCase):
    def send(self, **kwargs):
        candidate = Candidate.objects.create(ra=10.0, dec=20.0, discovery_datetime=timezone.now())
        with (
            patch.object(tns_utils, "tns_report_details", return_value={}),
            patch.object(tns_utils, "_process_tns_feedback"),
            patch.object(tns_utils, "_submit_tns_report", return_value="1", **kwargs),
            patch.object(tns_utils, "_wait_for_tns_reply", return_value=self.reply),
        ):
            tns_utils.send_tns_report(candidate, "Ada", "Lovelace")

    def test_each_outcome_is_counted(self):
        self.reply = {"status": "success", "feedback": {}}
        self.send()
        with self.assertRaises(requests.ConnectionError):
            self.send(side_effect=requests.ConnectionError)
        with self.assertRaises(tns_utils.TNSReportRefused):
            self.send(side_effect=tns_utils.TNSReportRefused("no"))
        self.reply = {"status": "failed", "feedback": {}}
        with self.assertRaises(tns_utils.TNSReportRejected):
            self.send()
        for outcome in metrics.TNS_OUTCOMES:
            self.assertMetric(f'cast_tns_reports_total{{outcome="{outcome}"}} 1')
