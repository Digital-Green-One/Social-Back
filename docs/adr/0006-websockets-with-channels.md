# 0006. Live updates: Django Channels WebSockets, receive-only

**Status:** accepted

## Context
Chat and notifications were client polling. Tightening the poll to 2 s felt near-real-time but costs a request per open
thread per 2 s whether or not anything happened, and still adds up to 2 s of delay. Users expect a message to appear
at once.

Options considered: keep polling, Server-Sent Events, Socket.IO, native WebSockets through Django Channels.

## Decision
Native **WebSockets with Django Channels** (daphne as the ASGI server). One socket per browser tab at `/ws/`.

* **The socket only receives.** Sending a message stays `POST /chat/conversations/{id}/messages/`. A push is emitted only
  after validation, the participant check and the block check have passed, so the privacy rules stay in one place
  ([ADR 0001](0001-one-visibility-function.md)) and cannot be bypassed through the socket.
* **One group per user** (`user_<id>`), not per conversation. A tab subscribes once and that covers new messages,
  read-state changes and notification badges.
* **Login in the first frame**, not in the URL (`?token=`), so the JWT does not appear in access logs or browser history.
  The server closes with code `4401` if the frame is missing, malformed, expired, or the user is inactive, and also when
  the token expires, so the client re-authenticates with a fresh one.
* **Origin check** (`AllowedHostsOriginValidator`) against cross-site WebSocket hijacking.
* **Push after commit** (`transaction.on_commit`), never inside the transaction, so nobody is told about a message that
  then rolls back. Pushes are explicit calls, not `post_save` signals: `notify_many` uses `bulk_create`, which sends none.
* **Channel layer from the environment:** in-memory for one process (dev, tests), Redis when `REDIS_URL` is set so
  several workers or containers share it.
* **Polling stays as the safety net.** If the socket is blocked or down the client polls `?after=<id>` every 2 s; while it
  is up it polls every 30 s and once on every reconnect or tab focus to cover any gap. Messages are de-duplicated by id.
* The browser connects to the **same origin** (`/ws/`); the Next.js proxy forwards the upgrade, so there is no extra port,
  CORS rule, or public API port.

## Why not the others
* **Socket.IO** needs its own server and protocol plus a client library, and its own authentication. Our rules live in
  Django; a second server would have to reach them (or copy them). Channels reuses the Django ORM, settings and JWT code.
* **SSE** is one-way and simple, but each stream pins a worker under a sync server, browsers cap connections per host, and
  the app may want typing or presence later.

## Consequences
* Delivery is ~50-80 ms measured in a real browser (poll-only was up to 2 s). Idle threads no longer generate steady requests.
* The deployment now needs an ASGI server (daphne) and, with more than one process, Redis. `docker-compose.yml` has a
  `redis` service with a healthcheck that the API waits for.
* Delivery is best effort and at most once per connection; the poll closes gaps. There is no per-message acknowledgement.
* **Typing indicator** is the one thing the client *sends* over the socket, and it is only a hint: the server checks the
  sender is in the conversation and not blocked (the same `my_participations` rule as REST), forwards it to the other
  participant only (never echoed), drops frames faster than 1/s per socket, and ignores malformed ones. Clients send at most
  one every 2.5 s plus a "stopped" frame; the receiver's indicator also expires after 5 s so a closed tab cannot leave it stuck.
* Not done yet: presence ("online"), and pushing the notification *content* (clients refetch the list).
