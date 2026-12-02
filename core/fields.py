from rest_framework import serializers


class _RelativeURLMixin:
    """Return `/media/...` paths (no host) so the frontend can proxy media through its own origin."""

    def to_representation(self, value):
        if not value:
            return None
        try:
            return value.url
        except ValueError:
            return None


class RelativeFileField(_RelativeURLMixin, serializers.FileField):
    pass


class RelativeImageField(_RelativeURLMixin, serializers.ImageField):
    pass
