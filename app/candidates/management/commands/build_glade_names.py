import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

# GLADE+.txt, whitespace-separated: GLADE number, PGC number, then these names in order.
NAME_COLUMNS = ["GWGC", "HyperLEDA", "2MASS", "wiseX", "SDSS-DR16Q"]
FIRST_NAME_COLUMN = 2


def read_names(lines):
    """(GLADE number, first name available) of each galaxy that has a name."""
    for line in lines:
        fields = line.split(maxsplit=FIRST_NAME_COLUMN + len(NAME_COLUMNS))
        for catalog, name in zip(NAME_COLUMNS, fields[FIRST_NAME_COLUMN:]):
            if name != "null":
                yield int(fields[0]), f"{name} ({catalog})"
                break


class Command(BaseCommand):
    help = "Build the galaxy-name lookup from the GLADE+ text catalog. Needed once."

    def add_arguments(self, parser):
        parser.add_argument(
            'source', nargs='?',
            default=str(settings.BASE_DIR / 'large_files' / 'catalogs' / 'GLADE_for_CAST.txt'),
        )

    def handle(self, *args, **options):
        source = Path(options['source'])
        if not source.exists():
            raise CommandError(f"GLADE+ catalog not found: {source}")

        target = Path(settings.GLADE_NAMES_DB)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Built aside, then swapped in whole: ingest may be reading the old one.
        building = target.with_name(target.name + '.tmp')
        building.unlink(missing_ok=True)

        connection = sqlite3.connect(building)
        try:
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("CREATE TABLE names (glade_no INTEGER PRIMARY KEY, name TEXT NOT NULL)")
            with source.open(encoding='utf-8', errors='replace') as lines:
                connection.executemany("INSERT INTO names VALUES (?, ?)", read_names(lines))
            connection.commit()
            count = connection.execute("SELECT count(*) FROM names").fetchone()[0]
        finally:
            connection.close()
        if not count:
            building.unlink()
            raise CommandError(f"No galaxy names in {source}")
        building.replace(target)
        self.stdout.write(self.style.SUCCESS(f"{count} galaxy names in {target}"))
