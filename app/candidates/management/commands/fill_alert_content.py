import os

from django.conf import settings
from django.core.management.base import BaseCommand

from candidates.models import CandidateAlert, CandidateDataProduct
from candidates.services import alert_database
from candidates.services.parsing import load_content

BATCH = 500


class Command(BaseCommand):
    help = (
        "Fill in the content of alerts ingested before CAST kept it, from settings.ALERT_SOURCE or "
        "a stored JSON file. Needed once, and after importing a legacy database. Safe to rerun."
    )

    def handle(self, *args, **options):
        todo = list(
            CandidateAlert.objects.filter(content__isnull=True).exclude(filename=None)
            .order_by('-id').values_list('id', 'filename')
        )
        filled, not_found = 0, []
        for start in range(0, len(todo), BATCH):
            # Old rows have the full path the alert was read from
            batch = [(pk, os.path.basename(name)) for pk, name in todo[start:start + BATCH]]
            contents = self.read({name for _, name in batch})
            found = [
                CandidateAlert(id=pk, content=contents[name]) for pk, name in batch if name in contents
            ]
            CandidateAlert.objects.bulk_update(found, ['content'], batch_size=100)
            filled += len(found)
            not_found += [name for _, name in batch if name not in contents]
            if (start // BATCH) % 10 == 9:
                self.stdout.write(f"...{start + len(batch)} of {len(todo)}")

        self.stdout.write(self.style.SUCCESS(
            f"Alert content: filled={filled} not found={len(not_found)}"
        ))
        for name in not_found[:10]:
            self.stdout.write(f"  not found: {name}")

    def read(self, names):
        contents = {}
        if settings.ALERT_SOURCE == 'database':
            with alert_database.connect() as connection:
                for file in alert_database.fetch_alerts(connection, list(names)):
                    contents[file.name] = load_content(file.read())
        else:
            for name in names:
                try:
                    with open(os.path.join(settings.TRANSIENT_DIR, "json", name), 'rb') as f:
                        contents[name] = load_content(f.read())
                except FileNotFoundError:
                    pass

        # Uploaded alerts aren't in the source; older versions stored their files
        for name in names - contents.keys():
            product = CandidateDataProduct.objects.filter(
                data_product_type='json', name__endswith=name
            ).exclude(datafile='').first()
            if product:
                try:
                    with product.datafile.open('rb') as f:
                        contents[name] = load_content(f.read())
                except FileNotFoundError:
                    pass
        return contents
