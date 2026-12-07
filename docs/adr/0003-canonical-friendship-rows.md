# 0003. One canonical row per friendship

**Status:** accepted

## Context
Friendship is symmetric. Storing it as two rows (A→B, B→A) lets them disagree; storing one row with arbitrary order
lets (A,B) and (B,A) both exist. Two people sending each other a request at the same moment must not produce two relationships.

## Decision
One row per pair with `user1_id < user2_id`, enforced by a **unique constraint and a check constraint** in the database.
A request in the opposite direction of an existing one is treated as acceptance.

## Consequences
* Duplicate or crossed friendships are impossible, even under concurrent requests, because the database refuses them.
* Lookups need `Q(user1=u) | Q(user2=u)`; `friend_ids()` returns a set.
* Known limit: `friend_ids()` loads ids into Python. Fine for thousands of friends; beyond that, move to SQL joins or a denormalised table (see ROADMAP).
