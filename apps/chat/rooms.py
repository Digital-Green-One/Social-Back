"""Which call room something is about. A room is either a community Group or a group chat (a Conversation of kind
'group'); the two live in different tables, so every query that is "about a room" must filter on the right column.

Everything that reads or writes a room's call slots goes through `Room`, never through a bare `group_id=`/`conversation_id=`
keyword. That keeps one mistake out of the code base: `filter(group_id=None)` means "slots whose group IS NULL", which is
every group chat's slot at once, so a chat call would leak into every other chat's roster, cooldown and unread checks.
A `Room` cannot hold a missing id, and `.where` always names exactly one column."""
from typing import NamedTuple


class Room(NamedTuple):
    kind: str          # 'group' (community Group) or 'chat' (group-chat Conversation)
    id: int

    @property
    def column(self):
        return 'group_id' if self.kind == 'group' else 'conversation_id'

    @property
    def where(self):
        """Keyword arguments that pick this room's rows in GroupCallParticipant or Notification."""
        return {self.column: self.id}

    @property
    def wire(self):
        """How the browser names this room in frames and events: the community protocol (`group_id`) is unchanged,
        and a group chat is addressed by its conversation id."""
        return {self.column: self.id}

    @property
    def key(self):
        """A plain string for channel-layer messages (a tuple would come back as a list from Redis)."""
        return f'{self.kind}:{self.id}'

    @classmethod
    def from_key(cls, key):
        kind, _, rid = key.partition(':')
        return cls(kind, int(rid))

    @classmethod
    def from_frame(cls, content):
        """The room a client frame names, or None. Exactly one of `group_id` / `conversation_id` must be present and be
        a real integer: a frame carrying both, neither, or anything else is ignored rather than guessed at."""
        gid, cid = content.get('group_id'), content.get('conversation_id')
        if (gid is None) == (cid is None):
            return None
        value = gid if cid is None else cid
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            return None
        return cls('group', value) if cid is None else cls('chat', value)
