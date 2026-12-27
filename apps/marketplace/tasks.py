"""Local tasks: someone near you needs a short job done, helpers bid, the poster picks one, and the job is closed with the handover code.

This module only moves a task and its bids through their states. Money is a direct Order (apps/fintech/direct/sales.py): the poster is the
buyer, the helper the seller, and the order settles by the poster's handover code, the helper's payment message, or the helper's word. Hubbly
holds nothing. The order, when it settles, calls `finish`; when the poster cancels it, `reopen`."""
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import MEMBER, User
from apps.chat import services as chat
from apps.friends.services import is_blocked_between
from apps.notifications.services import notify, notify_many

from .models import Bid, Task

MAX_ALERTS = 200               # at most this many available helpers are told about one new task
MAX_AMOUNT = Decimal('9999999999.99')


def _lock(task_id: int) -> Task:
    return Task.objects.select_for_update(of=('self',)).select_related('poster', 'helper').get(pk=task_id)


MAX_SKILLS, MAX_SKILL_LEN = 5, 24


def clean_skills(raw: str) -> str:
    """"Logo Design, figma ,, FIGMA" -> "logo design,figma": lower case, trimmed, no repeats, at most five short tags."""
    seen: list[str] = []
    for part in (raw or '').replace('\n', ',').split(','):
        tag = ' '.join(part.lower().split())
        if not tag:
            continue
        if len(tag) > MAX_SKILL_LEN:
            raise serializers.ValidationError(f'Each skill must be {MAX_SKILL_LEN} letters or fewer.')
        if tag not in seen:
            seen.append(tag)
    if len(seen) > MAX_SKILLS:
        raise serializers.ValidationError(f'Name at most {MAX_SKILLS} skills.')
    return ','.join(seen)


def alert_targets(task: Task) -> list[int]:
    if not task.city:                                # remote work with no city: nobody is "nearby"; saved searches still find it
        return []
    return list(User.objects.filter(**MEMBER, available_now=True, city=task.city).exclude(pk=task.poster_id)
                .values_list('pk', flat=True)[:MAX_ALERTS])


def create(poster, d: dict) -> Task:
    from apps.fintech.direct import sales
    sales.require_enabled()                          # a task is only useful if it can be paid
    if Task.objects.filter(poster=poster, status__in=[Task.OPEN, Task.ASSIGNED]).count() >= Task.MAX_OPEN_PER_POSTER:
        raise serializers.ValidationError({'detail': f'You already have {Task.MAX_OPEN_PER_POSTER} tasks open. Finish or cancel one first.'})
    task = Task.objects.create(poster=poster, title=d['title'].strip(), details=d.get('details', '').strip(), budget=d['budget'],
                               currency=settings.FINTECH_CURRENCY, city=d.get('city', ''), area=d.get('area', '').strip(), hours=d.get('hours'),
                               remote=d.get('remote', False), days=d.get('days'), skills=d.get('skills', ''))
    nearby = alert_targets(task)
    notify_many(nearby, poster, 'task_nearby', task=task)
    from . import searches
    searches.announce_task(task, skip=nearby)
    return task


def bid(task: Task, helper, amount: Decimal, message: str) -> Bid:
    """Offer to do the task (or change the offer). Anyone but the poster, while the task is open."""
    from apps.fintech.direct import sales
    sales.require_enabled()
    if amount <= 0 or amount > MAX_AMOUNT:
        raise serializers.ValidationError({'amount': ['Enter a price above zero.']})
    with transaction.atomic():
        t = _lock(task.pk)
        if t.poster_id == helper.pk:
            raise serializers.ValidationError({'detail': 'You cannot offer to do your own task.'})
        if is_blocked_between(t.poster, helper):
            raise PermissionDenied('You cannot offer on this task.')
        if t.status != Task.OPEN:
            raise serializers.ValidationError({'detail': 'This task is no longer open.'})
        b, _ = Bid.objects.update_or_create(task=t, helper=helper, defaults={'amount': amount, 'message': message.strip(), 'status': Bid.PENDING})
        notify(t.poster, helper, 'task_bid', task=t)
    return b


def withdraw(bid_: Bid, helper) -> Bid:
    with transaction.atomic():
        b = Bid.objects.select_for_update().select_related('task').get(pk=bid_.pk)
        if b.helper_id != helper.pk:
            raise PermissionDenied()
        if b.status != Bid.PENDING:
            raise serializers.ValidationError({'detail': f'This offer is {b.status}.'})
        b.status = Bid.WITHDRAWN
        b.save(update_fields=['status', 'updated_at'])
    return b


def decline(bid_: Bid, poster) -> Bid:
    with transaction.atomic():
        b = Bid.objects.select_for_update().select_related('task').get(pk=bid_.pk)
        if b.task.poster_id != poster.pk:
            raise PermissionDenied('Only the person who posted the task can do this.')
        if b.status != Bid.PENDING:
            raise serializers.ValidationError({'detail': f'This offer is {b.status}.'})
        b.status = Bid.DECLINED
        b.save(update_fields=['status', 'updated_at'])
    return b


def accept(bid_: Bid, poster):
    """Choose this helper: the task is assigned, the other offers wait (they come back if this falls through), and an order is made for the
    amount offered. Returns the order."""
    from apps.fintech.direct import sales
    sales.require_enabled()
    with transaction.atomic():
        t = _lock(bid_.task_id)
        if t.poster_id != poster.pk:
            raise PermissionDenied('Only the person who posted the task can choose a helper.')
        b = Bid.objects.select_for_update().select_related('helper').get(pk=bid_.pk)
        if t.status != Task.OPEN or b.status != Bid.PENDING:
            raise serializers.ValidationError({'detail': 'This offer can no longer be accepted.'})
        order = sales.place_task_order(t, b.helper, b.amount)
        b.status = Bid.ACCEPTED
        b.save(update_fields=['status', 'updated_at'])
        t.status, t.helper = Task.ASSIGNED, b.helper
        t.save(update_fields=['status', 'helper', 'updated_at'])
        t.bids.filter(status=Bid.PENDING).update(status=Bid.CLOSED)
        notify(b.helper, poster, 'task_bid_accepted', task=t)
        chat.direct_notice(poster, b.helper, poster, f'{poster.full_name} chose {b.helper.full_name} for “{t.title}” at {t.currency} {b.amount:,.2f}.')
    return order


def reopen(order) -> None:
    """The poster cancelled the order, or the helper stepped back: the task is open again and the offers that were waiting come back."""
    with transaction.atomic():
        t = _lock(order.task_id)
        if t.status != Task.ASSIGNED:
            return
        t.bids.filter(helper_id=t.helper_id, status=Bid.ACCEPTED).update(status=Bid.DECLINED)
        t.bids.filter(status=Bid.CLOSED).update(status=Bid.PENDING)
        t.status, t.helper = Task.OPEN, None
        t.save(update_fields=['status', 'helper', 'updated_at'])


def step_back(task: Task, helper) -> Task:
    """The chosen helper cannot do it after all: the order is cancelled and the poster is told, so they can choose again."""
    from apps.fintech.models import Order
    with transaction.atomic():
        t = _lock(task.pk)
        if t.helper_id != helper.pk or t.status != Task.ASSIGNED:
            raise serializers.ValidationError({'detail': 'You are not the chosen helper on an open job.'})
        o = Order.objects.select_for_update().filter(task=t, status=Order.AWAITING).first()
        if o is None:
            raise serializers.ValidationError({'detail': 'This job is already paid, so it cannot be dropped. Talk to the other person, or report a problem.'})
        o.status = Order.CANCELLED
        o.save(update_fields=['status', 'updated_at'])
        reopen(o)
        notify(t.poster, helper, 'task_helper_left', task=t)
    t.refresh_from_db()
    return t


def cancel(task: Task, poster) -> Task:
    from apps.fintech.models import Order
    with transaction.atomic():
        t = _lock(task.pk)
        if t.poster_id != poster.pk:
            raise PermissionDenied('Only the person who posted the task can cancel it.')
        if t.status not in (Task.OPEN, Task.ASSIGNED):
            raise serializers.ValidationError({'detail': f'This task is {t.status}.'})
        helper = t.helper
        if Order.objects.filter(task=t, status=Order.PAID).exists():
            raise serializers.ValidationError({'detail': 'This task is already paid.'})
        Order.objects.filter(task=t, status=Order.AWAITING).update(status=Order.CANCELLED)
        t.bids.filter(status__in=[Bid.PENDING, Bid.CLOSED, Bid.ACCEPTED]).update(status=Bid.CLOSED)
        t.status = Task.CANCELLED
        t.save(update_fields=['status', 'updated_at'])
        if helper is not None:
            notify(helper, poster, 'task_cancelled', task=t)
    return t


def finish(order) -> None:
    """The order settled (called with the order locked): the task is done."""
    Task.objects.filter(pk=order.task_id, status=Task.ASSIGNED).update(status=Task.DONE)


def visible(user):
    """Tasks `user` may see: not from or to someone with a block."""
    from apps.friends.services import blocked_ids
    return Task.objects.exclude(poster_id__in=blocked_ids(user))
