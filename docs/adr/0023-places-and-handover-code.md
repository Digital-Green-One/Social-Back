# ADR 0023: A chosen city, "near me", and a handover code

Status: accepted (slice 1 of "work near you"; slice 2, local tasks, is below).

## Why
A study of a local Bangladeshi work-and-community site (thecholobd.com) showed three ideas that fit Hubbly's broker model: a real city so "near me"
works, a one-time code that proves a job or handover happened (it works with cash, so Hubbly never touches the money), and short local tasks that
nearby people are alerted about. Hubbly's location was free text ("Dhanmondi, Dhaka"), so nothing nearby could be matched.
What was NOT copied: a stored-balance wallet (Hubbly never holds money, ADR 0020), Google sign-in and an Android app (outside services, later).

## Decisions
- **City is a choice, area stays free text.** `User.city` and `Listing.city` hold one of `apps/core/places.py` CITIES (the 11 big cities plus
  "Other"); the old `location` field keeps the area. The listings list takes `?city=`; the web offers "Near me (<my city>)". Empty means "not set".
- **Handover code.** Every direct order has a six-digit code, worked out as HMAC(SECRET_KEY, order ref) (nothing extra is stored). Only the
  buyer sees it, only while the order is open. The seller types it in (`POST /fintech/direct/orders/<id>/handover/`) and the order settles with
  evidence `HANDOVER_CODE`: stronger than the seller's bare word (the buyer had to take part), weaker than a payment record (no money is checked).
  Five wrong tries lock it (the seller can still use "I received it"). A wrong try is committed before the error is raised, or the rollback would
  erase the count.
- **Cash sellers are allowed.** A seller with no bKash/Nagad number can now be bought from: the buyer gets "Buy in person (cash)" and the code
  closes the sale. The TrxID form shows only when there is a number to pay.
- **Trust.** `verified_sales` counts PAYMENT_RECORD and HANDOVER_CODE sales; a bare "I received it" still does not count.

## Approaches considered
1. City + code first, then tasks (chosen): tasks need to find nearby people and to prove completion, so they come second.
2. Tasks first: nothing to find "nearby" with and no proof of completion.
3. Latitude/longitude and maps: precise, but needs location permission, a maps service and a privacy story. Not needed for a city-sized "near".

## Slice 2 (not built): local tasks
A listing kind "task" (budget, city, hours); helpers marked "Available now" in that city are notified and reply with an offer (the existing
offers); accepting creates the order; the handover code finishes it; both sides review.

## Limits
The code proves the buyer took part, not that the goods or the money were right: problems still go to an order report. A seller can still
confirm by hand, so the label (HANDOVER_CODE vs SELLER_CONFIRMED) is what tells people how much to trust the sale.
