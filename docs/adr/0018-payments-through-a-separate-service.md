# 0018. Payments live in a separate service; Hubbly never holds money

**Status:** superseded by [ADR 0020](0020-fintech-layer-orchestration-not-custody.md). The idea (the seller's own SMS proves the payment, Hubbly
never holds money) is unchanged and is now built inside Hubbly (`apps/fintech/direct`, the parser, matcher and frozen evaluation ported
from PayMatch). The separate service, the signed client and `apps/payments` were removed; the text below is kept as the record of why.

## Context
Buyers and sellers in Bangladesh mostly pay by bKash or Nagad, and a seller needs to know *who paid for what*. Holding customer money,
running a wallet or paying sellers out is regulated (a licensed payment service provider or mobile financial service is needed; confirm
the current rules with a lawyer before doing any of it). A marketplace that quietly starts keeping balances takes on that burden and
a ledger it must get exactly right. We already have a service built for the hard part: **PayMatch** (the `FinTech` project) reads the
seller's own payment messages, matches them to orders and keeps a double-entry ledger.

## Decision
* **Two apps, two databases, signed REST both ways.** Hubbly keeps listings, people and chat. PayMatch keeps payment records and the
  books. Hubbly calls `/api/partners/v1/` with an HMAC over timestamp, method, path and body hash (`apps/payments/client.py`,
  5-minute window, idempotent by our payment `ref`); PayMatch calls back `POST /api/payments/webhook/` with `X-PayMatch-Signature`
  (`t=<ts>,v1=<hmac of "<ts>." + raw body>`), at least once, deduplicated by event id.
* **Hubbly never holds money.** Rail 1, built: the buyer pays the *seller's own* bKash or Nagad number; the seller pastes the payment
  SMS; PayMatch matches it (amount, sender number, TrxID) and tells Hubbly the order is paid; Hubbly marks the listing sold **to that
  buyer**, which makes the review a verified purchase backed by a real payment record. Later rails, in order of licensing burden:
  prepaid credits for Hubbly's own services (platform as merchant, non-withdrawable), a gateway checkout for sellers who have one, and
  escrow or wallets only through a licensed partner. None of those needs a change to this contract.
* **Evidence is shown, not hidden.** A paid payment says what backs it: `PAYMENT_RECORD` (the seller's own SMS), `GATEWAY`, or
  `SELLER_CONFIRMED` (only the seller's word). The page shows "verified" or "confirmed by seller" accordingly.
* **Identity by reference.** The Hubbly user id is the PayMatch seller's external id; the PayMatch side creates a shop with a
  synthetic owner that cannot log in. No passwords or tokens are shared.
* **Optional, like email (ADR 0016).** Payments switch on only when `PAY_URL`, `PAY_KEY_ID`, `PAY_SECRET` and `PAY_WEBHOOK_SECRET` are
  all set (`PAYMENTS_ENABLED` overrides). Off, every payments endpoint answers plainly that it is not set up, the web app shows no
  payment UI, and nothing calls out. Tests force it off and use a fake client.
* **Failure is a message, not a 500.** A network error or 5xx from PayMatch becomes `503 "try again"`; a refusal keeps PayMatch's own
  words. A webhook is acknowledged only after it was processed (the dedupe receipt is written last, so a crash is retried), a paid event
  for a different amount than we asked for never completes a sale, and a bad or stale signature changes nothing.
* **Rules that keep it small.** BDT and Bangladeshi mobile numbers only (`PAY_CURRENCY`); a listing keeps its currency once it has
  offers or payments; the price is the seller's accepted offer for that buyer, else the asking price, and a changed price cancels the
  old order and opens a new one; one live payment per buyer and listing (a partial unique constraint); when a listing is paid, the
  other buyers' open orders are cancelled.

## Consequences
* A seller who is not set up, or a listing not in BDT, simply has no "Pay" button; everything else on the marketplace works as before.
* The sale is only as strong as the evidence: a seller can still confirm by hand, and the label says so.
* If a payment is later reversed, the listing stays sold until the seller puts it back on sale (they are told); we do not silently
  rewrite a sale.
* Two deployables to run. PayMatch needs PostgreSQL in production and its outbox worker (`run_worker`) so webhooks leave. Setup and
  the partner API contract: `FinTech/docs/INTEGRATION.md`.
* Not built: credits to spend inside Hubbly, a buyer-side wallet, refunds and payouts, a card gateway adapter.
