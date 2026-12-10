# Where to add features (and why each one matters)

Each item names **the real-world problem it solves** and **exactly where in the code it goes**. Ordered roughly by value for effort.

## Trust & safety
| Feature | Problem it solves | Where |
|---|---|---|
| **Two-factor auth for staff** (TOTP) | A stolen moderator password = access to everyone's content | `apps/accounts` (add `django-otp` / `pyotp`, a `TOTPDevice` model, a second login step in `LoginView`); enforce for `is_staff` in `apps/moderation/views.py::StaffOnly` |
| ~~Email verification~~ **built** ([ADR 0016](adr/0016-optional-email.md)): signed link, banner, required to create a listing, all inert until `EMAIL_HOST` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` are set. **Next:** require it for other risky actions if spam shows up, bounce handling | `apps/accounts/emailtokens.py`, `apps/core/mail.py` |
| **Report comments, users and messages** | Harassment happens in comments and DMs, not only posts | Generalise `apps/posts/models.py::Report` with a `GenericForeignKey` (or add nullable `comment`/`user` FKs); extend `apps/moderation` serializers and the reports page |
| **Strikes, appeals, temporary suspensions** | Permanent bans are blunt; moderators need graduated responses | `apps/moderation`: `Strike` and `Appeal` models, `suspended_until` on `User`, checked in `accounts` login and `JWTAuthentication` |
| **Image moderation** | Illegal / explicit uploads | Hook after `sanitize_image` in `apps/core/uploads.py` → call a moderation API, auto-hide via `Post.is_hidden` and file a system `Report` (see `apps/moderation/spam.py::check_post`) |
| **Shadow-ban / slow mode for new accounts** | Raid and spam waves | `apps/core/throttles.py`: scope rates by account age |
| **Message requests** | Unsolicited DMs from strangers | `apps/chat`: `Conversation.accepted`; strangers' first message lands in a "requests" tab |

## Marketplace (the problem-solving centre of the app)
| Feature | Problem it solves | Where |
|---|---|---|
| ~~Seller reviews and ratings~~ **built** (`apps/reviews`, [ADR 0004](adr/0004-verified-interaction-reviews.md)), now with **verified purchases** (the seller names the buyer, [ADR 0015](adr/0015-offers-sold-to-and-seller-stats.md)) | Scams and no way to judge a stranger | **Next:** the buyer confirms the purchase too, or payment proves it (see Payments) |
| ~~Make an offer~~ **built** ([ADR 0015](adr/0015-offers-sold-to-and-seller-stats.md)): offer, change, accept, decline, withdraw. **Next:** counter-offers, offers that expire | `apps/marketplace/offers.py` |
| ~~Seller stats~~ **built**: views, saves, messages, offers per listing (`GET /marketplace/stats/`, web `/marketplace/stats`). **Next:** a time series (views per day), conversion | `SellerStatsView` |
| ~~Alerts for saved *listings* (sold / price drop)~~ **built**. **Saved searches + alerts** | Buyers miss new items | `SavedSearch(user, filters)` + a Celery job after listing creation to notify matches |
| **Local-first search (geo)** | "Near me" matters for physical goods | Add `latitude/longitude` to `Listing`, PostGIS `DWithin` in `ListingListCreateView` |
| ~~Payments~~ **built, rail 1** ([ADR 0020](adr/0020-fintech-layer-orchestration-not-custody.md)): pay the seller's own bKash/Nagad, the seller's payment SMS verifies it (parser/matcher ported from PayMatch into `apps/fintech/direct`), the listing is marked sold to the buyer with the evidence shown. **Credits and boosts built** ([ADR 0019](adr/0019-credits-and-boosts.md)): top up by paying the platform's own number, spend on a labelled Sponsored strip. **Gateway top-ups and refunds built** ([ADR 0021](adr/0021-payment-gateway-for-credits.md)): SSLCommerz adapter + practice gateway, not yet run against the real sandbox. **Next:** one real sandbox run, an SMS forwarder so staff stop pasting messages, more things to spend credit on. **Near me + handover code built** ([ADR 0023](adr/0023-places-and-handover-code.md)); **Local tasks built** ([ADR 0024](adr/0024-local-tasks.md)); **next:** distance instead of city, task photos and categories, reword order-report reasons for jobs, a rating prompt after a job. **Escrow / wallets / payouts** only through a licensed partner | `apps/fintech`, `apps/credits` |

## Community
| Feature | Where |
|---|---|
| **Events with RSVP in groups** (neighbourhood meet-ups) | `apps/communities`: `Event`, `RSVP`; `/groups/[id]` tab |
| **Pinned posts and group rules** | `Post.is_pinned` + `Group.rules`; ordering in `group_posts` |
| **Polls** | `Poll`/`PollOption`/`Vote` linked to `Post` |
| **Hashtags and trending** | `Hashtag` M2M on `Post`, parsed in `PostViewSet.create`; trending query in `apps/core/views.py` |

## Platform quality
| Feature | Where |
|---|---|
| **Bigger group calls and recording** | group calls are a capped mesh today ([ADR 0008](adr/0008-group-calls-peer-to-peer-mesh.md), with screen sharing, camera switching and call-started notifications in [ADR 0009](adr/0009-camera-screen-and-call-notifications.md)); beyond ~6 people use an SFU (LiveKit or mediasoup) and keep the signalling and roster on the socket. Recording needs the SFU too |
| **Group call polish**: choose who is on the stage, share system or tab audio, a raised-hand signal, per-person volume | `social-web/src/lib/groupcalls.tsx`, `GroupCallOverlay.tsx`; state already travels peer to peer on the `ctl` channel (`src/lib/webrtc.ts`) |
| **Group chat polish**: promote and demote admins, "only admins can post", per-member mute, an invite link, editing and deleting messages, read receipts per person; asking before someone is added (the way to close the "added without being asked" gap) | `apps/chat/services.py` (a role is one column on `Participant`; add and remove already go through one place), `social-web/src/components/GroupInfoModal.tsx`; see [ADR 0010](adr/0010-group-chats-and-calls-inside-them.md) |
| **Incoming-call ringtone and browser notification**, call duration/history in the chat | `social-web/src/lib/calls.tsx`; Notification API + a user-gesture-unlocked audio element |
| **Online presence** ("active now") | extra frame types on the existing socket (`apps/chat/consumers.py`, `social-web/src/lib/live.ts`); see [ADR 0006](adr/0006-websockets-with-channels.md) |
| **Background jobs** (Celery/RQ): thumbnails, video transcoding, spam scoring, `cleanup_stories` on a schedule | new `apps/core/tasks.py`; call from `save_media` / `check_post` |
| ~~Object storage + CDN~~ **configurable** (`STORAGE_BACKEND=s3`, [ADR 0011](adr/0011-object-storage-and-file-kinds.md)). **Next:** direct-to-bucket uploads with pre-signed URLs, a copy command, and verifying against a real bucket | `config/storage.py`, `apps/core/uploads.py` |
| **Voice notes, music and document attachments** (mp3, pdf, docx...) | the validators and size caps exist (`classify_upload(f, allow={'audio','document'})`); add the model field and endpoint, serve documents with `Content-Disposition: attachment` ([ADR 0011](adr/0011-object-storage-and-file-kinds.md)) |
| ~~Short video (reels), step A~~ **built** ([ADR 0012](adr/0012-reels.md)). **Step B:** background transcoding to H.264 plus a poster image (ffmpeg + a job queue), HLS/CDN delivery, video moderation, engagement ranking | `apps/posts/reels.py`, `apps/core/mediainfo.py`, `social-web/src/app/(main)/reels` |
| ~~Follow and a seller identity~~ **built** ([ADR 0013](adr/0013-follow-and-seller-identity.md)): one-way follow, followers in the feed and the reels "Following" tab, a Seller chip and Shop tab on the profile |
| **Pages** (business identity that posts as itself) — **deliberately not built**: follow + seller profile cover marketing and sales with no second account type. Revisit if businesses ask for team accounts or brand names | would be an identity that authors through the same `Post` and `Follow` code; verification first, to stop impersonation |
| ~~Link previews~~ **built** ([ADR 0017](adr/0017-link-previews.md)): shared listing, post and profile links show a card; signed-out visitors return to the page after login. **Next:** structured data, a sitemap, generated card images, server-rendered public pages | `apps/core/public.py`, `social-web/src/lib/serverMeta.ts` |
| ~~Email notifications for messages and alerts~~ **built** as digests ([ADR 0016](adr/0016-optional-email.md)). **Next:** per-kind preferences, HTML emails, a real mail provider with bounce handling | `apps/notifications/digest.py` |
| **Next for sales** (easy, high value): saved searches with alerts, then payments (a separate service, see below) | `SavedSearch` + the notification fan-out already used for saved listings |
| **Full-text search** (measured: 109 ms at 30k posts, sequential scan; see [PERFORMANCE](PERFORMANCE.md)) | PostgreSQL `pg_trgm` GIN / `SearchVector` in `apps/core/views.py::SearchView`, `icontains` kept as the SQLite fallback |
| **Feed ranking** (engagement + recency instead of pure recency) | `apps/posts/selectors.py::feed_posts`; keep the cursor stable by ranking in a materialised score column |
| **OpenAPI docs** (`drf-spectacular`) and a typed client for the frontend | `config/urls.py`, generate types into `social-web/src/lib` |
| ~~Health check, request IDs, access log~~ **built** (`apps/core/observability.py`). **Next:** Sentry, metrics (Prometheus), slow-query log | `config/settings.py` LOGGING |
| **Tokens in httpOnly cookies** (BFF) | Next route handlers set cookies; remove `localStorage` from `src/lib/api.ts` |
| **Internationalisation + accessibility audit** | `next-intl`; run axe in the e2e script |
| **PWA / mobile app** | Same API; React Native can reuse `docs`/API contract |

## Not yet built from the requirements analysis
- Admin-panel screens for reviews in the Next.js admin (today: Django admin `/admin/reviews/review/`; the staff API has no review endpoints and review deletions are not in the audit log).
- Review report/appeal flow: a seller cannot dispute an unfair review except by reporting the reviewer.
- Idempotency keys for chat sends (a flaky mobile network can double-send a message).

## Known limitations (honest list)
- Throttle counters and the failed-login lock are shared across workers when `REDIS_URL` is set (otherwise per-process memory). They fail open: if Redis is unreachable the API keeps serving and the limits are not enforced until it returns (logged as a warning).
- A deactivated account's open WebSocket is closed at its next keep-alive after a one-minute recheck, not instantly (REST refuses it at once).
- Friends are SQL subqueries (`friend_q`, [ADR 0014](adr/0014-friend-lists-in-sql.md)); "people you may know" ranks the best 500 candidates, not everyone. Beyond very large friend graphs a denormalised table or graph store is the next step.
- Chat is pushed over a WebSocket ([ADR 0006](adr/0006-websockets-with-channels.md)) with polling as fallback; it has typing indicators, 1:1 audio/video calls ([ADR 0007](adr/0007-webrtc-calls-signalled-over-the-socket.md)) and group chats with calls inside them ([ADR 0010](adr/0010-group-chats-and-calls-inside-them.md)), but is text-only with no attachments.
- Someone can be put in a group chat without being asked (rate limited, notified, and one click to leave); there is no consent flow. A chat holds 20 people but a call only 6.
- Media is served by Django in the compose setup (`STORAGE_BACKEND=local`) – set `STORAGE_BACKEND=s3` or put nginx in front for real traffic. The S3 path is configuration-tested but not yet exercised against a real bucket.
- Reel length is read from the file header, not by decoding it; there is no transcoding or thumbnail yet.
- SQLite is the dev default; the CI and compose files run on PostgreSQL.
- Deleting an account also deletes the messages it *sent* (the other person loses them).
- Demo seed accounts all use `password123` – development data only.
