# 0008. Group calls: a peer-to-peer mesh per community Group, capped, with the roster in the database

**Status:** accepted

## Context
[ADR 0007](0007-webrtc-calls-signalled-over-the-socket.md) gave 1:1 calls. People also want to talk as a group. At the time the app had **no group chat**: its
only group was the community `Group` (members, roles, private/public). So a group call is a call *room* attached to a community Group.
*([ADR 0010](0010-group-chats-and-calls-inside-them.md) later added group chats, and rooms that belong to one; everything below holds for them too.)*

Options: a **mesh** (every participant connects to every other, no media server), or an **SFU** (each participant sends one
stream to a server that forwards it to the others: LiveKit, mediasoup).

## Decision
**A mesh, with a hard cap (default 6, `GROUP_CALL_MAX`), and an SFU documented as the way past the cap.**

*Why a mesh now:* zero media infrastructure, zero per-minute bandwidth cost on our servers, the same signalling socket as 1:1
calls, and it is enough for the real use ("the five of us in the running club"). *Why a cap:* the cost is **n²**. With n people,
each encodes and uploads its video n-1 times and decodes n-1 streams. At 6 people that is 5 uploads of ~450 kbps = ~2.3 Mbps up and
5 downloads on an ordinary laptop and home line; at 12 it would be 11 encoders. An SFU makes it one upload per person, at the price of
running and scaling a media server that sits on the media path. Do that when rooms need to be bigger than ~6, or for recording/screen-share rooms.

**Rules that make a mesh correct** (each one is a real failure otherwise, and each is tested):

* **The roster lives in the database** (`GroupCallParticipant`, unique per `(group, user)`, and since ADR 0010 per `(conversation, user)` for group chats), not in per-socket memory as for 1:1
  calls, because a room spans sockets and server processes. `last_seen` is refreshed by the socket's keep-alive ping and rows older
  than 2 minutes are ignored, so a crashed server cannot leave ghost participants.
* **Join order: save my row, then read the roster, then tell everyone on it.** Two people joining at the same moment can then never both
  miss each other; someone may learn of a person twice (roster and join event), so clients de-duplicate by user id.
* **Departures are keyed by `(group, user, channel)`.** A dead socket can be noticed *after* the same tab reconnected and rejoined; deleting
  by `(group, user)` would remove the live slot and tell everyone the person left. A departure is announced only if a row was actually deleted.
* **Clients address peers by user id, never by channel.** Only the server maps a user to a socket, and only relays between two people in the
  same room. Frames are rebuilt from whitelisted fields (same `clean_signal` as 1:1), with a higher rate limit, and carry the sender's user
  details so a receiver never depends on event ordering.
* **For every pair, the person with the higher user id sends the offer.** Applied to the roster, to join events and to rejoins, so there is
  no glare and nothing to negotiate, however people join.
* **The side sending the offer always includes a video slot**, `recvonly` if it has no camera. Otherwise an audio-only member who happens to
  be the offerer would receive nobody's video, with no error anywhere (the browser test proves this: removing it yields 0 bytes of video).
  *([ADR 0009](0009-camera-screen-and-call-notifications.md) makes the slot two-way for everyone, which is what lets a camera or a screen be switched on later.)*
* **Rejoin must not rebuild healthy connections.** After a socket reconnect (it is closed on purpose when its 30-minute token expires, and
  media is peer to peer) the client re-sends its join; peers keep any connection that is still `connected` and only update the channel mapping.
  A server "peer left" is advisory while that connection is up; a tile is removed on the data-channel "bye", on `failed`, after 10 s
  `disconnected`, or if it never connects within 20 s.
* **Mesh video is modest:** capture ~640x360 at 15 fps and cap each outgoing video stream at ~450 kbps.
* **One call at a time per person**, 1:1 or group: a small shared lock in the client; the server refuses a 1:1 invite from someone in a
  room; an incoming 1:1 call during a group call is declined as busy.
* **Who may join:** only *approved* members (pending requests and non-members of public groups are refused). A join is refused if the joiner
  and anyone already in the room have a block between them, in either direction. A block made *during* a call does not eject anyone.
* **No unbounded push to every member when a call starts** (that fan-out is O(members) for a big group). The group page shows a banner fed by
  `GET /api/chat/group-calls/{group}/`, polled every few seconds; blocked people are not shown there. *(A bounded, rate-limited notification
  was added later: [ADR 0009](0009-camera-screen-and-call-notifications.md).)*

## Consequences
* A new table and migration (`chat.0003_group_call_participant`): run `manage.py migrate`.
* Cost and quality degrade with n; the cap is a product limit, not a bug. TURN makes it worse (every relayed pair uses server bandwidth), so a
  busy deployment with TURN should expect group calls to dominate its relay traffic: that is the signal to adopt an SFU.
* Not built here, added later in [ADR 0009](0009-camera-screen-and-call-notifications.md): remote mute indicators, turning the camera on after joining
  audio-only, screen sharing, notifying members when a call starts. Group chats, with calls inside them, came after that ([ADR 0010](0010-group-chats-and-calls-inside-them.md)).
  Still not built: recording.
* A person who closes their tab without a clean goodbye stays on the roster for up to 2 minutes (until `last_seen` expires); their connections
  fail within seconds, so the effect is a stale name on the banner, not a stuck call.
