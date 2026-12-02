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
- **friendship_status**: `"self" | "friends" | "request_sent" | "request_received" | "none"`
- **Privacy**: `"public" | "friends" | "only_me"`
- **Reaction types**: `like, love, haha, wow, sad, angry`

## Auth
| | |
|---|---|
| `POST /auth/register/` `{username,email,first_name,last_name,password}` | 201 `{access,refresh,user:Me}` |
| `POST /auth/login/` `{login,password}` (login = username or email) | 200 `{access,refresh,user:Me}` · 401 on bad creds |
| `POST /auth/refresh/` `{refresh}` | 200 `{access,refresh}` (refresh tokens rotate: store the new one) |
| `POST /auth/logout/` `{refresh}` | 204 |
| `POST /auth/password/` `{old_password,new_password}` | 204 |

**Me** = Mini user + `email, bio, location, workplace, education, website, birthday (YYYY-MM-DD|null), cover, date_joined`.

## Users
| | |
|---|---|
| `GET /users/me/` · `PATCH /users/me/` (multipart: first_name,last_name,bio,location,workplace,education,website,birthday,avatar,cover; send `remove_avatar=true` / `remove_cover=true` to clear) | Me |
| `GET /users/?q=` (page) | Mini user + `friendship_status` |
| `GET /users/{username}/` | Mini user + `cover,bio,location,workplace,education,website,date_joined,friends_count,mutual_friends_count,friendship_status,friend_request_id` (`friend_request_id` = pending request between you two, either direction, else null) |
| `GET /users/{username}/posts/` (cursor) | Post[] (only what you may see) |
| `GET /users/{username}/friends/` (page) | Mini user + `friendship_status`[] |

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
| `GET /posts/feed/` (cursor) | your posts + friends' posts + posts of groups you joined |
| `GET /posts/explore/` (cursor) | public posts from everyone |
| `GET /posts/saved/` (cursor) | posts you saved |
| `POST /posts/` multipart: `content`, `privacy` (default public), `group` (id, optional), `media` (repeat the field for several files; ≤10; images ≤10 MB jpg/png/gif/webp, videos ≤50 MB mp4/webm/mov) | 201 Post. Needs content or media. Posting to a group: you must be a member (privacy is then governed by the group). |
| `GET /posts/{id}/` · `PATCH` `{content,privacy}` (author) · `DELETE` (author; or group admin/mod for group posts) | Post / 204 |
| `POST /posts/{id}/react/` `{type}` · `DELETE /posts/{id}/react/` | `{my_reaction, reaction_count, reactions}` |
| `GET /posts/{id}/reactions/?type=` (page) | `{user:Mini,type}` |
| `POST /posts/{id}/share/` `{content?,privacy?}` | 201 Post (kind "share"). Only public, non-group posts can be shared. |
| `POST /posts/{id}/save/` · `DELETE /posts/{id}/save/` | `{saved}` |
| `POST /posts/{id}/report/` `{reason: spam\|abuse\|nudity\|violence\|false_info\|other, details?}` | 201 |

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
| `POST /marketplace/listings/` multipart: `title, price, category, condition, location, description, media` (≥1 image, repeatable) | 201 Post |
| `GET /marketplace/listings/{post_id}/` · `PATCH` (owner: title,price,category,condition,location,description,status) · `DELETE` | Post / 204 |
| `GET /marketplace/options/` | `{categories:[...], conditions:[{value,label}]}` |
Conditions: `new, like_new, good, fair`. Categories: Electronics, Vehicles, Property, Fashion, Home & Garden, Sports, Books, Toys, Other.
"Message seller" = `POST /chat/conversations/ {user_id: post.author.id}`.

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

## Chat (REST + polling)
| | |
|---|---|
| `GET /chat/conversations/` (page) | `{id, user:Mini (the other person), last_message:{id,content,sender_id,created_at}\|null, unread_count, updated_at}` |
| `POST /chat/conversations/` `{user_id}` (get-or-create) | 200/201 conversation |
| `GET /chat/conversations/{id}/` | conversation |
| `GET /chat/conversations/{id}/messages/` (cursor, **newest first** – reverse for display) · `POST` `{content}` | `{id,conversation,sender:Mini,content,created_at}` |
| `POST /chat/conversations/{id}/read/` | 204 |
| `GET /chat/unread-count/` | `{count}` (conversations with unread messages) |

## Notifications
**Notification**: `{ id, verb, message, actor: Mini, post_id, comment_id, group_id, read, created_at }`
verbs: `reaction, comment, reply, share, friend_request, friend_accept, group_join_request, group_approved`
| | |
|---|---|
| `GET /notifications/` (cursor) | Notification[] |
| `GET /notifications/unread-count/` | `{count}` |
| `POST /notifications/read/` (all) · `POST /notifications/{id}/read/` | 204 |

## Search
`GET /search/?q=` (≥2 chars) → `{users:[Mini+friendship_status], groups:[Group], posts:[Post], listings:[Post]}` (≤10/≤20 each).
