from django.db.models import Q
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import MEMBER, User
from apps.accounts.serializers import UserWithStatusSerializer
from apps.communities.models import Group, Membership
from apps.communities.serializers import GroupSerializer
from apps.friends.services import blocked_ids, relationship_map
from apps.posts.models import Post
from apps.posts.selectors import annotate_posts, visible_posts
from apps.posts.serializers import PostSerializer


class SearchView(APIView):
    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            raise serializers.ValidationError({'q': ['Type at least 2 characters.']})
        me = request.user
        ctx = {'request': request}

        users_qs = User.objects.filter(**MEMBER).exclude(pk__in=blocked_ids(me))
        for token in q.split()[:4]:
            users_qs = users_qs.filter(Q(username__icontains=token) | Q(first_name__icontains=token) | Q(last_name__icontains=token))
        users = list(users_qs.order_by('first_name', 'username')[:10])

        groups = list(Group.objects.filter(Q(name__icontains=q) | Q(description__icontains=q))
                      .select_related('created_by').order_by('-id')[:10])
        for g in groups:  # member counts for the few results (cheap, 10 max)
            g.member_count = Membership.objects.filter(group=g, status=Membership.APPROVED).count()
        memberships = {m.group_id: m for m in Membership.objects.filter(user=me, group__in=groups)}

        visible = visible_posts(me)
        posts = annotate_posts(visible.exclude(kind=Post.LISTING).filter(content__icontains=q), me).order_by('-id')[:20]
        listings = annotate_posts(
            visible.filter(kind=Post.LISTING).filter(Q(listing__title__icontains=q) | Q(content__icontains=q)), me
        ).order_by('-id')[:20]

        return Response({
            'users': UserWithStatusSerializer(users, many=True, context={
                **ctx, 'status_map': relationship_map(me, [u.pk for u in users])}).data,
            'groups': GroupSerializer(groups, many=True, context={**ctx, 'membership_map': memberships}).data,
            'posts': PostSerializer(posts, many=True, context=ctx).data,
            'listings': PostSerializer(listings, many=True, context=ctx).data,
        })
