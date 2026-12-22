import json

from django.core.management.base import BaseCommand, CommandError

from apps.notifications.jobs import run_all


class Command(BaseCommand):
    help = "Run the periodic jobs once (recurring orders, reminders, notifications...). Schedule every 5 minutes."

    def handle(self, *args, **options):
        result = run_all()
        self.stdout.write(json.dumps(result))
        if "failed" in result.values():
            raise CommandError("Some jobs failed; see the log.")
