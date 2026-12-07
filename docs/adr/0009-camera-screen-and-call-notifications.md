# 0009. Camera and screen switching without renegotiation, call state peer to peer, and a bounded "call started" notification

**Status:** accepted. Builds on [ADR 0007](0007-webrtc-calls-signalled-over-the-socket.md) and [ADR 0008](0008-group-calls-peer-to-peer-mesh.md).

## Context
Calls and group calls shipped without four things people ask for first: seeing who is **muted**, turning the **camera on after joining with audio only**,
being **told when a group call starts**, and **sharing the screen**.

Two of them are cheap in a 1:1 call and expensive in a mesh. Changing what you send in mid-call normally means *renegotiating*: a new offer and answer
with every other person. In a mesh that is n-1 negotiations per change, and two people changing at the same moment is the glare problem of
ADR 0008 again, n-1 times over. And "tell every member" is a write per member.

## Decision

**1. Every connection negotiates a two-way video slot at the start, with or without a camera.** The side that sends the offer adds a `sendrecv` video
transceiver, carrying its camera if it has one and nothing otherwise. The side that answers sets that transceiver to `sendrecv` after reading the offer
and *before* creating the answer; left alone it answers `recvonly` (it has no track yet), and the other side could then never receive its camera. Turning
a camera on or off, or swapping it for a screen share, is `RTCRtpSender.replaceTrack()`: no offer, no answer, no `negotiationneeded`. An empty slot sends
nothing, so an audio call costs what it did before. The browser tests count `negotiationneeded` events across all of it and require zero.

**2. The camera is really released when it is off** (the camera light goes out; `track.enabled = false` would not do that), and **a screen share
replaces the camera** as the connection's one outgoing video for as long as it lasts; the camera is released while sharing and comes back afterwards. One
outgoing video per connection keeps a mesh's upload bounded: camera plus screen would double it and need a second negotiated slot. The screen track is
hinted `detail` (slides and text stay sharp, the frame rate drops instead). Per outgoing stream the cap is ~450 kbps for a camera and ~700 kbps for a
screen. The browser's own "Stop sharing" button is handled. System or tab audio is not captured. Whatever is still in flight when a call ends
(a camera permission prompt, a screen picker) is stopped the moment it arrives, so nothing keeps capturing after a call (`social-web/src/lib/localMedia.ts`).

**3. Who is muted, has a camera on or is sharing travels peer to peer on the existing `ctl` data channel**, as
`{"k":"state","muted":bool,"camera":bool,"screen":bool}`, re-sent on every change and whenever a channel opens (so someone who joins later learns the current
state at once, and a dropped signalling socket changes nothing). The server never sees it: it is not stored, fanned out or logged, it cannot disagree with
the media it describes, and it adds no frames to the socket. It is only a hint for the interface: the receiver reads three booleans and nothing else, so a
peer that lies can only change how *they* look in your window. The media type in the join event is the first guess; their own report replaces it.
The layout follows the report: a person sending video (or a screen) gets video, otherwise an avatar; a shared screen takes the stage and everyone else goes in a strip.

**4. Starting a group call notifies the members, with a bound.** The server stores a `group_call` notification ("Alice started a call in Gadget Talk")
and pushes one live event, `gcall.started`, to members who are online. The client shows a "Join with video / Join with audio" prompt (not while the person
is in a call, and not on that group's page, which has its own banner) and the bell count goes up.
* *Who started the call:* the person whose slot is the **earliest** `(joined_at, id)` of everyone now in the room, and who is not merely rejoining after a
  reconnect. "The roster was empty when I joined" is not enough: two people joining at the same moment each see the other, neither counts as first, and
  nobody would be told. The earliest slot is the same answer for both of them, so exactly one notifies.
* *Bounded:* at most `GROUP_CALL_NOTIFY_MAX` recipients (default 1000, newest memberships first); at most one fan-out per group per
  `GROUP_CALL_NOTIFY_COOLDOWN_SECONDS` (default 600), so starting and stopping a call cannot be used to ping a whole group; members who already have an
  unread call notification for that group are skipped; the rows go in with one `bulk_create` (batches of 500), then one live push per recipient after commit.
  Blocked pairs are skipped by the usual notification rules.
* *No ringtone:* a group room is open to everyone in the group, not a person being called.

## Alternatives considered
* **Renegotiate on every change.** Standard, and fine for 1:1. In a mesh it is n-1 offers per change plus the glare rules to re-prove; the pre-negotiated slot removes the class of problem.
* **A second slot for the screen** (camera and screen together). Doubles upload in a mesh and has to be negotiated at the start. A presenter's face is rarely what the room needs while sharing.
* **State through the server** (a `gcall.state` frame). Works without a data channel, but adds server load and a second path that can disagree with the media. With the channel open it is redundant.
* **Polling only** (ADR 0008). Right for people already on the group page, wrong for people elsewhere in the app. The banner stays as the source of truth for who is in the room.

## Consequences
* A migration for the new notification verb (`notifications.0003_group_call_verb`): run `manage.py migrate`.
* While you share you send no camera. Phones mostly lack `getDisplayMedia`: the button is simply not shown there.
* A share costs ~700 kbps *per other person*: in a full room of 6 that is ~3.5 Mbps up. The room cap of ADR 0008 is what bounds it.
* Several people can share at once; the first in the list gets the stage.
* In a group of over 1000 members only the newest 1000 are notified. A second call within 10 minutes does not notify again (the banner still shows it).
* The TURN relay is still untested against a real coturn (ADR 0007); a mesh with screen shares will lean on it hard on restrictive networks.
* Group chats ([ADR 0010](0010-group-chats-and-calls-inside-them.md)) get the same notification, with the cooldown and the "already has an unread one" rule counted per chat.
