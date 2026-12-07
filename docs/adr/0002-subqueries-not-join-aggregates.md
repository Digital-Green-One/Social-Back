# 0002. Per-post counts are correlated subqueries, not a join with GROUP BY

**Status:** accepted (revised after measuring)

## Context
Each post card shows reaction counts per type, comment count and share count. The first implementation joined
`reactions` and used `COUNT(...) FILTER (...)` with `GROUP BY`. It was correct and fast on a small database.

Profiling with 30,000 posts showed the join is a trap. The database must **aggregate every visible post and sort the
result before `LIMIT` can apply**, so a page of 10 costs as much as the whole table. On PostgreSQL 16:

| endpoint | join + GROUP BY | subqueries |
|---|---:|---:|
| explore (p50) | 230 ms | 21 ms |
| search (p50 / p95) | 318 / 1069 ms | 109 / 111 ms |

## Decision
Every count is a correlated subquery (`Coalesce(Subquery(...), 0)`), the same pattern already used for comments and
shares. Subqueries are evaluated only for the rows of the page returned, so the cost follows the page size, not the table size.

## Consequences
* ~11x faster explore, more stable tail latency, and no growth with table size for the page query.
* Counts stay exact (a join to two child tables would multiply rows).
* The query text is longer (one subquery per reaction type). Acceptable at six types; if types grow, store the counts
  denormalised on `Post` and update them in the write path.
* A regression guard (`ReactionCountTests.test_page_query_has_no_reaction_join_or_group_by`) fails if the join returns,
  and was checked by reverting the fix.
