# Requirements analysis

This is the analysis the design was built from: the problem, who has it, what the system must do and how well,
what can go wrong, and what was deliberately left out. Every requirement has an ID and points to the code and tests
that satisfy it, so it can be checked, not just believed.

## 1. Problem

People trust other people's opinions about products, but the tools they have are split in two:

* **Social networks** are good for conversation and bad for buying: a product post has no price, no status, no way
  to tell whether the seller is real.
* **Classifieds sites** are good for listing and bad for community: strangers, no discussion, no accountability,
  and scams are the dominant failure.

**Hubbly's position:** a social network where every product listing is also a discussion, with the trust and safety
tooling that makes it safe to deal with people you have never met.

## 2. Stakeholders and what each needs

| Who | Job to be done | What goes wrong today |
|---|---|---|
| **Buyer** | Judge whether an item and its seller are genuine, ask questions, hear when a saved item drops in price or sells | Scams, ghost sellers, asking "is it still available?" in a thread nobody reads |
| **Seller** | Reach local buyers, build a reputation, manage listings | No reputation carries over; fake reviews drown real ones |
| **Community member** | Talk about products with friends and groups without being harassed | Harassment, spam waves, unwanted contact |
| **Moderator** | Clear a report queue quickly and defensibly | No audit trail; deleting evidence; no way to undo |
| **Operator** | Run it with few people and know when it is broken | Silent failures, slow pages as data grows, data-protection exposure |
| **Privacy regulator / user** | Control and remove their own data | Hidden location metadata in photos; no export, no deletion |

## 3. Functional requirements

Priority: **M**ust, **S**hould. "Evidence" is where to look.

### Discussion and content
| ID | Requirement | P | Evidence |
|---|---|---|---|
| F-01 | Post text and up to 10 photos or video with a privacy level (public / friends / only me) | M | `apps/posts`; `tests/test_posts.py` |
| F-02 | Reactions, threaded comments, shares, saves on any post | M | `apps/posts/views.py`; `tests/test_posts.py` |
| F-03 | A listing has price, condition, location and status and **is a post**, so it gets F-02 for free | M | `apps/marketplace`; [ADR 0005](adr/0005-listing-is-a-post.md) |
| F-04 | Friends, requests, suggestions, groups (public/private, roles, join requests), 24 h stories | S | `apps/friends`, `apps/communities`, `apps/stories` |

### Trust between strangers
| ID | Requirement | P | Evidence |
|---|---|---|---|
| T-01 | A buyer can message a seller **about a specific listing**; the chat shows the item (title, price, status, photo) | M | `Message.about_post`; `tests/test_marketplace_trust.py::ListingChatTests` |
| T-02 | A buyer can rate a seller 1-5 with a comment, once per seller (later edits replace it) | M | `apps/reviews`; `ReviewTests` |
| T-03 | **Only someone who has actually exchanged messages with the seller may review**; strangers, one-sided chats and self-reviews are refused | M | `apps/reviews/services.py::has_dealt_with`; [ADR 0004](adr/0004-verified-interaction-reviews.md) |
| T-04 | A seller's average and count appear on their profile; distribution on their review page | S | `ProfileView`, `SellerReviewsView` |
| T-05 | People who saved a listing are told when it **sells** or its **price drops**; repeat alerts wait until the previous one is read, and blocked users are never told | S | `notify_many`; `SavedListingAlertTests` |
| T-06 | A buyer can **make, change and withdraw an offer** on an available listing (one pending offer each); the seller accepts or declines; only the two of them see it | S | `apps/marketplace/offers.py`; `tests/test_offers.py`; [ADR 0015](adr/0015-offers-sold-to-and-seller-stats.md) |
| T-07 | A seller can mark a listing **sold to a named buyer** (someone who made an offer or wrote to them); that buyer may then review without the chat and the review shows **verified purchase** | S | `Listing.sold_to`, `reviews/services.py`; `tests/test_offers.py` |
| T-08 | A seller sees **their own numbers** (views, saves, messages, offers per listing and in total); the cost does not grow with the number of listings | S | `SellerStatsView`; `tests/test_offers.py::SellerStatsTests` |
| T-09 | Creating a listing needs a **verified email address** once the server can send email; with no email set up nobody is asked | S | `apps/marketplace/views.py`; `tests/test_email.py`; [ADR 0016](adr/0016-optional-email.md) |

### Live communication
| ID | Requirement | P | Evidence |
|---|---|---|---|
| L-01 | A chat message reaches the other person in well under a second, on any page, with the unread badge updated; if live delivery is unavailable the app still delivers (polling) | M | WebSocket push, [ADR 0006](adr/0006-websockets-with-channels.md); `tests/test_live.py`; browser test reads the socket frames (30-80 ms) and proves the fallback |
| L-02 | The other person sees "typing…"; it can never reach a stranger or a blocked user and cannot be used to flood | S | `TypingIndicatorTests`; browser test (shows, clears, expires) |
| L-03 | Two people in a conversation can have an **audio or video call**, from the chat, answered on any page, on any of their tabs | M | [ADR 0007](adr/0007-webrtc-calls-signalled-over-the-socket.md); `tests/test_calls.py` (16); `e2e/calls.mjs` with two real browsers and live media |
| L-04 | 1:1 calls respect privacy: only the two people of a 1:1 conversation, never through a block; a stranger cannot ring, join, hijack or inject into a call | M | `call_peer`, per-socket call state; forged-id and block tests |
| L-05 | Real-life call situations behave: busy, both calling at once, caller cancels, no answer (leaves a missed-call note), declined, answered on another tab, camera/microphone blocked, connection lost | M | state machine in `social-web/src/lib/calls.tsx`; each case is a browser test |
| L-06 | Calls connect for most networks (STUN) and, with a TURN relay, for the rest; TURN credentials expire and the secret never reaches the browser | S | `IceServersTests`. **TURN relay itself is not tested end-to-end** (see ADR 0007) |
| L-07 | Members of a community Group can hold a **group audio/video call** (up to 6 by default), see who is in it before joining, and leave and rejoin | M | [ADR 0008](adr/0008-group-calls-peer-to-peer-mesh.md); `tests/test_group_calls.py` (25); `e2e/group-calls.mjs` (4 browsers, live media on every connection) |
| L-08 | Only approved members can join; nobody can be put in a room with someone they have a block with; a full room refuses | M | refusal tests; browser test over the live socket |
| L-09 | The room stays correct under timing problems: simultaneous joins, a dropped and re-established socket, the same person on two tabs, a stale socket closing late, a crashed server | M | the stale-socket and ghost tests; the browser test drops a member's live socket mid-call and then joins a fourth person |
| L-10 | Anyone in a call can see whether the others are **muted**; someone who joins later sees it at once, and a dropped signalling socket does not lose it | S | state sent peer to peer on the data channel ([ADR 0009](adr/0009-camera-screen-and-call-notifications.md)); `e2e/calls.mjs`, `e2e/group-calls.mjs` (marker shows, clears, survives a reconnect, reaches a late joiner) |
| L-11 | A **camera can be turned on after joining with audio only**, and off again, in 1:1 and group calls, with nothing renegotiated; turning it off really releases the camera | M | always-negotiated video slot + `replaceTrack` (ADR 0009); browser tests count `negotiationneeded` events (0) and check the track ends |
| L-12 | A person can **share their screen**, also from an audio-only call; it takes the stage, replaces the camera while it lasts and the camera returns; nothing keeps capturing after a call, even one ended mid-share or mid-permission-prompt | M | `social-web/src/lib/localMedia.ts`; browser tests check every captured track is stopped after each call and that bitrate caps follow camera/screen |
| L-13 | When someone starts a group call the other members are **told** (bell, plus a Join prompt if they are online elsewhere in the app), never more than once per 10 minutes per group, to at most 1000 people, and exactly one person counts as the starter even when two join at once | M | `GroupCallStartedNotificationTests` (starter rule, cooldown, cap, blocks, unread skip); browser test: prompt, bell, no prompt on the group page, join from the prompt |
| L-14 | People can start a **group chat** in Messages: a name and up to 20 people (anyone not blocked with the person adding them); messages show who wrote them, unread counts and previews work per person, "Amy is typing" names one or several people, and everything arrives live | M | [ADR 0010](adr/0010-group-chats-and-calls-inside-them.md); `tests/test_group_chats.py` (REST), `tests/test_group_chat_live.py` (socket); `e2e/group-chats.mjs` (4 browsers) |
| L-15 | A chat stays manageable: the creator is its admin; only admins add, remove and rename; anyone can leave; the longest-standing member takes over when the last admin leaves (also when an account is deleted); an emptied chat is deleted; someone added later reads only what comes after | M | `apps/chat/services.py`; `ManagingMembersTests`, `WhatNewcomersCanReadTests`; the history rule is checked through the API as well as the screen |
| L-16 | **Blocks hide a person, they do not dissolve the chat**: you do not see the messages, typing or presence in a call of anyone you have a block with (either way), nothing of theirs is counted or previewed or pushed to you, and you cannot add them; a blocked 1:1 chat still disappears | M | `my_participations`, `visible_messages`, `live_recipients`; `BlocksInsideAGroupChatTests`, the typing and push tests |
| L-17 | Members can **call inside a group chat** (the mesh of ADR 0008, up to 6): a banner shows a call in progress, starting one notifies the other members (bell, and a Join prompt if they are elsewhere in the app) bounded and rate limited per chat, and mute / camera / screen markers work as in any call | M | `Room` (`apps/chat/rooms.py`); `ChatRoomTests`, `ChatCallStartedNotificationTests`; `e2e/group-chats.mjs` (live media between three people) |
| L-18 | Call rooms **never mix**: two chats at once, and a chat and a community group with the same number, keep separate rosters, notifications and cooldowns; a 1:1 conversation is not a room and a group chat cannot be rung as a 1:1 call, even with two people left | M | `test_a_chat_room_and_a_community_group_with_the_same_number_never_mix`, `test_the_cooldown_is_per_chat_not_shared`, `test_a_one_to_one_ring_on_a_group_chat_is_refused...` |
| L-19 | **Removing someone (or their leaving) also removes them from the running call**, on every tab, and the others close their connection to them, so a modified client cannot keep listening | M | `eject_from_call`, `removed: true`; `test_a_removed_member_is_thrown_out_of_the_running_call...`; the browser test checks the tile goes, the roster is clean and nothing is left capturing |
| L-20 | Notices about the chat (who added, removed or renamed) are written by the server only, never count as unread or as something a person sent, and a client cannot forge one | S | `write_system_message`; `test_a_client_cannot_write_a_system_notice`, the export test |

### Safety and moderation
| ID | Requirement | P | Evidence |
|---|---|---|---|
| S-01 | Users can report content; staff work a queue and resolve with dismiss / hide / delete / deactivate | M | `apps/moderation`; `tests/test_admin.py` |
| S-02 | Every staff action is written to an audit log that survives deleted content | M | `ModerationLog`; `tests/test_moderation.py` |
| S-03 | Staff can **hide** (reversible) instead of delete | M | `Post.is_hidden`; `tests/test_moderation.py` |
| S-04 | Spam is flagged automatically but only humans decide | S | `apps/moderation/spam.py` |
| S-05 | A user can block another; blocking is silent and symmetric across posts, comments, stories, chat, search, notifications, reviews | M | `apps/friends`; `tests/test_blocking.py`, `ReviewTests` |

### Privacy and lifecycle
| ID | Requirement | P | Evidence |
|---|---|---|---|
| P-01 | Invisible content is a `404`, through every endpoint (no side doors) | M | `visible_posts`; [ADR 0001](adr/0001-one-visibility-function.md); `tests/test_posts.py` |
| P-02 | Uploaded photos have EXIF/GPS removed | M | `sanitize_image`; mutation-checked test |
| P-03 | Password reset by single-use expiring link; identical response for known and unknown emails | M | `tests/test_lifecycle.py` |
| P-04 | User can export their data and delete their account (password required; refuses to orphan a community group; hands their group chats on, deleting emptied ones) | M | `tests/test_lifecycle.py`, `ManagingMembersTests` |
| P-05 | **Email never blocks or breaks the app**: with no credentials nothing is sent; a mail-server failure does not fail sign-up or reset; digests mention only unread things, at most one an hour, never from blocked senders, and every one can be unsubscribed from | M | `apps/core/mail.py`, `apps/notifications/digest.py`; `tests/test_email.py`; [ADR 0016](adr/0016-optional-email.md) |
| P-06 | A public listing, post or profile has a **link preview card** for people and programs that are not signed in; **nothing non-public ever appears** in it (friends-only, group, hidden, shared and deactivated content answer 404, identical to a missing item) | M | `apps/core/public.py`; `tests/test_public_previews.py`; [ADR 0017](adr/0017-link-previews.md) |

## 4. Non-functional requirements

Numbers are **measured**, on PostgreSQL 16 with 30,000 posts, 39,000 comments, 60,000 reactions
(`python manage.py bench_scale`; method and raw tables in [PERFORMANCE.md](PERFORMANCE.md)).

| ID | Requirement | Target | Measured | How it is kept true |
|---|---|---|---|---|
| N-01 | Hot read endpoints stay fast as data grows | p50 < 100 ms at 30k posts | feed 24 ms, explore 21, marketplace 24, suggestions 13 | Query-count tests + `bench_scale`; [ADR 0002](adr/0002-subqueries-not-join-aggregates.md) |
| N-02 | List endpoints do a **constant number of queries** regardless of page contents | no N+1 | 1-10 queries per endpoint, tested with small and large pages | `tests/test_queries.py`, `ReviewTests`, `ListingChatTests`, `ListingCostTests` (the chat list with many groups and members) |
| N-03 | Counts are exact | no join-multiplied counts | asserted with 3 reaction types x 4 comments x 2 shares | `tests/test_posts.py`, `ReactionCountTests` |
| N-04 | Abuse is bounded | writes 120/min/user, auth 30/min/IP, creating group chats and adding people 30/hour/user, 100 MB upload/post | | `apps/core/throttles.py` |
| N-05 | Bad input never causes a 500 | | price filter used to 500 on `nan`/`inf`/`1e400` (fixed, tested) | `PriceFilterTests` |
| N-06 | Failures leave no half-written state | | chat creation was non-atomic (fixed, tested) | `ChatCreationAtomicityTests` |
| N-07 | Operable: a probe says if it is ready; every request is traceable | `/api/health/` 200/503; request id on every response and log line | Verified in a real `docker compose` run: API reports healthy, web starts only after it, also with `HTTPS_ONLY=true` | `apps/core/observability.py`; `ObservabilityTests`; Docker `HEALTHCHECK` |
| N-08 | Portable | same behaviour on SQLite (dev) and PostgreSQL (prod) | full suite green on both | CI runs on PostgreSQL |
| N-09 | Safe to ship | `check --deploy` clean apart from deliberate opt-ins | HSTS subdomains/preload left to the operator | `.github/workflows/ci.yml` |

## 5. Risks and abuse cases

| # | Threat | Mitigation | Residual risk |
|---|---|---|---|
| R1 | **Fake reviews** from sock-puppet accounts | T-03: the seller must reply in a conversation; one review per pair; DB check constraints | A seller can still reply to their own second account. Next step: tie reviews to a "sold to" action ([ROADMAP](ROADMAP.md)) |
| R2 | **Private content leaks** through a forgotten endpoint | One `visible_posts()` for all reads; tests aimed at each side door | A new endpoint that skips the selector. Mitigated by review convention, not by the compiler |
| R3 | Account enumeration via login / reset | Identical reset response; dummy hash on unknown login | Response timing of reset is not equalised (documented) |
| R4 | Location leak through photo metadata | Re-encode on upload | Video metadata is not stripped |
| R5 | Spam and raid waves | Throttles, spam heuristics filing reports | Per-process throttle counters: needs a shared cache with >1 worker |
| R6 | Moderator abuse or error | Audit log, reversible hide | Staff login has no 2FA yet ([ROADMAP](ROADMAP.md)) |
| R7 | **Slow pages as data grows** | Subquery counts; benchmark; indexes | Text search is a sequential `ILIKE`: 109 ms at 30k posts, will not scale to millions. Next step: trigram/full-text index |
| R8 | Data-protection claims | Export + delete + EXIF strip | Messages you sent are deleted with your account; the other person loses them |

## 6. Out of scope (on purpose)

Holding money (wallets, escrow, payouts), calls larger than the mesh cap (needs an SFU), call recording, sharing system audio, online presence, video transcoding, a recommendation algorithm, native mobile apps.
Each has a place in the [ROADMAP](ROADMAP.md); none is needed to prove the core problem is solved.

## 7. Assumptions I made (change these if they are wrong)

1. **"Dealt with" means a two-way chat**, not a completed sale, because there is no payment flow to prove a sale.
2. Ratings are public to anyone who can see the seller's profile.
3. A seller's price rise is silent; only a drop alerts savers.
4. A blocked pair cannot see each other's reviews, in either direction.
5. One review per buyer-seller pair, regardless of how many listings they dealt over.
