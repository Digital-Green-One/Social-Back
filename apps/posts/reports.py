"""Reporting a person, a comment or a chat message (posts and listings: PostViewSet.report).

A report can only be about something the reporter can see, and never about themselves. Staff get a copy of the words that
were reported (`excerpt`), taken now, so deleting them afterwards does not empty the queue. For a chat message that copy
and its photo are all they get: a report never opens the rest of the chat."""
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import MEMBER, User
from apps.friends.models import Block

from .models import Report
from .serializers import ReportSerializer


def _file(request, kind, target_user, excerpt='', find=None):
    if target_user.pk == request.user.pk:
        raise serializers.ValidationError({'detail': 'You cannot report yourself.'})
    s = ReportSerializer(data=request.data)
    s.is_valid(raise_exception=True)
    Report.objects.update_or_create(reporter=request.user, kind=kind, user=target_user, **(find or {}),
                                    defaults={**s.validated_data, 'excerpt': excerpt})
    return Response({'detail': 'Thanks, we will look at this.'}, status=201)


class ReportUserView(APIView):
    def post(self, request, username):
        target = get_object_or_404(User, username__iexact=username, **MEMBER)
        if Block.objects.filter(blocker=target, blocked=request.user).exists():      # same as their profile: not there
            raise Http404
        # Only an open report is updated: the same person can be reported again after staff have dealt with the first one.
        return _file(request, Report.USER, target, find={'resolved': False})


class ReportCommentView(APIView):
    def post(self, request, pk):
        from .views import _comment_for_user
        c = _comment_for_user(request, pk)
        return _file(request, Report.COMMENT, c.author, c.content, {'comment': c})


class ReportMessageView(APIView):
    def post(self, request, pk):
        from apps.chat.models import Message, Participant
        from apps.chat.services import visible_messages
        m = get_object_or_404(Message.objects.select_related('sender').exclude(kind=Message.SYSTEM), pk=pk)
        part = get_object_or_404(Participant, conversation_id=m.conversation_id, user=request.user)
        if not visible_messages(Message.objects.filter(pk=pk), request.user, part.history_from_id).exists():
            raise Http404
        return _file(request, Report.MESSAGE, m.sender, m.content, {'message': m})
