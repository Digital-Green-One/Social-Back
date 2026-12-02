from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from apps.core.mixins import ListWithContextMixin, paginate
from apps.core.pagination import NewestFirstCursor, StandardPage
from apps.notifications.services import notify
from apps.posts.selectors import annotate_posts, visible_posts
from apps.posts.serializers import PostSerializer

from .models import Group, Membership
from .serializers import GroupSerializer, GroupWriteSerializer, MembershipSerializer, RoleSerializer


def with_counts(qs):
    return qs.select_related('created_by').annotate(
        member_count=Count('memberships', filter=Q(memberships__status=Membership.APPROVED)))


class GroupViewSet(ListWithContextMixin, GenericViewSet):
    serializer_class = GroupSerializer
    lookup_value_regex = r'\d+'

    def get_queryset(self):
        qs = with_counts(Group.objects.all()).order_by('-id')
        q = (self.request.query_params.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
        if self.request.query_params.get('mine') in ('1', 'true'):
            # Subquery (not a join) so member_count is not narrowed to the viewer's own row.
            qs = qs.filter(pk__in=Membership.objects.filter(
                user=self.request.user, status=Membership.APPROVED).values('group_id'))
        return qs

    def _ctx(self, groups):
        ms = Membership.objects.filter(user=self.request.user, group__in=[g.pk for g in groups])
        return {'membership_map': {m.group_id: m for m in ms}}

    def build_list_context(self, items):
        return self._ctx(items)

    def _one(self, pk):
        return get_object_or_404(with_counts(Group.objects.all()), pk=pk)

    def _out(self, group, status=200):
        return Response(GroupSerializer(group, context={'request': self.request, **self._ctx([group])}).data, status=status)

    def _membership(self, group):
        return Membership.objects.filter(group=group, user=self.request.user).first()

    def _require_staff(self, group, admin_only=False):
        m = self._membership(group)
        if not (m and m.is_staff and (not admin_only or m.role == Membership.ADMIN)):
            raise PermissionDenied('Only group admins can do that.' if admin_only else 'Only group admins and moderators can do that.')
        return m

    def _require_member_for_private(self, group):
        m = self._membership(group)
        if group.privacy == Group.PRIVATE and not (m and m.status == Membership.APPROVED):
            raise PermissionDenied('This is a private group. Join to see its content.')

    @transaction.atomic
    def create(self, request):
        s = GroupWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        group = s.save(created_by=request.user)
        Membership.objects.create(group=group, user=request.user, role=Membership.ADMIN, status=Membership.APPROVED)
        return self._out(self._one(group.pk), 201)

    def retrieve(self, request, pk=None):
        return self._out(self._one(pk))

    def partial_update(self, request, pk=None):
        group = self._one(pk)
        self._require_staff(group, admin_only=True)
        s = GroupWriteSerializer(group, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        if 'cover' in s.validated_data and group.cover:
            group.cover.delete(save=False)
        s.save()
        return self._out(self._one(pk))

    def destroy(self, request, pk=None):
        group = self._one(pk)
        self._require_staff(group, admin_only=True)
        group.delete()
        return Response(status=204)

    # ---- membership ----
    @action(detail=True, methods=['post'])
    def join(self, request, pk=None):
        group = self._one(pk)
        m = self._membership(group)
        if not m:
            approved = group.privacy == Group.PUBLIC
            m = Membership.objects.create(group=group, user=request.user,
                                          status=Membership.APPROVED if approved else Membership.PENDING)
            if not approved:
                for admin in Membership.objects.filter(group=group, role=Membership.ADMIN,
                                                       status=Membership.APPROVED).select_related('user'):
                    notify(admin.user, request.user, 'group_join_request', group=group)
        return Response({'my_status': 'member' if m.status == Membership.APPROVED else 'pending'})

    @action(detail=True, methods=['post'])
    def leave(self, request, pk=None):
        group = self._one(pk)
        m = self._membership(group)
        if not m:
            return Response(status=204)
        if m.role == Membership.ADMIN and m.status == Membership.APPROVED and not Membership.objects.filter(
                group=group, role=Membership.ADMIN, status=Membership.APPROVED).exclude(pk=m.pk).exists():
            raise serializers.ValidationError({'detail': 'You are the only admin. Promote another admin first, or delete the group.'})
        m.delete()
        return Response(status=204)

    @action(detail=True, methods=['get'])
    def members(self, request, pk=None):
        group = self._one(pk)
        self._require_member_for_private(group)
        qs = Membership.objects.filter(group=group, status=Membership.APPROVED).select_related('user').order_by('id')
        return paginate(self, request, qs, StandardPage, MembershipSerializer)

    @action(detail=True, methods=['get'], url_path='requests')
    def requests_list(self, request, pk=None):
        group = self._one(pk)
        self._require_staff(group)
        qs = Membership.objects.filter(group=group, status=Membership.PENDING).select_related('user').order_by('id')
        return paginate(self, request, qs, StandardPage, MembershipSerializer)

    def _pending(self, group, membership_id):
        self._require_staff(group)
        return get_object_or_404(Membership, pk=membership_id, group=group, status=Membership.PENDING)

    @action(detail=True, methods=['post'], url_path=r'requests/(?P<membership_id>\d+)/approve')
    def approve(self, request, pk=None, membership_id=None):
        group = self._one(pk)
        m = self._pending(group, membership_id)
        m.status = Membership.APPROVED
        m.save(update_fields=['status'])
        notify(m.user, request.user, 'group_approved', group=group)
        return Response(MembershipSerializer(m).data)

    @action(detail=True, methods=['post'], url_path=r'requests/(?P<membership_id>\d+)/reject')
    def reject(self, request, pk=None, membership_id=None):
        group = self._one(pk)
        self._pending(group, membership_id).delete()
        return Response(status=204)

    @action(detail=True, methods=['post'], url_path=r'members/(?P<user_id>\d+)/role')
    def set_role(self, request, pk=None, user_id=None):
        group = self._one(pk)
        self._require_staff(group, admin_only=True)
        target = get_object_or_404(Membership, group=group, user_id=user_id, status=Membership.APPROVED)
        s = RoleSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        new_role = s.validated_data['role']
        if target.role == Membership.ADMIN and new_role != Membership.ADMIN and not Membership.objects.filter(
                group=group, role=Membership.ADMIN, status=Membership.APPROVED).exclude(pk=target.pk).exists():
            raise serializers.ValidationError({'detail': 'A group needs at least one admin.'})
        target.role = new_role
        target.save(update_fields=['role'])
        return Response(MembershipSerializer(target).data)

    @action(detail=True, methods=['delete'], url_path=r'members/(?P<user_id>\d+)')
    def remove_member(self, request, pk=None, user_id=None):
        group = self._one(pk)
        me = self._require_staff(group)
        target = get_object_or_404(Membership, group=group, user_id=user_id)
        if target.user_id == request.user.pk:
            raise serializers.ValidationError({'detail': 'Use "leave group" to remove yourself.'})
        if target.role != Membership.MEMBER and me.role != Membership.ADMIN:
            raise PermissionDenied('Only admins can remove admins or moderators.')
        target.delete()
        return Response(status=204)

    @action(detail=True, methods=['get'], url_path='posts')
    def group_posts(self, request, pk=None):
        group = self._one(pk)
        self._require_member_for_private(group)
        qs = annotate_posts(visible_posts(request.user).filter(group=group), request.user)
        return paginate(self, request, qs, NewestFirstCursor, PostSerializer)
