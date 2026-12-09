# 0020. A fintech layer inside Hubbly: orchestration, not custody

**Status:** accepted; all six steps built (ledger and practice wallet with escrow, direct bKash/Nagad payments, gateway for credits [ADR 0021], seller money page, browser tests). Live real-money use waits on: real SMS samples for the parser, one real gateway sandbox run, and a licensed custody provider before any wallet holds real money.

## Context
Hubbly sells and promotes things; people want a proper fintech experience around it (wallet, buying, refunds, paying for growth). Hubbly
has no payment licence, so it must not hold customer money, run escrow, or pay people out itself (rules differ and change: confirm with
a lawyer; a licensed partner or provider must hold the funds). ADR 0018 and 0019 solved two cases with PayMatch as a second service;
the wish now is for a single, proper fintech module that works with whichever real providers hold the money.

## Decision
* **Orchestration, not custody.** Providers (bKash, Nagad, a gateway, a licensed partner) hold and move real money. Hubbly starts payments,
  asks the provider server-to-server whether they happened, and records the result in its own ledger, then decides what it means (a
  balance, a purchase, a boost). A Hubbly balance is a *mirror* of what a provider holds for the person.
* **One module, `apps/fintech`, inside the Hubbly API** (same login and profile; one deployment), walled off: its own tables, one service
  layer as the only door, its own web area (`/wallet`), its own switch. If a licence or stricter isolation arrives, the module has its
  own tables and one door, so it can move to its own service.
* **A double-entry ledger.** `Journal` (unique `ref`, so a replayed event posts once) with `Entry` lines that add up to zero; `Account`
  balances are cached sums written in the same transaction under row locks taken in a fixed order. Kinds: wallet (what Hubbly owes a
  person on a provider's behalf), clearing (one per provider: minus what that provider holds), fees. The database refuses a negative wallet
  and a zero entry. A clawback of money already spent will be a debt on its own account, never a negative wallet.
  `manage.py check_fintech` and the staff summary prove: balances equal their entries, every journal is zero, all balances sum to zero.
* **A provider interface** (`start`, `verify`, later `refund` and `payout`). Only the provider's own server-side answer (`verify`) decides
  success; the browser returning from a checkout proves nothing. A paid answer for a different amount or currency credits nothing.
* **Practice mode by default.** `FINTECH_MODE=practice` uses play money through a practice provider that keeps its own records like a real
  one. `live` refuses the practice provider outright, so real money cannot move through it. Everything is off until `FINTECH_ENABLED`.
* **Anti-goals:** Hubbly never holds funds, never routes sale money through its own account, never pays out by itself, and does not fake
  escrow: escrow and payouts exist only when a provider that offers them is plugged in.

## Step 2: buying with the wallet (escrow), and the rules that fence it
* **Practice money must never cause a real-world effect.** A practice order never marks the listing sold, never sets sold-to, never unlocks
  a verified-purchase review, and never uses the payment notifications or badges; it has its own `fin_*` notices that say PRACTICE and
  "do not hand over goods". It works only between two people who both switched practice on in their wallet. Otherwise play-money
  purchases on a real marketplace would be a scam and review-faking tool.
* **Live mode is guarded in code.** `live` refuses wallet orders unless a provider that *holds each person's funds under its own licence*
  (`custody = True`) exists, and refuses wallet deposits from any provider without custody. A gateway pays Hubbly's own merchant account, so
  crediting a user wallet from it would be Hubbly holding customer money, whatever the ledger calls it; gateways stay for Hubbly's own
  services (credits, boosts).
* **Escrow as a HOLD account per order** (never negative). Journals, once each (`order:<ref>:fund|release|refund`): fund = buyer wallet to
  hold; release = hold to seller wallet minus the fee (settings, rounded half up, capped at the amount) and to the fees account; refund =
  hold back to the buyer. The books check also proves a live order's hold equals its amount and every finished order's hold is empty.
* **States:** funded -> shipped -> released; funded|shipped -> refunded; shipped -> disputed -> released|refunded (staff decide, with a
  recorded reason). One live order per listing (a database constraint; first to fund wins), a client request id makes a double click buy once.
* **Deadlines with no cron:** a seller who never ships (`FINTECH_SHIP_DAYS`) means the buyer is refunded; a buyer who never confirms or
  disputes (`FINTECH_RELEASE_DAYS`) means the seller is paid; a dispute stops the clock. Acted on whenever an order is looked at, and by
  `manage.py release_due_orders` for orders nobody opens; both are safe to repeat.
* **Provider webhooks** (`/api/fintech/webhooks/<provider>/`): the signature only proves who is calling; the payload's own status and amount
  are never believed. We look the payment up and ask the provider (`verify`). The dedupe receipt is written after success, so an event that
  crashed is retried.
* **Out of scope here:** refunding after release (staff use a noted adjustment), and deleting a user who has ledger history (the database
  refuses it on purpose; such accounts should be deactivated).

## Plan (one commit each)
1. Ledger, providers, practice provider, deposits (this record). 2. Orders and payments with verified webhooks, refund records.
3. Real bKash/Nagad direct verification (replacing the dependency on PayMatch): done. 4. A gateway provider for credits and refunds (ADR 0021): done.
5. Disputes, staff tools, seller dashboards: done. 6. Browser tests: done (`e2e/wallet`, `direct`, `credits`, `gateway`, `seller-money`). Step 3 is built: **direct payments** (`apps/fintech/direct`) replace PayMatch. The seller's own SMS is parsed and matched by the
parser/matcher ported from PayMatch (same frozen evaluation; message times read as Asia/Dhaka), `PaymentRecord` is the evidence, a claim
(TrxID + the number paid from) only ever points at a record, and one record pays one order once. Direct orders have real effects (sold,
sold-to, verified purchase) and post nothing to the ledger; credit top-ups use the same engine through a registered source. `apps/payments`
and the PayMatch client were removed. The wallet's practice orders and direct orders are kept apart by `funding`/`practice` (own unique
constraints, and the books check covers wallet orders only). The parser templates are illustrative until real messages are collected.

## Consequences
* Practice mode proves the experience, not real settlement; going live needs a real provider and a security review.
* Disputes need human staff decisions; the ledger records them but cannot force a seller to return money.

**Step 5 (seller dashboard) is built:** `apps/fintech/direct/dashboard.py` and `GET /api/fintech/direct/seller/summary/`, shown as the Money section of "My sales" with the seller's credit balance. Read-only; it counts real direct orders only.

**Decision (2026-12-09): Hubbly is a broker, never a real-money wallet.** It introduces the parties, verifies that money moved (the seller's own payment message, or a gateway's server-to-server answer for Hubbly's own services) and keeps the evidence; it never holds, moves or pays out customer money, so it never refunds either. The wallet stays a practice (play-money) feature; in live mode wallet orders and deposits are refused, and no real-money wallet will be built. A refund of a direct sale is the seller paying the buyer back from their own account and recording it in Hubbly (`Order.refunded_at`, status `refunded`, the seller's word, labelled), which puts the listing back on sale. Credits are Hubbly's own service, so Hubbly (staff) refunds a gateway top-up through the gateway or records a reversed one.

**Order problems (broker model):** `OrderReport` records a problem either party raises on a direct order. It changes nothing about the order and moves no money; staff read the evidence (claim, payment record or seller's word, refund state, the other person's report count), contact the people, and write down the outcome. Trust consequences come from the existing tools (verified-sales count, reviews, account moderation), not from Hubbly taking or returning money.
