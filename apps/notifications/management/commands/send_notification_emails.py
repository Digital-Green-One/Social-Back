from django.core.management.base import BaseCommand

from apps.core.mail import mail_enabled
from apps.notifications.digest import send_digests


class Command(BaseCommand):
    help = ('Email a digest of unread notifications and messages to people who have not read them in the app. '
            'Run it every few minutes (cron, or the compose `mailer` service). Sends nothing until email credentials are set.')

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='count who would get an email, send nothing, change nothing')
        parser.add_argument('--limit', type=int, default=500, help='most emails in one run (default 500)')

    def handle(self, *args, **opts):
        if not mail_enabled() and not opts['dry_run']:
            self.stdout.write('Email is not set up (set EMAIL_HOST, EMAIL_HOST_USER and EMAIL_HOST_PASSWORD): nothing sent.')
            return
        r = send_digests(limit=opts['limit'], dry_run=opts['dry_run'])
        verb = 'would send' if opts['dry_run'] else 'sent'
        self.stdout.write(f"{verb} {r.get('sent', 0)}, nothing to say for {r.get('skipped', 0)}, failed {r.get('failed', 0)}")
