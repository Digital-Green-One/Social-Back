import re

from django.contrib.auth import password_validation
from rest_framework import serializers

from apps.core.fields import RelativeImageField
from apps.core.places import CITIES
from apps.core.uploads import sanitize_image, validate_image_file
from apps.fintech.direct.phone import normalize

from . import seller_check
from .models import User

RESERVED = {'me', 'admin', 'api', 'root', 'support', 'settings'}


class MiniUserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)
    avatar = RelativeImageField(read_only=True)
    verified_seller = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'username', 'full_name', 'first_name', 'last_name', 'avatar', 'verified_seller']
        read_only_fields = fields

    def get_verified_seller(self, obj):
        return obj.seller_verified_at is not None


class UserWithStatusSerializer(MiniUserSerializer):
    """Mini user + the viewer's relationship to them (needs context['status_map'])."""
    friendship_status = serializers.SerializerMethodField()

    class Meta(MiniUserSerializer.Meta):
        fields = MiniUserSerializer.Meta.fields + ['friendship_status']
        read_only_fields = fields

    def get_friendship_status(self, obj):
        viewer = self.context['request'].user
        if obj.pk == viewer.pk:
            return 'self'
        return self.context.get('status_map', {}).get(obj.pk, 'none')


class MeSerializer(MiniUserSerializer):
    cover = RelativeImageField(read_only=True)

    class Meta:
        model = User
        fields = MiniUserSerializer.Meta.fields + [
            'email', 'bio', 'location', 'city', 'available_now', 'language', 'workplace', 'education', 'website', 'birthday', 'cover', 'date_joined',
            'shop_hours', 'shop_areas', 'shop_phone', 'shop_address', 'is_staff', 'is_superuser', 'email_verified', 'email_notifications', 'can_verify_email',
        ]
        read_only_fields = fields

    can_verify_email = serializers.SerializerMethodField()

    def get_can_verify_email(self, obj):
        """Is there a way to verify at all? False when the server has no email credentials, so the page never nags for something
        impossible."""
        from apps.core.mail import mail_enabled
        return mail_enabled()


class MeUpdateSerializer(serializers.ModelSerializer):
    avatar = serializers.ImageField(required=False, validators=[validate_image_file])
    cover = serializers.ImageField(required=False, validators=[validate_image_file])
    remove_avatar = serializers.BooleanField(required=False, write_only=True)
    remove_cover = serializers.BooleanField(required=False, write_only=True)
    first_name = serializers.CharField(max_length=60, required=False)
    last_name = serializers.CharField(max_length=60, required=False)
    city = serializers.ChoiceField(choices=CITIES, required=False, allow_blank=True)
    shop_phone = serializers.CharField(max_length=20, required=False, allow_blank=True)

    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'bio', 'location', 'city', 'available_now', 'language', 'workplace', 'education', 'website', 'birthday',
                  'shop_hours', 'shop_areas', 'shop_phone', 'shop_address', 'avatar', 'cover', 'remove_avatar', 'remove_cover', 'email_notifications']

    def validate_shop_phone(self, v):
        try:
            return normalize(v) if v.strip() else ''
        except ValueError as e:
            raise serializers.ValidationError(str(e))

    def validate_first_name(self, v):
        if not v.strip():
            raise serializers.ValidationError('First name is required.')
        return v.strip()

    def validate_avatar(self, f):
        return sanitize_image(f)

    def validate_cover(self, f):
        return sanitize_image(f)

    def update(self, instance, validated):
        for flag, field in (('remove_avatar', 'avatar'), ('remove_cover', 'cover')):
            if validated.pop(flag, False) and field not in validated:
                getattr(instance, field).delete(save=False)
                setattr(instance, field, None)
        # Replacing a file: drop the old one from storage.
        for field in ('avatar', 'cover'):
            if field in validated and getattr(instance, field):
                getattr(instance, field).delete(save=False)
        if instance.seller_verified_at and any(validated.get(f, getattr(instance, f)) != getattr(instance, f) for f in ('first_name', 'last_name')):
            seller_check.name_changed(instance)
        return super().update(instance, validated)


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=30)
    email = serializers.EmailField()
    first_name = serializers.CharField(max_length=60)
    last_name = serializers.CharField(max_length=60, required=False, allow_blank=True, default='')
    password = serializers.CharField(write_only=True, max_length=128)

    def validate_username(self, v):
        v = v.strip()
        if not re.fullmatch(r'[A-Za-z0-9_]{3,30}', v):
            raise serializers.ValidationError('Use 3-30 letters, numbers or underscores.')
        if v.lower() in RESERVED or User.objects.filter(username__iexact=v).exists():
            raise serializers.ValidationError('This username is not available.')
        return v

    def validate_email(self, v):
        v = v.strip().lower()
        if User.objects.filter(email__iexact=v).exists():
            raise serializers.ValidationError('This email is already registered.')
        return v

    def validate_first_name(self, v):
        if not v.strip():
            raise serializers.ValidationError('First name is required.')
        return v.strip()

    def validate(self, attrs):
        candidate = User(username=attrs['username'], email=attrs['email'], first_name=attrs['first_name'])
        try:
            password_validation.validate_password(attrs['password'], candidate)
        except Exception as e:  # django ValidationError -> DRF
            raise serializers.ValidationError({'password': list(getattr(e, 'messages', [str(e)]))})
        return attrs

    def create(self, validated):
        return User.objects.create_user(**validated)


class TokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=500)


class LoginSerializer(serializers.Serializer):
    login = serializers.CharField()
    password = serializers.CharField()
    staff_app = serializers.BooleanField(default=False)     # sent by the admin app, the only place staff sign in


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(max_length=128)


class PasswordChangeSerializer(serializers.Serializer):
    old_password = serializers.CharField()
    new_password = serializers.CharField(max_length=128)
    # The caller's own refresh token: that one session stays signed in, every other one is revoked. Omit it and all are.
    refresh = serializers.CharField(required=False, allow_blank=True, write_only=True)


class ProfileSerializer(MiniUserSerializer):
    cover = RelativeImageField(read_only=True)

    class Meta:
        model = User
        fields = MiniUserSerializer.Meta.fields + [
            'cover', 'bio', 'location', 'city', 'available_now', 'workplace', 'education', 'website', 'date_joined', 'shop_hours', 'shop_areas', 'shop_phone', 'shop_address',
        ]
        read_only_fields = fields
