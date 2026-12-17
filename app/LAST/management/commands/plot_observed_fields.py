from django.core.management.base import BaseCommand

from LAST.utils import current_observing_night, plot_fields


class Command(BaseCommand):
    help = (
        "Draw the observed-fields map of the current night, so the page only has to show it. "
        "Scheduled every 5 minutes."
    )

    def add_arguments(self, parser):
        parser.add_argument('--night', help="Draw this night instead (YYYY-MM-DD).")

    def handle(self, *args, **options):
        night = options['night'] or current_observing_night()
        plot_fields(date_str=night)
        self.stdout.write(self.style.SUCCESS(f"Drew the observed fields of {night}."))
