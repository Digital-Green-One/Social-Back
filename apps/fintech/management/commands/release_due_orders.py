from django.core.management.base import BaseCommand

from apps.fintech import orders


class Command(BaseCommand):
    help = "Act on missed order deadlines: refund buyers when the seller never shipped, pay sellers when the buyer never answered. Safe to run any time."

    def handle(self, *a, **o):
        self.stdout.write(f'{orders.apply_due()} order(s) settled.')
