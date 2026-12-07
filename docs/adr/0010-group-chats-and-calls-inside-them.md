# 0010. Group chats in Messages, and call rooms that can belong to a chat

**Status:** accepted. Builds on [ADR 0006](0006-websockets-with-channels.md) (live push), [ADR 0007](0007-webrtc-calls-signalled-over-the-socket.md) and
[ADR 0008](0008-group-calls-peer-to-peer-mesh.md) (calls), and [ADR 0009](0009-camera-screen-and-call-notifications.md) (call notifications).

## Context
Messages were strictly one to one: a `Conversation` had exactly two `Participant`s and a `pair_key` (`'<low id>-<high id>'`) that made
get-or-create race-safe. The only "group" was the community `Group`, which has a wall, not a chat. People asked for what every messenger has: a
named chat with several people, messages that say who wrote them, "Amy is typing", someone to manage it, and the calls of ADR 0008 inside it.

Three things in the existing code assumed two people and had to be made explicit rather than patched around:

* the **block rule** hid a whole conversation if *any* participant was blocked either way, which is right for two people and absurd for ten (one
  blocked person would make the chat vanish for everyone who ever blocked them);
* **ringing a 1:1 call** took "the one other participant" of any conversation, so a group chat that had shrunk to two people would ring like a phone;
* **call rooms** were keyed by a community `Group` id in the roster table, in every frame, in the notification cooldown and in the unread check.

## Decision

**One `Conversation` table with a `kind` (`direct` or `group`), not a second model.** A direct conversation is exactly what it was (`pair_key`, two
participants, nothing new to learn). A group chat has a `name`, a creator, no `pair_key`, and up to `GROUP_CHAT_MAX_MEMBERS` (default 20)
participants. Messages, unread counts, polling, read marks, the live push and the conversation list are the same code for both; a second model would
have duplicated all of it. `pair_key` became nullable (unique, so NULLs never collide), and a check constraint says *direct if and only if it has a pair
key*. The migrations reverse: undoing them deletes group chats, which the old schema cannot hold (that delete is a migration of its own,
`chat.0005`, because PostgreSQL will not alter a table in the transaction that deleted rows from it).

**Who can be in one:** anyone who is not blocked (either direction) with the person adding them. Not friends-only: people start a chat for a trip with
people they have met once. The price is that someone can be put in a chat without being asked; they can leave at once, adding them is rate limited
(`GROUP_CHAT_THROTTLE`, 30/hour, tighter than ordinary writes), a repeat "added you" bell notification waits until the last one is read, and blocking the
adder hides everything they say.

**Roles are only what is needed to keep a chat manageable.** The creator is the admin. Admins add people, remove people and rename; anyone leaves. When
the last admin leaves, the member who has been there longest becomes the admin, so a chat is never left without one; when the last person leaves, the chat is deleted
with its messages and call slots. Deleting an account does the same, through a `pre_delete` hook (a cascade alone would orphan chats). There is no promote or
demote: a chat has one admin at a time, and that is enough for the use this is for.

**Someone added later reads only what comes after** (`Participant.history_from_id`). Reading back what was said about you before you arrived surprises people
more than the opposite, and it is the default of the messengers people already use. `last_read_id` is never below it, so unread counts need no second rule. Leaving
and being added again starts fresh.

**Blocks hide a person, they do not dissolve the chat.** In a group chat you do not see the messages of anyone you have a block with (either direction), they do not
count as unread or become the list preview, you are not pushed them, and you are not told when they type. They cannot see yours either, which is the symmetric rule
the rest of the app uses (ADR 0001). A 1:1 conversation with a blocked person still disappears, as before. You cannot add someone you have a block with. A block
made in the middle of a call does not eject anyone (same as ADR 0008).

**Every change to a chat is written into it as a system notice** (`Message.kind = 'system'`: "Amy added Bob", "Cat left", "Amy renamed the group to ..."). The
server alone creates them: the message endpoint never reads a `kind`, and a test posts `kind: system` and gets a normal message. They never count as unread (you get a bell
notification, `chat_added`, when you are put in a chat) and are not part of "messages you sent" in the data export. The notice a person's departure leaves
is skipped when the departure is an account deletion: a message cannot outlive its sender.

**A call room is a community Group or a group chat, and the code cannot confuse them.** `GroupCallParticipant` has a nullable `group` and a nullable
`conversation`, a check constraint that exactly one is set, and a unique slot per `(room, user)` for each. In code, every query about a room goes through
one `Room(kind, id)`, whose `.where` always names exactly one column. The reason is a trap that is easy to fall into: `filter(group_id=None)` is not "no group",
it is `group_id IS NULL`, which matches *every* chat's slot, so a chat call would show up in every other chat's roster and one chat's notification cooldown
would silence everyone else's. Tests run two chat rooms side by side, and a community group and a chat that share the same number.

* The community protocol (`group_id` in frames and events) is **unchanged**, so ADR 0008's tests and browser test still prove it. A chat room is addressed by
  `conversation_id`. A frame naming both, or neither, is ignored rather than guessed at.
* Rooms are for group chats only. A 1:1 conversation is refused as a room (`not_member`), and a group chat is refused as a 1:1 ring (`unavailable`) even when only
  two people are left in it: `call_peer` checks the kind. Joining needs a seat in the chat; the mesh cap is still `GROUP_CALL_MAX` (6), so a chat of 20 can hold a call of 6,
  and a seventh person sees "This call is full".
* **Starting a call notifies the chat's other members** exactly as ADR 0009 does for community groups (bell, a Join prompt for people elsewhere in the app, one
  round per 10 minutes, at most 1000 people, exactly one starter) and the bell links to the chat. The cooldown and the "already has an unread one" check are per room.
  People who are on that chat's page see the banner, not the prompt.
* **Removing someone also removes them from the call.** Their slot is deleted in the same transaction; once it commits, their socket(s) are told to stand down
  (`gcall.ended` with reason `removed`) and everyone else gets `gcall.peer_left` with `removed: true`. That flag matters: an ordinary "peer left" is advisory (the
  person may only have lost their socket, and their media is still flowing peer to peer), but a removed person's client cannot be trusted to hang up, so the
  others **close their connection to them**. Otherwise a modified client could go on listening to the room.

**Live events.** `conversation` (`updated` after a rename or a change of members, so open screens re-fetch; `removed` for the person taken out, so their open chat
closes), a `name` on `typing` events (so a group can say who without knowing every member), and the existing `message`, `notification` and `gcall.*` events.
Pushes go to the people who may see them, so a person with a block against the sender is not told a message exists.

**The conversation list stays at a constant number of queries** (a page, the participants of every conversation on it, the last messages): a group adds no query per row.
A list item carries a preview of a few members for the avatar; the detail endpoint returns everyone with their role.

## Alternatives considered
* **A separate `GroupChat` model.** Cleaner names, but every query, serializer, read mark, push and view would exist twice, and the two would drift. The kind column plus
  constraints gives the separation where it matters (the pair key, the call rules) and shares the rest.
* **Dissolve the chat when a block appears** (extend the 1:1 rule). Lets one person's block remove a chat from everyone's list.
* **Require friendship, or an invitation to accept.** Safer against being added without consent, but a chat for ten people who have each met only some of the others
  cannot be started, and it adds a pending state to every list, count and push. Chosen instead: adding is limited, notified, and leaving is one click.
* **Copy each message to every member's inbox.** Makes per-person visibility trivial and costs a write per member per message. One row plus visibility rules at read time
  (`history_from_id`, blocks) costs nothing extra to write.
* **An SFU, to allow calls bigger than 6.** Out of scope for the same reasons as in ADR 0008.

## Consequences
* Three migrations: `chat.0004_group_chats` (the schema), `chat.0005_drop_group_chats_when_reversed` (does nothing going forward; undoing it deletes group chats so the
  schema can go back) and `notifications.0004_group_chats` (a notification can carry a conversation; the `chat_added` verb). Run `manage.py migrate`; until then the chat
  and notification endpoints fail, because the code reads the new columns.
* People can be added without being asked; the limits above are the mitigation, not a consent flow.
* No promote or demote, no per-member mute, no "only admins can post", no read receipts per person, no editing or deleting messages (as in 1:1 chats).
* 20 people can chat but only 6 can be on a call at once.
* A person who is added to a chat and has blocked someone already in it can read the others, and the blocked pair do not see each other's words: that is the rule working, not a bug.
* System notices name people: the text of "Amy added Bob" is what Amy and Bob were called when it was written.
