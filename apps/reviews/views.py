from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import MEMBER, User
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor
from apps.friends.services import is_blocked_between
from apps.notifications.services import notify
from apps.posts.models import Post

from .models import Review
from .serializers import ReviewInputSerializer, ReviewSerializer
from .services import NOT_ELIGIBLE, has_dealt_with, rating_summary, with_verified


def seller_or_404(request, username):
    seller = get_object_or_404(User, username__iexact=username, **MEMBER)
    if is_blocked_between(request.user, seller):  # blocking hides the profile, and its reviews, both ways
        raise Http404
    return seller


class SellerReviewsView(APIView):
    def get(self, request, username):
        seller = seller_or_404(request, username)
        qs = with_verified(Review.objects.filter(seller=seller)).select_related('reviewer', 'listing__listing')
        resp = paginate(self, request, qs, NewestFirstCursor, ReviewSerializer)
        mine = qs.filter(reviewer=request.user).first()
        resp.data['summary'] = rating_summary(seller)
        resp.data['my_review'] = ReviewSerializer(mine).data if mine else None
        resp.data['can_review'] = seller.pk != request.user.pk and has_dealt_with(request.user, seller)
        return resp


class MyReviewView(APIView):
    """PUT = create or edit my review of this seller; DELETE = withdraw it."""

    @transaction.atomic
    def put(self, request, username):
        seller = seller_or_404(request, username)
        if seller.pk == request.user.pk:
            raise serializers.ValidationError({'detail': 'You cannot review yourself.'})
        if not has_dealt_with(request.user, seller):
            raise PermissionDenied(NOT_ELIGIBLE)
        s = ReviewInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        listing = None
        if d['listing_id'] is not None:  # must be a listing by one of the two people
            listing = Post.objects.filter(pk=d['listing_id'], author__in=[seller, request.user], kind=Post.LISTING).first()
            if listing is None:
                raise serializers.ValidationError({'listing_id': ['That is not a listing by either of you.']})
        review, created = Review.objects.update_or_create(
            reviewer=request.user, seller=seller,
            defaults={'rating': d['rating'], 'comment': d['comment'].strip(), 'listing': listing})
        if created:
            notify(seller, request.user, 'review')
        review = with_verified(Review.objects.select_related('reviewer', 'listing__listing')).get(pk=review.pk)
        return Response(ReviewSerializer(review).data, status=201 if created else 200)

    def delete(self, request, username):
        seller = seller_or_404(request, username)
        deleted, _ = Review.objects.filter(reviewer=request.user, seller=seller).delete()
        if not deleted:
            raise Http404
        return Response(status=204)
