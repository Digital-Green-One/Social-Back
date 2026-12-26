# 0017. Link previews: a few public endpoints and server-rendered page heads

**Status:** accepted

## Context
Links are how a marketplace spreads: a listing pasted into WhatsApp, Facebook, Slack or a search result should show a title, price and
picture. The web pages are client components behind a sign-in, and the programs that build link cards (and search engines) have no
account and run no JavaScript, so today every link looks like the generic "Hubbly" page.

## Decision
* **Three sign-in-free endpoints** (`apps/core/public.py`): `/api/public/listings/<id>/`, `/api/public/posts/<id>/` and
  `/api/public/users/<username>/`. They return the least a card needs and only for **public, personal (not in a group), not hidden**
  posts, reels and listings by active members, and a member's name, username, bio and photo. Friends-only, group, only-me, hidden and
  shared posts answer `404`, byte for byte the same as an id that does not exist. They ignore any token, send
  `Cache-Control: public, max-age=60`, are throttled per address (`PUBLIC_THROTTLE`) and are switched off with `PUBLIC_PREVIEWS=false`.
* **Server layouts fill the `<head>` only.** `generateMetadata` in small server layouts next to the three pages
  (`marketplace/[id]`, `post/[id]`, `u/[username]`) calls those endpoints (`src/lib/serverMeta.ts`, 2.5 s timeout) and
  emits Open Graph and Twitter tags with absolute image URLs. Next.js detects crawler user agents and waits for the tags before
  answering them, so they are in the HTML a crawler receives. If the item is not public, or the API is slow or down, the page keeps the
  generic title and is marked `noindex`: a card is never worth an error.
* **`SITE_URL`** gives the public address used in card URLs (otherwise it is read from the request headers); the web image also needs
  `API_URL` at run time now, not only at build time (the Dockerfile sets both).
* **Coming back after login.** A signed-out visitor who opens a shared link is sent to `/login?next=<that page>` and lands on it after
  signing in. Only a path on this site is accepted as `next`.

## Consequences
* Anyone can now read the title, price, a snippet, one picture and the seller's name of a *public* listing or post without an account;
  that is what public already meant, but it is a new door, hence the single `public_posts()` rule, the uniform 404, the throttle and the switch.
* **Listings have a public page** (added later): a signed-out visitor reads the whole advert (full description, every photo, city, the
  seller's name) at the same address, server-rendered, with "log in to message or buy". So a phone number a seller types into the
  description is readable by anyone. Posts and profiles still have only a server-rendered head. Structured data (JSON-LD), a sitemap and
  generated card images are possible later.
* The web server does not cache these answers: Next.js would keep showing a listing that has since been hidden or deleted.
* The web server passes the visitor's address on (`X-Forwarded-For`), so the throttle is per visitor. Behind a trusted proxy set `NUM_PROXIES` as for the other throttles.
