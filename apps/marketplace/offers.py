"""Offers, and marking a listing sold to a chosen buyer. The rules in one place; the views only translate HTTP.

An offer is a price proposal, not a payment: the deal itself still happens between the two people (chat, cash, bank transfer).
What the platform adds is a clear record: who offered what, what the seller answered, and who actually bought, which turns that
buyer's review into a "verified purchase" (reviews/services.py)."""
from decimal import Decimal

from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import User
from apps.accounts.serializers import MiniUserSerializer
from apps.chat.models import Message
from apps.friends.services import is_blocked_between
from apps.notifications.services import notify

from .models import Listing, Offer

MAX_AMOUNT = Decimal('9999999999.99')    # Offer.amount is max_digits=12, decimal_places=2


def agreed_price(listing: Listing, buyer) -> Decimal:
    """What this buyer owes: the offer the seller accepted from them, otherwise the asking price. The one place that answers it."""
    offer = Offer.objects.filter(listing=listing, buyer=buyer, status=Offer.ACCEPTED).order_by('-id').first()
    return offer.amount if offer else listing.price


class OfferInputSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'), max_value=MAX_AMOUNT)
    message = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')


class OfferSerializer(serializers.ModelSerializer):
    buyer = MiniUserSerializer(read_only=True)
    listing_id = serializers.IntegerField(source='listing.post_id', read_only=True)
    currency = serializers.CharField(source='listing.currency', read_only=True)

    class Meta:
        model = Offer
        fields = ['id', 'listing_id', 'buyer', 'amount', 'currency', 'message', 'status', 'created_at', 'updated_at']
        read_only_fields = fields


def make_offer(listing, buyer, amount, message):
    """Create the buyer's offer, or change their pending one. Returns (offer, created)."""
    seller = listing.post.author
    if buyer.pk == seller.pk:
        raise serializers.ValidationError({'detail': 'You cannot make an offer on your own listing.'})
    if listing.status != Listing.AVAILABLE:
        raise serializers.ValidationError({'detail': 'This listing has been sold.'})
    message = message.strip()
    for _ in range(2):          # a second pass only if two requests from the same buyer race to create the pending offer
        try:
            with transaction.atomic():
                offer = Offer.objects.select_for_update().filter(listing=listing, buyer=buyer, status=Offer.PENDING).first()
                created = offer is None
                if created:
                    offer = Offer.objects.create(listing=listing, buyer=buyer, amount=amount, message=message)
                else:
                    offer.amount, offer.message = amount, message
                    offer.save(update_fields=['amount', 'message', 'updated_at'])
            break
        except IntegrityError:
            continue
    else:
        raise serializers.ValidationError({'detail': 'Could not save the offer. Try again.'})
    notify(seller, buyer, 'offer_received', post=listing.post)
    return offer, created


def respond(offer, actor, action):
    """The seller accepts or declines a pending offer; the buyer withdraws theirs. Anything else is refused."""
    listing = offer.listing
    seller = listing.post.author
    if action in ('accept', 'decline'):
        if actor.pk != seller.pk:
            raise PermissionDenied('Only the seller can answer an offer.')
        if offer.status != Offer.PENDING:
            raise serializers.ValidationError({'detail': f'This offer is already {offer.status}.'})
        if action == 'accept' and listing.status != Listing.AVAILABLE:
            raise serializers.ValidationError({'detail': 'This listing has been sold.'})
        offer.status = Offer.ACCEPTED if action == 'accept' else Offer.DECLINED
        offer.save(update_fields=['status', 'updated_at'])
        notify(offer.buyer, actor, 'offer_accepted' if action == 'accept' else 'offer_declined', post=listing.post)
    elif action == 'withdraw':
        if actor.pk != offer.buyer_id:
            raise PermissionDenied('Only the buyer can withdraw an offer.')
        if offer.status not in (Offer.PENDING, Offer.ACCEPTED):
            raise serializers.ValidationError({'detail': f'This offer is already {offer.status}.'})
        offer.status = Offer.WITHDRAWN
        offer.save(update_fields=['status', 'updated_at'])
    else:
        raise serializers.ValidationError({'action': ['Use accept, decline or withdraw.']})
    return offer


def _pair_key(a, b):
    return '-'.join(map(str, sorted([a, b])))


def dealt_about(listing, seller, user):
    """Has `user` really dealt with the seller over this listing? An offer on it, a message about it, or any message to the
    seller (a question that never named the listing still counts)."""
    return (listing.offers.filter(buyer=user).exists()
            or Message.objects.filter(about_post=listing.post, sender=user).exists()
            or Message.objects.filter(conversation__pair_key=_pair_key(seller.pk, user.pk), sender=user).exists())


def resolve_buyer(listing, seller, user_id):
    """The user the seller names as the buyer, or a 400 saying why not."""
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None or user.pk == seller.pk or is_blocked_between(seller, user):
        raise serializers.ValidationError({'sold_to': ['Choose someone who dealt with you about this listing.']})
    if not dealt_about(listing, seller, user):
        raise serializers.ValidationError({'sold_to': ['That person has not made an offer or messaged you about this listing.']})
    return user


def candidate_buyers(listing, seller, limit=30):
    """People the seller can pick as the buyer: those who made an offer, then those who messaged about the listing."""
    ids = list(dict.fromkeys(
        [*listing.offers.order_by('-id').values_list('buyer_id', flat=True),
         *Message.objects.filter(about_post=listing.post).exclude(sender=seller).order_by('-id').values_list('sender_id', flat=True)]))[:limit]
    users = {u.pk: u for u in User.objects.filter(pk__in=ids, is_active=True)}
    return [users[i] for i in ids if i in users and not is_blocked_between(seller, users[i])]


def deal_info(listing, viewer):
    """What the listing page needs beyond the post itself: my offer (buyer), pending offers and the buyer (seller), and
    whether I am the confirmed buyer. The buyer's identity is shown only to the seller and to the buyer."""
    seller_id = listing.post.author_id
    info = {'my_offer': None, 'pending_offers': 0, 'sold_to': None, 'bought_by_me': listing.sold_to_id == viewer.pk}
    if viewer.pk == seller_id:
        info['pending_offers'] = listing.offers.filter(status=Offer.PENDING).count()
        info['sold_to'] = MiniUserSerializer(listing.sold_to).data if listing.sold_to_id else None
    else:
        mine = listing.offers.filter(buyer=viewer).select_related('buyer', 'listing').order_by('-id').first()
        info['my_offer'] = OfferSerializer(mine).data if mine else None
    return info
