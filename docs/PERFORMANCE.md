# Performance

## Method
`python manage.py bench_scale` bulk-loads synthetic data into a **scratch** database (the command refuses any database whose
name does not contain `bench` or `scratch`), then calls each hot endpoint 30 times through DRF's test client as an
authenticated user with about 500 friends (600 random picks from 2,000 users, so some repeat), and records p50, p95 and the number of SQL queries.

Data: 2,000 users, 30,000 posts (a third friends-only, 3,000 of them listings), 39,000 comments, 60,000 reactions.

```bash
DB_NAME=hubbly_bench DB_ENGINE=postgres python manage.py migrate
DB_NAME=hubbly_bench DB_ENGINE=postgres python manage.py bench_scale
```

**Caveats, honestly:** one laptop, PostgreSQL 16 in a container, in-process client (so no network and no gunicorn),
warm cache, one user's view. Treat the numbers as relative (before vs after, endpoint vs endpoint), not as a capacity claim.

## What profiling found

`EXPLAIN` on the explore query showed `USE TEMP B-TREE FOR GROUP BY` followed by `... FOR ORDER BY`: the per-type
reaction counts were a `LEFT JOIN` + `GROUP BY`, so the database aggregated **every** visible post before applying
`LIMIT 10`. Cost grew with the table, not the page. Fix and reasoning: [ADR 0002](adr/0002-subqueries-not-join-aggregates.md).

### PostgreSQL 16

| endpoint | before p50 | after p50 | before p95 | after p95 | queries |
|---|---:|---:|---:|---:|---:|
| **explore** | 230.4 ms | **21.1 ms** | 233.5 | 23.1 | 4 |
| **search** (people + posts + listings) | 317.6 ms | **109.0 ms** | 1068.7 | 111.1 | 10 |
| feed (first page) | 20.9 ms | 23.9 ms | 28.3 | 30.2 | 5 |
| marketplace list | 23.3 ms | 23.5 ms | 24.6 | 24.3 | 4 |
| marketplace filtered | 21.6 ms | 20.1 ms | 26.1 | 20.6 | 4 |
| friend suggestions | 13.2 ms | 13.0 ms | 14.1 | 14.1 | 6 |
| notifications | 1.4 ms | 1.3 ms | 1.5 | 1.5 | 1 |

Feed does not improve because it was already narrowed to the viewer's friends before aggregation; the difference there is noise.
The 1,069 ms search p95 "before" is one outlier among 30 runs (cause not investigated); read the p50, which is the stable figure.

### SQLite (same data shape, 3,000 listings)

| endpoint | before p50 | after p50 |
|---|---:|---:|
| explore | 244.7 ms | 9.0 ms |
| search | 270.4 ms | 44.4 ms |
| feed | 71.1 ms | 19.8 ms |

## What is still slow, and the next step

**Post search** is `content ILIKE '%term%'`: a sequential scan. 109 ms at 30,000 posts is fine, and will be seconds at
millions. Next step: PostgreSQL trigram (`pg_trgm` GIN) or full-text search on `Post.content` and `Listing.title`, with the
current `icontains` kept as the SQLite fallback. It is in the [ROADMAP](ROADMAP.md) rather than half-built here, because
it needs a migration that only applies on PostgreSQL.

## Guarding it
* `tests/test_queries.py` and the `*_has_constant_queries` tests fail if a list endpoint starts issuing N+1 queries.
* `ReactionCountTests.test_page_query_has_no_reaction_join_or_group_by` fails if the aggregate join returns.
  It was verified by reverting the fix and watching it fail.
* Timing itself is **not** asserted in tests (it would be flaky); re-run `bench_scale` when touching `selectors.py`.
