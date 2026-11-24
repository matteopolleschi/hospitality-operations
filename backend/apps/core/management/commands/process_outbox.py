from django.core.management.base import BaseCommand

from apps.core.outbox import process_pending


class Command(BaseCommand):
    help = "Deliver pending outbox events to their adapters."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=100)

    def handle(self, *args, **options):
        count = process_pending(options["batch_size"])
        self.stdout.write(f"Processed {count} outbox event(s)")
