"""Scale probe: load a large synthetic dataset, then time the hot endpoints and count their queries.

    DB_NAME=hubbly_bench python manage.py migrate && DB_NAME=hubbly_bench python manage.py bench_scale

Safety: it bulk-inserts tens of thousands of rows, so it refuses to run unless the database name contains
"bench" or "scratch" (never your real data). Results are in docs/PERFORMANCE.md.
"""
import logging
import random
import statistics
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.friends.models import Friendship
from apps.marketplace.models import Listing
from apps.posts.models import Comment, Post, Reaction

PROBES = [
    ('feed (first page)', '/api/posts/feed/'),
    ('explore', '/api/posts/explore/'),
    ('search (people+posts+listings)', '/api/search/?q=gadget'),
    ('marketplace list', '/api/marketplace/listings/'),
    ('marketplace filtered', '/api/marketplace/listings/?category=Books&min_price=10&max_price=400&q=Item'),
    ('friend suggestions', '/api/friends/suggestions/'),
    ('notifications', '/api/notifications/'),
]


class Command(BaseCommand):
    help = 'Load synthetic data into a scratch database and time the hot endpoints.'

    def add_arguments(self, parser):
        parser.add_argument('--users', type=int, default=2000)
        parser.add_argument('--posts', type=int, default=30000)
        parser.add_argument('--runs', type=int, default=30)

    def handle(self, *args, **o):
        db = str(connection.settings_dict['NAME']).lower()
        if not any(word in db for word in ('bench', 'scratch')):
            raise CommandError(f'Refusing to run on database "{db}": its name must contain "bench" or "scratch".')
        settings.ALLOWED_HOSTS.append('testserver')
        logging.getLogger('apps.access').setLevel(logging.WARNING)  # keep the report readable
        me = self.seed(o['users'], o['posts'])
        client = APIClient()
        client.force_authenticate(me)
        self.stdout.write(f'\n{connection.vendor}: {Post.objects.count()} posts, {Comment.objects.count()} comments, '
                          f'{Reaction.objects.count()} reactions, {User.objects.count()} users\n')
        self.stdout.write('| endpoint | p50 ms | p95 ms | queries |\n|---|---:|---:|---:|')
        for label, url in PROBES:
            times, queries = [], 0
            for _ in range(o['runs']):
                with CaptureQueriesContext(connection) as ctx:
                    t = time.perf_counter()
                    r = client.get(url)
                    times.append((time.perf_counter() - t) * 1000)
                queries = len(ctx)
                if r.status_code != 200:
                    raise CommandError(f'{url} -> {r.status_code}')
            times.sort()
            self.stdout.write(f'| {label} | {statistics.median(times):.1f} | {times[int(len(times) * 0.95) - 1]:.1f} | {queries} |')

    def seed(self, n_users, n_posts):
        if User.objects.filter(username='bench0').exists():
            return User.objects.get(username='bench0')
        rnd = random.Random(1)
        User.objects.bulk_create([User(username=f'bench{i}', email=f'bench{i}@example.com', first_name='Bench', last_name=str(i))
                                  for i in range(n_users)])
        users = list(User.objects.filter(username__startswith='bench'))
        me = next(u for u in users if u.username == 'bench0')
        Post.objects.bulk_create([Post(author=rnd.choice(users), content=f'post {i} gadget review',
                                       privacy=rnd.choice(['public', 'public', 'friends'])) for i in range(n_posts)], batch_size=2000)
        friends = {rnd.choice(users[1:]).pk for _ in range(600)}
        Friendship.objects.bulk_create([Friendship(user1_id=min(me.pk, f), user2_id=max(me.pk, f)) for f in friends])
        ids = list(Post.objects.values_list('id', flat=True))
        Reaction.objects.bulk_create([Reaction(user=rnd.choice(users), post_id=rnd.choice(ids), type=rnd.choice(['like', 'like', 'love', 'haha']))
                                      for _ in range(n_posts * 2)], ignore_conflicts=True, batch_size=5000)
        Comment.objects.bulk_create([Comment(author=rnd.choice(users), post_id=rnd.choice(ids), content='nice')
                                     for _ in range(int(n_posts * 1.3))], batch_size=5000)
        listings = list(Post.objects.filter(privacy='public')[:n_posts // 10])
        for p in listings:
            p.kind = Post.LISTING
        Post.objects.bulk_update(listings, ['kind'])
        Listing.objects.bulk_create([Listing(post=p, title=f'Item {p.pk}', price=rnd.randint(5, 900), category=rnd.choice(Listing.CATEGORIES))
                                     for p in listings])
        return me
