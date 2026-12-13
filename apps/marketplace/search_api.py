"""HTTP for saved searches."""
from decimal import Decimal

from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.places import CITIES

from .models import Listing, SavedSearch


class SavedSearchInput(serializers.Serializer):
    kind = serializers.ChoiceField(choices=[SavedSearch.LISTING, SavedSearch.TASK])
    q = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    category = serializers.ChoiceField(choices=Listing.CATEGORIES, required=False, allow_blank=True, default='')
    city = serializers.ChoiceField(choices=CITIES, required=False, allow_blank=True, default='')
    min_price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'), required=False, allow_null=True, default=None)
    max_price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'), required=False, allow_null=True, default=None)

    def validate(self, d):
        d['q'] = d['q'].strip()
        if d['kind'] == SavedSearch.TASK:
            d['category'] = ''                      # tasks have no categories
        if not (d['q'] or d['category'] or d['city'] or d['min_price'] is not None or d['max_price'] is not None):
            raise serializers.ValidationError({'detail': 'Choose at least one thing to watch for: words, a category, a city or a price.'})
        if d['min_price'] is not None and d['max_price'] is not None and d['min_price'] > d['max_price']:
            raise serializers.ValidationError({'max_price': ['The highest price is below the lowest.']})
        return d


def label(s: SavedSearch) -> str:
    bits = [f'“{s.q}”'] if s.q else []
    bits += [x for x in (s.category, s.city) if x]
    if s.min_price is not None or s.max_price is not None:
        lo = f'{s.min_price:,.0f}' if s.min_price is not None else ''
        hi = f'{s.max_price:,.0f}' if s.max_price is not None else ''
        bits.append(f'{lo}–{hi}' if lo and hi else f'from {lo}' if lo else f'up to {hi}')
    return ' · '.join(bits)


def _json(s: SavedSearch) -> dict:
    return {'id': s.pk, 'kind': s.kind, 'q': s.q, 'category': s.category, 'city': s.city,
            'min_price': None if s.min_price is None else str(s.min_price), 'max_price': None if s.max_price is None else str(s.max_price),
            'label': label(s), 'created_at': s.created_at}


class SavedSearchListView(APIView):
    def get(self, request):
        return Response([_json(s) for s in SavedSearch.objects.filter(user=request.user)])

    def post(self, request):
        ser = SavedSearchInput(data=request.data)
        ser.is_valid(raise_exception=True)
        if SavedSearch.objects.filter(user=request.user).count() >= SavedSearch.MAX_PER_USER:
            raise serializers.ValidationError({'detail': f'You can keep {SavedSearch.MAX_PER_USER} alerts. Delete one to add another.'})
        d = ser.validated_data
        s, created = SavedSearch.objects.get_or_create(user=request.user, kind=d['kind'], q=d['q'], category=d['category'], city=d['city'],
                                                       min_price=d['min_price'], max_price=d['max_price'])
        return Response(_json(s), status=201 if created else 200)


class SavedSearchDetailView(APIView):
    def delete(self, request, pk):
        deleted, _ = SavedSearch.objects.filter(pk=pk, user=request.user).delete()
        if not deleted:
            raise NotFound()
        return Response(status=204)
