# Architecture

```
Browser ──► Next.js 16 (web)  ──/api/*, /media/* proxy──►  Django REST API  ──► PostgreSQL (SQLite in dev)
            App Router, React 19                           JWT auth, DRF            └─► file storage: local disk, or an S3-compatible
                                                                                        bucket + CDN (one setting, ADR 0011)
            client-side data + token refresh               11 apps under apps/
```

The browser only ever talks to the Next.js origin. Next proxies `/api` and `/media` to Django (`next.config.mjs` rewrites), so
there is no CORS to configure and uploaded files load from the same origin.

## Backend (`social-api`) – one app per domain

| App | Responsibility |
|---|---|
| `accounts` | users, profiles, JWT login (rotating, blacklisted refresh tokens), password reset, data export, account deletion, blocking endpoints |
| `friends` | friend requests, friendships (one canonical row per pair), mutual friends, suggestions, **blocks**, one-way **follow** ([ADR 0013](adr/0013-follow-and-seller-identity.md)) |
| `posts` | posts, media, reactions, threaded comments, shares, saves, reports, **`visible_posts()`**, **reels** (a post of kind `reel`, [ADR 0012](adr/0012-reels.md)) |
| `communities` | groups (public/private), roles, join requests |
| `marketplace` | listings (a listing *is* a post, so reactions/comments/shares work unchanged) |
| `stories` | 24-hour stories + seen state |
| `chat` | 1:1 conversations and group chats (roles, history rule, system notices), unread counts; a message can reference a listing; WebSocket call signalling and call rooms ([ADR 0010](adr/0010-group-chats-and-calls-inside-them.md)) |
| `reviews` | seller ratings, allowed only after a two-way conversation |
| `notifications` | per-user notifications |
| `moderation` | staff-only admin API, audit log, automatic spam filter |
| `core` | shared pagination, upload validation/sanitising (four file kinds: image, video, audio, document), video length reading, throttles, search, health + request-id/access-log middleware, management commands (`seed_demo`, `bench_scale`) |

### Decisions worth knowing

1. **One visibility function** (`apps/posts/selectors.py::visible_posts`). Every endpoint that returns or touches a post is built on it:
   public / friends / only-me, private-group membership, moderator-hidden posts, and blocked users. Anything not visible is a `404`, so
   privacy cannot be bypassed through a side door (comments, reactions, shares, saves, reports, search…). Tests target exactly these doors.
2. **A listing is a post.** `Post.kind = 'listing'` plus a one-to-one `Listing`. The product discussion, reactions, sharing, saving,
   notifications and moderation are therefore the same code as for ordinary posts.
3. **Exact counts, constant queries.** Counts use correlated subqueries (joins multiply rows, and an aggregate join makes the database
   aggregate every post before `LIMIT`: measured 230 ms vs 21 ms on `/explore`, see [ADR 0002](adr/0002-subqueries-not-join-aggregates.md)).
   Tests assert list endpoints run the same number of queries for 2 items as for 10.
4. **Cursor pagination** for feeds, comments, messages and notifications (stable while new items arrive); page numbers for admin tables.
5. **Moderation without destruction.** Staff can *hide* (flag `is_hidden`, visible to the author only), dismiss, delete, or deactivate;
   every action is written to an audit log that survives deleted content. The spam filter only *reports*; humans decide.
6. **Privacy by default.** Photos are re-encoded on upload (EXIF/GPS stripped); private chat messages are not in the Django admin;
   password-reset returns an identical response whether or not the email exists (response timing is not equalised); login runs a dummy hash check for unknown users (no timing oracle);
   blocking is silent and symmetric.
7. **Safe lifecycle.** Account deletion needs the password, removes content and files, and refuses to orphan a group; export gives the
   user a JSON copy of their data.
8. **Uploads are validated by content**, not just extension (Pillow for images, signatures for video, audio and documents), with per-file and per-request caps. Each endpoint opts in to the kinds it accepts, so supporting mp3 or PDF in the platform opens nothing by itself.
9. **Files live behind one storage setting.** Every upload is a `FileField` on the default storage; `STORAGE_BACKEND=s3` (plus `S3_*` variables) moves them to S3, R2, MinIO or Spaces, optionally behind a CDN, with no code change ([ADR 0011](adr/0011-object-storage-and-file-kinds.md)). Django serves `/media/` only for the local backend.
10. **A reel is a post** (`kind='reel'`): one public video of at most 60 s, length read from the file header without ffmpeg; everything else is the ordinary post code ([ADR 0012](adr/0012-reels.md)).
11. **Protections fail open, and are shared when scaled.** Rate limits and the failed-login lock use the default cache: per-process memory for one worker, Redis (`REDIS_URL`) shared by all workers. A Redis outage is logged and skipped rather than turned into errors for every write and sign-in. An open WebSocket re-checks that its account is still active about once a minute.
12. **Follow is one small table and a subquery; a seller is a profile with listings.** Followed people's posts reach your feed through `visible_posts` (so privacy is unchanged) and neither the follow list nor the friend list is ever loaded into Python ([ADR 0014](adr/0014-friend-lists-in-sql.md)); the profile shows `seller` counts and a Shop tab, with no second account type ([ADR 0013](adr/0013-follow-and-seller-identity.md)).
13. **Offers and "sold to" turn chat haggling into a record.** A buyer's offer, the seller's answer and the buyer the seller names when marking a listing sold are small tables and one nullable column; a named buyer can leave a "verified purchase" review, and the seller sees their own numbers in one constant-query endpoint ([ADR 0015](adr/0015-offers-sold-to-and-seller-stats.md)).
14. **Email is optional and never in the request path's way.** One sender that does nothing without credentials and never raises; verification by signed link; unread-since digests sent by a scheduled command, not inside requests ([ADR 0016](adr/0016-optional-email.md)).
15. **Shared links get cards from three public endpoints and server-rendered page heads.** Only public, personal, visible content, uniform 404 for the rest, throttled and switchable ([ADR 0017](adr/0017-link-previews.md)).
16. **Money is somebody else's job.** Hubbly orchestrates and records; providers hold the money. The buyer pays the seller's own bKash/Nagad number and the seller's payment SMS (parsed and matched inside `apps/fintech/direct`) is the proof; Hubbly keeps the evidence and a mirror ledger, never custody ([ADR 0020](adr/0020-fintech-layer-orchestration-not-custody.md), which supersedes [ADR 0018](adr/0018-payments-through-a-separate-service.md)).
17. **One modular monolith, no side services.** Money handling is a module of the Hubbly API (`apps/fintech`, `apps/credits`), not a second service: same login, one deployment, its own tables and one service layer as the only door, so it can be split out later if a licence ever demands it. The separate PayMatch project was retired once its parser and matcher were ported in (archived outside the repo).

## Frontend (`social-web`)

- App Router, all data pages are client components (`useParams` / `useSearchParams` inside `<Suspense>`). The one exception is the `<head>`: small server layouts next to the listing, post and profile pages fill the link-preview tags from the public API (`src/lib/serverMeta.ts`, [ADR 0017](adr/0017-link-previews.md)).
- `src/lib/api.ts`: one `api()` helper – Bearer token, **one shared in-flight token refresh** on 401 then a single retry, DRF error
  flattening, cursor URLs normalised so they work through the proxy.
- `src/components`: PostCard (reactions, share, save, report, media grid), Comments (threaded), Composer, StoriesBar/Viewer, InfiniteList.
- `../social-admin`: the separate admin app, on the same `/api/admin/*` endpoints.
- `src/app/(main)/admin`: staff-only area (guarded in the layout; non-staff never trigger an admin request).
- Plain CSS with variables; light/dark via `prefers-color-scheme`; responsive down to phone width.

## Testing

- **322 backend tests** (`python manage.py test`, green on SQLite and PostgreSQL 16): auth, friends races, privacy across every endpoint,
  blocking, groups, marketplace, stories, chat permissions, moderation, spam heuristics, upload sanitising, rate limits, password reset,
  export/deletion, query counts, Django admin pages, **hardening** (bad input, atomic chat creation, health, request ids),
  **marketplace trust** (reviews, listing chat, saved-listing alerts), **live updates** (WebSocket pushes, typing), **calls** (1:1 and group
  signalling, call notifications) and **group chats** (roles, what newcomers can read, blocks inside a group, call rooms that belong to a chat,
  removal from a running call). Guards for the important rules were checked by mutation: revert the fix, watch the test fail.
- **Browser end-to-end** (`social-web/e2e/admin-and-safety.mjs`, drives headless Chrome over CDP with no extra dependencies):
  37 checks covering login, blocking, the admin report queue, user (de)activation with immediate session kill, password reset
  through the real UI, and account deletion. `social-web/e2e/marketplace-trust.mjs`: 19 checks for message-seller, the listing card in chat,
  review gating and posting, and saved-listing alerts. `realtime-chat-and-admin-groups.mjs` (25 checks) covers live delivery and typing over the
  socket; `calls.mjs` (54), `group-calls.mjs` (70) and `group-chats.mjs` (78) start two to four real Chrome instances with fake media and check
  that real audio and video flow between them (see the web README for how to run them).
- **CI**: GitHub Actions for both projects (API tests on PostgreSQL; web type-check + production build).

## Deployment

`docker-compose.yml` (parent folder) runs PostgreSQL + Redis + the API (daphne: HTTP and WebSockets, WhiteNoise for admin assets) + the web app; the API container has a `HEALTHCHECK` on `/api/health/` and the web container waits for it. Production checklist: set
`SECRET_KEY`, `DEBUG=false`, `HTTPS_ONLY=true` behind a TLS proxy, real `ALLOWED_HOSTS`/`FRONTEND_URL`, SMTP settings, and move media to
object storage (`STORAGE_BACKEND=s3`, see ADR 0011) or nginx.
