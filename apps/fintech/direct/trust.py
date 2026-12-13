"""A seller's or helper's trust level: New, Trusted or Top. It is worked out from facts Hubbly already holds (proved deals, ratings, refunds and open
reports), never stored, so it can't be bought or edited. It only describes what happened; Hubbly holds no money and promises nothing.

  Trusted: 3+ verified deals, no worse than 4.0 stars when rated, and problems at most 20% of deals.
  Top:     10+ verified deals, 5+ ratings averaging 4.5+, and problems at most 10% of deals.

A "problem" is a sale that was refunded, or one the buyer reported that staff have not closed yet. A deal counts once per different buyer
(`dashboard.verified_sales`), so repeat sales to one person do not inflate it."""
from django.db.models import F, Q

from apps.fintech.models import Order
from apps.reviews.services import rating_summary

from . import dashboard

LEVELS = ('new', 'trusted', 'top')
TRUSTED_DEALS, TOP_DEALS, TOP_RATINGS = 3, 10, 5


def problems(user) -> int:
    """Real direct sales by this person that were refunded, or that the buyer reported and staff have not closed."""
    return (Order.objects.filter(seller=user, funding=Order.DIRECT, practice=False)
            .filter(Q(status=Order.REFUNDED) | Q(reports__reporter_id=F('buyer_id'), reports__resolved=False))
            .distinct().count())


def trust(user) -> dict:
    deals = dashboard.verified_sales(user)
    rating = rating_summary(user)
    bad = problems(user)
    avg, n = rating['average'], rating['count']
    clean = lambda share: bad <= deals * share   # noqa: E731
    level = 'new'
    needs = []
    if deals >= TRUSTED_DEALS and (n == 0 or avg >= 4.0) and clean(0.2):
        level = 'trusted'
    if deals >= TOP_DEALS and n >= TOP_RATINGS and avg >= 4.5 and clean(0.1):
        level = 'top'
    if level == 'new':
        if deals < TRUSTED_DEALS:
            needs.append(f'{TRUSTED_DEALS - deals} more verified deal{"" if TRUSTED_DEALS - deals == 1 else "s"}')
        if n and avg < 4.0:
            needs.append('an average rating of 4.0 or more')
        if not clean(0.2):
            needs.append('fewer refunds and open reports')
    elif level == 'trusted':
        if deals < TOP_DEALS:
            needs.append(f'{TOP_DEALS - deals} more verified deal{"" if TOP_DEALS - deals == 1 else "s"}')
        if n < TOP_RATINGS:
            needs.append(f'{TOP_RATINGS - n} more rating{"" if TOP_RATINGS - n == 1 else "s"}')
        if n and avg < 4.5:
            needs.append('an average rating of 4.5 or more')
        if not clean(0.1):
            needs.append('fewer refunds and open reports')
    return {'level': level, 'verified_deals': deals, 'problems': bad, 'needs': needs}
