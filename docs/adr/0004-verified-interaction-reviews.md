# 0004. A seller can only be reviewed by someone they have talked to

**Status:** accepted (with a known gap)

## Context
Ratings are the main trust signal between strangers, and the first thing attackers target: a seller makes accounts to
praise themselves, or a rival makes accounts to sink them. The app has **no payment flow**, so a completed sale cannot be proven.

## Options
1. **Anyone may review anyone.** Simple; trivially gamed.
2. **Only after a proven sale.** The right answer, but needs payments or a "sold to X" action both sides confirm. Not built yet.
3. **Only after a two-way conversation.** Proves the two accounts interacted, costs the attacker a reply from the seller.

## Decision
Option 3. `has_dealt_with(reviewer, seller)` is true only when **both** have sent at least one message in their shared
conversation. One review per (reviewer, seller), enforced by a unique constraint; ratings are checked 1-5 and
self-review is rejected by database check constraints, not only by the API.

## Consequences
* A stranger or a seller-controlled second account cannot review unless the seller replies to it. The seller's own
  sock puppet *can* if the seller plays both sides. This is the residual risk (R1 in the requirements).
* Moves to option 2 cleanly: replace `has_dealt_with` with a check on a confirmed sale. Callers do not change.
* Blocking hides reviews both ways, so a blocked user cannot read or leave one.
