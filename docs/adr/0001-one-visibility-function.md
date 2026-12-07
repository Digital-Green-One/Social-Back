# 0001. One function decides what a user may see

**Status:** accepted

## Context
Posts can be public, friends-only, only-me, inside a private group, hidden by a moderator, or written by someone the
viewer has blocked. Comments, reactions, shares, saves, reports, search, profiles and the group feed all reach a post.
If each endpoint re-implements the rules, the one that forgets leaks private content, and a leak is the worst failure a
social product can have.

## Decision
`apps/posts/selectors.py::visible_posts(user)` is the only place the rules live. Every endpoint that returns or
touches a post starts from it. Content the viewer cannot see answers **404**, not 403, so existence is not revealed.

## Consequences
* Privacy bugs are fixed once. Tests aim at each "side door" (comment on, react to, share, save, report, search for an
  invisible post) and all must 404.
* Blocking, moderator-hide and group privacy were added later by editing one function.
* Cost: the query is a large `OR`. That cost is controlled by [ADR 0002](0002-subqueries-not-join-aggregates.md) and measured in [PERFORMANCE.md](../PERFORMANCE.md).
* Weakness: nothing stops a *new* endpoint from skipping the selector. Mitigation is review and the side-door tests, not the type system.
