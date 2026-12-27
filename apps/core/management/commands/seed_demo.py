"""Create demo users, friendships, posts, groups, listings, stories and chats.

Goes through the real API (APIClient) so counts, notifications and permissions are exactly what the
frontend will see. Demo password for every user: password123
"""
import io
import random

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand
from PIL import Image, ImageDraw
from rest_framework.test import APIClient

from apps.accounts.models import User

PASSWORD = 'password123'
PEOPLE = [
    ('alice', 'Alice', 'Johnson', 'Gadget lover. Always testing the next thing.', 'London', 'Northwind Labs'),
    ('bob', 'Bob', 'Martinez', 'Runner, cyclist, gear nerd.', 'Leeds', 'Peak Cycles'),
    ('carla', 'Carla', 'Singh', 'Home & kitchen finds. Honest reviews only.', 'Manchester', 'Freelance'),
    ('dev', 'Dev', 'Patel', 'Books, coffee and mechanical keyboards.', 'Bristol', 'Kite Software'),
    ('eva', 'Eva', 'Novak', 'Photographer. New in town.', 'Glasgow', 'Studio E'),
]

STAFF = [('moderator', 'Morgan', '(staff)', False), ('admin', 'Hubbly', 'Admin', True)]      # username, first, last, superuser


def art(title, c1, c2, size=(900, 600)):
    w, h = size
    img = Image.new('RGB', size)
    d = ImageDraw.Draw(img)
    for y in range(h):  # vertical gradient
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    for _ in range(6):  # soft shapes
        x, y, r = random.randint(0, w), random.randint(0, h), random.randint(40, 140)
        d.ellipse([x - r, y - r, x + r, y + r], outline=(255, 255, 255), width=3)
    d.text((24, h - 40), title, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=85)
    return SimpleUploadedFile(f'{title.lower().replace(" ", "-")}.jpg', buf.getvalue(), content_type='image/jpeg')


PALETTE = [((99, 102, 241), (168, 85, 247)), ((249, 115, 22), (239, 68, 68)), ((146, 64, 14), (217, 119, 6)),
           ((14, 165, 233), (20, 184, 166)), ((16, 185, 129), (59, 130, 246)), ((236, 72, 153), (244, 114, 182))]


def pic(title, i=0):
    return art(title, *PALETTE[i % len(PALETTE)])


class Command(BaseCommand):
    help = 'Populate the database with demo data (use --reset to delete previous demo users first).'

    def add_arguments(self, parser):
        parser.add_argument('--reset', action='store_true')

    def handle(self, *args, **opts):
        random.seed(7)
        names = [p[0] for p in PEOPLE]
        if opts['reset']:
            User.objects.filter(username__in=names).delete()
        # Before the check below, so a database seeded earlier gets the ones it lacks. An existing account is never changed.
        for username, first, last, superuser in STAFF:
            if not User.objects.filter(username__iexact=username).exists():
                User.objects.create_user(username=username, email=f'{username}@example.com', password=PASSWORD, first_name=first, last_name=last,
                                         is_staff=True, is_superuser=superuser, email_verified=True)
                self.stdout.write(f'Created {username}.')
        if User.objects.filter(username__in=names).exists():
            self.stdout.write('Demo users already exist. Use --reset to recreate.')
            return

        users, api = {}, {}
        for username, first, last, bio, city, work in PEOPLE:
            u = User.objects.create_user(username=username, email=f'{username}@example.com', password=PASSWORD,
                                         first_name=first, last_name=last, bio=bio, location=city, workplace=work, email_verified=True)
            users[username] = u
            api[username] = APIClient(SERVER_NAME='localhost')
            api[username].force_authenticate(u)
        for i, (name, c) in enumerate(api.items()):
            c.patch('/api/users/me/', {'avatar': pic(name, i), 'cover': art('cover', *PALETTE[i % 6], size=(1200, 400))}, format='multipart')

        def req(a, b, accept=True):
            r = api[a].post('/api/friends/requests/', {'user_id': users[b].pk}, format='json')
            if accept:
                api[b].post(f'/api/friends/requests/{r.data["request_id"]}/accept/')

        for a, b in [('alice', 'bob'), ('alice', 'carla'), ('bob', 'carla'), ('dev', 'carla')]:
            req(a, b)
        req('eva', 'alice', accept=False)   # pending, shows up in alice's requests
        req('dev', 'alice', accept=False)

        def post(u, content, privacy='public', media=(), **kw):
            r = api[u].post('/api/posts/', {'content': content, 'privacy': privacy, 'media': list(media), **kw}, format='multipart')
            assert r.status_code == 201, r.content
            return r.data['id']

        p1 = post('alice', 'Welcome to Hubbly! Share posts, review products and start a discussion. 👋', media=[pic('Welcome', 0)])
        p2 = post('bob', 'Ran my first half marathon today. Legs are jelly but worth it!', media=[pic('Finish line', 1), pic('Medal', 5)])
        p3 = post('carla', 'Sunday kitchen reset done. A good knife changes everything.', 'friends', media=[pic('Kitchen', 4)])
        p4 = post('dev', 'What is one gadget you bought this year that you would buy again without hesitation?')
        p5 = post('alice', 'Thinking about getting a standing desk. Recommendations?', 'friends')
        post('alice', 'Note to self: back up photos.', 'only_me')
        for who, text in (('bob', 'Mine is a cheap e-reader. Changed how I read.'), ('carla', 'A decent air fryer. Weeknights solved.')):
            api[who].post(f'/api/posts/{p4}/comments/', {'content': text}, format='json')
        c = api['alice'].post(f'/api/posts/{p2}/comments/', {'content': 'Congratulations Bob! What was your time?'}, format='json').data
        api['bob'].post(f'/api/posts/{p2}/comments/', {'content': '2:04 - slower than I hoped!', 'parent': c['id']}, format='json')
        for who, t in (('alice', 'love'), ('carla', 'wow'), ('dev', 'like')):
            api[who].post(f'/api/posts/{p2}/react/', {'type': t}, format='json')
        for who in ('bob', 'carla'):
            api[who].post(f'/api/posts/{p1}/react/', {'type': 'like'}, format='json')
        api['dev'].post(f'/api/posts/{p4}/react/', {'type': 'haha'}, format='json')
        api['bob'].post(f'/api/posts/{p1}/share/', {'content': 'Come join us!'}, format='json')
        api['alice'].post(f'/api/posts/{p3}/save/')
        api['alice'].post(f'/api/posts/{p2}/save/')

        # groups
        g1 = api['alice'].post('/api/groups/', {'name': 'Gadget Talk', 'description': 'Reviews and questions about tech.',
                                                'privacy': 'public', 'cover': art('Gadget Talk', *PALETTE[0], size=(1200, 400))}, format='multipart').data['id']
        g2 = api['bob'].post('/api/groups/', {'name': 'Weekend Runners', 'description': 'Private club for Sunday long runs.',
                                              'privacy': 'private', 'cover': art('Runners', *PALETTE[1], size=(1200, 400))}, format='multipart').data['id']
        api['dev'].post(f'/api/groups/{g1}/join/')
        api['carla'].post(f'/api/groups/{g1}/join/')
        api['alice'].post(f'/api/groups/{g2}/join/')   # pending: bob sees a request
        post('dev', 'Which keyboard switches do you prefer: linear or tactile?', group=g1)
        gp = post('alice', 'Pinned: be kind, no spam, honest reviews only.', group=g1)
        api['carla'].post(f'/api/posts/{gp}/react/', {'type': 'like'}, format='json')
        post('bob', 'Long run this Sunday 8am at the park gates. All paces welcome.', group=g2)

        # marketplace
        listings = [
            ('alice', 'NoiseAway Pro Wireless Headphones', '129.99', 'Electronics', 'like_new', 'London', 'Two weeks old. ANC is great, battery ~30h. Mic is just okay. Comes with case.'),
            ('bob', 'TrailBlaze Running Shoes (size 10)', '89.50', 'Sports', 'good', 'Leeds', 'Ran one half marathon in these. Runs half a size small.'),
            ('carla', 'Ceramic Pour-Over Coffee Set', '42', 'Home & Garden', 'new', 'Manchester', 'Never used, still boxed. Makes a really clean cup.'),
            ('dev', 'Hot-swap Mechanical Keyboard 75%', '109', 'Electronics', 'good', 'Bristol', 'Great typing feel, stabilizers lubed. Looking for a good home.'),
            ('eva', 'Mirrorless camera body', '540', 'Electronics', 'good', 'Glasgow', 'Low shutter count, two batteries included.'),
        ]
        ids = []
        for i, (who, title, price, cat, cond, loc, desc) in enumerate(listings):
            r = api[who].post('/api/marketplace/listings/', {'title': title, 'price': price, 'category': cat, 'condition': cond,
                                                              'location': loc, 'description': desc, 'media': [pic(title[:18], i), pic('Detail', i + 2)]}, format='multipart')
            ids.append(r.data['id'])
        api['bob'].post(f'/api/posts/{ids[0]}/comments/', {'content': 'How does it compare to the Sonic X for calls?'}, format='json')
        d = api['alice'].post(f'/api/posts/{ids[0]}/comments/', {'content': 'Calls are fine indoors. ANC is better than the Sonic X.', 'parent': None}, format='json').data
        api['dev'].post(f'/api/posts/{ids[0]}/comments/', {'content': 'Is the case included?', 'parent': d['id']}, format='json')
        api['carla'].post(f'/api/posts/{ids[3]}/react/', {'type': 'love'}, format='json')
        api['bob'].patch(f'/api/marketplace/listings/{ids[1]}/', {'status': 'sold'}, format='json')

        # stories
        for who, i in (('alice', 0), ('bob', 1), ('carla', 2)):
            api[who].post('/api/stories/', {'media': pic(f'{who} story', i), 'caption': f"{who.title()}'s day"}, format='multipart')

        # chat
        conv = api['alice'].post('/api/chat/conversations/', {'user_id': users['bob'].pk}, format='json').data['id']
        for who, text in (('alice', 'Hey Bob, still selling the running shoes?'), ('bob', 'Just sold them, sorry!'),
                          ('alice', 'No worries. Parkrun on Saturday?')):
            api[who].post(f'/api/chat/conversations/{conv}/messages/', {'content': text}, format='json')

        # moderation demo: user reports and an automatic spam flag
        api['bob'].post(f'/api/posts/{p4}/report/', {'reason': 'other', 'details': 'Off-topic for this feed'}, format='json')
        api['carla'].post(f'/api/posts/{p4}/report/', {'reason': 'spam', 'details': 'Looks like engagement bait'}, format='json')
        spam_text = 'Click here to win a free phone!!! limited offer, visit my page now'
        for _ in range(3):
            post('eva', spam_text)          # the third copy trips the duplicate-flood filter -> automatic report

        self.stdout.write(self.style.SUCCESS(
            f'Seeded. Log in as {", ".join(names)} (password: {PASSWORD}).\n'
            f'Admin app: log in as admin (full control) or moderator (staff), same password. DEV DATA ONLY.'))
