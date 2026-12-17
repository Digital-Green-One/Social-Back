# 0026. Remove the practice wallet

Status: accepted (2026-12-17). Supersedes the wallet parts of [ADR 0020](0020-fintech-layer-orchestration-not-custody.md).

## Context
The first fintech layer had a practice **wallet**: a balance, top-ups, and escrow orders (funded, shipped, released, disputed) with staff dispute
resolution, backed by a double-entry ledger. It used play money. Since then the product settled on a broker model: people pay the seller's own
bKash/Nagad number or cash, and Hubbly only checks and records it. Hubbly never holds money. The wallet held a balance and fitted neither the
broker model nor a social app, and real money transfer is deferred until a licensed partner is chosen.

## Decision
Remove the wallet and its escrow orders: the balance and ledger (`Account`, `Journal`, `Entry`), top-up intents (`Intent`), webhook receipts, the
wallet endpoints (`/api/fintech/` top-ups, listings/buy, orders, profile, admin disputes), the wallet and dispute pages in the web app, and the
`FINTECH_TOPUP_*`, `FINTECH_MAX_BALANCE`, `FINTECH_FEE_PERCENT`, `FINTECH_SHIP_DAYS` and `FINTECH_RELEASE_DAYS` settings.

Kept: direct payments (`/api/fintech/direct/`), payment requests and bill splitting, receipts, order problem reports, credits (boosts, bought by
bKash/Nagad number or a gateway, with their own ledger), and the payment providers that credits use.

## Consequences
* One payment path instead of two; the money story is "the seller is paid directly and Hubbly records it".
* `Order` lost its escrow-only columns (`fee`, `deadline_at`, `released_at`, dispute fields). Old practice rows keep working as plain orders.
* If a licensed partner is chosen later, a wallet or escrow is built again on top of that partner, not on a Hubbly-held balance.
