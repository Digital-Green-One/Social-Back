from datetime import timedelta

from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce, TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts import seller_check
from apps.accounts.closing import close_account
from apps.accounts.models import SellerCheck, User
from apps.accounts.serializers import RegisterSerializer
from apps.accounts.views import revoke_sessions
from apps.communities.models import Group, Membership
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor, StandardPage
from apps.fintech.models import Order, OrderReport
from apps.friends.models import Friendship
from apps.marketplace.jobs import open_jobs
from apps.marketplace.models import Task
from apps.posts.models import Comment, Post, Reaction, Report
from apps.stories.models import Story

from .models import ModerationLog, log_action
from .serializers import (AdminCommentSerializer, AdminGroupSerializer, AdminPostSerializer, AdminReportBriefSerializer,
                          AdminReportSerializer, AdminUserDetailSerializer, AdminUserSerializer,
                          ModerationLogSerializer, ResolveSerializer, SellerCheckSerializer, SellerDecisionSerializer, UserPatchSerializer)


class StaffOnly(APIView):
    permission_classes = [IsAdminUser]   # is_staff; anonymous -> 401, non-staff -> 403


def _count(qs, key):
    """Correlated COUNT(*) subquery (no join multiplication)."""
    return Coalesce(Subquery(qs.order_by().values(key).annotate(c=Count('pk')).values('c')), Value(0))


def admin_users():
    return User.objects.annotate(
        post_count=_count(Post.objects.filter(author=OuterRef('pk')), 'author'),
        comment_count=_count(Comment.objects.filter(author=OuterRef('pk')), 'author'),
        friend_count=_count(Friendship.objects.filter(user1=OuterRef('pk')), 'user1')
        + _count(Friendship.objects.filter(user2=OuterRef('pk')), 'user2'),
        reports_against=_count(Report.objects.filter(user=OuterRef('pk')), 'user'),
    )


def admin_posts(qs=None):
    qs = Post.objects.all() if qs is None else qs
    return qs.select_related('author', 'group', 'listing').prefetch_related('media').annotate(
        comment_count=_count(Comment.objects.filter(post=OuterRef('pk')), 'post'),
        reaction_count=_count(Reaction.objects.filter(post=OuterRef('pk')), 'post'),
        report_count=_count(Report.objects.filter(post=OuterRef('pk')), 'post'),
        open_report_count=_count(Report.objects.filter(post=OuterRef('pk'), resolved=False), 'post'),
    )


REPORT_RELATED = ('reporter', 'resolved_by', 'user', 'comment', 'message')


def post_map_for(reports):
    ids = {r.post_id for r in reports}
    return {p.pk: p for p in admin_posts(Post.objects.filter(pk__in=ids))}


def _tokens_filter(qs, q, fields):
    for token in (q or '').split()[:4]:
        cond = Q()
        for f in fields:
            cond |= Q(**{f'{f}__icontains': token})
        qs = qs.filter(cond)
    return qs


def _series(qs, field, days=14):
    today = timezone.now().date()
    start = today - timedelta(days=days - 1)
    rows = qs.filter(**{f'{field}__date__gte': start}).annotate(d=TruncDate(field)).values('d').annotate(c=Count('pk'))
    by_day = {r['d']: r['c'] for r in rows}
    return [{'date': (start + timedelta(days=i)).isoformat(), 'count': by_day.get(start + timedelta(days=i), 0)}
            for i in range(days)]


class StatsView(StaffOnly):
    def get(self, request):
        now = timezone.now()
        week = now - timedelta(days=7)
        return Response({
            'users': {'total': User.objects.count(), 'active': User.objects.filter(is_active=True).count(),
                      'new_7d': User.objects.filter(date_joined__gte=week).count(),
                      'staff': User.objects.filter(is_staff=True).count()},
            'posts': {'total': Post.objects.count(), 'new_7d': Post.objects.filter(created_at__gte=week).count(),
                      'listings': Post.objects.filter(kind=Post.LISTING).count()},
            'comments': {'total': Comment.objects.count()},
            'groups': {'total': Group.objects.count()},
            'stories_active': Story.active().count(),
            'reports': {'open': Report.objects.filter(resolved=False).count(), 'total': Report.objects.count()},
            'tasks_open': Task.objects.filter(status=Task.OPEN).count(),
            'jobs_open': open_jobs().count(),
            'orders_paid': Order.objects.filter(status=Order.PAID, practice=False).exclude(kind=Order.REQUEST).count(),
            'seller_checks_waiting': SellerCheck.objects.filter(status=SellerCheck.PENDING, user__is_active=True).count(),
            'order_problems_open': OrderReport.objects.filter(resolved=False).count(),
            'signups_by_day': _series(User.objects.all(), 'date_joined'),
            'posts_by_day': _series(Post.objects.all(), 'created_at'),
        })


# ---------------- users ----------------
USER_ORDERING = {'date_joined', '-date_joined', 'last_login', '-last_login', '-post_count', '-reports_against'}


class UserListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = admin_users()
        status = p.get('status', 'all')
        if status == 'active':
            qs = qs.filter(is_active=True)
        elif status == 'inactive':
            qs = qs.filter(is_active=False)
        elif status == 'staff':
            qs = qs.filter(Q(is_staff=True) | Q(is_superuser=True))
        qs = _tokens_filter(qs, p.get('q'), ['username', 'email', 'first_name', 'last_name'])
        ordering = p.get('ordering') if p.get('ordering') in USER_ORDERING else '-date_joined'
        return paginate(self, request, qs.order_by(ordering, '-id'), StandardPage, AdminUserSerializer)

    @transaction.atomic
    def post(self, request):
        """Add a staff account: a new one, because staff accounts cannot use Hubbly itself. Superusers only."""
        if not request.user.is_superuser:
            raise PermissionDenied('Only a superuser can add staff.')
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = s.save(is_staff=True)
        log_action(request.user, 'staff_created', 'user', user.pk, user.username)
        return Response(AdminUserSerializer(get_object_or_404(admin_users(), pk=user.pk), context={'request': request}).data, status=201)


def _account_to_manage(request, pk):
    """The account staff want to act on, once it is one they may act on: never their own, never a superuser, staff only by a superuser."""
    target, me = get_object_or_404(User, pk=pk), request.user
    if target.pk == me.pk:
        raise serializers.ValidationError({'detail': 'You cannot change your own account here.'})
    if target.is_superuser:
        raise serializers.ValidationError({'detail': 'Superusers can only be managed from the Django admin.'})
    if target.is_staff and not me.is_superuser:
        raise PermissionDenied('Only a superuser can manage staff accounts.')
    return target


class UserDetailView(StaffOnly):
    def get(self, request, pk):
        user = get_object_or_404(admin_users(), pk=pk)
        data = AdminUserDetailSerializer(user, context={'request': request}).data
        recent = admin_posts(Post.objects.filter(author=user)).order_by('-id')[:5]
        data['recent_posts'] = AdminPostSerializer(recent, many=True, context={'request': request}).data
        reports = list(Report.objects.filter(user=user).select_related(*REPORT_RELATED).order_by('-id')[:5])
        data['recent_reports'] = AdminReportSerializer(
            reports, many=True, context={'request': request, 'post_map': post_map_for(reports)}).data
        return Response(data)

    @transaction.atomic
    def patch(self, request, pk):
        target, me = _account_to_manage(request, pk), request.user
        s = UserPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if 'is_staff' in d and not me.is_superuser:
            raise PermissionDenied('Only a superuser can manage staff accounts.')
        if d.get('is_staff') and not target.is_staff:
            raise serializers.ValidationError({'is_staff': ['Add a new staff account instead: this person would be locked out of Hubbly.']})
        note = d.get('note', '')
        if 'is_active' in d and d['is_active'] != target.is_active:
            target.is_active = d['is_active']
            log_action(me, 'user_activated' if target.is_active else 'user_deactivated', 'user', target.pk, target.username, note)
        if 'is_staff' in d and d['is_staff'] != target.is_staff:
            target.is_staff = False
            log_action(me, 'staff_revoked', 'user', target.pk, target.username, note)
        target.save(update_fields=['is_active', 'is_staff'])
        return Response(AdminUserSerializer(get_object_or_404(admin_users(), pk=pk), context={'request': request}).data)

    @transaction.atomic
    def delete(self, request, pk):
        """Close the account for good, by the same rules as when the person does it themselves. Superusers only."""
        target = _account_to_manage(request, pk)
        if not request.user.is_superuser:
            raise PermissionDenied('Only a superuser can delete an account.')
        log_action(request.user, 'user_deleted', 'user', target.pk, target.username, request.query_params.get('note', ''))
        close_account(target)
        return Response(status=204)


class UserSignOutView(StaffOnly):
    @transaction.atomic
    def post(self, request, pk):
        """Every device has to sign in again (at the latest when its access token runs out, `ACCESS_MINUTES`)."""
        target = _account_to_manage(request, pk)
        revoke_sessions(target)
        log_action(request.user, 'user_signed_out', 'user', target.pk, target.username, str(request.data.get('note', '')))
        return Response(status=204)


# ---------------- posts ----------------
class PostListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = Post.objects.all()
        if p.get('kind') in ('post', 'listing', 'share', 'reel'):
            qs = qs.filter(kind=p['kind'])
        if p.get('privacy') in ('public', 'friends', 'only_me'):
            qs = qs.filter(privacy=p['privacy'])
        if p.get('author'):
            qs = qs.filter(author__username__iexact=p['author'])
        if p.get('group', '').isdigit():
            qs = qs.filter(group_id=int(p['group']))
        if p.get('reported') in ('1', 'true'):
            qs = qs.filter(reports__resolved=False).distinct()
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(content__icontains=q) | Q(listing__title__icontains=q) | Q(author__username__icontains=q))
        return paginate(self, request, admin_posts(qs), NewestFirstCursor, AdminPostSerializer)


class PostDetailView(StaffOnly):
    def _get(self, pk):
        return get_object_or_404(admin_posts(), pk=pk)

    def get(self, request, pk):
        post = self._get(pk)
        data = AdminPostSerializer(post, context={'request': request}).data
        reports = Report.objects.filter(post=post).select_related('reporter', 'resolved_by').order_by('-id')
        data['reports'] = AdminReportBriefSerializer(reports, many=True, context={'request': request}).data
        return Response(data)

    @transaction.atomic
    def delete(self, request, pk):
        post = get_object_or_404(Post.objects.select_related('author'), pk=pk)
        log_action(request.user, 'post_deleted', 'post', post.pk, f'@{post.author.username}: {post.content[:80]}',
                   request.query_params.get('note', ''))
        post.delete()
        return Response(status=204)


class PostHideView(StaffOnly):
    hide = True

    @transaction.atomic
    def post(self, request, pk):
        post = get_object_or_404(Post.objects.select_related('author'), pk=pk)
        post.is_hidden = self.hide
        post.save(update_fields=['is_hidden'])
        log_action(request.user, 'post_hidden' if self.hide else 'post_unhidden', 'post', post.pk,
                   f'@{post.author.username}: {post.content[:80]}', str(request.data.get('note', ''))[:500])
        return Response(AdminPostSerializer(get_object_or_404(admin_posts(), pk=pk), context={'request': request}).data)


class PostUnhideView(PostHideView):
    hide = False


# ---------------- comments ----------------
class CommentListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = Comment.objects.select_related('author')
        if p.get('author'):
            qs = qs.filter(author__username__iexact=p['author'])
        qs = _tokens_filter(qs, p.get('q'), ['content'])
        return paginate(self, request, qs, NewestFirstCursor, AdminCommentSerializer)


class CommentDetailView(StaffOnly):
    @transaction.atomic
    def delete(self, request, pk):
        c = get_object_or_404(Comment.objects.select_related('author'), pk=pk)
        log_action(request.user, 'comment_deleted', 'comment', c.pk, f'@{c.author.username}: {c.content[:80]}',
                   request.query_params.get('note', ''))
        c.delete()
        return Response(status=204)


# ---------------- reports ----------------
# What staff can do about each kind of report. dismiss and deactivate_author fit all of them.
REPORT_ACTIONS = {'hide_post': Report.POST, 'delete_post': Report.POST, 'delete_comment': Report.COMMENT}


class ReportListView(StaffOnly):
    def get(self, request):
        p = request.query_params
        qs = Report.objects.select_related(*REPORT_RELATED)
        status = p.get('status', 'open')
        if status == 'open':
            qs = qs.filter(resolved=False)
        elif status == 'resolved':
            qs = qs.filter(resolved=True)
        if p.get('kind') in (Report.POST, Report.USER, Report.COMMENT, Report.MESSAGE):
            qs = qs.filter(kind=p['kind'])
        if p.get('reason') in Report.REASONS:
            qs = qs.filter(reason=p['reason'])
        paginator = NewestFirstCursor()
        page = paginator.paginate_queryset(qs, request, view=self)
        ctx = {'request': request, 'post_map': post_map_for(page)}
        return paginator.get_paginated_response(AdminReportSerializer(page, many=True, context=ctx).data)


class ReportResolveView(StaffOnly):
    @transaction.atomic
    def post(self, request, pk):
        report = get_object_or_404(Report.objects.select_related('user', 'post', 'comment'), pk=pk)
        s = ResolveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        action, note = s.validated_data['action'], s.validated_data['note']
        if report.resolved:
            raise serializers.ValidationError({'detail': 'This report is already resolved.'})
        if REPORT_ACTIONS.get(action, report.kind) != report.kind:
            raise serializers.ValidationError({'action': ['That does not fit this kind of report.']})
        post, author, me = report.post, report.user, request.user
        label = f'@{author.username}: {(post.content if post else report.excerpt)[:80]}'
        target_id = post.pk if post else report.comment_id or report.message_id or author.pk
        open_reports = Report.objects.filter(pk__in=list(report.same_target().values_list('pk', flat=True)))

        if action == 'delete_post':
            n = open_reports.count()
            log_action(me, 'report_post_deleted', 'post', post.pk, label, note)
            post.delete()
            return Response({'resolved': n, 'report': None})

        resolution = {'dismiss': 'dismissed', 'hide_post': 'post_hidden', 'delete_comment': 'comment_deleted',
                      'deactivate_author': 'author_deactivated'}[action]
        if post and action in ('hide_post', 'deactivate_author'):
            post.is_hidden = True
            post.save(update_fields=['is_hidden'])
        if action == 'deactivate_author':
            if author.pk == me.pk or author.is_superuser or (author.is_staff and not me.is_superuser):
                raise serializers.ValidationError({'detail': 'You are not allowed to deactivate this account.'})
            author.is_active = False
            author.save(update_fields=['is_active'])
            log_action(me, 'user_deactivated', 'user', author.pk, author.username, f'via report #{report.pk}. {note}')
        if action == 'delete_comment' and report.comment:
            report.comment.delete()      # the reports stay, with their copy of the words
        n = open_reports.update(resolved=True, resolution=resolution, resolved_by=me, resolved_at=timezone.now())
        log_action(me, f'report_{action}', report.kind, target_id, label, note)
        fresh = Report.objects.select_related(*REPORT_RELATED).get(pk=report.pk)
        ctx = {'request': request, 'post_map': post_map_for([fresh])}
        return Response({'resolved': n, 'report': AdminReportSerializer(fresh, context=ctx).data})


# ---------------- groups & log ----------------
class GroupListView(StaffOnly):
    def get(self, request):
        qs = Group.objects.select_related('created_by').annotate(
            member_count=Count('memberships', filter=Q(memberships__status=Membership.APPROVED), distinct=True),
            posts_count=_count(Post.objects.filter(group=OuterRef('pk')), 'group'),
        ).order_by('-id')
        qs = _tokens_filter(qs, request.query_params.get('q'), ['name', 'description'])
        return paginate(self, request, qs, StandardPage, AdminGroupSerializer, {'membership_map': {}})


class GroupDetailView(StaffOnly):
    @transaction.atomic
    def delete(self, request, pk):
        g = get_object_or_404(Group, pk=pk)
        log_action(request.user, 'group_deleted', 'group', g.pk, g.name, request.query_params.get('note', ''))
        g.delete()
        return Response(status=204)


class SellerCheckListView(StaffOnly):
    """`?status=pending|approved`: shops waiting for the Verified mark (longest wait first), and those that have it."""

    def get(self, request):
        status = request.query_params.get('status', SellerCheck.PENDING)
        qs = SellerCheck.objects.filter(status=status, user__is_active=True).select_related('user', 'decided_by')
        return paginate(self, request, qs, StandardPage, SellerCheckSerializer)


class SellerCheckDecideView(StaffOnly):
    def post(self, request, pk):
        s = SellerDecisionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        get_object_or_404(SellerCheck, pk=pk)
        return Response(SellerCheckSerializer(seller_check.decide(pk, request.user, **s.validated_data)).data)


class LogListView(StaffOnly):
    def get(self, request):
        return paginate(self, request, ModerationLog.objects.select_related('admin'), NewestFirstCursor,
                        ModerationLogSerializer)
