from rest_framework import serializers

from apps.accounts.models import SellerCheck, User
from apps.accounts.serializers import MiniUserSerializer
from apps.core.fields import RelativeImageField
from apps.communities.models import Group
from apps.communities.serializers import GroupSerializer
from apps.posts.models import Comment, Post
from apps.posts.serializers import MediaSerializer, listing_dict

from .models import ModerationLog


class AdminUserSerializer(serializers.ModelSerializer):
    """Expects a queryset passed through views.admin_users()."""
    full_name = serializers.CharField(read_only=True)
    avatar = serializers.SerializerMethodField()
    post_count = serializers.IntegerField(read_only=True)
    comment_count = serializers.IntegerField(read_only=True)
    friend_count = serializers.IntegerField(read_only=True)
    reports_against = serializers.IntegerField(read_only=True)

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'full_name', 'avatar', 'is_active', 'is_staff', 'is_superuser',
                  'date_joined', 'last_login', 'post_count', 'comment_count', 'friend_count', 'reports_against']
        read_only_fields = fields

    def get_avatar(self, obj):
        return obj.avatar.url if obj.avatar else None


class AdminUserDetailSerializer(AdminUserSerializer):
    cover = serializers.SerializerMethodField()

    class Meta(AdminUserSerializer.Meta):
        fields = AdminUserSerializer.Meta.fields + ['bio', 'location', 'workplace', 'education', 'website',
                                                    'birthday', 'cover']
        read_only_fields = fields

    def get_cover(self, obj):
        return obj.cover.url if obj.cover else None


class AdminPostSerializer(serializers.ModelSerializer):
    """Expects a queryset passed through views.admin_posts()."""
    author = MiniUserSerializer(read_only=True)
    group = serializers.SerializerMethodField()
    media = MediaSerializer(many=True, read_only=True)
    listing = serializers.SerializerMethodField()
    comment_count = serializers.IntegerField(read_only=True)
    reaction_count = serializers.IntegerField(read_only=True)
    report_count = serializers.IntegerField(read_only=True)
    open_report_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Post
        fields = ['id', 'kind', 'author', 'group', 'content', 'privacy', 'is_hidden', 'created_at', 'media',
                  'comment_count', 'reaction_count', 'report_count', 'open_report_count', 'listing']
        read_only_fields = fields

    def get_group(self, obj):
        return {'id': obj.group_id, 'name': obj.group.name} if obj.group_id else None

    def get_listing(self, obj):
        return listing_dict(obj)


class AdminReportSerializer(serializers.ModelSerializer):
    reporter = MiniUserSerializer(read_only=True, allow_null=True)
    resolved_by = MiniUserSerializer(read_only=True, allow_null=True)
    user = MiniUserSerializer(read_only=True, allow_null=True)
    post = serializers.SerializerMethodField()
    comment_post = serializers.IntegerField(source='comment.post_id', read_only=True, default=None)
    image = serializers.SerializerMethodField()

    class Meta:
        from apps.posts.models import Report
        model = Report
        fields = ['id', 'reason', 'details', 'resolved', 'resolution', 'resolved_by', 'resolved_at', 'created_at',
                  'reporter', 'kind', 'user', 'post', 'excerpt', 'comment_post', 'image']
        read_only_fields = fields

    def get_image(self, obj):
        return obj.message.image.url if obj.message and obj.message.image else None

    def get_post(self, obj):
        posts = self.context.get('post_map')
        if posts is None or obj.post_id not in posts:
            return None
        return AdminPostSerializer(posts[obj.post_id], context=self.context).data


class AdminReportBriefSerializer(AdminReportSerializer):
    class Meta(AdminReportSerializer.Meta):
        fields = [f for f in AdminReportSerializer.Meta.fields if f not in ('kind', 'user', 'post', 'excerpt', 'comment_post', 'image')]
        read_only_fields = fields


class AdminCommentSerializer(serializers.ModelSerializer):
    author = MiniUserSerializer(read_only=True)
    post_id = serializers.IntegerField(read_only=True)
    parent = serializers.IntegerField(source='parent_id', read_only=True)

    class Meta:
        model = Comment
        fields = ['id', 'post_id', 'author', 'content', 'parent', 'created_at']
        read_only_fields = fields


class AdminGroupSerializer(GroupSerializer):
    posts_count = serializers.IntegerField(read_only=True)

    class Meta(GroupSerializer.Meta):
        fields = GroupSerializer.Meta.fields + ['posts_count']
        read_only_fields = fields


class ModerationLogSerializer(serializers.ModelSerializer):
    admin = MiniUserSerializer(read_only=True, allow_null=True)

    class Meta:
        model = ModerationLog
        fields = ['id', 'admin', 'action', 'target_type', 'target_id', 'target_label', 'note', 'created_at']
        read_only_fields = fields


class SellerCheckSerializer(serializers.ModelSerializer):
    user = MiniUserSerializer(read_only=True)
    decided_by = MiniUserSerializer(read_only=True, allow_null=True)
    photo = RelativeImageField(read_only=True)

    class Meta:
        model = SellerCheck
        fields = ['id', 'user', 'shop_name', 'photo', 'status', 'reason', 'decided_by', 'sent_at']
        read_only_fields = fields


class SellerDecisionSerializer(serializers.Serializer):
    approve = serializers.BooleanField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=300, default='')


class UserPatchSerializer(serializers.Serializer):
    is_active = serializers.BooleanField(required=False)
    is_staff = serializers.BooleanField(required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=500, default='')


class ResolveSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=['dismiss', 'hide_post', 'delete_post', 'delete_comment', 'deactivate_author'])
    note = serializers.CharField(required=False, allow_blank=True, max_length=500, default='')
