"""Host galaxies from GLADE+, read from the catsHTM catalog tree.

catsHTM splits the sky into triangles ("trixels"). An index file lists them all, each with
the three great circles that bound it; the galaxies of one trixel are one HDF5 dataset. So a
search works out which trixels it touches and reads only those.

catsHTM carries no text columns, so galaxy names come from a separate SQLite file, keyed on
GLADE's own row number. `manage.py build_glade_names` makes it; without it, names fall back
to the PGC or GLADE number.
"""
import logging
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import h5py
import numpy as np
from django.conf import settings

logger = logging.getLogger(__name__)

# Rows of the trixel index: one column per trixel, whose 1-based position is the trixel's ID.
INDEX_FIRST_CHILD = 2  # NaN on a leaf; only leaves hold sources
INDEX_POLES_LON = slice(6, 12, 2)
INDEX_POLES_LAT = slice(7, 13, 2)
INDEX_SOURCE_COUNT = 12

# Rows of a trixel's sources: one column per galaxy. RA/Dec are in radians.
COL_RA, COL_DEC, COL_GLADE_NO, COL_PGC = 0, 1, 2, 3
COL_Z_HELIO, COL_D_L, COL_DIST_FLAG = 22, 27, 29

# The index is single precision; widen searches by more than its rounding.
POLE_TOLERANCE = 1e-6
TRIXELS_PER_FILE = 100

# GLADE's dist_flag: where its redshift and distance come from.
DIST_FLAG_NONE = 0  # it has neither
DIST_FLAG_PHOTOMETRIC = 1  # 2 is a measured distance, 3 a spectroscopic redshift


def _unit_vectors(lon, lat):
    return np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=-1)


@lru_cache(maxsize=1)
def _load_index(catalog_dir: str):
    """(trixel IDs, bounding poles as [edge, trixel, xyz]) of every trixel with sources."""
    with h5py.File(Path(catalog_dir) / "GLADEplus_htm.hdf5", "r", locking=False) as index_file:
        index = index_file["GLADEplus_HTM"][()].astype(float)
    has_sources = np.isnan(index[INDEX_FIRST_CHILD]) & (index[INDEX_SOURCE_COUNT] > 0)
    poles = _unit_vectors(
        index[INDEX_POLES_LON][:, has_sources], index[INDEX_POLES_LAT][:, has_sources]
    )
    return np.flatnonzero(has_sources) + 1, poles


def _read_trixel(catalog_dir: str, trixel_id: int):
    file_id = trixel_id // TRIXELS_PER_FILE * TRIXELS_PER_FILE
    path = Path(catalog_dir) / f"GLADEplus_htm_{file_id:06d}.hdf5"
    with h5py.File(path, "r", locking=False) as trixel_file:
        return trixel_file[f"htm_{trixel_id:06d}"][()]


def find_nearest_galaxy(ra: float, dec: float, radius_arcsec: float):
    """Catalog column of the nearest GLADE+ galaxy within the radius, or None."""
    catalog_dir = str(settings.GLADE_PLUS_DIR)
    trixel_ids, poles = _load_index(catalog_dir)
    target = _unit_vectors(np.radians(ra), np.radians(dec))
    radius = np.radians(radius_arcsec / 3600)

    # Inside a trixel means on the inner side of all three edges. Allowing for the radius may
    # let in a neighbor needlessly, but never leaves one out.
    touched = (poles @ target >= -np.sin(radius) - POLE_TOLERANCE).all(axis=0)

    best, best_chord = None, 2 * np.sin(radius / 2)
    for trixel_id in trixel_ids[touched]:
        galaxies = _read_trixel(catalog_dir, trixel_id)
        # Chord length, not the dot product: the latter has no precision at arcseconds.
        chords = np.linalg.norm(_unit_vectors(galaxies[COL_RA], galaxies[COL_DEC]) - target, axis=1)
        nearest = chords.argmin()
        if chords[nearest] <= best_chord:
            best, best_chord = galaxies[:, nearest], chords[nearest]
    return best


def _galaxy_name(galaxy) -> str:
    glade_no = int(galaxy[COL_GLADE_NO])
    names_path = Path(settings.GLADE_NAMES_DB)
    if names_path.exists():
        try:
            connection = sqlite3.connect(f"file:{names_path}?mode=ro&immutable=1", uri=True)
            try:
                row = connection.execute(
                    "SELECT name FROM names WHERE glade_no = ?", (glade_no,)
                ).fetchone()
            finally:
                connection.close()
            if row:
                return row[0]
        except sqlite3.Error as e:
            logger.warning("Cannot read galaxy names from %s: %s", names_path, e)
    if not np.isnan(galaxy[COL_PGC]):
        return f"PGC {int(galaxy[COL_PGC])}"
    return f"GLADE+ {glade_no}"


def _number_or_none(value) -> float | None:
    return None if np.isnan(value) else float(value)


class HostGalaxy(NamedTuple):
    name: str
    distance_mpc: float | None  # luminosity distance
    redshift: float | None
    redshift_photometric: bool | None  # None without a redshift


def associate_galaxy(ra, dec, radius=30.0) -> HostGalaxy | None:
    """
    The GLADE+ galaxy nearest to a position, or None if there is none within the radius.

    Parameters:
        ra (float): Right Ascension of the target in degrees.
        dec (float): Declination of the target in degrees.
        radius (float): Search radius in arcseconds.

    Raises OSError or KeyError if the catalog cannot be read: that is not "no galaxy".
    """
    galaxy = find_nearest_galaxy(ra, dec, radius)
    if galaxy is None:
        logger.info("No galaxy within %s arcsec of RA %s, Dec %s", radius, ra, dec)
        return None

    redshift = None
    if galaxy[COL_DIST_FLAG] != DIST_FLAG_NONE:
        redshift = _number_or_none(galaxy[COL_Z_HELIO])
    return HostGalaxy(
        name=_galaxy_name(galaxy),
        distance_mpc=_number_or_none(galaxy[COL_D_L]),
        redshift=redshift,
        redshift_photometric=(
            None if redshift is None else bool(galaxy[COL_DIST_FLAG] == DIST_FLAG_PHOTOMETRIC)
        ),
    )
