from decimal import Decimal

from rest_framework import serializers

from apps.core.places import CITIES

from .models import Listing


MAX_QUANTITY = 9999


class ListingInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=120)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'))
    currency = serializers.ChoiceField(choices=Listing.CURRENCIES, required=False)   # absent: the site default
    category = serializers.ChoiceField(choices=Listing.CATEGORIES)
    condition = serializers.ChoiceField(choices=[c[0] for c in Listing.CONDITIONS], default='good')
    location = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    city = serializers.ChoiceField(choices=CITIES, required=False, allow_blank=True, default='')
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_QUANTITY, required=False, default=1)
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True, default='')
    media = serializers.ListField(child=serializers.FileField(), required=False, max_length=10)

    def validate_title(self, v):
        v = v.strip()
        if not v:
            raise serializers.ValidationError('Title is required.')
        return v


class ListingUpdateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=120, required=False)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'), required=False)
    currency = serializers.ChoiceField(choices=Listing.CURRENCIES, required=False)
    category = serializers.ChoiceField(choices=Listing.CATEGORIES, required=False)
    condition = serializers.ChoiceField(choices=[c[0] for c in Listing.CONDITIONS], required=False)
    location = serializers.CharField(max_length=100, required=False, allow_blank=True)
    city = serializers.ChoiceField(choices=CITIES, required=False, allow_blank=True)
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_QUANTITY, required=False)       # how many are left
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    status = serializers.ChoiceField(choices=[Listing.AVAILABLE, Listing.SOLD], required=False)
    # With status sold: who bought it (a user id), or null for "sold elsewhere". Must be someone who dealt with the seller.
    sold_to = serializers.IntegerField(required=False, allow_null=True)
