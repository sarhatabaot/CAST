import json
import os
import tempfile
from io import BytesIO, StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from candidates.models import Candidate, CandidateAlert, CandidateDataProduct
from candidates.services.parsing import parse_json_file


def alert(mag):
    return {"at_report": {
        "RA": {"value": 12.0}, "Dec": {"value": 34.0},
        "discovery_datetime": ["2026-12-16 20:46:59 UTC"],
        "non_detection": {"obsdate": ["2026-12-15 20:46:59 UTC"], "flux": 20.5},
        "photometry": {"photometry_group": {"flux": mag}},
    }, "last_report": {"mount": 1}}


class AlertContentTests(TestCase):
    def setUp(self):
        folders = tempfile.TemporaryDirectory()
        self.addCleanup(folders.cleanup)
        self.folder = os.path.join(folders.name, "json")
        os.makedirs(self.folder)
        settings = override_settings(
            MEDIA_ROOT=os.path.join(folders.name, "media"), TRANSIENT_DIR=folders.name
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.candidate = Candidate.objects.create(ra=12.0, dec=34.0, discovery_datetime=timezone.now())
        self.client.force_login(get_user_model().objects.create_superuser(
            "admin", "admin@example.com", "pass", first_name="Ada", last_name="Lovelace"
        ))

    def add(self, name, content=None):
        return CandidateAlert.objects.create(candidate=self.candidate, filename=name, content=content)

    def open_report(self):
        return self.client.post(
            reverse("candidates:tns_report_details", args=[self.candidate.id]), follow=True
        )

    def test_report_is_made_from_the_first_alert(self):
        self.add("first.json", alert(18.25))
        self.add("later.json", alert(17.75))
        response = self.open_report()
        self.assertContains(response, "18.25")
        self.assertNotContains(response, "17.75")

    def test_page_explains_why_there_is_no_report(self):
        self.assertContains(self.open_report(), "CAST has no alert for this candidate")
        self.add("first.json")
        self.assertContains(self.open_report(), "fill_alert_content")

    @patch("candidates.tns_utils._submit_tns_report")
    def test_nothing_is_sent_without_the_content(self, submit):
        self.add("first.json")
        self.client.post(reverse("candidates:send_tns_report", args=[self.candidate.id]))
        submit.assert_not_called()

    def test_download_is_made_from_the_database(self):
        later = self.add("/home/someone/later.json", alert(17.75))
        url = reverse("candidates:alert_json", args=[later.id])
        self.assertContains(
            self.client.get(reverse("candidates:candidate_detail", args=[self.candidate.id])), url
        )
        response = self.client.get(url)
        self.assertEqual(response.json(), alert(17.75))
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="later.json"')
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    @patch("candidates.services.identity.try_associate_host_galaxy")
    @patch("candidates.services.identity.update_candidate_cutouts")
    @patch("candidates.services.identity.queue_forced_photometry")
    def test_uploaded_alert_is_stored_whole(self, *_):
        self.client.post(reverse("candidates:upload"), {
            "file": SimpleUploadedFile("mine.json", json.dumps(alert(16.5)).encode()),
        })
        self.assertEqual(self.candidate.alert.get().content, alert(16.5))

    def test_nan_is_stored_as_null(self):
        file = BytesIO(json.dumps({**alert(18.0), "last_report": {"gal_dist": float("nan")}}).encode())
        file.name = "nan.json"
        stored = self.add("nan.json", parse_json_file(file).content)
        stored.refresh_from_db()
        self.assertEqual(stored.content["last_report"], {"gal_dist": None})

    def fill(self):
        out = StringIO()
        call_command("fill_alert_content", stdout=out)
        return out.getvalue()

    @override_settings(ALERT_SOURCE="database")
    def test_fill_from_the_database(self):
        first, unknown, done = self.add("/old/first.json"), self.add("unknown.json"), self.add("done.json", alert(1))
        table = {"first.json": alert(18.25)}
        with (
            patch("candidates.services.alert_database.connect", return_value=MagicMock()),
            patch("candidates.services.alert_database.fetch_alerts", side_effect=lambda _, names: [
                ContentFile(json.dumps(table[n]).encode(), name=n) for n in names if n in table]),
        ):
            self.assertIn("filled=1 not found=1", self.fill())
        for row, content in ((first, alert(18.25)), (unknown, None), (done, alert(1))):
            row.refresh_from_db()
            self.assertEqual(row.content, content)
        self.assertEqual(first.filename, "/old/first.json")

    @override_settings(ALERT_SOURCE="folder")
    def test_fill_from_the_folder_or_a_stored_file(self):
        first, uploaded = self.add("first.json"), self.add("uploaded.json")
        with open(os.path.join(self.folder, "first.json"), "w") as f:
            json.dump(alert(19.5), f)
        CandidateDataProduct.objects.create(
            candidate=self.candidate, data_product_type="json", name="uploaded.json",
            datafile=ContentFile(json.dumps(alert(15.5)).encode(), name="uploaded.json"),
        )
        self.assertIn("filled=2 not found=0", self.fill())
        first.refresh_from_db(); uploaded.refresh_from_db()
        self.assertEqual((first.content, uploaded.content), (alert(19.5), alert(15.5)))
