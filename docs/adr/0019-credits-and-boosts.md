# 0019. Credits are a service voucher, not money; they pay for boosting a listing

**Status:** accepted

## Context
Most small sellers here cannot pay for ads in dollars (no international card), yet visibility is what a seller wants most. Hubbly can
sell that visibility in taka, from the same bKash/Nagad numbers people already use. ADR 0018 says Hubbly never holds money; credit
must fit that rule instead of quietly becoming a wallet. (Rules on stored value and money transmission differ by country and change:
confirm with a lawyer before launching, especially before raising any limit below.)

## Decision
* **Credit is a voucher for Hubbly's own service.** 1 credit = 1 taka, whole numbers only. Anti-goals, deliberately not built and not to
  be added without a licensed partner: withdrawing credit, sending it to another person, paying a seller or buying a listing with it,
  interest or bonuses that make it a savings product.
* **Caps keep it a voucher.** A top-up is `CREDITS_TOPUP_MIN`..`CREDITS_TOPUP_MAX` (100..5000) and the balance cannot go above
  `CREDITS_MAX_BALANCE` (20000).
* **Getting credit is the same verified flow as a sale.** The platform is itself a payee (its payment records belong to the system user) with
  its own bKash/Nagad number (`PLATFORM_BKASH_NUMBER`, `PLATFORM_NAGAD_NUMBER`). A top-up is an order in that shop (ref `hc_...`);
  the person pays, quotes the TrxID, and a staff member pastes the platform number's payment SMS (`/api/credits/admin/sms/`, the
  admin page) or confirms by hand (labelled as staff-confirmed). Only a paid order posts credit. No fake gateway: when real merchant
  credentials exist, a gateway adapter replaces the pasting and nothing else changes.
* **The balance lives in Hubbly, not in a payment service** (this replaces the earlier plan of a PayMatch liability account). Spending credit and
  creating the boost must be one database transaction; with the balance elsewhere every boost needs a cross-service call and a
  recovery story for "debited there, failed here". The direct-payment engine does what it is good at: proof that the cash arrived.
* **An append-only ledger.** `CreditEntry` rows (signed amount, kind `topup|spend|reversal|adjust`, a unique `ref`, `balance_after`) are
  the truth; `CreditAccount.balance` is a cached total written in the same transaction under a row lock (`select_for_update`).
  Unique `ref` makes everything idempotent: a webhook delivered twice, a claim answer racing the webhook, or a double click can post
  once. `manage.py check_credits` (and the staff summary) prove balance == sum of entries.
* **Reversals.** If a top-up payment is reversed after it was credited (a staff action: an SMS cannot say so), the credit is taken back even if some was spent:
  the balance may go negative, which only blocks spending (a floor applies to spending alone). Staff see the negative accounts in the
  summary; a reversed top-up is final (the person starts a new one).
* **Boost.** `Boost` rows: credit spent to feature an available listing for 1, 3 or 7 days (`BOOST_PRICES`, default 50/120/250).
  "Active" is `ends_at > now`: no job to expire anything. Buying again while one runs adds days to the end, at most
  `BOOST_MAX_AHEAD_DAYS` (30) ahead. A client `request_id` becomes the spend entry's `ref`, so a double click charges once. No
  refunds for a boost that ends early because the listing sold (stated before purchase); staff can adjust by hand with a note.
* **Seller value without extra writes.** `views_since` = `listing.view_count - views_at_start` (the existing counter), so the seller sees
  what the boost bought and no page view writes anything new.
* **Sponsored strip, never the main list.** `GET /api/credits/sponsored/` returns up to `SPONSORED_COUNT` (4) running boosts, at random,
  through `listing_posts()` (blocks and moderation still apply) in a constant number of queries. The cursor-paginated marketplace order
  is untouched. The page always labels the strip "Sponsored".
* **Optional like email and payments.** `CREDITS_ENABLED` needs `FINTECH_ENABLED`, `FINTECH_DIRECT_ENABLED` and a platform number (or the explicit switch).
  Off, every credits endpoint says so and the web app shows nothing.
* **Automatic notices come from a system account** (`hubbly.system`, cannot log in, its name cannot be registered): "Hubbly added credit
  to your account".

## Consequences
* A seller needs no card: top up in taka, boost, see views since. Staff have one daily chore, pasting the platform number's messages
  (or the next step: an SMS forwarder or a gateway adapter).
* Credit already spent is not recoverable by us after a reversal; the negative balance is the debt, and the cap on top-ups bounds it.
* Not built: promotions other than boosts, bulk packs with bonuses, a staff list of all accounts, refund rules beyond manual adjustment,
  expiry of unused credit (check local rules before adding one).
* The concurrent-spend test needs PostgreSQL row locks; on SQLite it is skipped, so the serialisation is not proven by this suite.
