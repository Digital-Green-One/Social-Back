from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer
from apps.core.fields import RelativeImageField
from apps.core.uploads import sanitize_image, validate_image_file

from .models import Group, Membership


class GroupSerializer(serializers.ModelSerializer):
    cover = RelativeImageField(read_only=True)
    created_by = MiniUserSerializer(read_only=True, allow_null=True)
    member_count = serializers.IntegerField(read_only=True)
    my_status = serializers.SerializerMethodField()
    my_role = serializers.SerializerMethodField()

    class Meta:
        model = Group
        fields = ['id', 'name', 'description', 'privacy', 'cover', 'member_count', 'created_at', 'created_by',
                  'my_status', 'my_role']
        read_only_fields = fields

    def _membership(self, obj):
        return self.context.get('membership_map', {}).get(obj.pk)

    def get_my_status(self, obj):
        m = self._membership(obj)
        if not m:
            return None
        return 'member' if m.status == Membership.APPROVED else 'pending'

    def get_my_role(self, obj):
        m = self._membership(obj)
        return m.role if m and m.status == Membership.APPROVED else None


class GroupWriteSerializer(serializers.ModelSerializer):
    cover = serializers.ImageField(required=False, validators=[validate_image_file])
    name = serializers.CharField(max_length=100)

    class Meta:
        model = Group
        fields = ['name', 'description', 'privacy', 'cover']

    def validate_cover(self, f):
        return sanitize_image(f)

    def validate_name(self, v):
        v = v.strip()
        if len(v) < 3:
            raise serializers.ValidationError('Group name must be at least 3 characters.')
        return v


class MembershipSerializer(serializers.ModelSerializer):
    user = MiniUserSerializer(read_only=True)
    joined_at = serializers.DateTimeField(source='created_at', read_only=True)

    class Meta:
        model = Membership
        fields = ['id', 'user', 'role', 'status', 'joined_at']
        read_only_fields = fields


class RoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=[Membership.ADMIN, Membership.MODERATOR, Membership.MEMBER])
