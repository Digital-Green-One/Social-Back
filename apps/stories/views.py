from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import MiniUserSerializer
from apps.core.uploads import classify_upload, sanitize_image
from apps.friends.services import are_friends, blocked_ids, friend_q

from .models import Story, StoryView
from .serializers import StorySerializer


class StoryListCreateView(APIView):
    def get(self, request):
        me = request.user
        hidden = blocked_ids(me)
        qs = (Story.active().filter(Q(author=me) | friend_q('author_id', me)).exclude(author_id__in=hidden).select_related('author')
              .annotate(seen=Exists(StoryView.objects.filter(story=OuterRef('pk'), viewer=me)),
                        view_total=Count('views')).order_by('id'))
        groups = {}
        for story in qs:
            groups.setdefault(story.author_id, {'user': story.author, 'stories': []})['stories'].append(story)

        results = []
        for g in groups.values():
            stories = StorySerializer(g['stories'], many=True, context={'request': request}).data
            results.append({'user': MiniUserSerializer(g['user']).data,
                            'has_unseen': any(not s['seen'] for s in stories), 'stories': stories})
        # Own stories first, then people with unseen stories, then the rest (newest activity first).
        results.sort(key=lambda r: (r['user']['id'] != me.pk, not r['has_unseen'], -r['stories'][-1]['id']))
        return Response({'results': results})

    def post(self, request):
        f = request.FILES.get('media')
        if not f:
            raise serializers.ValidationError({'media': ['A photo or video is required.']})
        try:
            kind = classify_upload(f)
        except DjangoValidationError as e:
            raise serializers.ValidationError({'media': e.messages})
        caption = str(request.data.get('caption', ''))[:200]
        story = Story.objects.create(author=request.user, media=sanitize_image(f) if kind == 'image' else f,
                                     media_type=kind, caption=caption)
        story.seen, story.view_total = True, 0
        return Response(StorySerializer(story, context={'request': request}).data, status=201)


class StoryDetailView(APIView):
    def delete(self, request, pk):
        story = get_object_or_404(Story, pk=pk)
        if story.author_id != request.user.pk:
            raise PermissionDenied('You can only delete your own stories.')
        story.delete()
        return Response(status=204)


class StoryViewMark(APIView):
    def post(self, request, pk):
        me = request.user
        story = get_object_or_404(Story.active(), pk=pk)
        if story.author_id != me.pk and not are_friends(me, story.author):
            return Response(status=404)
        StoryView.objects.get_or_create(story=story, viewer=me)
        return Response(status=204)
