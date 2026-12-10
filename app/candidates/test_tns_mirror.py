from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psycopg
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from tns_mirror_client import MirrorUnavailable

from candidates.models import Candidate
from candidates.services import tns_mirror

CONFIG = {
    "host": "mirror.invalid", "port": 5434, "dbname": "tnsdb",
    "user": "reader", "password": "p@ss w'rd\\", "match_radius_arcsec": 3.0,
}


@override_settings(TNS_MIRROR=CONFIG)
class TnsMirrorTests(TestCase):
    def setUp(self):
        self.mirror = MagicMock()
        self.mirror.__enter__.return_value = self.mirror
        patcher = patch("candidates.services.tns_mirror.TnsMirror", return_value=self.mirror)
        self.client_class = patcher.start()
        self.addCleanup(patcher.stop)
        self.mirror_has("AT2026abc")

    def mirror_has(self, name):
        self.mirror.nearest.return_value = SimpleNamespace(name=name) if name else None

    def candidate(self, ra=10.0, dec=20.0, tns_name=None):
        return Candidate.objects.create(
            ra=ra, dec=dec, tns_name=tns_name, discovery_datetime=timezone.now()
        )

    def sync(self, **options):
        out = StringIO()
        call_command("sync_tns_names", stdout=out, stderr=out, **options)
        return out.getvalue()

    def test_bare_name(self):
        for given, expected in [
            ("AT2026abc", "2026abc"), ("SN 2017cgf", "2017cgf"),
            ("2026abc", "2026abc"), ("FRB20200120E", "20200120E"),
        ]:
            self.assertEqual(tns_mirror.bare_name(given), expected)

    def test_password_survives_the_connection_string(self):
        tns_mirror.open_mirror()
        dsn = self.client_class.call_args.kwargs["dsn"]
        self.assertEqual(psycopg.conninfo.conninfo_to_dict(dsn)["password"], CONFIG["password"])

    def test_out_of_range_ra_is_wrapped(self):
        for stored, asked in [(374.0, 14.0), (-0.5, 359.5)]:
            tns_mirror.lookup_name(self.mirror, stored, 5.0)
            self.assertAlmostEqual(self.mirror.nearest.call_args.args[0], asked)

    def test_ingest_names_candidate_and_later_save_keeps_it(self):
        candidate = self.candidate()
        tns_mirror.try_add_tns_name(candidate)
        candidate.save()
        candidate.refresh_from_db()
        self.assertEqual(candidate.tns_name, "2026abc")

    def test_ingest_survives_mirror_failure(self):
        for error in (MirrorUnavailable("down"), psycopg.OperationalError("gone"), ValueError("bad")):
            self.mirror.nearest.side_effect = error
            candidate = self.candidate()
            tns_mirror.try_add_tns_name(candidate)
            self.assertIsNone(candidate.tns_name)

    @override_settings(TNS_MIRROR={})
    def test_unconfigured_is_off(self):
        tns_mirror.try_add_tns_name(self.candidate())
        self.assertIn("nothing to do", self.sync())
        self.client_class.assert_not_called()

    def test_sync_names_only_the_unnamed(self):
        blank, named = self.candidate(tns_name=""), self.candidate(ra=50, tns_name="2020old")
        self.assertIn("considered=1 named=1", self.sync())
        blank.refresh_from_db()
        named.refresh_from_db()
        self.assertEqual((blank.tns_name, named.tns_name), ("2026abc", "2020old"))

    def test_no_match_leaves_unnamed(self):
        self.mirror_has(None)
        self.candidate()
        self.assertIn("considered=1 named=0", self.sync())

    def test_name_set_meanwhile_wins(self):
        candidate = self.candidate(tns_name="2026new")
        self.assertFalse(tns_mirror.set_name_if_unnamed(candidate.id, "2026abc"))
        candidate.refresh_from_db()
        self.assertEqual(candidate.tns_name, "2026new")

    def test_compare_and_dry_run_write_nothing(self):
        unnamed = self.candidate()
        self.candidate(tns_name="2026abc")
        self.candidate(tns_name="2020old")
        self.assertIn("named=1 skipped=0 same=1 changed=1 missing=0", self.sync(compare=True))
        self.assertIn("considered=1 named=1", self.sync(dry_run=True))
        unnamed.refresh_from_db()
        self.assertIsNone(unnamed.tns_name)

    def test_one_bad_coordinate_does_not_stop_the_sweep(self):
        self.candidate()
        self.candidate()
        self.mirror.nearest.side_effect = [ValueError("dec"), SimpleNamespace(name="AT2026abc")]
        self.assertIn("considered=2 named=1 skipped=1", self.sync())

    def test_sync_fails_loudly_when_mirror_is_down(self):
        self.mirror.meta.side_effect = MirrorUnavailable("down")
        with self.assertRaises(CommandError):
            self.sync()
