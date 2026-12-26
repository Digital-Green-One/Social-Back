from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer
from apps.core.fields import RelativeFileField
from apps.friends.services import blocked_ids

from .models import REACTION_TYPES, Comment, Post, PostMedia, Report


class MediaSerializer(serializers.ModelSerializer):
    url = RelativeFileField(source='file', read_only=True)

    class Meta:
        model = PostMedia
        fields = ['id', 'url', 'type', 'duration']
        read_only_fields = fields


def listing_dict(post):
    listing = getattr(post, 'listing', None)  # missing reverse one-to-one -> AttributeError -> None
    if not listing:
        return None
    return {'title': listing.title, 'price': str(listing.price), 'currency': listing.currency,
            'category': listing.category, 'condition': listing.condition, 'location': listing.location, 'city': listing.city, 'quantity': listing.quantity,
            'status': listing.status}


class EmbeddedPostSerializer(serializers.ModelSerializer):
    """The original post inside a share: content only, no counts or viewer state."""
    author = MiniUserSerializer(read_only=True)
    group = serializers.SerializerMethodField()
    media = MediaSerializer(many=True, read_only=True)
    listing = serializers.SerializerMethodField()

    class Meta:
        model = Post
        fields = ['id', 'kind', 'author', 'group', 'content', 'privacy', 'created_at', 'media', 'listing']
        read_only_fields = fields

    def get_group(self, obj):
        return {'id': obj.group_id, 'name': obj.group.name} if obj.group_id else None

    def get_listing(self, obj):
        return listing_dict(obj)


class PostSerializer(EmbeddedPostSerializer):
    """Expects a queryset passed through posts.selectors.annotate_posts."""
    updated_at = serializers.SerializerMethodField()
    is_edited = serializers.SerializerMethodField()
    reaction_count = serializers.SerializerMethodField()
    reactions = serializers.SerializerMethodField()
    my_reaction = serializers.CharField(source='my_reaction_type', read_only=True, allow_null=True)
    comment_count = serializers.IntegerField(source='comment_total', read_only=True)
    share_count = serializers.IntegerField(source='share_total', read_only=True)
    saved = serializers.BooleanField(source='is_saved', read_only=True)
    is_mine = serializers.SerializerMethodField()
    shared_post = serializers.SerializerMethodField()
    share_unavailable = serializers.SerializerMethodField()

    class Meta(EmbeddedPostSerializer.Meta):
        fields = ['id', 'kind', 'author', 'group', 'content', 'privacy', 'created_at', 'updated_at', 'is_edited',
                  'media', 'reaction_count', 'reactions', 'my_reaction', 'comment_count', 'share_count', 'saved',
                  'is_mine', 'shared_post', 'share_unavailable', 'listing']
        read_only_fields = fields

    def get_is_edited(self, obj):
        return obj.edited_at is not None

    def get_updated_at(self, obj):
        return serializers.DateTimeField().to_representation(obj.edited_at or obj.created_at)

    def get_reactions(self, obj):
        return {t: getattr(obj, f'rc_{t}') for t in REACTION_TYPES if getattr(obj, f'rc_{t}', 0)}

    def get_reaction_count(self, obj):
        return sum(getattr(obj, f'rc_{t}', 0) for t in REACTION_TYPES)

    def get_is_mine(self, obj):
        return obj.author_id == self.context['request'].user.pk

    def _blocked(self):
        """Who the viewer has a block with (either way), looked up once per request and shared by every row of a list."""
        ctx = self.context
        if '_blocked_ids' not in ctx:
            ctx['_blocked_ids'] = blocked_ids(ctx['request'].user)
        return ctx['_blocked_ids']

    def _original_ok(self, obj):
        o = obj.shared_post
        # Only public, non-group originals are shareable; if that changed later, hide it from the share.
        if not (o and o.group_id is None and o.privacy == Post.PUBLIC):
            return False
        # The same two rules `visible_posts` applies everywhere else: a post a moderator hid stays hidden inside shares
        # (its own author still sees it), and a person the viewer has a block with is not shown through someone else's share.
        if o.is_hidden and o.author_id != self.context['request'].user.pk:
            return False
        return o.author_id not in self._blocked()

    def get_shared_post(self, obj):
        if obj.kind != Post.SHARE or not self._original_ok(obj):
            return None
        return EmbeddedPostSerializer(obj.shared_post, context=self.context).data

    def get_share_unavailable(self, obj):
        return obj.kind == Post.SHARE and not self._original_ok(obj)


class PostCreateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=[Post.POST, Post.REEL], default=Post.POST)   # listings and shares have their own endpoints
    content = serializers.CharField(required=False, allow_blank=True, max_length=5000, default='')
    privacy = serializers.ChoiceField(choices=[c[0] for c in Post.PRIVACY], default=Post.PUBLIC)
    group = serializers.IntegerField(required=False, allow_null=True)
    media = serializers.ListField(child=serializers.FileField(), required=False, max_length=10)


class PostUpdateSerializer(serializers.Serializer):
    content = serializers.CharField(required=False, allow_blank=True, max_length=5000)
    privacy = serializers.ChoiceField(choices=[c[0] for c in Post.PRIVACY], required=False)


class ShareSerializer(serializers.Serializer):
    content = serializers.CharField(required=False, allow_blank=True, max_length=5000, default='')
    privacy = serializers.ChoiceField(choices=[c[0] for c in Post.PRIVACY], default=Post.PUBLIC)


class ReactSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=REACTION_TYPES)


class ReportSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(choices=Report.REASONS)
    details = serializers.CharField(required=False, allow_blank=True, max_length=500, default='')


class CommentSerializer(serializers.ModelSerializer):
    author = MiniUserSerializer(read_only=True)
    post = serializers.IntegerField(source='post_id', read_only=True)
    parent = serializers.IntegerField(source='parent_id', read_only=True)
    is_edited = serializers.SerializerMethodField()
    like_count = serializers.IntegerField(read_only=True, default=0)
    liked = serializers.BooleanField(read_only=True, default=False)
    is_mine = serializers.SerializerMethodField()
    replies = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = ['id', 'post', 'author', 'content', 'parent', 'created_at', 'is_edited', 'like_count', 'liked',
                  'is_mine', 'replies']
        read_only_fields = fields

    def get_is_edited(self, obj):
        return obj.edited_at is not None

    def get_is_mine(self, obj):
        return obj.author_id == self.context['request'].user.pk

    def get_replies(self, obj):
        if obj.parent_id:
            return []
        # `replies` is prefetched (and annotated) by the view; a fresh comment has none.
        return CommentSerializer(obj.replies.all(), many=True, context=self.context).data


class CommentInputSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=2000)
    parent = serializers.IntegerField(required=False, allow_null=True)

    def validate_content(self, v):
        v = v.strip()
        if not v:
            raise serializers.ValidationError('Comment cannot be empty.')
        return v
