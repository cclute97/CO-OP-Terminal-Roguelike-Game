"""Wire format shared by the client and the server (sprint_1_protocol.md).

Framing (section 2): one compact JSON object per line, UTF-8, ended by one
LF byte.  ``read_lines`` turns the TCP byte stream back into lines and
``encode`` turns a message into one line.  ``parse_message`` performs
validation steps 2 to 4 of section 5 and never raises on bad input.
"""

from dataclasses import dataclass
import json
import re
import time

MAX_LINE = 65536                    # bytes per message, not counting the LF
GRACE_PERIOD = 60                   # seconds a lost player's seat is held

MESSAGE_TYPES = ("CONNECT", "LOBBY_WAIT", "GAME_START", "PICK_CLASS", "MOVE",
                 "STATE_UPDATE", "ERROR", "GAME_OVER", "DISCONNECT",
                 "STATE_RESUME")
MOVE_ACTIONS = ("CHOOSE_PATH", "USE_ABILITY", "USE_ITEM", "EQUIP", "UNEQUIP",
                "CHOOSE_OPTION")
ERROR_REASONS = ("MALFORMED", "UNEXPECTED_MESSAGE", "OUT_OF_TURN",
                 "INVALID_MOVE", "SERVER_FULL")
ROLES = ("P1", "P2")
SLOTS = ("PRIMARY_WEAPON", "SECONDARY_WEAPON", "HEAD_ARMOR", "BODY_ARMOR",
         "HAND_ARMOR", "UPPER_LEG_ARMOR", "LOWER_LEG_ARMOR", "AMULET",
         "RIGHT_RING", "LEFT_RING")
STAT_KEYS = ("max_hp", "max_mp", "phys_str", "knowledge", "attunement",
             "endurance", "armor", "will", "agility")
STAT_RANGES = {key: (10, 100) if key in ("max_hp", "max_mp") else (1, 10)
               for key in STAT_KEYS}
PHASES = ("CLASS_SELECT", "PATH", "COMBAT", "EVENT")
OUTCOMES = ("VICTORY", "DEFEAT", "ABORTED")
ITEM_TYPES = ("EQUIPMENT", "CONSUMABLE")
ABILITY_KINDS = ("ATTACK", "SPELL")
ABILITY_TARGETS = ("ENEMY", "ALL_ENEMIES", "PLAYER", "SELF")
PATH_KINDS = ("COMBAT", "EVENT", "UNKNOWN")
ALIAS_RE = re.compile(r"[A-Za-z0-9_]{1,16}")    # used with fullmatch()


class FramingError(Exception):
    """A line, or the unfinished data in the buffer, is over MAX_LINE."""


@dataclass(frozen=True)
class Message:
    """One valid message: the three envelope keys of section 3.1."""

    msg_type: str
    timestamp: int
    payload: dict

    is_error = False

    @property
    def message(self):
        return self


@dataclass(frozen=True)
class ProtocolError:
    """Why a line was rejected.  ``reason`` is an ERROR reason code."""

    reason: str
    detail: str
    fatal: bool = False

    is_error = True

    @property
    def error_payload(self):
        """The payload of the ERROR message that answers the bad line."""
        return {"reason": self.reason, "detail": self.detail,
                "fatal": self.fatal}


# --------------------------------------------------------------------------
# Framing and serialization (sections 2.1 and 2.2)
# --------------------------------------------------------------------------

def read_lines(sock):
    """Yield each complete line (bytes, without the LF) until EOF.

    One recv() may hold part of a message or several messages, so the
    bytes are buffered and split on LF only.  Socket errors propagate.
    """
    buf = bytearray()
    while True:
        chunk = sock.recv(4096)
        if not chunk:                      # b"" means EOF: the peer closed
            return                         # (a partial line is discarded)
        buf += chunk
        while (i := buf.find(b"\n")) != -1:
            line = bytes(buf[:i])
            del buf[:i + 1]
            if len(line) > MAX_LINE:
                raise FramingError("line too long")
            if line.strip():               # ignore empty lines
                yield line
        if len(buf) > MAX_LINE:
            raise FramingError("no newline within MAX_LINE bytes")


def encode(msg_type, payload, timestamp=None):
    """Return one message as compact UTF-8 JSON followed by a single LF."""
    if msg_type not in MESSAGE_TYPES or not isinstance(payload, dict):
        raise ValueError("bad message")
    msg = {"msg_type": msg_type,
           "timestamp": int(time.time()) if timestamp is None else timestamp,
           "payload": payload}
    return json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"


# --------------------------------------------------------------------------
# Schema checkers.  Each returns None if the value fits, or a short text
# that says what is wrong.  Extra keys in an object are always ignored.
# --------------------------------------------------------------------------

def is_int(value):
    """True for a JSON integer.  A boolean or a float is not an integer."""
    return isinstance(value, int) and not isinstance(value, bool)


def integer(low=None, high=None):
    def check(value):
        if not is_int(value):
            return "must be an integer"
        if (low is not None and value < low) or (
                high is not None and value > high):
            return f"must be from {low} to {high}"
        return None
    return check


def string(value):
    return None if isinstance(value, str) else "must be a string"


def boolean(value):
    return None if isinstance(value, bool) else "must be true or false"


def one_of(choices):
    def check(value):
        if isinstance(value, str) and value in choices:
            return None
        return "must be one of " + ", ".join(choices)
    return check


def matches(pattern, description):
    def check(value):
        if isinstance(value, str) and pattern.fullmatch(value):
            return None
        return description
    return check


def nullable(inner):
    def check(value):
        return None if value is None else inner(value)
    return check


def optional(inner):
    """Marks a key that may be left out of an object."""
    def check(value):
        return inner(value)
    check.optional = True
    return check


def array_of(inner, length=None):
    def check(value):
        if not isinstance(value, list):
            return "must be an array"
        if length is not None and len(value) != length:
            return f"must have {length} entries"
        for index, entry in enumerate(value):
            problem = inner(entry)
            if problem:
                return f"[{index}] {problem}"
        return None
    return check


def obj(fields):
    """An object with the given keys: a dict of key -> checker."""
    def check(value):
        if not isinstance(value, dict):
            return "must be an object"
        for key, inner in fields.items():
            if key not in value:
                if getattr(inner, "optional", False):
                    continue
                return f"{key} is missing"
            problem = inner(value[key])
            if problem:
                return f"{key} {problem}"
        return None
    return check


def modifiers(value):
    """Item modifiers: stat name -> integer change."""
    if not isinstance(value, dict):
        return "must be an object"
    for key, change in value.items():
        if key not in STAT_KEYS:
            return f"{key} is not a stat"
        if not is_int(change):
            return f"{key} must be an integer"
    return None


# Common types (section 3.2)
ROLE = one_of(ROLES)
SLOT = one_of(SLOTS)
STATS = obj({key: integer(*STAT_RANGES[key]) for key in STAT_KEYS})
ITEM = obj({
    "item_id": string,
    "name": string,
    "type": one_of(ITEM_TYPES),
    "slot": nullable(SLOT),
    "modifiers": modifiers,
    "min_phys_str": integer(),
})
ABILITY = obj({
    "ability_id": string,
    "name": string,
    "kind": one_of(ABILITY_KINDS),
    "target": one_of(ABILITY_TARGETS),
    "mp_cost": integer(),
    "min_knowledge": integer(),
    "description": string,
})
CHARACTER = obj({
    "role": ROLE,
    "alias": string,
    "connected": boolean,
    "class_id": nullable(string),
    "hp": nullable(integer()),
    "mp": nullable(integer()),
    "base_stats": nullable(STATS),
    "effective_stats": nullable(STATS),
    "equipment": obj({slot: nullable(ITEM) for slot in SLOTS}),
    "inventory": array_of(ITEM),
    "abilities": array_of(ABILITY),
})
ENEMY = obj({
    "enemy_id": string,
    "name": string,
    "hp": integer(),
    "stats": STATS,
})
PATH = obj({
    "path_id": integer(),
    "label": string,
    "kind": one_of(PATH_KINDS),
})
EVENT = obj({
    "event_id": string,
    "title": string,
    "text": string,
    "options": array_of(obj({"option_id": string, "label": string})),
})
GAME_CLASS = obj({
    "class_id": string,
    "name": string,
    "base_stats": STATS,
    "starting_items": array_of(string),
    "abilities": array_of(ABILITY),
})

# Extra keys of a MOVE, by action (section 4.5)
MOVE_SCHEMAS = {
    "CHOOSE_PATH": obj({"path_id": integer()}),
    "USE_ABILITY": obj({"ability_id": string, "target_id": optional(string)}),
    "USE_ITEM": obj({"item_id": string}),
    "EQUIP": obj({"item_id": string}),
    "UNEQUIP": obj({"slot": SLOT}),
    "CHOOSE_OPTION": obj({"option_id": string}),
}


def move(value):
    problem = obj({"action": one_of(MOVE_ACTIONS)})(value)
    return problem or MOVE_SCHEMAS[value["action"]](value)


STATE = obj({                       # the STATE_UPDATE payload (section 4.6)
    "phase": one_of(PHASES),
    "floor": integer(),
    "final_floor": integer(),
    "active_player": nullable(ROLE),
    "round": nullable(integer()),
    "turn_order": nullable(array_of(ROLE, length=2)),
    "players": obj({"P1": CHARACTER, "P2": CHARACTER}),
    "paths": nullable(array_of(PATH)),
    "enemies": nullable(array_of(ENEMY)),
    "event": nullable(EVENT),
    "log": array_of(string),
})

# Payload schema of every message type (section 4)
PAYLOAD_SCHEMAS = {
    "CONNECT": obj({
        "alias": matches(ALIAS_RE, "must be 1 to 16 characters from "
                                   "A-Z, a-z, 0-9 and _"),
    }),
    "LOBBY_WAIT": obj({
        "role": ROLE,
        "players_connected": integer(),
        "players_needed": integer(),
    }),
    "GAME_START": obj({
        "role": ROLE,
        "partner_alias": string,
        "classes": array_of(GAME_CLASS),
    }),
    "PICK_CLASS": obj({"class_id": string}),
    "MOVE": move,
    "STATE_UPDATE": STATE,
    "ERROR": obj({
        "reason": one_of(ERROR_REASONS),
        "detail": string,
        "fatal": boolean,
    }),
    "GAME_OVER": obj({
        "outcome": one_of(OUTCOMES),
        "floor_reached": integer(),
        "final_floor": integer(),
        "message": string,
    }),
    "DISCONNECT": obj({}),
    "STATE_RESUME": obj({
        "role": ROLE,
        "partner_alias": string,
        "classes": array_of(GAME_CLASS),
        "state": STATE,
    }),
}


def _reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


def parse_message(line):
    """Validation steps 2 to 4: return a Message, or a ProtocolError.

    Step 2: valid UTF-8 and valid JSON.  Step 3: the envelope.  Step 4: the
    payload schema of that msg_type.  Game state is never looked at here.
    """
    try:
        data = json.loads(line.decode("utf-8"),
                          parse_constant=_reject_constant)
    except (ValueError, RecursionError):   # covers bad UTF-8 and bad JSON
        return ProtocolError("MALFORMED", "Not valid UTF-8 JSON.")
    if not isinstance(data, dict):
        return ProtocolError("MALFORMED", "A message must be a JSON object.")
    msg_type = data.get("msg_type")
    if not isinstance(msg_type, str) or msg_type not in MESSAGE_TYPES:
        return ProtocolError("MALFORMED", "Unknown or missing msg_type.")
    if not is_int(data.get("timestamp")):
        return ProtocolError("MALFORMED", "timestamp must be an integer.")
    payload = data.get("payload")
    problem = PAYLOAD_SCHEMAS[msg_type](payload)
    if problem:
        return ProtocolError("MALFORMED", f"{msg_type} payload: {problem}.")
    return Message(msg_type, data["timestamp"], payload)
