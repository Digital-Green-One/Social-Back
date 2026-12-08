# 0013. Follow is a one-way edge; a seller is a profile that has listings

**Status:** accepted

## Context
Hubbly is meant to be an easy, scalable social marketing and sales platform. Sellers and creators need an audience, and
buyers need to see who they are dealing with. The obvious heavy answer is a second kind of account (a business "Page") with
its own roles, followers, feed rules, moderation and impersonation problems. We do not need that to reach the goal.

## Decision
**Follow** (`apps/friends`, table `Follow(follower, followee)`): one row per edge, no consent, no extra access.
* Following puts the person's posts **that you may already see** in your feed. `visible_posts` is still the only visibility
  rule ([ADR 0001](0001-one-visibility-function.md)), so friends-only and private posts stay out and hidden posts stay hidden.
* **Scales by construction.** "Who I follow" is a SQL subquery (`following_ids(user)`), never a Python list, so the feed is one
  statement however many people someone follows (friends were a Python list at the time; [ADR 0014](0014-friend-lists-in-sql.md) made them a subquery too). The
  unique `(follower, followee)` index serves "who do I follow"; an index on `(followee, -id)` serves "who follows X" and its
  count. A test fails if the follow list is ever materialised.
* A block removes follows in both directions and forbids new ones; someone who blocked you is a 404, as everywhere.
* A follow notifies once until it is read (follow, unfollow, follow cannot be used to ping someone).
* Counts are computed when a profile is opened (two `COUNT`s), not denormalised: a profile is one object, not a list. Move to a
  counter column only if profiles become hot.

**Seller identity** is not an account type. A profile reports `seller: {listings_available, listings_sold}` (one aggregate over
the listings the viewer may see) next to the rating that already exists; the web profile shows a "Seller" chip and a Shop tab
(`/marketplace/listings/?user=`, which already existed). Anyone with a listing is a seller; nothing to apply for or verify.

`GET /posts/reels/?following=1` limits reels to people you follow (the web "Following" tab).

## Consequences
* Marketing: a creator's reels and posts reach followers with no friendship. Sales: reviews, listings and what they have sold
  sit on one profile.
* No team accounts, no brand name claims, no verification badge, no analytics. If real businesses ask for those, a Page can be
  added later as an identity that *authors* through the same `Post` and `Follow` code; nothing here blocks it.
* Following is public (anyone can see who follows whom, minus blocks). A private-follower option is not built.
* A follower list is people-only; it does not (yet) show whether *you* follow each of them.
