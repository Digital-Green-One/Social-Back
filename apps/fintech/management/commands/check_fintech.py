from django.core.management.base import BaseCommand, CommandError

from apps.fintech import ledger


class Command(BaseCommand):
    help = "Check the fintech ledger: balances equal their entries, every journal adds up to zero, and all balances add up to zero."

    def handle(self, *a, **o):
        bad = ledger.mismatches()
        for b in bad:
            self.stderr.write(str(b))
        if bad:
            raise CommandError(f'{len(bad)} problem(s) in the books')
        self.stdout.write('The books are consistent.')
