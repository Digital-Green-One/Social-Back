from django.core.management.base import BaseCommand

from apps.fintech import orders
from apps.fintech.direct import sales


class Command(BaseCommand):
    help = ("Act on missed order deadlines: refund buyers when the seller never shipped, pay sellers when the buyer never answered (practice wallet), "
            "remind buyers once (FINTECH_DIRECT_REMIND_HOURS) and close direct orders nobody claimed to pay (FINTECH_DIRECT_EXPIRE_DAYS). Safe to run any time.")

    def handle(self, *a, **o):
        reminded = sales.remind_unclaimed()        # first, so an order about to close still gets its one nudge in the same run only if it is not yet due
        self.stdout.write(f'{orders.apply_due()} order(s) settled, {reminded} buyer(s) reminded, {sales.expire_unclaimed()} unpaid direct order(s) closed.')
