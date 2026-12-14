import tempfile
from io import StringIO
from itertools import product
from pathlib import Path

import h5py
import numpy as np
from django.core.management import CommandError, call_command
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.utils import timezone

from candidates import gal_association
from candidates.gal_association import associate_galaxy
from candidates.models import Candidate
from candidates.services.enrichment import try_associate_host_galaxy

ARCSEC = 1 / 3600
OCTANTS = list(product([1, -1], repeat=3))

# ra, dec, GLADE number, PGC, z_helio, d_L, dist_flag
GALAXIES = [
    (10.0, 20.0, 1, 111, 0.1, 100.0, 1),  # photometric
    (30.0, 40.0, 2, np.nan, 0.2, 200.0, 3),  # spectroscopic
    (30.0, 40.0 + 10 * ARCSEC, 3, np.nan, 0.3, 300.0, 3),
    (359.9995, 5.0, 4, 444, 0.4, np.nan, 2),  # just west of RA 0
    (50.0, -30.0, 6, 666, 0.6, 600.0, 0),  # no usable redshift
    (200.0, 90.0 - 2 * ARCSEC, 5, 555, 0.5, 500.0, 3),  # at the pole
]


def octant_of(ra, dec):
    xyz = gal_association._unit_vectors(np.radians(ra), np.radians(dec))
    return tuple(1 if v >= 0 else -1 for v in xyz)


def write_catalog(directory):
    """A catsHTM tree whose trixels are the eight octants, each bounded by the axis planes."""
    index = np.zeros((13, 8), dtype=np.float32)
    index[2:6] = np.nan
    with h5py.File(directory / "GLADEplus_htm_000000.hdf5", "w") as data_file:
        for column, octant in enumerate(OCTANTS):
            x, y, z = octant
            index[6:12, column] = [
                0 if x > 0 else np.pi, 0, y * np.pi / 2, 0, 0, z * np.pi / 2,
            ]
            mine = [g for g in GALAXIES if octant_of(g[0], g[1]) == octant]
            index[12, column] = len(mine)
            table = np.full((35, len(mine)), np.nan)
            for i, (ra, dec, number, pgc, z_helio, d_l, flag) in enumerate(mine):
                table[[0, 1, 2, 3, 22, 27, 29], i] = [
                    np.radians(ra), np.radians(dec), number, pgc, z_helio, d_l, flag,
                ]
            data_file[f"htm_{column + 1:06d}"] = table
    with h5py.File(directory / "GLADEplus_htm.hdf5", "w") as index_file:
        index_file["GLADEplus_HTM"] = index


class GalaxyAssociationTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        write_catalog(self.dir)
        overrides = override_settings(GLADE_PLUS_DIR=self.dir, GLADE_NAMES_DB=self.dir / "names.sqlite3")
        overrides.enable()
        self.addCleanup(overrides.disable)

    def build_names(self, text):
        source = self.dir / "glade.txt"
        source.write_text(text)
        call_command("build_glade_names", str(source), stdout=StringIO())

    def test_photometric_redshift_is_labelled(self):
        self.assertEqual(associate_galaxy(10.0, 20.0), ("PGC 111", 100.0, 0.1, True))

    def test_measured_redshift_is_not_labelled(self):
        self.assertEqual(associate_galaxy(30.0, 40.0), ("GLADE+ 2", 200.0, 0.2, False))

    def test_nearest_wins(self):
        self.assertEqual(associate_galaxy(30.0, 40.0 + 9 * ARCSEC)[0], "GLADE+ 3")

    def test_radius_is_respected(self):
        self.assertIsNotNone(associate_galaxy(10.0, 20.0 + 29 * ARCSEC))
        self.assertIsNone(associate_galaxy(10.0, 20.0 + 31 * ARCSEC))

    def test_match_across_ra_zero_and_unwrapped_ra(self):
        for ra in (0.0005, 360.0005, -0.0005):
            self.assertEqual(associate_galaxy(ra, 5.0), ("PGC 444", None, 0.4, False))

    def test_match_across_the_pole(self):
        self.assertEqual(associate_galaxy(20.0, 90.0 - 2 * ARCSEC)[0], "PGC 555")

    def test_names_come_from_the_lookup(self):
        self.build_names("1 111 NGC1 5 null null null G 10 20\n2 null null null J12 null null G 30 40\n"
                         "3 null null null null null null G 30 40\n")
        self.assertEqual(associate_galaxy(10.0, 20.0)[0], "NGC1 (GWGC)")
        self.assertEqual(associate_galaxy(30.0, 40.0)[0], "J12 (2MASS)")
        self.assertEqual(associate_galaxy(30.0, 40.0 + 10 * ARCSEC)[0], "GLADE+ 3")

    def test_unreadable_names_do_not_lose_the_galaxy(self):
        (self.dir / "names.sqlite3").write_text("not a database")
        self.assertEqual(associate_galaxy(10.0, 20.0)[0], "PGC 111")

    def test_failed_names_build_keeps_the_old_one(self):
        self.build_names("1 111 NGC1 null null null null G\n")
        with self.assertRaises(CommandError):
            self.build_names("")
        self.assertEqual(associate_galaxy(10.0, 20.0)[0], "NGC1 (GWGC)")

    def test_unavailable_catalog_is_an_error_but_ingest_survives(self):
        candidate = Candidate.objects.create(ra=10.0, dec=20.0, discovery_datetime=timezone.now())
        with override_settings(GLADE_PLUS_DIR=self.dir / "missing"):
            with self.assertRaises(OSError):
                associate_galaxy(10.0, 20.0)
            try_associate_host_galaxy(candidate)
        self.assertIsNone(candidate.host_galaxy)
        # ...and a later attempt, with the catalog back, succeeds.
        try_associate_host_galaxy(candidate)
        candidate.refresh_from_db()
        self.assertEqual((candidate.host_galaxy, candidate.dist_Mpc), ("PGC 111", 100.0))

    def test_catalog_mounted_late_is_found(self):
        late = self.dir / "late"
        late.mkdir()
        with override_settings(GLADE_PLUS_DIR=late):
            with self.assertRaises(OSError):
                associate_galaxy(10.0, 20.0)
            write_catalog(late)
            self.assertEqual(associate_galaxy(10.0, 20.0)[0], "PGC 111")

    def test_redshift_glade_does_not_vouch_for_is_dropped(self):
        self.assertEqual(associate_galaxy(50.0, -30.0), ("PGC 666", 600.0, None, None))

    def backfill(self, **options):
        out = StringIO()
        call_command("backfill_host_galaxies", stdout=out, **options)
        return out.getvalue()

    def test_backfill(self):
        def make(ra, dec, **fields):
            return Candidate.objects.create(ra=ra, dec=dec, discovery_datetime=timezone.now(), **fields)

        hostless = make(10.0, 20.0)
        no_redshift = make(10.0, 20.0, host_galaxy="Old name", dist_Mpc=100.0)
        unlabelled = make(30.0, 40.0, host_galaxy="Other name", dist_Mpc=200.0, redshift=0.2)
        different = make(30.0, 40.0, host_galaxy="Someone else", dist_Mpc=999.0, redshift=0.9)
        empty_sky = make(100.0, -50.0)
        everyone = [hostless, no_redshift, unlabelled, different, empty_sky]

        def state():
            for c in everyone:
                c.refresh_from_db()
            return [(c.host_galaxy, c.dist_Mpc, c.redshift, c.redshift_photometric) for c in everyone]

        before = state()
        report = "hosts added=1 redshifts filled or labelled=2 skipped, different galaxy=1"
        self.assertIn(report, self.backfill(dry_run=True))
        self.assertEqual(state(), before)

        self.assertIn(report, self.backfill())
        after = [
            ("PGC 111", 100.0, 0.1, True),
            ("Old name", 100.0, 0.1, True),
            ("Other name", 200.0, 0.2, False),
            ("Someone else", 999.0, 0.9, None),
            (None, None, None, None),
        ]
        self.assertEqual(state(), after)
        self.backfill()
        self.assertEqual(state(), after)

    def test_redshift_label_is_shown(self):
        template = "candidates/partials/_candidate_details.html"
        for photometric, shown in [(True, True), (False, False), (None, False)]:
            candidate = Candidate(id=1, ra=1.0, dec=1.0, redshift=0.1, redshift_photometric=photometric)
            html = render_to_string(template, {"item": {"candidate": candidate}})
            self.assertIn("0.100000", html)
            self.assertEqual("(photometric)" in html, shown)
