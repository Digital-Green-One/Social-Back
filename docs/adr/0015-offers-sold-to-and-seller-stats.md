# 0015. Offers, "sold to" a named buyer, verified purchases and seller stats

**Status:** accepted (closes the "mark sold to a buyer" gap noted in [ADR 0004](0004-verified-interaction-reviews.md))

## Context
For a sales platform, haggling happens in chat and gets lost, a review only proves that two people exchanged messages (a friend
can still write one), and a seller cannot tell whether their listings are working. Payments are a separate, larger decision and are
deliberately not part of this.

## Decision
**Offers** (`apps/marketplace`, table `Offer`): a buyer proposes a price on an available listing; one *pending* offer per buyer and
listing (a partial unique constraint), so offering again changes it. The seller accepts or declines; the buyer can withdraw.
`pending -> accepted | declined | withdrawn`, and `pending -> closed` when the listing sells. Accepting does not sell anything and
holds no money: it is the "we agree" signal. Notifications: `offer_received`, `offer_accepted`, `offer_declined`.

**Sold to a named buyer**: `Listing.sold_to` (nullable). When the seller marks the listing sold they may name the buyer, who must
have made an offer or written to them (so a stranger cannot be named); the buyer is told (`sold_to_you`) and other people who saved
the listing get the usual `listing_sold`. Back to *available* clears it. Naming nobody is allowed ("sold elsewhere").

**Verified purchase**: a confirmed buyer may review the seller without the two-way chat that otherwise gates reviews, and the
review is returned with `verified_purchase: true` (a badge in the web app). The chat rule stays for everyone else.

**Seller stats** (`GET /marketplace/stats/`): views (a counter on `Listing`, incremented when someone other than the seller opens it),
saves, comments, distinct people who messaged about the listing, offers and pending offers, per listing and in total, plus followers.
Every figure is a correlated subquery or one aggregate, so the number of queries is the same for 2 listings as for 200 (tested).

## Consequences
* Only the seller sees offers received and the buyer's identity; a buyer sees only their own offers. Blocks hide the deal in both
  directions.
* `view_count` is approximate (every open by someone else counts, no de-duplication, no bot filtering); it is a hint, not billing data.
* Verified purchase means *the seller says so*. It stops sock-puppets who never dealt with the seller, not a seller who names a friend.
  Real proof needs payment, which is the next step to design separately.
* Offers carry a currency from the listing but no payment, shipping or expiry; a pending offer simply waits until answered, withdrawn
  or closed by the sale.
