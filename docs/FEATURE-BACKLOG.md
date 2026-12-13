# Feature backlog (no real money transfer)

Real money transfer (a wallet, escrow, payouts) is deferred until a licensed partner is chosen (ADR 0020). Everything below keeps the broker model:
Hubbly verifies and records, the people pay each other. One item = one commit with tests, in this order.

| # | Item | Size | Builds on |
|---|------|------|-----------|
| 1 | ~~**Close the loop after a deal**~~ **done**: both people get a "leave a review" notice when a sale or job settles (opens the other person's Reviews tab); either side of a deal can review the other, with no chat needed, marked "Verified deal"; order-report reasons are worded for jobs | M | reviews, ADR 0024 "next" |
| 2 | ~~**Saved searches with alerts**~~ **done**: "Alert me" on the Marketplace and Tasks filters, up to 10 alerts per person, one notice per matching new listing or task (none if the spam filter flagged it, none twice for a nearby helper), managed on `/marketplace/alerts` | S | notifications, city |
| 3 | ~~**Bangla / English toggle**~~ **done (foundation)**: `User.language`, a switch on the login page, header and settings, `t('English text')` with `lib/bn.ts` (a missing text shows in English), notifications and digest lines in Bangla. Translated so far: navigation, login, marketplace list, Tasks pages and the job payment panel. **Next:** wrap the remaining screens (posts, chat, profile, listing page, wallet, credits, admin), city names, dates, and have a native speaker review `bn.ts` and `notifications/bn.py` | M | web `lib/` |
| 4 | ~~**Delivery status and receipts**~~ **done**: the seller marks a settled sale "sent" with an optional courier and tracking number (correctable), the buyer is told and presses "I received it" (the seller is told); a printable receipt per settled or refunded deal (`/receipts/<id>`, either person) and a printable monthly seller statement (`/marketplace/statement`, Bangladesh-time months, per-currency totals, refunds shown apart); `apps/fintech/direct/{delivery,receipts}.py`, verbs `order_shipped` / `order_received`, `e2e/delivery.mjs` | S | orders, CSV export |
| 5 | **Trust levels and the seller / helper shop page**: New, Trusted, Top (verified deals, ratings, reply time, few problems); shop tab with banner, hours, areas | M | verified_sales, profiles |
| 6 | **More to spend credits on**: boost a task, featured shop | S | credits, boosts |
| 7 | **Payment-request card in chat**, then **group bill splitting** (each pays the one who paid; their bKash message verifies it) | M | pay-from-chat, direct engine |
| 8 | **Experts / remote work** type on tasks (city optional, longer jobs, skills) | M | tasks |

Later, needs advice or an outside service: samity (savings circle) tracker and fundraisers (legal advice first); Android SMS forwarder, courier APIs,
push notifications, Google sign-in, ID verification (outside services); wallet, escrow, payouts, bill pay (licensed partner).

Not copied from CholoBD: a stored balance ("CholoPay", custodial), and dispatching a task "one by one" to online helpers (a broadcast to everyone
available is simpler and enough at beta size).
