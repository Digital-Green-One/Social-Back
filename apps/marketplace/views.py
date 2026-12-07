from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor
from apps.moderation.spam import check_post
from apps.notifications.services import notify_many
from apps.posts.models import Post, SavedPost
from apps.posts.selectors import annotate_posts, visible_posts
from apps.posts.serializers import PostSerializer
from apps.posts.views import save_media, serialize_post, validate_uploads

from .models import Listing
from .serializers import ListingInputSerializer, ListingUpdateSerializer


MAX_PRICE = Decimal('9999999999.99')  # Listing.price is max_digits=12, decimal_places=2


def parse_price(name, raw):
    """Strict price filter: finite, non-negative, within column range. float() would accept nan/inf/1e400."""
    try:
        value = Decimal(raw.strip())
    except (InvalidOperation, ValueError):
        raise serializers.ValidationError({name: ['Enter a number.']})
    if not value.is_finite() or value < 0 or value > MAX_PRICE:
        raise serializers.ValidationError({name: [f'Enter a price between 0 and {MAX_PRICE}.']})
    return value


def listing_posts(user):
    return visible_posts(user).filter(kind=Post.LISTING, listing__isnull=False)


class ListingListCreateView(APIView):
    def get(self, request):
        p = request.query_params
        qs = listing_posts(request.user)
        status = p.get('status', 'available')
        if status in (Listing.AVAILABLE, Listing.SOLD):
            qs = qs.filter(listing__status=status)
        if p.get('category'):
            qs = qs.filter(listing__category=p['category'])
        if p.get('condition'):
            qs = qs.filter(listing__condition=p['condition'])
        for key, lookup in (('min_price', 'listing__price__gte'), ('max_price', 'listing__price__lte')):
            if p.get(key):
                qs = qs.filter(**{lookup: parse_price(key, p[key])})
        if p.get('mine') in ('1', 'true'):
            qs = qs.filter(author=request.user)
        if p.get('user'):
            qs = qs.filter(author__username__iexact=p['user'])
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(listing__title__icontains=q) | Q(content__icontains=q) | Q(listing__location__icontains=q))
        return paginate(self, request, annotate_posts(qs, request.user), NewestFirstCursor, PostSerializer)

    @transaction.atomic
    def post(self, request):
        s = ListingInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        files = d.get('media', [])
        if not files:
            raise serializers.ValidationError({'media': ['Add at least one photo.']})
        kinds = validate_uploads(files)
        if 'video' in kinds:
            raise serializers.ValidationError({'media': ['Listings accept photos only.']})
        post = Post.objects.create(author=request.user, kind=Post.LISTING, privacy=Post.PUBLIC, content=d['description'].strip())
        Listing.objects.create(post=post, title=d['title'], price=d['price'], category=d['category'],
                               condition=d['condition'], location=d['location'].strip())
        save_media(post, files, kinds)
        check_post(post)
        return Response(serialize_post(request, post.pk), status=201)


class ListingDetailView(APIView):
    def _get(self, request, post_id):
        return get_object_or_404(listing_posts(request.user).select_related('listing'), pk=post_id)

    def get(self, request, post_id):
        self._get(request, post_id)
        return Response(serialize_post(request, post_id))

    def patch(self, request, post_id):
        post = self._get(request, post_id)
        if post.author_id != request.user.pk:
            raise PermissionDenied('Only the seller can edit this listing.')
        s = ListingUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        listing = post.listing
        was_status, was_price = listing.status, listing.price
        for f in ('title', 'price', 'category', 'condition', 'location', 'status'):
            if f in d:
                setattr(listing, f, d[f].strip() if isinstance(d[f], str) else d[f])
        if not listing.title:
            raise serializers.ValidationError({'title': ['Title is required.']})
        listing.save()
        # Tell everyone who saved this listing what they most want to know: it sold, or it got cheaper.
        savers = SavedPost.objects.filter(post=post).values_list('user_id', flat=True)
        if was_status == Listing.AVAILABLE and listing.status == Listing.SOLD:
            notify_many(savers, request.user, 'listing_sold', post=post)
        elif listing.status == Listing.AVAILABLE and listing.price < was_price:
            notify_many(savers, request.user, 'price_drop', post=post)
        if 'description' in d:
            post.content = d['description'].strip()
            post.edited_at = timezone.now()
            post.save(update_fields=['content', 'edited_at'])
        return Response(serialize_post(request, post.pk))

    def delete(self, request, post_id):
        post = self._get(request, post_id)
        if post.author_id != request.user.pk:
            raise PermissionDenied('Only the seller can delete this listing.')
        post.delete()
        return Response(status=204)


class OptionsView(APIView):
    def get(self, request):
        return Response({'categories': Listing.CATEGORIES,
                         'conditions': [{'value': v, 'label': l} for v, l in Listing.CONDITIONS]})
