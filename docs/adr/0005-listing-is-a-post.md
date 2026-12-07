# 0005. A listing is a post

**Status:** accepted

## Context
Product discussion is the point of the app. A separate `Listing` entity with its own comments, reactions, sharing, saving,
reporting and privacy would duplicate all of that, and every future post feature would need building twice.

## Decision
`Post.kind = 'listing'` plus a one-to-one `Listing` (price, condition, status...). Comments, reactions, shares, saves,
notifications, reports, moderation and the visibility rules ([ADR 0001](0001-one-visibility-function.md)) apply unchanged.
The feed and explore exclude listings; the marketplace endpoint selects them.

## Consequences
* New post features reach listings for free; saved-listing alerts were a few lines because "save" already existed.
* Listings are always public. Private or friends-only listings would need the `Listing` rules to diverge from `Post`.
* Queries must `select_related('listing')`; a constant-query test covers it.
