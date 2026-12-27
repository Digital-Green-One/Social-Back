from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.http import Http404
from django.db.models import Count, Exists, OuterRef, Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from apps.accounts.models import MEMBER, User
from apps.accounts.serializers import MiniUserSerializer
from apps.communities.models import Group, Membership
from apps.friends.services import blocked_ids, following_ids
from apps.communities.services import is_approved_member, is_group_staff
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor, OldestFirstCursor, StandardPage
from apps.core.mediainfo import video_duration
from apps.core.uploads import classify_upload, sanitize_image
from apps.moderation.spam import check_post
from apps.notifications.services import notify

from .models import REACTION_TYPES, Comment, CommentLike, Post, PostMedia, Reaction, Report, SavedPost
from .reels import check_reel
from .selectors import annotate_posts, explore_posts, feed_posts, get_visible_post, reel_posts, visible_posts
from .serializers import (CommentInputSerializer, CommentSerializer, PostCreateSerializer, PostSerializer,
                          PostUpdateSerializer, ReactSerializer, ReportSerializer, ShareSerializer)


def serialize_post(request, pk):
    """Re-read through the annotated, visibility-checked queryset so output is identical everywhere."""
    post = get_object_or_404(annotate_posts(visible_posts(request.user), request.user), pk=pk)
    return PostSerializer(post, context={'request': request}).data


MAX_REQUEST_UPLOAD = 100 * 1024 * 1024


def validate_uploads(files, field='media'):
    if sum(f.size for f in files) > MAX_REQUEST_UPLOAD:
        raise serializers.ValidationError({field: ['Total upload size is limited to 100 MB per post.']})
    kinds = []
    for f in files:
        try:
            kinds.append(classify_upload(f))
        except DjangoValidationError as e:
            raise serializers.ValidationError({field: [f'{f.name}: {e.messages[0]}']})
    return kinds


def save_media(post, files, kinds):
    for i, (f, kind) in enumerate(zip(files, kinds)):
        PostMedia.objects.create(post=post, file=sanitize_image(f) if kind == 'image' else f, type=kind, position=i,
                                 duration=video_duration(f) if kind == 'video' else None)


def reaction_payload(post, user):
    counts = {t: 0 for t in REACTION_TYPES}
    for row in Reaction.objects.filter(post=post).values('type').annotate(n=Count('id')):
        counts[row['type']] = row['n']
    mine = Reaction.objects.filter(post=post, user=user).values_list('type', flat=True).first()
    return {'my_reaction': mine, 'reaction_count': sum(counts.values()),
            'reactions': {t: n for t, n in counts.items() if n}}


def annotate_comments(qs, user):
    return qs.select_related('author').annotate(
        like_count=Count('likes'),
        liked=Exists(CommentLike.objects.filter(comment=OuterRef('pk'), user=user)),
    )


class PostViewSet(GenericViewSet):
    serializer_class = PostSerializer
    lookup_value_regex = r'\d+'

    def get_queryset(self):
        return visible_posts(self.request.user)

    # ---- lists ----
    def _feed(self, request, qs):
        return paginate(self, request, annotate_posts(qs, request.user), NewestFirstCursor, PostSerializer)

    @action(detail=False, methods=['get'])
    def feed(self, request):
        return self._feed(request, feed_posts(request.user))

    @action(detail=False, methods=['get'])
    def explore(self, request):
        return self._feed(request, explore_posts(request.user))

    @action(detail=False, methods=['get'])
    def reels(self, request):
        qs = reel_posts(request.user)
        if request.query_params.get('following') in ('1', 'true'):      # only people you follow
            qs = qs.filter(author_id__in=following_ids(request.user))
        return self._feed(request, qs)

    @action(detail=False, methods=['get'])
    def saved(self, request):
        return self._feed(request, visible_posts(request.user).filter(saves__user=request.user))

    # ---- create / read / update / delete ----
    @transaction.atomic
    def create(self, request):
        s = PostCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        files = d.get('media', [])
        content = d['content'].strip()
        is_reel = d['kind'] == Post.REEL
        if not content and not files:
            raise serializers.ValidationError({'detail': 'Attach a video for your reel.' if is_reel else 'Write something or attach a photo or video.'})
        kinds = validate_uploads(files)
        if is_reel:
            check_reel(d, files, kinds)

        group, privacy = None, d['privacy']
        if d.get('group'):
            group = get_object_or_404(Group, pk=d['group'])
            if not is_approved_member(request.user, group):
                raise PermissionDenied('Join this group to post in it.')
            privacy = Post.PUBLIC  # visibility is governed by the group

        post = Post.objects.create(author=request.user, group=group, content=content, privacy=privacy, kind=d['kind'])
        save_media(post, files, kinds)
        check_post(post)
        return Response(serialize_post(request, post.pk), status=201)

    def retrieve(self, request, pk=None):
        return Response(serialize_post(request, pk))

    def partial_update(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        if post.author_id != request.user.pk:
            raise PermissionDenied('You can only edit your own posts.')
        s = PostUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if 'content' in d:
            post.content = d['content'].strip()
        if 'privacy' in d and post.group_id is None:
            post.privacy = d['privacy']
        if not post.content and not post.media.exists() and post.kind != Post.SHARE:
            raise serializers.ValidationError({'detail': 'A post cannot be empty.'})
        post.edited_at = timezone.now()
        post.save(update_fields=['content', 'privacy', 'edited_at'])
        return Response(serialize_post(request, post.pk))

    def destroy(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        allowed = post.author_id == request.user.pk or (post.group_id and is_group_staff(request.user, post.group))
        if not allowed:
            raise PermissionDenied('You cannot delete this post.')
        post.delete()
        return Response(status=204)

    # ---- reactions ----
    @action(detail=True, methods=['post', 'delete'])
    def react(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        if request.method == 'DELETE':
            Reaction.objects.filter(post=post, user=request.user).delete()
        else:
            s = ReactSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            _, created = Reaction.objects.update_or_create(
                post=post, user=request.user, defaults={'type': s.validated_data['type']})
            if created:
                notify(post.author, request.user, 'reaction', post=post)
        return Response(reaction_payload(post, request.user))

    @action(detail=True, methods=['get'])
    def reactions(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        qs = Reaction.objects.filter(post=post).select_related('user').order_by('-id')
        t = request.query_params.get('type')
        if t in REACTION_TYPES:
            qs = qs.filter(type=t)

        class Row(serializers.Serializer):
            user = MiniUserSerializer(read_only=True)
            type = serializers.CharField(read_only=True)

        return paginate(self, request, qs, StandardPage, Row)

    # ---- share / save / report ----
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def share(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        original = post.shared_post if post.kind == Post.SHARE else post
        if original is None:
            raise serializers.ValidationError({'detail': 'The original post is no longer available.'})
        if original.group_id or original.privacy != Post.PUBLIC:
            raise serializers.ValidationError({'detail': 'Only public posts can be shared.'})
        s = ShareSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        new = Post.objects.create(author=request.user, kind=Post.SHARE, shared_post=original,
                                  content=s.validated_data['content'].strip(), privacy=s.validated_data['privacy'])
        notify(original.author, request.user, 'share', post=original)
        return Response(serialize_post(request, new.pk), status=201)

    @action(detail=True, methods=['post', 'delete'])
    def save(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        if request.method == 'POST':
            SavedPost.objects.get_or_create(user=request.user, post=post)
            return Response({'saved': True})
        SavedPost.objects.filter(user=request.user, post=post).delete()
        return Response({'saved': False})

    @action(detail=True, methods=['post'])
    def report(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        s = ReportSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        Report.objects.update_or_create(reporter=request.user, post=post, defaults=s.validated_data)
        return Response({'detail': 'Thanks, we will review this post.'}, status=201)

    # ---- comments ----
    @action(detail=True, methods=['get', 'post'])
    def comments(self, request, pk=None):
        post = get_visible_post(request.user, pk, annotated=False)
        user = request.user
        if request.method == 'GET':
            blocked = blocked_ids(user)
            replies = annotate_comments(Comment.objects.exclude(author_id__in=blocked), user).order_by('id')
            qs = annotate_comments(Comment.objects.filter(post=post, parent__isnull=True).exclude(author_id__in=blocked), user) \
                .prefetch_related(Prefetch('replies', queryset=replies))
            return paginate(self, request, qs, OldestFirstCursor, CommentSerializer)

        s = CommentInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        parent = None
        if s.validated_data.get('parent'):
            parent = get_object_or_404(Comment, pk=s.validated_data['parent'], post=post)
            if parent.parent_id:  # one level only: reply to a reply attaches to the top-level comment
                parent = parent.parent
        c = Comment.objects.create(post=post, author=user, parent=parent, content=s.validated_data['content'])
        notify(post.author, user, 'comment', post=post, comment=c)
        if parent and parent.author_id != post.author_id:
            notify(parent.author, user, 'reply', post=post, comment=c)
        fresh = annotate_comments(Comment.objects.filter(pk=c.pk), user).prefetch_related('replies').get()
        return Response(CommentSerializer(fresh, context={'request': request}).data, status=201)


def _comment_for_user(request, pk):
    comment = get_object_or_404(Comment.objects.select_related('post__group', 'author'), pk=pk)
    if not visible_posts(request.user).filter(pk=comment.post_id).exists():
        # Same response as a missing comment: don't reveal that it exists.
        raise Http404
    return comment


class CommentDetailView(APIView):
    def patch(self, request, pk):
        c = _comment_for_user(request, pk)
        if c.author_id != request.user.pk:
            raise PermissionDenied('You can only edit your own comments.')
        s = CommentInputSerializer(data={'content': request.data.get('content', '')})
        s.is_valid(raise_exception=True)
        c.content = s.validated_data['content']
        c.edited_at = timezone.now()
        c.save(update_fields=['content', 'edited_at'])
        fresh = annotate_comments(Comment.objects.filter(pk=c.pk), request.user).prefetch_related(
            Prefetch('replies', queryset=annotate_comments(Comment.objects.all(), request.user).order_by('id'))).get()
        return Response(CommentSerializer(fresh, context={'request': request}).data)

    def delete(self, request, pk):
        c = _comment_for_user(request, pk)
        post = c.post
        allowed = (c.author_id == request.user.pk or post.author_id == request.user.pk
                   or (post.group_id and is_group_staff(request.user, post.group)))
        if not allowed:
            raise PermissionDenied('You cannot delete this comment.')
        c.delete()
        return Response(status=204)


class CommentLikeView(APIView):
    def _payload(self, c, user):
        return {'liked': CommentLike.objects.filter(comment=c, user=user).exists(),
                'like_count': CommentLike.objects.filter(comment=c).count()}

    def post(self, request, pk):
        c = _comment_for_user(request, pk)
        CommentLike.objects.get_or_create(comment=c, user=request.user)
        return Response(self._payload(c, request.user))

    def delete(self, request, pk):
        c = _comment_for_user(request, pk)
        CommentLike.objects.filter(comment=c, user=request.user).delete()
        return Response(self._payload(c, request.user))


class UserPostsView(APIView):
    def get(self, request, username):
        target = get_object_or_404(User, username__iexact=username, **MEMBER)
        qs = visible_posts(request.user).filter(author=target, group__isnull=True).exclude(kind=Post.LISTING)
        return paginate(self, request, annotate_posts(qs, request.user), NewestFirstCursor, PostSerializer)
