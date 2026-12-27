# Hubbly API contract (Django REST Framework)

Base URL: `http://localhost:8000/api/`. The Next.js app proxies `/api/*` and `/media/*` to it (Next `rewrites`), so the browser only talks to the Next origin.
All endpoints need `Authorization: Bearer <access>` except register/login/refresh.
JSON in/out, except upload endpoints which take `multipart/form-data`.

## Conventions
- **Media URLs are relative** (`/media/avatars/x.jpg`). `null` when absent.
- **Timestamps** are ISO-8601 UTC (`2026-12-02T10:15:30.123456Z`).
- **Pagination.** Every paginated endpoint returns `{ "next": <absolute url|null>, "previous": ..., "results": [...] }`
  (page-number endpoints also include `count`). To load more, request `next` (strip the origin, keep path + query).
  Cursor endpoints (feeds, comments, messages, notifications) are stable under inserts.
  Optional `?page_size=` (max 50).
- **Errors.** 400 → `{ "field": ["msg"], "non_field_errors": [...] }` or `{ "detail": "msg" }`. 401 → `{ "detail": ... }` (access token expired → call refresh, retry once). 403/404 → `{ "detail": ... }`.
- **Mini user**: `{ id, username, full_name, first_name, last_name, avatar }`
- **friendship_status**: `"self" | "friends" | "request_sent" | "request_received" | "blocked" | "none"` (`"blocked"` = you blocked them; if they blocked you the profile simply 404s)
- **Privacy**: `"public" | "friends" | "only_me"`
- **Reaction types**: `like, love, haha, wow, sad, angry`

## Auth
| | |
|---|---|
| `POST /auth/register/` `{username,email,first_name,last_name,password}` | 201 `{access,refresh,user:Me}` |
| `POST /auth/login/` `{login,password}` (login = username or email) | 200 `{access,refresh,user:Me}` · 401 on bad creds · 403 for a staff account, which signs in through the admin app only (it adds `staff_app: true`) · 429 after 10 failed attempts on the same account name within 15 min (`LOGIN_FAILURE_LIMIT`/`LOGIN_FAILURE_WINDOW`; whatever the source address) |
| `POST /auth/refresh/` `{refresh}` | 200 `{access,refresh}` (refresh tokens rotate: store the new one) |
| `POST /auth/logout/` `{refresh}` | 204 |
| `POST /auth/password/` `{old_password,new_password,refresh?}` | 204. Every other session is revoked; send your own `refresh` token to stay signed in on this device (omit it and all sessions, this one included, must sign in again). |
| `POST /auth/verify-email/` `{token}` (no login; from the emailed link) | 204 (also when already verified) · 400 `{detail}` for a bad, expired (3 days) or foreign token |
| `POST /auth/verify-email/resend/` | 204 (also when already verified) · 400 `{detail:"Email is not set up on this server yet."}` without email credentials · 429 after 5 an hour (`EMAIL_THROTTLE`) |
| `POST /auth/unsubscribe/` `{token}` (no login; from a digest email) | 204 and `email_notifications` becomes false · 400 for a bad token. The token never expires |

**Me** = Mini user + `email, bio, location, workplace, education, website, birthday (YYYY-MM-DD|null), cover, date_joined, email_verified, email_notifications, can_verify_email`. `can_verify_email` is false when the server has no email credentials (the page then never asks for a verification); `email_notifications` (default true) is the one writable email field: `PATCH /users/me/ {email_notifications}`. Accounts that existed before email was introduced were marked verified by the migration. See [ADR 0016](docs/adr/0016-optional-email.md).

## Users
| | |
|---|---|
| `GET /users/me/` · `PATCH /users/me/` (multipart: first_name,last_name,bio,location,workplace,education,website,birthday,avatar,cover; send `remove_avatar=true` / `remove_cover=true` to clear) | Me |
| `GET /users/?q=` (page) | Mini user + `friendship_status` |
| `GET /users/{username}/` | Mini user + `cover,bio,location,workplace,education,website,date_joined,friends_count,mutual_friends_count,friendship_status,friend_request_id,followers_count,following_count,is_following,seller:{listings_available,listings_sold}` (`friend_request_id` = pending request between you two, either direction, else null; `seller` counts the listings you may see) |
| `GET /users/{username}/posts/` (cursor) | Post[] (only what you may see) |
| `GET /users/{username}/friends/` (page) | Mini user + `friendship_status`[] |
| `POST /users/{username}/follow/` · `DELETE /users/{username}/follow/` | one-way follow / unfollow, both idempotent, `200 {following, followers_count}`. Their public posts you may see join your feed (never friends-only ones). `400` for yourself, someone you blocked or an inactive account; `404` if they blocked you. A new follow notifies them (`follow`) |
| `GET /users/{username}/followers/` · `GET /users/{username}/following/` (page) | Mini user + `friendship_status`[], without people you have a block with; `404` if they blocked you |

## Friends
| | |
|---|---|
| `GET /friends/?q=` (page) | Mini user[] |
| `GET /friends/requests/` (page) received pending · `?direction=sent` for sent | `{id,user:Mini,mutual_friends_count,created_at}` |
| `POST /friends/requests/` `{user_id}` | 201 `{status:"request_sent"\|"friends", request_id}` (if they already asked you it becomes friends) |
| `POST /friends/requests/{id}/accept/` | 200 `{status:"friends"}` |
| `POST /friends/requests/{id}/decline/` | 204 |
| `DELETE /friends/requests/{id}/` (sender cancels) | 204 |
| `DELETE /friends/{user_id}/` (unfriend) | 204 |
| `GET /friends/suggestions/` (not paginated, ≤20) | `{results:[Mini + mutual_friends_count]}` |

## Posts
**Post object**
```
{ id, kind: "post"|"listing"|"share",
  author: Mini, group: {id,name}|null,
  content, privacy, created_at, updated_at, is_edited,
  media: [{id,url,type:"image"|"video"}],
  reaction_count, reactions: {like:3,love:1}  // only non-zero types
  my_reaction: type|null, comment_count, share_count, saved, is_mine,
  shared_post: Post|null,      // for kind "share" (never itself a share)
  share_unavailable: bool,     // kind "share" but original deleted/private
  listing: Listing|null }
Listing = { title, price:"12.50", currency:"USD", category, condition, location, status:"available"|"sold" }
```
| | |
|---|---|
| `GET /posts/feed/` (cursor) | your posts + friends' posts + posts of people you follow + posts of groups you joined |
| `GET /posts/explore/` (cursor) | public posts from everyone |
| `GET /posts/reels/` (cursor, newest first) | public reels (short videos) you may see; same Post objects, `kind: "reel"`. `?following=1`: only people you follow |
| `GET /posts/saved/` (cursor) | posts you saved |
| `POST /posts/` multipart: `kind` (`post` default, or `reel`), `content`, `privacy` (default public), `group` (id, optional), `media` (repeat the field for several files; ≤10; images ≤10 MB jpg/png/gif/webp, videos ≤50 MB mp4/webm/mov) | 201 Post. Needs content or media. Posting to a group: you must be a member (privacy is then governed by the group). **A reel** (`kind=reel`) is exactly one video of at most 60 s (`REEL_MAX_SECONDS`), public, not in a group; the length is read from the file, and a video whose length cannot be read is refused with 400 `media`. Each media item has `duration` (seconds, videos only, may be null). |
| `GET /posts/{id}/` · `PATCH` `{content,privacy}` (author) · `DELETE` (author; or group admin/mod for group posts) | Post / 204 |
| `POST /posts/{id}/react/` `{type}` · `DELETE /posts/{id}/react/` | `{my_reaction, reaction_count, reactions}` |
| `GET /posts/{id}/reactions/?type=` (page) | `{user:Mini,type}` |
| `POST /posts/{id}/share/` `{content?,privacy?}` | 201 Post (kind "share"). Only public, non-group posts can be shared. |
| `POST /posts/{id}/save/` · `DELETE /posts/{id}/save/` | `{saved}` |
| `POST /posts/{id}/report/` · `POST /comments/{id}/report/` · `POST /users/{username}/report/` · `POST /chat/messages/{id}/report/` `{reason: spam\|abuse\|nudity\|violence\|false_info\|other, details?}` | 201. `404` for anything you cannot see, `400` for reporting yourself. Reporting the same thing again updates your open report. Staff get the reported message and its photo, never the rest of the chat |

### Comments (the "discussion")
**Comment**: `{ id, post, author: Mini, content, parent: id|null, created_at, is_edited, like_count, liked, is_mine, replies: Comment[] (top-level only; one level deep) }`
| | |
|---|---|
| `GET /posts/{id}/comments/` (cursor, oldest first, top-level comments with their replies embedded) | Comment[] |
| `POST /posts/{id}/comments/` `{content, parent?}` (a reply to a reply attaches to the top-level parent) | 201 Comment |
| `PATCH /comments/{id}/` `{content}` (author) · `DELETE /comments/{id}/` (author, post author, or group admin/mod) | Comment / 204 |
| `POST /comments/{id}/like/` · `DELETE /comments/{id}/like/` | `{liked, like_count}` |

## Marketplace (listings are Posts with kind "listing"; reactions/comments/share/save all reuse the Post endpoints)
| | |
|---|---|
| `GET /marketplace/listings/` (cursor) filters: `q, category, condition, status` (default `available`; `sold`, `all`), `min_price, max_price, mine=1, user=<username>` | Post[] (with `listing`) |
| `POST /marketplace/listings/` multipart: `title, price, category, condition, location, description, quantity` (how many to sell, 1 to 9999, default 1)`, media` (≥1 image, repeatable) | 201 Post |
| `GET /marketplace/listings/{post_id}/` · `PATCH` (owner: title,price,category,condition,location,description,quantity,status,sold_to; `listing.quantity` is how many are left, 0 exactly when sold; each settled direct payment takes the number ordered, a refund of it puts them back) · `DELETE` | Post + `deal` / 204. The `GET` counts a view when the viewer is not the seller |
| `GET /marketplace/listings/{post_id}/offers/` · `POST {amount, message?}` | `{results: Offer[]}` (the seller sees all, anyone else only their own) · `POST`: 201 new / 200 changed `Offer`; `400` for the seller, a sold listing, or an amount outside 0.01 to 9999999999.99 |
| `PATCH /marketplace/offers/{id}/` `{action: "accept"\|"decline"\|"withdraw"}` | `Offer`. The seller accepts or declines a *pending* offer, the buyer withdraws theirs; `400` for anything else, `403` for the wrong person, `404` outside the deal (or blocked) |
| `GET /marketplace/listings/{post_id}/buyers/` (seller only) | `{results: Mini[]}`: people who made an offer or messaged about the listing, newest first (blocked people left out) |
| `GET /marketplace/stats/` | `{totals: {listings_available, listings_sold, views, saves, enquiries, offers_pending, followers}, listings: [{id, title, status, price, currency, image, created_at, views, saves, comments, enquiries, offers, offers_pending, sold_to}]}`: the signed-in seller's own numbers (newest 200 listings), constant query count |
| `GET /marketplace/options/` | `{categories:[...], conditions:[{value,label}]}` |
| `GET /marketplace/jobs/` (cursor) `q, city, kind, mine=1` · `POST {title, details, pay, kind, city, area?}` | Job = `{id, title, details, pay, kind: full_time\|part_time, city, area, poster: Mini, open, created_at}`. Shown for 30 days, at most 10 open per person, verified address needed like a listing |
| `GET /marketplace/jobs/{id}/` · `DELETE` (the poster or staff) | Job · 204 |
| `GET /public/listings/`, `/public/tasks/`, `/public/jobs/` (cursor, no login) `q, city`, listings also `category` | cards; a task or job never says who posted it. One task or job: `/public/tasks/{id}/`, `/public/jobs/{id}/` |
Conditions: `new, like_new, good, fair`. Categories: Electronics, Vehicles, Property, Fashion, Home & Garden, Sports, Books, Toys, Other.
"Message seller" = `POST /chat/conversations/ {user_id: post.author.id}`, then send the first message with `post_id` (see Chat) so the chat shows the listing.
`min_price` / `max_price` must be finite numbers between 0 and 9999999999.99, otherwise `400` (never `500`).
When a listing's `status` becomes `sold`, or its `price` drops while still `available`, everyone who **saved** it is notified (verbs `listing_sold`, `price_drop`); blocked users are skipped.
**Offers and "sold to"** ([ADR 0015](docs/adr/0015-offers-sold-to-and-seller-stats.md)): `Offer = {id, listing_id, buyer: Mini, amount, currency, message, status, created_at, updated_at}`, `status` = `pending | accepted | declined | withdrawn | closed` (closed: the listing sold while it was pending). One pending offer per buyer and listing: offering again changes it. `deal` on the listing detail = `{my_offer: Offer|null, pending_offers: n, sold_to: Mini|null, bought_by_me: bool}` (`pending_offers` and `sold_to` are filled for the seller only, `my_offer` for a buyer only). `PATCH {status: "sold", sold_to: <user id>|null}`: the buyer must have made an offer or messaged the seller (`400` otherwise); `sold_to` without `status: sold` is `400`; setting the listing back to `available` clears the buyer; marking it sold closes pending offers. Verbs: `offer_received` (to the seller), `offer_accepted`, `offer_declined`, `sold_to_you` (to the buyer; savers are told `listing_sold`, except the buyer).
With email set up, creating a listing needs a verified address: `403 {detail}` until then.
**Link previews** (no login, [ADR 0017](docs/adr/0017-link-previews.md)): `GET /public/listings/{post_id}/`, `GET /public/posts/{id}/`, `GET /public/users/{username}/` return only what a shared-link card needs (title or text snippet, price, one image URL, the author's name, username and photo, a profile's bio) for **public, personal, not hidden** content by active members; everything else is `404`, exactly like a missing item. Responses carry `Cache-Control: public, max-age=60`, are throttled per address (`PUBLIC_THROTTLE`, default 600/min) and can be switched off with `PUBLIC_PREVIEWS=false`. A listing also returns the whole advert for its signed-out page: `text` (full description), `city`, `quantity` and `images` (every photo URL).

## Seller reviews (trust between strangers)
A review needs a **two-way conversation**: both people have written in their chat (see docs/adr/0004), **or** the seller named the reviewer as the buyer of one of their listings (`sold_to`, a "verified purchase"). One review per reviewer/seller; saving again edits it.
| | |
|---|---|
| `GET /users/{username}/reviews/` (cursor, newest first) | `{next, results: Review[], summary:{average\|null, count, distribution:{"5":n,...,"1":n}}, my_review: Review\|null, can_review: bool}` |
| `PUT /users/{username}/reviews/mine/` `{rating: 1-5, comment?: ≤1000, listing_id?: one of this seller's listings}` | 201 created / 200 edited `Review`; `403` if you have not exchanged messages, `400` for yourself / bad rating / foreign listing |
| `DELETE /users/{username}/reviews/mine/` | 204 (404 if none) |
**Review**: `{ id, reviewer: Mini, rating, comment, listing: {id,title}\|null, verified_purchase: bool, created_at, updated_at }` (`verified_purchase`: the seller confirmed this reviewer bought one of their listings). Blocked pairs get `404` both ways.
`GET /users/{username}/` also returns `rating: {average, count}` (`average` is `null` with no reviews).

## Groups
**Group**: `{ id, name, description, privacy:"public"|"private", cover, member_count, created_at, created_by: Mini, my_status: null|"pending"|"member", my_role: null|"admin"|"moderator"|"member" }`
| | |
|---|---|
| `GET /groups/?q=&mine=1` (page) | Group[] (private groups are listed so people can request to join) |
| `POST /groups/` multipart `{name,description,privacy,cover}` (creator becomes admin) | 201 Group |
| `GET /groups/{id}/` · `PATCH` · `DELETE` (admin) | Group / 204 |
| `POST /groups/{id}/join/` → public: joined; private: request | `{my_status}` |
| `POST /groups/{id}/leave/` (sole admin cannot leave) | 204 |
| `GET /groups/{id}/members/` (page; for private groups members only) | `{id,user:Mini,role,joined_at}` |
| `GET /groups/{id}/requests/` (admin/mod) · `POST /groups/{id}/requests/{membership_id}/approve/` · `.../reject/` | page / 204 |
| `POST /groups/{id}/members/{user_id}/role/` `{role:"admin"\|"moderator"\|"member"}` (admin) · `DELETE /groups/{id}/members/{user_id}/` (admin/mod removes) | 200 / 204 |
| `GET /groups/{id}/posts/` (cursor; private groups: members only → 403 otherwise) | Post[] |
Create group posts with `POST /posts/` + `group`.

## Stories (24 h)
| | |
|---|---|
| `GET /stories/` | `{results:[{user:Mini, has_unseen, stories:[{id,media_url,media_type,caption,created_at,expires_at,seen,view_count}]}]}` own first, then friends |
| `POST /stories/` multipart `{media (image/video), caption?}` | 201 story |
| `DELETE /stories/{id}/` (owner) · `POST /stories/{id}/view/` | 204 |

## Chat (REST + live push)
| | |
|---|---|
| `GET /chat/conversations/` (page) | `{id, kind:"direct"\|"group", name, user:Mini (the other person; null in a group), last_message:{id,content,sender_id,sender_name,kind,created_at}\|null, unread_count, updated_at}`; a group also has `member_count, my_role, max_members` and `members` (a preview: a few other people, `[{user, role}]`). A constant number of queries however many groups are listed |
| `POST /chat/conversations/` `{user_id}` (get-or-create, **1:1**) | 200/201 conversation |
| `GET /chat/conversations/{id}/` | the same, and for a group **every** member in `members` with their `role` (`admin` \| `member`) |
| `GET /chat/conversations/{id}/messages/` (cursor, **newest first** – reverse for display; `?after=<id>` returns only messages newer than that id, used by the live poll) · `POST` `{content, image?, post_id?}` (`image`: one photo, multipart, JPG/PNG/GIF/WebP up to 10 MB, location data removed; `content` may then be empty) (`post_id` = a listing the sender can see, else `400`; not allowed in a group) | `{id,conversation,kind:"text"\|"system",sender:Mini,content,image,about,created_at}`; `about` is `{id,title,price,currency,status,thumbnail}` or `null` (also `null` once the listing is deleted). `kind:"system"` is a notice the server wrote ("Amy added Bob"; `sender` is whoever did it): it never counts as unread and cannot be posted. **Group chats:** nothing from before you were added, and nothing from anyone you have a block with (either way) |
| `POST /chat/conversations/{id}/read/` | 204 |
| `GET /chat/unread-count/` | `{count}` (conversations with unread messages) |

### Group chats
A group chat is a conversation with `kind:"group"`: a name, up to `GROUP_CHAT_MAX_MEMBERS` (default 20) people, one admin at a time (the creator, then the longest-standing member if the admin leaves).
Anyone who is not blocked (either way) with the person adding them can be added. Not a member (or a 1:1 conversation) is a `404` on all of these; a member who is not an admin gets `403`
where an admin is needed. See [ADR 0010](docs/adr/0010-group-chats-and-calls-inside-them.md).

| | |
|---|---|
| `POST /chat/groups/` `{name (1-60 chars), user_ids:[..]}` (rate limited: `GROUP_CHAT_THROTTLE`, default 30/hour, shared with adding people) | `201` the group (detail form). `400` for a missing name, nobody picked, an unknown or inactive user, someone you have a block with, or too many people. Everyone added gets a `chat_added` notification |
| `PATCH /chat/conversations/{id}/` `{name}` (admin) | the group; writes "X renamed the group to ..." into the chat |
| `POST /chat/conversations/{id}/members/` `{user_ids:[..]}` (admin; same rate limit) | `201` the group. `400` if everyone is already in, the limit would be passed, or you have a block with someone |
| `DELETE /chat/conversations/{id}/members/{user_id}/` (an admin for anyone; anyone for themselves, which is leaving) | `204`. The last admin leaving promotes the member who has been there longest; the last person leaving deletes the chat. The person is also taken out of the chat's running call |
| `GET /chat/conversations/{id}/call/` | the chat's call room, as for community groups below: `{active, participants:[{user, media}], max, joinable}` |

## Notifications
**Notification**: `{ id, verb, message, actor: Mini, post_id, comment_id, group_id, conversation_id, read, created_at }`
verbs: `reaction, comment, reply, share, friend_request, friend_accept, group_join_request, group_approved, review, listing_sold, price_drop, group_call, chat_added, follow, offer_received, offer_accepted, offer_declined, sold_to_you, new_listing` (`new_listing`: someone you follow has something new for sale; `group_call`: a member started a call in a group or group chat you are in; `message` reads "Alice started a call in Gadget Talk", and `group_id` (community group) or `conversation_id` (group chat) links to it. `chat_added`: "Alice added you to the group chat Weekend trip", with `conversation_id`)
| | |
|---|---|
| `GET /notifications/` (cursor) | Notification[] |
| `GET /notifications/unread-count/` | `{count}` |
| `POST /notifications/read/` (all) · `POST /notifications/{id}/read/` | 204 |

## Search
`GET /search/?q=` (≥2 chars) → `{users:[Mini+friendship_status], groups:[Group], posts:[Post], listings:[Post]}` (≤10/≤20 each).

---

# Admin / moderation API (platform staff only)
Every `/api/admin/*` endpoint requires a logged-in user with `is_staff = true`; everyone else gets **403**. `GET /users/me/` now also returns `is_staff` and `is_superuser`.
Staff accounts live in the admin app only: for everyone else they do not exist (search, profiles, suggestions, follow, friend requests, new chats, reports and public pages answer as if there were no such person).
Staff see all content regardless of privacy (needed for moderation). Every change is recorded in the moderation log.

**AdminUser**: `{ id, username, email, full_name, avatar, is_active, is_staff, is_superuser, date_joined, last_login, post_count, comment_count, friend_count, reports_against }`
**AdminPost**: `{ id, kind, author: Mini, group: {id,name}|null, content, privacy, is_hidden, created_at, media:[{id,url,type}], comment_count, reaction_count, report_count, open_report_count, listing: Listing|null }`
**AdminReport**: `{ id, reason, details, resolved, resolution: ""|"dismissed"|"post_hidden"|"post_deleted"|"comment_deleted"|"author_deactivated", resolved_by: Mini|null, resolved_at, created_at, reporter: Mini|null, kind: "post"|"user"|"comment"|"message", user: Mini, post: AdminPost|null, excerpt, comment_post, image }` (`user`: who it is about; `excerpt`: the comment's or message's words when it was reported; `comment_post`: the post a reported comment is on; `image`: a reported message's photo) (`reporter: null` = flagged automatically by the spam filter)

| | |
|---|---|
| `GET /admin/stats/` | `{ users:{total,active,new_7d,staff}, posts:{total,new_7d,listings}, comments:{total}, groups:{total}, stories_active, reports:{open,total}, tasks_open, jobs_open, orders_paid, seller_checks_waiting, order_problems_open, signups_by_day:[{date,count}], posts_by_day:[{date,count}] }` (last 14 days, oldest first, zero-filled) |
| `GET /admin/users/?q=&status=all\|active\|inactive\|staff&ordering=` (page) | AdminUser[]. `ordering`: `date_joined`, `-date_joined` (default), `last_login`, `-last_login`, `-post_count`, `-reports_against` |
| `GET /admin/users/{id}/` | AdminUser + `bio, location, workplace, education, website, birthday, cover, recent_posts: AdminPost[≤5], recent_reports: AdminReport[≤5]` (reports against this user and anything they wrote) |
| `POST /admin/users/` `{username, email, first_name, last_name?, password}` (superuser) | 201 AdminUser: a new staff account, by the same rules as `POST /auth/register/`. No email is sent |
| `PATCH /admin/users/{id}/` `{is_active?, is_staff?, note?}` | AdminUser. You can't modify yourself (400). Staff may (de)activate ordinary users; touching staff needs a superuser (403 otherwise). `is_staff` can only be taken away: `true` for an ordinary account is a 400, because it would lock that person out of Hubbly. A deactivated user is logged out and cannot log in. |
| `POST /admin/users/{id}/sign-out/` `{note?}` | 204. Ends every session of that account (an access token already out works until it expires, `ACCESS_MINUTES`). Same limits as `PATCH` |
| `DELETE /admin/users/{id}/?note=` (superuser) | 204. Deletes the account by the same rules as `DELETE /users/me/`: orders and payment records stay, without the name; `400` while it is the only admin of a group with members, or staff are still looking at one of its orders |
| `GET /admin/posts/?q=&kind=post\|listing\|share&privacy=&author=<username>&group=<id>&reported=1` (cursor, newest first) | AdminPost[] |
| `GET /admin/posts/{id}/` | AdminPost + `reports: AdminReport-without-post[]` |
| `POST /admin/posts/{id}/hide/` `{note?}` · `POST /admin/posts/{id}/unhide/` `{note?}` | AdminPost. A hidden post (`is_hidden: true`) is visible to its **author only**, in any context including group posts; nothing is deleted. |
| `DELETE /admin/posts/{id}/?note=` | 204 (permanent; also removes its reports/comments/files) |
| `GET /admin/comments/?q=&author=<username>` (cursor) | `{id, post_id, author: Mini, content, parent, created_at}[]` · `DELETE /admin/comments/{id}/` → 204 |
| `GET /admin/reports/?status=open\|resolved\|all&reason=&kind=post\|user\|comment\|message` (cursor, newest first; default `open`) | AdminReport[] |
| `POST /admin/reports/{id}/resolve/` `{action:"dismiss"\|"hide_post"\|"delete_post"\|"delete_comment"\|"deactivate_author", note?}` | `hide_post` and `delete_post` fit reports about posts, `delete_comment` about comments, the other two fit all (`400` otherwise). Applies to ALL open reports on the same thing. Returns `{resolved: n, report: AdminReport\|null}` (`report` is null after `delete_post`, since the post and its reports are gone — see the log) |
| `GET /admin/groups/?q=` (page) | Group (see Groups) + `posts_count` · `DELETE /admin/groups/{id}/` → 204 |
| `GET /admin/tasks/?q=&status=open\|assigned\|done\|cancelled` (cursor) | `{id, title, details, budget, currency, city, area, remote, status, poster: Mini, helper: Mini\|null, created_at}[]` · `POST /admin/tasks/{id}/cancel/` `{note?}` → the task: the poster's own cancel, by the same rules (`400` once it is paid or closed) |
| `GET /admin/jobs/?q=` (cursor) | Job[] (see Local jobs), those that ran out included. Take one down with `DELETE /marketplace/jobs/{id}/` |
| `GET /admin/reviews/?q=&rating=1..5` (cursor) | `{id, reviewer: Mini, seller: Mini, rating, comment, created_at}[]` · `DELETE /admin/reviews/{id}/?note=` → 204 |
| `GET /admin/stories/?q=` (cursor) | the stories showing now: `{id, author: Mini, media, media_type, caption, created_at}[]` · `DELETE /admin/stories/{id}/?note=` → 204 |
| `GET /admin/orders/?q=&status=awaiting\|paid\|cancelled\|refunded` (cursor) | read-only: `{id, ref, title, quantity, amount, currency, status, evidence, trx_id, buyer: Mini, seller: Mini, listing_id, task_id, created_at, paid_at, refunded_at}[]`. Never the delivery name, phone or address; payment requests made inside a chat and practice orders are left out |
| `GET /admin/log/` (cursor) | `{id, admin: Mini, action, target_type, target_id, target_label, note, created_at}[]` |



## Automatic spam filter
New posts/listings are checked by simple heuristics (`apps/moderation/spam.py`): the same text posted 3+ times in 24h, 6+ links in one post, or a brand-new account (<48h) posting links 3+ times in an hour. A hit never deletes anything: it files a report with `reporter: null` and `reason: "spam"` so a moderator decides.

## Rate limits and uploads
Write requests (POST/PUT/PATCH/DELETE) are limited to 120/min per user (`WRITE_THROTTLE`), login/register/password-reset to 30/min per IP (`AUTH_THROTTLE`); exceeding returns **429** (the counters are shared by all workers when `REDIS_URL` is set). Uploaded photos are re-encoded so EXIF/GPS metadata is never stored. One post's uploads may total at most 100 MB. File URLs in responses are relative (`/media/...`) with the default local storage and absolute (bucket or CDN) when `STORAGE_BACKEND=s3`: clients should use the URL exactly as given.

---

# Safety & account lifecycle (added)

## Health and tracing
`GET /api/health/` (no auth, not throttled): `200 {"status":"ok","database":"up"}` or `503 {"status":"unavailable","database":"down"}`.
Every response carries `X-Request-ID` (a safe inbound `X-Request-ID` of 8-64 chars `[A-Za-z0-9._-]` is reused, anything else is replaced); the same id is on every log line for that request.

## Blocking
| | |
|---|---|
| `POST /users/{username}/block/` | 204. Also removes any friendship and pending requests between you two. |
| `DELETE /users/{username}/block/` | 204 (unblock) |
| `GET /users/blocked/` (page) | Mini user[] you have blocked |

Effects (both directions): neither can see the other's posts, comments, stories, profile (404), search results or suggestions; no friend requests, messages, reactions or notifications between them. Blocked users are not told.

## Password reset (no login needed; throttled)
| | |
|---|---|
| `POST /auth/password-reset/` `{email}` | **Always 204** (never reveals whether the email exists). Emails a link `<FRONTEND_URL>/reset-password?uid=<uid>&token=<token>` (in dev the email is printed in the API terminal; with email set up it is sent, and a failure to send never changes the answer). |
| `POST /auth/password-reset/confirm/` `{uid, token, new_password}` | 204 on success (all existing sessions are revoked). 400 `{detail:"This reset link is invalid or has expired."}` or `{new_password:[...]}` |

## Account deletion & data export (GDPR-style)
| | |
|---|---|
| `GET /users/me/export/` | JSON file download (`Content-Disposition: attachment`) with profile, posts, comments, friends, groups, listings, jobs, tasks, messages you sent. |
| `DELETE /users/me/` `{password}` | 204: permanently deletes your account, posts, comments, stories, messages and uploaded files. Orders, payment records and credit entries stay, handed to an anonymous "Deleted user" with no contact details; unpaid orders are cancelled. 400 `{detail}` while staff look at a problem with one of your orders. 400 `{password:[...]}` if wrong. Superusers can't self-delete (400). |

### Live push (WebSocket)
`ws(s)://<host>/ws/`. The first frame must be `{"type":"auth","token":"<access jwt>"}` within 5 s; the server answers `{"type":"ready"}`
or closes with code `4401` (bad/expired token, inactive user). Then it pushes (receive-only; sending stays REST):

| Frame | Meaning |
|---|---|
| `{"type":"message","conversation_id":N,"message":Message}` | new message in one of my conversations (also echoed to the sender's other tabs) |
| `{"type":"read","conversation_id":N}` | I read a conversation in another tab: refresh badges |
| `{"type":"notification"}` | something new in my notifications: refetch the count/list |
| `{"type":"typing","conversation_id":N,"user_id":M,"name":"...","typing":true}` | someone in the conversation is typing or stopped (never sent to the typist; in a group, never to people with a block against them). Client → server: `{"type":"typing","conversation_id":N,"typing":bool}`; ignored unless you are in the conversation and not blocked; at most 1 per second per socket |
| `{"type":"conversation","conversation_id":N,"change":"updated"\|"removed"}` | a group chat was renamed or its members changed (re-fetch it), or **you** are no longer in it (close it) |
| `{"type":"ping"}` → `{"type":"pong"}` | keep-alive (client → server) |
| `call.incoming` / `call.ringing` / `call.accepted` / `call.signal` / `call.ended` | audio/video call signalling, see below |
| `{"type":"gcall.started","group_id":N` or `"conversation_id":N,"group_name":"...","media":"audio"\|"video","starter":Mini}` | someone started a call in a community group (`group_id`) or a group chat (`conversation_id`; `group_name` is its name) I belong to (sent instead of `notification`, which it also stands for: the unread count went up); the starter never receives it |

Origin must be an allowed host. Delivery is best effort: clients keep a fallback poll of `GET …/messages/?after=<id>`.

### Audio/video calls (WebRTC, 1:1)
Media is peer to peer; the socket carries only the introduction and the offer/answer/ICE messages. Client to server:

| Frame | Meaning |
|---|---|
| `{"type":"call.invite","conversation_id":N,"media":"audio"\|"video"}` | ring the other person of a 1:1 conversation (not through a block; one invite per 3 s) |
| `{"type":"call.accept","call_id":"..."}` / `{"type":"call.reject","call_id":"...","reason":"declined"\|"busy"}` | answer or refuse a call this socket was told about |
| `{"type":"call.signal","call_id":"...","data":{"kind":"offer"\|"answer","sdp":"..."}}` or `{"kind":"candidate","candidate","sdpMid","sdpMLineIndex"}` | WebRTC negotiation, relayed only to the linked peer tab; SDP at most 64 KB, fields whitelisted |
| `{"type":"call.end","call_id":"..."}` | hang up, or cancel while still ringing |

Server to client: `call.ringing {call_id, conversation_id, media}` (to the caller), `call.incoming {call_id, conversation_id, media, caller}` (to **every** tab of the callee),
`call.accepted {call_id}` (caller: send the offer), `call.signal {call_id, data}`, and `call.ended {call_id, reason}` with reason one of
`declined, busy, cancelled, hangup, answered_elsewhere, handled_elsewhere, unavailable` (`call_id` is `null` when the invite itself was refused).
A socket closing cancels a call that is still ringing but not a connected one.

`GET /chat/ice-servers/` → `{ice_servers: [{urls:[stun...]}, {urls:[turn...], username, credential}], ttl}`. TURN is present only when `TURN_URLS` and
`TURN_SECRET` are set; the credential is `base64(HMAC-SHA1(secret, "<expiry>:<user id>"))` and expires after `TURN_TTL` seconds.

### Group calls (community Group and group chat rooms, peer-to-peer mesh)
One room per community Group (approved members only) and one per group chat (its members), at most `GROUP_CALL_MAX` (default 6) people, a person in one call at a time. The roster is a table;
clients address each other by **user id**. For every pair the **higher user id sends the offer**. A community group is addressed by `group_id` (as below); a **group chat by `conversation_id`
in the same frames and events** (`gcall.join` with `"conversation_id":N`, and every event carries `conversation_id` instead of `group_id`). A frame naming both, or neither, is ignored. A 1:1 conversation is
not a room (`not_member`), and a group chat cannot be rung as a 1:1 call (`unavailable`). Client to server:

| Frame | Meaning |
|---|---|
| `{"type":"gcall.join","group_id":N,"media":"audio"\|"video"}` | enter the room (re-send it after a socket reconnect; the same person from another tab replaces the first) |
| `{"type":"gcall.signal","group_id":N,"to":USER_ID,"data":{...}}` | offer / answer / candidate for one person in the room (same whitelist and 64 KB limit as 1:1) |
| `{"type":"gcall.leave","group_id":N}` | leave |

Server to client: `gcall.joined {group_id, max, participants:[{user, media}]}` (the roster, excluding you), `gcall.peer_joined {group_id, user, media}`,
`gcall.peer_left {group_id, user_id}` (advisory, unless it also has `removed: true`: the person was taken out of the chat, so close your connection to them), `gcall.signal {group_id, from: Mini, data}`, and `gcall.ended {group_id, reason}` with reason one of
`not_member, full, blocked, busy, joined_elsewhere, removed` (`removed`: you were taken out of the chat, or left it, so this tab leaves its call). A block made during a call does not eject anyone.

`GET /chat/group-calls/{group_id}/` (community group members only, `404` otherwise) or `GET /chat/conversations/{id}/call/` (group chat members only) -> `{active, participants:[{user, media}], max, joinable}`; people you have a block with are not listed.

**When a call starts** the other approved members (of a group chat: its other members) get a `group_call` notification and, if online, one `gcall.started` push (see above). The starter is whoever holds the earliest slot in the
room and is not merely rejoining. It is bounded by `GROUP_CALL_NOTIFY_MAX` (default 1000 recipients, newest memberships first) and `GROUP_CALL_NOTIFY_COOLDOWN_SECONDS` (default 600: at most one
round per group or chat per window, counted separately for each room); members with an unread `group_call` notification for that room are skipped; blocked pairs are skipped. Nobody's mute / camera / screen state is ever sent to the server: it
travels peer to peer on the call's data channel ([ADR 0009](docs/adr/0009-camera-screen-and-call-notifications.md)).
