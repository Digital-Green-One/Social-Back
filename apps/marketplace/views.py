from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.db.models import Count, F, Q, Subquery, OuterRef, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import MiniUserSerializer
from apps.chat.models import Message
from apps.core.mail import mail_enabled
from apps.core.mixins import paginate
from apps.core.places import CITIES
from apps.core.pagination import NewestFirstCursor
from apps.moderation.spam import check_post
from apps.notifications.services import notify, notify_many
from apps.friends.models import Follow
from apps.friends.services import is_blocked_between
from apps.posts.models import Comment, Post, SavedPost
from apps.posts.selectors import annotate_posts, visible_posts
from apps.posts.serializers import PostSerializer
from apps.posts.views import save_media, serialize_post, validate_uploads

from . import offers as offer_rules
from . import searches as search_rules
from .models import Listing, Offer
from .offers import OfferSerializer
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
        if p.get('city'):                      # "near me": the web sends the viewer's own city
            qs = qs.filter(listing__city=p['city'])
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
        if mail_enabled() and not request.user.email_verified:        # only once the server can actually send the link
            raise PermissionDenied('Verify your email address to sell. Check your inbox for the link, or resend it from the banner.')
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
        Listing.objects.create(post=post, title=d['title'], price=d['price'], currency=d.get('currency', settings.DEFAULT_CURRENCY),
                               category=d['category'], condition=d['condition'], location=d['location'].strip(), city=d['city'], quantity=d['quantity'])
        save_media(post, files, kinds)
        flagged = check_post(post)
        if not flagged:                                  # a listing the spam filter flagged is not announced to people watching for one
            search_rules.announce_listing(post)
            search_rules.tell_followers(post)
        return Response(serialize_post(request, post.pk), status=201)


class ListingDetailView(APIView):
    def _get(self, request, post_id):
        return get_object_or_404(listing_posts(request.user).select_related('listing'), pk=post_id)

    def get(self, request, post_id):
        post = self._get(request, post_id)
        if post.author_id != request.user.pk:     # the seller looking at their own listing is not a view
            Listing.objects.filter(pk=post.listing.pk).update(view_count=F('view_count') + 1)
        return Response({**serialize_post(request, post_id), 'deal': offer_rules.deal_info(post.listing, request.user)})

    @transaction.atomic
    def patch(self, request, post_id):
        post = self._get(request, post_id)
        if post.author_id != request.user.pk:
            raise PermissionDenied('Only the seller can edit this listing.')
        s = ListingUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        listing = Listing.objects.select_for_update().get(pk=post.listing.pk)       # a payment may be taking one off the stock right now
        was_status, was_price, was_buyer = listing.status, listing.price, listing.sold_to_id
        if d.get('currency', listing.currency) != listing.currency and (listing.offers.exists() or listing.fintech_orders.exists()):
            raise serializers.ValidationError({'currency': ['The currency cannot change once there are offers or payments on this listing.']})
        for f in ('title', 'price', 'currency', 'category', 'condition', 'location', 'city', 'status'):
            if f in d:
                setattr(listing, f, d[f].strip() if isinstance(d[f], str) else d[f])
        if not listing.title:
            raise serializers.ValidationError({'title': ['Title is required.']})
        buyer = None
        if 'sold_to' in d:
            if listing.status != Listing.SOLD:
                raise serializers.ValidationError({'sold_to': ['Name the buyer only when the listing is sold.']})
            buyer = offer_rules.resolve_buyer(listing, request.user, d['sold_to']) if d['sold_to'] is not None else None
            listing.sold_to = buyer
        elif listing.status == Listing.AVAILABLE:
            listing.sold_to = None                       # back on sale: nobody has bought it
        if listing.status == Listing.SOLD:
            if 'quantity' in d:
                raise serializers.ValidationError({'quantity': ['Put the listing back on sale to change how many are left.']})
            listing.quantity = 0
            if was_status == Listing.AVAILABLE or listing.sold_to_id != was_buyer:
                listing.fintech_orders.filter(took_stock=True).update(took_stock=False)      # closed by hand: a later refund does not reopen it
        else:
            listing.quantity = d.get('quantity') or listing.quantity or 1
        listing.save()
        if listing.status == Listing.SOLD:               # nothing left to answer once it is sold
            listing.offers.filter(status=Offer.PENDING).update(status=Offer.CLOSED)
        # Tell everyone who saved this listing what they most want to know: it sold, or it got cheaper.
        savers = SavedPost.objects.filter(post=post).exclude(user_id=listing.sold_to_id or 0).values_list('user_id', flat=True)
        if was_status == Listing.AVAILABLE and listing.status == Listing.SOLD:
            notify_many(savers, request.user, 'listing_sold', post=post)
        elif listing.status == Listing.AVAILABLE and listing.price < was_price:
            notify_many(savers, request.user, 'price_drop', post=post)
        if listing.sold_to_id and listing.sold_to_id != was_buyer:
            notify(listing.sold_to, request.user, 'sold_to_you', post=post)
        if 'description' in d:
            post.content = d['description'].strip()
            post.edited_at = timezone.now()
            post.save(update_fields=['content', 'edited_at'])
        return Response({**serialize_post(request, post.pk), 'deal': offer_rules.deal_info(listing, request.user)})

    def delete(self, request, post_id):
        post = self._get(request, post_id)
        if post.author_id != request.user.pk:
            raise PermissionDenied('Only the seller can delete this listing.')
        post.delete()
        return Response(status=204)


class OptionsView(APIView):
    def get(self, request):
        return Response({'categories': Listing.CATEGORIES, 'currencies': Listing.CURRENCIES, 'default_currency': settings.DEFAULT_CURRENCY,
                         'fintech_enabled': bool(settings.FINTECH_ENABLED),     # the page shows Wallet and the wallet buy panel only then
                         'direct_enabled': bool(settings.FINTECH_ENABLED and settings.FINTECH_DIRECT_ENABLED),     # "pay the seller directly" shows only then
                         'tasks_enabled': bool(settings.FINTECH_ENABLED and settings.FINTECH_DIRECT_ENABLED),     # local tasks need a way to be paid
                         'credits_enabled': bool(settings.CREDITS_ENABLED and settings.FINTECH_ENABLED and settings.FINTECH_DIRECT_ENABLED),     # Credits and Sponsored only then
                         'cities': CITIES,
                         'conditions': [{'value': v, 'label': l} for v, l in Listing.CONDITIONS]})


# ---- offers ----------------------------------------------------------------------------------------------------------
class OfferListCreateView(APIView):
    """GET: the seller sees every offer on their listing; anyone else sees only their own. POST: make or change my offer."""

    def _listing(self, request, post_id):
        return get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id).listing

    def get(self, request, post_id):
        listing = self._listing(request, post_id)
        qs = listing.offers.select_related('buyer', 'listing')
        if listing.post.author_id != request.user.pk:
            qs = qs.filter(buyer=request.user)
        return Response({'results': OfferSerializer(qs[:100], many=True).data})

    @transaction.atomic
    def post(self, request, post_id):
        listing = self._listing(request, post_id)
        s = offer_rules.OfferInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        offer, created = offer_rules.make_offer(listing, request.user, s.validated_data['amount'], s.validated_data['message'])
        offer = Offer.objects.select_related('buyer', 'listing').get(pk=offer.pk)
        return Response(OfferSerializer(offer).data, status=201 if created else 200)


class OfferDetailView(APIView):
    """PATCH {action: accept | decline | withdraw}."""

    @transaction.atomic
    def patch(self, request, pk):
        offer = get_object_or_404(Offer.objects.select_related('buyer', 'listing__post__author', 'listing__sold_to').select_for_update(of=('self',)), pk=pk)
        seller = offer.listing.post.author
        if request.user.pk not in (seller.pk, offer.buyer_id) or is_blocked_between(seller, offer.buyer):
            raise Http404
        offer = offer_rules.respond(offer, request.user, request.data.get('action'))
        return Response(OfferSerializer(offer).data)


class BuyerCandidatesView(APIView):
    """Who the seller can name as the buyer when marking a listing sold."""

    def get(self, request, post_id):
        post = get_object_or_404(listing_posts(request.user).select_related('listing'), pk=post_id)
        if post.author_id != request.user.pk:
            raise PermissionDenied('Only the seller can see this.')
        return Response({'results': MiniUserSerializer(offer_rules.candidate_buyers(post.listing, request.user), many=True).data})


# ---- seller stats ----------------------------------------------------------------------------------------------------
def _count(qs, key):
    """Correlated COUNT subquery (a join would multiply rows)."""
    return Coalesce(Subquery(qs.order_by().values(key).annotate(c=Count('pk')).values('c')), Value(0))


class SellerStatsView(APIView):
    """The signed-in seller's numbers: how their listings are doing. Totals, plus one row per listing (newest 200)."""

    def get(self, request):
        me = request.user
        mine = Post.objects.filter(author=me, kind=Post.LISTING, listing__isnull=False)
        rows = (mine.select_related('listing').prefetch_related('media').annotate(
            n_saves=_count(SavedPost.objects.filter(post=OuterRef('pk')), 'post'),
            n_comments=_count(Comment.objects.filter(post=OuterRef('pk')), 'post'),
            n_offers=_count(Offer.objects.filter(listing__post=OuterRef('pk')), 'listing__post'),
            n_offers_pending=_count(Offer.objects.filter(listing__post=OuterRef('pk'), status=Offer.PENDING), 'listing__post'),
            n_enquiries=Coalesce(Subquery(Message.objects.filter(about_post=OuterRef('pk')).order_by().values('about_post')
                                        .annotate(c=Count('conversation', distinct=True)).values('c')), Value(0)),
        ).order_by('-id')[:200])
        listings = []
        for p in rows:
            image = next((m for m in p.media.all() if m.type == 'image'), None)
            listings.append({'id': p.pk, 'title': p.listing.title, 'status': p.listing.status, 'price': str(p.listing.price),
                             'currency': p.listing.currency, 'image': image.file.url if image else None, 'created_at': p.created_at,
                             'views': p.listing.view_count, 'saves': p.n_saves, 'comments': p.n_comments, 'enquiries': p.n_enquiries,
                             'offers': p.n_offers, 'offers_pending': p.n_offers_pending, 'sold_to': p.listing.sold_to_id is not None})
        totals = {
            'listings_available': mine.filter(listing__status=Listing.AVAILABLE).count(),
            'listings_sold': mine.filter(listing__status=Listing.SOLD).count(),
            'views': mine.aggregate(n=Sum('listing__view_count'))['n'] or 0,
            'saves': SavedPost.objects.filter(post__in=mine).count(),
            'enquiries': Message.objects.filter(about_post__in=mine).values('about_post', 'conversation').distinct().count(),
            'offers_pending': Offer.objects.filter(listing__post__in=mine, status=Offer.PENDING).count(),
            'followers': Follow.objects.filter(followee=me).count(),
        }
        return Response({'totals': totals, 'listings': listings})
