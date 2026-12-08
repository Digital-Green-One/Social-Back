# 0014. "Who are my friends" is a SQL subquery, never a Python list

**Status:** accepted (replaces the `friend_ids()` helper named as a limit in the roadmap and in [ADR 0013](0013-follow-and-seller-identity.md))

## Context
Friendships are one canonical row per pair, `user1 < user2` ([ADR 0003](0003-canonical-friendship-rows.md)). Visibility, the
feed, stories, suggestions and the friends list all needed "the people who are my friends", and `friend_ids(user)` answered
by loading every id into Python and sending them back to the database as a giant `IN (...)`. That costs memory and a bigger
statement for every request, grows with the number of friends, and is the first thing to hurt for a person with thousands of
friends or a popular seller.

## Decision
`friend_q(field, user)` in `apps/friends/services.py` returns a `Q` made of two `__in` subqueries (rows where I am `user1`, and
rows where I am `user2`, each selecting the other side). Everything that used the list now uses that:
* `visible_posts` and `feed_posts` (`friend_q('author_id', user)`), the stories rules, the friends-of-a-profile list, the account
  export and the "people you may know" candidates.
* `relationship_map` and `mutual_counts` ask only about the people on the page (two grouped queries, whatever the page size).
* `suggestions` is friends-of-friends in SQL over a bounded pool (`SUGGESTION_POOL = 500` candidates, ranked by mutual friends),
  with a plain fallback that excludes my friends by subquery.

`friend_ids` is gone, so nothing can bring the Python list back by habit.

## Consequences
* One statement per list, whatever the number of friends. `tests/test_friend_queries.py` proves the new queries return exactly what
  a brute-force check over the same data returns (visibility with a friendship stored on either side, suggestions rules) and
  that the number of queries stays constant as friends grow.
* The database must plan two correlated subqueries; the unique `(user1, user2)` index serves the first and the foreign-key index on `user2` the second.
  At very large scale a denormalised "friends of" table or a graph store would be next; nothing here blocks it because every caller
  goes through `friend_q`.
* Suggestions look at the best 500 candidates, not everyone: good enough for a "people you may know" strip, not an exhaustive list.
