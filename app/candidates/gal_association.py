"""Host galaxies from GLADE+, read from the catsHTM catalog tree with catsHTM-py.

catsHTM splits the sky into triangles ("trixels") and keeps each one's galaxies in its own
HDF5 dataset, so a cone search reads only the trixels it touches.

catsHTM carries no text columns, so galaxy names come from a separate SQLite file, keyed on
GLADE's own row number. `manage.py build_glade_names` makes it; without it, names fall back
to the PGC or GLADE number.
"""
import logging
import sqlite3
from pathlib import Path
from typing import NamedTuple

import catsHTM
import numpy as np
from catsHTM import registry
from django.conf import settings

logger = logging.getLogger(__name__)

# Columns of a galaxy's row. RA/Dec are in radians.
COL_RA, COL_DEC, COL_GLADE_NO, COL_PGC = 0, 1, 2, 3
COL_Z_HELIO, COL_D_L, COL_DIST_FLAG = 22, 27, 29

CATALOG = "GLADEplus"
INDEX_FILE = f"{CATALOG}_htm.hdf5"

# GLADE+ files sit directly in GLADE_PLUS_DIR, not in a GLADEplus/ folder under it as
# catsHTM-py expects by default.
registry.register(
    registry.Catalog(
        name=CATALOG,
        cat_dir=".",
        columns={"ra": COL_RA, "dec": COL_DEC, "pgc": COL_PGC, "z_helio": COL_Z_HELIO,
                 "d_l": COL_D_L, "dist_flag": COL_DIST_FLAG},
    )
)

# GLADE's dist_flag: where its redshift and distance come from.
DIST_FLAG_NONE = 0  # it has neither
DIST_FLAG_PHOTOMETRIC = 1  # 2 is a measured distance, 3 a spectroscopic redshift


def _unit_vectors(lon, lat):
    return np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=-1)


def find_nearest_galaxy(ra: float, dec: float, radius_arcsec: float):
    """Catalog row of the nearest GLADE+ galaxy within the radius, or None."""
    catalog_dir = str(settings.GLADE_PLUS_DIR)
    # catsHTM-py reads a missing index as empty, and keeps that for the life of the process;
    # check first, so an unmounted catalog is an error and not "no galaxy" until a restart.
    if not (Path(catalog_dir) / INDEX_FILE).is_file():
        raise FileNotFoundError(f"No GLADE+ catalog index in {catalog_dir}")
    galaxies, _, _ = catsHTM.cone_search(
        CATALOG, np.radians(ra % 360), np.radians(dec), radius_arcsec, catalogs_dir=catalog_dir
    )
    if galaxies.ndim < 2 or not len(galaxies):
        return None
    # Chord length, not the dot product: the latter has no precision at arcseconds.
    target = _unit_vectors(np.radians(ra), np.radians(dec))
    chords = np.linalg.norm(_unit_vectors(galaxies[:, COL_RA], galaxies[:, COL_DEC]) - target, axis=1)
    return galaxies[chords.argmin()]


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
