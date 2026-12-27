"""Staff lists for what people sell, need, hire for, review and show in stories, plus the orders between them. Orders are read-only: Hubbly holds
no money. Payment requests made inside a private chat are left out, like the chat itself."""
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.response import Response

from apps.accounts.serializers import MiniUserSerializer
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor
from apps.fintech.models import Order
from apps.marketplace import tasks
from apps.marketplace.jobs import JobSerializer
from apps.marketplace.models import Job, Task
from apps.reviews.models import Review
from apps.stories.models import Story

from .models import log_action
from .views import StaffOnly, _tokens_filter


def _note(request):
    return request.query_params.get('note', '')


class AdminTaskSerializer(serializers.ModelSerializer):
    poster = MiniUserSerializer(read_only=True)
    helper = MiniUserSerializer(read_only=True)

    class Meta:
        model = Task
        fields = ['id', 'title', 'details', 'budget', 'currency', 'city', 'area', 'remote', 'status', 'poster', 'helper', 'created_at']
        read_only_fields = fields


class AdminReviewSerializer(serializers.ModelSerializer):
    reviewer = MiniUserSerializer(read_only=True)
    seller = MiniUserSerializer(read_only=True)

    class Meta:
        model = Review
        fields = ['id', 'reviewer', 'seller', 'rating', 'comment', 'created_at']
        read_only_fields = fields


class AdminStorySerializer(serializers.ModelSerializer):
    author = MiniUserSerializer(read_only=True)
    media = serializers.SerializerMethodField()

    class Meta:
        model = Story
        fields = ['id', 'author', 'media', 'media_type', 'caption', 'created_at']
        read_only_fields = fields

    def get_media(self, story):
        return story.media.url


class AdminOrderSerializer(serializers.ModelSerializer):
    """Never the delivery name, phone or address, nor the buyer's payment number: only the two people on the order see those."""
    buyer = MiniUserSerializer(read_only=True)
    seller = MiniUserSerializer(read_only=True)
    listing_id = serializers.IntegerField(source='listing.post_id', read_only=True, default=None)      # the post's id, as everywhere in the API
    trx_id = serializers.CharField(source='claimed_trx_id', read_only=True)

    class Meta:
        model = Order
        fields = ['id', 'ref', 'title', 'quantity', 'amount', 'currency', 'status', 'evidence', 'trx_id', 'buyer', 'seller', 'listing_id', 'task_id',
                  'created_at', 'paid_at', 'refunded_at']
        read_only_fields = fields


class TaskListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = Task.objects.select_related('poster', 'helper')
        if p.get('status') in Task.STATUSES:
            qs = qs.filter(status=p['status'])
        qs = _tokens_filter(qs, p.get('q'), ['title', 'details', 'poster__username'])
        return paginate(self, request, qs, NewestFirstCursor, AdminTaskSerializer)


class TaskCancelView(StaffOnly):
    @transaction.atomic
    def post(self, request, pk):
        """The poster's own cancel, by staff: the same rules (a paid task stays), and the helper is told."""
        task = get_object_or_404(Task.objects.select_related('poster'), pk=pk)
        task = tasks.cancel(task, task.poster)
        log_action(request.user, 'task_cancelled', 'task', task.pk, f'@{task.poster.username}: {task.title}', str(request.data.get('note', '')))
        return Response(AdminTaskSerializer(task).data)


class JobListView(StaffOnly):
    """Every job advert, those that ran out included. Staff take one down with `DELETE /api/marketplace/jobs/<id>/`."""

    def get(self, request):
        qs = _tokens_filter(Job.objects.select_related('poster'), request.query_params.get('q'), ['title', 'details', 'poster__username'])
        return paginate(self, request, qs, NewestFirstCursor, JobSerializer)


class ReviewListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = Review.objects.select_related('reviewer', 'seller')
        if p.get('rating') in ('1', '2', '3', '4', '5'):
            qs = qs.filter(rating=p['rating'])
        qs = _tokens_filter(qs, p.get('q'), ['comment', 'reviewer__username', 'seller__username'])
        return paginate(self, request, qs, NewestFirstCursor, AdminReviewSerializer)


class ReviewDetailView(StaffOnly):
    @transaction.atomic
    def delete(self, request, pk):
        r = get_object_or_404(Review.objects.select_related('reviewer', 'seller'), pk=pk)
        log_action(request.user, 'review_deleted', 'review', r.pk, f'@{r.reviewer.username} on @{r.seller.username}, {r.rating}/5: {r.comment[:80]}', _note(request))
        r.delete()
        return Response(status=204)


class StoryListView(StaffOnly):
    def get(self, request):
        qs = _tokens_filter(Story.active().select_related('author'), request.query_params.get('q'), ['caption', 'author__username'])
        return paginate(self, request, qs, NewestFirstCursor, AdminStorySerializer)


class StoryDetailView(StaffOnly):
    @transaction.atomic
    def delete(self, request, pk):
        story = get_object_or_404(Story.objects.select_related('author'), pk=pk)
        log_action(request.user, 'story_deleted', 'story', story.pk, f'@{story.author.username}: {story.caption[:80]}', _note(request))
        story.delete()
        return Response(status=204)


class OrderListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = Order.objects.exclude(kind=Order.REQUEST).filter(practice=False).select_related('buyer', 'seller', 'listing')
        if p.get('status') in Order.STATUSES:
            qs = qs.filter(status=p['status'])
        qs = _tokens_filter(qs, p.get('q'), ['title', 'ref', 'claimed_trx_id', 'buyer__username', 'seller__username'])
        return paginate(self, request, qs, NewestFirstCursor, AdminOrderSerializer)
