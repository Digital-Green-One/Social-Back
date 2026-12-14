from django.conf import settings
from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Message


class MessageSerializer(serializers.ModelSerializer):
    sender = MiniUserSerializer(read_only=True)
    about = serializers.SerializerMethodField()

    class Meta:
        model = Message
        fields = ['id', 'conversation', 'kind', 'sender', 'content', 'about', 'order_id', 'created_at']
        read_only_fields = fields

    def get_about(self, obj):
        """Listing card shown above the message. Needs select_related('about_post__listing') + prefetch('about_post__media')."""
        post = obj.about_post
        listing = getattr(post, 'listing', None) if post else None
        if listing is None:
            return None
        media = next(iter(post.media.all()), None)
        return {'id': post.pk, 'title': listing.title, 'price': str(listing.price), 'currency': listing.currency,
                'status': listing.status, 'thumbnail': media.file.url if media else None, 'seller_id': post.author_id,
                # Could a buyer pay this listing directly (the page still checks the seller is ready)? Same for everyone; the client hides it from the seller.
                'pay': bool(settings.FINTECH_ENABLED and settings.FINTECH_DIRECT_ENABLED and listing.status == 'available'
                            and listing.currency == settings.FINTECH_CURRENCY)}


class PaymentRequestInput(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    note = serializers.CharField(max_length=120, required=False, allow_blank=True, default='')
    payer_id = serializers.IntegerField(required=False, allow_null=True, default=None)


class SplitBillInput(serializers.Serializer):
    """Either `total` (an equal split) or `amounts` {user id: that person's share} (an unequal split, where the total is not needed)."""
    total = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True, default=None)
    amounts = serializers.DictField(child=serializers.DecimalField(max_digits=12, decimal_places=2), required=False, default=dict)
    note = serializers.CharField(max_length=80, required=False, allow_blank=True, default='')
    payer_ids = serializers.ListField(child=serializers.IntegerField(), required=False, default=list, max_length=50)
    include_me = serializers.BooleanField(required=False, default=True)

    def validate(self, d):
        if not d['amounts'] and d['total'] is None:
            raise serializers.ValidationError({'total': ['Enter the bill total, or an amount for each person.']})
        if len(d['amounts']) > 50:
            raise serializers.ValidationError({'amounts': ['At most 50 people.']})
        try:
            d['amounts'] = {int(k): v for k, v in d['amounts'].items()}
        except ValueError:
            raise serializers.ValidationError({'amounts': ['Name people by their id.']})
        return d


class MessageInputSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=3000)
    post_id = serializers.IntegerField(required=False, allow_null=True, default=None)

    def validate_content(self, v):
        v = v.strip()
        if not v:
            raise serializers.ValidationError('Message cannot be empty.')
        return v
