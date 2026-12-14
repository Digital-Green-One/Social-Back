# ADR 0025: Payment requests and bill splitting in chat

Status: accepted (backlog item 7, under the broker model of [ADR 0020](0020-fintech-layer-orchestration-not-custody.md): Hubbly verifies and records, people pay each other).

## Why
Most small money between people in Bangladesh is "send me what you owe for lunch". A card in the chat that says who owes whom and shows
when it is settled covers that, and splitting a bill is the same card sent to several people.

## Decisions
- **A request is a direct order** (`Order.kind = 'request'`, no listing, no task): the requester is the seller, the person asked is the buyer. It
  settles exactly like a sale: the payer sends money to the requester's own bKash/Nagad number and the requester's payment message proves it, or
  the payer reads the handover code in cash, or the requester says "I was paid". Reports, receipts, reminders and expiry all work unchanged.
- **It is not a sale.** Requests never count for verified deals or trust levels (`dashboard.verified_sales`), never make a review "verified"
  (`reviews.services._paid_orders`), send no review invites, and have no delivery. Otherwise two friends could farm a reputation.
- **The card** is a chat `Message` of kind `payreq` with an `order` link (`apps/chat/payments.py`). The web card reads the order live, so it always
  shows the current state; people in a group chat who are not part of the order just see the line of text. A settled request writes a
  system line into the chat.
- **Group chats:** a one-to-one chat asks the other person; in a group the requester names who (`payer_id`).
- **Split a bill:** the person who paid asks everyone else, or the people they tick, for an equal share, optionally counting themselves as one of the
  sharers. Shares are whole cents that add up to the bill (leftover cents go one each to the payers, in order). One order and one card per person,
  all or nothing in one transaction (a block anywhere cancels the whole thing).
- **Limits:** BDT only, more than zero and at most 500,000 per request, the same write throttle as other chat posts.

## Not built
A bill that tracks who has paid in one place (each card shows its own state for now); reminders to people who have not paid (the existing
unpaid-order reminder covers them); splitting unequally.
