"""Digest emails: one short email per person about what is still unread in the app (notifications and chat messages),
instead of one email per event. It runs as a command (`send_notification_emails`) on a schedule, not inside requests: sending
mail costs time and can fail, and a request should not wait for a mail server.

Rules, all in settings.py:
  * only things still unread after EMAIL_DIGEST_GRACE_MINUTES (someone reading in the app needs no email);
  * at most one digest per person every EMAIL_DIGEST_MIN_GAP_MINUTES;
  * nothing older than EMAIL_DIGEST_WINDOW_HOURS (switching email on later does not flood people with old news);
  * only people with a verified address who have not turned digests off;
  * blocked senders and messages from before someone joined a group chat are never mentioned (same rules as the app)."""
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.accounts import emailtokens
from apps.accounts.models import MEMBER, User
from apps.chat.models import Message
from apps.core.mail import send_email
from apps.friends.services import blocked_ids

from .models import Notification

MAX_LINES = 10


def _since(user, now):
    window = now - timedelta(hours=settings.EMAIL_DIGEST_WINDOW_HOURS)
    return max(window, user.last_digest_at) if user.last_digest_at else window


def collect(user, now=None):
    """What to tell `user`: (notifications, [(sender, count)]). Both empty means no email."""
    now = now or timezone.now()
    since, cutoff = _since(user, now), now - timedelta(minutes=settings.EMAIL_DIGEST_GRACE_MINUTES)
    notes = list(Notification.objects.filter(recipient=user, read=False, emailed_at__isnull=True, created_at__gt=since, created_at__lte=cutoff)
                 .select_related('actor', 'group', 'conversation').order_by('id'))
    # `last_read_id` is never below `history_from_id` (see chat.models.Participant), so one comparison covers both rules.
    unread = (Message.objects.filter(conversation__participants__user=user, kind=Message.TEXT, created_at__gt=since, created_at__lte=cutoff,
                                     id__gt=F('conversation__participants__last_read_id'))
              .exclude(sender=user))
    hidden = blocked_ids(user)
    if hidden:
        unread = unread.exclude(sender_id__in=hidden)
    senders = list(unread.order_by().values('sender_id', 'sender__first_name', 'sender__last_name', 'sender__username')
                   .annotate(n=Count('id', distinct=True)).order_by('-n'))
    return notes, senders


def compose(user, notes, senders):
    """(subject, body) for the digest."""
    msg_total = sum(s['n'] for s in senders)
    parts = []
    if notes:
        parts.append(f'{len(notes)} new notification{"s" if len(notes) != 1 else ""}')
    if msg_total:
        parts.append(f'{msg_total} new message{"s" if msg_total != 1 else ""}')
    subject = ' and '.join(parts) + ' on Hubbly'
    lines = []
    for s in senders:
        name = f"{s['sender__first_name']} {s['sender__last_name']}".strip() or s['sender__username']
        lines.append(f'{name} sent you {s["n"]} message{"s" if s["n"] != 1 else ""}')
    lines += [n.message_for(user.language) for n in notes]
    shown = lines[:MAX_LINES]
    more = len(lines) - len(shown)
    where = '/messages' if msg_total and not notes else '/notifications'
    body = (f'Hi {user.first_name or user.username},\n\nWhile you were away on Hubbly:\n\n'
            + '\n'.join(f'  - {l}' for l in shown) + (f'\n  - ...and {more} more' if more > 0 else '')
            + f'\n\nOpen Hubbly: {settings.FRONTEND_URL}{where}\n\n'
            f'You get this because email notifications are on for your account. To stop them: {emailtokens.unsubscribe_link(user)}\n')
    return subject, body


def eligible_users(now):
    gap = now - timedelta(minutes=settings.EMAIL_DIGEST_MIN_GAP_MINUTES)
    return (User.objects.filter(**MEMBER, email_verified=True, email_notifications=True).exclude(email='')
            .filter(Q(last_digest_at__isnull=True) | Q(last_digest_at__lte=gap)))


def send_digests(now=None, limit=500, dry_run=False):
    """Send every due digest. Returns {'sent': n, 'skipped': n (nothing to say), 'failed': n}."""
    now = now or timezone.now()
    result = Counter()
    for user in eligible_users(now).iterator():
        if result['sent'] + result['failed'] >= limit:
            break
        notes, senders = collect(user, now)
        if not notes and not senders:
            result['skipped'] += 1
            continue
        if dry_run:
            result['sent'] += 1
            continue
        subject, body = compose(user, notes, senders)
        if send_email(user.email, subject, body, headers={'List-Unsubscribe': f'<{emailtokens.unsubscribe_link(user)}>'}):
            Notification.objects.filter(pk__in=[n.pk for n in notes]).update(emailed_at=now)
            User.objects.filter(pk=user.pk).update(last_digest_at=now)
            result['sent'] += 1
        else:
            result['failed'] += 1          # left as it was: the next run tries again (inside the window)
    return dict(result)
