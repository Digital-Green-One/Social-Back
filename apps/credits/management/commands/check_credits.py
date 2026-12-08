from django.core.management.base import BaseCommand, CommandError

from apps.credits import ledger


class Command(BaseCommand):
    help = "Check that every credit balance equals the sum of its ledger entries."

    def handle(self, *a, **o):
        bad = ledger.mismatches()
        for b in bad:
            self.stderr.write(f"user {b['user_id']}: balance {b['balance']} but entries add up to {b['total']}")
        if bad:
            raise CommandError(f'{len(bad)} account(s) do not reconcile')
        self.stdout.write('All credit balances reconcile.')
