from django.core.management.base import BaseCommand, CommandError

from candidates.models import Candidate
from candidates.services.tns_mirror import (
    MAX_AGE_HOURS,
    MIRROR_ERRORS,
    UNNAMED,
    is_configured,
    name_candidates,
    open_mirror,
)


class Command(BaseCommand):
    help = "Name candidates from the TNS mirror. Existing names are never changed."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help="Report, write nothing.")
        parser.add_argument(
            '--compare', action='store_true',
            help="Also check already-named candidates against the mirror. Writes nothing.",
        )
        parser.add_argument('--limit', type=int, help="Only the newest N candidates.")

    def handle(self, *args, **options):
        if not is_configured():
            self.stdout.write(self.style.WARNING("TNS_MIRROR_HOST is not set; nothing to do."))
            return

        compare = options['compare']
        write = not (options['dry_run'] or compare)
        queryset = Candidate.objects.order_by('-id')
        if not compare:
            queryset = queryset.filter(UNNAMED)
        if options['limit'] is not None:
            queryset = queryset[:options['limit']]

        try:
            with open_mirror() as mirror:
                meta = mirror.meta()
                if not meta.is_fresh(max_age_hours=MAX_AGE_HOURS):
                    # Old names are still right; there are just newer ones we cannot see.
                    self.stderr.write(self.style.WARNING(f"TNS mirror is stale (age: {meta.age})."))
                rows = list(queryset.values_list('id', 'ra', 'dec', 'tns_name'))
                summary = name_candidates(mirror, rows, write=write)
        except MIRROR_ERRORS as e:
            raise CommandError(f"TNS mirror: {e}") from e

        report = (
            f"considered={summary.considered} named={summary.named} skipped={summary.skipped}"
        )
        if compare:
            report += f" same={summary.same} changed={summary.changed} missing={summary.missing}"
        self.stdout.write(self.style.SUCCESS(f"TNS names (write={write}): {report}"))
