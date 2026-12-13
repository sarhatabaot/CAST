from django.core.management.base import BaseCommand
from django_tasks import ResultStatus
from django_tasks.backends.database.models import DBTaskResult


class Command(BaseCommand):
    help = (
        "Put tasks left RUNNING back in the queue. A task stays RUNNING forever if its worker "
        "was stopped mid-task. Run only while no worker is running: the worker service runs it "
        "just before it starts."
    )

    def handle(self, *args, **options):
        requeued = DBTaskResult.objects.filter(status=ResultStatus.RUNNING).update(
            status=ResultStatus.NEW, started_at=None
        )
        self.stdout.write(f"Requeued {requeued} interrupted tasks.")
