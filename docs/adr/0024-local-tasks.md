# ADR 0024: Local tasks ("work near you")

Status: accepted (slice 2 of [ADR 0023](0023-places-and-handover-code.md)).

## Why
People near each other need short jobs done ("carry a sofa", "fix a router"). It joins the two halves of Hubbly: the social side finds people
(city, availability, notifications, chat, profiles, reviews) and the fintech side settles the deal (a direct order closed by the handover code)
without Hubbly ever holding the money (ADR 0020).

## Decisions
- **Task and Bid** (`apps/marketplace`): a Task has a poster, title, details, budget (always in `FINTECH_CURRENCY`, BDT), a chosen city, an area and
  roughly how many hours. A Bid is one helper's offer (one per helper and task; offering again changes it). Tasks need the direct-payment layer to
  be on (`tasks_enabled` in the options), since a task that cannot be paid is useless.
- **Who is told:** people with `User.available_now` in the task's city (at most 200, never the poster, blocks respected) get a `task_nearby`
  notification. Everyone else finds tasks under "Tasks near you" (default filter: their own city). Open tasks per poster are capped at 10.
- **Choosing a helper makes an Order** (`Order.task`, no listing): the poster is the buyer, the helper the seller, for the bid's amount. It settles the
  way any direct order does: the poster reads out the handover code (HANDOVER_CODE), the poster pays the helper's bKash/Nagad and the helper's
  message proves it (PAYMENT_RECORD), or the helper says "I was paid" (SELLER_CONFIRMED). Settling marks the task done and tells both people; the
  deal counts on the helper's verified record and lets the poster review the helper (the verified-review rule now accepts any settled direct order).
- **Falling through:** the poster can cancel the order ("choose someone else") or the helper can step back; the task reopens and the other offers
  come back. A paid job cannot be dropped or cancelled: a problem goes to an order report. Cancelling the task closes its open order.
- **Not shared with listings:** the unpaid-order reminder and expiry job skips tasks (a job takes as long as it takes; the poster cancels).
- **People nearby:** `GET /users/?city=&available=1` lists available helpers in a city (the Tasks page shows them).

## Approaches considered
1. A new Task/Bid pair that makes a normal direct order (chosen): reuses payment, code, reports, reviews and CSV unchanged.
2. Reusing Listing and Offer with the roles flipped: the poster is the buyer, so every listing rule (sold-to, seller stats, categories, photos) would
   need an exception.
3. A separate service: against the modular-monolith decision.

## Limits
- No photos, categories, maps or distance: "near" means the same city. A distance filter needs coordinates and a privacy story.
- The order-report reasons are worded for goods ("I paid but did not get the item"); the "Something else" reason covers a job until they are reworded.
- The handover code proves the poster took part, not that the job was done well: reviews and reports are the check.
