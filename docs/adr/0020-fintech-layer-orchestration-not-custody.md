# 0020. A fintech layer inside Hubbly: orchestration, not custody

**Status:** accepted (step 1 of 6 built: ledger, provider interface, practice provider, deposits)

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

## Plan (one commit each)
1. Ledger, providers, practice provider, deposits (this record). 2. Orders and payments with verified webhooks, refund records.
3. Real bKash/Nagad direct verification as a provider (replacing the dependency on PayMatch). 4. A gateway provider (credits, boosts,
refunds). 5. Disputes, staff tools, seller dashboards. 6. Browser tests. Existing `apps/payments`, `apps/credits` and PayMatch keep
working until their replacements do; nothing is removed before then.

## Consequences
* Practice mode proves the experience, not real settlement; going live needs a real provider and a security review.
* Disputes need human staff decisions; the ledger records them but cannot force a seller to return money.
