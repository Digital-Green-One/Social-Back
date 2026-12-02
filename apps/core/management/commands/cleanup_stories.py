
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.stories.models import STORY_LIFETIME, Story


class Command(BaseCommand):
    help = 'Delete expired stories (and their media files). Run periodically, e.g. hourly via cron.'

    def handle(self, *args, **opts):
        expired = Story.objects.filter(created_at__lt=timezone.now() - STORY_LIFETIME)
        n = 0
        for s in expired:  # per-instance so the post_delete signal removes the file
            s.delete()
            n += 1
        self.stdout.write(f'Deleted {n} expired stories.')
