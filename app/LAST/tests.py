import os
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from LAST.utils import approximate_sunset, current_observing_night


@patch("LAST.views.current_observing_night", return_value="2026-03-20")
@patch("LAST.views.plot_fields")
class ObservedFieldsPlotViewTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("observer"))
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.plots = os.path.join(media.name, "LAST", "plots")
        os.makedirs(self.plots)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def add_plot(self, night, drawn_at):
        path = os.path.join(self.plots, f"{night}.png")
        open(path, "wb").close()
        os.utime(path, (drawn_at.timestamp(), drawn_at.timestamp()))

    def page(self, night=None):
        return self.client.get(reverse("LAST:observed-fields"), {"night": night} if night else {})

    def image(self, night):
        return self.client.get(reverse("LAST:observed-fields-image", args=[night]))

    def test_page_shows_a_spinner_and_never_draws(self, plot_fields, _):
        response = self.page("2026-03-12")
        self.assertContains(response, "spinner-border")
        self.assertContains(response, reverse("LAST:observed-fields-image", args=["2026-03-12"]))
        self.assertNotContains(response, "<img src=\"/data/LAST")
        plot_fields.assert_not_called()

    def test_image_is_drawn_when_missing(self, plot_fields, _):
        plot_fields.side_effect = lambda date_str: self.add_plot(date_str, datetime.now(timezone.utc))
        self.assertContains(self.image("2026-03-12"), "/data/LAST/plots/2026-03-12.png")
        self.image("2026-03-12")
        plot_fields.assert_called_once_with(date_str="2026-03-12")

    def test_image_says_so_when_drawing_fails(self, plot_fields, _):
        plot_fields.side_effect = OSError("no database")
        with self.assertLogs("LAST.views", "ERROR"):
            response = self.image("2026-03-12")
        self.assertContains(response, "could not be drawn")
        self.assertNotContains(response, "<img")

    def test_current_night_is_shown_as_the_scheduler_drew_it(self, plot_fields, _):
        self.add_plot("2026-03-20", datetime.now(timezone.utc) - timedelta(minutes=6))
        response = self.page()
        self.assertContains(response, "/data/LAST/plots/2026-03-20.png")
        self.assertNotContains(response, "spinner-border")

    def test_old_plot_is_shown_while_it_is_updated(self, plot_fields, _):
        self.add_plot("2026-03-20", datetime.now(timezone.utc) - timedelta(minutes=20))
        response = self.page()
        self.assertContains(response, "/data/LAST/plots/2026-03-20.png")
        self.assertContains(response, "spinner-border")

    def test_past_night_is_final_only_if_drawn_after_it_ended(self, plot_fields, _):
        self.add_plot("2026-03-12", datetime(2026, 3, 13, 8, tzinfo=timezone.utc))
        self.assertNotContains(self.page("2026-03-12"), "spinner-border")
        self.add_plot("2026-03-12", datetime(2026, 3, 12, 22, tzinfo=timezone.utc))
        self.assertContains(self.page("2026-03-12"), "spinner-border")

    def test_invalid_nights_are_not_found(self, plot_fields, _):
        for night in ("2026-02-31", "2026-3-2", "tonight"):
            self.assertEqual(self.page(night).status_code, 404)
            self.assertEqual(self.image(night).status_code, 404)


class CurrentObservingNightTests(TestCase):
    def test_night_changes_at_sunset(self):
        sunset = approximate_sunset(datetime(2026, 12, 16))
        self.assertEqual((sunset.hour, sunset.day), (14, 16))
        with patch("LAST.utils.datetime", wraps=datetime) as clock:
            clock.utcnow.return_value = sunset - timedelta(minutes=1)
            self.assertEqual(current_observing_night(), "2026-12-15")
            clock.utcnow.return_value = sunset + timedelta(minutes=1)
            self.assertEqual(current_observing_night(), "2026-12-16")
