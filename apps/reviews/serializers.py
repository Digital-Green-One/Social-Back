from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Review


class ReviewSerializer(serializers.ModelSerializer):
    reviewer = MiniUserSerializer(read_only=True)
    listing = serializers.SerializerMethodField()
    # True when the seller named this reviewer as the buyer of one of their listings (annotated by `with_verified`).
    verified_purchase = serializers.BooleanField(source='verified', read_only=True, default=False)

    class Meta:
        model = Review
        fields = ['id', 'reviewer', 'rating', 'comment', 'listing', 'verified_purchase', 'created_at', 'updated_at']
        read_only_fields = fields

    def get_listing(self, obj):
        post = obj.listing
        listing = getattr(post, 'listing', None) if post else None
        return {'id': post.pk, 'title': listing.title} if listing else None


class ReviewInputSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(max_length=1000, required=False, allow_blank=True, default='')
    listing_id = serializers.IntegerField(required=False, allow_null=True, default=None)
