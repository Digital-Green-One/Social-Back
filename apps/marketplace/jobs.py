"""Local jobs: a short advert that people answer in a chat with whoever posted it."""
from datetime import timedelta

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import MiniUserSerializer
from apps.core.mail import mail_enabled
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor
from apps.core.places import CITIES
from apps.friends.services import blocked_ids
from apps.moderation.models import log_action

from .models import Job


def open_jobs():
    return Job.objects.filter(created_at__gt=timezone.now() - timedelta(days=Job.OPEN_DAYS),
                              poster__is_active=True, poster__is_staff=False)


class JobSerializer(serializers.ModelSerializer):
    poster = MiniUserSerializer(read_only=True)
    city = serializers.ChoiceField(choices=CITIES)
    open = serializers.SerializerMethodField()

    class Meta:
        model = Job
        fields = ['id', 'title', 'details', 'pay', 'kind', 'city', 'area', 'poster', 'open', 'created_at']
        read_only_fields = ['id', 'created_at']

    def get_open(self, job):
        return job.created_at > timezone.now() - timedelta(days=Job.OPEN_DAYS)


class JobListCreateView(APIView):
    """`?q=&city=&kind=`, or `?mine=1` for my own, the ones that ran out included."""

    def get(self, request):
        p = request.query_params
        qs = Job.objects.filter(poster=request.user) if p.get('mine') in ('1', 'true') else open_jobs().exclude(poster_id__in=blocked_ids(request.user))
        for key in ('city', 'kind'):
            if p.get(key):
                qs = qs.filter(**{key: p[key]})
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(details__icontains=q) | Q(area__icontains=q))
        return paginate(self, request, qs.select_related('poster'), NewestFirstCursor, JobSerializer)

    def post(self, request):
        if mail_enabled() and not request.user.email_verified:        # the same rule as selling
            raise PermissionDenied('Verify your email address to post a job. Check your inbox for the link, or resend it from the banner.')
        s = JobSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        # shortcut: two posts at the same instant can both pass the limit, lock the user row if that is ever abused
        if open_jobs().filter(poster=request.user).count() >= Job.MAX_OPEN_PER_POSTER:
            raise serializers.ValidationError({'detail': f'You already have {Job.MAX_OPEN_PER_POSTER} jobs up. Take one down first.'})
        return Response(JobSerializer(s.save(poster=request.user)).data, status=201)


class JobDetailView(APIView):
    def _get(self, request, pk):
        mine = Q(poster=request.user)
        seen = Q(pk__in=open_jobs().exclude(poster_id__in=blocked_ids(request.user)))
        return get_object_or_404(Job.objects.select_related('poster').filter(mine | seen), pk=pk)

    def get(self, request, pk):
        return Response(JobSerializer(self._get(request, pk)).data)

    def delete(self, request, pk):
        """The poster, or staff."""
        me = request.user
        job = get_object_or_404(Job.objects.select_related('poster'), pk=pk) if me.is_staff else self._get(request, pk)
        if job.poster_id != me.pk:
            if not me.is_staff:
                raise PermissionDenied('Only the person who posted the job can take it down.')
            log_action(me, 'job_deleted', 'job', job.pk, f'@{job.poster.username}: {job.title}')
        job.delete()
        return Response(status=204)
