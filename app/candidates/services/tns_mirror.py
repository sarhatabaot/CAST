"""TNS names from our tns-mirror (a local Postgres copy of the TNS public catalog).

The mirror is an optional dependency of CAST, never a hard one: unconfigured means "off",
and an unreachable mirror must not break ingest.
"""
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass

import psycopg
from django.conf import settings
from django.db.models import Q
from psycopg.conninfo import make_conninfo
from tns_mirror_client import TnsMirror, TnsMirrorClientError

from candidates.models import Candidate

logger = logging.getLogger(__name__)

# What the mirror can raise: the client's own errors, plus psycopg's once connected.
MIRROR_ERRORS = (TnsMirrorClientError, psycopg.Error)

CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT_MS = 10_000
# The mirror syncs hourly; past a day something is wrong with it.
MAX_AGE_HOURS = 26

UNNAMED = Q(tns_name__isnull=True) | Q(tns_name="")

# The mirror says "AT2026abc"; CAST stores "2026abc", which is also what TNS URLs use.
_NAME_PREFIX = re.compile(r"^[A-Za-z]+\s*(?=\d{4})")


@dataclass
class NamingSummary:
    considered: int = 0
    named: int = 0  # had no name, mirror has one
    same: int = 0  # already named, mirror agrees
    changed: int = 0  # already named, mirror says otherwise (reported, never written)
    missing: int = 0  # already named, nothing in the mirror
    skipped: int = 0  # coordinates the mirror cannot be asked about


def is_configured() -> bool:
    return bool(settings.TNS_MIRROR.get("host"))


def open_mirror() -> TnsMirror:
    """A client for the configured mirror. It connects on first use; use as a context manager."""
    config = settings.TNS_MIRROR
    return TnsMirror(dsn=make_conninfo(
        host=config["host"],
        port=config["port"],
        dbname=config["dbname"],
        user=config["user"],
        password=config["password"],
        connect_timeout=CONNECT_TIMEOUT_S,
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
    ))


def bare_name(name: str) -> str:
    return _NAME_PREFIX.sub("", name.strip())


def lookup_name(mirror: TnsMirror, ra: float, dec: float) -> str | None:
    """Name of the nearest TNS object within the match radius, or None."""
    # Some stored RAs fall outside [0, 360), which the mirror's catalog never does.
    hit = mirror.nearest(ra % 360, dec, radius_arcsec=settings.TNS_MIRROR["match_radius_arcsec"])
    return bare_name(hit.name) if hit else None


def set_name_if_unnamed(candidate_id: int, name: str) -> bool:
    """Write the name unless one appeared meanwhile (e.g. from a TNS report just sent)."""
    return bool(Candidate.objects.filter(UNNAMED, pk=candidate_id).update(tns_name=name))


def try_add_tns_name(candidate) -> None:
    """Best-effort naming of one candidate during ingest."""
    if candidate.tns_name or not is_configured():
        return
    try:
        with open_mirror() as mirror:
            name = lookup_name(mirror, candidate.ra, candidate.dec)
    except (*MIRROR_ERRORS, ValueError) as e:
        logger.warning("TNS mirror lookup failed for candidate %s: %s", candidate.id, e)
        return
    if name and set_name_if_unnamed(candidate.id, name):
        # Later steps of ingest save this instance, so it must carry the name too.
        candidate.tns_name = name


def name_candidates(
    mirror: TnsMirror, candidates: Iterable[tuple[int, float, float, str | None]], *, write: bool
) -> NamingSummary:
    """Look up each ``(id, ra, dec, tns_name)``, naming the unnamed ones if ``write``."""
    summary = NamingSummary()
    for candidate_id, ra, dec, current in candidates:
        summary.considered += 1
        try:
            name = lookup_name(mirror, ra, dec)
        except ValueError as e:
            summary.skipped += 1
            logger.warning("Candidate %s skipped (ra=%s, dec=%s): %s", candidate_id, ra, dec, e)
            continue
        if not current:
            if name and (not write or set_name_if_unnamed(candidate_id, name)):
                summary.named += 1
        elif name is None:
            summary.missing += 1
            logger.info("Candidate %s is %s, not in the TNS mirror", candidate_id, current)
        elif name == current:
            summary.same += 1
        else:
            summary.changed += 1
            logger.info("Candidate %s is %s, TNS mirror says %s", candidate_id, current, name)
    return summary
