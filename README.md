# Hubbly API – Django REST Framework

REST backend for a Facebook-style social network: profiles, friends, posts with media, reactions, threaded comments,
shares, saved posts, privacy, groups, marketplace listings with discussion, 24-hour stories, 1:1 and group chat, audio/video calls and notifications.
The endpoint contract is in [API.md](API.md). The matching frontend lives in the sibling project `social-web` (Next.js).

**Stack:** Python 3.10+ · Django 5.2 · DRF 3.18 · SimpleJWT (rotating + blacklisted refresh tokens) · Pillow · WhiteNoise · SQLite in dev, PostgreSQL in Docker/CI

## Setup
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env            # optional; sensible dev defaults without it
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_demo      # optional demo data (users alice, bob, carla, dev, eva / password123)
.venv/bin/python manage.py createsuperuser   # optional, for /admin/ (reports, moderation)
.venv/bin/python manage.py runserver 8000    # http://localhost:8000/api/
```

### Demo accounts
`seed_demo` creates these users. They are **for local development only** (the password is public, so never run `seed_demo` on a real deployment).

| Username | Password | Role |
|---|---|---|
| `alice` | `password123` | Regular user |
| `bob` | `password123` | Regular user |
| `carla` | `password123` | Regular user |
| `dev` | `password123` | Regular user |
| `eva` | `password123` | Regular user |
| `moderator` | `password123` | Staff: can use the admin app |
| `admin` | `password123` | Superuser: full control in the admin app and Django's `/admin/` |

Regular users log in at the web app (`http://localhost:3100` or wherever you run it) or with `POST /api/auth/login/`; the two staff accounts only at the admin app (`http://localhost:3200`). On a database that already has the demo users, `seed_demo` only adds the staff accounts it lacks. Anywhere others can reach, give `admin` its own password: `manage.py changepassword admin`.

## Tests
```bash
.venv/bin/python manage.py test      # 403 tests (SQLite by default; CI runs them on PostgreSQL)
```

## Project layout
```
config/        settings, root urls, wsgi/asgi
apps/          all Django apps live here (referenced as apps.<name>)
  core/ accounts/ friends/ posts/ communities/ marketplace/ stories/ chat/ notifications/ moderation/ reviews/
docs/          requirements analysis, architecture, ADRs, performance, roadmap
tests/         API test suite
manage.py
```
Add a new app with `mkdir apps/<name> && python manage.py startapp <name> apps/<name>`, then set `name = 'apps.<name>'` in its
`apps.py` and add `'apps.<name>'` to `INSTALLED_APPS`.

## Design notes
- **One visibility function.** `apps/posts/selectors.py::visible_posts(user)` decides what a user may see (public / friends / only me /
  group membership). Every endpoint that returns or touches a post (feed, detail, comments, reactions, shares, saves, reports,
  search, profile, group feed) is built on it, so privacy cannot be bypassed through a side door. Invisible = `404`.
- **Counts are exact** (subqueries, not join-multiplied aggregates) and list endpoints use a constant number of queries (tested).
- **Friendships** are one canonical row per pair (`user1_id < user2_id`, unique + check constraints); a request in the opposite
  direction is treated as acceptance, so duplicate/crossed requests can't exist.
- **Uploads** get random file names and are validated by extension *and* content (Pillow for images, magic bytes for video);
  limits: images 10 MB, videos 50 MB, ≤10 files per post. Files are deleted from storage when their post/story is deleted.
- **Pagination**: cursor-based for feeds/comments/messages/notifications (stable while new items arrive), page-number elsewhere.
  Media URLs in responses are relative (`/media/...`) so they work behind the Next.js proxy.
- **Calls**: 1:1 audio/video over WebRTC, signalled on the same socket ([ADR 0007](docs/adr/0007-webrtc-calls-signalled-over-the-socket.md)). Needs HTTPS (or localhost) for the camera/microphone. Config: `STUN_URLS` (default: a public STUN server), `TURN_URLS` + `TURN_SECRET` (+ `TURN_TTL`) for a relay; `docker-compose.turn.yml` runs coturn.
- **Group calls**: a call room per community Group (members only) and, since group chats, per group chat; a peer-to-peer mesh capped at `GROUP_CALL_MAX` (default 6); see [ADR 0008](docs/adr/0008-group-calls-peer-to-peer-mesh.md). Adds a table: run `manage.py migrate`.
- **Group chats** in Messages: a named chat with up to `GROUP_CHAT_MAX_MEMBERS` (default 20) people, messages that show who wrote them, "Amy is typing", an admin who adds, removes and renames (anyone can leave; the longest-standing member takes over when the admin goes), people added later read only what comes after, a block hides that person instead of dissolving the chat, and calls inside the chat with a "call started" notification. Creating chats and adding people is rate limited (`GROUP_CHAT_THROTTLE`, default 30/hour). Reasoning and limits: [ADR 0010](docs/adr/0010-group-chats-and-calls-inside-them.md). **Adds three migrations (`chat.0004` and `0005`, `notifications.0004`): run `manage.py migrate`**; until then the chat and notification endpoints fail.
- **In calls** (1:1, community group and group chat): see who is muted, turn the camera on after joining audio-only (and off again, which releases it), share your screen; none of it renegotiates the connection. When someone starts a group call the other members get a notification and a "Join" prompt, bounded and rate-limited ([ADR 0009](docs/adr/0009-camera-screen-and-call-notifications.md)). Adds a notification verb: run `manage.py migrate`.
- **Chat/notifications** are pushed over a WebSocket (`/ws/`, Django Channels; see [ADR 0006](docs/adr/0006-websockets-with-channels.md)). Sending is still REST. If the socket is down the client falls back to polling. Redis is only needed with more than one process (`REDIS_URL`).

## Configuration (env vars or `.env`)
`DEBUG`, `DJANGO_SECRET_KEY` (**required when `DEBUG=false`**; the older name `SECRET_KEY` still works), `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS` (`*` = every website, for testing), `CSRF_TRUSTED_ORIGINS`,
`DB_ENGINE=postgres` + `DB_NAME/USER/PASSWORD/HOST/PORT`, `MEDIA_ROOT`, `ACCESS_MINUTES`, `AUTH_THROTTLE`,
`REDIS_URL` (shared live-push layer and shared rate-limit counters when running more than one process), `STUN_URLS`, `TURN_URLS`, `TURN_SECRET`, `TURN_TTL` (audio/video calls), `GROUP_CALL_MAX` (people per group call), `GROUP_CALL_NOTIFY_MAX` and `GROUP_CALL_NOTIFY_COOLDOWN_SECONDS` (who is told when a call starts, and how often), `GROUP_CHAT_MAX_MEMBERS` (people in a group chat) and `GROUP_CHAT_THROTTLE` (creating group chats and adding people, per user), `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` / `EMAIL_USE_TLS` / `DEFAULT_FROM_EMAIL` / `EMAIL_ENABLED` / `EMAIL_THROTTLE` and `EMAIL_DIGEST_GRACE_MINUTES` / `EMAIL_DIGEST_MIN_GAP_MINUTES` / `EMAIL_DIGEST_WINDOW_HOURS` (email, off until credentials are set), `PUBLIC_PREVIEWS` and `PUBLIC_THROTTLE` (link previews), `FINTECH_DIRECT_ENABLED` (paying a seller directly, on with the fintech layer), `DEFAULT_CURRENCY` (what new listings are priced in), `PLATFORM_BKASH_NUMBER` / `PLATFORM_NAGAD_NUMBER` / `CREDITS_ENABLED` / `CREDITS_TOPUP_MIN` / `CREDITS_TOPUP_MAX` / `CREDITS_MAX_BALANCE` / `BOOST_PRICES` / `BOOST_MAX_AHEAD_DAYS` / `SPONSORED_COUNT` (credits and boosts, off until a platform number is set), `FRONTEND_URL` (the address inside emailed links).

## Production checklist
- `DEBUG=false`, strong `DJANGO_SECRET_KEY`, real `ALLOWED_HOSTS`, HTTPS, PostgreSQL, run `daphne config.asgi:application` (HTTP + WebSockets) with `REDIS_URL` set when you run more than one process.
- Serve `MEDIA_ROOT` from nginx or object storage (Django only serves media when `DEBUG=true`); consider re-encoding uploads / virus scanning.
- Cron: `python manage.py cleanup_stories` hourly (deletes expired stories and their files).
- Login/register are throttled per IP (`AUTH_THROTTLE`, default 30/min) using Django's cache; use a shared cache (Redis) with several workers.
- Email is optional: set `EMAIL_HOST`, `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` (see `.env.example`) to switch on verification links and digest emails, and run `python manage.py send_notification_emails` every few minutes (cron, or the compose `mailer` service). Until then nothing is sent and nothing asks for it ([ADR 0016](docs/adr/0016-optional-email.md)). Adds migrations (`accounts.0002`, `notifications.0007`): run `manage.py migrate`; existing accounts are marked verified so nobody is locked out.
- **Link previews** ([ADR 0017](docs/adr/0017-link-previews.md)): shared listing, post and profile links show a title, price and picture in chat apps and search results, from three public endpoints under `/api/public/` (`PUBLIC_PREVIEWS=false` switches them off). Visitors can also browse without an account: `GET /api/public/listings/` and `/api/public/tasks/` (`?q=&city=&category=&cursor=`), and `/api/public/sitemap/` lists ids for search engines, and the cities that have something in them. A public task never says who posted it.
- **Paying a seller directly** ([ADR 0020](docs/adr/0020-fintech-layer-orchestration-not-custody.md), replaces the separate PayMatch service of ADR 0018): the buyer pays the seller's own bKash or Nagad number, quotes the transaction id and the number they paid from, the seller pastes the payment SMS, and the listing is marked sold to that buyer with the evidence shown (a payment record, or the seller's word, labelled). The SMS parser and matcher are ported from PayMatch with its frozen evaluation (`manage.py evaluate_matcher`); message times are read as Asia/Dhaka. The parser templates are illustrative until real messages are collected. On with `FINTECH_ENABLED` (`FINTECH_DIRECT_ENABLED=false` turns just this off). Hubbly never holds money. `apps/payments` and the `PAY_*` settings are gone; its old tables (`payments_*`) are left in place and unused.
- **Credits and boosts** ([ADR 0019](docs/adr/0019-credits-and-boosts.md)): prepaid, non-withdrawable service credit (1 = 1 taka) that sellers spend to feature a listing in a labelled "Sponsored" strip. People top up by paying the platform's own bKash/Nagad number (set `PLATFORM_BKASH_NUMBER`; needs the fintech layer on), verified by the same direct-payment engine as a sale; a staff member pastes the platform number's payment SMS in Admin > Credits (or confirms by hand, labelled). The ledger is append-only and idempotent; `python manage.py check_credits` proves every balance equals the sum of its entries (run it from cron). Adds migrations (`credits.0001`, `notifications.0009`): run `manage.py migrate`. Not included: withdrawals, transfers, paying sellers with credit.
- **Shop contact**: `shop_phone` (a Bangladeshi mobile number) and `shop_address` on the profile, optional and shown to signed-in people only. Adds migration `accounts.0008`.
- **Verified seller mark** (`apps/accounts/seller_check.py`): `GET/POST /api/users/me/seller-check/` (shop name + photo); staff decide at `/api/admin/seller-checks/`. The photo is staff-only and deleted at the decision, and a changed name loses the mark. Until then the photo sits in the media storage like any upload, so use `S3_SIGNED_URLS=true` or a bucket that is not listable. Adds migrations `accounts.0007` and `notifications.0021`.
- **Gateway top-ups and refunds** ([ADR 0021](docs/adr/0021-payment-gateway-for-credits.md)): credit can also be bought at a payment gateway (SSLCommerz first; a practice gateway in practice mode). The gateway pays Hubbly's own merchant account, only for Hubbly's own service; it never funds a wallet. A payment counts only when the gateway confirms it server to server for the exact amount; risky or mismatched ones wait for staff. Staff can refund an unspent gateway top-up in full. Set `SSLCOMMERZ_STORE_ID`, `SSLCOMMERZ_STORE_PASSWD`, `API_PUBLIC_URL`. Adds migration `credits.0003`: run `manage.py migrate`. **Built against the documentation and replayed answers only; run one real sandbox payment and refund before real money.**
- **Seller money page** (ADR 0020, step 5): `GET /api/fintech/direct/seller/summary/` feeds the Money section of "My sales": paid totals per currency (all time and last 30 days), orders waiting for payment (buyers who gave a TrxID first), recent paid sales with their evidence label, and payment messages that paid no order. Real direct orders only: practice money never appears. No migration.
- **Refunds and reversals in the broker model**: Hubbly never holds money, so it never pays anyone back. A seller records that they refunded a direct sale (`POST /api/fintech/direct/orders/<id>/refund/`, the seller's word, labelled): the listing goes back on sale, the buyer is no longer its "verified purchase" and is told. Buyers have `GET /api/fintech/direct/purchases/` (the web "My purchases" page). Staff can record a reversed credit top-up (`POST /api/credits/admin/topups/<id>/reverse/`). Adds migrations `fintech.0004` and `notifications.0011`: run `manage.py migrate`. SQLite now uses `IMMEDIATE` transactions so concurrent requests wait instead of failing with "database is locked".
- **SMS hook** ([ADR 0022](docs/adr/0022-sms-hook-for-automatic-capture.md)): a seller makes a key (Money section of My sales) and an Android SMS-forwarder app POSTs each payment message to `/api/fintech/direct/sms-hook/` with header `X-Hubbly-Key`, so nobody pastes. Only a message whose sender is in `FINTECH_SMS_SENDERS` can settle an order by itself; any other is saved for the seller's own "I received it" (so a fake text from an ordinary number cannot sell a listing). Codes and promotions are ignored. Set `API_PUBLIC_URL`. Adds migration `fintech.0005`: run `manage.py migrate`. Not yet tried with a real phone.
- **Near me and the handover code** ([ADR 0023](docs/adr/0023-places-and-handover-code.md)): people and listings have a chosen city (the marketplace offers "Near me"), and every order has a six-digit code the buyer reads out at a hand-over; the seller types it in to close the sale, so a cash deal with no bKash/Nagad number is verified too (evidence `HANDOVER_CODE`, counted as a verified sale).
- **Local jobs** (`apps/marketplace/jobs.py`): `/api/marketplace/jobs/` holds short job adverts (pay in the poster's words, full or part time, city). People answer in a chat; Hubbly takes no part in the hiring. A job shows for 30 days, at most 10 per person, and only its poster or staff can take it down. Public at `/api/public/jobs/`, without who posted it.
- **Local tasks** ([ADR 0024](docs/adr/0024-local-tasks.md)): post a short job in your city (budget, area, hours); people there who marked themselves available are told, helpers send offers, you choose one, and the job closes with your handover code (or the helper's payment message). A done job counts on the helper's verified record and lets you review them. People can also be found by city.
- **Social and money together**: a payment confirmation or a recorded refund appears as a notice in the 1:1 chat the buyer and seller already have (never opens a chat, never crosses a block); a seller's profile shows "verified sales" (completed sales proved by a payment message, to distinct buyers; a sale confirmed only by the seller's word or later refunded does not count); direct orders nobody has claimed to pay get one reminder to the buyer after `FINTECH_DIRECT_REMIND_HOURS` (default 24) and are closed after `FINTECH_DIRECT_EXPIRE_DAYS` (default 3) by `manage.py release_due_orders` (run it from cron); an order with a claim is never auto-closed. The platform's own phone can forward its payment SMS too (Admin > Credits). Adds migrations `notifications.0012`, `fintech.0007`, `notifications.0014`: run `manage.py migrate`.
- **Pay from chat and order problems**: the listing card inside a chat has a Pay button for the buyer (never for the seller) that opens the listing at its payment box. Either person on a direct order can report a problem (`POST /api/fintech/direct/orders/<id>/report/`: item not received or not as described, refund not received, payment not received, other); the other person is told, and staff see it under Admin > Order problems with the order's evidence and how many reports the other person has had, then record what they found (the reporter is told); from the report they can message either person or start a group chat with both. Hubbly holds no money, so a report never changes the order. Adds migrations `fintech.0006` and `notifications.0013`: run `manage.py migrate`.
- **First-time seller setup**: "My sales" shows a short "Get paid on Hubbly" checklist until the seller has saved the number buyers pay and listed something (`setup` in `GET /api/fintech/direct/seller/summary/`), with the number form inline and a readable message for a bad number; connecting a phone is an optional third step. No migration.
- **Sales export**: `GET /api/fintech/direct/seller/sales.csv` downloads the seller's own paid and refunded direct sales (order, dates, buyer, amount, status, evidence, TrxID) as a CSV; cells that start with `=`, `+`, `-` or `@` are neutralised so a spreadsheet never runs them. Button "Download all (CSV)" on My sales.
- **Fintech layer** ([ADR 0020](docs/adr/0020-fintech-layer-orchestration-not-custody.md), steps 1-2 of 6): a wallet ledger, provider interface, escrow orders, disputes and deadlines in `apps/fintech` (practice money never affects real listings or reviews). Hubbly orchestrates and records; providers hold the money. Practice mode (play money) by default, off until `FINTECH_ENABLED=true`. `python manage.py check_fintech` proves the books are consistent; run `release_due_orders` from cron. Adds migrations `fintech.0001`, `fintech.0002` and a `notifications` one: run `manage.py migrate`.
- Not included: full-text search engine, video transcoding, holding money (wallets, escrow, payouts).

## Safety, moderation and account lifecycle
- **Staff admin API** (`/api/admin/*`, `is_staff` only): stats, users (deactivate/activate; add staff - superuser only), posts, comments,
  **report queue** (dismiss / hide / delete / deactivate author), groups, tasks, jobs, reviews, stories, orders (read-only, never the delivery address), and an **audit log** of every staff action. Superusers can also delete an account. Used by `../social-admin`, the only app staff can sign in to: `POST /api/auth/login/` refuses a staff account unless the request says it comes from there, and nobody on Hubbly can find, open or write to one.
- **Moderator hide** is a flag (`Post.is_hidden`): the post stays visible to its author only; works for group posts; reversible.
- **New from sellers you follow**: a new listing tells the seller's followers (`new_listing`), once until they open it, and never twice when a saved search already told them. Adds `notifications.0020`.
- **Reports** (`apps/posts/reports.py`): people can report posts, listings, comments, other people and chat messages. Staff see a copy of what was reported, taken at that moment, and for a message only that message and its photo, never the chat. Adds `posts.0004` and `0005`.
- **Automatic spam filter** (`apps/moderation/spam.py`): duplicate floods, link dumps, new-account link bursts → files a report with `reporter = null`.
- **Blocking** (`apps/friends`): symmetric and silent; hides posts, comments, stories, profiles, search results, chat and notifications both ways.
- **Photos in chat**: a message can carry one photo, checked and stripped of location data like every other upload; deleting the message deletes the file. The file address is random but not signed, like all media here: anyone who has the link can open it. Adds `chat.0007`.
- **Deleting an account** (`apps/accounts/closing.py`): everything goes, except the money records the other person needs (orders, payment records, credit entries), which move to an anonymous "Deleted user".
- **Privacy**: photos are re-encoded on upload (EXIF/GPS removed); private chat messages are not in the Django admin.
- **Abuse limits**: writes 120/min per user, auth endpoints 30/min per IP (`WRITE_THROTTLE`, `AUTH_THROTTLE`), 100 MB total uploads per post.
- **Account lifecycle**: password reset by emailed single-use link (always answers 204 - no account enumeration; revokes sessions),
  `GET /users/me/export/` (JSON data download), `DELETE /users/me/` (password required; removes content and files; refuses to orphan a group).
- **Trust between strangers**: seller reviews gated on a real two-way conversation, listing-aware chat ("Is this still available?" shows the item),
  and alerts to people who saved a listing when it sells or drops in price. Reasoning: [ADR 0004](docs/adr/0004-verified-interaction-reviews.md).
- **Stock**: a listing has a `quantity` (how many are left; 0 exactly when it is sold). Each settled direct payment takes the number that was ordered and the last one marks the listing sold; a refund puts back what that order took; a listing the seller closed by hand is never reopened by a refund. An order can be for several (`POST /fintech/direct/listings/{post_id}/pay/` `{quantity}`, `amount` is for all of them), a buyer has one open order per listing and can buy again once it is paid, and an open order for more than is left is closed when someone else's payment takes the stock. Adds `marketplace.0008`, `fintech.0013` and `fintech.0015`.
- **Delivery address**: the buyer of a listing can put a name, phone and address on their order (`POST /fintech/direct/orders/{id}/address/` `{name, phone, address}`, all blank removes it) until the seller marks it sent. Only the order's buyer and seller see it (`delivery`), never staff reports, receipts, chat or notifications (`GET /fintech/direct/address/` gives a buyer their own last one, to fill the form), and it is hidden once the order is cancelled or refunded. Adds `fintech.0014`.
- **Offers and sold-to** ([ADR 0015](docs/adr/0015-offers-sold-to-and-seller-stats.md)): a buyer makes, changes or withdraws an offer, the seller accepts or declines, and marking a listing sold can name the buyer, who then gets a "verified purchase" review badge. Sellers get their own numbers (views, saves, messages, offers) at `GET /marketplace/stats/` and the web page `/marketplace/stats`. Adds migrations (`marketplace.0002`, `notifications.0006`): run `manage.py migrate`.
- **Operability**: `GET /api/health/` (database readiness, wired into the Docker `HEALTHCHECK`), a request id on every response and log line, one structured access-log line per request.
- Upgrade ideas and the code location for each are in [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Docker
`docker-compose.yml` (in the parent folder of the two projects) starts PostgreSQL + Redis + this API (daphne, HTTP and WebSockets) + the web app. `requirements-prod.txt` adds gunicorn; the PostgreSQL driver and S3 storage are in `requirements.txt`, because hosts such as Vercel install only that file. `vercel.json` runs the API in Singapore (`sin1`), next to the database: from Vercel's default region in the US every query crosses the ocean and a page takes seconds. Move the two together.
CI (`.github/workflows/ci.yml`) runs `check`, a missing-migrations guard, and the tests against PostgreSQL 16.

## Engineering notes (read these first)
| | |
|---|---|
| [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) | Problem, stakeholders, functional and non-functional requirements with IDs, risks and abuse cases, assumptions, traceability to code and tests |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How the pieces fit |
| [docs/adr/](docs/adr) | Twenty decision records (one visibility function, subqueries over join aggregates, canonical friendships, verified-interaction reviews, listing-is-a-post, WebSockets with Channels, WebRTC calls, mesh group calls, camera/screen switching and call-started notifications, group chats and the call rooms inside them, object storage and file kinds, reels, follow and seller identity, friend lists in SQL, offers / sold-to / seller stats, optional email, link previews, payments through a separate service, credits and boosts, the fintech layer) |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Measured at 30k posts on PostgreSQL: a profiled bug that made explore 11x faster, and what is still slow |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Where to add features and the real-world problem each solves |

```bash
DB_ENGINE=postgres DB_NAME=hubbly_bench python manage.py migrate && DB_ENGINE=postgres DB_NAME=hubbly_bench python manage.py bench_scale
```
`bench_scale` refuses any database whose name does not contain `bench` or `scratch`.

![Group chat](docs/screenshots/group-chat-thread.png) ![New group](docs/screenshots/group-chat-new.png) ![Group info](docs/screenshots/group-chat-info.png) ![Call started in a chat](docs/screenshots/group-chat-invite.png) ![Call in a group chat](docs/screenshots/group-chat-call.png) ![Group call](docs/screenshots/group-call-4-people.png) ![Group call with a shared screen](docs/screenshots/group-call-screen-share.png) ![Call started prompt](docs/screenshots/group-call-invite.png) ![Video call](docs/screenshots/call-video.png) ![Audio call](docs/screenshots/call-audio.png) ![Screen share](docs/screenshots/call-screen-share.png) ![Typing indicator](docs/screenshots/chat-typing.png) ![Chat about a listing](docs/screenshots/trust-chat-listing.png) ![Seller reviews](docs/screenshots/trust-reviews.png)

## Admin panel (`/admin/`)
Log in with a superuser (`manage.py createsuperuser`). Users (search, filter, deactivate), posts (with media preview, counts, "hide" action),
comments, **reports queue** (resolve / hide / delete the reported post), groups (members inline), marketplace listings, stories, friendships and
notifications. Private chat messages are deliberately **not** exposed in the admin.
