from math import isclose

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from candidates.gal_association import associate_galaxy
from candidates.models import Candidate


def is_same_galaxy(candidate, galaxy) -> bool:
    """Whether a catalog galaxy is the host already recorded, judged by its numbers.

    Not by name: older rows may carry another catalog's name for the same galaxy.
    """
    if (candidate.dist_Mpc is None) != (galaxy.distance_mpc is None):
        return False
    if candidate.dist_Mpc is not None and not isclose(
        candidate.dist_Mpc, galaxy.distance_mpc, rel_tol=1e-3
    ):
        return False
    return (
        candidate.redshift is None
        or galaxy.redshift is None
        or isclose(candidate.redshift, galaxy.redshift, abs_tol=1e-5)
    )


class Command(BaseCommand):
    help = (
        "Find hosts for candidates without one, and fill in or label the redshift of those "
        "that have one. Safe to rerun; recorded host names and distances are never changed."
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help="Report, write nothing.")

    def handle(self, *args, **options):
        counts = {"hosts": 0, "redshifts": 0, "mismatched": 0}
        todo = Candidate.objects.filter(
            Q(host_galaxy__isnull=True) | Q(redshift_photometric__isnull=True)
        ).order_by('id')

        for candidate in list(todo):
            try:
                galaxy = associate_galaxy(candidate.ra, candidate.dec)
            except (OSError, KeyError) as e:
                raise CommandError(f"Cannot read the galaxy catalog: {e}") from e
            if galaxy is None:
                continue

            fields = {}
            if galaxy.redshift is not None:
                fields["redshift"] = galaxy.redshift
                fields["redshift_photometric"] = galaxy.redshift_photometric
            if not candidate.host_galaxy:
                fields["host_galaxy"] = galaxy.name
                fields["dist_Mpc"] = galaxy.distance_mpc
                counts["hosts"] += 1
            elif not is_same_galaxy(candidate, galaxy):
                counts["mismatched"] += 1
                continue
            elif fields:
                counts["redshifts"] += 1

            if fields and not options['dry_run']:
                Candidate.objects.filter(pk=candidate.pk).update(**fields)

        self.stdout.write(self.style.SUCCESS(
            f"Host galaxies (write={not options['dry_run']}): hosts added={counts['hosts']} "
            f"redshifts filled or labelled={counts['redshifts']} "
            f"skipped, different galaxy={counts['mismatched']}"
        ))
