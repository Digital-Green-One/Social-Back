"""HTTP for local tasks (the rules are in tasks.py)."""
from decimal import Decimal

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import MiniUserSerializer
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor
from apps.core.places import CITIES
from apps.fintech.direct import dashboard, trust
from apps.fintech.direct.views import _ser as order_json
from apps.fintech.models import Order
from apps.reviews.services import rating_summary

from . import tasks
from .models import Bid, Task


class TaskInput(serializers.Serializer):
    title = serializers.CharField(max_length=120)
    details = serializers.CharField(max_length=2000, required=False, allow_blank=True, default='')
    budget = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1'))
    city = serializers.ChoiceField(choices=CITIES, required=False, allow_blank=True, default='')
    area = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    hours = serializers.IntegerField(min_value=1, max_value=8, required=False, allow_null=True, default=None)
    remote = serializers.BooleanField(required=False, default=False)
    days = serializers.IntegerField(min_value=1, max_value=90, required=False, allow_null=True, default=None)
    skills = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')

    def validate_skills(self, v):
        return tasks.clean_skills(v)

    def validate(self, d):
        if not d['remote'] and not d['city']:
            raise serializers.ValidationError({'city': ['Choose the city where the job is, or mark it as remote work.']})
        if not d['remote'] and d['days']:
            raise serializers.ValidationError({'days': ['A job in a place is counted in hours. Mark it as remote work to set days.']})
        if d['remote']:
            d['hours'] = None                              # remote jobs are planned in days
        return d

    def validate_title(self, v):
        v = v.strip()
        if not v:
            raise serializers.ValidationError('Say what needs doing.')
        return v


class BidInput(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1'))
    message = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')


def my_bid_json(b):
    return {'id': b.pk, 'amount': str(b.amount), 'message': b.message, 'status': b.status} if b else None


class TaskSerializer(serializers.ModelSerializer):
    """`context['my_bids']` maps task id -> the viewer's bid; `bids_count` is annotated (pending offers)."""
    poster = MiniUserSerializer(read_only=True)
    helper = MiniUserSerializer(read_only=True)
    bids_count = serializers.SerializerMethodField()
    you = serializers.SerializerMethodField()
    my_bid = serializers.SerializerMethodField()
    poster_rating = serializers.SerializerMethodField()
    boosted = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = ['id', 'title', 'details', 'budget', 'currency', 'city', 'area', 'hours', 'remote', 'days', 'skills', 'status', 'poster', 'helper', 'bids_count', 'you', 'my_bid',
                  'poster_rating', 'boosted', 'created_at']
        read_only_fields = fields

    def get_boosted(self, t):
        return bool(t.boosted_until and t.boosted_until > timezone.now() and t.status == Task.OPEN)

    def get_bids_count(self, t):
        n = getattr(t, 'pending_bids', None)
        return n if n is not None else t.bids.filter(status=Bid.PENDING).count()

    def get_you(self, t):
        uid = self.context['request'].user.pk
        return 'poster' if t.poster_id == uid else 'helper' if t.helper_id == uid else None

    def get_my_bid(self, t):
        return my_bid_json((self.context.get('my_bids') or {}).get(t.pk))

    def get_poster_rating(self, t):
        return None if not self.context.get('with_rating') else rating_summary(t.poster)['average']


def _with_context(request, qs):
    return qs.select_related('poster', 'helper').annotate(pending_bids=Count('bids', filter=Q(bids__status=Bid.PENDING)))


def _my_bids(request, tasks_):
    return {b.task_id: b for b in Bid.objects.filter(helper=request.user, task__in=[t.pk for t in tasks_])}


class TaskListCreateView(APIView):
    def get(self, request):
        p = request.query_params
        qs = tasks.visible(request.user)
        if p.get('mine') in ('1', 'true'):
            qs = qs.filter(poster=request.user)
        elif p.get('helping') in ('1', 'true'):
            qs = qs.filter(Q(helper=request.user) | Q(bids__helper=request.user)).distinct()
        else:
            qs = qs.filter(status=Task.OPEN)
        if p.get('city'):
            qs = qs.filter(city=p['city'])
        if p.get('remote') in ('1', 'true'):
            qs = qs.filter(remote=True)
        skill = tasks.clean_skills(p.get('skill') or '')
        for tag in skill.split(',') if skill else []:
            qs = qs.filter(skills__icontains=tag)
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(details__icontains=q) | Q(area__icontains=q))
        paginator = NewestFirstCursor()
        page = paginator.paginate_queryset(_with_context(request, qs), request, view=self)
        ctx = {'request': request, 'my_bids': _my_bids(request, page)}
        return paginator.get_paginated_response(TaskSerializer(page, many=True, context=ctx).data)

    def post(self, request):
        s = TaskInput(data=request.data)
        s.is_valid(raise_exception=True)
        t = tasks.create(request.user, s.validated_data)
        return Response(TaskSerializer(_with_context(request, Task.objects.filter(pk=t.pk)).get(), context={'request': request}).data, status=201)


def _task(request, pk):
    t = get_object_or_404(tasks.visible(request.user).select_related('poster', 'helper'), pk=pk)
    return t


def _bid_row(b):
    s = rating_summary(b.helper)
    return {'id': b.pk, 'helper': MiniUserSerializer(b.helper).data, 'amount': str(b.amount), 'message': b.message, 'status': b.status,
            'created_at': b.created_at, 'rating': {'average': s['average'], 'count': s['count']}, 'verified_sales': dashboard.verified_sales(b.helper),
            'trust_level': trust.trust(b.helper)['level']}


class TaskDetailView(APIView):
    """The poster sees every offer; a helper sees only their own. The order (how it is being paid) shows to the two people on it."""

    def get(self, request, pk):
        t = _task(request, pk)
        ctx = {'request': request, 'my_bids': _my_bids(request, [t]), 'with_rating': True}
        data = dict(TaskSerializer(_with_context(request, Task.objects.filter(pk=t.pk)).get(), context=ctx).data)
        data['bids'] = []
        if t.poster_id == request.user.pk:
            data['bids'] = [_bid_row(b) for b in t.bids.exclude(status=Bid.WITHDRAWN).select_related('helper')[:30]]
        order = None
        if request.user.pk in (t.poster_id, t.helper_id):
            order = Order.objects.filter(task=t).exclude(status=Order.CANCELLED).select_related('buyer', 'seller', 'listing__post').order_by('-id').first()
        data['order'] = order_json(request, order) if order else None
        return Response(data)


class TaskCancelView(APIView):
    def post(self, request, pk):
        tasks.cancel(_task(request, pk), request.user)
        return TaskDetailView().get(request, pk)


class TaskBidView(APIView):
    def post(self, request, pk):
        s = BidInput(data=request.data)
        s.is_valid(raise_exception=True)
        b = tasks.bid(_task(request, pk), request.user, s.validated_data['amount'], s.validated_data['message'])
        return Response(my_bid_json(b), status=201)


class TaskStepBackView(APIView):
    def post(self, request, pk):
        tasks.step_back(_task(request, pk), request.user)
        return TaskDetailView().get(request, pk)


class BidActionView(APIView):
    """accept | decline (the poster), withdraw (the helper)."""
    action = ''

    def post(self, request, pk):
        b = Bid.objects.select_related('task', 'helper').filter(pk=pk).first()
        if b is None or request.user.pk not in (b.task.poster_id, b.helper_id):
            raise NotFound()
        if self.action == 'accept':
            tasks.accept(b, request.user)
        elif self.action == 'decline':
            tasks.decline(b, request.user)
        else:
            tasks.withdraw(b, request.user)
        return TaskDetailView().get(request, b.task_id)
